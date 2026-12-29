"""Signing in to the admin page with email + password: sessions, lockout, password changes, reset links.

  - 5 wrong passwords in a row lock the account for 15 minutes; the message is the same for a wrong email,
    a wrong password, a switched-off person or a viewer, so it never tells which emails are on the list
    (unknown emails are counted and "locked" in memory too).
  - A session is a random token in a cookie; only its sha256 is stored (sessions.token_hash). It lasts 8
    hours and slides while the person is active. Changing or resetting a password ends every session of
    that person (the browser that changed it gets a fresh one).
  - A reset link carries a random token (only its sha256 is stored), works for 30 minutes, once.
Every sign-in, failure, lockout, password change and reset is written to user_audit.
"""
from __future__ import annotations

import hashlib
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from . import passwords as P
from .users import EMAIL_RE, UserError, get_user

SESSION_HOURS = 8
LOCK_AFTER = 5
LOCK_MINUTES = 15
RESET_MINUTES = 30
SLIDE_EVERY_S = 60                                # write last_seen at most once a minute per session
ADMIN_ROLES = ("admin", "reviewer")
WRONG = "That email and password don't match. Check them and try again."
LOCKED = "Too many attempts. Try again in 15 minutes."


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def token_hash(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def _audit(db: Any, by: str, email: str, action: str, detail: str = "", at: datetime | None = None) -> None:
    db.insert("user_audit", {"at": iso(at or utcnow()), "by_email": by, "user_email": email, "action": action,
                             "detail": detail or None})


# ---------- counting attempts in memory (unknown emails; attempts per address) ----------
class Throttle:
    """At most `limit` events per `window` per key; then the key is blocked for `block`."""

    def __init__(self, limit: int, window: timedelta, block: timedelta | None = None):
        self.limit, self.window, self.block = limit, window, block or window
        self._hits: dict[str, list[datetime]] = {}
        self._until: dict[str, datetime] = {}
        self._lock = threading.Lock()

    def blocked(self, key: str, at: datetime) -> bool:
        with self._lock:
            u = self._until.get(key)
            if u and at < u:
                return True
            self._until.pop(key, None)
            return False

    def hit(self, key: str, at: datetime) -> bool:
        """Count one event; True if the key is now blocked."""
        with self._lock:
            hits = [t for t in self._hits.get(key, []) if at - t < self.window] + [at]
            if len(hits) >= self.limit:
                self._until[key] = at + self.block
                self._hits.pop(key, None)
                if len(self._until) > 10000:                # never grows without end
                    self._until = {k: v for k, v in self._until.items() if v > at}
                return True
            self._hits[key] = hits
            if len(self._hits) > 10000:
                self._hits = {k: v for k, v in self._hits.items() if at - v[-1] < self.window}
            return False

    def clear(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)
            self._until.pop(key, None)


@dataclass
class LoginResult:
    user: dict | None
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.user is not None


def attempt_login(db: Any, email: str, password: str, *, unknown: Throttle, at: datetime | None = None) -> LoginResult:
    """Check an email + password. Same message for every kind of wrong; 5 wrong in a row -> locked 15 minutes."""
    at = at or utcnow()
    e = (email or "").strip().lower()[:254]
    who = e if EMAIL_RE.match(e) else "(not an email)"
    u = get_user(db, e) if who == e else None
    can_sign_in = bool(u and u["active"] and u["role"] in ADMIN_ROLES and u.get("password_hash"))
    if not can_sign_in:
        P.verify_password(None, password)                   # the same slow work as a real check
        if unknown.blocked(who, at):
            return LoginResult(None, LOCKED)
        with db.transaction():
            _audit(db, "(sign-in page)", who, "login failed", "not on the list, switched off or no password", at)
        return LoginResult(None, LOCKED if unknown.hit(who, at) else WRONG)
    locked = parse(u.get("locked_until"))
    if locked and at < locked:
        P.verify_password(u["password_hash"], password)
        with db.transaction():
            _audit(db, "(sign-in page)", e, "login failed", "while locked", at)
        return LoginResult(None, LOCKED)
    if not P.verify_password(u["password_hash"], password):
        fails = int(u.get("failed_logins") or 0) + 1
        with db.transaction():
            if fails >= LOCK_AFTER:
                db.execute("UPDATE users SET failed_logins = 0, locked_until = ? WHERE id = ?",
                           (iso(at + timedelta(minutes=LOCK_MINUTES)), u["id"]))
                _audit(db, "(sign-in page)", e, "login failed", "wrong password", at)
                _audit(db, "(sign-in page)", e, "locked", f"{LOCK_AFTER} wrong passwords: locked for {LOCK_MINUTES} minutes", at)
                return LoginResult(None, LOCKED)
            db.execute("UPDATE users SET failed_logins = ? WHERE id = ?", (fails, u["id"]))
            _audit(db, "(sign-in page)", e, "login failed", "wrong password", at)
        return LoginResult(None, WRONG)
    with db.transaction():
        db.execute("UPDATE users SET failed_logins = 0, locked_until = NULL, last_login_at = ? WHERE id = ?",
                   (iso(at), u["id"]))
        if P.needs_rehash(u["password_hash"]):
            db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (P.hash_password(password), u["id"]))
        _audit(db, e, e, "login", "", at)
    return LoginResult(get_user(db, e))


