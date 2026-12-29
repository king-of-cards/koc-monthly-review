"""The admin web app: `python -m koc_review serve [--host 127.0.0.1] [--port 8085]`.

For admins and reviewers (Cloudflare Access sign-in, admin/auth.py; roles from the users table,
admin/users.py). Managers keep using the published report website; this app never serves it. Its buttons
call the same code as the command line:

  🔄 Sync              delivery.run.run_monthly          (python -m koc_review run --month)
  ✅ Approve & publish  delivery.approve.preview_approval, then approve_month
                                                         (python -m koc_review approve --month --by)
  ↩ Reopen             delivery.history.reopen_month      (python -m koc_review run --reopen --by --reason)

Each runs as a background job, one at a time (shared with the command line's run lock); the job page
shows its progress every 2 seconds. Every form carries a CSRF token. The person recorded for a sync,
approval or reopen is the email from the sign-in.

  admin     everything, plus the Users page (add people, change roles, switch people off and on;
            Cloudflare Access is updated to match, admin/access.py)
  reviewer  sync and review drafts
  viewer    no admin page (the published reports only)
"""
from __future__ import annotations

import html
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from ..paths import OUTPUT_DIR, TEMPLATE_FILE
from . import users as U
from .access import NOT_CONNECTED, AccessSettings, access_settings, sync_access
from .auth import AdminSettings, AuthError, Certs, Csrf, identify
from .jobs import Busy, Job, Jobs

IST = timezone(timedelta(hours=5, minutes=30))
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
E = html.escape


class BadMonth(ValueError):
    pass


def _default_sync(*a, **k):
    from ..delivery.run import run_monthly
    return run_monthly(*a, **k)


def _default_approve(*a, **k):
    from ..delivery.approve import approve_month
    return approve_month(*a, **k)


def _default_preview(*a, **k):
    from ..delivery.approve import preview_approval
    return preview_approval(*a, **k)


def _default_reopen(*a, **k):
    from ..delivery.history import reopen_month
    return reopen_month(*a, **k)


@dataclass
class Runners:
    """What the buttons call (the CLI's own functions; tests may swap them)."""
    sync: Callable[..., Any] = _default_sync
    approve: Callable[..., Any] = _default_approve
    preview: Callable[..., Any] = _default_preview
    reopen: Callable[..., Any] = _default_reopen


def cli_functions() -> dict[str, Callable[..., Any]]:
    """The functions the CLI commands call, for checking the buttons call the same."""
    from ..delivery.approve import approve_month, preview_approval
    from ..delivery.history import reopen_month
    from ..delivery.run import run_monthly
    return {"sync": run_monthly, "approve": approve_month, "preview": preview_approval, "reopen": reopen_month}


# ---------- words ----------
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


def month_name(m: str) -> str:
    return f"{MONTHS[int(m[5:7]) - 1]} {m[:4]}"


