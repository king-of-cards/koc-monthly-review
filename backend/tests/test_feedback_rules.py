"""Rule-based feedback: direction words, better/worse, and which KPIs may be judged."""
import pytest

from koc_review.analysis.period import analyze_period
from koc_review.feedback.rules import build_feedback, describe_change, eligible


def kpi(name, values, direction="higher", fmt="number", **flags):
    return {"name": name, "page": "P", "format": fmt, "dir": direction, "combine": "sum", "target": None,
            "warn": 10, "scored": direction != "neutral", "values": values, **flags}


def data_with(*kpis):
    return {"months_full": ["October 2026", "November 2026"], "depts": [
        {"name": "D", "owner": "Owner", "kpis": list(kpis)}]}


def feedback(*kpis):
    d = data_with(*kpis)
    return build_feedback(d, analyze_period(d, 1, 1, "prev"))


@pytest.mark.parametrize("direction,values,expected", [
    ("higher", [100, 150], "K rose 50.0% to 150 (better)"),
    ("higher", [100, 50], "K fell 50.0% to 50 (worse)"),
    ("lower", [100, 150], "K rose 50.0% to 150 (worse)"),
    ("lower", [100, 50], "K fell 50.0% to 50 (better)"),
    ("neutral", [100, 150], "K rose 50.0% to 150"),
    ("neutral", [100, 50], "K fell 50.0% to 50"),
])
def test_direction_and_judgement_are_separate(direction, values, expected):
    d = data_with(kpi("K", values, direction))
    r = analyze_period(d, 1, 1, "prev")["depts"][0]["kpis"][0]
    assert describe_change(d["depts"][0]["kpis"][0], r) == expected


def test_lower_is_better_kpi_that_went_up_is_reported_as_rose_and_worse():
    fb = feedback(kpi("Ad Spend", [89_643, 274_013], "lower", "currency"))
    att = fb["sections"]["D"]["needs_attention"]
    assert att == ["Ad Spend rose 205.7% to ₹2,74,013 (worse)."]
    assert "Biggest decline vs the previous period: D · Ad Spend rose 205.7% to ₹2,74,013 (worse)." \
        in fb["cross_department_insights"]
    assert not any("fell" in x for x in att + fb["cross_department_insights"])


def test_lower_is_better_kpi_that_went_down_went_well():
    fb = feedback(kpi("Cost per Lead", [120, 100], "lower", "currency"))
    assert fb["sections"]["D"]["went_well"] == ["Cost per Lead fell 16.7% to ₹100 (better)."]


@pytest.mark.parametrize("flags,state_word", [
    ({"confirm": True}, "to confirm"), ({"info": True}, "info"), ({"unavailable": True}, "no source"),
    ({"error": "measure fails"}, "error"), ({"hidden": True}, "hidden"),
])
def test_unjudgeable_kpis_stay_out_of_the_feedback(flags, state_word):
    k = kpi("Quantity Difference", [100, 10], **flags)
    d = data_with(k)
    res = analyze_period(d, 1, 1, "prev")
    assert not eligible(k, res["depts"][0]["kpis"][0]), state_word
    fb = build_feedback(d, res)
    sec = fb["sections"]["D"]
    judged = sec["went_well"] + sec["needs_attention"] + fb["cross_department_insights"]
    assert not any("Quantity Difference" in x for x in judged), judged


def test_unjudgeable_kpi_with_no_data_is_not_listed_as_no_data():
    fb = feedback(kpi("Abandoned Carts", [None, None], confirm=True), kpi("Bills", [None, None]))
    no_data = [x for x in fb["cross_department_insights"] if x.startswith("No data")]
    assert no_data == ["No data this period (1): D · Bills."]
    assert fb["sections"]["D"]["recommendations"] == ["Confirm Abandoned Carts against Power BI before it is scored."]


def test_neutral_kpis_are_not_movers_and_get_no_good_bad_words():
    fb = feedback(kpi("Shipments", [100, 200], "neutral"))
    sec = fb["sections"]["D"]
    assert sec["went_well"] == [] and sec["needs_attention"] == []
    assert not any("Shipments" in x for x in fb["cross_department_insights"])


def test_error_kpi_gets_a_fix_action_but_no_judgement():
    fb = feedback(kpi("Pincodes", [None, None], error="Integer vs Text"))
    assert fb["sections"]["D"]["needs_attention"] == []
    assert fb["action_plan"] == [{"priority": "Low", "department": "D",
                                  "action": "Fix the Power BI source for Pincodes.", "owner": "Owner"}]


def test_not_settled_kpis_are_not_judged():
    k = kpi("Delivered %", [100, 40], target=100, settled_to=0)
    fb = feedback(k)
    sec = fb["sections"]["D"]
    assert sec["needs_attention"] == [] and sec["went_well"] == []
    assert not any("Delivered %" in x for x in fb["cross_department_insights"])
    assert eligible(k, {"state": "not_settled"}) is False


def test_verified_kpis_marked_confirm_ask_for_a_target_not_a_check():
    fb = feedback(kpi("In Progress", [10, 60], "lower", confirm=True, verified=True),
                  kpi("Pending", [1, 2], confirm=True))
    assert "1 KPI is still to be confirmed against Power BI" in fb["overall_summary"]
    assert "1 waits for an agreed target before scoring" in fb["overall_summary"]
    recs = fb["sections"]["D"]["recommendations"]
    assert "Agree a target for In Progress with Owner before it is scored." in recs
    assert "Confirm Pending against Power BI before it is scored." in recs


def test_department_line_says_what_the_score_rests_on():
    fb = feedback(kpi("A", [1, 2], target=1))
    assert fb["sections"]["D"]["summary"].startswith("Health 100/100 (1 of 1 = 100; based on 1 KPI, low confidence)")
    fb = feedback(*[kpi(n, [1, 2], target=1) for n in "ABC"])
    assert fb["sections"]["D"]["summary"].startswith("Health 100/100 (3 of 3 = 100; based on 3 KPIs)")
