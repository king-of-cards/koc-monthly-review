"""Monthly emails over SMTP (settings in .env).

  management email  to MAIL_TO: Better / Steady / Worse counts (each KPI vs its own usual level) overall
                    and per department with a one-line verdict, top priorities, wins, every KPI
                    (this month, previous month, usual level, trend), the action plan, data
                    housekeeping, any report that failed; the dashboard HTML attached.
  failure email     to ADMIN_EMAIL: the run failed, a report failed, or the Power BI login expired
                    (with the exact fix).

dry_run=True writes the message to output/email/<YYYY-MM>.eml (or <YYYY-MM>-failure.eml) instead of
sending it. .env keys: SMTP_HOST, SMTP_PORT (587 STARTTLS, 465 SSL), SMTP_USER, SMTP_PASSWORD,
MAIL_FROM, MAIL_TO (comma-separated), ADMIN_EMAIL.
"""
from __future__ import annotations

import html
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

from ..analysis.period import STATE_LABELS, summary_text, trust_text
from ..powerbi.fetch import fmt_value
from ..paths import OUTPUT_DIR
from ..settings import read_env

EMAIL_DIR = OUTPUT_DIR / "email"          # git-ignored (backend/output/*)
LOGIN_FIX = "run python -m koc_review login on the server"


@dataclass
class MailSettings:
    host: str = ""
    port: int = 587
    user: str = ""
    password: str = ""
    sender: str = ""
    to: list[str] = field(default_factory=list)
    admin: str = ""

    def missing(self, admin: bool = False) -> list[str]:
        need = {"SMTP_HOST": self.host, "MAIL_FROM": self.sender}
        need.update({"ADMIN_EMAIL": self.admin} if admin else {"MAIL_TO": ",".join(self.to)})
        return [k for k, v in need.items() if not v]


def load_mail_settings(env: dict | None = None) -> MailSettings:
    env = read_env() if env is None else env
    try:
        port = int(env.get("SMTP_PORT") or 587)
    except ValueError:
        port = 587
    return MailSettings(
        host=env.get("SMTP_HOST", ""), port=port, user=env.get("SMTP_USER", ""),
        password=env.get("SMTP_PASSWORD", ""), sender=env.get("MAIL_FROM", ""),
        to=[a.strip() for a in (env.get("MAIL_TO") or "").split(",") if a.strip()],
        admin=env.get("ADMIN_EMAIL", "").strip())


# ---------- management email ----------
def subject(month_label: str, summary: dict | None, pilot: bool = False) -> str:
    """'KOC Monthly Review – November 2026 – Better 14 · Steady 10 · Worse 14'."""
    tail = summary_text(summary) if summary and summary.get("judged") else "not enough history yet"
    return f"KOC Monthly Review{' (pilot)' if pilot else ''} – {month_label} – {tail}"


PILOT_LABEL = "Pilot – numbers being verified"
MOM_COLOUR = {"improving": "#1a7f4b", "worsening": "#c0392b"}
TREND_COLOUR = {"better": "#1a7f4b", "steady": "#535a67", "worse": "#c0392b", "up": "#8a909c", "down": "#8a909c"}
HOW_TO_READ = ("Usual level = the average of the 3 months before. Better / Worse = clearly above or below "
               "the usual level, the good / bad way (Steady = within ±5%, ±25% for small numbers). "
               "Up / Down (grey) = KPIs that are neither good nor bad. ▲ / ▼ = moved the better / worse way "
               "that many months in a row.")


def momentum_text(m: dict | None) -> str:
    """'▲ 3 months' / '▼ 2 months' ('' without momentum)."""
    if not m:
        return ""
    return f"{'▲' if m['dir'] == 'improving' else '▼'} {m['months']} months"


def momentum_counts(m: dict | None) -> str:
    """'2 ▲ · 1 ▼' ('' when no KPI has momentum)."""
    m = m or {}
    parts = [f"{m[k]} {s}" for k, s in (("improving", "▲"), ("worsening", "▼")) if m.get(k)]
    return " · ".join(parts)


