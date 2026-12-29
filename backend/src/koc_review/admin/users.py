"""Who may use the admin page and see the reports: the `users` table, with an audit trail (`user_audit`).

Roles
  admin     manage users, sync, review drafts, approve, reopen
  reviewer  sync and review drafts (no approve, reopen or users)
  viewer    no admin page: sees the published reports only (Cloudflare Access on the report website)

The admin page needs an email + password sign-in (admin/login.py; only argon2id hashes are stored).
The report website stays on Cloudflare Access. While the users table is empty, the emails in ADMIN_EMAILS
count as admins (only useful for local development without login); once any user exists, only the table
decides. The first admin is made from the terminal:
`python -m koc_review users create-admin --email ... --name ...`.

Every change keeps at least one active admin, and is written to user_audit (who, what, which user, when).
"""
from __future__ import annotations

import re
from typing import Any

from ..delivery.db import now

ROLES = ("admin", "reviewer", "viewer")
PERMISSIONS: dict[str, frozenset[str]] = {
    "admin": frozenset({"users", "sync", "review", "approve", "reopen"}),
    "reviewer": frozenset({"sync", "review"}),
    "viewer": frozenset(),
}
ROLE_WORDS = {"admin": "Admin", "reviewer": "Reviewer", "viewer": "Viewer"}
ROLE_HELP = {"admin": "can do everything, including adding people",
             "reviewer": "can sync and look at drafts, but not approve",
             "viewer": "sees the published reports only"}
EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                      r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")


class UserError(Exception):
    """A change that was not made, with a plain reason for the page or the terminal."""


def clean_email(email: str | None) -> str:
    e = (email or "").strip().lower()
    if len(e) > 254 or not EMAIL_RE.match(e) or "." not in e.rsplit("@", 1)[-1]:
        raise UserError(f"“{(email or '').strip()}” doesn't look like an email address.")
    return e


def clean_name(name: str | None) -> str:
    n = " ".join((name or "").split())
    if not n:
        raise UserError("Please give the person's name.")
    if len(n) > 120:
        raise UserError("That name is too long.")
    return n


def clean_role(role: str | None) -> str:
    r = (role or "").strip().lower()
    if r not in ROLES:
        raise UserError("Please choose Admin, Reviewer or Viewer.")
    return r


def can(role: str | None, permission: str) -> bool:
    return permission in PERMISSIONS.get(role or "", frozenset())


# ---------- reading ----------
def _row(r: dict | None) -> dict | None:
    if r is None:
        return None
    return {**r, "active": bool(r.get("active"))}


def get_user(db: Any, email: str) -> dict | None:
    rows = db.query("SELECT * FROM users WHERE email = ?", ((email or "").strip().lower(),))
    return _row(rows[0]) if rows else None


def list_users(db: Any) -> list[dict]:
    """Active first, then admins, reviewers, viewers, then by name."""
    order = {r: i for i, r in enumerate(ROLES)}
    rows = [_row(r) for r in db.query("SELECT * FROM users")]
    return sorted(rows, key=lambda u: (not u["active"], order.get(u["role"], 9), (u["name"] or "").lower(), u["email"]))


def has_users(db: Any) -> bool:
    return bool(db.scalar("SELECT COUNT(*) FROM users"))


def active_admins(db: Any) -> list[str]:
    return [r["email"] for r in db.query("SELECT email FROM users WHERE role = 'admin' AND active = 1 ORDER BY email")]


def audit_rows(db: Any, email: str | None = None) -> list[dict]:
    if email:
        return db.query("SELECT * FROM user_audit WHERE user_email = ? ORDER BY id", (email.lower(),))
    return db.query("SELECT * FROM user_audit ORDER BY id")


def role_of(email: str, db: Any, fallback_admins: frozenset[str] | set[str] = frozenset()) -> str | None:
    """The role of an active user; None for an unknown or inactive email. While the table is empty, the
    fallback list (ADMIN_EMAILS) are admins."""
    e = (email or "").strip().lower()
    if not has_users(db):
        return "admin" if e in fallback_admins else None
    u = get_user(db, e)
    return u["role"] if u and u["active"] else None


