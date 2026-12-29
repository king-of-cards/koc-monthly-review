"""Run history in the database DB_BACKEND names (delivery/db.py: SQLite by default, or MySQL), plus a
JSON snapshot per month beside the SQLite file (backend/output/history/<YYYY-MM>.json).

kpi_values: the report month's value of every KPI; num/den for ratio KPIs; base = the value of the
month it is compared with and change_pct the change; status is the trend word (better | steady | worse |
up | down | same, or why there is none). basis 'prev' / 'ly' / 'custom' = compared with last month / the
same month last year / a chosen month; basis 'usual' = a schema 2 row (an average of earlier months);
basis 'target' = a row from before schema 2, when KPIs had targets (target, target_source, points).

Draft and approved: every good run (sync) is saved as the month's DRAFT; earlier drafts of the month are
marked superseded and keep their rows, as history. `approve` locks one run as the month's APPROVED run
(months.approved_run_id): only approved runs reach the report website. An approved month is not synced
again until it is reopened (reopen_month), which records who and when. A failed run supersedes nothing,
so the last good draft stays. A snapshot written before
schema 2 is kept as <month>.targets.json instead of being overwritten.

`db` in every function is a path to a SQLite file or an open db.Database.
"""
from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .db import DB_FILE, HISTORY_DIR, SCHEMA_VERSION, Database, connect_sqlite, migrate, now

FINAL_STATUSES = ("ok", "partial", "failed")
__all__ = ["DB_FILE", "HISTORY_DIR", "SCHEMA_VERSION", "start_run", "finish_run", "update_run", "list_runs",
           "stored_feedback", "month_snapshots", "add_report", "list_reports", "save_logs", "breakdown_rows",
           "month_state", "approve_run", "reopen_month", "list_months", "set_run_sources", "MonthLocked"]


class MonthLocked(Exception):
    """The month is approved: it can't be synced or changed until it is reopened."""


@contextmanager
def opened(db: Path | Database = DB_FILE) -> Iterator[Database]:
    """An open, migrated Database: the one given, or the SQLite file at the path (closed afterwards)."""
    if isinstance(db, Database):
        yield db
        return
    d = connect_sqlite(Path(db))
    try:
        migrate(d)
        yield d
    finally:
        d.close()


def _snap_dir(db: Path | Database, snapshot_dir: Path | None) -> Path:
    if snapshot_dir:
        return snapshot_dir
    if isinstance(db, Database):
        return db.path.parent if db.path else HISTORY_DIR
    return Path(db).parent


def start_run(month: str, db: Path | Database = DB_FILE, by: str | None = None) -> int:
    with opened(db) as d, d.transaction():
        return d.insert("runs", {"month": month, "started_at": now(), "status": "running", "started_by": by})


def _at(series: list | None, i: int):
    return series[i] if series is not None and 0 <= i < len(series) else None


def breakdown_rows(data: dict, month: str) -> list[dict]:
    """The report month's breakdown and segment rows: {dept, kind, name, month, item, column_key, value}."""
    keys = data.get("month_keys") or []
    if month not in keys:
        return []
    i = keys.index(month)
    out = []
    for d in data.get("depts") or []:
        for b in d.get("breakdowns") or []:
            for row in b.get("rows") or []:
                if row[0] == i:
                    out.append({"dept": d["name"], "kind": "breakdown", "name": b["name"], "month": month,
                                "item": str(row[1]), "column_key": None, "value": row[2]})
        for s in d.get("segments") or []:
            cols = [c["key"] for c in s.get("columns") or []]
            for row in s.get("rows") or []:
                if row[0] != i:
                    continue
                for key, v in zip(cols, row[2]):
                    out.append({"dept": d["name"], "kind": "segment", "name": s["name"], "month": month,
                                "item": str(row[1]), "column_key": key, "value": v})
    return out


def _split_feedback(fb: dict) -> list[tuple[str, dict]]:
    """(kind, json) rows: the comparison version, and the this-month-only version when there is one."""
    main = {k: v for k, v in fb.items() if k != "this_month_only"}
    rows = [("comparison", main)]
    if isinstance(fb.get("this_month_only"), dict):
        rows.append(("this_month_only", fb["this_month_only"]))
    return rows


