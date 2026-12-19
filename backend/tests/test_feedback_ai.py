"""AI feedback: input contents, the number guard rail, and falling back to the rules."""
import json

import pytest
import requests

from koc_review.analysis.period import analyze_period
from koc_review.feedback import ai


def kpi(name, values, direction="higher", fmt="number", target=None, **flags):
    return {"name": name, "page": "P", "format": fmt, "dir": direction, "combine": "sum", "target": target,
            "warn": 10, "scored": direction != "neutral", "values": values, **flags}


@pytest.fixture
def data():
    return {"months_full": ["September 2026", "October 2026", "November 2026"],
            "month_keys": ["2026-09", "2026-10", "2026-11"],
            "default": {"from": 2, "to": 2, "compare": "prev"},
            "depts": [
                {"name": "Shop", "owner": "Store manager", "kpis": [
                    kpi("Store Sales", [9_000_000, 12_400_000, 8_394_938], fmt="currency", target=8_292_810),
                    kpi("Delivered %", [0.5, 0.6, 0.462], fmt="percent", target=0.561, combine="average"),
                    kpi("Returns", [3, 4, 5], "lower", confirm=True),
                ], "breakdowns": [
                    {"name": "Sales by branch", "format": "currency", "top": 2, "error": None,
                     "src": {"detail": "x by spin[Branch]"}, "rows": [[2, "Andheri", 5_000_000.0], [2, "Thane", 3_000_000.0]]},
                    {"name": "Conversion by executive", "format": "number", "top": 2, "error": None,
                     "src": {"detail": "x by spin[Attended by]"}, "rows": [[2, "Ravi Kumar", 30.0]]},
                ]},
                {"name": "HR", "owner": "HR head", "kpis": [kpi("Attrition %", [0.1, 0.09, 0.081], "lower", "percent", 0.099)],
                 "breakdowns": []},
            ]}


def answer(**over):
    fb = {
        "overall_summary": "November 2026: health 75/100. Store Sales reached ₹83.9 lakh against ₹82,92,810.",
        "top_priorities": ["Delivered % at 46.2% vs 56.1% target (to confirm settling)."],
        "cross_department_insights": ["Sales fell 32.3% while attrition improved to 8.1%."],
        "action_plan": [{"priority": "High", "department": "Shop", "action": "Lift Delivered % to 56.1%.",
                         "owner": "Store manager"}],
        "sections": {
            "Shop": {"summary": "Sales on target at ₹84 lakh.", "went_well": ["Store Sales on target."],
                     "needs_attention": ["Delivered % 46%."], "recommendations": ["Returns: to confirm first."]},
            "HR": {"summary": "Attrition 8.1%, low confidence (1 KPI).", "went_well": [], "needs_attention": [],
                   "recommendations": []},
        },
    }
    fb.update(over)
    return fb


def run(data, raw=None, exc=None, provider="claude"):
    seen = {}

    def fake(system, prompt, schema, env):
        seen.update(system=system, prompt=prompt, schema=schema)
        if exc:
            raise exc
        return raw if isinstance(raw, str) else json.dumps(raw)
    env = {"FEEDBACK_PROVIDER": provider, "CLAUDE_MODEL": "claude-opus-5-5"}
    return ai.build(data, env=env, callers={provider: fake}), seen


def test_valid_ai_output_is_used(data):
    fb, seen = run(data, answer())
    assert fb["source"] == "claude (claude-opus-5-5)" and "fallback_reason" not in fb
    assert fb["overall_summary"].startswith("November 2026: health 75/100")
    assert fb["period"] == "November 2026"
    assert set(seen["schema"]["properties"]["sections"]["properties"]) == {"Shop", "HR"}
    assert "Use only the numbers in the input" in seen["system"]
    # data housekeeping is a fact list, not judgement: it always comes from the rules
    assert fb["housekeeping"] == [{"title": "Confirm against Power BI", "owner": "report owner", "count": 1,
                                   "items": ["Shop · Returns"]}]
    assert fb["sections"]["Shop"]["housekeeping"] == [fb["housekeeping"][0] | {"items": ["Returns"]}]
    assert fb["sections"]["HR"]["housekeeping"] == []


