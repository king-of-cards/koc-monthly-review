"""The monthly run: one command does everything.

  python -m koc_review run [--month YYYY-MM] [--dry-run] [--no-email]

Steps: lock -> Power BI login check (silent, never interactive) -> fetch 25 months (+ the current
month so far) -> coverage table -> analyze -> numbers to confirm (xlsx) -> feedback (AI or rules) ->
render dashboard -> save history -> email. The current month so far is shown on the page only: it is
never judged, never in the feedback or email, and never saved in the history.

  - One report failing doesn't stop the others: it is listed on the dashboard and in the email,
    and the admin gets a failure email too. The run is then "partial".
  - An expired login, a fetch that can't start, or any other error before the dashboard exists
    fails the run: the admin gets a failure email with the fix. Nothing goes to management.
  - Exit code 0 ok, 1 partial, 2 failed.
  - Log: output/logs/<YYYY-MM-DD>.log; raw AI answers: output/logs/<YYYY-MM>-ai-response.json. Lock: output/run.lock (a lock older than 12 hours is stale).
  - --dry-run writes the emails to output/email/*.eml instead of sending them (Power BI is still
    read, read-only as always). --no-email skips email entirely.
"""
from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from ..paths import OUTPUT_DIR, TEMPLATE_FILE

N_MONTHS = 25
LOCK_STALE_S = 12 * 3600
OK, PARTIAL, FAILED = 0, 1, 2
STATUS = {OK: "ok", PARTIAL: "partial", FAILED: "failed"}


class RunLocked(Exception):
    pass


@dataclass
class RunResult:
    month: str
    code: int = OK
    problems: list[str] = field(default_factory=list)
    run_id: int | None = None
    dashboard: Path | None = None
    snapshot: Path | None = None
    emails: list[str] = field(default_factory=list)
    log_file: Path | None = None
    summary: str | None = None             # 'Better 4 · Steady 2 · Worse 3' (all departments)
    feedback_source: str | None = None
    feedback_model: str | None = None      # the AI model used or tried (None: FEEDBACK_PROVIDER=rules)
    feedback_by: str | None = None         # who wrote the feedback, for the run output
    hidden_blocks: list[str] = field(default_factory=list)  # blocks hidden for no report-month data
    confirm_file: Path | None = None        # output/confirm/<month>-numbers-to-confirm.xlsx
    reading_list: Path | None = None        # output/confirm/<month>-reading-list.md

    @property
    def status(self) -> str:
        return STATUS[self.code]


def feedback_by(fb: dict) -> str:
    """'gemini (gemini-3.5-flash-lite)' / 'gemini (gemini-x), the fallback model: gemini-y was busy' /
    'the built-in rules (AI not used: ...)'."""
    if fb.get("source") and fb["source"] != "rules":
        if fb.get("ai_fallback_model"):
            return f"{fb['source']}, the fallback model (the main model was busy)"
        return fb["source"]
    why = fb.get("fallback_reason")
    if not why:
        return "the built-in rules"
    tried = f"{fb.get('ai_provider')} ({fb.get('ai_model')})" if fb.get("ai_model") else fb.get("ai_provider") or "the AI"
    return f"the built-in rules (AI not used, last tried {tried}: {why[:120]})"


# ---------- lock ----------
class Lock:
    def __init__(self, path: Path):
        self.path = path

    def __enter__(self) -> "Lock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and time.time() - self.path.stat().st_mtime > LOCK_STALE_S:
            self.path.unlink(missing_ok=True)          # left behind by a crashed run
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise RunLocked(f"another run is in progress ({self.path} exists; "
                            "delete it if no run is active)") from None
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps({"pid": os.getpid(), "started": datetime.now().isoformat(timespec="seconds")}))
        return self

    def __exit__(self, *exc) -> None:
        self.path.unlink(missing_ok=True)


# ---------- logging ----------
def make_logger(log_dir: Path) -> tuple[logging.Logger, Path]:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"{date.today().isoformat()}.log"
    log = logging.getLogger(f"koc_review.run.{log_dir}")
    log.setLevel(logging.INFO)
    log.propagate = False
    for h in list(log.handlers):
        log.removeHandler(h)
        h.close()
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
    sh = logging.StreamHandler()
    sh.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(fh)
    log.addHandler(sh)
    return log, log_file


