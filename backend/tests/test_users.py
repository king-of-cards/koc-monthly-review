"""Users in the database: the first admin, roles, last-admin protection, the audit trail, Cloudflare Access."""
from __future__ import annotations

import re

import pytest

from koc_review.admin import app as appmod
from koc_review.admin import users as U
from koc_review.admin.access import NOT_CONNECTED, POLICY_NAMES, AccessSettings, access_settings, sync_access
from koc_review.delivery.db import TABLES, open_database
from test_admin_app import Fake, csrf_of, post, wait_done

ADMIN, REV, VIEW = "asha@example.com", "ravi@example.com", "vimala@example.com"


@pytest.fixture
def dbpath(tmp_path):
    return tmp_path / "history" / "koc_review.db"


@pytest.fixture
def db(dbpath):
    d = open_database({}, sqlite_path=dbpath)
    yield d
    d.close()


def team(db):
    U.create_admin(db, ADMIN, "Asha", by="terminal (test)")
    U.add_user(db, REV, "Ravi", "reviewer", by=ADMIN)
    U.add_user(db, VIEW, "Vimala", "viewer", by=ADMIN)


# ---------- the table ----------
def test_only_hashes_are_stored_never_a_password_or_token():
    found = [(t, c) for t, cols in TABLES.items() for c, _ in cols if re.search(r"pass|pin|secret|hash|token", c)]
    assert found == [("users", "password_hash"), ("users", "must_change_password"), ("users", "password_changed_at"),
                     ("sessions", "token_hash"), ("password_resets", "token_hash")]


def test_create_admin_works_only_while_there_is_no_active_admin(db):
    u = U.create_admin(db, " Asha@Example.COM ", "Asha", by="terminal (test)")
    assert u["email"] == ADMIN and u["role"] == "admin" and u["active"]
    with pytest.raises(U.UserError, match="already an active admin"):
        U.create_admin(db, "other@example.com", "Other", by="terminal (test)")
    assert [x["email"] for x in U.list_users(db)] == [ADMIN]


def test_create_admin_again_after_the_only_admin_was_switched_off_by_hand(db):
    U.create_admin(db, ADMIN, "Asha", by="t")
    db.execute("UPDATE users SET active = 0")                          # (only possible outside the app)
    db.con.commit()
    assert U.create_admin(db, "new@example.com", "New", by="t")["role"] == "admin"


def test_emails_must_look_valid_and_are_unique(db):
    U.create_admin(db, ADMIN, "Asha", by="t")
    for bad in ("", "asha", "asha@", "@example.com", "a b@example.com", "asha@example", "asha@@example.com"):
        with pytest.raises(U.UserError, match="look like an email"):
            U.add_user(db, bad, "X", "viewer", by=ADMIN)
    with pytest.raises(U.UserError, match="already on the list"):
        U.add_user(db, "ASHA@example.com", "Asha again", "viewer", by=ADMIN)
    with pytest.raises(U.UserError, match="Admin, Reviewer or Viewer"):
        U.add_user(db, REV, "Ravi", "boss", by=ADMIN)
    with pytest.raises(U.UserError, match="name"):
        U.add_user(db, REV, "  ", "viewer", by=ADMIN)


def test_the_first_person_added_must_be_an_admin(db):
    with pytest.raises(U.UserError, match="Add an admin first"):
        U.add_user(db, REV, "Ravi", "reviewer", by="fallback@example.com")
    U.add_user(db, ADMIN, "Asha", "admin", by="fallback@example.com")
    U.add_user(db, REV, "Ravi", "reviewer", by=ADMIN)


def test_the_last_active_admin_cant_be_demoted_or_switched_off(db):
    team(db)
    with pytest.raises(U.UserError, match="you are the only active admin"):
        U.set_role(db, ADMIN, "reviewer", by=ADMIN)
    with pytest.raises(U.UserError, match="only active admin"):
        U.set_active(db, ADMIN, False, by=ADMIN)
    U.set_role(db, REV, "admin", by=ADMIN)                              # a second admin: now it's fine
    assert U.set_role(db, ADMIN, "reviewer", by=ADMIN)["role"] == "reviewer"
    with pytest.raises(U.UserError, match="only active admin"):
        U.set_active(db, REV, False, by=ADMIN)
    assert U.active_admins(db) == [REV]


