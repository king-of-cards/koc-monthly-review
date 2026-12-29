"""Email + password sign-in for the admin page: hashes, lockout, sessions, forced change, reset links, CSRF."""
from __future__ import annotations

import logging
import re
from datetime import timedelta
from email import policy
from email.parser import BytesParser

import pytest

from koc_review.admin import app as appmod
from koc_review.admin import login as L
from koc_review.admin import passwords as P
from koc_review.admin import users as U
from koc_review.delivery.db import open_database
from test_admin_app import Fake

ADMIN, REV, VIEW = "asha@example.com", "ravi@example.com", "vimala@example.com"
GOOD = "tall green lantern 42"
GOOD2 = "quiet river stones 7"


@pytest.fixture
def dbpath(tmp_path):
    return tmp_path / "history" / "koc_review.db"


@pytest.fixture
def db(dbpath):
    d = open_database({}, sqlite_path=dbpath)
    yield d
    d.close()


def team(db, rev_temp=False):
    U.create_admin(db, ADMIN, "Asha", by="t")
    L.set_password(db, ADMIN, GOOD, "t")
    U.add_user(db, REV, "Ravi", "reviewer", by=ADMIN)
    temp = L.give_temporary_password(db, REV, ADMIN, "new") if rev_temp else None
    if not rev_temp:
        L.set_password(db, REV, GOOD2, ADMIN)
    U.add_user(db, VIEW, "Vimala", "viewer", by=ADMIN)
    return temp


@pytest.fixture
def web(tmp_path, dbpath, monkeypatch):
    """A browser on another computer (no local-development shortcut), over HTTPS (Secure cookies)."""
    from starlette.testclient import TestClient
    monkeypatch.setattr(appmod, "month_rows", lambda st, open_db: [])

    def make(env=None, host="10.1.2.3"):
        app = appmod.create_app(env or {}, out_dir=tmp_path, runners=Fake().runners(),
                                db_opener=lambda: open_database({}, sqlite_path=dbpath))
        c = TestClient(app, client=(host, 5000), base_url="https://testserver")
        c.st = app.state.admin
        return c
    return make


def csrf(c, path="/login"):
    r = c.get(path)
    m = re.search(r'name="csrf" value="([0-9a-f]+)"', r.text)
    assert m, (path, r.status_code, r.text[:300])
    return m.group(1)


def login(c, email, password):
    return c.post("/login", data={"csrf": csrf(c), "email": email, "password": password}, follow_redirects=False)


def text(r):
    return r.text.replace("&#x27;", "'").replace("&quot;", '"').replace("&amp;", "&")


# ---------- hashing and rules ----------
def test_passwords_are_stored_as_argon2id_hashes_only(db):
    h = P.hash_password(GOOD)
    assert h.startswith("$argon2id$") and GOOD not in h
    assert P.verify_password(h, GOOD) and not P.verify_password(h, GOOD + "x") and not P.verify_password(None, GOOD)
    assert P.hash_password(GOOD) != h                                   # salted
    team(db)
    dump = "\n".join(str(r) for t in ("users", "user_audit", "sessions") for r in db.query(f"SELECT * FROM {t}"))
    assert GOOD not in dump and GOOD2 not in dump


def test_password_rules():
    for bad, why in (("short", "at least 10"), ("asha@example.com", "email"), ("Password123", "too easy"),
                     ("aaaaaaaaaaaa", "too easy"), ("qwertyuiop", "too easy"), ("x" * 201, "at most")):
        with pytest.raises(P.PasswordError, match=why):
            P.check_rules(bad, "asha@example.com")
    P.check_rules(GOOD, "asha@example.com")
    t = P.temporary_password()
    assert re.fullmatch(r"[a-z2-9]{4}-[a-z2-9]{4}-[a-z2-9]{4}", t) and t != P.temporary_password()


