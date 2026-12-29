"""Run history: SQLite tables, JSON snapshot, superseding re-runs, the history listing, the schema
migration that keeps every row written before (target era, 3-month average era), and the stored
feedback of earlier months for the dashboard's Month dropdown."""
import json
import sqlite3

import pytest

from koc_review.analysis.period import analyze_period
from koc_review.delivery import history as H


def data():
    return {"month_keys": ["2026-08", "2026-09", "2026-10", "2026-11"],
            "months_full": ["August 2026", "September 2026", "October 2026", "November 2026"], "depts": [
                {"name": "Shop", "owner": "Head", "kpis": [
                    {"name": "Orders", "key": "orders", "format": "number", "dir": "higher", "combine": "sum",
                     "steady": 5, "values": [10, 10, 10, 12]},
                    {"name": "Rate", "key": "rate", "format": "percent", "dir": "higher", "combine": "ratio",
                     "steady": 5, "values": None, "num": [5, 5, 5, 9], "den": [10, 10, 10, 20]},
                ]}]}


@pytest.fixture
def db(tmp_path):
    return tmp_path / "history" / "koc_review.db"


def test_a_run_stores_values_summaries_feedback_and_a_snapshot(db):
    d = data()
    res = analyze_period(d, 3, 3, "prev")
    rid = H.start_run("2026-11", db)
    snap = H.finish_run(rid, "ok", data=d, res=res, fb={"overall_summary": "x"}, feedback_source="rules", db=db)
    assert snap == db.parent / "2026-11.json"
    assert json.loads(snap.read_text(encoding="utf-8"))["analysis"]["summary"]["better"] == 1
    con = sqlite3.connect(db)
    rows = con.execute("SELECT dept, kpi, kpi_key, month, value, num, den, base, change_pct, usual, status, basis, "
                       "target FROM kpi_values WHERE run_id = ? ORDER BY kpi", (rid,)).fetchall()
    assert rows == [("Shop", "Orders", "orders", "2026-11", 12, None, None, 10, 20.0, None, "better", "prev", None),
                    ("Shop", "Rate", "rate", "2026-11", 0.45, 9, 20, 0.5, pytest.approx(-10.0), None, "worse", "prev",
                     None)]
    assert con.execute("SELECT dept, better, steady, worse, judged, verdict FROM summary ORDER BY dept").fetchall() == \
        [("Shop", 1, 0, 1, 2, "Mixed: some better, some worse"),
         ("overall", 1, 0, 1, 2, "Mixed: some better, some worse")]
    assert con.execute("SELECT COUNT(*) FROM scores").fetchone() == (0,)              # legacy table, never written
    assert json.loads(con.execute("SELECT json FROM feedback WHERE kind = 'comparison'").fetchone()[0]) == {"overall_summary": "x"}
    (run,) = H.list_runs(db)
    assert (run["month"], run["status"], run["better"], run["worse"], run["feedback_source"]) == \
        ("2026-11", "ok", 1, 1, "rules")
    assert H.overall_text(run) == "1 better · 0 same · 1 worse"
    assert run["finished_at"] >= run["started_at"]


def test_rerunning_a_month_supersedes_the_old_draft_which_keeps_its_rows(db):
    d = data()
    res = analyze_period(d, 3, 3, "prev")
    first = H.start_run("2026-11", db)
    H.finish_run(first, "ok", data=d, res=res, db=db)
    other = H.start_run("2026-10", db)
    H.finish_run(other, "ok", data=d, res=analyze_period(d, 2, 2, "prev"), db=db)
    second = H.start_run("2026-11", db)
    H.finish_run(second, "partial", errors=["HR: login failed"], data=d, res=res, db=db)
    runs = {r["id"]: r for r in H.list_runs(db)}
    assert runs[first]["status"] == "superseded" and runs[first]["better"] == 1     # kept, as history
    assert runs[second]["status"] == "partial" and runs[second]["better"] == 1
    assert runs[other]["status"] == "ok"
    assert {runs[i]["approval"] for i in (first, second, other)} == {"draft"}
    state = H.month_state("2026-11", db)
    assert state["status"] == "draft" and state["run_id"] == second and state["approved_run_id"] is None
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM kpi_values WHERE run_id = ?", (first,)).fetchone() == (2,)
    assert con.execute("SELECT COUNT(*) FROM kpi_values WHERE month = '2026-11'").fetchone() == (4,)


def test_a_failed_run_keeps_the_last_good_data(db):
    d = data()
    good = H.start_run("2026-11", db)
    H.finish_run(good, "ok", data=d, res=analyze_period(d, 3, 3, "prev"), db=db)
    bad = H.start_run("2026-11", db)
    assert H.finish_run(bad, "failed", errors=["Power BI login expired"], db=db) is None
    runs = {r["id"]: r for r in H.list_runs(db)}
    assert runs[good]["status"] == "ok" and runs[good]["better"] == 1
    assert runs[bad]["status"] == "failed" and runs[bad]["errors"] == "Power BI login expired"
    text = H.format_runs(H.list_runs(db))
    assert "failed" in text and "! Power BI login expired" in text and "1 better · 0 same · 1 worse" in text
    assert "Overall (vs last month)" in text


