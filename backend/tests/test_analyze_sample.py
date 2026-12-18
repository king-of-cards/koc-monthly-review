"""The backend must reproduce the demo dashboard's numbers from the same sample data."""
import pytest

from koc_review.analysis import analyze
from koc_review.analysis.sample import load_sample_data, load_sample_trends
from koc_review.config import Department, Config, KPI, config_from_dashboard_data


@pytest.fixture(scope="module")
def report():
    # targets and directions come with the demo data, not kpis.yaml (which now holds the real KPIs)
    return analyze(config_from_dashboard_data(load_sample_data()), load_sample_trends())


def test_overall(report):
    # 8 departments / 26 KPIs (Inventory removed). Numbers computed by analyze(), not by hand.
    assert report.score == 60
    assert report.prev_score == 60
    assert report.counts == {"good": 12, "watch": 6, "bad": 7, "none": 1}


@pytest.mark.parametrize("dept,score", [
    ("Amazon", 83), ("Logistics", 88), ("Production Workflow", 83),
    ("Store Sales (POS)", 50), ("Customer Support", 33),
    ("Sales Calls", 50), ("Social Media Ads", 33), ("HR", 50),
])
def test_department_scores(report, dept, score):
    assert report.dept(dept).score == score


def test_inventory_is_gone(report):
    assert [d.name for d in report.departments] == [
        "Amazon", "Logistics", "Production Workflow", "Store Sales (POS)",
        "Customer Support", "Sales Calls", "Social Media Ads", "HR"]
    assert len(report.results) == 26


def test_shipped_on_time_worse_3_months(report):
    s = report.kpi("Amazon", "Shipped On Time %").streak
    assert (s.direction, s.months) == ("worse", 3)


def test_avg_turnaround_improving_7_months(report):
    s = report.kpi("Production Workflow", "Avg Turnaround").streak
    assert (s.direction, s.months) == ("improving", 7)


def test_headcount_has_no_target(report):
    r = report.kpi("HR", "Headcount")
    assert r.status == "none" and r.vs_target_pct is None


def test_missing_trend_data_is_none():
    cfg = Config([Department("X", "rep", kpis=[KPI("A", target=10), KPI("B", target=10)])])
    rep = analyze(cfg, {"X": {"A": [None] * 12 + [12]}})
    a, b = rep.departments[0].results
    assert a.status == "good" and a.prev is None and a.vs_prev_pct is None
    assert b.status == "none" and b.value is None
    assert rep.score == 100 and rep.prev_score is None


def test_cli_analyze_sample(capsys):
    from koc_review.main import main
    assert main(["analyze", "--sample"]) == 0
    out = capsys.readouterr().out
    assert "Overall health 60/100" in out
    assert "26 KPIs: 12 on track / 6 watch / 7 off track / 1 no target" in out
    assert "worse 3 mo" in out and "improving 7 mo" in out


def test_cli_analyze_without_sample_explains(capsys):
    from koc_review.main import main
    assert main(["analyze"]) == 2
    assert "--sample" in capsys.readouterr().err
