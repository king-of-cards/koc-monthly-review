"""Run history: SQLite (output/history/koc_review.db) plus a JSON snapshot per month.

Tables
  runs        id, month, started_at, finished_at, status, feedback_source, feedback_model, errors
              status: running | ok | partial | failed | superseded
  kpi_values  run_id, dept, kpi, month, value, num, den, target, target_source, status, points
              (the report month's value of every KPI; num/den for ratio KPIs)
  scores      run_id, dept ('overall' for the whole company), score, points, count
  feedback    run_id, json (the written feedback, whichever source produced it)

Re-running a month replaces that month's data: when a run finishes ok or partial, earlier runs
of the same month are marked superseded and their kpi_values / scores / feedback rows deleted.
A failed run supersedes nothing, so the last good data for the month stays.

Only aggregates are stored (the same numbers the dashboard shows), never row-level data.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from ..paths import OUTPUT_DIR

HISTORY_DIR = OUTPUT_DIR / "history"          # git-ignored (backend/output/*)
DB_FILE = HISTORY_DIR / "koc_review.db"
FINAL_STATUSES = ("ok", "partial", "failed")

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  month TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  status TEXT NOT NULL,
  feedback_source TEXT,
  errors TEXT,
  feedback_model TEXT
);
CREATE TABLE IF NOT EXISTS kpi_values (
  run_id INTEGER NOT NULL REFERENCES runs(id),
  dept TEXT NOT NULL, kpi TEXT NOT NULL, month TEXT NOT NULL,
  value REAL, num REAL, den REAL, target REAL, target_source TEXT, status TEXT, points REAL
);
CREATE TABLE IF NOT EXISTS scores (
  run_id INTEGER NOT NULL REFERENCES runs(id),
  dept TEXT NOT NULL, score INTEGER, points REAL, count INTEGER
);
CREATE TABLE IF NOT EXISTS feedback (
  run_id INTEGER NOT NULL REFERENCES runs(id),
  json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_month ON runs(month);
CREATE INDEX IF NOT EXISTS kpi_values_run ON kpi_values(run_id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db: Path = DB_FILE) -> sqlite3.Connection:
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    cols = {r["name"] for r in con.execute("PRAGMA table_info(runs)")}
    if "feedback_model" not in cols:        # databases made before the column existed
        con.execute("ALTER TABLE runs ADD COLUMN feedback_model TEXT")
    return con


def start_run(month: str, db: Path = DB_FILE) -> int:
    with closing(connect(db)) as con, con:
        cur = con.execute("INSERT INTO runs (month, started_at, status) VALUES (?, ?, 'running')",
                          (month, _now()))
        return int(cur.lastrowid)


def _at(series: list | None, i: int):
    return series[i] if series is not None and 0 <= i < len(series) else None


def finish_run(run_id: int, status: str, *, errors: list[str] | None = None, data: dict | None = None,
               res: dict | None = None, fb: dict | None = None, feedback_source: str | None = None,
               feedback_model: str | None = None, db: Path = DB_FILE, snapshot_dir: Path | None = None) -> Path | None:
    """Close a run. With data + res (the analysis of the run month) the KPI values, scores and
    feedback are stored and a JSON snapshot written; returns the snapshot path (or None)."""
    if status not in FINAL_STATUSES:
        raise ValueError(f"unknown run status {status!r}")
    snap = None
    with closing(connect(db)) as con, con:
        row = con.execute("SELECT month FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(f"no run {run_id}")
        month = row["month"]
        con.execute("UPDATE runs SET finished_at = ?, status = ?, feedback_source = ?, feedback_model = ?, "
                    "errors = ? WHERE id = ?",
                    (_now(), status, feedback_source, feedback_model, "\n".join(errors or []) or None, run_id))
        if status == "failed" or data is None or res is None:
            return None
        i = res["to"]
        for d, rd in zip(data["depts"], res["depts"]):
            for k, r in zip(d["kpis"], rd["kpis"]):
                con.execute(
                    "INSERT INTO kpi_values (run_id, dept, kpi, month, value, num, den, target, target_source, "
                    "status, points) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (run_id, d["name"], k["name"], month, r["value"], _at(k.get("num"), i), _at(k.get("den"), i),
                     r["target"], k.get("target_source"), r["state"], r["points"]))
            sc = rd["score"]
            con.execute("INSERT INTO scores (run_id, dept, score, points, count) VALUES (?, ?, ?, ?, ?)",
                        (run_id, d["name"], sc["score"], sc["points"], sc["count"]))
        sc = res["score"]
        con.execute("INSERT INTO scores (run_id, dept, score, points, count) VALUES (?, 'overall', ?, ?, ?)",
                    (run_id, sc["score"], sc["points"], sc["count"]))
        if fb is not None:
            con.execute("INSERT INTO feedback (run_id, json) VALUES (?, ?)", (run_id, json.dumps(fb, ensure_ascii=False)))
        # this run replaces earlier runs of the same month
        old = [r["id"] for r in con.execute(
            "SELECT id FROM runs WHERE month = ? AND id <> ? AND status <> 'superseded' AND status <> 'running'",
            (month, run_id))]
        for oid in old:
            for table in ("kpi_values", "scores", "feedback"):
                con.execute(f"DELETE FROM {table} WHERE run_id = ?", (oid,))
            con.execute("UPDATE runs SET status = 'superseded' WHERE id = ?", (oid,))
    snap_dir = snapshot_dir or db.parent
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap = snap_dir / f"{month}.json"
    snap.write_text(json.dumps({"run_id": run_id, "month": month, "status": status, "errors": errors or [],
                                "feedback_source": feedback_source, "feedback_model": feedback_model,
                                "analysis": res, "data": data},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    return snap


def update_run(run_id: int, status: str, errors: list[str] | None = None, db: Path = DB_FILE) -> None:
    """Change a run's status and errors afterwards (e.g. the email failed after the data was saved)."""
    if status not in FINAL_STATUSES:
        raise ValueError(f"unknown run status {status!r}")
    with closing(connect(db)) as con, con:
        con.execute("UPDATE runs SET status = ?, errors = ?, finished_at = ? WHERE id = ?",
                    (status, "\n".join(errors or []) or None, _now(), run_id))


