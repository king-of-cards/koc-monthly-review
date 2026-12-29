"""Approve: the admin's sign-off that turns a month's draft into the final, published report.

  python -m koc_review approve --month YYYY-MM --by "<name or email>" [--yes] [--no-email]

Flow per month: SYNC (`run`, a draft, can repeat) -> REVIEW (the draft page and PDF in output/reports/)
-> APPROVE (this): final, locked, published. Nothing reaches management before it.

  1. Refuses when the month has no draft, or is already approved.
  2. Refuses when Power BI was refreshed after the draft was synced (the draft may be out of date):
     sync again. The refresh times are read live (GET only); if Power BI can't be reached, the last
     refresh known at sync time is used, with a warning.
  3. Shows a short summary and asks "Approve and publish? (y/N)" (--yes skips the question: for the
     admin page later).
  4. Marks the run approved (locked), renders the final page and PDF without the DRAFT banner, rebuilds
     the report website (approved months only), publishes it when PUBLISH=cloudflare and records the
     URLs in the reports table, then sends the management email (unless --no-email).
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..paths import OUTPUT_DIR, TEMPLATE_FILE

OK, PARTIAL, REFUSED = 0, 1, 2


@dataclass
class ApproveResult:
    month: str
    code: int = OK
    message: str = ""
    run_id: int | None = None
    approved_at: str | None = None
    dashboard: Path | None = None
    pdf: Path | None = None
    site_dir: Path | None = None
    url: str | None = None
    problems: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)


def parse_time(s: str | None) -> datetime | None:
    """'2026-12-29T03:12:45.123Z' / '2026-12-29T05:00:00+00:00' -> an aware UTC datetime."""
    if not s:
        return None
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def show_time(s: str | None) -> str:
    t = parse_time(s)
    return t.strftime("%d %b %Y %H:%M UTC") if t else "—"


def latest_refresh(times: list[str | None]) -> str | None:
    known = [t for t in times if parse_time(t)]
    return max(known, key=parse_time) if known else None


def power_bi_refresh(datasets: list[str]) -> str | None:
    """The newest completed refresh of the datasets, read live from Power BI (GET only; never prompts)."""
    from ..powerbi.auth import get_token
    from ..powerbi.client import PowerBIClient
    from ..settings import load_powerbi_settings
    s = load_powerbi_settings()
    if not s.workspace_id:
        raise ValueError("POWERBI_WORKSPACE_ID is not set")
    get_token(s)
    client = PowerBIClient(lambda: get_token(s))
    return latest_refresh([client.latest_refresh(s.workspace_id, d) for d in datasets])


def summary(month: str, run: dict, state: dict, snap: dict) -> dict:
    """What the admin sees before approving."""
    from .run import feedback_by
    data = snap["data"]
    fb = data.get("fb") or {}
    rech = [f"{d['name']} / {k['name']}: {k['recheck']}" for d in data.get("depts") or [] for k in d.get("kpis") or []
            if k.get("recheck")]
    checked = data.get("checked") or [0, 0]
    return {"month": month, "label": data.get("month_label") or month, "run_id": run["id"],
            "synced_at": state.get("synced_at") or run.get("finished_at"), "checked": checked, "recheck": rech,
            "data_to_fix": len(fb.get("data_to_fix") or []), "feedback_by": feedback_by(fb) if fb else
            (run.get("feedback_source") or "—"), "status": run.get("status"), "errors": snap.get("errors") or []}


def summary_text(s: dict) -> str:
    lines = [f"Month:              {s['label']} ({s['month']})",
             f"Draft run:          {s['run_id']} ({s['status']})",
             f"Synced at:          {show_time(s['synced_at'])}",
             f"Matches Power BI:   {s['checked'][0]} of {s['checked'][1]} numbers",
             f"Needs re-check:     {len(s['recheck']) or 'none'}"]
    lines += [f"  - {x}" for x in s["recheck"]]
    lines += [f"Data to fix:        {s['data_to_fix']} item{'s' if s['data_to_fix'] != 1 else ''}",
              f"Feedback written by: {s['feedback_by']}"]
    if s["errors"]:
        lines.append(f"Problems in the sync: {len(s['errors'])}")
        lines += [f"  ! {e}" for e in s["errors"]]
    return "\n".join(lines)


def approve_month(month: str, by: str, *, yes: bool = False, no_email: bool = False, env: dict | None = None,
                  out_dir: Path = OUTPUT_DIR, template: Path = TEMPLATE_FILE, db: Any = None,
                  ask: Callable[[str], str] = input, say: Callable[[str], None] = print,
                  refresh_checker: Callable[[list[str]], str | None] | None = power_bi_refresh,
                  make_pdf: Callable[..., Path] | None = None, publish_session: Any = None,
                  db_connector: Any = None, email_to_file: bool = False) -> ApproveResult:
    """email_to_file: write the management email to output/email/<month>.eml instead of sending it."""
    from ..powerbi.fetch import month_list
    from ..render.dashboard import render_dashboard
    from ..settings import read_env
    from . import db as dbmod
    from . import email as mail
    from . import history
    from .publish import PublishError, publish_settings
    from .run import Lock, RunLocked, RunResult, publish_step
    from .site import build_site

    month_list(month, 1)
    env = read_env() if env is None else env
    ar = ApproveResult(month)

    def refuse(msg: str) -> ApproveResult:
        ar.code, ar.message = REFUSED, msg
        say(msg)
        return ar

    if not (by or "").strip():
        return refuse('Say who approves: --by "<name or email>"')
    try:
        publish_settings(env)                         # a bad PUBLISH setting: refuse before locking anything
    except PublishError as e:
        return refuse(f"Publish settings: {e}")
    own = db is None
    try:
        db = db or dbmod.open_database(env, sqlite_path=out_dir / "history" / "koc_review.db", connector=db_connector)
    except dbmod.DatabaseError as e:
        return refuse(f"History database: {e}")
    try:
        lock = Lock(out_dir / "run.lock")
        lock.__enter__()
    except RunLocked as e:
        if own:
            db.close()
        return refuse(f"Can't approve now: {e}")
    try:
        state = history.month_state(month, db)
        if state and state["status"] == "approved":
            return refuse(f"{month} is already approved (run {state['approved_run_id']}, by {state['approved_by']} "
                          f"at {show_time(state['approved_at'])}). To change it: python -m koc_review run "
                          f"--month {month} --reopen --by \"<name>\", then approve the new draft.")
        if not state or not state.get("run_id"):
            return refuse(f"No draft for {month} to approve: sync it first with python -m koc_review run --month {month}")
        run = history.run_row(state["run_id"], db)
        snap = history.snapshot_of(state["run_id"], db)
        if not run or not snap or run.get("approval") != "draft":
            return refuse(f"No draft for {month} to approve (run {state['run_id']} has no saved report): sync it "
                          f"again with python -m koc_review run --month {month}")
        ar.run_id = run["id"]

        # the draft must be newer than the latest Power BI refresh we know of
        datasets = json.loads(run.get("datasets") or "[]")
        live = None
        if refresh_checker and datasets:
            try:
                live = refresh_checker(datasets)
            except Exception as e:  # noqa: BLE001 - fall back to what the sync saw
                say(f"⚠ Couldn't check Power BI for newer refreshes ({type(e).__name__}: {e}); using the last "
                    f"refresh known at sync time ({show_time(run.get('refreshed_at'))}).")
        elif not datasets:
            say("⚠ This draft didn't record which Power BI datasets it read, so newer refreshes can't be checked.")
        known = latest_refresh([live, run.get("refreshed_at")])
        synced = parse_time(run.get("started_at"))
        if known and synced and parse_time(known) > synced:
            return refuse(f"⚠ Power BI was refreshed at {show_time(known)}, after this draft was synced "
                          f"({show_time(run.get('started_at'))}): the draft may be out of date. Sync again with "
                          f"python -m koc_review run --month {month}, review it, then approve.")

        s = summary(month, run, state, snap)
        say(summary_text(s))
        if not yes:
            try:
                answer = ask("Approve and publish? (y/N) ")
            except EOFError:
                answer = ""
            if answer.strip().lower() not in ("y", "yes"):
                return refuse("Not approved: nothing was changed.")

        ar.approved_at = history.approve_run(month, run["id"], by, db)
        say(f"Approved: {month}, run {run['id']}, by {by.strip()} at {show_time(ar.approved_at)}")

        # the final page (no DRAFT banner), the site of approved months with their PDFs, then publish
        data = snap["data"]
        stored = history.stored_feedback(data.get("month_keys") or [], skip=month, db=db)
        ar.dashboard = render_dashboard({**data, "feedback_by_month": stored}, out_dir / "reports" /
                                        f"{month}-dashboard.html", template)
        say(f"Final report: {ar.dashboard}")
        log = logging.getLogger("koc_review.approve")
        try:
            site = build_site(db, out_dir, template=template, run_month=month, env=env, make_pdf=make_pdf,
                              log=lambda m: (ar.problems.append(m), say(f"  ! {m}")))
            ar.site_dir = site.site_dir
            if month in site.pdfs:
                ar.pdf = out_dir / "reports" / f"{month}-report.pdf"
                say(f"Final PDF: {ar.pdf}")
            say(f"Report website: {site.site_dir} (approved months: {', '.join(site.months)})")
        except Exception as e:  # noqa: BLE001 - the approval stands; publish can be run again
            ar.problems.append(f"Report website / PDF failed: {type(e).__name__}: {e}")
            say(f"  ! {ar.problems[-1]}")
        rr = RunResult(month, run_id=run["id"], pdf=ar.pdf, site_dir=ar.site_dir)
        _say_log = _SayLog(say)
        ar.url = publish_step(month, rr, env, db, False, _say_log, publish_session)
        ar.problems += rr.problems
        if ar.url:
            say(f"Published: {ar.url}")
        elif rr.problems:
            say(f"The month stays approved: publish again with python -m koc_review publish --month {month}")
        if no_email:
            say("Email skipped (--no-email)")
        else:
            try:
                settings = mail.load_mail_settings(env)
                msg = mail.build_management_email(data, snap.get("analysis") or {}, data.get("fb") or {}, settings,
                                                  ar.dashboard, snap.get("errors") or [])
                ar.emails.append(mail.send(msg, settings, dry_run=email_to_file, eml=out_dir / "email" / f"{month}.eml"))
                say(f"Management email: {ar.emails[-1]}")
            except Exception as e:  # noqa: BLE001
                ar.problems.append(f"Management email failed: {e}")
                say(f"  ! {ar.problems[-1]}")
        log.info("approved %s run %s", month, run["id"])
        ar.code = PARTIAL if ar.problems else OK
        return ar
    finally:
        lock.__exit__(None, None, None)
        if own:
            db.close()


class _SayLog:
    """publish_step logs through a logger; approve prints instead."""

    def __init__(self, say: Callable[[str], None]):
        self.say = say

    def _fmt(self, msg: str, *args) -> str:
        return msg % args if args else msg

    def info(self, msg: str, *args) -> None:
        self.say(self._fmt(msg, *args))

    def error(self, msg: str, *args) -> None:
        self.say("  ! " + self._fmt(msg, *args))

    warning = error

