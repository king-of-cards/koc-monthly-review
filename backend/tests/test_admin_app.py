"""The admin app (serve): sign-in, CSRF, one job at a time, the CLI's functions; and schedule-tick."""
from __future__ import annotations

import base64
import os
import re
import threading
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from koc_review.admin import app as appmod
from koc_review.admin.auth import AdminSettings, AuthError, Certs, Csrf, admin_settings, identify, verify_token
from koc_review.admin.jobs import Busy, Jobs
from koc_review.delivery import schedule
from koc_review.delivery.run import FAILED, OK, RunResult

TEAM = "https://koc-test.cloudflareaccess.com"
AUD = "aud-tag-123"
ADMIN = "admin@example.com"


# ---------- tokens ----------
def _b64(n: int) -> str:
    return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()


@pytest.fixture(scope="module")
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def certs(key):
    pub = key.public_key().public_numbers()
    jwks = {"keys": [{"kty": "RSA", "kid": "k1", "alg": "RS256", "use": "sig", "n": _b64(pub.n), "e": _b64(pub.e)}]}
    fetched = []

    def fetch(url):
        fetched.append(url)
        return jwks
    c = Certs(TEAM, fetch=fetch)
    c.fetched = fetched
    return c


def token(key, *, email=ADMIN, aud=AUD, iss=TEAM, exp_in=600, kid="k1"):
    now = int(time.time())
    return jwt.encode({"email": email, "aud": aud, "iss": iss, "iat": now, "exp": now + exp_in}, key,
                      algorithm="RS256", headers={"kid": kid})


SETTINGS = AdminSettings(team=TEAM, aud=AUD, admins=frozenset({ADMIN}), bind_host="0.0.0.0")


def test_a_valid_token_gives_the_admin_email(key, certs):
    assert verify_token(token(key), SETTINGS, certs) == ADMIN
    assert certs.fetched == [f"{TEAM}/cdn-cgi/access/certs"]
    verify_token(token(key), SETTINGS, certs)
    assert len(certs.fetched) == 1                                     # the keys are cached


def test_an_expired_token_is_refused(key, certs):
    with pytest.raises(AuthError, match="expired") as e:
        verify_token(token(key, exp_in=-120), SETTINGS, certs)
    assert e.value.status == 401


def test_a_token_for_another_application_is_refused(key, certs):
    with pytest.raises(AuthError) as e:
        verify_token(token(key, aud="some-other-app"), SETTINGS, certs)
    assert e.value.status == 401


def test_a_token_from_another_team_or_key_is_refused(key, certs):
    with pytest.raises(AuthError):
        verify_token(token(key, iss="https://evil.cloudflareaccess.com"), SETTINGS, certs)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(AuthError):
        verify_token(token(other), SETTINGS, certs)                     # signed with someone else's key
    with pytest.raises(AuthError):
        verify_token(jwt.encode({"email": ADMIN, "aud": AUD, "iss": TEAM, "exp": time.time() + 600}, "s" * 40,
                                algorithm="HS256", headers={"kid": "k1"}), SETTINGS, certs)
    with pytest.raises(AuthError):
        verify_token("not-a-token", SETTINGS, certs)


def test_the_token_gives_any_signed_in_email_the_users_table_decides(key, certs):
    assert verify_token(token(key, email="Manager@Example.com"), SETTINGS, certs) == "manager@example.com"


def test_the_admin_list_ignores_case_and_spaces():
    s = admin_settings({"CF_ACCESS_TEAM_DOMAIN": "koc-test.cloudflareaccess.com", "CF_ACCESS_AUD": AUD,
                        "ADMIN_EMAILS": " Admin@Example.com , b@example.com"})
    assert s.team == TEAM and s.admins == {ADMIN, "b@example.com"} and s.configured
    assert "aud-tag" not in repr(s)                                    # no secrets in logs


def test_unreachable_certs_say_try_again(key):
    def down(url):
        raise OSError("no network")
    with pytest.raises(AuthError) as e:
        verify_token(token(key), SETTINGS, Certs(TEAM, fetch=down))
    assert e.value.status == 503


# ---------- dev bypass ----------
DEV = AdminSettings(dev_user="dev@example.com", bind_host="127.0.0.1")