def test_every_change_is_audited(db):
    team(db)
    U.set_role(db, VIEW, "reviewer", by=ADMIN)
    U.set_active(db, VIEW, False, by=ADMIN)
    U.set_active(db, VIEW, True, by=ADMIN)
    U.set_role(db, VIEW, "reviewer", by=ADMIN)                         # no change: no row
    rows = [(a["by_email"], a["user_email"], a["action"], a["detail"]) for a in U.audit_rows(db)]
    assert rows == [("terminal (test)", ADMIN, "added", "admin (first admin, from the terminal)"),
                    (ADMIN, REV, "added", "reviewer"), (ADMIN, VIEW, "added", "viewer"),
                    (ADMIN, VIEW, "role changed", "viewer → reviewer"), (ADMIN, VIEW, "deactivated", "reviewer"),
                    (ADMIN, VIEW, "reactivated", "reviewer")]
    assert all(a["at"] for a in U.audit_rows(db))
    u = U.get_user(db, VIEW)
    assert u["created_by"] == ADMIN and u["updated_by"] == ADMIN and u["updated_at"] >= u["created_at"]


def test_roles_and_the_admin_emails_fallback(db):
    fb = {"fallback@example.com"}
    assert U.role_of("fallback@example.com", db, fb) == "admin"        # empty table: ADMIN_EMAILS are admins
    assert U.role_of(ADMIN, db, fb) is None
    team(db)
    assert U.role_of("fallback@example.com", db, fb) is None           # once anyone is on the list, only the list
    assert U.role_of(ADMIN.upper(), db) == "admin" and U.role_of(REV, db) == "reviewer" and U.role_of(VIEW, db) == "viewer"
    U.set_active(db, REV, False, by=ADMIN)
    assert U.role_of(REV, db) is None
    assert U.can("admin", "users") and U.can("reviewer", "sync") and U.can("reviewer", "review")
    assert not U.can("reviewer", "approve") and not U.can("reviewer", "reopen") and not U.can("reviewer", "users")
    assert not any(U.can("viewer", p) for p in ("users", "sync", "review", "approve", "reopen"))


# ---------- the admin page per role ----------
ROWS = [{"month": "2026-11", "status": "draft", "label": "draft", "has_draft": True, "has_pdf": True,
         "checked": [62, 86], "recheck": 2, "data_to_fix": 7, "synced_at": None, "refreshed_at": None},
        {"month": "2026-10", "status": "approved", "label": "approved", "approved_by": ADMIN, "approved_at": None,
         "url": "https://reports.example/2026-10/"}]


@pytest.fixture
def as_user(tmp_path, dbpath, monkeypatch):
    from starlette.testclient import TestClient
    monkeypatch.setattr(appmod, "month_rows", lambda st, open_db: ROWS)

    def make(email, env=None, session=None):
        fake = Fake()
        app = appmod.create_app({"ADMIN_DEV_USER": email, "ADMIN_DEV_SKIP_LOGIN": "true", **(env or {})}, out_dir=tmp_path,
                                runners=fake.runners(),
                                db_opener=lambda: open_database({}, sqlite_path=dbpath), access_session=session)
        c = TestClient(app, client=("127.0.0.1", 5000), base_url="http://testserver")
        c.fake, c.st = fake, app.state.admin
        return c
    return make


def text(r):
    return r.text.replace("&#x27;", "'").replace("&amp;", "&")


def test_admin_sees_and_can_use_everything(db, as_user):
    team(db)
    c = as_user(ADMIN)
    home = text(c.get("/"))
    assert "Approve & publish" in home and "↩ Reopen" in home and 'href="/users"' in home and "(Admin)" in home
    assert c.get("/users").status_code == 200
    tok = csrf_of(c)
    for path, extra in (("/months/2026-11/sync", {}), ("/months/2026-11/check", {}), ("/months/2026-11/approve", {}),
                        ("/months/2026-10/reopen", {"reason": "fix"})):
        r = post(c, path, csrf=tok, **extra)
        assert r.status_code == 303, path
        wait_done(c, int(r.headers["location"].rsplit("/", 1)[1]))
    assert [n for n, _, _ in c.fake.calls] == ["sync", "preview", "approve", "reopen"]
    assert all(ADMIN in (a + tuple(k.values())) for n, a, k in c.fake.calls if n != "preview")  # who did it