def kpi_rows(dept: dict, rd: dict) -> list[tuple[dict, dict]]:
    """The department's visible KPIs with their results, key KPIs (priority: true) first."""
    pairs = [(k, r) for k, r in zip(dept["kpis"], rd["kpis"]) if not k.get("hidden")]
    return sorted(pairs, key=lambda kr: not kr[0].get("priority"))


def _val(k: dict, v: float | None) -> str:
    return "—" if v is None else fmt_value(v, k["format"])


def _pct(p: float | None) -> str:
    return "" if p is None else f"{p:+.1f}%".replace("-", "−")


def _e(x: object) -> str:
    return html.escape(str(x))


def _verdict_colour(sm: dict) -> str:
    if not sm["judged"] or sm["few"]:
        return "#8a909c"
    if sm["worse"] > sm["better"]:
        return "#c0392b"
    if sm["better"] > sm["worse"]:
        return "#1a7f4b"
    return "#b26a00"


def _usual_text(k: dict, r: dict) -> str:
    if r.get("usual") is None:
        return "—"
    return f"{_val(k, r['usual'])} ({_pct(r.get('vs_usual'))})"


def _last_text(k: dict, r: dict) -> str:
    if r.get("base") is None:
        return "—"
    return f"{_val(k, r['base'])} ({_pct(r.get('delta_pct'))})" if r.get("delta_pct") is not None else _val(k, r["base"])


