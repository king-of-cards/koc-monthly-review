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
    assert period_value(kpi(values=v), 0, 3) == {"value": 60, "have": 3, "n": 4, "settled": True}
    assert period_value(kpi(values=v, combine="average"), 0, 3)["value"] == 20
    assert period_value(kpi(values=v, combine="last"), 0, 3)["value"] == 20
    assert period_value(kpi(values=[1, 2, None], combine="last"), 0, 2)["value"] == 2


def test_ratio_is_sum_of_numerators_over_sum_of_denominators():
    k = kpi(combine="ratio", num=[1, 3, None], den=[10, 10, 5])
    # month 2 has no numerator, so its denominator is left out too
    assert period_value(k, 0, 2) == {"value": 0.2, "have": 2, "n": 3, "settled": True}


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


# ---- settle_months: the latest month isn't scored until it is old enough -------------------

def test_unsettled_month_shows_value_but_is_not_scored():
    # 4 months, settle_months 1 -> settled_to = 2: month 3 (the report month) is not settled
    k = kpi(values=[10, 12, 9, 5], target=10, settled_to=2, combine="average")
    r = analyze_kpi(k, 3, 3, "prev")
    assert r["value"] == 5 and r["state"] == "not_settled" and r["points"] is None
    assert r["base"] == 9 and r["base_state"] == "watch"     # the month before is settled: scored
    assert r["delta_pct"] == pytest.approx(-44.44, abs=0.01)
    assert analyze_kpi(k, 2, 2, "prev")["state"] == "watch"
    # a period that reaches into the unsettled month is not scored as a whole
    assert analyze_kpi(k, 1, 3, "prev")["state"] == "not_settled"
    assert analyze_kpi(k, 0, 2, "prev")["state"] == "good"


def test_unsettled_ratio_and_ordering_of_states():
    k = kpi(combine="ratio", num=[5, 3], den=[10, 10], target=0.5, settled_to=0)
    assert state(k, period_value(k, 1, 1)) == "not_settled"
    assert state(k, period_value(k, 0, 0)) == "good"
    # no data / to confirm / neutral win over "not settled"
    assert state(kpi(values=[1, None], target=1, settled_to=0), period_value(kpi(values=[1, None], settled_to=0), 1, 1)) == "no_data"
    assert state(kpi(values=[1, 2], target=1, settled_to=0, confirm=True), {"value": 2, "have": 1, "n": 1, "settled": False}) == "to_confirm"
    # no settle rule: always settled
    assert period_value(kpi(values=[1, 2]), 1, 1)["settled"] is True


def test_not_settled_kpis_are_left_out_of_the_score():
    data = {"depts": [{"name": "D", "kpis": [
        kpi(name="A", values=[10, 10], target=10),
        kpi(name="B", values=[10, 1], target=10, settled_to=0),
    ]}]}
    res = analyze_period(data, 1, 1, "prev")
    assert res["score"] == {"points": 1.0, "count": 1, "score": 100}
    assert res["counts"]["not_settled"] == 1


def test_low_confidence_below_three_scored_kpis():
    from koc_review.analysis.period import based_on, low_confidence
    assert low_confidence({"points": 1, "count": 1, "score": 100}) and low_confidence({"points": 1, "count": 2, "score": 50})
    assert not low_confidence({"points": 3, "count": 3, "score": 100})
    assert not low_confidence({"points": 0, "count": 0, "score": None}) and not low_confidence(None)
    assert based_on({"points": 1, "count": 1, "score": 100}) == "based on 1 KPI"
    assert based_on({"points": 2, "count": 4, "score": 50}) == "based on 4 KPIs"
    assert based_on({"points": 0, "count": 0, "score": None}) == ""


# ---- unreliable baselines ------------------------------------------------------------------
from koc_review.analysis.period import baseline_outlier, baseline_window  # noqa: E402

KEYS = ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]


def intl(sep=58_677.6, **kw):
    return kpi(name="Intl", dir="lower", values=[12_710, 12_162.6, sep, 20_575, 14_736.7], target=27_750,
               target_source="baseline", target_basis="avg Aug–Oct 2026", **kw)


def test_baseline_window_from_the_basis_text():
    assert baseline_window(intl(), KEYS) == [1, 2, 3]
    assert baseline_window(kpi(target_basis="avg Oct 2026"), KEYS) == [3]
    assert baseline_window(kpi(target_basis="avg Nov 2025–Jan 2026"), ["2025-11", "2025-12", "2026-01"]) == [0, 1, 2]
    assert baseline_window(kpi(target_basis="avg Jan–Mar 2025"), KEYS) == []          # months not fetched
    assert baseline_window(kpi(target_basis="agreed via targets sheet 2026-12-01"), KEYS) == []


@pytest.mark.parametrize("sep,unreliable", [(58_677.6, True), (32_737.7, True), (32_737.6, False), (15_000, False)])
def test_baseline_more_than_twice_the_median_of_the_others_is_unreliable(sep, unreliable):
    assert (baseline_outlier(intl(sep), KEYS) is not None) is unreliable