def test_reviewer_can_sync_and_review_but_not_approve_reopen_or_manage_users(db, as_user):
    team(db)
    c = as_user(REV)
    home = text(c.get("/"))
    assert "🔄 Sync" in home and "👁 Review draft" in home
    assert "Approve & publish" not in home and "↩ Reopen" not in home and 'href="/users"' not in home
    assert "an admin approves it" in home
    assert c.get("/users").status_code == 403
    tok = csrf_of(c)
    for path, extra in (("/months/2026-11/check", {}), ("/months/2026-11/approve", {}),
                        ("/months/2026-10/reopen", {"reason": "x"}),
                        ("/users/add", {"email": "new@example.com", "name": "New", "role": "admin"}),
                        ("/users/role", {"email": REV, "role": "admin"}), ("/users/active", {"email": ADMIN, "active": "no"}),
                        ("/users/sync-access", {})):
        assert post(c, path, csrf=tok, **extra).status_code == 403, path
    assert c.get("/months/2026-11/draft").status_code != 403           # (no saved draft here: 404, not refused)
    r = post(c, "/months/2026-11/sync", csrf=tok)
    assert r.status_code == 303
    wait_done(c, 1)
    assert c.fake.calls[0][0] == "sync" and c.fake.calls[0][2]["by"] == REV
    assert U.role_of(REV, db) == "reviewer" and U.get_user(db, "new@example.com") is None


def test_viewer_unknown_and_switched_off_people_get_no_admin_page(db, as_user):
    team(db)
    U.set_active(db, REV, False, by=ADMIN)
    r = as_user(VIEW, env={"PUBLIC_BASE_URL": "https://reports.example"}).get("/")
    assert r.status_code == 403 and "for admins and reviewers" in text(r) and "https://reports.example" in r.text
    for who in (REV, "stranger@example.com"):
        c = as_user(who)
        for path in ("/", "/users", "/help", "/api/jobs/1"):
            r = c.get(path)
            assert r.status_code == 403 and "You don't have access. Ask an admin to add you." in text(r), (who, path)
        assert post(c, "/months/2026-11/sync", csrf="x").status_code == 403
        assert not c.fake.calls


def test_a_switched_off_person_is_blocked_on_their_next_click(db, as_user):
    team(db)
    rev = as_user(REV)
    assert rev.get("/").status_code == 200
    admin = as_user(ADMIN)
    admin.st.roles = rev.st.roles                                   # (one app in real life: share its cache)
    post(admin, "/users/active", csrf=csrf_of(admin), email=REV, active="no")
    assert rev.get("/").status_code == 403


def test_page_visits_record_the_last_login_but_the_progress_poll_doesnt(db, as_user):
    team(db)
    c = as_user(REV)
    assert U.get_user(db, REV)["last_login_at"] is None
    c.get("/api/jobs/1")
    assert U.get_user(db, REV)["last_login_at"] is None
    c.get("/")
    assert U.get_user(db, REV)["last_login_at"]


# ---------- the Users page ----------
def test_users_page_adds_changes_and_switches_people_off_with_audit(db, as_user):
    U.create_admin(db, ADMIN, "Asha", by="t")
    c = as_user(ADMIN)
    tok = csrf_of(c)
    r = post(c, "/users/add", csrf=tok, email="Ravi@Example.com", name="Ravi", role="reviewer")
    assert r.status_code == 303 and r.headers["location"] == "/users"
    page = text(c.get("/users"))
    assert "Added Ravi (ravi@example.com) as Reviewer." in page and NOT_CONNECTED in page
    post(c, "/users/add", csrf=tok, email=VIEW, name="Vimala", role="viewer")
    post(c, "/users/role", csrf=tok, email=VIEW, role="reviewer")
    post(c, "/users/active", csrf=tok, email=VIEW, active="no")
    page = text(c.get("/users"))
    assert "Vimala is switched off" in page and "switched off" in page
    assert [a["action"] for a in U.audit_rows(db)] == ["added", "added", "password reset", "added", "role changed",
                                                       "password reset", "deactivated"]
    assert all(a["by_email"] == ADMIN for a in U.audit_rows(db)[1:])
    post(c, "/users/active", csrf=tok, email=VIEW, active="yes")
    assert U.get_user(db, VIEW)["active"]


def test_users_page_refuses_bad_input_and_the_last_admin_with_plain_words(db, as_user):
    U.create_admin(db, ADMIN, "Asha", by="t")
    c = as_user(ADMIN)
    tok = csrf_of(c)
    post(c, "/users/add", csrf=tok, email="not-an-email", name="X", role="viewer")
    assert "doesn't look like an email address" in text(c.get("/users"))
    post(c, "/users/active", csrf=tok, email=ADMIN, active="no")
    post(c, "/users/role", csrf=tok, email=ADMIN, role="viewer")
    page = text(c.get("/users"))
    assert page.count("Not changed: you are the only active admin") == 2
    assert U.get_user(db, ADMIN)["active"] and U.get_user(db, ADMIN)["role"] == "admin"


