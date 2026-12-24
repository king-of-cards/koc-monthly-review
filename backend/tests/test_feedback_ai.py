"""AI feedback: input contents (no names, no targets), the number and wording guard rails, and falling
back to the rules."""
import json

import pytest
import requests

from koc_review.analysis.period import analyze_period
from koc_review.feedback import ai


def kpi(name, values, direction="higher", fmt="number", **flags):
    return {"name": name, "key": name.lower().replace(" ", "_"), "page": "P", "format": fmt, "dir": direction,
            "combine": "sum", "steady": 5, "tip": f"What {name} means.", "values": values, **flags}


@pytest.fixture
def data():
    return {"months_full": ["September 2026", "October 2026", "November 2026"],
            "month_keys": ["2026-09", "2026-10", "2026-11"],
            "default": {"from": 2, "to": 2, "compare": "prev"},
            "depts": [
                {"name": "Shop", "owner": "Store manager", "kpis": [
                    kpi("Store Sales", [9_000_000, 12_400_000, 8_394_938], fmt="currency"),
                    kpi("Delivered %", [0.5, 0.6, 0.462], fmt="percent", combine="average"),
                    kpi("Returns", [3, 4, 5], "lower", confirm=True),
                ], "breakdowns": [
                    {"name": "Sales by branch", "format": "currency", "top": 2, "error": None,
                     "src": {"detail": "x by spin[Branch]"}, "rows": [[2, "Andheri", 5_000_000.0], [2, "Thane", 3_000_000.0]]},
                    {"name": "Conversion by executive", "format": "number", "top": 2, "error": None,
                     "src": {"detail": "x by spin[Attended by]"}, "rows": [[2, "Ravi Kumar", 30.0]]},
                ], "segments": [
                    {"key": "store_staff", "name": "Staff", "people": True, "columns": [{"key": "attended"}],
                     "rows": [[2, "Meena Iyer", [12.0]], [2, "9876543210", [3.0]]]}]},
                {"name": "HR", "owner": "HR head", "kpis": [kpi("Attrition %", [0.1, 0.09, 0.081], "lower", "percent",
                                                                combine="average")],
                 "breakdowns": []},
            ]}


