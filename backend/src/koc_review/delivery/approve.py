"""Approve: the admin's sign-off that turns a month's draft into the final, published report.

  python -m koc_review approve --month YYYY-MM --by "<name or email>" [--yes] [--no-email]
                               [--force --reason "<why>"]

Flow per month: SYNC (`run`, a draft, can repeat) -> REVIEW (the draft page and PDF in output/reports/)
-> APPROVE (this): final, locked, published. Nothing reaches management before it.

  1. Refuses when the month has no draft, or is already approved.
  2. When Power BI was refreshed after the draft was synced, re-reads the month's numbers (read-only)
     and compares them with the draft, with the re-check tolerance (within 5%, 5 points for a
     percentage, ±1 for a count under 20). Nothing changed: approves as normal. Something changed:
     lists it and refuses ("Sync again first"), unless --force --reason "<why>" is given; that approval
     is recorded with who, why and what had changed (runs / months approval_note). The refresh times
     are read live (GET only); if Power BI can't be reached, the last refresh known at sync is used.
  3. Shows a short summary and asks "Approve and publish? (y/N)" (--yes skips the question: for the
     admin page later).
  4. Marks the run approved (locked), renders the final page and PDF without the DRAFT banner, rebuilds
     the report website (approved months only), publishes it when PUBLISH=cloudflare and records the
     URLs in the reports table, then sends the management email (unless --no-email).
  5. Drafts synced before an approval are kept 90 days after it, then pruned (history.prune_old_drafts).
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
    changed: list[str] = field(default_factory=list)      # numbers that changed since the draft


@dataclass
class DraftCheck:
    """What approve checks before asking: message = why it can't be approved (None: it can)."""
    month: str
    message: str | None = None
    run: dict | None = None
    state: dict | None = None
    snap: dict | None = None
    summary: dict | None = None
    changed: list[str] = field(default_factory=list)       # changed since the sync (needs --force + reason)
    refreshed_at: str | None = None                        # the latest Power BI refresh known
    notes: list[str] = field(default_factory=list)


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


def refetch_month(month: str, config=None) -> dict:
    """The month's numbers read again from Power BI (read-only; two months, the second for ratios' context)."""
    from ..config import load_config
    from ..powerbi.auth import get_token
    from ..powerbi.client import PowerBIClient
    from ..powerbi.fetch import fetch
    from ..settings import load_powerbi_settings
    s = load_powerbi_settings()
    if not s.workspace_id:
        raise ValueError("POWERBI_WORKSPACE_ID is not set")
    get_token(s)
    client = PowerBIClient(lambda: get_token(s))
    return fetch(client, s.workspace_id, config or load_config(), month, 2)


def changes_since_draft(data: dict, fresh: dict, month: str) -> list[str]:
    """The draft's shown numbers for the month against a fresh fetch: 'Store Sales / Orders: 541 in the
    draft, now 560'. Within the re-check tolerance (reading_gap) counts as unchanged."""
    from ..powerbi.fetch import fmt_value, reading_gap
    i = (data.get("month_keys") or []).index(month)
    j = fresh["months"].index(month)
    now = {(d["name"], k.get("key")): k for d in fresh["departments"] for k in d["kpis"]}
    out = []
    for d in data.get("depts") or []:
        for k in d.get("kpis") or []:
            if k.get("unavailable"):
                continue
            vals = k.get("values") or []
            old = vals[i] if i < len(vals) else None
            fk = now.get((d["name"], k.get("key")))
            new = None if fk is None or fk.get("error") or not fk.get("values") else fk["values"][j]
            if old is None and new is None:
                continue
            fmt = k.get("format") or "number"
            if old is None or new is None:
                out.append(f"{d['name']} / {k['name']}: {fmt_value(old, fmt) if old is not None else 'no value'} in "
                           f"the draft, now {fmt_value(new, fmt) if new is not None else 'no value'}")
            elif abs(new - old) > reading_gap(old, fmt) + 1e-9:
                out.append(f"{d['name']} / {k['name']}: {fmt_value(old, fmt)} in the draft, now {fmt_value(new, fmt)}")
    return out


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


