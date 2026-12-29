"""The monthly run end to end, with a fake Power BI fetch, a tiny template and dry-run email."""
import email
import json
import sqlite3
from email import policy

import pytest

from koc_review.delivery import run as R
from koc_review.powerbi.auth import AuthError
from koc_review.render.dashboard import PLACEHOLDER

from test_powerbi_fetch import fetched, write_cfg  # noqa: F401  (pytest fixture)

ENV = {"FEEDBACK_PROVIDER": "rules", "SMTP_HOST": "smtp.example.com", "MAIL_FROM": "r@example.com",
       "MAIL_TO": "ceo@example.com", "ADMIN_EMAIL": "it@example.com"}


@pytest.fixture
def setup(tmp_path, fetched):
    result, _ = fetched
    tpl = tmp_path / "index.html"
    tpl.write_text(f"<html><head></head><body>{PLACEHOLDER}</body></html>", encoding="utf-8")
    return {"out_dir": tmp_path / "output", "template": tpl, "config": write_cfg(tmp_path), "env": ENV,
            "fetcher": lambda month, cfg: json.loads(json.dumps(result))}


def read_eml(p):
    return email.message_from_bytes(p.read_bytes(), policy=policy.default)


def test_dry_run_with_a_failing_report_is_partial(setup):
    out = setup["out_dir"]
    rr = R.run_monthly("2026-11", dry_run=True, **setup)
    assert rr.code == R.PARTIAL and rr.status == "partial"
    # the "Missing" report failed and one KPI failed; both are listed, the rest still ran
    assert any(p.startswith("Missing: report failed") for p in rr.problems)
    assert any(p.startswith("Shop / Broken:") for p in rr.problems)
    dash = out / "reports" / "2026-11-dashboard.html"
    assert rr.dashboard == dash and "Shop report" in dash.read_text(encoding="utf-8")
    data = json.loads((out / "history" / "2026-11.json").read_text(encoding="utf-8"))["data"]
    assert data["problems"] == rr.problems and data["fb"]["source"] == "rules"
    assert data["default"] == {"from": 3, "to": 3, "compare": "prev"}
    con = sqlite3.connect(out / "history" / "koc_review.db")
    assert con.execute("SELECT month, status FROM runs").fetchall() == [("2026-11", "partial")]
    assert con.execute("SELECT COUNT(*) FROM kpi_values").fetchone()[0] > 0
    assert rr.summary == "2 better · 1 about the same · 0 worse"
    assert not (out / "email" / "2026-11.eml").exists()             # a draft: management gets nothing yet
    admin = read_eml(out / "email" / "2026-11-failure.eml")
    assert admin["To"] == "it@example.com" and "finished with problems" in admin["Subject"]
    log = rr.log_file.read_text(encoding="utf-8")
    assert "Overall, compared with October 2026: 2 better · 1 about the same · 0 worse" in log and "Finished: partial (exit 1)" in log
    assert "  Shop: 2 better · 1 about the same · 0 worse" in log
    assert "feedback_by_month" not in data                         # the stored feedback is not saved again
    assert not (out / "run.lock").exists()                         # released
    assert "tok" not in log                                        # no tokens in the log


def test_management_email_is_sent_when_the_draft_is_approved(setup):
    from koc_review.delivery.approve import approve_month
    out = setup["out_dir"]
    R.run_monthly("2026-11", dry_run=True, **setup)
    ar = approve_month("2026-11", "Admin", yes=True, env=ENV, out_dir=out, template=setup["template"],
                       refresh_checker=None, make_pdf=_fake_pdf, email_to_file=True, say=lambda _m: None)
    m = read_eml(out / "email" / "2026-11.eml")
    assert m["Subject"] == "KOC Monthly Review – November 2026 – 2 better · 1 about the same · 0 worse than October"
    assert "Missing: report failed" in m.get_body(("html",)).get_content()
    assert [a.get_filename() for a in m.iter_attachments()] == ["2026-11-dashboard.html"]
    assert ar.emails and '"draft"' not in ar.dashboard.read_text(encoding="utf-8")


def _fake_pdf(page, out, title, env=None):
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"%PDF-1.4 " + title.encode())
    return out