def test_dev_bypass_works_only_on_127_0_0_1_for_local_requests():
    assert identify({}, "127.0.0.1", DEV, None) == "dev@example.com"
    for client in ("10.0.0.5", "203.0.113.9", None):                # not local: no dev user (no Cloudflare layer here)
        assert identify({}, client, DEV, None) is None
    for h in ("cf-access-jwt-assertion", "cf-connecting-ip", "cf-ray"):  # came through Cloudflare
        assert identify({h: "x"}, "127.0.0.1", DEV, None) is None
    cf_dev = AdminSettings(team=TEAM, aud=AUD, dev_user="dev@example.com", bind_host="127.0.0.1")
    with pytest.raises(AuthError):                                   # via Cloudflare: its token is checked
        identify({"cf-ray": "x"}, "127.0.0.1", cf_dev, None)
    on_any = AdminSettings(dev_user="dev@example.com", bind_host="0.0.0.0", dev_skip_login=True)
    assert not on_any.dev_bypass and not on_any.skip_login
    assert identify({}, "127.0.0.1", on_any, None) is None


def test_serve_refuses_the_dev_user_on_another_host(monkeypatch, capsys):
    from koc_review import main as mainmod
    monkeypatch.setattr("koc_review.settings.read_env", lambda *a, **k: {"ADMIN_DEV_USER": "dev@example.com"})
    started = []
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: started.append(k))
    assert mainmod.main(["serve", "--host", "0.0.0.0"]) == 2
    assert "127.0.0.1" in capsys.readouterr().err and not started


# ---------- the app ----------
class Fake:
    """Runners that record their calls (stand-ins for run_monthly / approve_month / preview / reopen)."""

    def __init__(self, gate=None):
        self.calls, self.gate = [], gate

    def runners(self):
        def rec(name, result):
            def f(*a, **k):
                self.calls.append((name, a, k))
                for say in ("progress", "say"):
                    if say in k:
                        k[say]("KOC Monthly Review run for 2026-11")
                if self.gate:
                    self.gate.wait(5)
                return result
            return f
        return appmod.Runners(sync=rec("sync", RunResult("2026-11", run_id=7)),
                              approve=rec("approve", SimpleNamespace(code=0, message="Approved", changed=[],
                                                                     urls={}, run_id=7)),
                              preview=rec("preview", SimpleNamespace(message=None, changed=[], summary={})),
                              reopen=rec("reopen", True))


class NoDb:
    def close(self):
        pass


@pytest.fixture
def client(tmp_path, monkeypatch):
    from starlette.testclient import TestClient
    monkeypatch.setattr(appmod, "month_rows", lambda st, open_db: [])

    from koc_review.delivery.db import open_database

    def make(env=None, fake=None, client_host="127.0.0.1", certs=None, access_session=None):
        fake = fake or Fake()
        app = appmod.create_app({"ADMIN_DEV_USER": "dev@example.com", "ADMIN_DEV_SKIP_LOGIN": "true"} if env is None
                                else env, out_dir=tmp_path,
                                runners=fake.runners(), certs=certs, access_session=access_session,
                                db_opener=lambda: open_database({}, sqlite_path=tmp_path / "history" / "koc_review.db"))
        c = TestClient(app, client=(client_host, 5000), base_url="http://testserver")
        c.fake, c.st = fake, app.state.admin
        return c
    return make


def csrf_of(c):
    r = c.get("/")
    assert r.status_code == 200
    return re.search(r'name="csrf" value="([0-9a-f]+)"', r.text).group(1)


def wait_done(c, jid):
    for _ in range(200):
        if c.st.jobs.jobs[jid].state != "running":
            return c.st.jobs.jobs[jid]
        time.sleep(0.02)
    raise AssertionError("job still running")


def post(c, path, **data):
    return c.post(path, data=data, follow_redirects=False)


