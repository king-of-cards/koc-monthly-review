"""Who is using the admin app: the Cloudflare Access layer (this file) and the password sign-in (login.py).

Every page needs an email + password sign-in (admin/login.py). When CF_ACCESS_TEAM_DOMAIN and CF_ACCESS_AUD
are set, Cloudflare Access is an extra layer in front: both must pass. Access signs every request it lets
through with a JWT in the `Cf-Access-Jwt-Assertion` header. Every request is then checked:
  - the signature (RS256) against the team's public keys, https://<team>/cdn-cgi/access/certs
    (cached for an hour, fetched again for a key id it hasn't seen),
  - the audience (CF_ACCESS_AUD, the Access application's AUD tag), the issuer (the team domain),
    the expiry,
That gives the person's email. What they may do is their role in the users table (admin/users.py; while
the table is empty, ADMIN_EMAILS are admins). That email is who syncs, approves or reopens.

Local development only: when the server is bound to 127.0.0.1 and ADMIN_DEV_USER is set, the Cloudflare
check is skipped for requests from this computer that did not come through Cloudflare. The login page is
still shown, unless ADMIN_DEV_SKIP_LOGIN=true is also set (then ADMIN_DEV_USER is signed in as is). On any
other host neither is ever used (`serve` refuses to start with them).
"""
from __future__ import annotations

import hashlib
import hmac
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

LOOPBACK = {"127.0.0.1", "::1"}
JWT_HEADER = "cf-access-jwt-assertion"
CLOUDFLARE_HEADERS = ("cf-access-jwt-assertion", "cf-connecting-ip", "cf-ray")   # a request via Cloudflare
CERTS_TTL = 3600
LEEWAY = 30


class AuthError(Exception):
    """Not let in: status 401 (no or bad token), 403 (not an admin) or 503 (sign-in not set up)."""

    def __init__(self, message: str, status: int = 401):
        super().__init__(message)
        self.status = status


def team_url(domain: str) -> str:
    """'kingofcards.cloudflareaccess.com' or 'https://kingofcards.cloudflareaccess.com/' -> the https URL."""
    d = (domain or "").strip().rstrip("/")
    if not d:
        return ""
    return d if d.startswith("https://") else "https://" + d.removeprefix("http://")


@dataclass(frozen=True)
class AdminSettings:
    team: str = ""                              # https://<team>.cloudflareaccess.com
    aud: str = ""
    admins: frozenset[str] = field(default_factory=frozenset)   # ADMIN_EMAILS: admins while the users table is empty
    dev_user: str = ""
    bind_host: str = "127.0.0.1"
    dev_skip_login: bool = False

    @property
    def configured(self) -> bool:
        return bool(self.team and self.aud)

    @property
    def dev_bypass(self) -> bool:
        return bool(self.dev_user) and self.bind_host == "127.0.0.1"

    @property
    def skip_login(self) -> bool:
        return self.dev_bypass and self.dev_skip_login

    def local_dev(self, headers: dict[str, str], client_host: str | None) -> bool:
        """A request from this computer, not through Cloudflare, while ADMIN_DEV_USER is on (127.0.0.1 only)."""
        return self.dev_bypass and client_host in LOOPBACK and not any(h in headers for h in CLOUDFLARE_HEADERS)

    def __repr__(self) -> str:
        return (f"AdminSettings(team={self.team!r}, aud={'set' if self.aud else ''!r}, admins={len(self.admins)}, "
                f"dev_user={self.dev_user!r}, bind_host={self.bind_host!r}, dev_skip_login={self.dev_skip_login})")