def answer(**over):
    fb = {
        "overall_summary": "November 2026: Better 1 · Steady 0 · Worse 2. Store Sales reached ₹83.9 lakh, below "
                           "its usual ₹1,07,00,000.",
        "top_priorities": ["Delivered % at 46.2% vs a usual 55.0% (−16.0%)."],
        "cross_department_insights": ["Sales fell 32.3% while attrition improved to 8.1%."],
        "action_plan": [{"priority": "High", "department": "Shop",
                         "action": "Bring Delivered % back towards its usual 55.0%.", "owner": "Store manager"}],
        "sections": {
            "Shop": {"summary": "Sales below usual at ₹84 lakh.", "went_well": ["Branch spread held."],
                     "needs_attention": ["Delivered % 46%."], "recommendations": ["Returns: to confirm first."]},
            "HR": {"summary": "Attrition 8.1%, better than usual (1 number).", "went_well": [], "needs_attention": [],
                   "recommendations": []},
        },
        "in_30_seconds": ["Store Sales fell to ₹83.9 lakh, lower than the last 3 months.",
                          "Attrition % improved to 8.1%."],
        "act_on": ["Shop – Delivered % is 46.2%: find out why fewer orders were delivered (Store manager)."],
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
    assert fb["overall_summary"].startswith("November 2026: Better 1 · Steady 0 · Worse 2")
    assert fb["period"] == "November 2026"
    assert set(seen["schema"]["properties"]["sections"]["properties"]) == {"Shop", "HR"}
    assert "Use only the numbers in the input" in seen["system"]
    # data housekeeping is a fact list, not judgement: it always comes from the rules
    assert fb["housekeeping"] == [{"title": "Being checked against Power BI", "owner": "report owner", "count": 1,
                                   "items": ["Shop · Returns"]}]
    assert fb["sections"]["Shop"]["housekeeping"] == [fb["housekeeping"][0] | {"items": ["Returns"]}]
    assert fb["sections"]["HR"]["housekeeping"] == []
    assert fb["wins"][0].startswith("HR · Attrition %: 8.1%, lower than the last 3 months (average 9.5%)")
    assert fb["in_30_seconds"] == answer()["in_30_seconds"] and fb["act_on"] == answer()["act_on"]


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


def test_input_is_the_computed_summary_without_people_or_targets(data):
    res = analyze_period(data, 2, 2, "prev")
    inp = ai.build_input(data, res)
    text = json.dumps(inp, ensure_ascii=False)
    assert "Ravi Kumar" not in text and "Conversion by executive" not in text
    assert "Meena" not in text and "9876543210" not in text and "Staff" not in text   # people tables never sent
    assert "Andheri" in text                                            # branches are fine
    for word in ("target", "points", "score", "on track", "off track"):
        assert word not in text.lower().replace("there are no targets", ""), word
    shop = inp["departments"][0]
    assert shop["summary"] == "0 better · 0 about the same · 2 worse than usual"
    assert shop["verdict"] == "Worse than usual, nothing better"
    sales = shop["kpis"][0]
    assert sales["value"] == "₹83,94,938" and sales["average_of_last_3_months"] == "₹1,07,00,000"
    assert sales["vs_3_month_average"] == "-21.5%"
    assert sales["trend"] == "Worse than usual" and sales["previous"] == "₹1,24,00,000"
    assert sales["change_vs_previous"] == "-32.3%"
    assert sales["what_it_means"] == "What Store Sales means."
    assert sales["highest_in_last_6_months"] == "₹1,24,00,000 (October 2026)"
    assert sales["lowest_in_last_6_months"] == "₹83,94,938 (November 2026)"
    assert sales["six_months"] == "3-month low" and "flags" not in sales
    ret = shop["kpis"][2]
    assert ret["not_judged_because"] == "Being checked"
    hr = inp["departments"][1]
    assert hr["trust"] == "0 of 1 number checked against Power BI"
    assert hr["kpis"][0]["run_of_months"] == "getting better for 2 months"     # 10% -> 9% -> 8.1%, lower is better
    assert hr["kpis"][0]["trend"] == "Better than usual" and "streak" not in hr["kpis"][0]
    assert "run_of_months" not in shop["kpis"][0]                              # Store Sales went up then down
    assert inp["period"] == "November 2026" and inp["compared_with"] == "October 2026"
    assert inp["overall"]["summary"] == "1 better · 0 about the same · 2 worse than usual"
    for word in ("usual_level", "momentum", "vs_usual", "baseline", "settled"):
        assert word not in text, word
    assert "values" not in text and "num" not in shop["kpis"][1]       # no raw series


def test_phone_numbers_are_scrubbed_from_every_text():
    assert ai.scrub({"a": ["call +91 98765 43210 now", "₹83,94,938", "2026"]}) == \
        {"a": ["call [number removed] now", "₹83,94,938", "2026"]}


def test_store_insights_go_in_as_aggregates_only(data):
    data["depts"][0]["name"] = "Store Sales (POS)"
    data["depts"][0]["kpis"][0]["key"] = "store_walkins"          # marks the Store Sales department
    data["depts"][0]["segments"][0].update(
        {"rank_by": "conversion_rate", "rank_min": ["customers_attended", 1], "sort_by": "customers_attended",
         "columns": [{"key": "customers_attended"}, {"key": "customers_ordered"},
                     {"key": "conversion_rate", "same_as": ["customers_ordered", "customers_attended"]}],
         "rows": [[2, "Meena Iyer", [12.0, 6.0, 0.5]], [2, "Ravi", [10.0, 2.0, 0.2]], [2, "Asha", [8.0, 2.0, 0.25]]]})
    res = analyze_period(data, 2, 2, "prev")
    inp = ai.build_input(data, res)
    store = inp["departments"][0]["store_insights"]
    assert store["staff"] == ("Staff: 3 executives attended 1+ customers; the top executive converts 50.0%, "
                              "the median 25.0%, the lowest 20.0%.")
    text = json.dumps(inp, ensure_ascii=False)
    assert "Meena" not in text and "Ravi" not in text and "Asha" not in text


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
    assert fb["sections"]["Shop"]["went_well"] == ["Branch spread held."]           # the AI's own text kept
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
    assert fb["sections"]["Shop"]["went_well"] == ["Branch spread held."]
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
        "overall_summary", "top_priorities", "cross_department_insights", "action_plan", "sections",
        "in_30_seconds", "act_on"}
    shop = s["properties"]["sections"]["properties"]["Shop"]
    assert shop["required"] == ["summary", "went_well", "needs_attention", "recommendations"]
    assert shop["properties"]["went_well"] == {"type": "ARRAY", "items": {"type": "STRING"}}
    assert "additionalProperties" not in json.dumps(s)
    assert "secret-key" not in json.dumps(seen["body"])                # the key only travels in the header