def check_draft(month: str, db: Any, *, say: Callable[[str], None] = print,
                refresh_checker: Callable[[list[str]], str | None] | None = power_bi_refresh,
                refetcher: Callable[[str], dict] | None = refetch_month) -> DraftCheck:
    """The month's current draft and whether it can be approved: no draft / already approved (message),
    and, when Power BI was refreshed after the sync, the numbers that changed since (changed)."""
    from . import history
    ck = DraftCheck(month)

    def note(m: str) -> None:
        ck.notes.append(m)
        say(m)
    state = history.month_state(month, db)
    ck.state = state
    if state and state["status"] == "approved":
        ck.message = (f"{month} is already approved (run {state['approved_run_id']}, by {state['approved_by']} "
                      f"at {show_time(state['approved_at'])}). To change it: python -m koc_review run "
                      f"--month {month} --reopen --by \"<name>\", then approve the new draft.")
        return ck
    if not state or not state.get("run_id"):
        ck.message = f"No draft for {month} to approve: sync it first with python -m koc_review run --month {month}"
        return ck
    run = history.run_row(state["run_id"], db)
    snap = history.snapshot_of(state["run_id"], db)
    if not run or not snap or run.get("approval") != "draft":
        ck.message = (f"No draft for {month} to approve (run {state['run_id']} has no saved report): sync it "
                      f"again with python -m koc_review run --month {month}")
        return ck
    ck.run, ck.snap = run, snap
    datasets = json.loads(run.get("datasets") or "[]")
    live = None
    if refresh_checker and datasets:
        try:
            live = refresh_checker(datasets)
        except Exception as e:  # noqa: BLE001 - fall back to what the sync saw
            note(f"⚠ Couldn't check Power BI for newer refreshes ({type(e).__name__}: {e}); using the last "
                 f"refresh known at sync time ({show_time(run.get('refreshed_at'))}).")
    elif not datasets:
        note("⚠ This draft didn't record which Power BI datasets it read, so newer refreshes can't be checked.")
    known = latest_refresh([live, run.get("refreshed_at")])
    ck.refreshed_at = known
    synced = parse_time(run.get("started_at"))
    if known and synced and parse_time(known) > synced:
        note(f"Power BI was refreshed at {show_time(known)}, after this draft was synced "
             f"({show_time(run.get('started_at'))}): reading {month}'s numbers again to compare with the draft…")
        try:
            ck.changed = changes_since_draft(snap["data"], refetcher(month), month)
        except Exception as e:  # noqa: BLE001
            ck.changed = [f"the numbers could not be read again ({type(e).__name__}: {e})"]
        if not ck.changed:
            note("Nothing changed beyond the re-check tolerance: the draft still stands.")
    ck.summary = summary(month, run, state, snap)
    return ck


def preview_approval(month: str, *, env: dict | None = None, out_dir: Path = OUTPUT_DIR, db: Any = None,
                     say: Callable[[str], None] = lambda _m: None,
                     refresh_checker: Callable[[list[str]], str | None] | None = power_bi_refresh,
                     refetcher: Callable[[str], dict] | None = refetch_month, db_connector: Any = None) -> DraftCheck:
    """check_draft on its own (read-only, no lock): what the admin page shows before "Approve & publish"."""
    from ..settings import read_env
    from . import db as dbmod
    env = read_env() if env is None else env
    own = db is None
    try:
        db = db or dbmod.open_database(env, sqlite_path=out_dir / "history" / "koc_review.db", connector=db_connector)
    except dbmod.DatabaseError as e:
        return DraftCheck(month, message=f"History database: {e}")
    try:
        return check_draft(month, db, say=say, refresh_checker=refresh_checker, refetcher=refetcher)
    finally:
        if own:
            db.close()


def approve_month(month: str, by: str, *, yes: bool = False, no_email: bool = False, env: dict | None = None,
                  out_dir: Path = OUTPUT_DIR, template: Path = TEMPLATE_FILE, db: Any = None,
                  ask: Callable[[str], str] = input, say: Callable[[str], None] = print,
                  refresh_checker: Callable[[list[str]], str | None] | None = power_bi_refresh,
                  make_pdf: Callable[..., Path] | None = None, publish_session: Any = None,
                  db_connector: Any = None, email_to_file: bool = False, force: bool = False,
                  reason: str | None = None, refetcher: Callable[[str], dict] | None = refetch_month,
                  today: str | None = None) -> ApproveResult:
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
    if force and not (reason or "").strip():
        return refuse('--force needs a reason: --reason "<why it is approved anyway>"')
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
        ck = check_draft(month, db, say=say, refresh_checker=refresh_checker, refetcher=refetcher)
        if ck.message:
            return refuse(ck.message)
        run, state, snap = ck.run, ck.state, ck.snap
        ar.run_id, ar.changed = run["id"], ck.changed
        note = None
        if ck.changed:
            if not force:
                return refuse("Sync again first: since the draft was synced, these changed:\n"
                              + "\n".join(f"  - {c}" for c in ck.changed)
                              + f"\nSync with python -m koc_review run --month {month}, review it, then approve "
                              "(or approve this draft anyway with --force --reason \"<why>\").")
            note = (f"Approved with --force by {by.strip()}: {reason.strip()}. Changed since the draft: "
                    + "; ".join(ck.changed))
            say("⚠ " + note)

        say(summary_text(ck.summary))
        if not yes:
            try:
                answer = ask("Approve and publish? (y/N) ")
            except EOFError:
                answer = ""
            if answer.strip().lower() not in ("y", "yes"):
                return refuse("Not approved: nothing was changed.")

        ar.approved_at = history.approve_run(month, run["id"], by, db, note=note)
        say(f"Approved: {month}, run {run['id']}, by {by.strip()} at {show_time(ar.approved_at)}"
            + (" (forced)" if note else ""))
        pruned = history.prune_old_drafts(db, today=today)
        if pruned:
            say(f"Old drafts pruned (more than 90 days after their month's approval): runs {', '.join(map(str, pruned))}")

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

