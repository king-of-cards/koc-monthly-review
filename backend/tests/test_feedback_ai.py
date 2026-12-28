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
                {"name": "HR", "owner": "HR head", "kpis": [kpi("Staff leaving %", [0.1, 0.09, 0.081], "lower", "percent",
                                                                combine="average")],
                 "breakdowns": []},
            ]}


def answer(**over):
    fb = {
        "in_30_seconds": ["Our stores sold less: ₹83.9 L in November, down from ₹1.24 Cr in October.",
                          "Fewer staff left: 8.1% of the team, down from 9% in October."],
        "went_well": ["HR · Fewer staff left: 8.1% of the team in November, down from 9% in October."],
        "needs_work": [{"text": "Shop · Our stores sold less: ₹83.9 L.", "action": "Ask why fewer people bought."},
                       {"text": "Shop · Fewer orders were delivered: 46 out of every 100, down from 60 in October.",
                        "action": "Find out why fewer orders were delivered."}],
        "sections": {
            "Shop": {"went_well": [], "needs_work": [{"text": "Our stores sold less: ₹83.9 L.", "action": "Check footfall."},
                                                     {"text": "Fewer orders were delivered: 46 out of every 100.",
                                                      "action": "Check the courier."}]},
            "HR": {"went_well": ["Fewer staff left: 8.1% of the team."], "needs_work": []},
        },
        "this_month_only": {
            "in_30_seconds": ["Our stores sold ₹83.9 L in November.", "8.1% of the team left in November."],
            "sections": {"Shop": {"this_month": ["Our stores sold ₹83.9 L in November."]},
                         "HR": {"this_month": ["8.1% of the team left in November."]}},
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
    assert fb["format"] == 4 and fb["period"] == "November 2026" and fb["compared_with"] == "October 2026"
    for key in ("in_30_seconds", "went_well", "needs_work"):
        assert fb[key] == answer()[key], key
    # data to fix is a fact list, not judgement: it always comes from the rules
    assert fb["data_to_fix"] == rules_fb(data)["data_to_fix"] == []      # to confirm: on the badge, not here
    assert fb["this_month_only"]["in_30_seconds"] == answer()["this_month_only"]["in_30_seconds"]
    assert fb["this_month_only"]["sections"]["HR"]["this_month"] == ["8.1% of the team left in November."]
    assert fb["sections"]["Shop"]["data_to_fix"] == rules_fb(data)["sections"]["Shop"]["data_to_fix"]
    assert fb["ai_fixes"] == []
    assert fb["overall_summary"] == " ".join(answer()["in_30_seconds"])
    assert set(seen["schema"]["properties"]["sections"]["properties"]) == {"Shop", "HR"}
    assert "Use only the numbers in the input" in seen["system"]
    # data housekeeping is a fact list, not judgement: it always comes from the rules
    assert [g["key"] for g in fb["housekeeping"]] == ["confirm"]
    assert fb["housekeeping"][0]["items"] == ["Shop · Returns is 5, but this new number still has to be checked against Power BI."]
    assert fb["sections"]["Shop"]["housekeeping"][0]["items"] == ["Returns is 5, but this new number still has to be checked against Power BI."]
    assert fb["sections"]["HR"]["housekeeping"] == []
    assert fb["sections"]["Shop"]["needs_work"] == answer()["sections"]["Shop"]["needs_work"]


def test_invented_number_falls_back_to_rules(data):
    bad = answer(needs_work=[{"text": "Delivered % could reach 72.5% next month.", "action": "Push."}])
    fb, _ = run(data, bad)
    assert fb["source"] == "rules"
    assert "not in the input" in fb["fallback_reason"] and "'72.5%' in needs_work[0].text" in fb["fallback_reason"]
    # a calculated number (Oct + Nov sales = ₹2.08 crore) is caught the same way
    fb, _ = run(data, answer(in_30_seconds=["Sales over two months came to ₹2.08 crore."]))
    assert fb["source"] == "rules" and "2.08 crore" in fb["fallback_reason"]


@pytest.mark.parametrize("raw,why", [
    ("not json at all", "not valid JSON"),
    (json.dumps([1, 2]), "not a JSON object"),
    (json.dumps({"verdict": "fine"}), "has none of"),
    (json.dumps(answer(sections=["Shop"])), "sections must be an object"),
    (json.dumps(answer(needs_work=["a plain string"])), "must be {text, action}"),
    (json.dumps(answer(went_well="one string")), "went_well must be a list"),
])
def test_bad_json_or_shape_falls_back(data, raw, why):
    fb, _ = run(data, raw)          # the same bad answer twice: retried once, then the rules
    assert fb["source"] == "rules" and why in fb["fallback_reason"] and "after one retry" in fb["fallback_reason"]
    assert fb["in_30_seconds"] and isinstance(fb["sections"], dict)   # the rule-based feedback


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
    assert "Meena" not in text and "9876543210" not in text and '"Staff"' not in text   # people tables never sent
    assert "Andheri" in text                                            # branches are fine
    for word in ("target", "points", "score", "on track", "off track"):
        assert word not in text.lower().replace("there are no targets", ""), word
    shop = inp["departments"][0]
    assert shop["summary"] == "0 better · 0 about the same · 2 worse"
    assert shop["verdict"] == "Worse, nothing better"
    sales = shop["kpis"][0]
    assert sales["value"] == "₹83.9 L" and sales["comparison_month_value"] == "₹1.24 Cr"     # as the card shows it
    assert sales["change"] == "-32%" and sales["trend"] == "Worse"
    assert sales["what_it_means"] == "What Store Sales means."
    assert sales["highest_in_last_6_months"] == "₹1.24 Cr (October 2026)"
    assert sales["lowest_in_last_6_months"] == "₹83.9 L (November 2026)"
    assert sales["plain_sentence"] == ("Store Sales went down to ₹83.9 L in November, from ₹1.24 Cr in October. "
                                       "That's the lowest since September.")
    assert sales["this_month_sentence"] == "In November, store Sales came to ₹83.9 L."      # no highs or lows
    assert sales["card_context"] == "That's the lowest since September."
    assert shop["kpis"][1]["out_of_every_100"] == "46" and shop["kpis"][1]["value"] == "46%"
    assert "six_months" not in sales and "flags" not in sales          # under 6 months of data: no "6-month low"
    assert sales["high_low_since"].startswith("lowest since ")
    assert "same_month_last_year" not in sales                                 # no data a year ago
    ret = shop["kpis"][2]
    assert ret["not_judged_because"] == "To confirm"
    hr = inp["departments"][1]
    assert hr["trust"] == "0 of 1 number match Power BI"
    assert hr["kpis"][0]["rising_or_falling"] == "falling for 2 months (every month since September)"   # 10% -> 9% -> 8.1%
    assert hr["kpis"][0]["trend"] == "Better"
    assert "rising_or_falling" not in shop["kpis"][0]                         # Store Sales went up then down
    assert inp["period"] == "November 2026" and inp["compared_with"] == "October 2026"
    assert inp["overall"]["summary"] == "1 better · 0 about the same · 2 worse"
    for word in ("usual", "average", "momentum", "baseline", "settled", "3-month average", "record"):
        assert word not in text.replace("no averages", ""), word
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
    assert store["staff"] == ("Among store executives with enough customers, the best turned 50 out of every 100 "
                              "visitors into buyers. The middle one turned 25 and the lowest 20.")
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


def test_missing_lists_are_taken_from_the_rules(data):
    a = answer(data_to_fix=["Verify trust counts across departments."])     # not the AI's to write
    del a["went_well"]
    del a["sections"]["HR"]["went_well"]
    fb, prompts = run_seq(data, [a])
    rules = rules_fb(data)
    assert fb["source"] == "gemini (gemini-3.5-flash-lite)" and len(prompts) == 1
    assert fb["went_well"] == rules["went_well"] and fb["data_to_fix"] == rules["data_to_fix"]
    assert fb["sections"]["HR"]["went_well"] == rules["sections"]["HR"]["went_well"]
    assert fb["sections"]["Shop"]["needs_work"] == a["sections"]["Shop"]["needs_work"]    # the AI's own text kept
    assert fb["ai_fixes"] == ["ignored unknown key 'data_to_fix'", "went_well missing: rule-based went_well used",
                              "sections['HR'].went_well missing: rule-based went_well used"]


def test_no_item_limit_a_number_the_ai_left_out_gets_the_rule_based_line(data):
    a = answer(needs_work=[{"text": "Shop · Fewer orders were delivered: 46 out of every 100.", "action": "Check deliveries."}])
    a["sections"]["Shop"]["needs_work"] = []
    fb, _ = run_seq(data, [a])
    rules = rules_fb(data)
    sales = next(x for x in rules["needs_work"] if "Store Sales" in x["text"])
    assert fb["needs_work"] == [sales] + a["needs_work"]          # in order of importance: Store Sales first
    assert fb["sections"]["Shop"]["needs_work"] == rules["sections"]["Shop"]["needs_work"]
    assert fb["ai_fixes"] == ["needs_work: 1 number(s) not mentioned by the AI, rule-based line(s) added",
                              "sections['Shop'].needs_work: 2 number(s) not mentioned by the AI, rule-based line(s) added",
                              "needs_work put in order of importance"]
    # a number named another way but with its value as written counts as mentioned
    a["needs_work"].append({"text": "Shop · Shop income fell to ₹83.9 L.", "action": "Check."})
    fb, _ = run_seq(data, [a])
    assert len(fb["needs_work"]) == 2


def test_an_item_about_a_number_that_is_not_judged_is_dropped(data):
    data["depts"][0]["kpis"].append(kpi("Ad spend", [100_000, 107_742, 274_013], "neutral", fmt="currency"))
    a = answer(needs_work=[{"text": "Shop · Ad spend rose to ₹2.7 L from ₹1.1 L.", "action": "Review ad spend."},
                           {"text": "Delivered % fell to 46% while Ad spend rose.", "action": "Check deliveries."},
                           {"text": "Store Sales fell.", "action": "Check."}])
    a["sections"]["Shop"]["went_well"] = ["Ad spend rose to ₹2.7 L."]
    fb, _ = run_seq(data, [a])
    assert fb["source"].startswith("gemini")
    assert [x["text"] for x in fb["needs_work"]] == ["Store Sales fell.", "Delivered % fell to 46% while Ad spend rose."]
    assert fb["sections"]["Shop"]["went_well"] == []
    assert fb["ai_fixes"] == ["needs_work[0]: Ad spend is not judged (more / less only): item dropped",
                              "sections['Shop'].went_well[0]: Ad spend is not judged (more / less only): item dropped",
                              "needs_work put in order of importance"]


def test_missing_section_takes_the_rule_based_section(data):
    a = answer()
    del a["sections"]["HR"]
    a["sections"]["Marketing"] = {"went_well": ["Invented department."]}
    fb, _ = run_seq(data, [a])
    rules = rules_fb(data)
    lists = ("went_well", "needs_work", "data_to_fix")         # data_to_fix: always the rules
    assert {k: fb["sections"]["HR"][k] for k in lists} == {k: rules["sections"]["HR"][k] for k in lists}
    assert set(fb["sections"]) == {"Shop", "HR"}
    assert "sections['HR'] missing: rule-based section used" in fb["ai_fixes"]
    assert "sections['Marketing'] is not a department: ignored" in fb["ai_fixes"]
    # and with no sections at all, every section comes from the rules
    a = answer()
    del a["sections"]
    fb, _ = run_seq(data, [a])
    assert fb["sections"]["Shop"]["needs_work"] == rules["sections"]["Shop"]["needs_work"]
    assert fb["ai_fixes"] == ["sections missing: rule-based sections used"]


def test_invalid_json_is_retried_once_with_the_reason(data, tmp_path):
    fb, prompts = run_seq(data, ['{"in_30_seconds": ["November 2026', answer()], tmp_path)
    assert fb["source"] == "gemini (gemini-3.5-flash-lite)" and fb["ai_attempts"] == 2
    assert len(prompts) == 2 and "could not be used" not in prompts[0]
    assert "Your previous answer could not be used: answer is not valid JSON" in prompts[1]
    saved = json.loads((tmp_path / "2026-11-ai-response.json").read_text(encoding="utf-8"))
    assert saved["provider"] == "gemini" and saved["model"] == "gemini-3.5-flash-lite"
    assert [x["attempt"] for x in saved["attempts"]] == [1, 2]
    assert saved["attempts"][0]["response"] == '{"in_30_seconds": ["November 2026'
    assert "not valid JSON" in saved["attempts"][0]["error"] and "error" not in saved["attempts"][1]
    assert fb["ai_response_file"] == str(tmp_path / "2026-11-ai-response.json")


def test_still_invalid_after_the_retry_falls_back(data, tmp_path):
    fb, prompts = run_seq(data, ["nope", "still nope"], tmp_path)
    assert len(prompts) == 2 and fb["source"] == "rules"
    assert fb["fallback_reason"].startswith("answer is not valid JSON") and "after one retry" in fb["fallback_reason"]
    saved = json.loads((tmp_path / "2026-11-ai-response.json").read_text(encoding="utf-8"))
    assert [x["response"] for x in saved["attempts"]] == ["nope", "still nope"]


def test_invented_number_is_rejected_without_a_retry_even_when_gaps_are_filled(data, tmp_path):
    a = answer(went_well=["Delivered % could reach 72.5% next month."])
    del a["sections"]["HR"]
    fb, prompts = run_seq(data, [a, answer()], tmp_path)
    assert len(prompts) == 1 and fb["source"] == "rules"
    assert "'72.5%' in went_well[0]" in fb["fallback_reason"]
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
    assert s["type"] == "OBJECT" and set(s["required"]) == {"in_30_seconds", "went_well", "needs_work", "sections",
                                                             "this_month_only"}
    only = s["properties"]["this_month_only"]
    assert only["required"] == ["in_30_seconds", "sections"]
    assert only["properties"]["sections"]["properties"]["HR"]["required"] == ["this_month"]
    shop = s["properties"]["sections"]["properties"]["Shop"]
    assert shop["required"] == ["went_well", "needs_work"]
    assert shop["properties"]["went_well"] == {"type": "ARRAY", "items": {"type": "STRING"}}
    work = s["properties"]["needs_work"]["items"]
    assert work["type"] == "OBJECT" and work["required"] == ["text", "action"]
    assert "additionalProperties" not in json.dumps(s)
    assert "secret-key" not in json.dumps(seen["body"])                # the key only travels in the header


# ---------- wording: no target talk; trend claims must match the input ----------
INP = {"departments": [
    {"department": "Social", "kpis": [
        {"kpi": "Leads", "better_when": "higher", "rising_or_falling": "falling for 2 months"},
        {"kpi": "Cost per Lead", "better_when": "lower", "six_months": "6-month high", "high_low_since": "highest since March 2026"},
        {"kpi": "Ad Spend", "better_when": "neither", "rising_or_falling": "rising for 3 months",
         "six_months": "6-month high"},
        {"kpi": "Total Orders", "better_when": "higher"},
        {"kpi": "Reach", "better_when": "higher", "six_months": "6-month high", "high_low_since": "best month on record"}]},
    {"department": "Production", "kpis": [{"kpi": "Cancelled", "better_when": "lower",
                                           "rising_or_falling": "falling for 2 months"}]},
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
    ("Ad Spend was its best month on record.", "is not judged"),
])
def test_wrong_direction_count_or_month_is_rejected(sentence, why):
    (bad,) = wording(sentence)
    assert why in bad


@pytest.mark.parametrize("sentence", [
    "Leads fell to 2,589, getting worse 2 months in a row.",
    "Leads have declined for two months in a row.",
    "Ad Spend rose 3 months in a row.",
    "Total Orders is down 35.0% from October.",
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
    assert "Total Orders has no rising_or_falling" in bad
    (bad,) = wording("Ad Spend rose for 2 months in a row while Leads worsened 2 months in a row.")
    assert "Ad Spend is 3 months in the input, not 2 months" in bad


def test_a_section_prefers_its_own_department_kpis():
    s = "Cancelled orders are 97, improving 2 months in a row."
    assert wording(s, where="sections.Production") == []                  # Production's 'Cancelled'
    assert "Cancelled Orders has no rising_or_falling" in wording(s, where="sections.Amazon")[0]


def test_a_name_is_also_found_without_its_bracket():
    # the live Gemini false positive: "leads worsening 2 months in a row" was put on Cost per lead
    inp = {"departments": [{"department": "Social", "kpis": [
        {"kpi": "Leads (messages)", "better_when": "higher", "rising_or_falling": "falling for 2 months"},
        {"kpi": "Cost per lead", "better_when": "lower"},
        {"kpi": "Shipping cost", "better_when": "lower"},
        {"kpi": "Shipping cost (domestic)", "better_when": "lower", "rising_or_falling": "falling for 3 months"}]}]}
    ok = ["Cost per lead rose to ₹106, with leads worsening 2 months in a row.",
          "Investigate rising cost per lead (₹106) and lead generation worsening 2 months in a row."]
    assert ai.check_wording({"went_well": ok}, inp) == []
    # "Shipping cost" is a KPI of its own: it never stands for "Shipping cost (domestic)"
    (bad,) = ai.check_wording({"overall_summary": "Shipping cost improved 3 months in a row."}, inp)
    assert "Shipping cost has no rising_or_falling" in bad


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
         "high_low_since": "best month on record", "rising_or_falling": "rising for 5 months"}]}]}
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
    a["sections"]["Shop"]["needs_work"] = [{"text": "Store Sales has been getting worse 2 months in a row.",
                                            "action": "Ask the Store manager."}]
    return a