def test_invented_number_falls_back_to_rules(data):
    bad = answer(top_priorities=["Delivered % could reach 72.5% next month."])
    fb, _ = run(data, bad)
    assert fb["source"] == "rules"
    assert "not in the input" in fb["fallback_reason"] and "'72.5%' in top_priorities[0]" in fb["fallback_reason"]
    # a calculated number (Oct + Nov sales = ₹2.08 crore) is caught the same way
    fb, _ = run(data, answer(overall_summary="Sales over two months came to ₹2.08 crore."))
    assert fb["source"] == "rules" and "2.08 crore" in fb["fallback_reason"]


@pytest.mark.parametrize("raw,why", [
    ("not json at all", "not valid JSON"),
    (json.dumps([1, 2]), "not a JSON object"),
    (json.dumps({"verdict": "fine"}), "has none of"),
    (json.dumps(answer(sections=["Shop"])), "sections must be an object"),
    (json.dumps(answer(action_plan=[{"priority": "Urgent", "department": "Shop", "action": "a", "owner": "o"}])),
     "High, Medium or Low"),
    (json.dumps(answer(top_priorities="one string")), "list of strings"),
])
def test_bad_json_or_shape_falls_back(data, raw, why):
    fb, _ = run(data, raw)          # the same bad answer twice: retried once, then the rules
    assert fb["source"] == "rules" and why in fb["fallback_reason"] and "after one retry" in fb["fallback_reason"]
    assert fb["overall_summary"] and isinstance(fb["sections"], dict)   # the rule-based feedback


def test_call_failures_and_timeouts_fall_back(data):
    fb, _ = run(data, exc=requests.Timeout("read timed out"))
    assert fb["source"] == "rules" and fb["fallback_reason"].startswith("claude: Timeout")
    fb, _ = run(data, exc=ai.FeedbackError("claude: HTTP 401: invalid x-api-key"))
    assert fb["fallback_reason"] == "claude: HTTP 401: invalid x-api-key"
    fb = ai.build(data, env={"FEEDBACK_PROVIDER": "gpt"})
    assert fb["source"] == "rules" and "unknown FEEDBACK_PROVIDER" in fb["fallback_reason"]
    fb = ai.build(data, env={})
    assert fb["source"] == "rules" and "fallback_reason" not in fb       # rules is the default
    # a provider without its key fails without any HTTP call
    with pytest.raises(ai.FeedbackError, match="ANTHROPIC_API_KEY is not set"):
        ai.call_claude("s", "p", {}, {})


def test_number_formats_that_match(data):
    inp = {"v": "₹83,94,938", "p": "46.2%", "c": "-32.3%", "n": 1233, "d": "5.7 days"}
    ok = ["₹83.9 lakh", "₹84 lakh", "83,94,938", "46%", "46.2%", "fell 32.3%", "32%", "1,233", "1.2k",
          "5.7 days", "6 days", "3 KPIs", "item 1"]
    for text in ok:
        assert ai.check_numbers({"t": text}, inp) == [], text
    for text in ["₹85 lakh", "47%", "46.3%", "1,300", "5.9 days", "41"]:
        assert ai.check_numbers({"t": text}, inp), text


def test_input_is_the_computed_summary_without_people(data):
    res = analyze_period(data, 2, 2, "prev")
    inp = ai.build_input(data, res)
    text = json.dumps(inp, ensure_ascii=False)
    assert "Ravi Kumar" not in text and "Conversion by executive" not in text
    assert "Andheri" in text                                            # branches are fine
    shop = inp["departments"][0]
    sales = shop["kpis"][0]
    assert sales["value"] == "₹83,94,938" and sales["target"] == "₹82,92,810" and sales["status"] == "On track"
    assert sales["change"] == "-32.3%" and sales["change_is"] == "worse" and sales["points"] == 1.0
    assert "flags" not in sales
    ret = shop["kpis"][2]
    assert ret["status"] == "To confirm" and "to confirm against Power BI" in ret["flags"]
    hr = inp["departments"][1]
    assert hr["low_confidence"] is True and hr["based_on"] == "based on 1 KPI"
    assert hr["kpis"][0]["streak"] == "on target 2 months in a row"
    assert hr["kpis"][0]["momentum"] == "improving 2 months in a row"         # 10% -> 9% -> 8.1%, lower is better
    shop = next(d for d in inp["departments"] if d["department"] == "Shop")
    assert "momentum" not in shop["kpis"][0]                                   # Store Sales went up then down
    assert inp["period"] == "November 2026" and inp["compared_with"] == "October 2026"
    assert "values" not in text and "num" not in shop["kpis"][1]       # no raw series