# ---------- wording: no target talk; trend claims must match the input ----------
INP = {"departments": [
    {"department": "Social", "kpis": [
        {"kpi": "Leads", "better_when": "higher", "run_of_months": "getting worse for 2 months"},
        {"kpi": "Cost per Lead", "better_when": "lower", "six_months": "6-month high", "record": "highest since March 2026"},
        {"kpi": "Ad Spend", "better_when": "neither", "run_of_months": "getting better for 3 months",
         "six_months": "6-month high"},
        {"kpi": "Total Orders", "better_when": "higher"},
        {"kpi": "Reach", "better_when": "higher", "six_months": "6-month high", "record": "best month on record"}]},
    {"department": "Production", "kpis": [{"kpi": "Cancelled", "better_when": "lower",
                                           "run_of_months": "getting better for 2 months"}]},
    {"department": "Amazon", "kpis": [{"kpi": "Cancelled Orders", "better_when": "lower"}]},
    {"department": "Sales Calls", "kpis": [{"kpi": "Missed calls", "better_when": "lower"}]},
]}


def wording(*sentences, where="overall_summary"):
    fb = {"sections": {where.split(".")[1]: {"went_well": list(sentences)}}} if where.startswith("sections.") \
        else {where: " ".join(sentences)}
    return ai.check_wording(fb, INP)


@pytest.mark.parametrize("sentence", [
    "Store sales missed the target.",
    "Leads are on track.",
    "Leads are off-track this month.",
    "Hit the goal for Leads next month.",
    "Set targets for Ad Spend.",
    "Total Orders missed last month's level.",
])
def test_target_talk_is_rejected(sentence):
    (bad,) = wording(sentence)
    assert "there are no targets" in bad


def test_missed_calls_is_a_kpi_name_not_target_talk():
    assert wording("Missed calls fell to 12.") == []


@pytest.mark.parametrize("sentence", [
    "Total Orders has been worsening for 2 months (-35.0%).",      # the Gemini mistake: a one-month change
    "Total Orders fell for 3 consecutive months.",
    "Total Orders is at a 6-month low.",
    "Total Orders was the best month since May 2026.",
    "Leads were the lowest on record.",
    "Cost per Lead has been rising 2 months in a row.",
])
def test_trend_words_on_a_kpi_without_that_mark_are_rejected(sentence):
    (bad,) = wording(sentence)
    assert sentence in bad and "in the input" in bad


@pytest.mark.parametrize("sentence, why", [
    ("Leads improved 2 months in a row.", "getting worse for 2 months in the input, not better"),
    ("Leads have worsened for 4 months in a row.", "2 months in the input, not 4 months"),
    ("Leads slid for three consecutive months.", "2 months in the input, not 3 months"),
    ("Reach fell to a 6-month low.", "marked as a high in the input, not a low"),
    ("Cost per Lead is at its best in six months.", "marked as a high in the input, not a low"),  # lower is better
    ("Cost per Lead is the highest since June 2026.", "since March 2026, not since June 2026"),
    ("Ad Spend was its best month on record.", "neither good nor bad"),
])
def test_wrong_direction_count_or_month_is_rejected(sentence, why):
    (bad,) = wording(sentence)
    assert why in bad