def test_users_forms_need_the_csrf_token(db, as_user):
    U.create_admin(db, ADMIN, "Asha", by="t")
    c = as_user(ADMIN)
    assert post(c, "/users/add", email=REV, name="Ravi", role="admin").status_code == 403
    assert post(c, "/users/add", csrf="0" * 64, email=REV, name="Ravi", role="admin").status_code == 403
    assert U.get_user(db, REV) is None


def test_empty_list_lets_admin_emails_in_and_asks_for_an_admin_first(db, as_user):
    c = as_user("dev@example.com", env={"ADMIN_EMAILS": "boss@example.com"})
    page = text(c.get("/users"))
    assert "Nobody is on the list yet" in page
    post(c, "/users/add", csrf=csrf_of(c), email=REV, name="Ravi", role="reviewer")
    assert "Add an admin first" in text(c.get("/users")) and not U.has_users(db)


# ---------- Cloudflare Access ----------
class Resp:
    def __init__(self, status, body):
        self.status_code, self._b = status, body

    def json(self):
        return self._b


class FakeAccess:
    """Answers like the Cloudflare Access API (reusable policies, apps) and records the calls."""

    def __init__(self, app_policies=None):
        self.calls, self.policies, self.n = [], {}, 0
        self.apps = {"app-reports": {"id": "app-reports", "aud": "x", "name": "Reports", "domain": "reports.example",
                                     "type": "self_hosted", "policies": list(app_policies or [])},
                     "app-admin": {"id": "app-admin", "aud": "y", "name": "Admin", "domain": "admin.example",
                                   "type": "self_hosted", "policies": []}}

    def request(self, method, url, headers=None, json=None, timeout=None):
        assert headers["Authorization"] == "Bearer tok-SECRET-123"
        path = url.split("/accounts/acc1", 1)[1]
        self.calls.append((method, path.split("?")[0], json))
        if method == "GET" and path.startswith("/access/policies"):
            return Resp(200, {"success": True, "result": list(self.policies.values()), "result_info": {"total_pages": 1}})
        if method == "POST" and path == "/access/policies":
            self.n += 1
            pol = {**json, "id": f"pol{self.n}"}
            self.policies[pol["id"]] = pol
            return Resp(200, {"success": True, "result": pol})
        if method == "PUT" and path.startswith("/access/policies/"):
            pid = path.rsplit("/", 1)[1]
            self.policies[pid] = {**json, "id": pid}
            return Resp(200, {"success": True, "result": self.policies[pid]})
        app_id = path.rsplit("/", 1)[1]
        if method == "GET":
            return Resp(200, {"success": True, "result": self.apps[app_id]})
        assert "id" not in json and "aud" not in json and json["domain"]          # the app's settings are kept
        self.apps[app_id] = {**self.apps[app_id], **json}
        return Resp(200, {"success": True, "result": self.apps[app_id]})

    def emails(self, key):
        pol = next(p for p in self.policies.values() if p["name"] == POLICY_NAMES[key])
        return sorted(i["email"]["email"] for i in pol["include"])


CF_ENV = {"CLOUDFLARE_ACCOUNT_ID": "acc1", "CLOUDFLARE_ACCESS_API_TOKEN": "tok-SECRET-123",
          "CF_ACCESS_REPORTS_APP_ID": "app-reports", "CF_ACCESS_ADMIN_APP_ID": "app-admin"}


def test_cloudflare_gets_every_active_user_on_reports_and_admins_reviewers_on_the_admin_app(db):
    team(db)
    U.add_user(db, "off@example.com", "Off", "reviewer", by=ADMIN)
    U.set_active(db, "off@example.com", False, by=ADMIN)
    cf = FakeAccess(app_policies=[{"id": "handmade", "precedence": 1}])
    r = sync_access(U.access_lists(db), access_settings(CF_ENV), session=cf)
    assert r.ok and r.connected, r.problems
    assert cf.emails("reports") == [ADMIN, REV, VIEW]
    assert cf.emails("admin") == [ADMIN, REV]
    assert all(p["decision"] == "allow" for p in cf.policies.values())
    pols = cf.apps["app-reports"]["policies"]                          # attached first, the hand-made one kept
    assert pols[0]["precedence"] == 1 and pols[1] == {"id": "handmade", "precedence": 2}
    admin_pols = cf.apps["app-admin"]["policies"]
    assert len(admin_pols) == 1 and cf.policies[admin_pols[0]["id"]]["name"] == POLICY_NAMES["admin"]
    assert cf.policies[pols[0]["id"]]["name"] == POLICY_NAMES["reports"]
    # a later change only rewrites the policies (no new ones, the apps untouched)
    U.set_role(db, REV, "viewer", by=ADMIN)
    cf.calls.clear()
    r = sync_access(U.access_lists(db), access_settings(CF_ENV), session=cf)
    assert r.ok and cf.emails("admin") == [ADMIN] and cf.emails("reports") == [ADMIN, REV, VIEW]
    assert not [c for c in cf.calls if c[0] in ("POST",) or (c[0] == "PUT" and "/apps/" in c[1])]
    assert len(cf.policies) == 2


