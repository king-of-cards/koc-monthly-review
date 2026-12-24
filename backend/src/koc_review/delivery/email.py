"""Monthly emails over SMTP (settings in .env).

  management email  to MAIL_TO, in plain words for non-data readers: the month, "<Month> in 30 seconds",
                    "3 things to act on", each department's headline numbers (value, compared with
                    the last 3 months, what to do when worse) then its other numbers, what went
                    well, the action plan, data housekeeping, any report that failed; the dashboard
                    HTML attached.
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
from ..powerbi.fetch import fmt_plain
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
    """'KOC Monthly Review – November 2026 – 14 better · 10 about the same · 14 worse than usual'."""
    tail = summary_text(summary) if summary and summary.get("judged") else "too new to compare yet"
    return f"KOC Monthly Review{' (pilot)' if pilot else ''} – {month_label} – {tail}"


PILOT_LABEL = "Pilot – numbers being checked"
COLOUR = {"better": "#1a7f4b", "steady": "#535a67", "worse": "#c0392b", "up": "#8a909c", "down": "#8a909c"}
LEGEND = ("Each number is compared with the average of the last 3 months. "
          "Green = better than usual, grey = about the same, red = worse than usual. "
          "Grey “went up / went down” = numbers that are neither good nor bad, such as money spent.")


def run_words(m: dict | None) -> str:
    """'getting better for 3 months' / 'getting worse for 2 months' ('' without a run)."""
    if not m:
        return ""
    return f"getting {'better' if m['dir'] == 'improving' else 'worse'} for {m['months']} months"


def kpi_rows(dept: dict, rd: dict) -> list[tuple[dict, dict]]:
    """The department's visible numbers with their results, headline numbers first."""
    pairs = [(k, r) for k, r in zip(dept["kpis"], rd["kpis"]) if not k.get("hidden")]
    return sorted(pairs, key=lambda kr: not kr[0].get("headline"))


def _val(k: dict, v: float | None) -> str:
    return "—" if v is None else fmt_plain(v, k["format"])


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


def compare_words(k: dict, r: dict) -> str:
    """'Lower than the last 3 months (average 1,465)', or why there is no comparison."""
    if r.get("usual") is None or r["state"] not in COLOUR:
        return STATE_LABELS.get(r["state"], r["state"])
    avg = f"(average {_val(k, r['usual'])})"
    if r["state"] == "steady":
        return f"About the same as the last 3 months {avg}"
    return f"{'Higher' if (r.get('vs_usual') or 0) > 0 else 'Lower'} than the last 3 months {avg}"


def _what(k: dict, r: dict) -> str:
    """'Worse than usual' plus the run of months, for the coloured word."""
    w = STATE_LABELS.get(r["state"], r["state"])
    run = run_words(r.get("momentum"))
    return f"{w}, {run}" if run else w