# ---------- what failed in a fetch ----------
def fetch_problems(result: dict, config) -> list[str]:
    """Reports and KPIs that failed to fetch. Known source errors (source_error in kpis.yaml) and
    KPIs without a source are expected and not listed."""
    known = {(d.name, k.name) for d in config.departments for k in d.kpis if k.source_error or k.unavailable}
    out = []
    for d in result["departments"]:
        if d.get("error"):
            out.append(f"{d['name']}: report failed - {d['error']}")
            continue
        failed = [k for k in d["kpis"] if k.get("error") and (d["name"], k["name"]) not in known]
        fetchable = [k for k in d["kpis"] if (d["name"], k["name"]) not in known]
        if fetchable and len(failed) == len(fetchable):
            out.append(f"{d['name']}: report failed - every KPI failed (first error: {failed[0]['error'][:200]})")
        else:
            out += [f"{d['name']} / {k['name']}: {k['error'][:200]}" for k in failed]
        out += [f"{d['name']} / {b['name']} (breakdown): {b['error'][:200]}" for b in d.get("breakdowns", [])
                if b.get("error")]
    return out


def _is_auth_error(e: Exception) -> bool:
    from ..powerbi.auth import AuthError
    from ..powerbi.client import PowerBIAuthError
    return isinstance(e, (AuthError, PowerBIAuthError))


# ---------- the run ----------
def default_fetcher(month: str, config) -> dict:
    """Silent login check, then the read-only fetch. Never prompts."""
    from ..powerbi.auth import get_token
    from ..powerbi.client import PowerBIClient
    from ..powerbi.fetch import fetch, fetch_so_far
    from ..settings import load_powerbi_settings

    settings = load_powerbi_settings()
    if not settings.workspace_id:
        raise ValueError("Missing in .env: POWERBI_WORKSPACE_ID")
    get_token(settings)                              # raises AuthError if the login expired
    client = PowerBIClient(lambda: get_token(settings))
    result = fetch(client, settings.workspace_id, config, month, N_MONTHS)
    try:                                             # the current month so far: shown, never judged or saved
        result["so_far"] = fetch_so_far(client, settings.workspace_id, config, result)
    except Exception as e:  # noqa: BLE001 - the month's report must not depend on it
        result["so_far"] = {"error": f"{type(e).__name__}: {e}"}
    return result