# ---------- logging in ----------
def test_login_sets_a_secure_session_cookie_and_records_it(db, web):
    team(db)
    c = web()
    r = login(c, "Asha@Example.com", GOOD)
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = [h for h in r.headers.get_list("set-cookie") if h.startswith("__Host-koc_admin=")][0].lower()
    for flag in ("httponly", "secure", "samesite=lax", "path=/", "max-age=28800"):
        assert flag in cookie
    assert c.get("/").status_code == 200 and "Log out" in c.get("/").text
    u = U.get_user(db, ADMIN)
    assert u["last_login_at"] and u["failed_logins"] == 0
    s = db.query("SELECT * FROM sessions")[0]
    assert s["ip"] == "10.1.2.3" and len(s["token_hash"]) == 64
    assert s["token_hash"] not in cookie and L.token_hash(cookie.split("=")[1].split(";")[0]) != ""
    assert ("login", ADMIN) in [(a["action"], a["user_email"]) for a in U.audit_rows(db)]


def test_wrong_password_and_unknown_email_get_the_same_answer(db, web):
    team(db)
    c = web()
    answers = []
    for email, pw in ((ADMIN, "wrong password here"), ("nobody@example.com", GOOD), (VIEW, GOOD), ("not-an-email", GOOD)):
        r = login(c, email, pw)
        answers.append((r.status_code, text(r).count(L.WRONG)))
    assert answers == [(401, 1)] * 4
    acts = [(a["action"], a["user_email"]) for a in U.audit_rows(db) if a["action"] == "login failed"]
    assert acts == [("login failed", ADMIN), ("login failed", "nobody@example.com"), ("login failed", VIEW),
                    ("login failed", "(not an email)")]
    assert c.get("/", follow_redirects=False).headers["location"] == "/login"


def test_five_wrong_passwords_lock_for_15_minutes_then_it_works(db):
    team(db)
    unknown = L.Throttle(5, timedelta(minutes=15))
    t0 = L.utcnow()
    msgs = [L.attempt_login(db, ADMIN, f"wrong guess {i}", unknown=unknown, at=t0 + timedelta(seconds=i)).message
            for i in range(5)]
    assert msgs == [L.WRONG] * 4 + [L.LOCKED] and L.LOCKED == "Too many attempts. Try again in 15 minutes."
    assert L.attempt_login(db, ADMIN, GOOD, unknown=unknown, at=t0 + timedelta(minutes=14)).message == L.LOCKED
    assert L.attempt_login(db, ADMIN, GOOD, unknown=unknown, at=t0 + timedelta(minutes=15, seconds=5)).ok
    assert U.get_user(db, ADMIN)["locked_until"] is None
    assert [a["action"] for a in U.audit_rows(db, ADMIN)].count("locked") == 1
    # an unknown email "locks" the same way, so the answer never tells which emails exist
    msgs = [L.attempt_login(db, "ghost@example.com", "x" * 12, unknown=unknown, at=t0).message for _ in range(6)]
    assert msgs == [L.WRONG] * 4 + [L.LOCKED] * 2


def test_lockout_on_the_page(db, web):
    team(db)
    c = web()
    for _ in range(4):
        login(c, REV, "not the password")
    r = login(c, REV, "not the password")
    assert r.status_code == 401 and "Too many attempts. Try again in 15 minutes." in text(r)
    assert "Too many attempts" in text(login(c, REV, GOOD2))            # even the right password, for now
    assert U.get_user(db, REV)["locked_until"]


def test_too_many_tries_from_one_address_are_slowed_down(db, web):
    team(db)
    c = web()
    codes = [login(c, f"guess{i}@example.com", "whatever 1234").status_code for i in range(31)]
    assert codes[-1] == 429 and 429 in codes


def test_a_switched_off_person_or_viewer_cannot_log_in(db, web):
    team(db)
    U.set_active(db, REV, False, by=ADMIN)
    assert L.WRONG in text(login(web(), REV, GOOD2))


