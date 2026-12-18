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
    (json.dumps({"overall_summary": "x"}), "wrong keys"),
    (json.dumps(answer(sections={"Shop": answer()["sections"]["Shop"]})), "one entry per department"),
    (json.dumps(answer(action_plan=[{"priority": "Urgent", "department": "Shop", "action": "a", "owner": "o"}])),
     "High, Medium or Low"),
    (json.dumps(answer(top_priorities="one string")), "list of strings"),
])
def test_bad_json_or_shape_falls_back(data, raw, why):
    fb, _ = run(data, raw)
    assert fb["source"] == "rules" and why in fb["fallback_reason"]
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
    assert hr["kpis"][0]["streak"] == "better 2 months in a row; on target 2 months in a row"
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
