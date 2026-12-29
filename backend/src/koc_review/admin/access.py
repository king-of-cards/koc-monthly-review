"""Keep Cloudflare Access in step with the users table.

Two Access applications:
  reports site (CF_ACCESS_REPORTS_APP_ID)  every active user: admins, reviewers and viewers
  admin app    (CF_ACCESS_ADMIN_APP_ID)    active admins and reviewers only

For each, the app keeps one *reusable* Access policy that this code owns, "KOC Monthly Review – report
users (managed)" / "KOC Monthly Review – admin users (managed)": an Allow policy listing the emails. A
sync rewrites that policy's email list (creating it, and attaching it to the app, the first time). The
app's other policies are left alone, so remove any older hand-made "allow these emails" policy once the
managed one is in place, or someone switched off here could still get in through it.

Settings: CLOUDFLARE_ACCOUNT_ID, CLOUDFLARE_ACCESS_API_TOKEN (permission "Access: Apps and Policies Edit"),
CF_ACCESS_REPORTS_APP_ID, CF_ACCESS_ADMIN_APP_ID. Without them nothing is sent, and the Users page says to
add people in Cloudflare by hand. The token is never logged or shown.

API: GET/POST /accounts/{acct}/access/policies, PUT /accounts/{acct}/access/policies/{id},
GET/PUT /accounts/{acct}/access/apps/{app_id} (attach only).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

API = "https://api.cloudflare.com/client/v4"
POLICY_NAMES = {"reports": "KOC Monthly Review – report users (managed)",
                "admin": "KOC Monthly Review – admin users (managed)"}
APP_WORDS = {"reports": "report website", "admin": "admin page"}
NOT_CONNECTED = "Cloudflare not connected: also add this email in Cloudflare Access by hand."
_READ_ONLY = ("id", "uid", "aud", "created_at", "updated_at")


class AccessError(Exception):
    pass


@dataclass(frozen=True)
class AccessSettings:
    account_id: str = ""
    token: str = ""
    apps: dict[str, str] = field(default_factory=dict)       # 'reports' / 'admin' -> app id

    @property
    def connected(self) -> bool:
        return bool(self.account_id and self.token and any(self.apps.values()))

    def missing(self) -> list[str]:
        return [k for k, v in (("CLOUDFLARE_ACCOUNT_ID", self.account_id), ("CLOUDFLARE_ACCESS_API_TOKEN", self.token),
                               ("CF_ACCESS_REPORTS_APP_ID", self.apps.get("reports")),
                               ("CF_ACCESS_ADMIN_APP_ID", self.apps.get("admin"))) if not v]

    def __repr__(self) -> str:                                    # never print the token
        return (f"AccessSettings(account_id={self.account_id!r}, token={'set' if self.token else ''!r}, "
                f"apps={self.apps!r})")


def access_settings(env: dict) -> AccessSettings:
    apps = {"reports": (env.get("CF_ACCESS_REPORTS_APP_ID") or "").strip(),
            "admin": (env.get("CF_ACCESS_ADMIN_APP_ID") or "").strip()}
    return AccessSettings(account_id=(env.get("CLOUDFLARE_ACCOUNT_ID") or "").strip(),
                          token=(env.get("CLOUDFLARE_ACCESS_API_TOKEN") or "").strip(), apps=apps)


@dataclass
class SyncResult:
    connected: bool
    ok: bool = True
    done: list[str] = field(default_factory=list)       # plain lines: what was updated
    problems: list[str] = field(default_factory=list)

    def text(self) -> str:
        if not self.connected:
            return NOT_CONNECTED
        return " ".join(self.done + self.problems)


class _Client:
    def __init__(self, s: AccessSettings, session: Any, timeout: float):
        self.s, self.timeout = s, timeout
        if session is None:
            import requests
            session = requests.Session()
        self.http = session

    def call(self, method: str, path: str, body: dict | None = None) -> Any:
        url = f"{API}/accounts/{self.s.account_id}{path}"
        try:
            r = self.http.request(method, url, headers={"Authorization": f"Bearer {self.s.token}"}, json=body,
                                  timeout=self.timeout)
        except Exception as e:  # noqa: BLE001 - never echo the request (it carries the token)
            raise AccessError(f"couldn't reach Cloudflare ({type(e).__name__})") from None
        try:
            data = r.json()
        except ValueError:
            data = None
        if r.status_code >= 400 or not isinstance(data, dict) or not data.get("success", False):
            errs = "; ".join(str(e.get("message") or e.get("code")) for e in (data or {}).get("errors") or []) \
                if isinstance(data, dict) else ""
            hint = (" (check that CLOUDFLARE_ACCESS_API_TOKEN has “Access: Apps and Policies Edit” and the account "
                    "and app ids are right)") if r.status_code in (401, 403, 404) else ""
            raise AccessError(f"Cloudflare said no (HTTP {r.status_code}{': ' + errs if errs else ''}){hint}")
        return data.get("result"), data.get("result_info") or {}

    def policies(self) -> list[dict]:
        out, page = [], 1
        while True:
            res, info = self.call("GET", f"/access/policies?per_page=100&page={page}")
            out += res or []
            if not res or page >= int(info.get("total_pages") or 1):
                return out
            page += 1


def policy_body(name: str, emails: list[str]) -> dict:
    return {"name": name, "decision": "allow", "include": [{"email": {"email": e}} for e in emails],
            "exclude": [], "require": []}


def sync_access(lists: dict[str, list[str]], s: AccessSettings, *, session: Any = None,
                timeout: float = 30) -> SyncResult:
    """Push the email lists ('reports', 'admin') to their apps' managed policies. Never raises."""
    if not s.connected:
        return SyncResult(connected=False, ok=True)
    res = SyncResult(connected=True)
    try:
        c = _Client(s, session, timeout)
        existing = {p.get("name"): p for p in c.policies()}
    except AccessError as e:
        return SyncResult(connected=True, ok=False, problems=[f"Couldn't update Cloudflare: {e}."])
    for key in ("reports", "admin"):
        app_id = s.apps.get(key)
        if not app_id:
            setting = "CF_ACCESS_REPORTS_APP_ID" if key == "reports" else "CF_ACCESS_ADMIN_APP_ID"
            res.problems.append(f"The {APP_WORDS[key]} isn't connected to Cloudflare ({setting} is empty): "
                                "add people there by hand.")
            continue
        emails = sorted(set(lists.get(key) or []))
        if not emails:
            res.problems.append(f"Nobody is allowed on the {APP_WORDS[key]}, so Cloudflare was left as it is there.")
            continue
        name = POLICY_NAMES[key]
        try:
            pol = existing.get(name)
            if pol:
                c.call("PUT", f"/access/policies/{pol['id']}", policy_body(name, emails))
                pid = pol["id"]
            else:
                created, _ = c.call("POST", "/access/policies", policy_body(name, emails))
                pid = created["id"]
            _attach(c, app_id, pid, name)
            res.done.append(f"Cloudflare updated: {len(emails)} {'person' if len(emails) == 1 else 'people'} "
                            f"allowed on the {APP_WORDS[key]}.")
        except AccessError as e:
            res.ok = False
            res.problems.append(f"Couldn't update Cloudflare for the {APP_WORDS[key]}: {e}.")
        except (KeyError, TypeError):
            res.ok = False
            res.problems.append(f"Couldn't update Cloudflare for the {APP_WORDS[key]}: an unexpected answer.")
    return res


def _attach(c: _Client, app_id: str, pid: str, name: str) -> None:
    """Put the managed policy first on the app, keeping its other policies (once; later syncs only update
    the policy)."""
    app, _ = c.call("GET", f"/access/apps/{app_id}")
    pols = app.get("policies") or []
    if any(p.get("id") == pid for p in pols):
        return
    body = {k: v for k, v in app.items() if k not in _READ_ONLY}
    body["policies"] = [{"id": pid, "precedence": 1}] + [
        {"id": p["id"], "precedence": i + 2} for i, p in enumerate(sorted(pols, key=lambda p: p.get("precedence") or 0))]
    try:
        c.call("PUT", f"/access/apps/{app_id}", body)
    except AccessError as e:
        raise AccessError(f"{e}. The policy “{name}” is saved: in Cloudflare, open the app → Policies → "
                          "“Select existing policies” and add it there by hand") from None