def test_home_needs_sign_in_and_has_security_headers(client, key, certs):
    c = client(env={})                                                  # no Cloudflare: the login page
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    c = client(env={"CF_ACCESS_TEAM_DOMAIN": TEAM, "CF_ACCESS_AUD": AUD}, certs=certs, client_host="10.1.2.3")
    assert c.get("/login").status_code == 401                          # Cloudflare first: no token, no login page
    r = c.get("/", headers={"Cf-Access-Jwt-Assertion": token(key)}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"   # then the password
    r = c.get("/login", headers={"Cf-Access-Jwt-Assertion": token(key)})
    assert r.status_code == 200 and "Log in" in r.text
    assert r.headers["cache-control"] == "no-store" and r.headers["x-frame-options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in r.headers["content-security-policy"] and r.headers["referrer-policy"] == "no-referrer"


def test_post_needs_the_csrf_token_and_the_same_site(client):
    c = client()
    assert post(c, "/months/2026-11/sync").status_code == 403
    assert post(c, "/months/2026-11/sync", csrf="0" * 64).status_code == 403
    tok = csrf_of(c)
    r = c.post("/months/2026-11/sync", data={"csrf": tok}, headers={"Origin": "https://evil.example"},
               follow_redirects=False)
    assert r.status_code == 403
    assert not c.fake.calls
    assert post(c, "/months/2026-11/sync", csrf=tok).status_code == 303
    assert Csrf(b"a").token("x") != Csrf(b"b").token("x")              # a secret per process


def test_sync_calls_run_monthly_with_the_signed_in_user_and_shows_progress(client):
    c = client()
    r = post(c, "/months/2026-11/sync", csrf=csrf_of(c))
    assert r.status_code == 303 and r.headers["location"] == "/jobs/1"
    job = wait_done(c, 1)
    assert job.state == "done"
    name, a, k = c.fake.calls[0]
    assert name == "sync" and a == ("2026-11",) and k["by"] == "dev@example.com"
    view = c.get("/api/jobs/1").json()
    assert view["state"] == "done" and view["lines"] == ["Started: reading November 2026 from Power BI (this takes a few minutes)…"]
    assert c.get("/api/jobs/1?since=1").json()["lines"] == []
    assert c.get("/jobs/1").status_code == 200


def test_approve_and_reopen_call_the_cli_functions_with_the_user(client):
    c = client()
    tok = csrf_of(c)
    post(c, "/months/2026-11/check", csrf=tok)
    wait_done(c, 1)
    post(c, "/months/2026-11/approve", csrf=tok)
    wait_done(c, 2)
    post(c, "/months/2026-11/reopen", csrf=tok, reason="Logistics fixed returns")
    wait_done(c, 3)
    (n1, a1, _), (n2, a2, k2), (n3, a3, k3) = c.fake.calls
    assert n1 == "preview" and a1 == ("2026-11",)
    assert n2 == "approve" and a2 == ("2026-11", "dev@example.com") and k2["yes"] and not k2["force"]
    assert n3 == "reopen" and a3[:2] == ("2026-11", "dev@example.com") and k3["reason"] == "Logistics fixed returns"


def test_approve_anyway_needs_a_reason(client):
    c = client()
    tok = csrf_of(c)
    r = post(c, "/months/2026-11/approve", csrf=tok, force="yes", reason="  ")
    assert r.status_code == 400 and "why" in r.text and not c.fake.calls
    post(c, "/months/2026-11/approve", csrf=tok, force="yes", reason="Power BI fixed a typo only")
    wait_done(c, 1)
    _, _, k = c.fake.calls[0]
    assert k["force"] is True and k["reason"] == "Power BI fixed a typo only"


def test_reopen_needs_a_reason(client):
    c = client()
    r = post(c, "/months/2026-11/reopen", csrf=csrf_of(c), reason="")
    assert r.status_code == 400 and not c.fake.calls


def test_a_bad_month_is_not_found(client):
    c = client()
    assert post(c, "/months/2026-13/sync", csrf=csrf_of(c)).status_code == 404


def test_one_job_at_a_time(client):
    gate = threading.Event()
    c = client(fake=Fake(gate=gate))
    tok = csrf_of(c)
    assert post(c, "/months/2026-11/sync", csrf=tok).status_code == 303
    r = post(c, "/months/2026-10/sync", csrf=tok)
    assert r.status_code == 409 and "Please wait" in r.text
    gate.set()
    wait_done(c, 1)
    assert post(c, "/months/2026-10/sync", csrf=tok).status_code == 303
    wait_done(c, 2)


def test_jobs_wait_for_the_command_line_lock(tmp_path):
    jobs = Jobs(tmp_path / "run.lock")
    (tmp_path / "run.lock").write_text("123")
    with pytest.raises(Busy, match="server itself"):
        jobs.start("sync", "2026-11", "a", lambda job: None)
    old = time.time() - 13 * 3600                                       # left over from a crash
    os.utime(tmp_path / "run.lock", (old, old))
    assert jobs.start("sync", "2026-11", "a", lambda job: 1, wait=True).result == 1


def test_a_failing_job_shows_a_message():
    jobs = Jobs(Path("does-not-exist.lock"))

    def boom(job):
        raise RuntimeError("Power BI said no")
    job = jobs.start("sync", "2026-11", "a", boom, wait=True)
    assert job.state == "failed" and "Power BI said no" in job.lines[-1]
    assert jobs.busy() is None


def test_the_buttons_call_the_same_functions_as_the_cli(monkeypatch):
    from koc_review.delivery import approve, history, run
    cli = appmod.cli_functions()
    assert cli["sync"] is run.run_monthly and cli["approve"] is approve.approve_month
    assert cli["reopen"] is history.reopen_month and cli["preview"] is approve.preview_approval
    seen = []
    for mod, name in ((run, "run_monthly"), (approve, "approve_month"), (approve, "preview_approval"),
                      (history, "reopen_month")):
        monkeypatch.setattr(mod, name, lambda *a, _n=name, **k: seen.append(_n))
    r = appmod.Runners()
    r.sync("2026-11")
    r.approve("2026-11", "a")
    r.preview("2026-11")
    r.reopen("2026-11", "a", None)
    assert seen == ["run_monthly", "approve_month", "preview_approval", "reopen_month"]
    # and the CLI commands call those same functions
    from koc_review import main as mainmod
    seen.clear()
    monkeypatch.setattr(run, "run_monthly", lambda *a, **k: seen.append(("run", k.get("by"))) or RunResult("2026-11"))
    monkeypatch.setattr(approve, "approve_month", lambda *a, **k: seen.append(("approve", a)) or SimpleNamespace(code=0))
    mainmod.main(["run", "--month", "2026-11", "--dry-run"])
    mainmod.main(["approve", "--month", "2026-11", "--by", "a@example.com", "--yes"])
    assert [s[0] for s in seen] == ["run", "approve"]


# ---------- schedule-tick ----------
def test_sync_days_are_the_3rd_to_the_10th():
    assert schedule.sync_month_for(date(2026, 12, 2)) is None
    assert schedule.sync_month_for(date(2026, 12, 3)) == "2026-11"
    assert schedule.sync_month_for(date(2026, 12, 10)) == "2026-11"
    assert schedule.sync_month_for(date(2026, 12, 11)) is None
    assert schedule.sync_month_for(date(2027, 1, 5)) == "2026-12"


def _tick(tmp_path, monkeypatch, day, state=None, result=None):
    monkeypatch.setattr("koc_review.delivery.history.month_state", lambda month, db: state)
    calls = []

    def runner(month, **k):
        calls.append((month, k))
        return result or RunResult(month, code=OK, run_id=None, snapshot=tmp_path / "snap.json")
    r = schedule.tick(day, env={"ADMIN_EMAIL": "admin@example.com"}, out_dir=tmp_path, runner=runner,
                      dry_run=True, db=NoDb(), say=lambda s: None)
    return r, calls


def test_tick_does_nothing_outside_the_sync_days(tmp_path, monkeypatch):
    for d in (1, 2, 11, 28):
        r, calls = _tick(tmp_path, monkeypatch, date(2026, 12, d))
        assert r.action == "nothing" and not calls


def test_tick_skips_an_approved_month(tmp_path, monkeypatch):
    r, calls = _tick(tmp_path, monkeypatch, date(2026, 12, 5), state={"status": "approved"})
    assert r.action == "skipped" and r.month == "2026-11" and not calls


def test_tick_syncs_a_draft_month_and_emails_the_admin(tmp_path, monkeypatch):
    for state in (None, {"status": "draft"}):
        r, calls = _tick(tmp_path, monkeypatch, date(2026, 12, 3), state=state)
        assert r.action == "synced" and r.code == 0
        month, k = calls[0]
        assert month == "2026-11" and k["no_email"] is True and k["by"] == "schedule"
    from email import policy
    from email.parser import BytesParser
    msg = BytesParser(policy=policy.default).parsebytes((tmp_path / "email" / "2026-11-draft-ready.eml").read_bytes())
    assert "draft ready to review" in msg["subject"]


def test_tick_emails_the_admin_when_the_sync_fails(tmp_path, monkeypatch):
    bad = RunResult("2026-11", code=FAILED, problems=["Power BI login expired"])
    r, _ = _tick(tmp_path, monkeypatch, date(2026, 12, 8), result=bad)
    assert r.action == "failed" and r.code == 2
    assert (tmp_path / "email" / "2026-11-schedule-failure.eml").exists()


def test_pages_never_show_the_token_or_the_aud_tag(client, key, certs):
    c = client(env={"CF_ACCESS_TEAM_DOMAIN": TEAM, "CF_ACCESS_AUD": AUD, "ADMIN_EMAILS": ADMIN}, certs=certs,
               client_host="10.1.2.3")
    t = token(key)
    for path in ("/login", "/forgot"):
        r = c.get(path, headers={"Cf-Access-Jwt-Assertion": t})
        assert r.status_code == 200 and AUD not in r.text and t not in r.text
    bad = c.get("/", headers={"Cf-Access-Jwt-Assertion": t + "x"})
    assert bad.status_code == 401 and t not in bad.text


def test_the_page_shows_plain_steps_not_the_technical_log():
    from koc_review.admin.app import feedback_by, friendly
    log = ["KOC Monthly Review run for 2026-11",
           "History database: MySQL admin@db.example.ap-south-1.rds.amazonaws.com:3306/koc_review",
           "Fetched 25 months (2024-11 to 2026-11) from 8 reports",
           "Cross-check Amazon / Cancelled orders 2026-11: ours 4, Raw rows 4 -> match",
           "Cross-check Logistics / Average delivery time 2026-09: ours 5.7, Recount 5.8 -> MISMATCH (over ±0.5%)",
           "Report    Department   KPI   First month",
           "Coverage: C:\\koc\\backend\\output\\confirm\\2026-11-coverage.md",
           "62 of 86 numbers match Power BI (confirmed independently)",
           "AI feedback gap filled: went_well put in order of importance",
           "Note for Data housekeeping: Logistics: add parcel LR …0854 to the shipment sheet.",
           "History: run 56 saved as the 2026-11 DRAFT (ok) in MySQL admin@db.example.com:3306/koc_review",
           "Draft PDF: C:\\koc\\backend\\output\\reports\\2026-11-draft.pdf (706 KB)",
           "  ! Store Sales: failed: timeout reading /home/koc/x.json",
           "Finished: partial (exit 1)"]
    seen: set = set()
    shown = [f for f in (friendly(x, seen) for x in log) if f]
    assert shown == ["Started: reading November 2026 from Power BI (this takes a few minutes)…",
                     "Read 25 months of numbers from 8 Power BI reports",
                     "Checking our numbers against Power BI's own figures…",
                     "62 of 86 numbers match Power BI",
                     "Writing the feedback…",
                     "Data to fix: Logistics: add parcel LR …0854 to the shipment sheet.",
                     "Saved as draft number 56",
                     "Made the draft PDF",
                     "Store Sales: failed: timeout reading (saved on the server)",
                     "Finished, with some problems (listed above)"]
    text = "\n".join(shown)
    for bad in ("MySQL", "rds.amazonaws", "3306", "C:\\", "/home/", "MISMATCH", "Cross-check"):
        assert bad not in text
    assert friendly("Management email: sent to boss@example.com", set()) == "Management email: sent to boss@example.com"
    assert feedback_by("gemini (gemini-3.5-flash-lite)") == "AI (Gemini)" and feedback_by("rules") == "the built-in rules"
    assert feedback_by("gemini, the fallback model (the main model was busy)") == "AI (Gemini)"
    assert feedback_by("the built-in rules (AI not used, last tried gemini (x): 1 number(s) not in the input)") == \
        "the built-in rules (the AI's answer wasn't used)"
    assert friendly("Feedback written by gemini (gemini-3.5-flash-lite)", set()) == "Feedback written by AI (Gemini)"


def test_a_job_error_never_shows_the_server_name():
    from koc_review.admin.app import _clean
    jobs = Jobs(Path("does-not-exist.lock"), clean=_clean)

    def boom(job):
        raise RuntimeError("can't connect to admin@db.example.com:3306/koc_review")
    job = jobs.start("sync", "2026-11", "a", boom, wait=True)
    assert "db.example.com" not in job.error and "db.example.com" not in "\n".join(job.lines)
