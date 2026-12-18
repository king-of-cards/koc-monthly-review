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
    m = read_eml(out / "email" / "2026-11.eml")
    assert m["Subject"].startswith("KOC Monthly Review – November 2026 – Health")
    assert "Missing: report failed" in m.get_body(("html",)).get_content()
    assert [a.get_filename() for a in m.iter_attachments()] == ["2026-11-dashboard.html"]
    admin = read_eml(out / "email" / "2026-11-failure.eml")
    assert admin["To"] == "it@example.com" and "finished with problems" in admin["Subject"]
    log = rr.log_file.read_text(encoding="utf-8")
    assert "Overall health" in log and "Finished: partial (exit 1)" in log
    assert not (out / "run.lock").exists()                         # released
    assert "tok" not in log                                        # no tokens in the log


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
