"""The daily automatic sync: `python -m koc_review schedule-tick`, run every day at 09:00 IST.

From the 3rd to the 10th of each month it syncs the previous month (a draft, like `run --month`),
unless that month is already approved, and emails the admin a short note: the draft is ready (how many
numbers match Power BI, Needs re-check, Data to fix), or what failed. Other days it does nothing.
Nothing is ever published or sent to management: that is `approve`.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..paths import OUTPUT_DIR

IST = timezone(timedelta(hours=5, minutes=30))
FIRST_DAY, LAST_DAY = 3, 10
BY = "schedule"


@dataclass
class TickResult:
    action: str                       # 'nothing' (not a sync day) | 'skipped' (approved) | 'synced' | 'failed'
    month: str | None = None
    message: str = ""
    email: str | None = None
    code: int = 0


def today_ist() -> date:
    return datetime.now(IST).date()


def previous_month(d: date) -> str:
    y, m = (d.year, d.month - 1) if d.month > 1 else (d.year - 1, 12)
    return f"{y:04d}-{m:02d}"


def sync_month_for(d: date) -> str | None:
    """The month to sync on day d: the previous month from the 3rd to the 10th, else None."""
    return previous_month(d) if FIRST_DAY <= d.day <= LAST_DAY else None


def tick(today: date | None = None, *, env: dict | None = None, out_dir: Path = OUTPUT_DIR,
         runner: Callable[..., Any] | None = None, dry_run: bool = False, db: Any = None,
         say: Callable[[str], None] = print, **run_kw) -> TickResult:
    from ..settings import read_env
    from . import db as dbmod
    from . import email as mail
    from . import history
    from .approve import summary
    from .run import FAILED, run_monthly
    from .site import month_name

    today = today or today_ist()
    env = read_env() if env is None else env
    month = sync_month_for(today)
    if month is None:
        r = TickResult("nothing", message=f"{today:%d %b %Y}: not a sync day (syncs run from the {FIRST_DAY}rd to the "
                                          f"{LAST_DAY}th)")
        say(r.message)
        return r
    own = db is None
    try:
        db = db or dbmod.open_database(env, sqlite_path=out_dir / "history" / "koc_review.db")
    except dbmod.DatabaseError as e:
        db = None
        say(f"History database: {e}")
    try:
        state = history.month_state(month, db) if db is not None else None
    finally:
        if own and db is not None:
            db.close()
    if state and state["status"] == "approved":
        r = TickResult("skipped", month, f"{month_name(month)} is already approved: nothing to sync")
        say(r.message)
        return r

    say(f"Daily sync of {month_name(month)} ({today:%d %b %Y})")
    rr = (runner or run_monthly)(month, no_email=True, by=BY, env=env, out_dir=out_dir, **run_kw)
    settings = mail.load_mail_settings(env)
    if rr.code == FAILED or not rr.snapshot:
        login = any("login expired" in p.lower() for p in rr.problems)
        msg = mail.build_failure_email(month, rr.problems, settings, failed=True, login_expired=login,
                                       log_file=rr.log_file)
        result = TickResult("failed", month, f"The sync of {month_name(month)} failed", code=2)
        eml = out_dir / "email" / f"{month}-schedule-failure.eml"
    else:
        s = _summary_of(month, rr.run_id, env, out_dir, summary)
        msg = mail.build_draft_ready_email(month_name(month), settings, run_id=rr.run_id,
                                           checked=(s or {}).get("checked") or [0, 0], recheck=(s or {}).get("recheck") or [],
                                           data_to_fix=(s or {}).get("data_to_fix") or 0, problems=rr.problems,
                                           admin_url=env.get("ADMIN_URL", ""))
        result = TickResult("synced", month, f"The draft of {month_name(month)} is ready to review"
                            + (" (with problems)" if rr.problems else ""), code=rr.code)
        eml = out_dir / "email" / f"{month}-draft-ready.eml"
    try:
        result.email = mail.send(msg, settings, dry_run=dry_run, eml=eml, admin=True)
    except Exception as e:  # noqa: BLE001 - the draft is saved either way
        result.email = f"admin email failed: {e}"
    say(result.message)
    say(f"Admin email: {result.email}")
    return result


def _summary_of(month: str, run_id: int | None, env: dict, out_dir: Path, summary) -> dict | None:
    """The approve summary of the new draft (matches Power BI, Needs re-check, Data to fix)."""
    from . import db as dbmod
    from . import history
    if run_id is None:
        return None
    try:
        db = dbmod.open_database(env, sqlite_path=out_dir / "history" / "koc_review.db")
    except dbmod.DatabaseError:
        return None
    try:
        snap = history.snapshot_of(run_id, db)
        run = history.run_row(run_id, db)
        state = history.month_state(month, db) or {}
        return summary(month, run, state, snap) if snap and run else None
    finally:
        db.close()
