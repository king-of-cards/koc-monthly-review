"""Power BI login: device code flow for a user account (Option A), with a persistent token cache.

The cache (backend/.token_cache.json, git-ignored) holds a refresh token, so after one
`python -m koc_review login` later runs sign in silently. Tokens are never printed or logged:
only MSAL's error code and description are ever shown.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import msal

from ..paths import TOKEN_CACHE_FILE
from ..settings import PowerBISettings

SCOPES = ["https://analysis.windows.net/powerbi/api/.default"]
LOGIN_HINT = "Run: python -m koc_review login"


class AuthError(Exception):
    pass


@dataclass
class LoginResult:
    account: str
    access_token: str
    from_cache: bool

    def __repr__(self) -> str:  # keep the token out of logs, tracebacks and debuggers
        return f"LoginResult(account={self.account!r}, from_cache={self.from_cache})"


def load_cache(path: Path = TOKEN_CACHE_FILE) -> msal.SerializableTokenCache:
    cache = msal.SerializableTokenCache()
    if path.exists():
        cache.deserialize(path.read_text(encoding="utf-8"))
    return cache


def save_cache(cache: msal.SerializableTokenCache, path: Path = TOKEN_CACHE_FILE) -> None:
    if cache.has_state_changed:
        path.write_text(cache.serialize(), encoding="utf-8")


def build_app(settings: PowerBISettings, cache: msal.SerializableTokenCache) -> msal.PublicClientApplication:
    if settings.auth_mode != "user":
        raise AuthError(f"POWERBI_AUTH_MODE={settings.auth_mode} isn't supported yet; set POWERBI_AUTH_MODE=user.")
    missing = settings.missing("tenant_id", "client_id")
    if missing:
        raise AuthError(f"Missing in .env: {', '.join(missing)} (from the Azure app registration).")
    return msal.PublicClientApplication(
        settings.client_id,
        authority=f"https://login.microsoftonline.com/{settings.tenant_id}",
        token_cache=cache,
    )


def _error(result: dict) -> AuthError:
    # Only the error code/description: never the whole result, which can hold tokens.
    code = result.get("error", "unknown_error")
    desc = (result.get("error_description") or "").splitlines()[0:1]
    return AuthError(f"Login failed: {code}" + (f" - {desc[0]}" if desc else ""))


def _silent(app: msal.PublicClientApplication) -> LoginResult | None:
    for account in app.get_accounts():
        result = app.acquire_token_silent(SCOPES, account=account)
        if result and "access_token" in result:
            return LoginResult(account.get("username", "unknown"), result["access_token"], True)
    return None


def login(settings: PowerBISettings, show: Callable[[str], None] = print,
          cache_path: Path = TOKEN_CACHE_FILE) -> LoginResult:
    """Silent login from the cache if possible, else the device code flow (shows code + URL)."""
    cache = load_cache(cache_path)
    app = build_app(settings, cache)
    try:
        found = _silent(app)
        if found:
            return found
        flow = app.initiate_device_flow(scopes=SCOPES)
        if "user_code" not in flow:
            raise _error(flow)
        show(flow["message"])  # "To sign in, use a web browser to open ... and enter the code ..."
        result = app.acquire_token_by_device_flow(flow)
        if "access_token" not in result:
            raise _error(result)
        claims = result.get("id_token_claims") or {}
        account = claims.get("preferred_username") or claims.get("name") or "unknown"
        return LoginResult(account, result["access_token"], False)
    finally:
        save_cache(cache, cache_path)


def get_token(settings: PowerBISettings, cache_path: Path = TOKEN_CACHE_FILE) -> str:
    """Access token from the cache (refreshing it if needed). Never prompts."""
    cache = load_cache(cache_path)
    app = build_app(settings, cache)
    try:
        found = _silent(app)
    finally:
        save_cache(cache, cache_path)
    if not found:
        raise AuthError(f"Not logged in to Power BI (or the login expired). {LOGIN_HINT}")
    return found.access_token
