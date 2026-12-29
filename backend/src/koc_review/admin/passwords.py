"""Passwords for the admin page: argon2id hashes (argon2-cffi), the rules, temporary passwords.

Only hashes are stored (users.password_hash). A password or a token never goes to a log, the database,
an error message or the page (a temporary password is shown once, to the admin who made it).
"""
from __future__ import annotations

import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

MIN_LENGTH = 10
MAX_LENGTH = 200                                  # long enough for any pass-phrase; stops a slow-hash DoS
_HASHER = PasswordHasher()                        # argon2id, the library's current defaults
# a hash to check against when the email is unknown, so a wrong email takes as long as a wrong password
_DUMMY = _HASHER.hash(secrets.token_urlsafe(24))

# a small list of passwords people pick (10+ characters, so the length rule doesn't already stop them)
COMMON = frozenset("""
1234567890 12345678910 0123456789 0987654321 1111111111 1234512345 1122334455 1q2w3e4r5t 1qaz2wsx3edc
qwertyuiop qwerty1234 qwerty12345 qwertyuiop1 asdfghjkl1 asdfghjkl; zxcvbnm123 password12 password123
password1234 passw0rd12 p@ssword12 p@ssw0rd123 password!1 password@123 iloveyou12 iloveyou123
welcome123 welcome@123 welcome1234 letmein123 changeme123 administrator admin12345 admin@1234 admin123456
abcdefghij abc1234567 abcd123456 aaaaaaaaaa monkey1234 dragon1234 football12 baseball12 sunshine12
princess12 superman12 trustno1234 starwars12 whatever12 computer12 internet12 qazwsxedcr 987654321a
india12345 india@1234 kingofcards kingofcards1 kingofcards123 koc12345678 koc@123456 monthlyreview
""".split())

_TEMP_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"      # no 0/o, 1/l/i: easy to read out and type


class PasswordError(ValueError):
    """A password that breaks a rule, with a plain reason."""


def hash_password(password: str) -> str:
    return _HASHER.hash(password)


def verify_password(stored_hash: str | None, password: str) -> bool:
    """True if the password matches. Always does the slow work, even with no hash, so timing tells nothing."""
    if not password or len(password) > MAX_LENGTH:
        _check(_DUMMY, "x")
        return False
    return _check(stored_hash or _DUMMY, password) and bool(stored_hash)


def _check(h: str, password: str) -> bool:
    try:
        return _HASHER.verify(h, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(stored_hash: str) -> bool:
    try:
        return _HASHER.check_needs_rehash(stored_hash)
    except InvalidHashError:
        return False


def check_rules(password: str, email: str = "") -> None:
    """PasswordError if the password breaks a rule."""
    p = password or ""
    if len(p) < MIN_LENGTH:
        raise PasswordError(f"The password needs at least {MIN_LENGTH} characters.")
    if len(p) > MAX_LENGTH:
        raise PasswordError(f"The password can have at most {MAX_LENGTH} characters.")
    low = p.strip().lower()
    e = (email or "").strip().lower()
    if e and (low == e or low == e.split("@")[0]):
        raise PasswordError("The password can't be your email address.")
    if low in COMMON or len(set(low)) <= 2:
        raise PasswordError("That password is too easy to guess. Try a few unrelated words together.")


def temporary_password() -> str:
    """Like 'k7mq-x2fp-9rtw': 12 random characters (about 59 bits), easy to read out."""
    return "-".join("".join(secrets.choice(_TEMP_ALPHABET) for _ in range(4)) for _ in range(3))