def management_html(data: dict, res: dict, fb: dict, problems: list[str]) -> str:
    b = res["to"]
    month = data["months_full"][b]
    rng = res.get("compare_range")
    cmp_label = data["months_full"][rng[0]] if rng and rng[0] == rng[1] and 0 <= rng[0] < len(data["months_full"]) \
        else "Previous"
    sm = res["summary"]
    td = 'style="padding:6px 10px;border-bottom:1px solid #e6e8ec;vertical-align:top"'
    tdm = 'style="padding:6px 10px;border-bottom:1px solid #e6e8ec;vertical-align:top;color:#535a67"'
    few_tag = ' <span style="font-size:11px;border:1px dashed #8a909c;color:#8a909c;padding:0 4px">Few KPIs</span>'
    th = 'style="padding:6px 10px;border-bottom:2px solid #1d2c52;text-align:left;font-size:12px;color:#535a67"'

    rows = []
    for d, rd in zip(data["depts"], res["depts"]):
        s = rd["summary"]
        extra = f"<br><span style=\"font-size:11px;color:#8a909c\">Trust: {_e(trust_text(rd['trust']))}</span>" \
            if rd.get("trust") else ""
        mc = momentum_counts(rd.get("momentum"))
        extra += f"<br><span style=\"font-size:11px\">{_e(mc)}</span>" if mc else ""
        rows.append(
            f"<tr><td {td}><b>{_e(d['name'])}</b></td>"
            f"<td {td}><span style=\"color:#1a7f4b\">Better {s['better']}</span> · Steady {s['steady']} · "
            f"<span style=\"color:#c0392b\">Worse {s['worse']}</span>{few_tag if s['few'] else ''}</td>"
            f"<td {td}><span style=\"color:{_verdict_colour(s)}\">{_e(s['verdict'])}</span>{extra}</td></tr>")

    key_tag = (' <span style="font-size:10px;background:#f2c94c;color:#0f1419;padding:0 4px;'
               'border-radius:3px">Key</span>')
    kpi_html = []
    for d, rd in zip(data["depts"], res["depts"]):
        body = []
        for k, r in kpi_rows(d, rd):
            m = r.get("momentum")
            mom = (f" <span style=\"color:{MOM_COLOUR[m['dir']]};font-size:11px\">{_e(momentum_text(m))}</span>"
                   if m else "")
            word = STATE_LABELS.get(r["state"], r["state"])
            colour = TREND_COLOUR.get(r["state"], "#8a909c")
            body.append(f"<tr><td {td}>{_e(k['name'])}{key_tag if k.get('priority') else ''}</td>"
                        f"<td {td}>{_e(_val(k, r['value']))}{mom}</td>"
                        f"<td {tdm}>{_e(_last_text(k, r))}</td><td {tdm}>{_e(_usual_text(k, r))}</td>"
                        f"<td {td}><span style=\"color:{colour}\">{_e(word)}</span></td></tr>")
        if body:
            kpi_html.append(f"<h4 style=\"margin:12px 0 4px\">{_e(d['name'])}</h4>"
                            "<table style=\"border-collapse:collapse;font-size:13px;width:100%\">"
                            f"<tr><th {th}>KPI</th><th {th}>This month</th><th {th}>{_e(cmp_label)}</th>"
                            f"<th {th}>Usual level</th><th {th}>Trend</th></tr>"
                            + "".join(body) + "</table>")
    pilot = (f'<p style="margin:0 0 6px"><span style="font-size:11px;border:1px solid #b26a00;color:#b26a00;'
             f'padding:1px 6px;border-radius:3px">{_e(PILOT_LABEL)}</span></p>' if data.get("pilot") else "")

    groups = fb.get("priority_groups")
    if groups:
        prio = "".join(f"<h4 style=\"margin:10px 0 2px\">{_e(g['title'])}</h4><ol style=\"margin-top:0\">"
                       + "".join(f"<li>{_e(p)}</li>" for p in g["items"]) + "</ol>" for g in groups)
    else:
        prio = "<ol>" + ("".join(f"<li>{_e(p)}</li>" for p in fb.get("top_priorities") or [])
                         or "<li>None.</li>") + "</ol>"
    if groups == []:
        prio = "<p>None: no KPI is worse than its usual level.</p>"
    wins = fb.get("wins") or []
    wins_html = ("<ul>" + "".join(f"<li>{_e(w)}</li>" for w in wins) + "</ul>") if wins else \
        "<p>None: no KPI is better than its usual level.</p>"
    hk = fb.get("housekeeping") or []
    housekeeping = "".join(
        f"<h4 style=\"margin:10px 0 2px;font-size:13px\">{_e(g['title'])} ({g['count']})"
        f" <span style=\"font-weight:400;color:#8a909c\">· {_e(g['owner'])}</span></h4>"
        "<ul style=\"font-size:13px;color:#535a67;margin-top:2px\">"
        + "".join(f"<li>{_e(h)}</li>" for h in g["items"]) + "</ul>"
        for g in hk if g.get("count")) if hk else "<p style=\"font-size:13px;color:#535a67\">Nothing to tidy up.</p>"
    plan = "".join(
        f"<tr><td {td}>{n}</td><td {td}><b>{_e(a['priority'])}</b></td><td {td}>{_e(a['department'])}</td>"
        f"<td {td}>{_e(a['action'])}</td><td {td}>{_e(a['owner'])}</td></tr>"
        for n, a in enumerate(fb.get("action_plan") or [], 1)) \
        or f"<tr><td {td} colspan=\"5\">No actions.</td></tr>"

    few = [d["name"] for d, rd in zip(data["depts"], res["depts"]) if rd["summary"]["few"]]
    notes = []
    if few:
        notes.append("Judged on fewer than 3 KPIs: " + ", ".join(few) + ".")
    if fb.get("fallback_reason"):
        notes.append(f"AI feedback was not used ({fb['fallback_reason']}); the rule-based feedback is shown.")
    prob = ""
    if problems:
        prob = ("<h3 style=\"color:#c0392b;margin:22px 0 6px\">Reports that failed this month</h3><ul>"
                + "".join(f"<li>{_e(p)}</li>" for p in problems) + "</ul>")

    return f"""<!DOCTYPE html><html><body style="font-family:Segoe UI,Arial,sans-serif;color:#0f1419;max-width:860px">
{pilot}<p style="font-size:12px;color:#535a67;margin:0">KOC MONTHLY PERFORMANCE REVIEW · {_e(month).upper()}</p>
<h2 style="margin:6px 0 4px"><span style="color:#1a7f4b">Better {sm['better']}</span> · Steady {sm['steady']} · <span style="color:#c0392b">Worse {sm['worse']}</span></h2>
<p style="margin:0 0 4px;color:{_verdict_colour(sm)}">{_e(sm['verdict'])} (each KPI vs its own usual level)</p>
{f'<p style="margin:0 0 4px;font-size:12px;color:#8a909c">Trust: {_e(trust_text(res["trust"]))}</p>' if res.get('trust') else ''}
<p>{_e(fb.get('overall_summary') or '')}</p>
{prob}
<h3 style="margin:22px 0 6px">Departments</h3>
<table style="border-collapse:collapse;font-size:13px;width:100%">
<tr><th {th}>Department</th><th {th}>Vs usual level</th><th {th}>Verdict</th></tr>
{''.join(rows)}</table>
<h3 style="margin:22px 0 6px">Top priorities</h3>{prio}
<h3 style="margin:22px 0 6px">Wins</h3>{wins_html}
<h3 style="margin:22px 0 6px">KPIs by department</h3>
<p style="font-size:12px;color:#8a909c;margin:0">How to read this: {_e(HOW_TO_READ)} Key KPIs first.</p>
{''.join(kpi_html)}
<h3 style="margin:22px 0 6px">Action plan</h3>
<table style="border-collapse:collapse;font-size:13px;width:100%">
<tr><th {th}>#</th><th {th}>Priority</th><th {th}>Department</th><th {th}>Action</th><th {th}>Owner</th></tr>
{plan}</table>
{('<h3 style="margin:22px 0 6px">Notes</h3><p style="font-size:13px;color:#535a67">' + '<br>'.join(_e(n) for n in notes) + '</p>') if notes else ''}
<h3 style="margin:22px 0 6px">Data housekeeping</h3>
{housekeeping}
<p style="font-size:12px;color:#8a909c;margin-top:24px">The full interactive dashboard is attached ({_e(data['month_keys'][b])}-dashboard.html: open it in a browser).
Feedback by {_e(fb.get('source') or 'rules')}. Generated automatically from Power BI.</p>
</body></html>"""