def admin_settings(env: dict, bind_host: str = "127.0.0.1") -> AdminSettings:
    admins = frozenset(a.strip().lower() for a in (env.get("ADMIN_EMAILS") or "").split(",") if a.strip())
    return AdminSettings(team=team_url(env.get("CF_ACCESS_TEAM_DOMAIN", "")), aud=(env.get("CF_ACCESS_AUD") or "").strip(),
                         admins=admins, dev_user=(env.get("ADMIN_DEV_USER") or "").strip(), bind_host=bind_host,
                         dev_skip_login=(env.get("ADMIN_DEV_SKIP_LOGIN") or "").strip().lower() in ("1", "true", "yes"))


class Certs:
    """The team's signing keys (JWKS), cached."""

    def __init__(self, team: str, fetch: Callable[[str], dict] | None = None, now: Callable[[], float] = time.time):
        self.team, self._fetch, self._now = team, fetch or _http_json, now
        self._keys: dict[str, dict] = {}
        self._at = 0.0
        self._lock = threading.Lock()

    def key(self, kid: str) -> dict | None:
        with self._lock:
            fresh = self._now() - self._at < CERTS_TTL
            if not fresh or (kid not in self._keys and self._now() - self._at > 60):
                doc = self._fetch(f"{self.team}/cdn-cgi/access/certs")
                self._keys = {k["kid"]: k for k in doc.get("keys") or [] if k.get("kid")}
                self._at = self._now()
            return self._keys.get(kid)


def _http_json(url: str) -> dict:
    import requests
    r = requests.get(url, timeout=10)
    r.raise_for_status()
    return r.json()


def verify_token(token: str, s: AdminSettings, certs: Certs) -> str:
    """The email from a valid Cloudflare Access token; AuthError otherwise (never echoes the token). Whether
    that person may use the app is the users table's call (admin/users.py)."""
    import jwt
    if not token:
        raise AuthError("Please sign in through the company sign-in page.")
    try:
        head = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        raise AuthError("Your sign-in could not be read. Please sign in again.") from None
    if head.get("alg") != "RS256":
        raise AuthError("Your sign-in could not be checked. Please sign in again.")
    try:
        jwk = certs.key(head.get("kid") or "")
    except Exception:  # noqa: BLE001 - can't reach Cloudflare for the keys
        raise AuthError("Sign-in can't be checked right now. Please try again in a minute.", 503) from None
    if jwk is None:
        raise AuthError("Your sign-in could not be checked. Please sign in again.")
    try:
        claims = jwt.decode(token, jwt.PyJWK(jwk).key, algorithms=["RS256"], audience=s.aud, issuer=s.team,
                            leeway=LEEWAY, options={"require": ["exp", "aud", "iss"]})
    except jwt.ExpiredSignatureError:
        raise AuthError("Your sign-in has expired. Please sign in again.") from None
    except jwt.PyJWTError:
        raise AuthError("Your sign-in could not be checked. Please sign in again.") from None
    email = str(claims.get("email") or "").strip().lower()
    if not email:
        raise AuthError("Your sign-in has no email address.", 403)
    return email


def identify(headers: dict[str, str], client_host: str | None, s: AdminSettings, certs: Certs | None) -> str | None:
    """The Cloudflare layer. Returns the dev user for a local development request, the verified email when
    Cloudflare Access is set up, or None when there is no Cloudflare layer (the password sign-in still
    applies). AuthError when Access is set up and the token is missing or bad. headers: lower-case names."""
    if s.local_dev(headers, client_host):
        return s.dev_user
    if not s.configured:
        return None
    if certs is None:
        raise AuthError("Sign-in can't be checked right now. Please try again in a minute.", 503)
    return verify_token(headers.get(JWT_HEADER, ""), s, certs)


# ---------- CSRF ----------
class Csrf:
    """A token per signed-in user, made with a secret that lives only in this process."""

    def __init__(self, secret: bytes):
        self.secret = secret

    def token(self, user: str) -> str:
        return hmac.new(self.secret, user.encode("utf-8"), hashlib.sha256).hexdigest()

    def ok(self, user: str, token: str | None) -> bool:
        return bool(token) and hmac.compare_digest(self.token(user), token or "")