# ---------- the model is a setting ----------
@pytest.mark.parametrize("provider,env,model", [
    ("claude", {}, "claude-opus-5-5"),
    ("claude", {"CLAUDE_MODEL": "claude-sonnet-5-5"}, "claude-sonnet-5-5"),
    ("claude", {"ANTHROPIC_MODEL": "claude-opus-5"}, "claude-opus-5"),                 # old name still read
    ("claude", {"CLAUDE_MODEL": "claude-sonnet-5-5", "ANTHROPIC_MODEL": "claude-opus-5"}, "claude-sonnet-5-5"),
    ("claude", {"CLAUDE_MODEL": "  "}, "claude-opus-5-5"),
    ("gemini", {}, "gemini-3.5-flash-lite"),
    ("gemini", {"GEMINI_MODEL": " gemini-3.5-pro "}, "gemini-3.5-pro"),
    ("ollama", {}, ""),
    ("ollama", {"OLLAMA_MODEL": "llama3.1"}, "llama3.1"),
])
def test_model_for(provider, env, model):
    assert ai.model_for(provider, env) == model


class FakeResp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.text = json.dumps(body)

    def json(self):
        return self._body


def test_gemini_calls_the_configured_model_and_records_it(data, monkeypatch):
    seen = []

    def post(url, **kw):
        seen.append(url)
        return FakeResp(200, {"candidates": [{"content": {"parts": [{"text": json.dumps(answer())}]}}]})
    monkeypatch.setattr(ai.requests, "post", post)
    env = {"FEEDBACK_PROVIDER": "gemini", "GEMINI_API_KEY": "k"}
    fb = ai.build(data, env=env)
    assert seen == ["https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"]
    assert fb["source"] == "gemini (gemini-3.5-flash-lite)" and fb["ai_model"] == "gemini-3.5-flash-lite"
    fb = ai.build(data, env=env | {"GEMINI_MODEL": "gemini-3.5-pro"})
    assert seen[-1].endswith("/models/gemini-3.5-pro:generateContent") and fb["ai_model"] == "gemini-3.5-pro"


def test_retired_model_404_falls_back_and_says_which_model(data, monkeypatch):
    msg = {"error": {"code": 404, "message": "models/gemini-2.5-flash is no longer available to new users"}}
    monkeypatch.setattr(ai.requests, "post", lambda url, **kw: FakeResp(404, msg))
    fb = ai.build(data, env={"FEEDBACK_PROVIDER": "gemini", "GEMINI_API_KEY": "k", "GEMINI_MODEL": "gemini-2.5-flash"})
    assert fb["source"] == "rules" and fb["ai_provider"] == "gemini" and fb["ai_model"] == "gemini-2.5-flash"
    assert fb["fallback_reason"].startswith("gemini: HTTP 404") and "no longer available" in fb["fallback_reason"]


def test_rules_only_records_no_model(data):
    fb = ai.build(data, env={"FEEDBACK_PROVIDER": "rules"})
    assert "ai_model" not in fb and fb["source"] == "rules"


# ---------- tolerant of shape, strict on numbers, one retry ----------
def run_seq(data, answers, tmp_path=None, provider="gemini"):
    """Feed the answers in turn (str or dict); returns (fb, prompts seen)."""
    prompts, queue = [], list(answers)

    def fake(system, prompt, schema, env):
        prompts.append(prompt)
        a = queue.pop(0)
        return a if isinstance(a, str) else json.dumps(a)
    env = {"FEEDBACK_PROVIDER": provider, "GEMINI_MODEL": "gemini-3.5-flash-lite"}
    return ai.build(data, env=env, callers={provider: fake}, log_dir=tmp_path), prompts


