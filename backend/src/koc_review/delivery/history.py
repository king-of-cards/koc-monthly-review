"""Run history: SQLite (output/history/koc_review.db) plus a JSON snapshot per month.

Tables
  runs          id, month, started_at, finished_at, status, feedback_source, feedback_model, errors
                status: running | ok | partial | failed | superseded
  kpi_values    run_id, dept, kpi, kpi_key, month, value, num, den, base, change_pct, status, basis
                (the report month's value of every KPI; num/den for ratio KPIs; base = the value of
                the month it is compared with and change_pct the change; status is the trend word:
                better | steady | worse | up | down | same, or why there is none)
                basis 'prev' / 'ly' / 'custom' = compared with last month / the same month last year /
                a chosen month (schema 3 on; the usual / vs_usual columns stay empty);
                basis 'usual' = a schema 2 row, compared with an average of earlier months;
                basis 'target' = a row from before schema 2, when KPIs had targets: those rows keep
                their target, target_source, status (good/watch/bad) and points columns.
  dept_summary  run_id, dept ('overall' for the whole company), better, steady, worse, up, down,
                judged, verdict
  scores        legacy (before schema 2): run_id, dept, score, points, count. Kept, never written.
  feedback      run_id, json (the written feedback, whichever source produced it)

Schema 3 (PRAGMA user_version = 3): the old columns and tables stay as they were, so no past data is
lost; the first connect that upgrades a database also copies it to koc_review.pre-v<N>.db.

Re-running a month replaces that month's data: when a run finishes ok or partial, earlier runs
of the same month are marked superseded and their kpi_values / dept_summary / scores / feedback rows
deleted. A failed run supersedes nothing, so the last good data for the month stays. A snapshot
written before schema 2 is kept as <month>.targets.json instead of being overwritten.

Only aggregates are stored (the same numbers the dashboard shows), never row-level data.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from ..paths import OUTPUT_DIR

HISTORY_DIR = OUTPUT_DIR / "history"          # git-ignored (backend/output/*)
DB_FILE = HISTORY_DIR / "koc_review.db"
FINAL_STATUSES = ("ok", "partial", "failed")
SCHEMA_VERSION = 3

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
CREATE TABLE IF NOT EXISTS dept_summary (
  run_id INTEGER NOT NULL REFERENCES runs(id),
  dept TEXT NOT NULL, better INTEGER, steady INTEGER, worse INTEGER, up INTEGER, down INTEGER,
  judged INTEGER, verdict TEXT
);
CREATE TABLE IF NOT EXISTS feedback (
  run_id INTEGER NOT NULL REFERENCES runs(id),
  json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_month ON runs(month);
CREATE INDEX IF NOT EXISTS kpi_values_run ON kpi_values(run_id);
"""
# (table, column, type) added by schema 2; rows written before keep NULL here
NEW_COLUMNS = (("runs", "feedback_model", "TEXT"), ("kpi_values", "kpi_key", "TEXT"),
               ("kpi_values", "usual", "REAL"), ("kpi_values", "vs_usual", "REAL"),
               ("kpi_values", "basis", "TEXT"),
               # schema 3: compared with another month (last month by default), no average
               ("kpi_values", "base", "REAL"), ("kpi_values", "change_pct", "REAL"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def migrate(con: sqlite3.Connection, db: Path | None = None) -> bool:
    """Bring a database up to SCHEMA_VERSION without dropping anything. True if it was upgraded."""
    version = con.execute("PRAGMA user_version").fetchone()[0]
    if version >= SCHEMA_VERSION:
        return False
    had_data = con.execute("SELECT COUNT(*) FROM runs").fetchone()[0] > 0
    if had_data and db is not None and db.exists():
        backup = db.with_name(db.stem + f".pre-v{SCHEMA_VERSION}" + db.suffix)
        if not backup.exists():
            con.commit()
            shutil.copy2(db, backup)
    for table, col, typ in NEW_COLUMNS:
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    con.execute("UPDATE kpi_values SET basis = 'target' WHERE basis IS NULL")
    con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    con.commit()
    return True


def connect(db: Path = DB_FILE) -> sqlite3.Connection:
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    migrate(con, db)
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

        def summary_row(dept: str, sm: dict) -> None:
            con.execute("INSERT INTO dept_summary (run_id, dept, better, steady, worse, up, down, judged, verdict) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (run_id, dept, sm["better"], sm["steady"], sm["worse"], sm["up"], sm["down"],
                         sm["judged"], sm["verdict"]))

        for d, rd in zip(data["depts"], res["depts"]):
            for k, r in zip(d["kpis"], rd["kpis"]):
                con.execute(
                    "INSERT INTO kpi_values (run_id, dept, kpi, kpi_key, month, value, num, den, base, change_pct, "
                    "status, basis) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (run_id, d["name"], k["name"], k.get("key"), month, r["value"], _at(k.get("num"), i),
                     _at(k.get("den"), i), r.get("base"), r.get("delta_pct"), r["state"], res.get("compare") or "prev"))
            summary_row(d["name"], rd["summary"])
        summary_row("overall", res["summary"])
        if fb is not None:
            con.execute("INSERT INTO feedback (run_id, json) VALUES (?, ?)", (run_id, json.dumps(fb, ensure_ascii=False)))
        # this run replaces earlier runs of the same month
        old = [r["id"] for r in con.execute(
            "SELECT id FROM runs WHERE month = ? AND id <> ? AND status <> 'superseded' AND status <> 'running'",
            (month, run_id))]
        for oid in old:
            for table in ("kpi_values", "dept_summary", "scores", "feedback"):
                con.execute(f"DELETE FROM {table} WHERE run_id = ?", (oid,))
            con.execute("UPDATE runs SET status = 'superseded' WHERE id = ?", (oid,))
    snap_dir = snapshot_dir or db.parent
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap = snap_dir / f"{month}.json"
    if snap.exists():
        try:
            legacy = "score" in (json.loads(snap.read_text(encoding="utf-8")).get("analysis") or {})
        except (OSError, ValueError):
            legacy = False
        if legacy and not snap.with_name(f"{month}.targets.json").exists():
            snap.rename(snap.with_name(f"{month}.targets.json"))     # keep the target-era snapshot
    snap.write_text(json.dumps({"run_id": run_id, "month": month, "status": status, "errors": errors or [],
                                "feedback_source": feedback_source, "feedback_model": feedback_model,
                                "analysis": res, "data": data},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    return snap


def stored_feedback(month_keys: list[str], skip: str | None = None, snapshot_dir: Path | None = None,
                    db: Path = DB_FILE) -> dict[str, dict]:
    """The written feedback saved for earlier runs, by month key, for the dashboard's Month calendar.
    Feedback of format 3 (compared with another month, no averages) and later is used (format 4 adds
    plain sentences and the this-month-only version); a month that was never run, or was run with an
    older format, has none. `skip` (the run month) is
    left out: its feedback is the one just written."""
    snap_dir = snapshot_dir or db.parent
    out = {}
    for key in month_keys:
        if key == skip:
            continue
        snap = snap_dir / f"{key}.json"
        if not snap.exists():
            continue
        try:
            fb = (json.loads(snap.read_text(encoding="utf-8")).get("data") or {}).get("fb")
        except (OSError, ValueError):
            continue
        if isinstance(fb, dict) and isinstance(fb.get("format"), int) and fb["format"] >= 3:
            out[key] = fb
    return out


def update_run(run_id: int, status: str, errors: list[str] | None = None, db: Path = DB_FILE) -> None:
    """Change a run's status and errors afterwards (e.g. the email failed after the data was saved)."""
    if status not in FINAL_STATUSES:
        raise ValueError(f"unknown run status {status!r}")
    with closing(connect(db)) as con, con:
        con.execute("UPDATE runs SET status = ?, errors = ?, finished_at = ? WHERE id = ?",
                    (status, "\n".join(errors or []) or None, _now(), run_id))


def list_runs(db: Path = DB_FILE) -> list[dict]:
    """Every run, newest first, with its overall Better / Steady / Worse counts (None for failed /
    superseded runs). Runs from before schema 2 carry their old score as legacy_score."""
    if not db.exists():
        return []
    with closing(connect(db)) as con:
        rows = con.execute(
            "SELECT r.*, d.better, d.steady, d.worse, d.judged, d.verdict, s.score AS legacy_score FROM runs r "
            "LEFT JOIN dept_summary d ON d.run_id = r.id AND d.dept = 'overall' "
            "LEFT JOIN scores s ON s.run_id = r.id AND s.dept = 'overall' ORDER BY r.id DESC").fetchall()
        return [dict(r) for r in rows]


def overall_text(r: dict) -> str:
    if r.get("better") is not None:
        return f"{r['better']} better · {r['steady']} same · {r['worse']} worse"
    if r.get("legacy_score") is not None:
        return f"old score {r['legacy_score']}/100"
    return "—"


def format_runs(runs: list[dict]) -> str:
    if not runs:
        return f"No runs yet ({DB_FILE} is empty or missing)."
    lines = [f"{'Run':>4}  {'Month':7}  {'Status':10}  {'Overall (vs last month)':32}  {'Feedback':16}  "
             f"{'AI model':22}  Started (UTC)", "-" * 122]
    for r in runs:
        lines.append(f"{r['id']:>4}  {r['month']:7}  {r['status']:10}  {overall_text(r):32}  "
                     f"{(r['feedback_source'] or '—')[:16]:16}  {(r.get('feedback_model') or '—')[:22]:22}  "
                     f"{r['started_at'][:19].replace('T', ' ')}")
        if r["errors"] and r["status"] != "superseded":
            for e in r["errors"].splitlines():
                lines.append(f"{'':6}! {e}")
    return "\n".join(lines)