def management_text(data: dict, res: dict, fb: dict, problems: list[str]) -> str:
    sm = res["summary"]
    lines = ([PILOT_LABEL] if data.get("pilot") else []) + [
        f"KOC Monthly Review – {data['months_full'][res['to']]}",
        f"{summary_text(sm)}: {sm['verdict']} (each KPI vs its own usual level)"]
    if res.get("trust"):
        lines.append(f"Trust: {trust_text(res['trust'])}")
    lines += ["", fb.get("overall_summary") or "", ""]
    for d, rd in zip(data["depts"], res["depts"]):
        s = rd["summary"]
        lines.append(f"  {d['name']}: {summary_text(s)} – {s['verdict']}{' (few KPIs)' if s['few'] else ''}")
        if rd.get("trust"):
            lines.append(f"    Trust: {trust_text(rd['trust'])}")
    lines += ["", "KPIs by department (key KPIs first; this month, previous, usual level, trend):"]
    for d, rd in zip(data["depts"], res["depts"]):
        rows = kpi_rows(d, rd)
        if rows:
            lines.append(f"  {d['name']}:")
        for k, r in rows:
            mom = momentum_text(r.get("momentum"))
            lines.append(f"    - {k['name']}{' [Key]' if k.get('priority') else ''}: {_val(k, r['value'])}"
                         f"{' ' + mom if mom else ''} | previous {_last_text(k, r)} | usual {_usual_text(k, r)} | "
                         f"{STATE_LABELS.get(r['state'], r['state'])}")
    if problems:
        lines += ["", "Reports that failed:"] + [f"  - {p}" for p in problems]
    lines += ["", "Top priorities:"]
    if fb.get("priority_groups") is not None:
        for g in fb["priority_groups"]:
            lines += [f"  {g['title']}:"] + [f"    {n}. {p}" for n, p in enumerate(g["items"], 1)]
    else:
        lines += [f"  {n}. {p}" for n, p in enumerate(fb.get("top_priorities") or [], 1)]
    if fb.get("wins"):
        lines += ["", "Wins:"] + [f"  - {w}" for w in fb["wins"]]
    if fb.get("housekeeping"):
        lines += ["", "Data housekeeping:"]
        for g in (g for g in fb["housekeeping"] if g.get("count")):
            lines += [f"  {g['title']} ({g['count']}) · {g['owner']}:"] + [f"    - {h}" for h in g["items"]]
    lines += ["", f"How to read this: {HOW_TO_READ}", "", "The dashboard is attached (open it in a browser)."]
    return "\n".join(lines)