# ---------- sessions ----------
def create_session(db: Any, user: dict, ip: str = "", user_agent: str = "", at: datetime | None = None) -> str:
    """A new session; returns the cookie's token (only its hash is stored)."""
    at = at or utcnow()
    token = secrets.token_urlsafe(32)
    with db.transaction():
        db.execute("DELETE FROM sessions WHERE expires_at < ?", (iso(at),))          # tidy up
        db.insert("sessions", {"token_hash": token_hash(token), "user_id": user["id"], "created_at": iso(at),
                               "expires_at": iso(at + timedelta(hours=SESSION_HOURS)), "last_seen_at": iso(at),
                               "ip": (ip or "")[:64], "user_agent": (user_agent or "")[:300]})
    return token


def session_user(db: Any, token: str | None, at: datetime | None = None) -> dict | None:
    """The signed-in person for a session cookie (still active, admin or reviewer), sliding its expiry; else None."""
    if not token:
        return None
    at = at or utcnow()
    rows = db.query("SELECT * FROM sessions WHERE token_hash = ?", (token_hash(token),))
    if not rows:
        return None
    s = rows[0]
    if (parse(s["expires_at"]) or at) <= at:
        with db.transaction():
            db.execute("DELETE FROM sessions WHERE id = ?", (s["id"],))
        return None
    urows = db.query("SELECT * FROM users WHERE id = ?", (s["user_id"],))
    u = get_user(db, urows[0]["email"]) if urows else None
    if not u or not u["active"] or u["role"] not in ADMIN_ROLES:
        with db.transaction():
            db.execute("DELETE FROM sessions WHERE id = ?", (s["id"],))
        return None
    seen = parse(s["last_seen_at"]) or at
    if (at - seen).total_seconds() >= SLIDE_EVERY_S:
        with db.transaction():
            db.execute("UPDATE sessions SET last_seen_at = ?, expires_at = ? WHERE id = ?",
                       (iso(at), iso(at + timedelta(hours=SESSION_HOURS)), s["id"]))
    return {**u, "session_id": s["id"]}


def end_session(db: Any, token: str | None) -> None:
    if token:
        with db.transaction():
            db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(token),))


def end_all_sessions(db: Any, user_id: int) -> None:
    with db.transaction():
        db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))


# ---------- passwords ----------
def _must_user(db: Any, email: str) -> dict:
    u = get_user(db, email)
    if not u:
        raise UserError(f"{(email or '').strip()} is not on the list.")
    return u