def rules_fb(data):
    return ai.build(data, env={"FEEDBACK_PROVIDER": "rules"})


def test_missing_list_fields_become_empty_lists(data):
    a = answer()
    del a["cross_department_insights"], a["action_plan"]
    del a["sections"]["Shop"]["recommendations"]
    fb, prompts = run_seq(data, [a])
    assert fb["source"] == "gemini (gemini-3.5-flash-lite)" and len(prompts) == 1
    assert fb["cross_department_insights"] == [] and fb["action_plan"] == []
    assert fb["sections"]["Shop"]["recommendations"] == []
    assert fb["sections"]["Shop"]["went_well"] == ["Store Sales on target."]        # the AI's own text kept
    assert fb["ai_fixes"] == ["cross_department_insights missing: empty list", "action_plan missing: empty list",
                              "sections['Shop'].recommendations missing: empty list"]


def test_missing_section_summary_takes_the_rule_based_summary(data):
    a = answer()
    del a["sections"]["HR"]["summary"]
    a["sections"]["Shop"]["summary"] = "  "
    fb, _ = run_seq(data, [a])
    rules = rules_fb(data)
    assert fb["source"].startswith("gemini")
    assert fb["sections"]["HR"]["summary"] == rules["sections"]["HR"]["summary"]
    assert fb["sections"]["Shop"]["summary"] == rules["sections"]["Shop"]["summary"]
    assert fb["sections"]["Shop"]["went_well"] == ["Store Sales on target."]
    assert "sections['HR'].summary missing: rule-based summary used" in fb["ai_fixes"]


def test_missing_section_takes_the_rule_based_section(data):
    a = answer()
    del a["sections"]["HR"]
    a["sections"]["Marketing"] = {"summary": "Invented department."}
    fb, _ = run_seq(data, [a])
    rules = rules_fb(data)
    hr = {k: v for k, v in rules["sections"]["HR"].items() if k != "housekeeping"}
    assert {k: v for k, v in fb["sections"]["HR"].items() if k != "housekeeping"} == hr
    assert set(fb["sections"]) == {"Shop", "HR"}
    assert "sections['HR'] missing: rule-based section used" in fb["ai_fixes"]
    assert "sections['Marketing'] is not a department: ignored" in fb["ai_fixes"]
    # and with no sections at all, every section comes from the rules
    a = answer()
    del a["sections"]
    fb, _ = run_seq(data, [a])
    assert fb["sections"]["Shop"]["summary"] == rules["sections"]["Shop"]["summary"]
    assert fb["ai_fixes"] == ["sections missing: rule-based sections used"]


def test_invalid_json_is_retried_once_with_the_reason(data, tmp_path):
    fb, prompts = run_seq(data, ['{"overall_summary": "November 2026', answer()], tmp_path)
    assert fb["source"] == "gemini (gemini-3.5-flash-lite)" and fb["ai_attempts"] == 2
    assert len(prompts) == 2 and "could not be used" not in prompts[0]
    assert "Your previous answer could not be used: answer is not valid JSON" in prompts[1]
    saved = json.loads((tmp_path / "2026-11-ai-response.json").read_text(encoding="utf-8"))
    assert saved["provider"] == "gemini" and saved["model"] == "gemini-3.5-flash-lite"
    assert [x["attempt"] for x in saved["attempts"]] == [1, 2]
    assert saved["attempts"][0]["response"] == '{"overall_summary": "November 2026'
    assert "not valid JSON" in saved["attempts"][0]["error"] and "error" not in saved["attempts"][1]
    assert fb["ai_response_file"] == str(tmp_path / "2026-11-ai-response.json")