def build_management_email(data: dict, res: dict, fb: dict, settings: MailSettings,
                           dashboard: Path | None, problems: list[str] | None = None) -> EmailMessage:
    problems = problems or []
    msg = EmailMessage()
    msg["Subject"] = subject(data["months_full"][res["to"]], res["summary"], bool(data.get("pilot")))
    msg["From"] = settings.sender or "koc-review@localhost"
    msg["To"] = ", ".join(settings.to) or "management@localhost"
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="koc-review")
    msg.set_content(management_text(data, res, fb, problems))
    msg.add_alternative(management_html(data, res, fb, problems), subtype="html")
    if dashboard and dashboard.exists():
        msg.add_attachment(dashboard.read_bytes(), maintype="text", subtype="html", filename=dashboard.name)
    return msg


# ---------- failure email ----------
def build_failure_email(month: str, problems: list[str], settings: MailSettings, *, failed: bool,
                        login_expired: bool = False, log_file: Path | None = None) -> EmailMessage:
    msg = EmailMessage()
    what = "FAILED" if failed else "finished with problems"
    msg["Subject"] = f"KOC Monthly Review – {month} – run {what}"
    msg["From"] = settings.sender or "koc-review@localhost"
    msg["To"] = settings.admin or "admin@localhost"
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="koc-review")
    lines = [f"The KOC Monthly Review run for {month} {what}.", ""]
    if login_expired:
        lines += ["The Power BI login has expired.", f"Fix: {LOGIN_FIX}, then re-run:",
                  f"    python -m koc_review run --month {month}", ""]
    lines += ["Problems:"] + [f"  - {p}" for p in problems or ["(none recorded)"]]
    if not failed:
        lines += ["", "The management email was still sent; the failed reports are listed in it and on the dashboard."]
    if log_file:
        lines += ["", f"Log: {log_file}"]
    msg.set_content("\n".join(lines) + "\n")
    return msg


# ---------- sending ----------
def send(msg: EmailMessage, settings: MailSettings, *, dry_run: bool, eml: Path, admin: bool = False) -> str:
    """Send the message (or, with dry_run, write it to eml). Returns what happened, for the log."""
    if dry_run:
        eml.parent.mkdir(parents=True, exist_ok=True)
        eml.write_bytes(bytes(msg))
        return f"dry run: written to {eml}"
    missing = settings.missing(admin=admin)
    if missing:
        raise RuntimeError(f"email not sent: {', '.join(missing)} not set in .env")
    ctx = ssl.create_default_context()
    if settings.port == 465:
        smtp = smtplib.SMTP_SSL(settings.host, settings.port, context=ctx, timeout=60)
    else:
        smtp = smtplib.SMTP(settings.host, settings.port, timeout=60)
    with smtp:
        if settings.port != 465:
            smtp.starttls(context=ctx)
        if settings.user:
            smtp.login(settings.user, settings.password)
        smtp.send_message(msg)
    return f"sent to {msg['To']}"