@pytest.mark.parametrize("sentence", [
    "Leads fell to 2,589, getting worse 2 months in a row.",
    "Leads have declined for two months in a row.",
    "Ad Spend rose 3 months in a row.",
    "Total Orders is down 35.0% from October, lower than the last 3 months.",
    "Reverse the lead slide, 2 months in a row now.",              # 'lead' is Leads
    "Reach hit a 6-month high, its best month on record.",
    "Cost per Lead is at a 6-month high, the highest since March 2026.",
    "Cost per Lead was the worst in six months.",                   # lower is better: a high is the worst
])
def test_correct_trend_claims_are_accepted(sentence):
    assert wording(sentence) == []


def test_a_sentence_naming_two_kpis_checks_each_claim_against_its_own_kpi():
    assert wording("Cost per Lead is ₹106 while Leads worsened 2 months in a row.") == []
    assert wording("Leads worsened 2 months in a row and Ad Spend rose 3 months in a row.") == []
    (bad,) = wording("Leads worsened 2 months in a row and Total Orders slid 2 months in a row.")
    assert "Total Orders has no run_of_months" in bad
    (bad,) = wording("Ad Spend rose for 2 months in a row while Leads worsened 2 months in a row.")
    assert "Ad Spend is 3 months in the input, not 2 months" in bad


def test_a_section_prefers_its_own_department_kpis():
    s = "Cancelled orders are 97, improving 2 months in a row."
    assert wording(s, where="sections.Production") == []                  # Production's 'Cancelled'
    assert "Cancelled Orders has no run_of_months" in wording(s, where="sections.Amazon")[0]


def test_a_name_is_also_found_without_its_bracket():
    # the live Gemini false positive: "leads worsening 2 months in a row" was put on Cost per lead
    inp = {"departments": [{"department": "Social", "kpis": [
        {"kpi": "Leads (messages)", "better_when": "higher", "run_of_months": "getting worse for 2 months"},
        {"kpi": "Cost per lead", "better_when": "lower"},
        {"kpi": "Shipping cost", "better_when": "lower"},
        {"kpi": "Shipping cost (domestic)", "better_when": "lower", "run_of_months": "getting better for 3 months"}]}]}
    ok = ["Cost per lead rose to ₹106, with leads worsening 2 months in a row.",
          "Investigate rising cost per lead (₹106) and lead generation worsening 2 months in a row."]
    assert ai.check_wording({"top_priorities": ok}, inp) == []
    # "Shipping cost" is a KPI of its own: it never stands for "Shipping cost (domestic)"
    (bad,) = ai.check_wording({"overall_summary": "Shipping cost improved 3 months in a row."}, inp)
    assert "Shipping cost has no run_of_months" in bad


def test_a_trend_phrase_may_describe_the_kpi_named_after_it():
    # the live Gemini false positive: "a 6-month high ad spend" was put on Leads
    s = "Investigate the drop in Leads to 2,589 (worsening 2 months in a row) alongside a 6-month high Ad Spend of ₹2,74,013."
    assert wording(s) == []
    (bad,) = wording("Leads fell 2 months in a row alongside a 6-month low Ad Spend.")      # Ad Spend is a high
    assert "Leads" in bad
    (bad,) = wording("Leads fell 3 months in a row alongside a 6-month high Ad Spend.")     # Leads is 2 months
    assert "Leads" in bad


def test_an_n_month_high_is_not_read_as_the_run_count():
    # the live Gemini false positive: "a 6-month high ... 5 months in a row" was read as momentum 6
    inp = {"departments": [{"department": "Store", "kpis": [
        {"kpi": "Conversion rate", "better_when": "higher", "six_months": "6-month high",
         "record": "best month on record", "run_of_months": "getting better for 5 months"}]}]}
    ok = "Conversion rate reached 43.9%, a 6-month high and best month on record, improving 5 months in a row."
    assert ai.check_wording({"overall_summary": ok}, inp) == []
    (bad,) = ai.check_wording({"overall_summary": "Conversion rate is up, a 6-month high, improving 4 months in a row."}, inp)
    assert "5 months in the input, not 4 months" in bad


def test_the_n_of_an_n_month_high_must_match_the_input():
    inp = {"departments": [{"department": "Production", "kpis": [
        {"kpi": "Jobs in progress", "better_when": "lower", "six_months": "4-month high"}]}]}
    assert ai.check_wording({"overall_summary": "Jobs in progress hit a 4-month high."}, inp) == []
    (bad,) = ai.check_wording({"overall_summary": "Jobs in progress hit a 6-month high."}, inp)
    assert "has a 4-month high / low in the input, not 6-month high" in bad