def test_still_invalid_after_the_retry_falls_back(data, tmp_path):
    fb, prompts = run_seq(data, ["nope", "still nope"], tmp_path)
    assert len(prompts) == 2 and fb["source"] == "rules"
    assert fb["fallback_reason"].startswith("answer is not valid JSON") and "after one retry" in fb["fallback_reason"]
    saved = json.loads((tmp_path / "2026-11-ai-response.json").read_text(encoding="utf-8"))
    assert [x["response"] for x in saved["attempts"]] == ["nope", "still nope"]


def test_invented_number_is_rejected_without_a_retry_even_when_gaps_are_filled(data, tmp_path):
    a = answer(top_priorities=["Delivered % could reach 72.5% next month."])
    del a["sections"]["HR"]
    fb, prompts = run_seq(data, [a, answer()], tmp_path)
    assert len(prompts) == 1 and fb["source"] == "rules"
    assert "'72.5%' in top_priorities[0]" in fb["fallback_reason"]
    saved = json.loads((tmp_path / "2026-11-ai-response.json").read_text(encoding="utf-8"))
    assert "not in the input" in saved["attempts"][0]["error"]


def test_no_response_file_without_a_log_dir_or_an_answer(data, tmp_path):
    fb, _ = run_seq(data, [answer()])                       # no log_dir: nothing written
    assert fb["ai_response_file"] is None
    fb = ai.build(data, env={"FEEDBACK_PROVIDER": "claude"}, log_dir=tmp_path)   # no key: no call
    assert "ANTHROPIC_API_KEY" in fb["fallback_reason"] and list(tmp_path.iterdir()) == []


def test_gemini_is_asked_for_structured_json(data, monkeypatch):
    seen = {}

    def post(url, json=None, headers=None, timeout=None):
        seen.update(body=json, headers=headers)
        return FakeResp(200, {"candidates": [{"content": {"parts": [{"text": __import__("json").dumps(answer())}]}}]})
    monkeypatch.setattr(ai.requests, "post", post)
    ai.build(data, env={"FEEDBACK_PROVIDER": "gemini", "GEMINI_API_KEY": "secret-key"})
    cfg = seen["body"]["generationConfig"]
    assert cfg["responseMimeType"] == "application/json"
    s = cfg["responseSchema"]
    assert s["type"] == "OBJECT" and set(s["required"]) == {
        "overall_summary", "top_priorities", "cross_department_insights", "action_plan", "sections"}
    shop = s["properties"]["sections"]["properties"]["Shop"]
    assert shop["required"] == ["summary", "went_well", "needs_attention", "recommendations"]
    assert shop["properties"]["went_well"] == {"type": "ARRAY", "items": {"type": "STRING"}}
    assert "additionalProperties" not in json.dumps(s)
    assert "secret-key" not in json.dumps(seen["body"])                # the key only travels in the header


# ---------- wording: trend claims must match the input ----------
INP = {"departments": [
    {"department": "Social", "kpis": [
        {"kpi": "Leads", "momentum": "worsening 2 months in a row"},
        {"kpi": "Cost per Lead"},
        {"kpi": "Ad Spend", "momentum": "improving 3 months in a row", "streak": "on target 2 months in a row"},
        {"kpi": "Total Orders"}]},
    {"department": "Production", "kpis": [{"kpi": "Cancelled", "momentum": "improving 2 months in a row"}]},
    {"department": "Amazon", "kpis": [{"kpi": "Cancelled Orders"}]},
]}


def wording(*sentences, where="overall_summary"):
    fb = {"sections": {where.split(".")[1]: {"went_well": list(sentences)}}} if where.startswith("sections.") \
        else {where: " ".join(sentences)}
    return ai.check_wording(fb, INP)


@pytest.mark.parametrize("sentence", [
    "Total Orders shows worsening momentum (-35.0%).",            # the Gemini mistake: a one-month change
    "Total Orders fell for 3 consecutive months.",
    "Total Orders is at a 6-month low.",
    "Cost per Lead has been rising 2 months in a row.",
])
def test_trend_words_on_a_kpi_without_momentum_are_rejected(sentence):
    (bad,) = wording(sentence)
    assert sentence in bad and "in the input" in bad