def test_wrong_trend_is_retried_once_naming_the_sentence(data, tmp_path):
    fb, prompts = run_seq(data, [wrong_trend(data), answer()], tmp_path)
    assert fb["source"] == "gemini (gemini-3.5-flash-lite)" and fb["ai_attempts"] == 2
    assert "Store Sales has been getting worse 2 months in a row." in prompts[1]
    assert "only for numbers\nwhose input has a rising_or_falling value".replace("\n", " ") in prompts[1].replace("\n", " ")
    assert len(fb["ai_retry_reasons"]) == 1 and "Store Sales has no rising_or_falling" in fb["ai_retry_reasons"][0]


def test_target_talk_is_retried_then_falls_back_to_rules(data, tmp_path):
    a = answer(went_well=["Store Sales missed its target."])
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
    att = next(k for d in inp["departments"] for k in d["kpis"] if k["kpi"] == "Staff leaving %")
    assert att["rising_or_falling"] == "falling for 2 months (every month since September)"
    a = answer()
    a["sections"]["HR"]["went_well"] = [f"Fewer staff left: 8.1% of the team. {att['card_context']}"]
    fb, prompts = run_seq(data, [a])
    assert fb["source"].startswith("gemini") and len(prompts) == 1


def test_the_prompt_has_no_targets_and_reserves_trend_words():
    assert "write them ONLY as the number's card_context says them, word for word" in " ".join(ai.SYSTEM.split())
    assert "There are no targets" in ai.SYSTEM
    assert 'Never write "target", "goal", "on track", "off track" or "missed"' in " ".join(ai.SYSTEM.split())
    assert "never name staff" in ai.SYSTEM