def set_password(db: Any, email: str, new_password: str, by: str, *, temporary: bool = False,
                 action: str = "password changed", detail: str = "", at: datetime | None = None) -> dict:
    """Store a new password (its hash), unlock the account and end all its sessions. A temporary password
    must be changed at the next sign-in."""
    at = at or utcnow()
    u = _must_user(db, email)
    if u["role"] not in ADMIN_ROLES:
        raise UserError("Viewers don't need a password: they see the reports through the company sign-in.")
    if not temporary:
        P.check_rules(new_password, u["email"])
    with db.transaction():
        db.execute("UPDATE users SET password_hash = ?, must_change_password = ?, failed_logins = 0, locked_until = NULL, "
                   "password_changed_at = ?, updated_by = ?, updated_at = ? WHERE id = ?",
                   (P.hash_password(new_password), 1 if temporary else 0, iso(at), by, iso(at), u["id"]))
        db.execute("DELETE FROM sessions WHERE user_id = ?", (u["id"],))
        db.execute("UPDATE password_resets SET used_at = ? WHERE user_id = ? AND used_at IS NULL", (iso(at), u["id"]))
        _audit(db, by, u["email"], action, detail, at)
    return get_user(db, u["email"])


def give_temporary_password(db: Any, email: str, by: str, why: str, at: datetime | None = None) -> str:
    """A new temporary password (returned once, never stored), to change at the next sign-in."""
    temp = P.temporary_password()
    set_password(db, email, temp, by, temporary=True, action="password reset", detail=why, at=at)
    return temp


def change_own_password(db: Any, user: dict, current: str, new: str, repeat: str, at: datetime | None = None) -> dict:
    if not P.verify_password(user.get("password_hash"), current):
        raise P.PasswordError("Your current password isn't right.")
    if new != repeat:
        raise P.PasswordError("The two new passwords are different.")
    if P.verify_password(user.get("password_hash"), new):
        raise P.PasswordError("Please choose a new password, not the same one again.")
    return set_password(db, user["email"], new, user["email"], at=at)


# ---------- reset links ----------
def create_reset(db: Any, email: str, at: datetime | None = None) -> tuple[dict, str] | None:
    """A reset token for someone who may sign in (None otherwise: the caller says the same either way)."""
    at = at or utcnow()
    e = (email or "").strip().lower()
    u = get_user(db, e) if EMAIL_RE.match(e) else None
    if not u or not u["active"] or u["role"] not in ADMIN_ROLES:
        return None
    token = secrets.token_urlsafe(32)
    with db.transaction():
        db.execute("UPDATE password_resets SET used_at = ? WHERE user_id = ? AND used_at IS NULL", (iso(at), u["id"]))
        db.execute("DELETE FROM password_resets WHERE expires_at < ?", (iso(at - timedelta(days=30)),))
        db.insert("password_resets", {"token_hash": token_hash(token), "user_id": u["id"], "created_at": iso(at),
                                      "expires_at": iso(at + timedelta(minutes=RESET_MINUTES)), "used_at": None})
    return u, token


def reset_target(db: Any, token: str | None, at: datetime | None = None) -> dict | None:
    """The person a reset link is for, if it is unused and not expired."""
    if not token:
        return None
    at = at or utcnow()
    rows = db.query("SELECT * FROM password_resets WHERE token_hash = ?", (token_hash(token),))
    if not rows or rows[0]["used_at"] or (parse(rows[0]["expires_at"]) or at) <= at:
        return None
    urows = db.query("SELECT email FROM users WHERE id = ?", (rows[0]["user_id"],))
    u = get_user(db, urows[0]["email"]) if urows else None
    return u if u and u["active"] and u["role"] in ADMIN_ROLES else None


def use_reset(db: Any, token: str, new: str, repeat: str, at: datetime | None = None) -> dict:
    at = at or utcnow()
    u = reset_target(db, token, at)
    if not u:
        raise P.PasswordError("This link has expired or was already used. Ask for a new one.")
    if new != repeat:
        raise P.PasswordError("The two passwords are different.")
    P.check_rules(new, u["email"])
    with db.transaction():
        db.execute("UPDATE password_resets SET used_at = ? WHERE token_hash = ?", (iso(at), token_hash(token)))
        set_password(db, u["email"], new, u["email"], action="password reset", detail="with the emailed link", at=at)
    return get_user(db, u["email"])