def test_a_trend_word_before_any_kpi_name_is_checked_against_that_departments_kpis():
    # the live Gemini false positive: "highest on record" is about the chats (not named as the KPI),
    # not about the first KPI named after it
    ok = "Social reached more people (best month on record) while Total Orders fell to 12."
    assert wording(ok) == []
    assert wording("Answered more chats (best month on record), yet Total Orders fell.", where="sections.Social") == []
    (bad,) = wording("Production had its best month on record, while Cancelled fell to 9.")
    assert "before any KPI is named" in bad and "of Production" in bad
    (bad,) = wording("Amazon was getting worse 4 months in a row and Cancelled Orders were 9.")
    assert "before any KPI is named" in bad


def wrong_trend(data):
    a = answer()
    a["sections"]["Shop"]["needs_attention"] = ["Store Sales has been getting worse 2 months in a row (-32.3%)."]
    return a


def test_wrong_trend_is_retried_once_naming_the_sentence(data, tmp_path):
    fb, prompts = run_seq(data, [wrong_trend(data), answer()], tmp_path)
    assert fb["source"] == "gemini (gemini-3.5-flash-lite)" and fb["ai_attempts"] == 2
    assert "Store Sales has been getting worse 2 months in a row (-32.3%)." in prompts[1]
    assert "only for numbers whose input has a run_of_months value" in prompts[1]
    assert len(fb["ai_retry_reasons"]) == 1 and "Store Sales has no run_of_months" in fb["ai_retry_reasons"][0]


def test_target_talk_is_retried_then_falls_back_to_rules(data, tmp_path):
    a = answer(top_priorities=["Store Sales missed its target."])
    fb, prompts = run_seq(data, [a, answer()], tmp_path)
    assert fb["source"].startswith("gemini") and "never write \"target\"" in prompts[1]
    fb, prompts = run_seq(data, [a, a], tmp_path)
    assert fb["source"] == "rules" and "there are no targets" in fb["fallback_reason"]
    assert "after one retry" in fb["fallback_reason"]


def test_wrong_trend_twice_falls_back_to_rules(data, tmp_path):
    fb, prompts = run_seq(data, [wrong_trend(data), wrong_trend(data)], tmp_path)
    assert len(prompts) == 2 and fb["source"] == "rules"
    assert "trend the input doesn't support" in fb["fallback_reason"] and "after one retry" in fb["fallback_reason"]
    assert "Store Sales has been getting worse" in fb["fallback_reason"]


def test_correct_trend_from_the_input_is_accepted(data):
    inp = ai.build_input(data, analyze_period(data, 2, 2, "prev"))
    att = next(k for d in inp["departments"] for k in d["kpis"] if k["kpi"] == "Attrition %")
    assert att["run_of_months"] == "getting better for 2 months"
    a = answer()
    a["sections"]["HR"]["went_well"] = ["Attrition % is 8.1%, improving 2 months in a row."]
    fb, prompts = run_seq(data, [a])
    assert fb["source"].startswith("gemini") and len(prompts) == 1


def test_the_prompt_has_no_targets_and_reserves_trend_words():
    assert "ONLY\n  about a number whose input has a run_of_months value" in ai.SYSTEM
    assert "6-month high" in ai.SYSTEM and "There are no targets" in ai.SYSTEM
    assert "Never write \"target\", \"goal\", \"on track\", \"off track\" or\n  \"missed\"" in ai.SYSTEM
    assert "never name staff" in ai.SYSTEM


def test_a_department_name_is_not_read_as_a_kpi_name():
    # the live Gemini false positive: "Store Sales (POS)" was read as the KPI "Store sales (₹)"
    inp = {"departments": [
        {"department": "Store Sales (POS)", "kpis": [
            {"kpi": "Walk-ins", "better_when": "higher", "six_months": "6-month low"},
            {"kpi": "Store sales (₹)", "better_when": "higher"}]},
        {"department": "Amazon", "kpis": [{"kpi": "Amazon orders", "better_when": "higher"}]}]}
    ok = "Walk-ins in Store Sales (POS) are at a 6-month low of 1,132."
    assert ai.check_wording({"top_priorities": [ok]}, inp) == []
    (bad,) = ai.check_wording({"top_priorities": ["Store sales hit a 6-month low."]}, inp)   # the KPI itself
    assert "no high, low or record is marked in the input for Store sales" in bad
    (bad,) = ai.check_wording({"top_priorities": ["Amazon orders hit a 6-month low."]}, inp)
    assert "Amazon orders" in bad