def when(s: str | None) -> str:
    """An ISO time -> '3 Dec 2026, 09:15' in India time; '—' for none."""
    if not s:
        return "—"
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return s
    t = (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(IST)
    return f"{t.day} {t:%b %Y, %H:%M}"


def status_label(m: dict) -> str:
    if m["status"] == "approved":
        return "approved (forced)" if m.get("approval_note") else "approved"
    if m.get("reopened_at"):
        return "reopened"
    return "draft"


CSS = """
:root{--bg:#f3f4f7;--card:#fff;--line:#e4e7ec;--text:#0f1419;--text2:#535a67;--text3:#7d8491;--blue:#257de0;
  --good:#1a7f4b;--good-bg:#e3f4ea;--warn:#8a5a00;--warn-bg:#fcf0d9;--bad:#b42318;--bad-bg:#fde8e6}
*{box-sizing:border-box} body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,Arial,sans-serif;
  background:var(--bg);color:var(--text);font-size:15px;line-height:1.5}
.wrap{max-width:1180px;margin:0 auto;padding:22px 18px 40px}
header.top{background:linear-gradient(135deg,#0d1424,#1d2c52);color:#fff;border-radius:16px;padding:20px 22px;margin-bottom:16px;
  display:flex;justify-content:space-between;align-items:flex-end;gap:12px;flex-wrap:wrap}
header.top h1{margin:4px 0 0;font-size:24px} .kick{color:#ecc86a;font-size:12px;font-weight:700;letter-spacing:.12em;text-transform:uppercase}
header.top .who{color:#c7cedc;font-size:13px} header.top a{color:#fff}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px;margin-bottom:14px}
.card h2{margin:0 0 8px;font-size:18px}
table{width:100%;border-collapse:collapse;font-size:14px} th,td{text-align:left;padding:9px 8px;border-top:1px solid var(--line);vertical-align:top}
th{font-size:12.5px;color:var(--text2);font-weight:600;border-top:0}
.tag{display:inline-block;border-radius:999px;padding:1px 9px;font-size:12.5px;font-weight:600;white-space:nowrap}
.tag.approved{background:var(--good-bg);color:var(--good)} .tag.draft{background:var(--warn-bg);color:var(--warn)}
.tag.forced{background:var(--bad-bg);color:var(--bad)} .tag.reopened{background:#e8eefc;color:#2a4a9a}
.btn{display:inline-block;border:1px solid var(--line);border-radius:9px;padding:6px 12px;color:var(--text);text-decoration:none;
  font-weight:600;font-size:13.5px;background:var(--card);cursor:pointer;margin:2px 4px 2px 0;font-family:inherit}
.btn:hover{border-color:var(--blue)} .btn.main{background:var(--blue);border-color:var(--blue);color:#fff}
.btn.ok{background:var(--good);border-color:var(--good);color:#fff} .btn.warn{background:var(--bad);border-color:var(--bad);color:#fff}
.btn[disabled]{opacity:.45;cursor:not-allowed}
nav.links a{color:#fff;margin-left:12px;font-weight:600} select{font:inherit;border:1px solid var(--line);border-radius:8px;padding:5px 6px}
form.add{display:grid;grid-template-columns:1.2fr 1fr 170px auto;gap:8px;align-items:end} form.add label{font-size:12.5px;color:var(--text2)}
input[type=email]{font:inherit;border:1px solid var(--line);border-radius:8px;padding:6px 8px;width:100%}
.tag.off{background:#eceef2;color:var(--text3)} .tag.admin{background:#e8eefc;color:#2a4a9a} .tag.reviewer{background:var(--good-bg);color:var(--good)}
.tag.viewer{background:#f1ecfb;color:#5b3aa0} tr.off td{color:var(--text3)}
form.inline{display:inline} input[type=text],textarea{font:inherit;border:1px solid var(--line);border-radius:8px;padding:6px 8px;width:100%}
.muted{color:var(--text3);font-size:13px} .note{background:var(--warn-bg);border-radius:10px;padding:10px 12px;margin:10px 0}
.bad{background:var(--bad-bg);border-radius:10px;padding:10px 12px;margin:10px 0} .good{background:var(--good-bg);border-radius:10px;padding:10px 12px;margin:10px 0}
pre.log{background:#0f1419;color:#dfe5ee;border-radius:10px;padding:12px;max-height:440px;overflow:auto;font-size:12.5px;white-space:pre-wrap}
dl.sum{display:grid;grid-template-columns:max-content 1fr;gap:4px 16px;margin:6px 0 10px} dl.sum dt{color:var(--text2)} dl.sum dd{margin:0;font-weight:600}
details.reopen summary{cursor:pointer;display:inline-block} details.reopen form{margin-top:6px;max-width:340px}
"""


def page(title: str, body: str, user: str | None = None, role: str | None = None) -> str:
    links = '<a href="/">Months</a>' + ('<a href="/users">Users</a>' if U.can(role, "users") else "")
    who = (f'<div class="who"><nav class="links">{links}</nav><div style="margin-top:6px">Signed in as {E(user)}'
           f'{" (" + U.ROLE_WORDS[role] + ")" if role in U.ROLE_WORDS else ""} · <a href="/help">How this works</a></div></div>'
           if user else "")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow"><title>{E(title)} – KOC Monthly Review admin</title><style>{CSS}</style></head>
<body><div class="wrap"><header class="top"><div><div class="kick">King of Cards · Monthly review</div>
<h1><a href="/" style="text-decoration:none">Admin</a></h1></div>{who}</header>
{body}
</div></body></html>"""


# ---------- the app ----------
@dataclass
class AppState:
    env: dict
    out_dir: Path
    template: Path
    settings: AdminSettings
    certs: Certs | None
    csrf: Csrf
    jobs: Jobs
    runners: Runners
    access: AccessSettings = field(default_factory=AccessSettings)
    access_session: Any = None
    snap_cache: dict[int, dict | None] = field(default_factory=dict)
    roles: dict[str, tuple[str | None, float]] = field(default_factory=dict)   # email -> (role, when looked up)
    flash: dict[str, list[tuple[str, str]]] = field(default_factory=dict)       # email -> [(kind, text)]


ROLE_TTL = 10           # seconds a role is remembered between page visits (the progress poll, mostly)
NO_ACCESS = "You don't have access. Ask an admin to add you."
NEEDS = {"sync": "Only admins and reviewers can sync.", "review": "Only admins and reviewers can look at drafts.",
         "approve": "Only an admin can approve a month. Ask an admin.", "reopen": "Only an admin can reopen a month. Ask an admin.",
         "users": "Only an admin can add or change people."}


def create_app(env: dict | None = None, *, out_dir: Path = OUTPUT_DIR, template: Path = TEMPLATE_FILE,
               bind_host: str = "127.0.0.1", runners: Runners | None = None, certs: Certs | None = None,
               db_opener: Callable[[], Any] | None = None, access_session: Any = None):
    from ..settings import read_env
    from .auth import admin_settings
    env = read_env() if env is None else env
    s = admin_settings(env, bind_host)
    st = AppState(env=env, out_dir=out_dir, template=template, settings=s,
                  certs=certs or (Certs(s.team) if s.configured else None), csrf=Csrf(secrets.token_bytes(32)),
                  jobs=Jobs(out_dir / "run.lock", clean=_clean), runners=runners or Runners(),
                  access=access_settings(env), access_session=access_session)
    fallback_admins = set(s.admins) | ({s.dev_user.lower()} if s.dev_bypass else set())
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.admin = st

    def open_db():
        from ..delivery import db as dbmod
        return db_opener() if db_opener else dbmod.open_database(env, sqlite_path=out_dir / "history" / "koc_review.db")

    def role_for(email: str, visit: bool) -> str | None:
        """The person's role (None: no access). A page visit always reads the table and records the login;
        the progress poll may use a role read in the last few seconds."""
        e = email.lower()
        hit = st.roles.get(e)
        if hit and not visit and time.monotonic() - hit[1] < ROLE_TTL:
            return hit[0]
        db = open_db()
        try:
            role = U.role_of(e, db, fallback_admins)
            if visit and role and U.get_user(db, e):
                U.record_login(db, e)
        finally:
            db.close()
        st.roles[e] = (role, time.monotonic())
        return role

    def blocked(title: str, msg: str, status: int, extra: str = "") -> HTMLResponse:
        return HTMLResponse(page(title, f'<div class="card"><h2>{E(title)}</h2><p>{E(msg)}</p>{extra}</div>'),
                            status_code=status)

    @app.middleware("http")
    async def sign_in(request: Request, call_next):
        headers = {k.lower(): v for k, v in request.headers.items()}
        try:
            email = identify(headers, request.client.host if request.client else None, s, st.certs)
        except AuthError as e:
            resp = blocked("Sign-in needed", str(e), e.status)
        else:
            visit = request.method == "GET" and not request.url.path.startswith("/api/")
            try:
                role = role_for(email, visit)
            except Exception:  # noqa: BLE001 - the history database is down: say so, never let anyone in
                role, resp = None, blocked("Please try again", "Who can use this page can't be checked right now "
                                           "(the history database isn't answering). Try again in a minute.", 503)
            else:
                if role is None:
                    resp = blocked("No access", NO_ACCESS, 403)
                elif not U.can(role, "review"):
                    url = env.get("PUBLIC_BASE_URL", "")
                    link = f'<p><a class="btn" href="{E(url)}">Open the reports</a></p>' if url else ""
                    resp = blocked("No access to this page", "This page is for admins and reviewers. You can see "
                                   "the published reports on the report website.", 403, link)
                else:
                    request.state.user, request.state.role = email.lower(), role
                    resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Frame-Options"] = "SAMEORIGIN"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
        return resp

    async def form(request: Request) -> dict[str, str]:
        """The POSTed form, after the CSRF and same-site checks (AuthError 403 if they fail)."""
        origin = request.headers.get("origin")
        host = request.headers.get("x-forwarded-host") or request.headers.get("host")
        if origin and origin != "null" and urlparse(origin).netloc != host:
            raise AuthError("This form came from another website, so it was ignored.", 403)
        body = (await request.body()).decode("utf-8", "replace")
        f = {k: v[0] for k, v in parse_qs(body, keep_blank_values=True).items()}
        if not st.csrf.ok(request.state.user, f.get("csrf")):
            raise AuthError("This form is out of date. Go back, refresh the page and try again.", 403)
        return f

    def hidden(user: str) -> str:
        return f'<input type="hidden" name="csrf" value="{st.csrf.token(user)}">'

    def refused(msg: str, status: int = 400) -> HTMLResponse:
        return HTMLResponse(page("Not done", f'<div class="card"><h2>Not done</h2><p>{E(msg)}</p>'
                                 f'<p><a class="btn" href="/">Back to the months</a></p></div>'), status_code=status)

    def need(request: Request, permission: str) -> str:
        """The signed-in email, if their role allows `permission` (AuthError 403 otherwise)."""
        if not U.can(getattr(request.state, "role", None), permission):
            raise AuthError(NEEDS[permission], 403)
        return request.state.user

    def check_month(m: str) -> str:
        if not MONTH_RE.match(m or ""):
            raise BadMonth(m)
        return m

    @app.exception_handler(AuthError)
    async def _auth(request: Request, e: AuthError):
        return refused(str(e), e.status)

    @app.exception_handler(BadMonth)
    async def _bad(request: Request, e: BadMonth):
        return refused("That page doesn't exist.", 404)

    # ---------- home ----------
    @app.get("/", response_class=HTMLResponse)
    async def home(request: Request):
        user, role = request.state.user, request.state.role
        rows = month_rows(st, open_db)
        from ..powerbi.fetch import last_full_month
        latest = last_full_month()
        busy = st.jobs.busy()
        cur = st.jobs.current
        top = ""
        if cur is not None and cur.state == "running":
            top = (f'<div class="note">⏳ {E(cur.by)} is running a {E(KIND[cur.kind])} of {E(month_name(cur.month))}. '
                   f'<a href="/jobs/{cur.id}">See progress</a></div>')
        elif busy:
            top = f'<div class="note">⏳ {E(busy)}</div>'
        latest_row = next((r for r in rows if r["month"] == latest), None)
        latest_box = f"""<div class="card"><h2>Latest complete month: {E(month_name(latest))}</h2>
<p class="muted">Sync reads the numbers from Power BI and makes a draft. Nothing goes to management until {"you approve it" if U.can(role, "approve") else "an admin approves it"}.</p>
{sync_button(latest, user, busy, latest_row)}</div>"""
        body = "".join(month_row_html(r, user, role, busy, hidden(user)) for r in rows) or \
            '<tr><td colspan="9" class="muted">No months yet: sync the latest month above.</td></tr>'
        table = f"""<div class="card"><h2>All months</h2><table>
<tr><th>Month</th><th>Status</th><th>Last synced</th><th>Power BI last updated</th><th>Checked against Power BI</th>
<th>Needs re-check</th><th>Data to fix</th><th>Approved</th><th>What you can do</th></tr>{body}</table></div>"""
        return page("Months", top + latest_box + table, user, role)

    def sync_button(m: str, user: str, busy: str | None, row: dict | None) -> str:
        if row and row["status"] == "approved":
            return f'<span class="muted">{E(month_name(m))} is approved. Reopen it below to change it.</span>'
        dis = " disabled" if busy else ""
        return (f'<form class="inline" method="post" action="/months/{m}/sync">{hidden(user)}'
                f'<button class="btn main"{dis}>🔄 Sync {E(month_name(m))}</button></form>')

    def month_row_html(r: dict, user: str, role: str, busy: str | None, csrf_field: str) -> str:
        m, dis = r["month"], " disabled" if busy else ""
        cls = {"approved": "approved", "approved (forced)": "forced", "reopened": "reopened"}.get(r["label"], "draft")
        acts = []
        if r["status"] == "approved":
            if r.get("url"):
                acts.append(f'<a class="btn" href="{E(r["url"])}" target="_blank" rel="noopener">Open published report</a>')
            if U.can(role, "reopen"):
                acts.append(f"""<details class="reopen"><summary class="btn">↩ Reopen</summary>
<form method="post" action="/months/{m}/reopen">{csrf_field}<label class="muted">Why does it need to change?</label>
<input type="text" name="reason" required maxlength="300" placeholder="For example: store sales were corrected">
<button class="btn"{dis}>Reopen {E(month_name(m))}</button></form></details>""")
        else:
            acts.append(f'<form class="inline" method="post" action="/months/{m}/sync">{csrf_field}'
                        f'<button class="btn"{dis}>🔄 Sync</button></form>')
            if r.get("has_draft"):
                acts.append(f'<a class="btn" href="/months/{m}/draft" target="_blank">👁 Review draft</a>')
                if r.get("has_pdf"):
                    acts.append(f'<a class="btn" href="/months/{m}/draft.pdf" target="_blank">PDF</a>')
                if U.can(role, "approve"):
                    acts.append(f'<form class="inline" method="post" action="/months/{m}/check">{csrf_field}'
                                f'<button class="btn ok"{dis}>✅ Approve &amp; publish</button></form>')
        chk = f'{r["checked"][0]} of {r["checked"][1]}' if r.get("checked") else "—"
        appr = (f'{E(r["approved_by"])}<div class="muted">{E(when(r["approved_at"]))}</div>' if r["status"] == "approved"
                else (f'<span class="muted">reopened by {E(r.get("reopened_by") or "")}, {E(when(r.get("reopened_at")))}'
                      f'{": " + E(r["reopen_reason"]) if r.get("reopen_reason") else ""}</span>' if r.get("reopened_at") else "—"))
        return (f'<tr><td><b>{E(month_name(m))}</b></td><td><span class="tag {cls}">{E(r["label"])}</span></td>'
                f'<td>{E(when(r.get("synced_at")))}</td><td>{E(when(r.get("refreshed_at")))}</td><td>{E(chk)}</td>'
                f'<td>{r["recheck"] if r.get("recheck") is not None else "—"}</td>'
                f'<td>{r["data_to_fix"] if r.get("data_to_fix") is not None else "—"}</td><td>{appr}</td>'
                f'<td>{"".join(acts)}</td></tr>')

    # ---------- actions ----------
    def start(kind: str, m: str, user: str, work: Callable[[Job], Any]):
        try:
            job = st.jobs.start(kind, m, user, work)
        except Busy as e:
            return refused(str(e), 409)
        return RedirectResponse(f"/jobs/{job.id}", status_code=303)

    @app.post("/months/{m}/sync")
    async def sync(request: Request, m: str):
        m, f = check_month(m), await form(request)
        user = need(request, "sync")
        return start("sync", m, user, lambda job: st.runners.sync(
            m, by=user, env=env, out_dir=out_dir, template=template, progress=steps(job)))

    @app.post("/months/{m}/check")
    async def check(request: Request, m: str):
        m, f = check_month(m), await form(request)
        return start("check", m, need(request, "approve"), lambda job: st.runners.preview(
            m, env=env, out_dir=out_dir, say=steps(job)))

    @app.post("/months/{m}/approve")
    async def approve(request: Request, m: str):
        m, f = check_month(m), await form(request)
        user = need(request, "approve")
        force = f.get("force") == "yes"
        reason = (f.get("reason") or "").strip()
        if force and not reason:
            return refused("Please say why it should be approved anyway.")
        return start("approve", m, user, lambda job: st.runners.approve(
            m, user, yes=True, force=force, reason=reason or None, env=env, out_dir=out_dir, template=template,
            say=steps(job)))

    @app.post("/months/{m}/reopen")
    async def reopen(request: Request, m: str):
        m, f = check_month(m), await form(request)
        user = need(request, "reopen")
        reason = (f.get("reason") or "").strip()
        if not reason:
            return refused("Please say why the month needs to change.")

        def work(job: Job):
            from ..delivery.run import Lock
            db = open_db()
            try:
                with Lock(out_dir / "run.lock"):
                    r = st.runners.reopen(m, user, db, reason=reason)
                job.add(f"{month_name(m)} is back to draft. Sync it, review it and approve it again.")
                return r
            finally:
                db.close()
        return start("reopen", m, user, work)

    # ---------- jobs ----------
    @app.get("/jobs/{jid}", response_class=HTMLResponse)
    async def job_page(request: Request, jid: int):
        job = st.jobs.jobs.get(jid)
        if job is None:
            return refused("That job is no longer here (the app was restarted).", 404)
        user, role = request.state.user, request.state.role
        running = job.state == "running"
        head = (f'<h2>{E(TITLE[job.kind].format(m=month_name(job.month)))}</h2>'
                f'<p class="muted">Started by {E(job.by)} at {E(when(job.started))}.</p>')
        result = "" if running else job_result_html(job, user, hidden(user), role)
        log = (f'<details{" open" if running or job.kind == "sync" else ""}><summary>What happened, step by step</summary>'
               f'<pre class="log" id="log">{E(chr(10).join(job.lines))}</pre>'
               f'<p class="muted">The full technical log is kept on the server.</p></details>')
        status = '<p id="status">⏳ Working… this page updates every 2 seconds.</p>' if running else ""
        script = "" if not running else f"""<script>
let next = {len(job.lines)};
async function poll() {{
  try {{
    const r = await fetch('/api/jobs/{job.id}?since=' + next, {{cache: 'no-store'}});
    const j = await r.json();
    const box = document.getElementById('log');
    if (j.lines.length) {{ box.textContent += (box.textContent ? '\\n' : '') + j.lines.join('\\n'); box.scrollTop = box.scrollHeight; }}
    next = j.next;
    if (j.state !== 'running') {{ location.reload(); return; }}
  }} catch (e) {{}}
  setTimeout(poll, 2000);
}}
setTimeout(poll, 2000);
</script>"""
        return page(KIND[job.kind].capitalize(), f'<div class="card">{head}{status}{result}{log}'
                    f'<p><a class="btn" href="/">Back to the months</a></p></div>{script}', user, role)

    @app.get("/api/jobs/{jid}")
    async def job_json(jid: int, since: int = 0):
        job = st.jobs.jobs.get(jid)
        if job is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        return JSONResponse(job.view(max(0, since)))

    # ---------- the draft ----------
    @app.get("/months/{m}/draft", response_class=HTMLResponse)
    async def draft(request: Request, m: str):
        m = check_month(m)
        need(request, "review")
        path = render_draft(st, m, open_db)
        if path is None:
            return refused(f"There is no draft of {month_name(m)} to review. Sync it first.", 404)
        return HTMLResponse(path.read_text(encoding="utf-8"))

    @app.get("/months/{m}/draft.pdf")
    async def draft_pdf(request: Request, m: str):
        m = check_month(m)
        need(request, "review")
        pdf = out_dir / "reports" / f"{m}-draft.pdf"
        if not pdf.exists():
            return refused(f"There is no draft PDF of {month_name(m)}. Sync it first.", 404)
        return FileResponse(pdf, media_type="application/pdf", filename=f"{m}-draft.pdf")

    @app.get("/help", response_class=HTMLResponse)
    async def help_page(request: Request):
        return page("How this works", HELP, request.state.user, request.state.role)

    # ---------- users (admins only) ----------
    def say(user: str, kind: str, text: str) -> None:
        st.flash.setdefault(user, []).append((kind, text))

    def push_access(user: str, db) -> None:
        """Bring Cloudflare Access in step after a change; the page says how it went."""
        r = sync_access(U.access_lists(db), st.access, session=st.access_session)
        for line in r.done:                             # (not connected: the page's own note says so)
            say(user, "good", line)
        for line in r.problems:
            say(user, "bad", line)

    def change(request: Request, f: dict, what: Callable[[Any, str], str]) -> RedirectResponse:
        user = need(request, "users")
        db = open_db()
        try:
            try:
                say(user, "good", what(db, user))
            except U.UserError as e:
                say(user, "bad", str(e))
            else:
                push_access(user, db)
        finally:
            db.close()
        st.roles.clear()                                # take effect on everyone's next click
        return RedirectResponse("/users", status_code=303)

    @app.get("/users", response_class=HTMLResponse)
    async def users_page(request: Request):
        user = need(request, "users")
        db = open_db()
        try:
            people, log, empty = U.list_users(db), U.audit_rows(db)[-15:][::-1], not U.has_users(db)
        finally:
            db.close()
        msgs = "".join(f'<div class="{k}">{E(t)}</div>' for k, t in st.flash.pop(user, []))
        return page("Users", msgs + users_html(people, log, empty, user, hidden(user), st.access.connected),
                    user, request.state.role)

    @app.post("/users/add")
    async def users_add(request: Request):
        f = await form(request)

        def add(db, by):
            u = U.add_user(db, f.get("email"), f.get("name"), f.get("role"), by)
            return f"Added {u['name']} ({u['email']}) as {U.ROLE_WORDS[u['role']]}."
        return change(request, f, add)

    @app.post("/users/role")
    async def users_role(request: Request):
        f = await form(request)

        def role(db, by):
            u = U.set_role(db, f.get("email", ""), f.get("role"), by)
            return f"{u['name']} is now {U.ROLE_WORDS[u['role']]}."
        return change(request, f, role)

    @app.post("/users/active")
    async def users_active(request: Request):
        f = await form(request)

        def active(db, by):
            u = U.set_active(db, f.get("email", ""), f.get("active") == "yes", by)
            return f"{u['name']} is {'back on' if u['active'] else 'switched off: they can no longer sign in'}."
        return change(request, f, active)

    @app.post("/users/sync-access")
    async def users_sync(request: Request):
        await form(request)
        user = need(request, "users")
        db = open_db()
        try:
            push_access(user, db)
        finally:
            db.close()
        return RedirectResponse("/users", status_code=303)

    return app


KIND = {"sync": "sync", "check": "check before approving", "approve": "approval", "reopen": "reopen"}
TITLE = {"sync": "Sync of {m}", "check": "Before approving {m}", "approve": "Approving {m}", "reopen": "Reopening {m}"}


# ---------- the steps shown on the page ----------
# The run's own log is technical (file paths, the database server, a line per cross-check, the AI's retries).
# The page shows the main steps in plain words, plus anything that went wrong; the full log stays on the
# server (output/logs).
_PATH = re.compile(r"(?:[A-Za-z]:\\|/(?:home|tmp|var|opt|usr|Users)/)\S*")
_HOST = re.compile(r"\s*\bin (?:MySQL|SQLite)\b.*$|\S+@[\w.-]+:\d+/\S*")
_KEEP = ("Data to fix:", "Overall, compared with", "Approved:", "Published:", "Management email:", "Email skipped",
         "Sync again first", "The month stays approved", "Nothing to approve", "already approved", "⚠")
_PROBLEM = re.compile(r"^\s*!|\b(failed|error|expired|could not|couldn't|can't|refused|not found|timed out)\b", re.I)


def _clean(t: str) -> str:
    return re.sub(r"\s{2,}", " ", _HOST.sub("", _PATH.sub("(saved on the server)", t))).strip(" !")


def friendly(line: str, seen: set) -> str | None:
    """One log line as a plain step for the page, or None to leave it out."""
    t = str(line).strip()
    if not t:
        return None

    def once(key: str, text: str) -> str | None:
        if key in seen:
            return None
        seen.add(key)
        return text
    if t.startswith("Cross-check ") and not _PROBLEM.search(t.split("->")[-1]):
        return once("cross", "Checking our numbers against Power BI's own figures…")
    if t.startswith("AI feedback") and not _PROBLEM.search(t):
        return once("ai", "Writing the feedback…")
    if m := re.match(r"KOC Monthly Review run for (\d{4}-\d{2})", t):
        return f"Started: reading {month_name(m[1])} from Power BI (this takes a few minutes)…"
    if m := re.match(r"Fetched (\d+) months .* from (\d+) reports", t):
        return f"Read {m[1]} months of numbers from {m[2]} Power BI reports"
    if m := re.match(r"(\d+) of (\d+) numbers match Power BI", t):
        return f"{m[1]} of {m[2]} numbers match Power BI"
    if m := re.match(r"Latest Power BI refresh known: (\S+)", t):
        return f"Power BI was last updated {when(m[1])}"
    if t.startswith("Feedback written by"):
        return f"Feedback written by {feedback_by(t.removeprefix('Feedback written by'))}"
    if m := re.match(r"History: run (\d+) saved as the \S+ DRAFT", t):
        return f"Saved as draft number {m[1]}"
    if t.startswith("Draft PDF"):
        return "Made the draft PDF"
    if m := re.match(r"Finished: (\w+)", t):
        return {"ok": "Finished", "partial": "Finished, with some problems (listed above)"}.get(m[1], "Stopped: it failed")
    if t.startswith("Note for Data housekeeping: "):
        return "Data to fix: " + _clean(t.removeprefix("Note for Data housekeeping: "))
    if t.startswith(("Cross-check ", "Check ")):                 # a cross-check that disagrees
        return None
    if t.startswith(_KEEP) or _PROBLEM.search(t):
        return _clean(t) or None
    return None


def steps(job: Job) -> Callable[[str], None]:
    seen: set = set()

    def say(line: str) -> None:
        for part in str(line).splitlines():
            f = friendly(part, seen)
            if f:
                job.add(f)
    return say

HELP = """<div class="card"><h2>How this works</h2><ol>
<li><b>Sync</b> reads the month's numbers from Power BI and makes a <b>draft</b>. You can sync as often as you like, for
example after a team fixes its data. The daily sync also runs by itself from the 3rd to the 10th of each month.</li>
<li><b>Review draft</b> opens the draft report, with a "DRAFT – not approved" banner, and its PDF. Check the numbers,
the "Needs re-check" list and "Data to fix".</li>
<li><b>Approve &amp; publish</b> shows a short summary first. If Power BI changed since the sync, it lists what changed:
sync again, or approve anyway and say why. Approving publishes the report for management and emails it.</li>
<li><b>Reopen</b> an approved month if it needs to change. Say why; then sync, review and approve it again.</li>
<li><b>Users</b> (admins only): add people as Admin, Reviewer or Viewer, change their role or switch them off.
Reviewers can sync and look at drafts; only admins approve and reopen. Viewers see the published reports only.</li>
</ol><p class="muted">Only one sync or approval runs at a time. Your name is recorded on every sync, approval and reopen.</p></div>"""


# ---------- rows and pages ----------
def month_rows(st: AppState, open_db) -> list[dict]:
    from ..delivery import history
    from ..delivery.approve import summary
    db = open_db()
    try:
        out = []
        for m in history.list_months(db):
            rid = m["approved_run_id"] if m["status"] == "approved" else m["run_id"]
            run = history.run_row(rid, db) if rid else None
            if rid not in st.snap_cache:                      # a run's saved report never changes
                st.snap_cache[rid] = history.snapshot_of(rid, db) if rid else None
            snap = st.snap_cache[rid]
            s = summary(m["month"], run, m, snap) if run and snap else {}
            out.append({**m, "label": status_label(m), "refreshed_at": (run or {}).get("refreshed_at"),
                        "checked": s.get("checked"), "recheck": len(s["recheck"]) if s else None,
                        "data_to_fix": s.get("data_to_fix"),
                        "has_draft": bool(run and run.get("approval") == "draft" and snap),
                        "has_pdf": (st.out_dir / "reports" / f"{m['month']}-draft.pdf").exists()})
        return out
    finally:
        db.close()


def render_draft(st: AppState, m: str, open_db) -> Path | None:
    """The month's current draft as a page with its DRAFT banner (output/admin/<month>-draft.html)."""
    from ..delivery import history
    from ..render.dashboard import render_dashboard
    db = open_db()
    try:
        state = history.month_state(m, db)
        if not state or state["status"] != "draft" or not state.get("run_id"):
            return None
        run = history.run_row(state["run_id"], db)
        snap = history.snapshot_of(state["run_id"], db)
        if not run or not snap or run.get("approval") != "draft":
            return None
        data = snap["data"]
        stored = history.stored_feedback(data.get("month_keys") or [], skip=m, db=db)
    finally:
        db.close()
    synced = run.get("finished_at") or run.get("started_at") or ""
    try:
        synced = datetime.fromisoformat(synced.replace("Z", "+00:00")).astimezone(IST).isoformat(timespec="minutes")
    except ValueError:
        pass
    return render_dashboard({**data, "feedback_by_month": stored, "draft": {"run_id": run["id"], "synced_at": synced}},
                            st.out_dir / "admin" / f"{m}-draft.html", st.template)


def feedback_by(src: str | None) -> str:
    """'gemini (gemini-3.5-flash-lite)' -> 'AI (Gemini)'; 'the built-in rules (AI not used, ...)' -> plain words."""
    t = (src or "").strip().lower()
    if not t or t == "—":
        return "—"
    if t.startswith(("the built-in rules", "rules")):
        return "the built-in rules" + (" (the AI's answer wasn't used)" if "ai not used" in t else "")
    name = re.split(r"[ ,(]", t, maxsplit=1)[0]
    return f"AI ({ {'anthropic': 'Claude', 'claude': 'Claude', 'gemini': 'Gemini'}.get(name, name.capitalize()) })"


def summary_html(s: dict) -> str:
    rech = "".join(f"<li>{E(x)}</li>" for x in s["recheck"])
    return f"""<dl class="sum"><dt>Month</dt><dd>{E(s['label'])}</dd>
<dt>Draft</dt><dd>number {s['run_id']}{' (some reports had problems)' if s['status'] == 'partial' else ''}</dd>
<dt>Synced</dt><dd>{E(when(s['synced_at']))}</dd>
<dt>Checked against Power BI</dt><dd>{s['checked'][0]} of {s['checked'][1]} numbers</dd>
<dt>Needs re-check</dt><dd>{len(s['recheck']) or 'none'}</dd>
<dt>Data to fix</dt><dd>{s['data_to_fix']} item{'s' if s['data_to_fix'] != 1 else ''}</dd>
<dt>Feedback written by</dt><dd>{E(feedback_by(s['feedback_by']))}</dd></dl>
{f'<div class="note"><b>Needs re-check</b><ul>{rech}</ul></div>' if rech else ''}
{''.join(f'<div class="bad">{E(e)}</div>' for e in s.get('errors') or [])}"""


def job_result_html(job: Job, user: str, csrf_field: str, role: str | None = "admin") -> str:
    m = job.month
    r = job.result
    if job.state == "failed":
        return f'<div class="bad">Something went wrong: {E(job.error or "")}</div>'
    if job.kind == "sync":
        if not getattr(r, "snapshot", None):
            return ('<div class="bad"><b>The sync did not finish.</b>'
                    + "".join(f"<div>{E(p)}</div>" for p in r.problems) + "</div>")
        probs = "".join(f"<li>{E(p)}</li>" for p in r.problems)
        return (f'<div class="good"><b>The draft of {E(month_name(m))} is ready.</b> Nothing has gone to management.</div>'
                + (f'<div class="note"><b>Some numbers could not be read:</b><ul>{probs}</ul></div>' if probs else "")
                + f'<p><a class="btn" href="/months/{m}/draft" target="_blank">👁 Review draft</a>'
                + (f'<a class="btn" href="/months/{m}/draft.pdf" target="_blank">PDF</a>' if r.pdf else "")
                + (f'<form class="inline" method="post" action="/months/{m}/check">{csrf_field}'
                   f'<button class="btn ok">✅ Approve &amp; publish</button></form>' if U.can(role, "approve")
                   else '<span class="muted"> An admin approves it.</span>') + '</p>')
    if job.kind == "check":
        if r.message:
            st = r.state or {}
            msg = (f"{month_name(m)} is already approved." if st.get("status") == "approved"
                   else f"There is no draft of {month_name(m)} to approve yet. Sync it first.")
            return f'<div class="note">{E(msg)}</div>'
        out = summary_html(r.summary)
        if r.changed:
            items = "".join(f"<li>{E(c)}</li>" for c in r.changed)
            return out + f"""<div class="bad"><b>Power BI changed since this draft was made.</b> These numbers are different now:
<ul>{items}</ul>Sync again to get the new numbers, or approve this draft anyway and say why.</div>
<p><form class="inline" method="post" action="/months/{m}/sync">{csrf_field}<button class="btn main">🔄 Sync again</button></form></p>
<form method="post" action="/months/{m}/approve" style="max-width:520px">{csrf_field}<input type="hidden" name="force" value="yes">
<label class="muted">Why approve it anyway?</label><textarea name="reason" rows="2" required maxlength="500"></textarea>
<p><button class="btn warn">Approve anyway and publish</button></p></form>"""
        return out + f"""<p>Approving publishes this report for management and emails it. It is then locked.</p>
<form method="post" action="/months/{m}/approve">{csrf_field}<button class="btn ok">✅ Approve and publish {E(month_name(m))}</button>
<a class="btn" href="/months/{m}/draft" target="_blank">👁 Review draft first</a></form>"""
    if job.kind == "approve":
        if r.code == 2:
            if r.changed:
                items = "".join(f"<li>{E(c)}</li>" for c in r.changed)
                return (f'<div class="bad"><b>Not approved: Power BI changed since the draft.</b><ul>{items}</ul></div>'
                        f'<form class="inline" method="post" action="/months/{m}/check">{csrf_field}'
                        f'<button class="btn">Check again</button></form>')
            return f'<div class="bad"><b>Not approved.</b> {E(r.message.splitlines()[0])}</div>'
        probs = "".join(f"<li>{E(p)}</li>" for p in r.problems)
        link = (f' It is published at <a href="{E(r.url)}" target="_blank" rel="noopener">{E(r.url)}</a>.' if r.url
                else " It was not uploaded to the report website (publishing is switched off on this computer).")
        return (f'<div class="good"><b>{E(month_name(m))} is approved and locked.</b>{link}</div>'
                + (f'<div class="note"><b>Some steps need a look:</b><ul>{probs}</ul></div>' if probs else ""))
    if job.kind == "reopen":
        return f'<div class="good"><b>{E(month_name(m))} is reopened.</b> Sync it, review it and approve it again.</div>'
    return ""



def users_html(people: list[dict], log: list[dict], empty: bool, me: str, csrf_field: str, connected: bool) -> str:
    def role_select(current: str) -> str:
        return "".join(f'<option value="{r}"{" selected" if r == current else ""}>{U.ROLE_WORDS[r]}</option>'
                       for r in U.ROLE_WORDS)
    rows = []
    for u in people:
        you = " (you)" if u["email"] == me else ""
        state = '<span class="tag">active</span>' if u["active"] else '<span class="tag off">switched off</span>'
        flip = (f'<form class="inline" method="post" action="/users/active">{csrf_field}<input type="hidden" name="email" '
                f'value="{E(u["email"])}"><input type="hidden" name="active" value="{"no" if u["active"] else "yes"}">'
                f'<button class="btn">{"Switch off" if u["active"] else "Switch back on"}</button></form>')
        change = (f'<form class="inline" method="post" action="/users/role">{csrf_field}<input type="hidden" name="email" '
                  f'value="{E(u["email"])}"><select name="role" aria-label="Role of {E(u["email"])}">{role_select(u["role"])}</select> '
                  f'<button class="btn">Change</button></form>')
        rows.append(f'<tr class="{"" if u["active"] else "off"}"><td><b>{E(u["name"] or "")}</b>{E(you)}</td><td>{E(u["email"])}</td>'
                    f'<td><span class="tag {E(u["role"])}">{E(U.ROLE_WORDS.get(u["role"], u["role"]))}</span></td><td>{state}</td>'
                    f'<td>{E(when(u.get("last_login_at")))}</td><td>{change} {flip}</td></tr>')
    table = "".join(rows) or '<tr><td colspan="6" class="muted">Nobody yet.</td></tr>'
    first = ('<div class="note">Nobody is on the list yet, so the people in ADMIN_EMAILS count as admins for now. '
             'Add yourself as an Admin first: once anyone is on the list, only the list decides.</div>' if empty else "")
    cf = ('<p class="muted">Cloudflare Access is updated by itself whenever you add or change someone. '
          f'<form class="inline" method="post" action="/users/sync-access">{csrf_field}'
          '<button class="btn">Send the whole list to Cloudflare now</button></form></p>' if connected
          else f'<div class="note">{E(NOT_CONNECTED)}</div>')
    roles = "".join(f"<li><b>{U.ROLE_WORDS[r]}</b>: {E(U.ROLE_HELP[r])}</li>" for r in U.ROLES)
    hist = "".join(f'<tr><td>{E(when(a["at"]))}</td><td>{E(a["by_email"] or "")}</td><td>{E(a["action"])}</td>'
                   f'<td>{E(a["user_email"])}</td><td class="muted">{E(a.get("detail") or "")}</td></tr>' for a in log)
    return f"""<div class="card"><h2>Users</h2>{first}{cf}
<table><tr><th>Name</th><th>Email</th><th>Role</th><th>Status</th><th>Last signed in</th><th>Change</th></tr>{table}</table></div>
<div class="card"><h2>Add someone</h2>
<form class="add" method="post" action="/users/add">{csrf_field}
<div><label for="email">Email</label><input type="email" id="email" name="email" required maxlength="254" placeholder="name@kingofcards.in"></div>
<div><label for="name">Name</label><input type="text" id="name" name="name" required maxlength="120"></div>
<div><label for="role">Role</label><select id="role" name="role">{role_select("reviewer")}</select></div>
<div><button class="btn main">Add</button></div></form>
<ul class="muted">{roles}</ul>
<p class="muted">People sign in with a one-time code sent to their email: there are no passwords. Switching someone off
keeps their history; nobody is ever deleted.</p></div>
{f'<div class="card"><h2>Recent changes</h2><table><tr><th>When</th><th>By</th><th>What</th><th>Who</th><th></th></tr>{hist}</table></div>' if hist else ''}"""