def finish_run(run_id: int, status: str, *, errors: list[str] | None = None, data: dict | None = None,
               res: dict | None = None, fb: dict | None = None, feedback_source: str | None = None,
               feedback_model: str | None = None, db: Path | Database = DB_FILE, snapshot_dir: Path | None = None,
               checks: list[dict] | None = None, coverage: list[dict] | None = None) -> Path | None:
    """Close a run. With data + res (the analysis of the run month) the KPI values, summaries,
    breakdowns, feedback, checks, coverage and the page snapshot are stored, all in one transaction,
    and a JSON snapshot file written; returns the snapshot path (or None)."""
    if status not in FINAL_STATUSES:
        raise ValueError(f"unknown run status {status!r}")
    with opened(db) as d:
        row = d.query("SELECT month FROM runs WHERE id = ?", (run_id,))
        if not row:
            raise KeyError(f"no run {run_id}")
        month = row[0]["month"]
        snapshot = None
        if status != "failed" and data is not None and res is not None:
            snapshot = {"run_id": run_id, "month": month, "status": status, "errors": errors or [],
                        "feedback_source": feedback_source, "feedback_model": feedback_model,
                        "analysis": res, "data": data}
        with d.transaction():
            d.execute("UPDATE runs SET finished_at = ?, status = ?, feedback_source = ?, feedback_model = ?, "
                      "errors = ? WHERE id = ?",
                      (now(), status, feedback_source, feedback_model, "\n".join(errors or []) or None, run_id))
            if snapshot is not None:
                m = _month_row(d, month)
                if m and m["status"] == "approved":
                    raise MonthLocked(f"{month} is approved (run {m['approved_run_id']}): reopen it before syncing")
                _write_run(d, run_id, month, data, res, fb, feedback_source, feedback_model, checks, coverage,
                           snapshot)
                d.execute("UPDATE runs SET approval = 'draft' WHERE id = ?", (run_id,))
                if m:
                    d.execute("UPDATE months SET status = 'draft', run_id = ?, synced_at = ? WHERE month = ?",
                              (run_id, now(), month))
                else:
                    d.insert("months", {"month": month, "status": "draft", "run_id": run_id, "synced_at": now()})
    if snapshot is None:
        return None
    return _write_snapshot_file(_snap_dir(db, snapshot_dir), month, snapshot)


def _write_run(d: Database, run_id: int, month: str, data: dict, res: dict, fb: dict | None,
               feedback_source: str | None, feedback_model: str | None, checks: list[dict] | None,
               coverage: list[dict] | None, snapshot: dict) -> None:
    i = res["to"]

    def summary_row(dept: str, sm: dict) -> None:
        d.insert("summary", {"run_id": run_id, "dept": dept, "better": sm["better"], "steady": sm["steady"],
                             "worse": sm["worse"], "up": sm["up"], "down": sm["down"], "judged": sm["judged"],
                             "verdict": sm["verdict"]})

    for dep, rd in zip(data["depts"], res["depts"]):
        for k, r in zip(dep["kpis"], rd["kpis"]):
            d.insert("kpi_values", {
                "run_id": run_id, "dept": dep["name"], "kpi": k["name"], "kpi_key": k.get("key"), "month": month,
                "value": r["value"], "num": _at(k.get("num"), i), "den": _at(k.get("den"), i),
                "base": r.get("base"), "change_pct": r.get("delta_pct"), "status": r["state"],
                "basis": res.get("compare") or "prev"})
        summary_row(dep["name"], rd["summary"])
    summary_row("overall", res["summary"])
    for row in breakdown_rows(data, month):
        d.insert("breakdowns", {"run_id": run_id, **row})
    if fb is not None:
        for kind, js in _split_feedback(fb):
            d.insert("feedback", {"run_id": run_id, "kind": kind, "written_by": feedback_source,
                                  "model": feedback_model, "json": json.dumps(js, ensure_ascii=False)})
    for c in checks or []:
        d.insert("checks", {"run_id": run_id, **{k: c.get(k) for k in (
            "kind", "dept", "kpi", "kpi_key", "month", "label", "ours", "theirs", "result", "source", "read_on")}})
    for c in coverage or []:
        d.insert("coverage", {"run_id": run_id, "report": c.get("report"), "dept": c.get("dept"),
                              "kpi": c.get("kpi"), "headline": int(bool(c.get("headline"))),
                              "first_month": c.get("first_key"), "months": c.get("months"),
                              "gaps": ", ".join(c.get("gaps") or []) or None, "note": c.get("note") or None})
    d.insert("snapshots", {"run_id": run_id, "month": month, "json": json.dumps(snapshot, ensure_ascii=False)})
    # this draft replaces earlier drafts of the same month; they keep their rows, as history
    d.execute("UPDATE runs SET status = 'superseded' WHERE month = ? AND id <> ? AND status IN ('ok', 'partial')",
              (month, run_id))


