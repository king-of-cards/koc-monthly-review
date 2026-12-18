"""Run history: SQLite tables, JSON snapshot, superseding re-runs, the history listing."""
import json
import sqlite3

import pytest

from koc_review.analysis.period import analyze_period
from koc_review.delivery import history as H


def data():
    return {"month_keys": ["2026-10", "2026-11"], "months_full": ["October 2026", "November 2026"], "depts": [
        {"name": "Shop", "owner": "Head", "kpis": [
            {"name": "Orders", "format": "number", "dir": "higher", "combine": "sum", "target": 10, "warn": 10,
             "scored": True, "target_source": "baseline", "values": [8, 12]},
            {"name": "Rate", "format": "percent", "dir": "higher", "combine": "ratio", "target": 0.5, "warn": 10,
             "scored": True, "values": [0.4, 0.45], "num": [4, 9], "den": [10, 20]},
        ]}]}


@pytest.fixture
def db(tmp_path):
    return tmp_path / "history" / "koc_review.db"


def test_a_run_stores_values_scores_feedback_and_a_snapshot(db):
    d = data()
    res = analyze_period(d, 1, 1, "prev")
    rid = H.start_run("2026-11", db)
    snap = H.finish_run(rid, "ok", data=d, res=res, fb={"overall_summary": "x"}, feedback_source="rules", db=db)
    assert snap == db.parent / "2026-11.json"
    assert json.loads(snap.read_text(encoding="utf-8"))["analysis"]["score"]["score"] == 75
    con = sqlite3.connect(db)
    rows = con.execute("SELECT dept, kpi, month, value, num, den, target, target_source, status, points "
                       "FROM kpi_values WHERE run_id = ? ORDER BY kpi", (rid,)).fetchall()
    assert rows == [("Shop", "Orders", "2026-11", 12, None, None, 10, "baseline", "good", 1.0),
                    ("Shop", "Rate", "2026-11", 0.45, 9, 20, 0.5, None, "watch", 0.5)]
    assert con.execute("SELECT dept, score, points, count FROM scores ORDER BY dept").fetchall() == \
        [("Shop", 75, 1.5, 2), ("overall", 75, 1.5, 2)]
    assert json.loads(con.execute("SELECT json FROM feedback").fetchone()[0]) == {"overall_summary": "x"}
    (run,) = H.list_runs(db)
    assert (run["month"], run["status"], run["overall"], run["feedback_source"]) == ("2026-11", "ok", 75, "rules")
    assert run["finished_at"] >= run["started_at"]


def test_rerunning_a_month_supersedes_the_old_run(db):
    d = data()
    res = analyze_period(d, 1, 1, "prev")
    first = H.start_run("2026-11", db)
    H.finish_run(first, "ok", data=d, res=res, db=db)
    other = H.start_run("2026-10", db)
    H.finish_run(other, "ok", data=d, res=analyze_period(d, 0, 0, "prev"), db=db)
    second = H.start_run("2026-11", db)
    H.finish_run(second, "partial", errors=["HR: login failed"], data=d, res=res, db=db)
    runs = {r["id"]: r for r in H.list_runs(db)}
    assert runs[first]["status"] == "superseded" and runs[first]["overall"] is None
    assert runs[second]["status"] == "partial" and runs[second]["overall"] == 75
    assert runs[other]["status"] == "ok"                           # another month: untouched
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM kpi_values WHERE run_id = ?", (first,)).fetchone() == (0,)
    assert con.execute("SELECT COUNT(*) FROM kpi_values WHERE month = '2026-11'").fetchone() == (2,)


def test_a_failed_run_keeps_the_last_good_data(db):
    d = data()
    good = H.start_run("2026-11", db)
    H.finish_run(good, "ok", data=d, res=analyze_period(d, 1, 1, "prev"), db=db)
    bad = H.start_run("2026-11", db)
    assert H.finish_run(bad, "failed", errors=["Power BI login expired"], db=db) is None
    runs = {r["id"]: r for r in H.list_runs(db)}
    assert runs[good]["status"] == "ok" and runs[good]["overall"] == 75
    assert runs[bad]["status"] == "failed" and runs[bad]["errors"] == "Power BI login expired"
    text = H.format_runs(H.list_runs(db))
    assert "failed" in text and "! Power BI login expired" in text and "75/100 (1.5/2)" in text


def test_bad_status_and_empty_history(db):
    with pytest.raises(ValueError):
        H.finish_run(H.start_run("2026-11", db), "great", db=db)
    assert H.list_runs(db.parent / "none.db") == []
    assert "No runs yet" in H.format_runs([])