@pytest.mark.parametrize("sentence, why", [
    ("Leads show improving momentum.", "worsening 2 months, not improving"),
    ("Ad Spend has worsened 3 months in a row.", "improving 3 months, not worsening"),
    ("Leads have worsened for 4 months in a row.", "not 4 months"),
    ("Leads slid for three consecutive months.", "not 3 months"),
])
def test_wrong_direction_or_month_count_is_rejected(sentence, why):
    (bad,) = wording(sentence)
    assert why in bad


@pytest.mark.parametrize("sentence", [
    "Leads fell to 2,589 with worsening momentum 2 months in a row.",
    "Leads have declined for two months in a row.",
    "Ad Spend improved 3 months in a row and has been on target 2 months in a row.",
    "Ad Spend is on target 2 months in a row.",                    # the streak value
    "Total Orders is down 35.0% from October.",                    # a one-month change, no trend words
    "Reverse the worsening lead momentum.",                        # 'lead' is Leads
])
def test_correct_trend_claims_are_accepted(sentence):
    assert wording(sentence) == []


def test_a_sentence_naming_two_kpis_checks_each_claim_against_its_own_kpi():
    assert wording("Cost per Lead is ₹106 while Leads worsened 2 months in a row.") == []
    assert wording("Leads worsened 2 months in a row and Ad Spend improved 3 months in a row.") == []
    (bad,) = wording("Leads worsened 2 months in a row and Total Orders slid 2 months in a row.")
    assert "Total Orders has no momentum" in bad
    (bad,) = wording("Ad Spend improved for 2 months in a row while Leads worsened 2 months in a row.")
    assert "Ad Spend is 3 months in the input, not 2 months" in bad        # 2 is the streak, not the momentum
    assert wording("Ad Spend is on target 2 months in a row while Leads worsened 2 months in a row.") == []


def test_a_section_prefers_its_own_department_kpis():
    s = "Cancelled orders are 97, improving 2 months in a row."
    assert wording(s, where="sections.Production") == []                  # Production's 'Cancelled'
    assert "Cancelled Orders has no momentum" in wording(s, where="sections.Amazon")[0]


def wrong_trend(data):
    a = answer()
    a["sections"]["Shop"]["needs_attention"] = ["Store Sales shows worsening momentum (-32.3%)."]
    return a


def test_wrong_trend_is_retried_once_naming_the_sentence(data, tmp_path):
    fb, prompts = run_seq(data, [wrong_trend(data), answer()], tmp_path)
    assert fb["source"] == "gemini (gemini-3.5-flash-lite)" and fb["ai_attempts"] == 2
    assert "Store Sales shows worsening momentum (-32.3%)." in prompts[1]
    assert "only for KPIs whose input has a momentum" in prompts[1]
    assert len(fb["ai_retry_reasons"]) == 1 and "Store Sales has no momentum" in fb["ai_retry_reasons"][0]


def test_wrong_trend_twice_falls_back_to_rules(data, tmp_path):
    fb, prompts = run_seq(data, [wrong_trend(data), wrong_trend(data)], tmp_path)
    assert len(prompts) == 2 and fb["source"] == "rules"
    assert "trend the input doesn't support" in fb["fallback_reason"] and "after one retry" in fb["fallback_reason"]
    assert "Store Sales shows worsening momentum" in fb["fallback_reason"]


def test_correct_trend_from_the_input_is_accepted(data):
    inp = ai.build_input(data, analyze_period(data, 2, 2, "prev"))
    att = next(k for d in inp["departments"] for k in d["kpis"] if k["kpi"] == "Attrition %")
    assert att["momentum"] == "improving 2 months in a row"
    a = answer()
    a["sections"]["HR"]["went_well"] = ["Attrition % is 8.1%, improving 2 months in a row."]
    fb, prompts = run_seq(data, [a])
    assert fb["source"].startswith("gemini") and len(prompts) == 1


def test_the_prompt_reserves_trend_words():
    assert "ONLY about a KPI whose input has a \"momentum\" value" in ai.SYSTEM
    assert "never \"momentum\"" in ai.SYSTEM and "6-month high" in ai.SYSTEM