# ---------- plain words ----------
@pytest.mark.parametrize("sentence, word", [
    ("Walk-ins are below their usual level.", "usual level"),
    ("Leads lost momentum.", "momentum"),
    ("Sales are not settled yet.", "settled"),
    ("Against the baseline, chats rose.", "baseline"),
    ("Stw conv fell.", "stw"),
    ("Net total db fell.", "db"),
    ("Three KPIs got worse.", "KPIs"),
])
def test_jargon_is_rejected(sentence, word):
    (bad,) = wording(sentence)
    assert "use plain words" in bad and word.lower() in bad.lower()


def test_the_prompt_asks_for_plain_words_and_the_two_new_lists():
    for word in ("in_30_seconds", "act_on", "compared with the last 3 months"):
        assert word in ai.SYSTEM, word
    assert "usual level" in ai.SYSTEM and "never" in ai.SYSTEM.lower()          # quoted as a word to avoid


# ---------- the provider is busy: wait and retry, then the rules ----------
def busy_caller(statuses):
    calls = []

    def call(system, prompt, schema, env):
        calls.append(prompt)
        st = statuses.pop(0)
        if st:
            raise ai.BusyError(f"gemini: HTTP {st}: The model is overloaded")
        return json.dumps(answer())
    return call, calls


def test_busy_provider_is_retried_after_30_60_and_120_seconds(data):
    call, calls = busy_caller([503, 429, 0])
    waits, log = [], []
    fb = ai.build(data, env={"FEEDBACK_PROVIDER": "gemini"}, callers={"gemini": call},
                  sleep=waits.append, log=log.append)
    assert fb["source"].startswith("gemini") and waits == [30, 60] and len(calls) == 3
    assert len(log) == 2 and "503" in log[0] and "30" in log[0] and "429" in log[1] and "60" in log[1]
    assert len(fb["ai_busy_retries"]) == 2


def test_still_busy_after_3_retries_falls_back_to_rules(data):
    call, calls = busy_caller([503, 503, 503, 503])
    waits, log = [], []
    fb = ai.build(data, env={"FEEDBACK_PROVIDER": "gemini"}, callers={"gemini": call},
                  sleep=waits.append, log=log.append)
    assert waits == [30, 60, 120] and len(calls) == 4 and len(log) == 4
    assert fb["source"] == "rules" and "503" in fb["fallback_reason"]


def test_other_errors_are_not_retried_as_busy(data):
    waits = []

    def call(system, prompt, schema, env):
        raise ai.FeedbackError("gemini: HTTP 401: bad key")
    fb = ai.build(data, env={"FEEDBACK_PROVIDER": "gemini"}, callers={"gemini": call}, sleep=waits.append)
    assert waits == [] and fb["source"] == "rules"


def test_http_503_and_429_raise_busy(monkeypatch):
    for st in (503, 429):
        monkeypatch.setattr(ai.requests, "post", lambda url, st=st, **kw: FakeResp(st, {"error": {"message": "busy"}}))
        with pytest.raises(ai.BusyError):
            ai.call_gemini("s", "p", {}, {"GEMINI_API_KEY": "k"})


def test_the_3_month_comparison_is_not_read_as_a_run_of_months():
    # the live Gemini false positive: "the 3-month average ... getting worse for 2 months" was read as 3 months
    ok = ("Leads fell to 2,589, worse than usual compared with the 3-month average of 3,156 and getting worse "
          "for 2 months.")
    assert wording(ok) == []
    assert wording("Leads are lower than the last 3 months, getting worse 2 months in a row.") == []
    (bad,) = wording("Leads fell, compared with the 3-month average, getting worse for 3 months.")
    assert "2 months in the input, not 3 months" in bad