def _write_snapshot_file(snap_dir: Path, month: str, snapshot: dict) -> Path:
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap = snap_dir / f"{month}.json"
    if snap.exists():
        try:
            legacy = "score" in (json.loads(snap.read_text(encoding="utf-8")).get("analysis") or {})
        except (OSError, ValueError):
            legacy = False
        if legacy and not snap.with_name(f"{month}.targets.json").exists():
            snap.rename(snap.with_name(f"{month}.targets.json"))     # keep the target-era snapshot
    snap.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1), encoding="utf-8")
    return snap


def _month_row(d: Database, month: str) -> dict | None:
    rows = d.query("SELECT * FROM months WHERE month = ?", (month,))
    return rows[0] if rows else None


def _approved_runs(d: Database) -> dict[str, int]:
    """month -> its approved run id."""
    return {r["month"]: r["approved_run_id"] for r in d.query(
        "SELECT month, approved_run_id FROM months WHERE status = 'approved' AND approved_run_id IS NOT NULL")}


def month_state(month: str, db: Path | Database = DB_FILE) -> dict | None:
    """The month's row (status draft | approved, run_id, synced_at, approved_*, reopened_*), or None."""
    if not _exists(db):
        return None
    with opened(db) as d:
        return _month_row(d, month)


def approved_run_id(month: str, db: Path | Database = DB_FILE) -> int | None:
    if not _exists(db):
        return None
    with opened(db) as d:
        return _approved_runs(d).get(month)


def run_row(run_id: int, db: Path | Database = DB_FILE) -> dict | None:
    with opened(db) as d:
        rows = d.query("SELECT * FROM runs WHERE id = ?", (run_id,))
        return rows[0] if rows else None


def snapshot_of(run_id: int, db: Path | Database = DB_FILE) -> dict | None:
    with opened(db) as d:
        js = d.scalar("SELECT json FROM snapshots WHERE run_id = ?", (run_id,))
    try:
        s = json.loads(js) if js else None
    except ValueError:
        return None
    return s if isinstance(s, dict) and isinstance(s.get("data"), dict) else None


def set_run_sources(run_id: int, datasets: list[str], refreshed_at: str | None, db: Path | Database = DB_FILE) -> None:
    """The Power BI datasets the run read and their latest refresh known at fetch time."""
    with opened(db) as d, d.transaction():
        d.execute("UPDATE runs SET datasets = ?, refreshed_at = ? WHERE id = ?",
                  (json.dumps(sorted(set(datasets))), refreshed_at, run_id))


def approve_run(month: str, run_id: int, by: str, db: Path | Database = DB_FILE, note: str | None = None) -> str:
    """Lock run_id as the month's approved run (note: why it was approved with --force). Returns approved_at."""
    if not (by or "").strip():
        raise ValueError("say who approves: --by \"<name or email>\"")
    with opened(db) as d, d.transaction():
        m = _month_row(d, month)
        if m is None or m["status"] != "draft" or m["run_id"] != run_id:
            raise MonthLocked(f"run {run_id} is not the current draft of {month}")
        at = now()
        d.execute("UPDATE runs SET approval = 'approved', approved_by = ?, approved_at = ?, approval_note = ? "
                  "WHERE id = ?", (by.strip(), at, note, run_id))
        d.execute("UPDATE months SET status = 'approved', approved_run_id = ?, approved_by = ?, approved_at = ?, "
                  "approval_note = ? WHERE month = ?", (run_id, by.strip(), at, note, month))
        return at


def reopen_month(month: str, by: str, db: Path | Database = DB_FILE, reason: str | None = None) -> dict:
    """An approved month back to draft (the approved run is kept, marked reopened). Records who, when and
    why (reason)."""
    with opened(db) as d, d.transaction():
        m = _month_row(d, month)
        if m is None or m["status"] != "approved":
            raise ValueError(f"{month} is not approved: nothing to reopen")
        at = now()
        d.execute("UPDATE runs SET approval = 'reopened' WHERE id = ?", (m["approved_run_id"],))
        d.execute("UPDATE months SET status = 'draft', approved_run_id = NULL, reopened_by = ?, reopened_at = ?, "
                  "reopen_reason = ? WHERE month = ?", (by, at, (reason or "").strip() or None, month))
        return {**m, "status": "draft", "reopened_by": by, "reopened_at": at, "reopen_reason": reason}


DRAFT_KEEP_DAYS = 90
KEEP_WHEN_PRUNED = ("summary", "scores")       # a pruned draft keeps its run row and these