# ---------- sessions ----------
def test_sessions_last_8_hours_and_slide_while_active(db):
    team(db)
    u = U.get_user(db, ADMIN)
    t0 = L.utcnow()
    tok = L.create_session(db, u, at=t0)
    assert L.session_user(db, tok, at=t0 + timedelta(hours=7))           # active: slides to 15 h
    assert L.session_user(db, tok, at=t0 + timedelta(hours=14))
    assert L.session_user(db, tok, at=t0 + timedelta(hours=22, minutes=1)) is None   # 8 h idle: gone
    assert not db.query("SELECT * FROM sessions")
    assert L.session_user(db, "made-up-token") is None


def test_logout_ends_the_session(db, web):
    team(db)
    c = web()
    login(c, ADMIN, GOOD)
    r = c.post("/logout", data={"csrf": csrf(c, "/")}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?m=out"
    assert not db.query("SELECT * FROM sessions")
    assert c.get("/", follow_redirects=False).headers["location"] == "/login"
    assert "You're logged out." in text(c.get("/login?m=out"))


def test_switching_someone_off_logs_them_out_at_once(db, web):
    team(db)
    rev = web()
    login(rev, REV, GOOD2)
    assert rev.get("/").status_code == 200
    U.set_active(db, REV, False, by=ADMIN)
    assert rev.get("/", follow_redirects=False).headers["location"].startswith("/login")


# ---------- changing passwords ----------
def test_a_temporary_password_must_be_changed_first_and_logs_out_elsewhere(db, web):
    temp = team(db, rev_temp=True)
    other = web()
    r = login(other, REV, temp)
    assert r.headers["location"] == "/change-password"
    c = web()
    login(c, REV, temp)
    for path in ("/", "/help", "/months/2026-11/draft"):
        r = c.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/change-password", path
    page = text(c.get("/change-password"))
    assert "temporary password" in page and 'type="password"' in page and "Show" in page
    tok = csrf(c, "/change-password")
    r = c.post("/change-password", data={"csrf": tok, "current": temp, "new": "short", "repeat": "short"})
    assert r.status_code == 400 and "at least 10" in text(r)
    r = c.post("/change-password", data={"csrf": tok, "current": "wrong one!!", "new": GOOD, "repeat": GOOD})
    assert "current password isn't right" in text(r)
    r = c.post("/change-password", data={"csrf": tok, "current": temp, "new": GOOD, "repeat": GOOD + "x"})
    assert "different" in text(r)
    r = c.post("/change-password", data={"csrf": tok, "current": temp, "new": GOOD, "repeat": GOOD},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    home = c.get("/")
    assert home.status_code == 200 and "Your password is changed. You're logged out everywhere else." in text(home)
    assert other.get("/", follow_redirects=False).headers["location"].startswith("/login")   # logged out elsewhere
    u = U.get_user(db, REV)
    assert not u["must_change_password"] and u["password_changed_at"]
    assert "password changed" in [a["action"] for a in U.audit_rows(db, REV)]
    assert L.attempt_login(db, REV, GOOD, unknown=L.Throttle(5, timedelta(minutes=15))).ok


def test_change_password_from_the_header(db, web):
    team(db)
    c = web()
    login(c, ADMIN, GOOD)
    assert 'href="/change-password"' in c.get("/").text
    tok = csrf(c, "/change-password")
    r = c.post("/change-password", data={"csrf": tok, "current": GOOD, "new": GOOD, "repeat": GOOD})
    assert "not the same one again" in text(r)
    r = c.post("/change-password", data={"csrf": tok, "current": GOOD, "new": GOOD2, "repeat": GOOD2},
               follow_redirects=False)
    assert r.headers["location"] == "/" and c.get("/").status_code == 200


# ---------- the Users page: temporary passwords ----------
def test_add_user_shows_a_temporary_password_once_then_they_change_it(db, web):
    team(db)
    admin = web()
    login(admin, ADMIN, GOOD)
    tok = csrf(admin, "/users")
    admin.post("/users/add", data={"csrf": tok, "email": "new@example.com", "name": "New", "role": "reviewer"}, follow_redirects=False)
    page = text(admin.get("/users"))
    temp = re.search(r'<code id="temp\d+">([a-z2-9-]+)</code>', page).group(1)
    assert "shown only once" in page and "Copy" in page
    assert temp not in admin.get("/users").text                         # gone after one showing
    assert "has a temporary password" in text(admin.get("/users"))
    assert temp not in "\n".join(str(r) for r in db.query("SELECT * FROM users")) + str(U.audit_rows(db))
    new = web()
    assert login(new, "new@example.com", temp).headers["location"] == "/change-password"
    admin.post("/users/add", data={"csrf": tok, "email": "look@example.com", "name": "Look", "role": "viewer"}, follow_redirects=False)
    page = text(admin.get("/users"))
    assert "Viewers don't need a password" in page and "<code id=" not in page
    assert U.get_user(db, "look@example.com")["password_hash"] is None


def test_admin_reset_gives_a_new_temporary_password_and_logs_them_out(db, web):
    team(db)
    rev = web()
    login(rev, REV, GOOD2)
    for _ in range(5):
        L.attempt_login(db, REV, "wrong wrong", unknown=L.Throttle(5, timedelta(minutes=15)))
    admin = web()
    login(admin, ADMIN, GOOD)
    admin.post("/users/reset-password", data={"csrf": csrf(admin, "/users"), "email": REV}, follow_redirects=False)
    page = text(admin.get("/users"))
    temp = re.search(r'<code id="temp\d+">([a-z2-9-]+)</code>', page).group(1)
    assert "logged out everywhere" in page
    assert rev.get("/", follow_redirects=False).headers["location"].startswith("/login")
    assert U.get_user(db, REV)["locked_until"] is None                 # a reset unlocks
    assert login(web(), REV, temp).headers["location"] == "/change-password"
    assert ("password reset", "temporary password from an admin") in [(a["action"], a["detail"]) for a in U.audit_rows(db, REV)]


def test_reviewer_cant_reach_admin_only_pages_after_login(db, web):
    team(db)
    c = web()
    login(c, REV, GOOD2)
    assert c.get("/").status_code == 200 and 'href="/users"' not in c.get("/").text
    assert c.get("/users").status_code == 403
    tok = csrf(c, "/")
    for path in ("/users/add", "/users/reset-password", "/months/2026-11/check", "/months/2026-11/approve"):
        assert c.post(path, data={"csrf": tok, "email": ADMIN, "name": "x", "role": "admin"}).status_code == 403, path


# ---------- forgot password ----------
SMTP_ENV = {"SMTP_HOST": "smtp.example.com", "MAIL_FROM": "reports@example.com", "ADMIN_URL": "https://admin.example.com"}


def test_forgot_without_email_settings_says_ask_an_admin(db, web):
    team(db)
    c = web()
    assert "Ask an admin to reset your password." in text(c.get("/forgot"))
    r = c.post("/forgot", data={"csrf": csrf(c, "/login"), "email": ADMIN})
    assert "Ask an admin to reset your password." in text(r)
    assert not db.query("SELECT * FROM password_resets")


def test_forgot_answers_the_same_for_known_and_unknown_emails_and_emails_a_link(db, web, monkeypatch):
    team(db)
    sent = []
    monkeypatch.setattr("koc_review.delivery.email.send", lambda msg, *a, **k: sent.append((msg, k)) or "sent")
    c = web(env=SMTP_ENV)
    answers = []
    for email in (REV, "nobody@example.com", VIEW):
        r = c.post("/forgot", data={"csrf": csrf(c, "/forgot"), "email": email})
        answers.append((r.status_code, re.sub(r'value="[0-9a-f]+"', "", text(r))))
    assert len(set(answers)) == 1 and "If that email is on the list" in answers[0][1]
    for _ in range(50):
        if sent:
            break
        import time
        time.sleep(0.02)
    assert len(sent) == 1 and sent[0][1]["personal"] is True
    msg = sent[0][0]
    assert msg["To"] == REV and "30 minutes" in msg.get_content()
    link = re.search(r"https://admin\.example\.com/reset/(\S+)", msg.get_content()).group(1)
    assert not db.query("SELECT * FROM password_resets WHERE token_hash = ?", (link,))   # only the hash is kept
    page = c.get(f"/reset/{link}")
    assert page.status_code == 200 and "Choose a new password for ravi@example.com" in text(page)
    tok = csrf(c, f"/reset/{link}")
    r = c.post("/reset", data={"csrf": tok, "token": link, "new": GOOD, "repeat": GOOD}, follow_redirects=False)
    assert r.headers["location"] == "/login?m=reset"
    assert login(web(), REV, GOOD).headers["location"] == "/"
    assert c.get(f"/reset/{link}").status_code == 410                  # single use
    r = c.post("/reset", data={"csrf": tok, "token": link, "new": GOOD2, "repeat": GOOD2})
    assert "expired or was already used" in text(r)


def test_reset_links_expire_after_30_minutes_and_only_the_newest_works(db):
    team(db)
    t0 = L.utcnow()
    _, old = L.create_reset(db, REV, at=t0)
    _, tok = L.create_reset(db, REV, at=t0)
    assert L.reset_target(db, old, at=t0) is None                        # a newer link replaces it
    assert L.reset_target(db, tok, at=t0 + timedelta(minutes=29))
    assert L.reset_target(db, tok, at=t0 + timedelta(minutes=30, seconds=1)) is None
    with pytest.raises(P.PasswordError, match="expired"):
        L.use_reset(db, tok, GOOD, GOOD, at=t0 + timedelta(minutes=31))
    assert L.create_reset(db, VIEW) is None and L.create_reset(db, "nobody@example.com") is None


def test_reset_tokens_never_reach_the_access_log():
    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                            ("1.2.3.4", "GET", "/reset/abcDEF123-_x?y=1", "1.1", 200), None)
    appmod.RedactLinks().filter(rec)
    assert "abcDEF123" not in rec.getMessage() and "/reset/***" in rec.getMessage()


# ---------- CSRF and the local-development shortcuts ----------
def test_sign_in_forms_need_the_csrf_token(db, web):
    team(db)
    c = web()
    c.get("/login")
    for data in ({"email": ADMIN, "password": GOOD}, {"csrf": "0" * 64, "email": ADMIN, "password": GOOD}):
        assert c.post("/login", data=data).status_code == 403
    assert not db.query("SELECT * FROM sessions")
    login(c, ADMIN, GOOD)
    assert c.post("/logout", data={}).status_code == 403
    assert c.post("/change-password", data={"current": GOOD, "new": GOOD2, "repeat": GOOD2}).status_code == 403
    other = web()                                                        # a form token from another browser
    assert other.post("/login", data={"csrf": csrf(c, "/"), "email": ADMIN, "password": GOOD}).status_code == 403


def test_dev_user_still_sees_the_login_page_unless_skip_login(db, web):
    team(db)
    local = web(env={"ADMIN_DEV_USER": ADMIN}, host="127.0.0.1")
    assert local.get("/", follow_redirects=False).headers["location"] == "/login"
    skip = web(env={"ADMIN_DEV_USER": ADMIN, "ADMIN_DEV_SKIP_LOGIN": "true"}, host="127.0.0.1")
    assert skip.get("/").status_code == 200
    away = web(env={"ADMIN_DEV_USER": ADMIN, "ADMIN_DEV_SKIP_LOGIN": "true"}, host="10.9.9.9")
    assert away.get("/", follow_redirects=False).headers["location"] == "/login"


def test_serve_refuses_skip_login_on_another_host(monkeypatch, capsys):
    from koc_review import main as mainmod
    monkeypatch.setattr("koc_review.settings.read_env", lambda *a, **k: {"ADMIN_DEV_SKIP_LOGIN": "true"})
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: pytest.fail("started"))
    assert mainmod.main(["serve", "--host", "0.0.0.0"]) == 2