def access_lists(db: Any) -> dict[str, list[str]]:
    """Who Cloudflare Access should let in: 'reports' (every active user), 'admin' (active admins and
    reviewers)."""
    rows = db.query("SELECT email, role FROM users WHERE active = 1 ORDER BY email")
    return {"reports": [r["email"] for r in rows],
            "admin": [r["email"] for r in rows if r["role"] in ("admin", "reviewer")]}


# ---------- changing ----------
def _audit(db: Any, by: str, email: str, action: str, detail: str = "") -> None:
    db.insert("user_audit", {"at": now(), "by_email": by, "user_email": email, "action": action, "detail": detail or None})


def create_admin(db: Any, email: str, name: str, by: str) -> dict:
    """The first admin, from the terminal. Refused once there is an active admin."""
    e, n = clean_email(email), clean_name(name)
    with db.transaction():
        if active_admins(db):
            raise UserError("There is already an active admin. Ask them to add you on the admin page "
                            "(Users), or use `users list` to see who it is.")
        u = get_user(db, e)
        t = now()
        if u:                                       # an existing (inactive or non-admin) user becomes the admin
            db.execute("UPDATE users SET name = ?, role = 'admin', active = 1, updated_by = ?, updated_at = ? "
                       "WHERE email = ?", (n, by, t, e))
            _audit(db, by, e, "role changed" if u["active"] else "reactivated",
                   f"{u['role']} → admin (first admin, from the terminal)")
        else:
            db.insert("users", {"email": e, "name": n, "role": "admin", "active": 1, "created_by": by, "created_at": t,
                                "updated_by": by, "updated_at": t})
            _audit(db, by, e, "added", "admin (first admin, from the terminal)")
    return get_user(db, e)


def add_user(db: Any, email: str, name: str, role: str, by: str) -> dict:
    e, n, r = clean_email(email), clean_name(name), clean_role(role)
    with db.transaction():
        u = get_user(db, e)
        if u:
            raise UserError(f"{e} is already on the list" + ("" if u["active"] else " (switched off: reactivate them)") + ".")
        if r != "admin" and not active_admins(db):
            raise UserError("Add an admin first (yourself, for example): once anyone is on the list, only the list "
                            "decides who gets in.")
        t = now()
        db.insert("users", {"email": e, "name": n, "role": r, "active": 1, "created_by": by, "created_at": t,
                            "updated_by": by, "updated_at": t})
        _audit(db, by, e, "added", r)
    return get_user(db, e)


def _must(db: Any, email: str) -> dict:
    u = get_user(db, email)
    if not u:
        raise UserError(f"{email} is not on the list.")
    return u


def _keeps_an_admin(db: Any, u: dict, by: str) -> None:
    if u["role"] == "admin" and u["active"] and active_admins(db) == [u["email"]]:
        who = "you are" if u["email"] == (by or "").lower() else f"{u['email']} is"
        raise UserError(f"Not changed: {who} the only active admin. Make someone else an admin first.")


def set_role(db: Any, email: str, role: str, by: str) -> dict:
    r = clean_role(role)
    with db.transaction():
        u = _must(db, email)
        if u["role"] == r:
            return u
        if r != "admin":
            _keeps_an_admin(db, u, by)
        db.execute("UPDATE users SET role = ?, updated_by = ?, updated_at = ? WHERE email = ?", (r, by, now(), u["email"]))
        if r == "viewer":                               # no admin page any more: sign them out
            db.execute("DELETE FROM sessions WHERE user_id = ?", (u["id"],))
        _audit(db, by, u["email"], "role changed", f"{u['role']} → {r}")
    return get_user(db, u["email"])


def set_active(db: Any, email: str, active: bool, by: str) -> dict:
    with db.transaction():
        u = _must(db, email)
        if u["active"] == bool(active):
            return u
        if not active:
            _keeps_an_admin(db, u, by)
        db.execute("UPDATE users SET active = ?, updated_by = ?, updated_at = ? WHERE email = ?",
                   (1 if active else 0, by, now(), u["email"]))
        if not active:                                  # signed out everywhere at once
            db.execute("DELETE FROM sessions WHERE user_id = ?", (u["id"],))
        _audit(db, by, u["email"], "reactivated" if active else "deactivated", u["role"])
    return get_user(db, u["email"])


def record_login(db: Any, email: str) -> None:
    with db.transaction():
        db.execute("UPDATE users SET last_login_at = ? WHERE email = ?", (now(), (email or "").lower()))