def test_expired_login_fails_with_the_fix_and_no_management_email(setup):
    def expired(month, cfg):
        raise AuthError("Not logged in to Power BI (or the login expired). Run: python -m koc_review login")
    setup["fetcher"] = expired
    out = setup["out_dir"]
    rr = R.run_monthly("2026-11", dry_run=True, **setup)
    assert rr.code == R.FAILED and rr.dashboard is None
    assert not (out / "email" / "2026-11.eml").exists()
    text = read_eml(out / "email" / "2026-11-failure.eml").get_content()
    assert "Fix: run python -m koc_review login on the server, then re-run:" in text
    assert "The Power BI login has expired." in text
    (run,) = sqlite3.connect(out / "history" / "koc_review.db").execute("SELECT status, errors FROM runs").fetchall()
    assert run[0] == "failed" and "login" in run[1]


def test_unexpected_error_fails_the_run_and_is_recorded(setup, monkeypatch):
    import koc_review.render.dashboard as rd
    monkeypatch.setattr(rd, "render_dashboard", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    rr = R.run_monthly("2026-11", dry_run=True, **setup)
    assert rr.code == R.FAILED and "Run failed: OSError: disk full" in rr.problems
    (status,) = sqlite3.connect(setup["out_dir"] / "history" / "koc_review.db").execute("SELECT status FROM runs").fetchone()
    assert status == "failed"


def test_clean_run_is_ok_and_no_email_skips_email(setup, fetched):
    result, _ = fetched
    clean = json.loads(json.dumps(result))
    clean["departments"] = [d for d in clean["departments"] if d["name"] != "Missing"]
    for k in clean["departments"][0]["kpis"]:
        k["error"] = None if k["name"] in ("Broken", "Broken %") else k["error"]
    setup["config"].departments = [d for d in setup["config"].departments if d.name != "Missing"]
    for k in setup["config"].departments[0].kpis:
        if k.name in ("Broken", "Broken %"):
            k.source_error = "known bug in the measure"
    setup["fetcher"] = lambda month, cfg: clean
    rr = R.run_monthly("2026-11", no_email=True, **setup)
    assert rr.code == R.OK and rr.problems == [] and rr.emails == []
    assert not (setup["out_dir"] / "email").exists()
    # re-running the month supersedes the first run
    rr2 = R.run_monthly("2026-11", no_email=True, **setup)
    rows = sqlite3.connect(setup["out_dir"] / "history" / "koc_review.db").execute(
        "SELECT id, status FROM runs ORDER BY id").fetchall()
    assert rows == [(rr.run_id, "superseded"), (rr2.run_id, "ok")]


def test_lock_stops_a_second_run(setup):
    lock = setup["out_dir"] / "run.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("{}")
    rr = R.run_monthly("2026-11", dry_run=True, **setup)
    assert rr.code == R.FAILED and "another run is in progress" in rr.problems[0]
    assert lock.exists()                                           # someone else's lock is left alone


def test_stale_lock_is_taken_over(setup):
    import os
    import time
    lock = setup["out_dir"] / "run.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("{}")
    old = time.time() - R.LOCK_STALE_S - 60
    os.utime(lock, (old, old))
    assert R.run_monthly("2026-11", dry_run=True, **setup).code == R.PARTIAL


def test_bad_month_is_rejected(setup):
    with pytest.raises(ValueError):
        R.run_monthly("2026-13", **setup)


def test_the_ai_model_is_in_the_run_log_and_history(setup):
    from koc_review.delivery import history as H
    from koc_review.feedback.ai import FeedbackError

    def gemini(system, prompt, schema, env):
        raise FeedbackError("gemini: HTTP 404: models/x is no longer available")
    env = ENV | {"FEEDBACK_PROVIDER": "gemini", "GEMINI_MODEL": "gemini-3.5-flash-lite"}
    rr = R.run_monthly("2026-11", dry_run=True, **(setup | {"env": env}), feedback_callers={"gemini": gemini})
    assert rr.feedback_model == "gemini-3.5-flash-lite" and rr.feedback_source == "rules"
    log = rr.log_file.read_text(encoding="utf-8")
    assert "AI feedback: provider gemini, model gemini-3.5-flash-lite" in log
    assert "AI feedback not used (model gemini-3.5-flash-lite): gemini: HTTP 404" in log
    db = setup["out_dir"] / "history" / "koc_review.db"
    (run,) = H.list_runs(db)
    assert run["feedback_model"] == "gemini-3.5-flash-lite"
    assert "gemini-3.5-flash-lite" in H.format_runs([run])
    snap = json.loads((setup["out_dir"] / "history" / "2026-11.json").read_text(encoding="utf-8"))
    assert snap["feedback_model"] == "gemini-3.5-flash-lite"


def test_old_history_database_gets_the_model_column(tmp_path):
    from koc_review.delivery import history as H
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, month TEXT NOT NULL, started_at TEXT "
                "NOT NULL, finished_at TEXT, status TEXT NOT NULL, feedback_source TEXT, errors TEXT)")
    con.execute("INSERT INTO runs (month, started_at, status) VALUES ('2026-10', 'x', 'ok')")
    con.commit()
    con.close()
    (run,) = H.list_runs(db)
    assert run["feedback_model"] is None and run["month"] == "2026-10"
    H.finish_run(H.start_run("2026-11", db), "failed", feedback_model="claude-opus-5-5", db=db)
    assert H.list_runs(db)[0]["feedback_model"] == "claude-opus-5-5"