def test_cloudflare_and_password_must_both_pass(db, web, monkeypatch):
    from test_admin_app import AUD, TEAM, token
    team(db)
    import test_admin_app as T
    from cryptography.hazmat.primitives.asymmetric import rsa
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = k.public_key().public_numbers()
    jwks = {"keys": [{"kty": "RSA", "kid": "k1", "alg": "RS256", "n": T._b64(pub.n), "e": T._b64(pub.e)}]}
    from starlette.testclient import TestClient
    app = appmod.create_app({"CF_ACCESS_TEAM_DOMAIN": TEAM, "CF_ACCESS_AUD": AUD}, out_dir=db.path.parent.parent,
                            runners=Fake().runners(), certs=L_certs(TEAM, jwks),
                            db_opener=lambda: open_database({}, sqlite_path=db.path))
    c = TestClient(app, client=("127.0.0.1", 5000), base_url="https://testserver")
    assert c.get("/login").status_code == 401                          # no Cloudflare token: stopped first
    c.headers["Cf-Access-Jwt-Assertion"] = token(k)
    assert c.get("/", follow_redirects=False).headers["location"] == "/login"   # Cloudflare alone isn't enough
    assert login(c, ADMIN, GOOD).headers["location"] == "/"
    assert c.get("/").status_code == 200
    del c.headers["Cf-Access-Jwt-Assertion"]
    assert c.get("/").status_code == 401                               # the password alone isn't enough either


