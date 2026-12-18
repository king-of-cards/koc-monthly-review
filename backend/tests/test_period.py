"""Period analysis: combine rules, null handling, states, points, score working, comparisons."""
import pytest

from koc_review.analysis.period import (
    analyze_kpi, analyze_period, compare_range, js_round, period_target, period_value,
    score, score_text, state,
)


def kpi(**kw):
    base = {"name": "K", "combine": "sum", "dir": "higher", "target": None, "warn": 10,
            "scored": True, "values": None}
    base.update(kw)
    return base


# ---- combine rules -------------------------------------------------------------------------

def test_sum_average_last_skip_missing_months():
    v = [10, None, 30, 20]
    assert period_value(kpi(values=v), 0, 3) == {"value": 60, "have": 3, "n": 4}
    assert period_value(kpi(values=v, combine="average"), 0, 3)["value"] == 20
    assert period_value(kpi(values=v, combine="last"), 0, 3)["value"] == 20
    assert period_value(kpi(values=[1, 2, None], combine="last"), 0, 2)["value"] == 2


def test_ratio_is_sum_of_numerators_over_sum_of_denominators():
    k = kpi(combine="ratio", num=[1, 3, None], den=[10, 10, 5])
    # month 2 has no numerator, so its denominator is left out too
    assert period_value(k, 0, 2) == {"value": 0.2, "have": 2, "n": 3}


def test_missing_data_is_none_never_zero():
    assert period_value(kpi(values=[None, None]), 0, 1)["value"] is None
    assert period_value(kpi(values=None), 0, 1)["value"] is None
    assert period_value(kpi(combine="ratio", num=[0], den=[0]), 0, 0)["value"] is None
    assert period_value(kpi(combine="ratio", num=None, den=[4]), 0, 0)["value"] is None
    # months outside the data (before the first month) are missing, not 0
    assert period_value(kpi(values=[5]), -3, -1)["value"] is None
    # a real 0 stays 0
    assert period_value(kpi(values=[0, None]), 0, 1)["value"] == 0


def test_sum_target_scales_with_months_that_have_data():
    k = kpi(values=[10, None, 10], target=8)
    assert period_target(k, period_value(k, 0, 2)) == 16
    k = kpi(values=[10, None, 10], target=8, combine="average")
    assert period_target(k, period_value(k, 0, 2)) == 8


# ---- states and points ---------------------------------------------------------------------

@pytest.mark.parametrize("value,target,direction,expected", [
    (100, 100, "higher", "good"),
    (95, 100, "higher", "watch"),
    (90, 100, "higher", "watch"),   # exactly at the warn line
    (89, 100, "higher", "bad"),
    (100, 100, "lower", "good"),
    (105, 100, "lower", "watch"),
    (120, 100, "lower", "bad"),
])
def test_status_against_target(value, target, direction, expected):
    k = kpi(values=[value], target=target, dir=direction)
    assert state(k, period_value(k, 0, 0)) == expected


@pytest.mark.parametrize("flags,expected", [
    ({"unavailable": True}, "no_source"),
    ({"error": "measure fails"}, "error"),
    ({"confirm": True}, "to_confirm"),
    ({"info": True}, "info"),
    ({"dir": "neutral"}, "neutral"),
    ({"scored": False}, "not_scored"),
    ({"values": [None]}, "no_data"),
    ({"target": None}, "no_target"),
])
def test_flagged_kpis_are_shown_but_never_scored(flags, expected):
    k = kpi(**{"values": [50], "target": 100, **flags})
    r = analyze_kpi(k, 0, 0, "prev")
    assert r["state"] == expected
    assert r["points"] is None
    assert score([r["state"]])["score"] is None


def test_points_and_score_working():
    sc = score(["good", "good", "watch", "bad", "good", "good", "to_confirm", "no_data"])
    assert sc == {"points": 4.5, "count": 6, "score": 75}
    assert score_text(sc) == "4.5 of 6 = 75"
    assert score_text(score(["good", "bad", "watch"])) == "1.5 of 3 = 50"
    assert score_text(score(["info"])) == "nothing scored"
    assert js_round(62.5) == 63  # half up, like Math.round


# ---- comparisons ---------------------------------------------------------------------------

def test_compare_ranges():
    assert compare_range("prev", 10, 12) == (7, 9)
    assert compare_range("prev", 5, 5) == (4, 4)
    assert compare_range("ly", 12, 14) == (0, 2)
    assert compare_range("custom", 5, 6, (1, 2)) == (1, 2)
    assert compare_range("target", 5, 6) is None


def test_comparison_with_no_data_has_no_change():
    k = kpi(values=[None, None, 40])
    r = analyze_kpi(k, 2, 2, "prev")
    assert r["value"] == 40 and r["base"] is None and r["delta_pct"] is None and r["better"] is None
    r = analyze_kpi(k, 2, 2, "ly")  # 12 months back is before the data starts
    assert r["base"] is None and r["delta_pct"] is None


def test_previous_period_change_and_direction():
    k = kpi(values=[10, 10, 15, 15], dir="lower")
    r = analyze_kpi(k, 2, 3, "prev")
    assert (r["value"], r["base"], r["delta_pct"], r["better"]) == (30, 20, 50.0, -50.0)
    assert analyze_kpi(kpi(values=[1, 2], dir="neutral"), 1, 1, "prev")["better"] is None


def test_compare_to_target():
    k = kpi(values=[80, 90], target=100, combine="average")
    r = analyze_kpi(k, 0, 1, "target")
    assert r["base"] == 100 and r["delta_pct"] == -15.0 and r["base_state"] is None


def test_analyze_period_scores_and_counts():
    data = {"depts": [
        {"name": "A", "kpis": [kpi(name="a1", values=[100, 100], target=100),
                               kpi(name="a2", values=[50, 95], target=100),
                               kpi(name="a3", values=[1, 2], confirm=True)]},
        {"name": "B", "kpis": [kpi(name="b1", values=[None, None], target=5)]},
    ]}
    res = analyze_period(data, 1, 1, "prev")
    a, b = res["depts"]
    assert a["score"] == {"points": 1.5, "count": 2, "score": 75}
    assert a["base_score"] == {"points": 1.0, "count": 2, "score": 50}  # Jan: good + bad
    assert b["score"]["score"] is None and b["counts"]["no_data"] == 1
    assert res["score"]["score"] == 75
    assert res["counts"]["to_confirm"] == 1
    assert res["compare_range"] == (0, 0)