def test_bad_status_and_empty_history(db):
    with pytest.raises(ValueError):
        H.finish_run(H.start_run("2026-11", db), "great", db=db)
    assert H.list_runs(db.parent / "none.db") == []
    assert "No runs yet" in H.format_runs([])


OLD_SCHEMA = """
CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, month TEXT NOT NULL, started_at TEXT NOT NULL,
  finished_at TEXT, status TEXT NOT NULL, feedback_source TEXT, errors TEXT);
CREATE TABLE kpi_values (run_id INTEGER NOT NULL, dept TEXT NOT NULL, kpi TEXT NOT NULL, month TEXT NOT NULL,
  value REAL, num REAL, den REAL, target REAL, target_source TEXT, status TEXT, points REAL);
CREATE TABLE scores (run_id INTEGER NOT NULL, dept TEXT NOT NULL, score INTEGER, points REAL, count INTEGER);
CREATE TABLE feedback (run_id INTEGER NOT NULL, json TEXT NOT NULL);
INSERT INTO runs VALUES (1, '2026-10', '2026-11-02T05:00:00+00:00', '2026-11-02T05:01:00+00:00', 'ok', 'rules', NULL);
INSERT INTO kpi_values VALUES (1, 'Shop', 'Orders', '2026-10', 10, NULL, NULL, 9, 'baseline', 'good', 1.0);
INSERT INTO scores VALUES (1, 'Shop', 75, 1.5, 2), (1, 'overall', 75, 1.5, 2);
INSERT INTO feedback VALUES (1, '{"overall_summary": "old"}');
"""


def test_migration_keeps_target_era_rows_and_backs_up_the_database(db):
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(db)
    con.executescript(OLD_SCHEMA)
    con.close()
    (old,) = H.list_runs(db)                                       # connecting migrates
    assert old["legacy_score"] == 75 and old["better"] is None and H.overall_text(old) == "old score 75/100"
    backup = db.with_name(f"koc_review.pre-v{H.SCHEMA_VERSION}.db")
    assert backup.exists()
    assert sqlite3.connect(backup).execute("SELECT COUNT(*) FROM kpi_values").fetchone() == (1,)
    con = sqlite3.connect(db)
    assert con.execute("PRAGMA user_version").fetchone() == (H.SCHEMA_VERSION,) == (9,)
    assert con.execute("SELECT MAX(version) FROM schema_version").fetchone() == (9,)
    assert con.execute("SELECT kpi, target, target_source, status, points, basis FROM kpi_values").fetchall() == \
        [("Orders", 9, "baseline", "good", 1.0, "target")]
    assert con.execute("SELECT COUNT(*) FROM scores").fetchone() == (2,)
    # a new month's run sits beside the old data; the old month is untouched
    d = data()
    rid = H.start_run("2026-11", db)
    H.finish_run(rid, "ok", data=d, res=analyze_period(d, 3, 3, "prev"), db=db)
    assert con.execute("SELECT COUNT(*) FROM kpi_values WHERE basis = 'target'").fetchone() == (1,)
    assert con.execute("SELECT COUNT(*) FROM kpi_values WHERE basis = 'prev'").fetchone() == (2,)
    H.list_runs(db)                                                # a second connect changes nothing
    assert con.execute("SELECT COUNT(*) FROM kpi_values").fetchone() == (3,)


def test_a_target_era_snapshot_is_kept_beside_the_new_one(db):
    db.parent.mkdir(parents=True)
    (db.parent / "2026-11.json").write_text(json.dumps({"analysis": {"score": {"score": 59}}}), encoding="utf-8")
    d = data()
    rid = H.start_run("2026-11", db)
    H.finish_run(rid, "ok", data=d, res=analyze_period(d, 3, 3, "prev"), db=db)
    kept = json.loads((db.parent / "2026-11.targets.json").read_text(encoding="utf-8"))
    assert kept["analysis"]["score"]["score"] == 59
    assert "summary" in json.loads((db.parent / "2026-11.json").read_text(encoding="utf-8"))["analysis"]


def test_stored_feedback_of_earlier_months_for_the_month_dropdown(db):
    d = data()
    for month, fb in (("2026-09", {"format": 3, "in_30_seconds": ["Sep."]}), ("2026-10", {"overall_summary": "old"}),
                      ("2026-11", {"format": 3, "in_30_seconds": ["Nov."]})):
        rid = H.start_run(month, db)
        H.finish_run(rid, "ok", data=d | {"fb": fb}, res=analyze_period(d, 3, 3, "prev"), fb=fb, db=db)
        assert H.stored_feedback(d["month_keys"], db=db).get(month) is None       # a draft: not yet
        H.approve_run(month, rid, "admin", db)
    got = H.stored_feedback(d["month_keys"], skip="2026-11", db=db)
    assert got == {"2026-09": {"format": 3, "in_30_seconds": ["Sep."]}}      # Oct: old format; Aug: never run
    assert set(H.stored_feedback(d["month_keys"], db=db)) == {"2026-09", "2026-11"}
    (db.parent / "2026-08.json").write_text("not json", encoding="utf-8")
    assert "2026-08" not in H.stored_feedback(d["month_keys"], db=db)