def list_runs(db: Path = DB_FILE) -> list[dict]:
    """Every run, newest first, with its overall score (None for failed / superseded runs)."""
    if not db.exists():
        return []
    with closing(connect(db)) as con:
        rows = con.execute(
            "SELECT r.*, s.score AS overall, s.points AS points, s.count AS count FROM runs r "
            "LEFT JOIN scores s ON s.run_id = r.id AND s.dept = 'overall' ORDER BY r.id DESC").fetchall()
        return [dict(r) for r in rows]


def format_runs(runs: list[dict]) -> str:
    if not runs:
        return f"No runs yet ({DB_FILE} is empty or missing)."
    lines = [f"{'Run':>4}  {'Month':7}  {'Status':10}  {'Overall':>12}  {'Feedback':16}  {'AI model':22}  "
             "Started (UTC)", "-" * 102]
    for r in runs:
        overall = "—" if r["overall"] is None else f"{r['overall']}/100 ({r['points']:g}/{r['count']})"
        lines.append(f"{r['id']:>4}  {r['month']:7}  {r['status']:10}  {overall:>12}  "
                     f"{(r['feedback_source'] or '—')[:16]:16}  {(r.get('feedback_model') or '—')[:22]:22}  "
                     f"{r['started_at'][:19].replace('T', ' ')}")
        if r["errors"] and r["status"] != "superseded":
            for e in r["errors"].splitlines():
                lines.append(f"{'':6}! {e}")
    return "\n".join(lines)