def management_html(data: dict, res: dict, fb: dict, problems: list[str]) -> str:
    b = res["to"]
    month = data["months_full"][b]
    sm = res["summary"]
    td = 'style="padding:6px 10px;border-bottom:1px solid #e6e8ec;vertical-align:top"'
    tdm = 'style="padding:6px 10px;border-bottom:1px solid #e6e8ec;vertical-align:top;color:#535a67"'
    th = 'style="padding:6px 10px;border-bottom:2px solid #1d2c52;text-align:left;font-size:12px;color:#535a67"'

    quick = "".join(f"<li>{_e(s)}</li>" for s in fb.get("in_30_seconds") or []) \
        or f"<li>{_e(fb.get('overall_summary') or '')}</li>"
    act = "".join(f"<li>{_e(a)}</li>" for a in fb.get("act_on") or []) \
        or "<li>Nothing urgent: no headline number is worse than usual.</li>"

    depts = []
    for d, rd in zip(data["depts"], res["depts"]):
        s = rd["summary"]
        head, rest = [], []
        for k, r in kpi_rows(d, rd):
            colour = COLOUR.get(r["state"], "#8a909c")
            if k.get("headline"):
                todo = (f"<br><span style=\"font-size:12px\"><b>What to do:</b> {_e(k['action'])}</span>"
                        if r["state"] == "worse" and k.get("action") else "")
                tip = f"<br><span style=\"font-size:12px;color:#8a909c\">{_e(k['tip'])}</span>" if k.get("tip") else ""
                head.append(f"<tr><td {td}><b>{_e(k['name'])}</b>{tip}</td>"
                            f"<td {td} style=\"white-space:nowrap\"><b style=\"font-size:15px\">{_e(_val(k, r['value']))}</b></td>"
                            f"<td {td}><span style=\"color:{colour}\">{_e(_what(k, r))}</span><br>"
                            f"<span style=\"font-size:12px;color:#535a67\">{_e(compare_words(k, r))}</span>{todo}</td></tr>")
            else:
                rest.append(f"<tr><td {tdm}>{_e(k['name'])}</td><td {tdm}>{_e(_val(k, r['value']))}</td>"
                            f"<td {tdm}><span style=\"color:{colour}\">{_e(_what(k, r))}</span></td></tr>")
        more = (f"<p style=\"font-size:12px;color:#535a67;margin:8px 0 2px\">Other numbers</p>"
                "<table style=\"border-collapse:collapse;font-size:12px;width:100%\">" + "".join(rest) + "</table>"
                if rest else "")
        depts.append(
            f"<h3 style=\"margin:20px 0 2px\">{_e(d['name'])}</h3>"
            f"<p style=\"margin:0 0 6px;font-size:13px;color:{_verdict_colour(s)}\">{_e(s['verdict'])}"
            f" <span style=\"color:#8a909c\">({_e(summary_text(s))})</span></p>"
            + ("<table style=\"border-collapse:collapse;font-size:13px;width:100%\">" + "".join(head) + "</table>"
               if head else "") + more)

    pilot = (f'<p style="margin:0 0 6px"><span style="font-size:11px;border:1px solid #b26a00;color:#b26a00;'
             f'padding:1px 6px;border-radius:3px">{_e(PILOT_LABEL)}</span></p>' if data.get("pilot") else "")
    wins = fb.get("wins") or []
    wins_html = ("<ul>" + "".join(f"<li>{_e(w)}</li>" for w in wins) + "</ul>") if wins else \
        "<p>None this month: no number is better than usual.</p>"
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

    notes = []
    few = [d["name"] for d, rd in zip(data["depts"], res["depts"]) if rd["summary"]["few"]]
    if few:
        notes.append("Judged on fewer than 3 numbers: " + ", ".join(few) + ".")
    if res.get("trust"):
        notes.append(trust_text(res["trust"]) + ".")
    if fb.get("fallback_reason"):
        notes.append(f"AI feedback was not used ({fb['fallback_reason']}); the rule-based feedback is shown.")
    hidden = data.get("hidden_blocks") or []
    if hidden:
        notes.append(f"No {month} data, so not shown: " + "; ".join(hidden) + ".")
    prob = ""
    if problems:
        prob = ("<h3 style=\"color:#c0392b;margin:22px 0 6px\">Reports that could not be read this month</h3><ul>"
                + "".join(f"<li>{_e(p)}</li>" for p in problems) + "</ul>")

    return f"""<!DOCTYPE html><html><body style="font-family:Segoe UI,Arial,sans-serif;color:#0f1419;max-width:860px">
{pilot}<p style="font-size:12px;color:#535a67;margin:0">KOC MONTHLY REVIEW</p>
<h1 style="margin:4px 0 2px;font-size:28px">{_e(month)}</h1>
<p style="margin:0 0 10px;color:{_verdict_colour(sm)}">{_e(sm['verdict'])} <span style="color:#8a909c">({_e(summary_text(sm))})</span></p>
<p style="font-size:12px;color:#535a67;margin:0 0 14px">{_e(LEGEND)}</p>
<h2 style="margin:18px 0 6px;font-size:19px">{_e(month.split()[0])} in 30 seconds</h2><ul style="margin-top:0">{quick}</ul>
<h2 style="margin:18px 0 6px;font-size:19px">3 things to act on</h2><ol style="margin-top:0">{act}</ol>
{prob}
{''.join(depts)}
<h3 style="margin:22px 0 6px">What went well</h3>{wins_html}
<h3 style="margin:22px 0 6px">Action plan</h3>
<table style="border-collapse:collapse;font-size:13px;width:100%">
<tr><th {th}>#</th><th {th}>Priority</th><th {th}>Department</th><th {th}>Action</th><th {th}>Who</th></tr>
{plan}</table>
<h3 style="margin:22px 0 6px">Data housekeeping</h3>
{housekeeping}
{('<h3 style="margin:22px 0 6px">Notes</h3><p style="font-size:13px;color:#535a67">' + '<br>'.join(_e(n) for n in notes) + '</p>') if notes else ''}
<p style="font-size:12px;color:#8a909c;margin-top:24px">The full dashboard is attached ({_e(data['month_keys'][b])}-dashboard.html: open it in a browser).
Feedback by {_e(fb.get('source') or 'rules')}. Generated automatically from Power BI.</p>
</body></html>"""


def management_text(data: dict, res: dict, fb: dict, problems: list[str]) -> str:
    sm = res["summary"]
    month = data["months_full"][res["to"]]
    lines = ([PILOT_LABEL] if data.get("pilot") else []) + [
        f"KOC Monthly Review – {month}", f"{sm['verdict']} ({summary_text(sm)})", "", LEGEND, "",
        f"{month.split()[0]} in 30 seconds:"]
    lines += [f"  - {s}" for s in fb.get("in_30_seconds") or [fb.get("overall_summary") or ""]]
    lines += ["", "3 things to act on:"]
    lines += [f"  {n}. {a}" for n, a in enumerate(fb.get("act_on") or [], 1)] or ["  Nothing urgent."]
    if problems:
        lines += ["", "Reports that could not be read:"] + [f"  - {p}" for p in problems]
    for d, rd in zip(data["depts"], res["depts"]):
        s = rd["summary"]
        lines += ["", f"{d['name']}: {s['verdict']} ({summary_text(s)})"]
        for k, r in kpi_rows(d, rd):
            line = f"  {'*' if k.get('headline') else '-'} {k['name']}: {_val(k, r['value'])} – {_what(k, r)}"
            if k.get("headline"):
                line += f". {compare_words(k, r)}"
                if r["state"] == "worse" and k.get("action"):
                    line += f". What to do: {k['action']}"
            lines.append(line)
    if fb.get("wins"):
        lines += ["", "What went well:"] + [f"  - {w}" for w in fb["wins"]]
    if fb.get("housekeeping"):
        lines += ["", "Data housekeeping:"]
        for g in (g for g in fb["housekeeping"] if g.get("count")):
            lines += [f"  {g['title']} ({g['count']}) · {g['owner']}:"] + [f"    - {h}" for h in g["items"]]
    if data.get("hidden_blocks"):
        lines += ["", f"No {month} data, so not shown: " + "; ".join(data["hidden_blocks"])]
    lines += ["", "* = headline number", "The dashboard is attached (open it in a browser)."]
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