def L_certs(team, jwks):
    from koc_review.admin.auth import Certs
    return Certs(team, fetch=lambda url: jwks)


# ---------- the terminal ----------
def test_cli_create_admin_with_a_password_or_a_temporary_one_and_set_password(dbpath, monkeypatch, capsys):
    from koc_review import main as mainmod
    import koc_review.delivery.db as dbm
    monkeypatch.setattr("koc_review.settings.read_env", lambda *a, **k: {})
    real = dbm.open_database
    monkeypatch.setattr(dbm, "open_database", lambda env=None, **k: real(env or {}, sqlite_path=dbpath))
    answers = iter([GOOD, GOOD])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    assert mainmod.main(["users", "create-admin", "--email", ADMIN, "--name", "Asha"]) == 0
    out = capsys.readouterr().out
    assert "is the admin" in out and GOOD not in out
    d = real({}, sqlite_path=dbpath)
    try:
        assert L.attempt_login(d, ADMIN, GOOD, unknown=L.Throttle(5, timedelta(minutes=15))).ok
        U.add_user(d, REV, "Ravi", "reviewer", by=ADMIN)
    finally:
        d.close()
    assert mainmod.main(["users", "create-admin", "--email", "x@example.com", "--name", "X"]) == 2   # only once
    assert mainmod.main(["users", "set-password", "--email", REV, "--temporary"]) == 0
    out = capsys.readouterr().out
    temp = re.search(r"Temporary password .*: ([a-z2-9-]{14})", out).group(1)
    d = real({}, sqlite_path=dbpath)
    try:
        r = L.attempt_login(d, REV, temp, unknown=L.Throttle(5, timedelta(minutes=15)))
        assert r.ok and r.user["must_change_password"]
    finally:
        d.close()
    assert mainmod.main(["users", "set-password", "--email", "nobody@example.com", "--temporary"]) == 2


def test_cli_create_admin_temporary(dbpath, monkeypatch, capsys):
    from koc_review import main as mainmod
    import koc_review.delivery.db as dbm
    monkeypatch.setattr("koc_review.settings.read_env", lambda *a, **k: {})
    real = dbm.open_database
    monkeypatch.setattr(dbm, "open_database", lambda env=None, **k: real(env or {}, sqlite_path=dbpath))
    assert mainmod.main(["users", "create-admin", "--email", ADMIN, "--name", "Asha", "--temporary"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"Temporary password .*: [a-z2-9]{4}-[a-z2-9]{4}-[a-z2-9]{4}", out)
    d = real({}, sqlite_path=dbpath)
    try:
        assert U.get_user(d, ADMIN)["must_change_password"]
    finally:
        d.close()