def test_ai_gaps_are_logged_and_the_raw_answer_saved(setup):
    names = ["Shop", "Missing"]

    def gemini(system, prompt, schema, env):
        return json.dumps({"in_30_seconds": ["November 2026 review."], "went_well": [], "needs_work": [],
                           "sections": {"Shop": {"went_well": []}}})
    env = ENV | {"FEEDBACK_PROVIDER": "gemini"}
    rr = R.run_monthly("2026-11", dry_run=True, **(setup | {"env": env}), feedback_callers={"gemini": gemini})
    assert rr.feedback_source == "gemini (gemini-3.5-flash-lite)"
    log = rr.log_file.read_text(encoding="utf-8")
    assert "AI feedback gap filled: sections['Shop'].needs_work missing: rule-based needs_work used" in log
    assert "AI feedback gap filled: sections['Missing'] missing: rule-based section used" in log
    raw = setup["out_dir"] / "logs" / "2026-11-ai-response.json"
    assert f"Raw AI answer saved: {raw}" in log
    saved = json.loads(raw.read_text(encoding="utf-8"))
    assert saved["model"] == "gemini-3.5-flash-lite" and len(saved["attempts"]) == 1
    assert set(json.loads(saved["attempts"][0]["response"])["sections"]) <= set(names)


def test_report_pilot_labels_the_email_and_dashboard_data(setup):
    setup["env"] = {**ENV, "REPORT_PILOT": "true"}
    from koc_review.delivery.approve import approve_month
    R.run_monthly("2026-11", dry_run=True, **setup)
    out = setup["out_dir"]
    approve_month("2026-11", "Admin", yes=True, env=setup["env"], out_dir=out, template=setup["template"],
                  refresh_checker=None, make_pdf=_fake_pdf, email_to_file=True, say=lambda _m: None)
    assert read_eml(out / "email" / "2026-11.eml")["Subject"].startswith("KOC Monthly Review (pilot) – November 2026")
    assert json.loads((out / "history" / "2026-11.json").read_text(encoding="utf-8"))["data"]["pilot"] is True
    assert "Pilot run" in sorted((out / "logs").glob("*.log"))[-1].read_text(encoding="utf-8")


@pytest.mark.parametrize("value, expected", [("", False), ("false", False), ("no", False), ("0", False),
                                             ("true", True), ("TRUE", True), ("yes", True), ("1", True)])
def test_report_pilot_setting(value, expected):
    from koc_review.settings import report_pilot
    assert report_pilot({"REPORT_PILOT": value}) is expected
    assert report_pilot({}) is False


def test_the_page_carries_the_stored_feedback_of_earlier_runs(setup):
    out = setup["out_dir"]
    hist = out / "history"
    from koc_review.analysis.period import analyze_period
    from koc_review.delivery import history as H
    from test_history import data as small
    d = small()
    for month, fb in (("2026-10", {"format": 3, "in_30_seconds": ["October in short."]}),
                      ("2026-09", {"overall_summary": "an old average-era text"})):
        rid = H.start_run(month, hist / "koc_review.db")
        H.finish_run(rid, "ok", data=d, res=analyze_period(d, 3, 3, "prev"), fb=fb, db=hist / "koc_review.db")
        H.approve_run(month, rid, "Admin", hist / "koc_review.db")          # only approved months' feedback
    rr = R.run_monthly("2026-11", dry_run=True, **setup)
    page = rr.dashboard.read_text(encoding="utf-8")
    assert "October in short." in page and "an old average-era text" not in page
    assert "Written feedback of earlier runs in the page: 2026-10" in rr.log_file.read_text(encoding="utf-8")
    snap = json.loads((hist / "2026-11.json").read_text(encoding="utf-8"))
    assert "feedback_by_month" not in snap["data"]