def test_unreliable_baseline_is_shown_with_zero_points_and_left_out_of_every_score():
    data = {"month_keys": KEYS, "depts": [{"name": "L", "kpis": [
        intl(), kpi(name="Days", dir="lower", values=[6, 6, 6, 6.3, 5.7], target=5.9)]}]}
    res = analyze_period(data, 4, 4, "prev")
    r = res["depts"][0]["kpis"][0]
    assert r["state"] == "baseline_unreliable" and r["points"] == 0
    assert r["value"] == 14_736.7 and r["delta_pct"] is not None and r["base_state"] == "baseline_unreliable"
    assert res["score"] == {"points": 1.0, "count": 1, "score": 100}
    assert res["counts"]["baseline_unreliable"] == 1 and res["counts"]["good"] == 1


def test_agreed_target_is_never_unreliable():
    k = intl() | {"target_source": "agreed", "target_basis": "agreed via targets sheet 2026-12-01"}
    assert baseline_outlier(k, KEYS) is None
    k = intl() | {"target_source": "agreed"}     # same numbers and basis text, but agreed
    data = {"month_keys": KEYS, "depts": [{"name": "L", "kpis": [k]}]}
    assert analyze_period(data, 4, 4, "prev")["depts"][0]["kpis"][0]["state"] == "good"


def test_unreliable_comes_after_no_data_and_settling():
    data = {"month_keys": KEYS, "depts": [{"name": "L", "kpis": [
        intl() | {"values": [12_710, 12_162.6, 58_677.6, 20_575, None]}, intl() | {"settled_to": 3}]}]}
    ks = analyze_period(data, 4, 4, "prev")["depts"][0]["kpis"]
    assert [x["state"] for x in ks] == ["no_data", "not_settled"]


# ---- momentum and trust (indicators, never in a score) -------------------------------------
from koc_review.analysis.period import momentum, trust, trust_text  # noqa: E402


@pytest.mark.parametrize("values,direction,expected", [
    ([1, 2, 3, 4], "higher", {"dir": "improving", "months": 3}),
    ([4, 3, 2, 1], "higher", {"dir": "worsening", "months": 3}),
    ([4, 3, 2, 1], "lower", {"dir": "improving", "months": 3}),
    ([1, 5, 3, 2], "higher", {"dir": "worsening", "months": 2}),      # the up-move before doesn't count
    ([1, 2, 1, 2], "higher", None),                                    # one move only
    ([1, 2, 2, 3], "higher", None),                                    # unchanged breaks the run
    ([1, 2, None, 3, 4], "higher", {"dir": "improving", "months": 3}), # months without data skipped
    ([1, 2, 3, None], "higher", None),                                 # the last month needs data
    ([1, 2, 3, 4], "neutral", None),
])
def test_momentum(values, direction, expected):
    assert momentum(kpi(values=values, dir=direction), len(values) - 1) == expected


def test_momentum_skips_info_hidden_and_unsettled_months():
    assert momentum(kpi(values=[1, 2, 3], info=True), 2) is None
    assert momentum(kpi(values=[1, 2, 3], hidden=True), 2) is None
    # Nov (index 3) is not settled and looks like a drop: momentum ends at Oct instead
    assert momentum(kpi(values=[1, 2, 3, 0.5], settled_to=2), 3) == {"dir": "improving", "months": 2}


def test_momentum_does_not_change_the_score():
    data = {"depts": [{"name": "D", "kpis": [kpi(values=[10, 8, 6, 5], target=4)]}]}
    res = analyze_period(data, 3, 3, "prev")
    r = res["depts"][0]["kpis"][0]
    assert r["state"] == "good" and r["momentum"] == {"dir": "worsening", "months": 3}   # still on target
    assert res["score"]["score"] == 100 and res["depts"][0]["momentum"] == {"improving": 0, "worsening": 1}


def test_trust_counts_verified_kpis_and_agreed_targets_of_scored_kpis():
    kpis = [kpi(name="A", values=[1, 2], target=1, verified=True, target_source="agreed"),
            kpi(name="B", values=[1, 2], target=1, target_source="baseline"),
            kpi(name="C", values=[1, 2], verified=True, confirm=True, target=1, target_source="agreed"),  # not scored
            kpi(name="H", values=[1, 2], hidden=True, verified=True)]
    res = analyze_period({"depts": [{"name": "D", "kpis": kpis}]}, 1, 1, "prev")
    t = res["depts"][0]["trust"]
    assert t == {"verified": 2, "kpis": 3, "agreed": 1, "scored": 2} and res["trust"] == t
    assert trust_text(t) == "2 of 3 KPIs verified · 1 of 2 scored KPIs have agreed targets"
    assert trust_text({"verified": 1, "kpis": 1, "agreed": 0, "scored": 1}) == \
        "1 of 1 KPI verified · 0 of 1 scored KPI has agreed targets"
