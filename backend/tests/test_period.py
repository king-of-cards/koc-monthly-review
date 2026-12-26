"""Period analysis: combine rules, null handling, the comparison month, trend words, six-month best /
lowest, momentum, department summaries and comparisons. There are no targets and no averages."""
import pytest

from koc_review.analysis.period import (
    STATE_LABELS, analyze_kpi, analyze_period, compare_range, js_round, momentum, period_value,
    segment_period, six_months, state, summary, summary_text, trust_text, verdict,
)


def kpi(**kw):
    base = {"name": "K", "key": "k", "combine": "sum", "dir": "higher", "steady": 5, "values": None}
    base.update(kw)
    return base


def trend(values, **kw):
    """State of the KPI's last month."""
    k = kpi(values=values, **kw)
    i = len(values) - 1
    return analyze_kpi(k, i, i)["state"]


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
    assert period_value(kpi(values=[5]), -3, -1)["value"] is None
    assert period_value(kpi(values=[0, None]), 0, 1)["value"] == 0


# ---- the comparison month -----------------------------------------------------------------

def test_default_comparison_is_last_month_and_there_is_no_average():
    r = analyze_kpi(kpi(values=[10, 20, 30, 40, 99]), 4, 4)
    assert r["base"] == 40 and r["state"] == "better"
    assert not any(x in r for x in ("usual", "usual_have", "vs_usual"))


def test_nothing_to_compare_with_when_the_comparison_month_has_no_data():
    assert trend([5]) == "no_base" and STATE_LABELS["no_base"] == "Nothing to compare with"
    assert trend([None, 6]) == "no_base"
    assert "no_usual" not in STATE_LABELS


def test_a_ratio_comparison_is_recomputed_from_its_parts():
    k = kpi(combine="ratio", num=[1, 9, 2, 5], den=[10, 30, 10, 10])
    r = analyze_kpi(k, 3, 3)
    assert r["base"] == pytest.approx(0.2) and r["value"] == pytest.approx(0.5)


def test_same_month_last_year_only_when_it_has_data():
    v = [100] + [None] * 11 + [120]
    assert analyze_kpi(kpi(values=v), 12, 12)["ly"] == 100
    assert analyze_kpi(kpi(values=[None] * 12 + [120]), 12, 12)["ly"] is None
    assert analyze_kpi(kpi(values=[1, 2]), 1, 1)["ly"] is None


def test_last_year_and_custom_comparisons_judge_against_that_month():
    v = [100] + [50] * 11 + [110]
    assert analyze_kpi(kpi(values=v), 12, 12, "prev")["state"] == "better"          # 110 vs 50
    r = analyze_kpi(kpi(values=v), 12, 12, "ly")
    assert r["base"] == 100 and r["state"] == "better" and r["delta_pct"] == pytest.approx(10)
    r = analyze_kpi(kpi(values=v, dir="lower"), 12, 12, "custom", (0, 0))
    assert r["base"] == 100 and r["state"] == "worse"                                 # fewer is better


# ---- trend words ---------------------------------------------------------------------------

@pytest.mark.parametrize("last,direction,expected", [
    (110, "higher", "better"),
    (105, "higher", "steady"),      # exactly at the 5% line
    (95, "higher", "steady"),
    (94, "higher", "worse"),
    (90, "lower", "better"),
    (110, "lower", "worse"),
    (104, "lower", "steady"),
    (120, "neutral", "up"),
    (80, "neutral", "down"),
    (103, "neutral", "same"),
])
def test_trend_vs_last_month(last, direction, expected):
    assert trend([1, 1, 100, last], dir=direction) == expected


def test_steady_band_can_be_set_per_kpi():
    assert trend([9, 4, 5]) == "better"                    # +25% with the default 5%
    assert trend([9, 4, 5], steady=25) == "steady"         # small-volume KPI
    assert trend([9, 4, 6], steady=25) == "better"
    assert trend([1, 100, 108], steady=None) == "better"   # None -> default 5%


@pytest.mark.parametrize("flags,expected", [
    ({"unavailable": True}, "no_source"), ({"error": "boom"}, "error"), ({"confirm": True}, "to_confirm"),
    ({"info": True}, "info"), ({"housekeeping": True}, "action"), ({"judged": False}, "not_judged"),
])
def test_flagged_kpis_are_shown_but_never_judged(flags, expected):
    assert trend([100, 100, 100, 150], **flags) == expected


def test_no_data_and_unsettled_months_are_not_judged():
    assert trend([100, 100, 100, None]) == "no_data"
    k = kpi(values=[100, 100, 100, 20], settled_to=2)
    r = analyze_kpi(k, 3, 3)
    assert r["state"] == "not_settled" and r["value"] == 20 and r["trend"] is None