def test_the_users_page_keeps_cloudflare_in_step(db, as_user):
    U.create_admin(db, ADMIN, "Asha", by="t")
    cf = FakeAccess()
    c = as_user(ADMIN, env=CF_ENV, session=cf)
    tok = csrf_of(c)
    post(c, "/users/add", csrf=tok, email=REV, name="Ravi", role="reviewer")
    post(c, "/users/add", csrf=tok, email=VIEW, name="Vimala", role="viewer")
    assert cf.emails("reports") == [ADMIN, REV, VIEW] and cf.emails("admin") == [ADMIN, REV]
    post(c, "/users/active", csrf=tok, email=REV, active="no")
    assert cf.emails("reports") == [ADMIN, VIEW] and cf.emails("admin") == [ADMIN]
    post(c, "/users/role", csrf=tok, email=VIEW, role="reviewer")
    assert cf.emails("admin") == [ADMIN, VIEW]
    page = text(c.get("/users"))
    assert "Cloudflare updated" in page and NOT_CONNECTED not in page and "tok-SECRET-123" not in page
    n = len(cf.calls)
    post(c, "/users/add", csrf=tok, email="bad", name="X", role="viewer")        # refused: nothing sent
    assert len(cf.calls) == n
    post(c, "/users/sync-access", csrf=tok)
    assert len(cf.calls) > n


def test_cloudflare_errors_are_plain_and_never_show_the_token(db):
    team(db)

    class Boom:
        def request(self, *a, **k):
            raise ConnectionError(f"reset while sending {k['headers']['Authorization']}")

    class Refused:
        def request(self, *a, **k):
            return Resp(403, {"success": False, "errors": [{"code": 10000, "message": "Authentication error"}]})
    for session in (Boom(), Refused()):
        r = sync_access(U.access_lists(db), access_settings(CF_ENV), session=session)
        assert r.connected and not r.ok and "tok-SECRET-123" not in r.text()
    assert "Apps and Policies Edit" in sync_access(U.access_lists(db), access_settings(CF_ENV), session=Refused()).text()
    assert "tok-SECRET" not in repr(access_settings(CF_ENV))


def test_without_cloudflare_settings_nothing_is_sent_and_it_keeps_working(db):
    team(db)
    r = sync_access(U.access_lists(db), access_settings({}))
    assert not r.connected and r.ok and r.text() == NOT_CONNECTED
    assert access_settings({}).missing() == ["CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_ACCESS_API_TOKEN",
                                             "CF_ACCESS_REPORTS_APP_ID", "CF_ACCESS_ADMIN_APP_ID"]
    half = AccessSettings(account_id="acc1", token="tok-SECRET-123", apps={"reports": "app-reports", "admin": ""})
    r = sync_access(U.access_lists(db), half, session=FakeAccess())
    assert r.connected and "admin page isn't connected" in r.text()


# ---------- the terminal ----------
def test_cli_create_admin_once_list_and_sync_access(dbpath, monkeypatch, capsys):
    from koc_review import main as mainmod
    monkeypatch.setattr("koc_review.settings.read_env", lambda *a, **k: {})
    monkeypatch.setattr("koc_review.delivery.db.DB_FILE", dbpath)
    import koc_review.delivery.db as dbm
    real = dbm.open_database
    monkeypatch.setattr(dbm, "open_database", lambda env=None, **k: real(env or {}, sqlite_path=dbpath))
    assert mainmod.main(["users", "create-admin", "--email", ADMIN, "--name", "Asha"]) == 0
    out = capsys.readouterr().out
    assert "Asha (asha@example.com) is the admin" in out and "Cloudflare not connected" in out
    assert mainmod.main(["users", "create-admin", "--email", REV, "--name", "Ravi"]) == 2
    assert "already an active admin" in capsys.readouterr().err
    assert mainmod.main(["users", "list"]) == 0
    out = capsys.readouterr().out
    assert ADMIN in out and "Admin" in out and REV not in out
    assert mainmod.main(["users", "sync-access"]) == 1                  # not connected: says so
    assert mainmod.main(["users", "create-admin", "--email", "nope", "--name", "X"]) == 2