def run_monthly(month: str, *, dry_run: bool = False, no_email: bool = False,
                out_dir: Path = OUTPUT_DIR, template: Path = TEMPLATE_FILE,
                fetcher: Callable[[str, Any], dict] | None = None, config=None,
                env: dict | None = None, feedback_callers: dict | None = None,
                feedback_sleep: Callable[[float], None] = time.sleep) -> RunResult:
    from ..analysis.checks import coverage, coverage_markdown, coverage_table
    from ..analysis.dashboard import build_dashboard_data, so_far_page
    from ..analysis.period import analyze_period, summary_text
    from ..config import load_config
    from ..feedback import ai
    from ..powerbi.fetch import consistency_checks, cross_checks, month_list, save as save_fetch, segment_checks
    from ..render.dashboard import render_dashboard
    from ..settings import read_env, report_pilot
    from . import email as mail
    from . import history
    from .confirm import write_confirm_xlsx
    from .reading_list import write_reading_list

    month_list(month, 1)                              # validates YYYY-MM
    log, log_file = make_logger(out_dir / "logs")
    rr = RunResult(month, log_file=log_file)
    env = read_env() if env is None else env
    db = out_dir / "history" / "koc_review.db"
    settings = mail.load_mail_settings(env)
    email_dir = out_dir / "email"

    def admin_email(failed: bool, login_expired: bool = False) -> None:
        if no_email:
            return
        try:
            msg = mail.build_failure_email(month, rr.problems, settings, failed=failed,
                                           login_expired=login_expired, log_file=log_file)
            rr.emails.append(mail.send(msg, settings, dry_run=dry_run, eml=email_dir / f"{month}-failure.eml",
                                       admin=True))
            log.info("Admin email: %s", rr.emails[-1])
        except Exception as e:  # noqa: BLE001 - the run result must still be recorded
            log.error("Admin email failed: %s", e)

    try:
        lock = Lock(out_dir / "run.lock")
        lock.__enter__()
    except RunLocked as e:
        log.error(str(e))
        rr.code, rr.problems = FAILED, [str(e)]
        return rr

    try:
        log.info("KOC Monthly Review run for %s%s%s", month, " (dry run)" if dry_run else "",
                 " (no email)" if no_email else "")
        rr.run_id = history.start_run(month, db)
        config = config or load_config()

        # 1-2. login check + fetch
        try:
            result = (fetcher or default_fetcher)(month, config)
        except Exception as e:  # noqa: BLE001
            login = _is_auth_error(e)
            rr.code = FAILED
            rr.problems.append(f"Power BI login expired or missing: {e}. Fix: {mail.LOGIN_FIX}." if login
                               else f"Fetch failed: {type(e).__name__}: {e}")
            log.error(rr.problems[-1])
            history.finish_run(rr.run_id, "failed", errors=rr.problems, db=db)
            admin_email(failed=True, login_expired=login)
            return rr
        save_fetch(result, out_dir / "fetch")
        rr.problems += fetch_problems(result, config)
        for p in rr.problems:
            log.warning("Problem: %s", p)
        log.info("Fetched %s months (%s to %s) from %d reports", len(result["months"]), result["months"][0],
                 result["months"][-1], len(result["departments"]))
        for c in cross_checks(result):
            (log.warning if c["result"].startswith("MISMATCH") else log.info)(
                "Cross-check %s / %s %s: ours %s, %s %s -> %s", c["dept"], c["kpi"], c["month"],
                c["ours_text"], c["label"], c["theirs_text"], c["result"])
        cons = [c for c in consistency_checks(result) if c["month"] == month]
        fails = [c for c in cons if c["ok"] is False]
        log.info("Consistency checks (%s): %d of %d add up", month, sum(1 for c in cons if c["ok"]), len(cons))
        for c in fails:
            log.warning("CONSISTENCY FAILS %s / %s: %s", c["dept"], c["label"], c["result"])
        for c in segment_checks(result):
            if c["month"] == month:
                (log.info if c["mismatches"] == 0 else log.warning)(
                    "Check %s / %s %s (%s): %s", c["dept"], c["segment"], c["column"], c["month"], c["result"])

        cov = coverage(result, config)
        log.info("Data coverage (first month with data per number, up to %s):", month)
        for line in coverage_table(cov):
            log.info("  %s", line)
        cov_file = out_dir / "coverage" / f"{month}-coverage.md"
        cov_file.parent.mkdir(parents=True, exist_ok=True)
        cov_file.write_text(f"# Data coverage - {month}\n\n" + coverage_markdown(cov, month), encoding="utf-8")
        log.info("Coverage: %s", cov_file)

        # 3. analyze the run month vs the month before
        data = build_dashboard_data(result, config, with_feedback=False)
        i = data["month_keys"].index(month)
        data["default"] = {"from": i, "to": i, "compare": "prev"}
        data["month_label"] = data["months_full"][i]
        data["problems"] = rr.problems
        data["pilot"] = report_pilot(env)
        label = data["months_full"][i]
        for d in result["departments"]:
            for k in d["kpis"]:
                if k.get("left_out"):
                    log.warning("Left out (not %s's value): %s / %s: %s", label, d["name"], k["name"], "; ".join(k["warnings"]))
        n_ok, n_all = data["checked"]
        log.info("%d of %d numbers match Power BI (confirmed independently)", n_ok, n_all)
        rr.confirm_file = write_confirm_xlsx(data, out_dir, config)
        log.info("Numbers to confirm: %s", rr.confirm_file)
        from ..powerbi.readings import load_readings
        rr.reading_list = write_reading_list(data, out_dir, config, load_readings())
        log.info("Reading list for hand checks: %s", rr.reading_list)
        sf = result.get("so_far")
        page_so_far = so_far_page(sf, data) if isinstance(sf, dict) else None
        if page_so_far:
            log.info("%s so far (%s): %d numbers shown, not judged and not saved", page_so_far["name"],
                     page_so_far["range"], len(page_so_far["values"]))
            for err in sf.get("errors") or []:
                log.warning("So far: %s", err)
        elif isinstance(sf, dict) and sf.get("error"):
            log.warning("So far not fetched: %s", sf["error"])
        rr.hidden_blocks = list(data.get("hidden_blocks") or [])
        if rr.hidden_blocks:
            log.info("Blocks hidden for no %s data (%d): %s", label, len(rr.hidden_blocks), "; ".join(rr.hidden_blocks))
        else:
            log.info("Blocks hidden for no %s data: none", label)
        for n in data.get("notices") or []:
            log.info("Note for Data housekeeping: %s: %s", n["dept"], n["text"])
        if data["pilot"]:
            log.info("Pilot run (REPORT_PILOT=true): emails and dashboard are labelled as a pilot")
        res = analyze_period(data, i, i, "prev")
        rr.summary = summary_text(res["summary"])
        log.info("Overall, compared with %s: %s (%s)", data["months_full"][res["compare_range"][0]] if res.get("compare_range") and res["compare_range"][0] >= 0 else "nothing", rr.summary, res["summary"]["verdict"])
        for rd in res["depts"]:
            log.info("  %s: %s", rd["name"], summary_text(rd["summary"]))

        # 4. feedback
        fb = ai.build(data, res, env=env, callers=feedback_callers, log_dir=out_dir / "logs",
                      log=lambda line: log.warning("AI provider busy: %s", line), sleep=feedback_sleep)
        data["fb"] = fb
        rr.feedback_source, rr.feedback_model = fb["source"], fb.get("ai_model")
        if fb.get("ai_provider"):
            log.info("AI feedback: provider %s, model %s", fb["ai_provider"], fb.get("ai_model") or "(not set)")
        for gap in fb.get("ai_fixes") or []:
            log.info("AI feedback gap filled: %s", gap)
        for why in fb.get("ai_retry_reasons") or []:
            log.warning("AI feedback retried because: %s", why)
        if (fb.get("ai_attempts") or 0) > 1:
            log.info("AI feedback needed a retry (%s attempts)", fb["ai_attempts"])
        if fb.get("fallback_reason"):
            log.warning("AI feedback not used (model %s): %s", fb.get("ai_model") or "(not set)", fb["fallback_reason"])
        if fb.get("ai_response_file"):
            log.info("Raw AI answer saved: %s", fb["ai_response_file"])
        rr.feedback_by = feedback_by(fb)
        log.info("Feedback written by %s", rr.feedback_by)

        # 5. dashboard
        # the written feedback of earlier months that were run, for the Month dropdown (not saved in the snapshot)
        stored = history.stored_feedback(data["month_keys"], skip=month, db=db)
        if stored:
            log.info("Written feedback of earlier runs in the page: %s", ", ".join(sorted(stored)))
        rr.dashboard = render_dashboard({**data, "feedback_by_month": stored, "so_far": page_so_far},
                                        out_dir / "reports" / f"{month}-dashboard.html", template)
        log.info("Dashboard: %s", rr.dashboard)

        # 6. history
        rr.code = PARTIAL if rr.problems else OK
        rr.snapshot = history.finish_run(rr.run_id, rr.status, errors=rr.problems, data=data, res=res, fb=fb,
                                         feedback_source=fb["source"], feedback_model=fb.get("ai_model"), db=db)
        log.info("History: run %s saved (%s), snapshot %s", rr.run_id, rr.status, rr.snapshot)

        # 7. email
        if no_email:
            log.info("Email skipped (--no-email)")
        else:
            try:
                msg = mail.build_management_email(data, res, fb, settings, rr.dashboard, rr.problems)
                rr.emails.append(mail.send(msg, settings, dry_run=dry_run, eml=email_dir / f"{month}.eml"))
                log.info("Management email: %s", rr.emails[-1])
            except Exception as e:  # noqa: BLE001
                rr.problems.append(f"Management email failed: {e}")
                rr.code = PARTIAL
                log.error(rr.problems[-1])
                history.update_run(rr.run_id, rr.status, rr.problems, db=db)
            if rr.problems:
                admin_email(failed=False)
        return rr
    except Exception as e:  # noqa: BLE001 - anything unexpected fails the run, with a record of why
        rr.code = FAILED
        rr.problems.append(f"Run failed: {type(e).__name__}: {e}")
        log.exception("Run failed")
        if rr.run_id is not None:
            try:
                history.update_run(rr.run_id, "failed", rr.problems, db=db)
            except Exception:  # noqa: BLE001
                log.exception("Could not record the failure in the history")
        admin_email(failed=True)
        return rr
    finally:
        log.info("Finished: %s (exit %d)", rr.status, rr.code)
        lock.__exit__(None, None, None)
        for h in list(log.handlers):
            h.close()