def test_a_comparison_month_of_zero():
    assert state(kpi(), {"value": 5, "settled": True}, 0) == "better"
    assert state(kpi(dir="lower"), {"value": 5, "settled": True}, 0) == "worse"
    assert state(kpi(), {"value": 0, "settled": True}, 0) == "steady"
    assert state(kpi(), {"value": 5, "settled": True}, None) == "no_base"


def test_analyze_kpi_shows_the_comparison_month_and_the_change():
    r = analyze_kpi(kpi(values=[90, 100, 110, 120, 80]), 4, 4)
    assert (r["value"], r["base"]) == (80, 120)
    assert r["delta_pct"] == pytest.approx(-33.333, abs=1e-3)
    assert r["state"] == r["trend"] == "worse"


def test_neutral_kpis_are_more_less_or_same_never_better_or_worse():
    assert trend([68, 73], dir="neutral") == "up" and STATE_LABELS["up"] == "More"
    assert trend([73, 68], dir="neutral") == "down" and STATE_LABELS["down"] == "Less"
    assert trend([68, 69], dir="neutral") == "same" and STATE_LABELS["same"] == "Same"
    assert summary(["same", "up", "down"])["judged"] == 0


# ---- six months ----------------------------------------------------------------------------

def test_best_and_lowest_in_the_last_six_months():
    k = kpi(values=[500, 10, 50, 40, 30, 20, 60, 45])     # month 0 is outside the 6-month window
    s = six_months(k, 7)
    assert s["high"] == {"value": 60, "month": 6} and s["low"] == {"value": 20, "month": 5}
    assert s["best"] == s["high"] and s["worst"] == s["low"] and s["months"] == 6
    assert not s["at_high"] and not s["at_low"]
    lower = six_months(kpi(values=[500, 10, 50, 40, 30, 20, 60, 45], dir="lower"), 7)
    assert lower["best"] == {"value": 20, "month": 5} and lower["worst"] == {"value": 60, "month": 6}


def test_six_month_high_and_low_need_three_months_and_a_strict_record():
    assert six_months(kpi(values=[1, 2, 3, 9]), 3)["at_high"]
    assert six_months(kpi(values=[5, 4, 3, 1]), 3)["at_low"]
    assert not six_months(kpi(values=[1, 9]), 1)["at_high"]                   # only 2 months
    assert not six_months(kpi(values=[9, 2, 3, 9]), 3)["at_high"]             # a tie is no new high
    assert six_months(kpi(values=[9, 2, 3, 9]), 3)["high"]["month"] == 3      # the latest month wins the tie
    assert six_months(kpi(values=[None, None, 5]), 2) is None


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
    r = analyze_kpi(k, 2, 2, "ly")
    assert r["base"] is None and r["delta_pct"] is None


def test_previous_period_change_and_direction():
    k = kpi(values=[10, 10, 15, 15], dir="lower")
    r = analyze_kpi(k, 2, 3, "prev")
    assert (r["value"], r["base"], r["delta_pct"], r["better"]) == (30, 20, 50.0, -50.0)
    assert analyze_kpi(kpi(values=[1, 2], dir="neutral"), 1, 1, "prev")["better"] is None


def test_js_round_is_half_up():
    assert [js_round(x) for x in (0.5, 1.5, 2.5, -0.5)] == [1, 2, 3, 0]


# ---- department summary --------------------------------------------------------------------

def test_department_summary_counts_and_verdict():
    data = {"depts": [
        {"name": "D", "kpis": [
            kpi(name="a", values=[1, 1, 100, 120]), kpi(name="b", values=[1, 1, 100, 130]),
            kpi(name="c", values=[1, 1, 100, 101]), kpi(name="d", values=[1, 1, 100, 70]),
            kpi(name="e", values=[1, 1, 100, 150], dir="neutral"),
            kpi(name="f", values=[1, 1, 100, 150], confirm=True)]},
        {"name": "E", "kpis": [kpi(name="g", values=[None, None, None, 2])]}]}
    res = analyze_period(data, 3, 3)
    sm = res["depts"][0]["summary"]
    assert {x: sm[x] for x in ("better", "steady", "worse", "up", "down", "judged")} == \
        {"better": 2, "steady": 1, "worse": 1, "up": 1, "down": 0, "judged": 4}
    assert summary_text(sm) == "2 better · 1 about the same · 1 worse" and sm["verdict"] == "Mostly better"
    assert not sm["few"]
    e = res["depts"][1]["summary"]
    assert e["judged"] == 0 and e["verdict"] == "Nothing to compare with yet"
    assert res["summary"]["judged"] == 4 and res["counts"]["to_confirm"] == 1
    assert res["depts"][0]["counts"]["no_base"] == 0 and res["depts"][1]["counts"]["no_base"] == 1