def prune_old_drafts(db: Path | Database = DB_FILE, today: str | None = None, keep_days: int = DRAFT_KEEP_DAYS) -> list[int]:
    """Drafts synced before their month's approval are kept for keep_days after the approval; then their
    row data is deleted (the run row and its Better / Steady / Worse summary stay, marked pruned_at).
    The approved run, a reopened (once approved) run and logs are never pruned. Returns the run ids."""
    from datetime import datetime, timedelta, timezone

    from .db import RUN_TABLES

    def t(x):
        dt = datetime.fromisoformat(x.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    when = t(today or now())
    pruned = []
    with opened(db) as d, d.transaction():
        for m in d.query("SELECT month, approved_run_id, approved_at FROM months WHERE status = 'approved' "
                         "AND approved_at IS NOT NULL"):
            if when - t(m["approved_at"]) < timedelta(days=keep_days):
                continue
            # the drafts synced before the approved run (run ids only grow)
            for r in d.query("SELECT id FROM runs WHERE month = ? AND id < ? AND approval = 'draft' "
                             "AND pruned_at IS NULL", (m["month"], m["approved_run_id"])):
                for table in RUN_TABLES:
                    if table not in KEEP_WHEN_PRUNED:
                        d.execute(f"DELETE FROM {table} WHERE run_id = ?", (r["id"],))
                d.execute("UPDATE runs SET pruned_at = ? WHERE id = ?", (when.isoformat(timespec="seconds"), r["id"]))
                pruned.append(r["id"])
    return pruned


def list_months(db: Path | Database = DB_FILE) -> list[dict]:
    """Every month with a draft or approved run, newest first, with its latest published URL."""
    if not _exists(db):
        return []
    with opened(db) as d:
        rows = d.query("SELECT * FROM months ORDER BY month DESC")
        for r in rows:
            pub = d.query("SELECT dashboard_url, published_at FROM reports WHERE month = ? ORDER BY id DESC", (r["month"],))
            r["url"] = pub[0]["dashboard_url"] if pub else None
            r["published_at"] = pub[0]["published_at"] if pub else None
        return rows


def format_months(rows: list[dict], where: str | None = None) -> str:
    if not rows:
        return f"No months yet ({where or DB_FILE}): sync one with python -m koc_review run --month YYYY-MM"
    t = lambda x: (x or "—")[:16].replace("T", " ")      # noqa: E731
    lines = [f"{'Month':7}  {'Status':8}  {'Run':>4}  {'Last synced (UTC)':17}  {'Approved by':22}  "
             f"{'Approved at (UTC)':17}  Published", "-" * 110]
    for r in rows:
        run = r["approved_run_id"] if r["status"] == "approved" else r["run_id"]
        by = (r["approved_by"] or "—") + (" (forced)" if r.get("approval_note") and r["status"] == "approved" else "")
        lines.append(f"{r['month']:7}  {r['status']:8}  {run or '—':>4}  {t(r['synced_at']):17}  "
                     f"{by[:22]:22}  {t(r['approved_at']):17}  {r.get('url') or '—'}")
        if r.get("approval_note") and r["status"] == "approved":
            lines.append(f"{'':9}{r['approval_note']}")
        if r.get("reopened_at") and r["status"] == "draft":
            lines.append(f"{'':9}reopened by {r['reopened_by']} at {t(r['reopened_at'])}"
                         + (f": {r['reopen_reason']}" if r.get("reopen_reason") else ""))
    return "\n".join(lines)


def _current_runs(d: Database) -> dict[str, int]:
    """month -> the id of its current run (the latest ok / partial one)."""
    out: dict[str, int] = {}
    for r in d.query("SELECT id, month FROM runs WHERE status IN ('ok', 'partial') ORDER BY id"):
        out[r["month"]] = r["id"]
    return out


def _feedback_of(d: Database, run_id: int) -> dict | None:
    rows = {r["kind"]: r["json"] for r in d.query("SELECT kind, json FROM feedback WHERE run_id = ?", (run_id,))}
    if "comparison" not in rows:
        return None
    try:
        fb = json.loads(rows["comparison"])
        if "this_month_only" in rows:
            fb["this_month_only"] = json.loads(rows["this_month_only"])
    except ValueError:
        return None
    return fb if isinstance(fb, dict) else None


def _exists(db: Path | Database) -> bool:
    return isinstance(db, Database) or Path(db).exists()


def stored_feedback(month_keys: list[str], skip: str | None = None, snapshot_dir: Path | None = None,
                    db: Path | Database = DB_FILE) -> dict[str, dict]:
    """The written feedback saved for earlier runs, by month key, for the dashboard's Month calendar.
    Feedback of format 3 (compared with another month, no averages) and later is used; a month that was
    never run, or was run with an older format, has none. `skip` (the run month) is left out: its
    feedback is the one just written. (snapshot_dir: unused, kept for old callers.)"""
    if not _exists(db):
        return {}
    out = {}
    with opened(db) as d:
        runs = _approved_runs(d)
        for key in month_keys:
            if key == skip or key not in runs:
                continue
            fb = _feedback_of(d, runs[key])
            if isinstance(fb, dict) and isinstance(fb.get("format"), int) and fb["format"] >= 3:
                out[key] = fb
    return out


def month_snapshots(db: Path | Database = DB_FILE) -> dict[str, dict]:
    """month -> the snapshot of its APPROVED run ({run_id, month, status, analysis, data}), oldest first:
    what the report website rebuilds each month's page from. Drafts are never included."""
    if not _exists(db):
        return {}
    out = {}
    with opened(db) as d:
        for month, rid in sorted(_approved_runs(d).items()):
            js = d.scalar("SELECT json FROM snapshots WHERE run_id = ?", (rid,))
            try:
                s = json.loads(js) if js else None
            except ValueError:
                s = None
            if isinstance(s, dict) and isinstance(s.get("data"), dict):
                out[month] = s
    return out


def update_run(run_id: int, status: str, errors: list[str] | None = None, db: Path | Database = DB_FILE) -> None:
    """Change a run's status and errors afterwards (e.g. the email failed after the data was saved)."""
    if status not in FINAL_STATUSES:
        raise ValueError(f"unknown run status {status!r}")
    with opened(db) as d, d.transaction():
        if d.scalar("SELECT approval FROM runs WHERE id = ?", (run_id,)) == "approved":
            raise MonthLocked(f"run {run_id} is approved and locked")
        d.execute("UPDATE runs SET status = ?, errors = ?, finished_at = ? WHERE id = ?",
                  (status, "\n".join(errors or []) or None, now(), run_id))


def save_logs(run_id: int, records: list[tuple[str, str, str]], db: Path | Database = DB_FILE) -> int:
    """The run's log lines [(at, level, message)] (already scrubbed of secrets), in one transaction."""
    with opened(db) as d, d.transaction():
        for at, level, msg in records:
            d.insert("logs", {"run_id": run_id, "at": at, "level": level, "message": msg})
    return len(records)


def add_report(run_id: int | None, month: str, dashboard_url: str, pdf_url: str, file_size: int | None,
               checksum: str | None, db: Path | Database = DB_FILE) -> int:
    """A published report (after a successful upload)."""
    with opened(db) as d, d.transaction():
        return d.insert("reports", {"run_id": run_id, "month": month, "dashboard_url": dashboard_url,
                                    "pdf_url": pdf_url, "published_at": now(), "file_size": file_size,
                                    "checksum": checksum})


def list_reports(db: Path | Database = DB_FILE) -> list[dict]:
    if not _exists(db):
        return []
    with opened(db) as d:
        return d.query("SELECT * FROM reports ORDER BY id DESC")


def current_run_id(month: str, db: Path | Database = DB_FILE) -> int | None:
    if not _exists(db):
        return None
    with opened(db) as d:
        return _current_runs(d).get(month)


def list_runs(db: Path | Database = DB_FILE) -> list[dict]:
    """Every run, newest first, with its overall Better / Steady / Worse counts (None for failed /
    superseded runs). Runs from before schema 2 carry their old score as legacy_score."""
    if not _exists(db):
        return []
    with opened(db) as d:
        return d.query(
            "SELECT r.*, s.better, s.steady, s.worse, s.judged, s.verdict, o.score AS legacy_score FROM runs r "
            "LEFT JOIN summary s ON s.run_id = r.id AND s.dept = 'overall' "
            "LEFT JOIN scores o ON o.run_id = r.id AND o.dept = 'overall' ORDER BY r.id DESC")


def overall_text(r: dict) -> str:
    if r.get("better") is not None:
        return f"{r['better']} better · {r['steady']} same · {r['worse']} worse"
    if r.get("legacy_score") is not None:
        return f"old score {r['legacy_score']}/100"
    return "—"


def format_runs(runs: list[dict], where: str | None = None) -> str:
    if not runs:
        return f"No runs yet ({where or DB_FILE} is empty or missing)."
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