def test_a_department_name_is_not_read_as_a_kpi_name():
    # the live Gemini false positive: "Store Sales (POS)" was read as the KPI "Store sales (₹)"
    inp = {"departments": [
        {"department": "Store Sales (POS)", "kpis": [
            {"kpi": "Walk-ins", "better_when": "higher", "six_months": "6-month low"},
            {"kpi": "Store sales (₹)", "better_when": "higher"}]},
        {"department": "Amazon", "kpis": [{"kpi": "Amazon orders", "better_when": "higher"}]}]}
    ok = "Walk-ins in Store Sales (POS) are at a 6-month low of 1,132."
    assert ai.check_wording({"went_well": [ok]}, inp) == []
    (bad,) = ai.check_wording({"went_well": ["Store sales hit a 6-month low."]}, inp)   # the KPI itself
    assert "no high, low or record is marked in the input for Store sales" in bad
    (bad,) = ai.check_wording({"went_well": ["Amazon orders hit a 6-month low."]}, inp)
    assert "Amazon orders" in bad


# ---------- plain words ----------
@pytest.mark.parametrize("sentence, word", [
    ("Walk-ins are below their usual level.", "usual level"),
    ("Walk-ins are below the average.", "average"),
    ("Walk-ins fell against the 3-month average.", "3-month"),
    ("Attrition rose to 9%.", "attrition"),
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


def test_a_numbers_own_name_may_say_average():
    inp = {"departments": [{"department": "Store", "kpis": [{"kpi": "Average order value", "better_when": "higher"},
                                                             {"kpi": "Average reply time", "better_when": "lower"}]}]}
    assert ai.check_wording({"went_well": ["Average order value rose to ₹2,100.", "Average reply time fell."]}, inp) == []
    (bad,) = ai.check_wording({"went_well": ["Average order value rose above the average."]}, inp)
    assert "use plain words" in bad


def test_the_prompt_asks_for_plain_words_and_the_three_lists():
    for word in ("in_30_seconds", "went_well", "needs_work", "no averages", "compared_with"):
        assert word in ai.SYSTEM, word
    for word in ('"average"', '"usual level"', '"3-month"', '"baseline"'):
        assert word in ai.SYSTEM, word          # quoted as words to avoid
    assert "3 months" not in ai.SYSTEM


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


def test_a_6_month_high_is_not_jargon_but_a_3_month_average_is():
    assert wording("Reach hit a 6-month high.") == []
    bad = wording("Leads fell, compared with the 3-month average, getting worse for 2 months.")
    assert any("use plain words" in b and "3-month" in b for b in bad)


# ---------- the fallback model: still busy after every retry, then GEMINI_FALLBACK_MODEL, then the rules ----------
def test_a_busy_provider_hands_over_to_the_fallback_model(data):
    from koc_review.delivery.run import feedback_by
    call, calls = busy_caller([503, 503, 503, 503, 0])
    models, waits, log = [], [], []

    def gemini(system, prompt, schema, env):
        models.append(env.get("GEMINI_MODEL"))
        return call(system, prompt, schema, env)
    env = {"FEEDBACK_PROVIDER": "gemini", "GEMINI_API_KEY": "k", "GEMINI_MODEL": "main-model",
           "GEMINI_FALLBACK_MODEL": "spare-model"}
    fb = ai.build(data, env=env, callers={"gemini": gemini}, sleep=waits.append, log=log.append)
    assert models == ["main-model"] * 4 + ["spare-model"] and waits == [30, 60, 120]
    assert fb["source"] == "gemini (spare-model)" and fb["ai_model"] == "spare-model"
    assert fb["ai_fallback_model"] == "spare-model"
    assert any("trying the fallback model gemini (spare-model)" in x for x in log)
    assert feedback_by(fb) == "gemini (spare-model), the fallback model (the main model was busy)"


def test_a_busy_fallback_model_falls_back_to_the_rules(data):
    from koc_review.delivery.run import feedback_by
    call, calls = busy_caller([503] * 6)
    env = {"FEEDBACK_PROVIDER": "gemini", "GEMINI_API_KEY": "k", "GEMINI_MODEL": "main-model",
           "GEMINI_FALLBACK_MODEL": "spare-model"}
    waits = []
    fb = ai.build(data, env=env, callers={"gemini": call}, sleep=waits.append)
    assert len(calls) == 6 and waits == [30, 60, 120, 30]          # the fallback gets one wait
    assert fb["source"] == "rules" and fb["ai_model"] == "spare-model" and "503" in fb["fallback_reason"]
    assert feedback_by(fb).startswith("the built-in rules (AI not used, last tried gemini (spare-model)")


def test_without_a_fallback_model_a_busy_provider_goes_straight_to_the_rules(data):
    call, calls = busy_caller([503] * 4)
    env = {"FEEDBACK_PROVIDER": "gemini", "GEMINI_API_KEY": "k", "GEMINI_FALLBACK_MODEL": ""}
    fb = ai.build(data, env=env, callers={"gemini": call}, sleep=lambda s: None)
    assert len(calls) == 4 and fb["source"] == "rules" and "ai_fallback_model" not in fb


def test_the_fallback_model_is_listed_in_env_example():
    from koc_review.paths import REPO_DIR
    import re
    assert re.search(r"^GEMINI_FALLBACK_MODEL=[ \t]*(#.*)?$", (REPO_DIR / ".env.example").read_text(encoding="utf-8"), re.M)


# ---------- the wording check: plain sentences ----------
def test_semicolons_long_sentences_and_jargon_are_rejected():
    assert any("semicolon" in b for b in wording("Sales fell; leads rose."))
    long = " ".join(["word"] * 31) + "."
    assert any("words" in b for b in wording(long))
    assert wording(" ".join(["word"] * 30) + ".") == []
    for bad in ("This measure fell.", "The ratio rose.", "Momentum slowed.", "The KPI fell."):
        assert any("use plain words" in b for b in wording(bad)), bad
    assert wording("Parcels took 5.6 days on average from booking to delivery.") == []


def test_the_this_month_only_version_must_not_compare():
    fb = {"this_month_only": {"in_30_seconds": ["Our stores sold ₹83.9 L, down from ₹1.24 Cr in October."],
                              "sections": {"Shop": {"this_month": ["Our stores sold ₹83.9 L in November."]}}}}
    bad = ai.check_wording(fb, INP)
    assert len(bad) == 1 and "this_month_only.in_30_seconds" in bad[0]


def test_a_claim_without_the_numbers_name_is_checked_against_the_number_it_wrote(data):
    inp = ai.build_input(data, analyze_period(data, 2, 2, "prev"))

    def quick(*lines):
        return ai.check_wording({"in_30_seconds": [" ".join(lines)]}, inp)
    assert quick("Our stores sold less: ₹83.9 L in November.", "That's the lowest since September.") == []
    bad = quick("Our stores sold less: ₹83.9 L in November.", "That's the highest in 6 months.")
    assert any("Store Sales" in b and "not a high" in b for b in bad)


# ---------- feedback polish ----------
CARD_INP = {"departments": [{"department": "Store Sales (POS)", "kpis": [
    {"kpi": "Conversion rate", "better_when": "higher", "value": "44%", "out_of_every_100": "44",
     "write_share_as": "44 out of every 100", "plain_sentence": "x",
     "card_context": "That's the highest in 7 months. It has improved every month since June."},
    {"kpi": "Budget captured %", "better_when": "higher", "value": "56%", "out_of_every_100": "56",
     "write_share_as": "56 out of every ₹100", "plain_sentence": "x"}]}]}


def card(*sentences, where="in_30_seconds"):
    fb = {where: [" ".join(sentences)]} if "." not in where else \
        {"this_month_only": {"in_30_seconds": [" ".join(sentences)], "sections": {}}}
    return ai.card_problems(fb, CARD_INP)


def test_highs_lows_and_runs_must_be_the_cards_words():
    assert card("More visitors bought something: 44 out of every 100.",
                "That's the highest in 7 months. It has improved every month since June.") == []
    assert len(card("More visitors bought something.", "That's the highest in 6 months.")) == 1
    assert len(card("Conversion has risen for 5 months.")) == 1
    assert len(card("A 6-month high for conversion.")) == 1


def test_the_this_month_only_version_has_no_highs_lows_or_runs():
    bad = card("44 out of every 100 visitors bought.", "That's the highest in 7 months.", where="this_month_only.x")
    assert len(bad) == 1 and "this-month-only" in bad[0]


def test_a_money_share_is_out_of_every_rupee_100_and_no_general_action():
    assert card("We turned 56 out of every ₹100 of the budget into orders.") == []
    assert any("₹100" in b for b in card("We turned 56 out of every 100 of the budget into orders."))
    fb = {"needs_work": [{"text": "Orders fell.", "action": "Ask the Store manager what changed since October."}]}
    assert any("what changed" in b for b in ai.card_problems(fb, CARD_INP))


def test_the_input_has_card_context_share_wording_and_follow_on(data):
    data["depts"][0]["follow_on"] = [{"cause": "store_sales", "effects": ["delivered_%"], "action": "Look at footfall."}]
    inp = ai.build_input(data, analyze_period(data, 2, 2, "prev"))
    shop = next(d for d in inp["departments"] if d["department"] == "Shop")
    delivered = next(k for k in shop["kpis"] if k["kpi"] == "Delivered %")
    assert delivered["write_share_as"] == "46 out of every 100"
    assert shop["follow_on"] == [{"type": "cause", "cause": "Store Sales", "effects": ["Delivered %"], "action": "Look at footfall.",
                                  "write_as": "Store Sales went down to ₹83.9 L in November, from ₹1.24 Cr in October. "
                                              "That's the lowest since September. Because of that, delivered (46%) also fell."}]
    assert "card_context" in ai.SYSTEM and "follow_on" in ai.SYSTEM


def test_separate_ai_items_for_a_follow_on_group_are_put_back_together():
    group = {"dept": "Shop", "list": "needs_work", "text": "Walk-ins fell to 1,132. Because of that, orders (539) also fell.",
             "action": "Check footfall.", "cause": ("walk-ins", ["1,132"]), "effects": [("orders", ["539"])]}
    fb = {"went_well": [], "needs_work": [{"text": "Shop · Walk-ins fell to 1,132.", "action": "A"},
                                          {"text": "Shop · Sales fell.", "action": "B"},
                                          {"text": "Shop · Orders fell to 539.", "action": "C"}],
          "sections": {"Shop": {"went_well": [], "needs_work": [{"text": "Orders fell to 539.", "action": "C"}]}}}
    notes = ai.regroup(fb, {"_mentions": {"groups": [group]}})
    assert fb["needs_work"] == [{"text": "Shop · " + group["text"], "action": "Check footfall."},
                                {"text": "Shop · Sales fell.", "action": "B"}]
    assert fb["sections"]["Shop"]["needs_work"] == [{"text": group["text"], "action": "Check footfall."}]
    assert len(notes) == 2
    # an AI item that already groups them is kept
    fb2 = {"needs_work": [{"text": "Walk-ins fell to 1,132. Because of that, orders (539) also fell.", "action": "X"}],
           "sections": {}}
    assert ai.regroup(fb2, {"_mentions": {"groups": [group]}}) == [] and fb2["needs_work"][0]["action"] == "X"


def test_the_this_month_only_summary_is_put_in_order_of_importance():
    inp = {"departments": [{"department": "Amazon", "importance": 8, "kpis": [{"kpi": "A", "value": "14"}]},
                           {"department": "Store", "importance": 1, "kpis": [{"kpi": "W", "value": "1,132"}]},
                           {"department": "Logistics", "importance": 4, "kpis": [{"kpi": "D", "value": "5.6 days"}]}]}
    only = {"in_30_seconds": ["We got 14 orders on Amazon.", "Parcels took 5.6 days.", "1,132 people visited.",
                              "Records are being fixed."]}
    assert ai.order_by_importance(only, inp)
    assert only["in_30_seconds"] == ["1,132 people visited.", "Parcels took 5.6 days.", "We got 14 orders on Amazon.",
                                     "Records are being fixed."]


def test_a_rule_line_already_written_word_for_word_is_not_added_again():
    rules = {"went_well": [], "needs_work": [{"text": "D · Visits fell: 16 visited a store.", "action": ""}],
             "sections": {}, "_mentions": {"went_well": [], "needs_work": [("odd name", ["16%"])]}}
    fb = {"went_well": [], "needs_work": [{"text": "D · Visits fell: 16 visited a store.", "action": ""}], "sections": {}}
    assert ai.add_missing(fb, rules, {"departments": []}) == [] and len(fb["needs_work"]) == 1


def test_a_rule_line_whose_first_sentence_the_ai_wrote_is_not_added_again():
    rules = {"went_well": [], "needs_work": [{"text": "D · Visits fell to 16 out of 100. That's the lowest in 7 months.",
                                              "action": ""}],
             "sections": {}, "_mentions": {"went_well": [], "needs_work": [("odd name", ["16%"])]}}
    fb = {"went_well": [], "needs_work": [{"text": "D · Visits fell to 16 out of 100.", "action": ""}], "sections": {}}
    assert ai.add_missing(fb, rules, {"departments": []}) == [] and len(fb["needs_work"]) == 1


def test_a_win_too_small_to_list_is_marked_and_dropped_from_the_ai_lists():
    inp = {"departments": [{"department": "Shop", "kpis": [
        {"kpi": "Walk-ins not attended", "better_when": "lower", "too_small_for_went_well": True},
        {"kpi": "Orders", "better_when": "higher"}]}]}
    fb = {"went_well": ["Walk-ins not attended went down to 1.", "Orders went up to 900."], "needs_work": [],
          "sections": {"Shop": {"went_well": ["Walk-ins not attended went down to 1."], "needs_work": []}}}
    notes = ai.drop_not_judged(fb, inp)
    assert fb["went_well"] == ["Orders went up to 900."] and fb["sections"]["Shop"]["went_well"] == []
    assert len(notes) == 2 and "too little" in notes[0]


def test_ai_lists_are_put_in_order_of_importance_with_cause_groups_first():
    inp = {"departments": [
        {"department": "HR", "importance": 7, "kpis": [{"kpi": "Staff leaving %", "value": "6.9%", "headline": True}]},
        {"department": "Store", "importance": 1, "kpis": [
            {"kpi": "Walk-ins", "value": "1,132", "headline": True}, {"kpi": "Average order value", "value": "₹17,055"},
            {"kpi": "Views", "value": "7,016"}]}]}
    fb = {"went_well": [], "needs_work": [
        {"text": "HR · More staff left: 6.9%.", "action": ""},
        {"text": "Store · Our Google listing was seen less: 7,016 times.", "action": ""},
        {"text": "Store · Each buying customer spent less: ₹17,055.", "action": ""},
        {"text": "Store · Fewer people visited: 1,132. Because of that, orders (541) also fell.", "action": ""}],
        "sections": {"Store": {"went_well": [], "needs_work": [
            {"text": "Each buying customer spent less: ₹17,055.", "action": ""},
            {"text": "Fewer people visited: 1,132. Because of that, orders (541) also fell.", "action": ""}]}}}
    ai.order_by_rank(fb, inp)
    assert [x["text"].split(" · ")[1].split(":")[0] for x in fb["needs_work"]] == [
        "Fewer people visited", "Each buying customer spent less", "Our Google listing was seen less", "More staff left"]
    assert fb["sections"]["Store"]["needs_work"][0]["text"].startswith("Fewer people visited")


def test_a_together_group_written_with_because_of_that_is_replaced_by_the_rules_text():
    group = {"dept": "Shop", "list": "needs_work", "type": "together", "action": "Refresh the listing.",
             "text": "Fewer people saw our Google listing (7,016 times, down from 7,489), and fewer of those who saw it "
                     "visited a store: 16 out of 100, down from 24.",
             "cause": ("times seen", ["7,016"]), "effects": [("share", ["16%", "16 out of every 100"])]}
    fb = {"needs_work": [{"text": "Shop · Our listing was seen 7,016 times. Because of that, visits fell to 16%.",
                          "action": "X"}], "sections": {}}
    assert ai.regroup(fb, {"_mentions": {"groups": [group]}})
    assert fb["needs_work"] == [{"text": "Shop · " + group["text"], "action": "Refresh the listing."}]