@pytest.mark.parametrize("b,s,w,expected", [
    (0, 0, 0, "Nothing to compare with yet"),
    (0, 4, 0, "About the same"),
    (3, 2, 0, "Better, nothing worse"),
    (0, 2, 3, "Worse, nothing better"),
    (4, 1, 2, "Mostly better"),
    (1, 1, 2, "Mostly worse"),
    (3, 0, 2, "Mixed: some better, some worse"),
])
def test_verdict_from_the_counts(b, s, w, expected):
    assert verdict(b, s, w) == expected


def test_few_judged_kpis_are_flagged():
    assert summary(["better", "worse"])["few"]
    assert not summary(["better", "worse", "steady"])["few"]
    assert not summary(["no_data"])["few"]


# ---- momentum and trust --------------------------------------------------------------------

@pytest.mark.parametrize("values,direction,expected", [
    ([1, 2, 3, 4], "higher", {"dir": "improving", "moves": "up", "months": 3, "since": 0}),
    ([4, 3, 2, 1], "higher", {"dir": "worsening", "moves": "down", "months": 3, "since": 0}),
    ([4, 3, 2, 1], "lower", {"dir": "improving", "moves": "down", "months": 3, "since": 0}),
    ([1, 5, 3, 2], "higher", {"dir": "worsening", "moves": "down", "months": 2, "since": 1}),
    ([1, 2, 1, 2], "higher", None),
    ([1, 2, 2, 3], "higher", None),
    ([1, 2, None, 3, 4], "higher", {"dir": "improving", "moves": "up", "months": 3, "since": 0}),
    ([1, 2, 3, None], "higher", None),
    ([1, 2, 3, 4], "neutral", None),
])
def test_momentum(values, direction, expected):
    assert momentum(kpi(values=values, dir=direction), len(values) - 1) == expected


def test_momentum_skips_info_hidden_housekeeping_and_unsettled_months():
    assert momentum(kpi(values=[1, 2, 3], info=True), 2) is None
    assert momentum(kpi(values=[1, 2, 3], hidden=True), 2) is None
    assert momentum(kpi(values=[1, 2, 3], housekeeping=True), 2) is None
    assert momentum(kpi(values=[1, 2, 3, 0.5], settled_to=2), 3) == {"dir": "improving", "moves": "up", "months": 2, "since": 0}


def test_momentum_is_an_indicator_beside_the_trend():
    data = {"depts": [{"name": "D", "kpis": [kpi(values=[10, 10, 10, 10, 8, 6, 5.2])]}]}
    res = analyze_period(data, 6, 6)
    r = res["depts"][0]["kpis"][0]
    assert r["state"] == "worse" and r["momentum"] == {"dir": "worsening", "moves": "down", "months": 3, "since": 3}
    assert res["depts"][0]["momentum"] == {"improving": 0, "worsening": 1}


def test_trust_counts_verified_kpis_only():
    kpis = [kpi(name="A", values=[1, 2], verified=True), kpi(name="B", values=[1, 2]),
            kpi(name="C", values=[1, 2], verified=True, confirm=True),
            kpi(name="H", values=[1, 2], hidden=True, verified=True)]
    res = analyze_period({"depts": [{"name": "D", "kpis": kpis}]}, 1, 1)
    t = res["depts"][0]["trust"]
    assert t == {"verified": 2, "kpis": 3} and res["trust"] == t
    assert trust_text(t) == "2 of 3 numbers match Power BI"
    assert trust_text({"verified": 1, "kpis": 1}) == "1 of 1 number matches Power BI"


# ---- segments ------------------------------------------------------------------------------

def test_segment_period_sums_counts_and_recomputes_rates():
    seg = {"columns": [{"key": "walkins"}, {"key": "ordered"}, {"key": "rate", "ratio": ["ordered", "walkins"]},
                       {"key": "pbi", "same_as": ["ordered", "walkins"]}],
           "rows": [[0, "A", [10, 5, None, 0.5]], [1, "A", [30, 6, None, 0.2]], [1, "B", [0, None, None, None]],
                    [2, "A", [99, 99, None, 1]]]}
    one = {r["key"]: r["values"] for r in segment_period(seg, 1, 1)}
    assert one["A"] == [30, 6, 0.2, 0.2] and one["B"] == [0, None, None, None]
    two = {r["key"]: r["values"] for r in segment_period(seg, 0, 1)}
    assert two["A"] == [40, 11, 11 / 40, 11 / 40]        # the Power BI rate is recomputed over 2 months
    assert segment_period(seg, 5, 6) == []
