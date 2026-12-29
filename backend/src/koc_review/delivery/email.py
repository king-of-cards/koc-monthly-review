"""Monthly emails over SMTP (settings in .env).

  management email  to MAIL_TO, in plain words for non-data readers: the month and the month it is
                    compared with (last month), "<Month> in 30 seconds", what went well, what needs
                    work (each with an action), data to fix, each department's headline numbers
                    (value, compared with last month, 6-month high / low, rising / falling, what to
                    do when worse) then its other numbers, data housekeeping, any report that
                    failed; the dashboard HTML attached.
  failure email     to ADMIN_EMAIL: the run failed, a report failed, or the Power BI login expired
                    (with the exact fix).

dry_run=True writes the message to output/email/<YYYY-MM>.eml (or <YYYY-MM>-failure.eml) instead of
sending it. .env keys: SMTP_HOST, SMTP_PORT (587 STARTTLS, 465 SSL), SMTP_USER, SMTP_PASSWORD,
MAIL_FROM, MAIL_TO (comma-separated), ADMIN_EMAIL.
"""
from __future__ import annotations

import html
from calendar import monthrange
from datetime import date
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

from ..analysis.period import STATE_LABELS, summary_text, trust_text
from ..analysis.say import compare_sentence, fmt_read, summary_sentence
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

    def missing(self, admin: bool = False, personal: bool = False) -> list[str]:
        need = {"SMTP_HOST": self.host, "MAIL_FROM": self.sender}
        if not personal:                                    # a personal email names its own recipient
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
def subject(month_label: str, summary: dict | None, pilot: bool = False, compared: str | None = None) -> str:
    """'KOC Monthly Review – November 2026 – 14 better · 10 about the same · 14 worse than October'."""
    tail = summary_text(summary) if summary and summary.get("judged") else "nothing to compare with yet"
    if compared and summary and summary.get("judged"):
        tail += f" than {compared}"
    return f"KOC Monthly Review{' (pilot)' if pilot else ''} – {month_label} – {tail}"


PILOT_LABEL = "Pilot – numbers being checked"
COLOUR = {"better": "#1a7f4b", "steady": "#535a67", "worse": "#c0392b", "up": "#8a909c", "down": "#8a909c",
          "same": "#8a909c"}
NEUTRAL_WORD = {"up": "More", "down": "Less", "same": "Same"}


def legend(cmp_full: str | None) -> str:
    if not cmp_full:
        return "There is no earlier month with data to compare with yet."
    return (f"Each number is compared with {cmp_full}. Green = better, grey = about the same (within 5%), "
            "red = worse. Numbers that are not judged, such as shipments or money spent, only say more, less or same, in grey.")


def kpi_rows(dept: dict, rd: dict) -> list[tuple[dict, dict]]:
    """The department's visible numbers with their results, headline numbers first."""
    pairs = [(k, r) for k, r in zip(dept["kpis"], rd["kpis"]) if not k.get("hidden")]
    return sorted(pairs, key=lambda kr: not is_headline(*kr))


def is_headline(k: dict, r: dict) -> bool:
    """A headline number with a value for the month (with no data it is listed with the rest, like the
    dashboard, which moves it to the details)."""
    return bool(k.get("headline")) and r.get("value") is not None and not k.get("unavailable")


def _val(k: dict, v: float | None) -> str:
    return "—" if v is None else fmt_read(v, k["format"])


def sentence(k: dict, r: dict, data: dict, res: dict) -> str:
    """The number's plain sentence against the comparison month, as on its dashboard card."""
    rng = res.get("compare_range")
    base_i = rng[0] if rng and rng[0] == rng[1] and 0 <= rng[0] < len(data["months_full"]) else None
    return compare_sentence(k, r, res["to"], data["months_full"], base_i)


def last_year(k: dict, r: dict, data: dict, b: int) -> str:
    """'In November 2025 it was 1,500.' ('' without a value or a trend)."""
    if r.get("ly") is None or not r.get("trend") or b < 12:
        return ""
    return f"In {data['months_full'][b - 12]} it was {_val(k, r['ly'])}."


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


def _word(r: dict) -> str:
    """The coloured word: 'Better' / 'About the same' / 'Worse' ('' for numbers that are not judged)."""
    if r["state"] in NEUTRAL_WORD:
        return ""
    return STATE_LABELS.get(r["state"], r["state"])


def report_title(data: dict, b: int) -> str:
    """'Report for November 2026 (1–30 Nov)'."""
    key = data["month_keys"][b]
    y, m = int(key[:4]), int(key[5:])
    days = monthrange(y, m)[1]
    return f"Report for {data['months_full'][b]} (1–{days} {date(y, m, 1):%b})"


def generated_line(data: dict, b: int) -> str:
    """'Generated 26 Dec 2026 · Covers the last complete month'."""
    try:
        g = date.fromisoformat(data["generated_on"])
        when = f"Generated {g.day} {g:%b %Y}"
    except (KeyError, TypeError, ValueError):
        when = "Generated automatically"
    last = data.get("last_complete")
    cover = ("Covers the last complete month" if not last or data["month_keys"][b] == last
             else "Covers an earlier month")
    return f"{when} · {cover}"


def checked_line(data: dict, res: dict) -> str:
    """'32 of 45 numbers match Power BI' (the run's real counts)."""
    if data.get("checked"):
        n, m = data["checked"]
        return trust_text({"verified": n, "kpis": m})
    return trust_text(res["trust"]) if res.get("trust") else ""


def _cmp_label(data: dict, res: dict) -> tuple[str | None, str | None]:
    """('October', 'October 2026') for the comparison month, (None, None) without one."""
    rng, mf, b = res.get("compare_range"), data["months_full"], res["to"]
    if not rng or not (0 <= rng[0] <= rng[1] < len(mf)):
        return None, None
    if rng[0] == rng[1]:
        full = mf[rng[0]]
        return (full.split()[0] if full.split()[-1] == mf[b].split()[-1] else full), full
    ms = data.get("months") or mf
    return f"{ms[rng[0]]}–{ms[rng[1]]}", f"{ms[rng[0]]}–{ms[rng[1]]}"


def management_html(data: dict, res: dict, fb: dict, problems: list[str]) -> str:
    b = res["to"]
    month = data["months_full"][b]
    label, full = _cmp_label(data, res)
    sm = res["summary"]
    td = 'style="padding:6px 10px;border-bottom:1px solid #e6e8ec;vertical-align:top"'
    tdm = 'style="padding:6px 10px;border-bottom:1px solid #e6e8ec;vertical-align:top;color:#535a67"'

    quick = "".join(f"<li>{_e(s)}</li>" for s in fb.get("in_30_seconds") or []) or "<li>No summary.</li>"
    well = "".join(f"<li>{_e(s)}</li>" for s in fb.get("went_well") or []) or "<li>Nothing was better this month.</li>"
    work = "".join(f"<li>{_e(x['text'])}" + (f"<br><i>{_e(x['action'])}</i>" if x.get("action") else "") + "</li>"
                   for x in fb.get("needs_work") or []) \
        or "<li>Nothing was worse this month.</li>"
    fix = "".join(f"<li>{_e(s)}</li>" for s in fb.get("data_to_fix") or []) or "<li>Nothing to fix.</li>"

    depts = []
    for d, rd in zip(data["depts"], res["depts"]):
        s = rd["summary"]
        head, rest = [], []
        for k, r in kpi_rows(d, rd):
            colour = COLOUR.get(r["state"], "#8a909c")
            word = _word(r)
            say = sentence(k, r, data, res)
            ly = last_year(k, r, data, b)
            if is_headline(k, r):
                todo = (f"<br><span style=\"font-size:12px\"><b>What to do:</b> {_e(k['action'])}</span>"
                        if r["state"] == "worse" and k.get("action") else "")
                meaning = (k.get("meaning") or k.get("tip") or "").replace("{month}", month.split()[0])
                tip = f"<br><span style=\"font-size:12px;color:#8a909c\">{_e(meaning)}</span>" if meaning else ""
                head.append(f"<tr><td {td}><b>{_e(k['name'])}</b>{tip}</td>"
                            f"<td {td} style=\"white-space:nowrap\"><b style=\"font-size:15px\">{_e(_val(k, r['value']))}</b></td>"
                            f"<td {td}>{f'<span style=\"color:{colour}\">{_e(word)}</span><br>' if word else ''}"
                            f"<span style=\"font-size:13px;color:{colour if not word else '#0f1419'}\">{_e(say)}</span>"
                            f"{f'<br><span style=\"font-size:12px;color:#8a909c\">{_e(ly)}</span>' if ly else ''}{todo}</td></tr>")
            else:
                rest.append(f"<tr><td {tdm}>{_e(k['name'])}</td><td {tdm}>{_e(_val(k, r['value']))}</td>"
                            f"<td {tdm}><span style=\"color:{colour}\">{_e(say)}</span></td></tr>")
        more = (f"<p style=\"font-size:12px;color:#535a67;margin:8px 0 2px\">Other numbers</p>"
                "<table style=\"border-collapse:collapse;font-size:12px;width:100%\">" + "".join(rest) + "</table>"
                if rest else "")
        depts.append(
            f"<h3 style=\"margin:20px 0 2px\">{_e(d['name'])}</h3>"
            f"<p style=\"margin:0 0 6px;font-size:13px;color:{_verdict_colour(s)}\">{_e(s['verdict'])}."
            f" <span style=\"color:#535a67\">{_e(summary_sentence(s, full))}</span></p>"
            + ("<table style=\"border-collapse:collapse;font-size:13px;width:100%\">" + "".join(head) + "</table>"
               if head else "") + more)

    pilot = (f'<p style="margin:0 0 6px"><span style="font-size:11px;border:1px solid #b26a00;color:#b26a00;'
             f'padding:1px 6px;border-radius:3px">{_e(PILOT_LABEL)}</span></p>' if data.get("pilot") else "")
    hk = fb.get("housekeeping") or []
    housekeeping = "".join(
        f"<h4 style=\"margin:10px 0 2px;font-size:13px\">{_e(g['title'])} ({g['count']})"
        + (f" <span style=\"font-weight:400;color:#8a909c\">· {_e(g['owner'])}</span>" if g.get("owner") else "")
        + "</h4>"
        "<ul style=\"font-size:13px;color:#535a67;margin-top:2px\">"
        + "".join(f"<li>{_e(h)}</li>" for h in g["items"]) + "</ul>"
        for g in hk if g.get("count")) if hk else "<p style=\"font-size:13px;color:#535a67\">Nothing to tidy up.</p>"

    notes = []
    if fb.get("fallback_reason"):
        notes.append(f"AI feedback was not used ({fb['fallback_reason']}); the rule-based feedback is shown.")
    hidden = data.get("hidden_blocks") or []
    if hidden:
        notes.append(f"No {month} data, so not shown: " + "; ".join(hidden) + ".")
    prob = ""
    if problems:
        prob = ("<h3 style=\"color:#c0392b;margin:22px 0 6px\">Reports that could not be read this month</h3><ul>"
                + "".join(f"<li>{_e(p)}</li>" for p in problems) + "</ul>")
    h2 = 'style="margin:18px 0 6px;font-size:19px"'

    return f"""<!DOCTYPE html><html><body style="font-family:Segoe UI,Arial,sans-serif;color:#0f1419;max-width:860px">
{pilot}<p style="font-size:12px;color:#535a67;margin:0">KOC MONTHLY REVIEW</p>
<h1 style="margin:4px 0 2px;font-size:28px">{_e(report_title(data, b))}</h1>
<p style="margin:0 0 4px;font-size:12px;color:#8a909c">{_e(generated_line(data, b))} · {_e(checked_line(data, res))}</p>
<p style="margin:0 0 4px;color:#535a67">{_e(f'Compared with {full}' if full else 'Nothing to compare with yet')}</p>
<p style="margin:0 0 10px;color:{_verdict_colour(sm)}">{_e(sm['verdict'])}. <span style="color:#535a67">{_e(summary_sentence(sm, full))}</span></p>
<p style="font-size:12px;color:#535a67;margin:0 0 14px">{_e(legend(full))}</p>
<h2 {h2}>{_e(month.split()[0])} in 30 seconds</h2><ul style="margin-top:0">{quick}</ul>
<h2 {h2}>✅ What went well</h2><ul style="margin-top:0">{well}</ul>
<h2 {h2}>⚠️ What needs work</h2><ul style="margin-top:0">{work}</ul>
<h2 {h2}>🧹 Data to fix</h2><ul style="margin-top:0">{fix}</ul>
{prob}
{''.join(depts)}
<h3 style="margin:22px 0 6px">All data checks</h3>
{housekeeping}
{('<h3 style="margin:22px 0 6px">Notes</h3><p style="font-size:13px;color:#535a67">' + '<br>'.join(_e(n) for n in notes) + '</p>') if notes else ''}
<p style="font-size:12px;color:#8a909c;margin-top:24px">The full dashboard is attached ({_e(data['month_keys'][b])}-dashboard.html: open it in a browser; pick any month and comparison at the top).
Feedback by {_e(fb.get('source') or 'rules')}. Generated automatically from Power BI.</p>
</body></html>"""


def management_text(data: dict, res: dict, fb: dict, problems: list[str]) -> str:
    sm = res["summary"]
    month = data["months_full"][res["to"]]
    label, full = _cmp_label(data, res)
    lines = ([PILOT_LABEL] if data.get("pilot") else []) + [
        f"KOC Monthly Review – {report_title(data, res['to'])}",
        f"{generated_line(data, res['to'])} · {checked_line(data, res)}", f"Compared with {full}" if full else "Nothing to compare with yet",
        f"{sm['verdict']}. {summary_sentence(sm, full)}", "", legend(full), "", f"{month.split()[0]} in 30 seconds:"]
    lines += [f"  - {s}" for s in fb.get("in_30_seconds") or []]
    lines += ["", "What went well:"] + ([f"  - {s}" for s in fb.get("went_well") or []] or ["  Nothing was better."])
    lines += ["", "What needs work:"]
    lines += [f"  - {x['text']}" + (f"\n    Action: {x['action']}" if x.get("action") else "")
              for x in fb.get("needs_work") or []] or ["  Nothing was worse."]
    lines += ["", "Data to fix:"] + ([f"  - {s}" for s in fb.get("data_to_fix") or []] or ["  Nothing to fix."])
    if problems:
        lines += ["", "Reports that could not be read:"] + [f"  - {p}" for p in problems]
    for d, rd in zip(data["depts"], res["depts"]):
        s = rd["summary"]
        lines += ["", f"{d['name']}: {s['verdict']}. {summary_sentence(s, full)}"]
        for k, r in kpi_rows(d, rd):
            word = _word(r)
            text = f"  {'*' if is_headline(k, r) else '-'} {k['name']} – {_val(k, r['value'])}. "
            text += f"{word}. " if word else ""
            text += sentence(k, r, data, res)
            if is_headline(k, r):
                ly = last_year(k, r, data, res["to"])
                text += f" {ly}" if ly else ""
                if r["state"] == "worse" and k.get("action"):
                    text += f" What to do: {k['action']}"
            lines.append(text)
    if fb.get("housekeeping"):
        lines += ["", "All data checks:"]
        for g in (g for g in fb["housekeeping"] if g.get("count")):
            lines += [f"  {g['title']} ({g['count']})" + (f" · {g['owner']}" if g.get("owner") else "") + ":"] + [f"    - {h}" for h in g["items"]]
    if data.get("hidden_blocks"):
        lines += ["", f"No {month} data, so not shown: " + "; ".join(data["hidden_blocks"])]
    lines += ["", "* = headline number", "The dashboard is attached (open it in a browser)."]
    return "\n".join(lines)


def build_management_email(data: dict, res: dict, fb: dict, settings: MailSettings,
                           dashboard: Path | None, problems: list[str] | None = None) -> EmailMessage:
    problems = problems or []
    msg = EmailMessage()
    msg["Subject"] = subject(data["months_full"][res["to"]], res["summary"], bool(data.get("pilot")),
                             _cmp_label(data, res)[0])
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
        lines += ["", "The draft was still saved, with the failed reports listed on it. Nothing goes to management "
                  "until the month is approved."]
    if log_file:
        lines += ["", f"Log: {log_file}"]
    msg.set_content("\n".join(lines) + "\n")
    return msg


def build_draft_ready_email(month_label: str, settings: MailSettings, *, run_id: int | None, checked: list,
                            recheck: list[str], data_to_fix: int, problems: list[str], admin_url: str = "") -> EmailMessage:
    """The daily sync's short note to the admin: the draft is ready to review (and what to look at)."""
    msg = EmailMessage()
    msg["Subject"] = f"KOC Monthly Review – {month_label} – draft ready to review" + (" (with problems)" if problems else "")
    msg["From"] = settings.sender or "koc-review@localhost"
    msg["To"] = settings.admin or "admin@localhost"
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="koc-review")
    lines = [f"The daily sync made a new draft of the {month_label} report (number {run_id}).", "",
             f"- Checked against Power BI: {checked[0]} of {checked[1]} numbers",
             f"- Needs re-check: {len(recheck) or 'none'}"] + [f"    {x}" for x in recheck] + \
            [f"- Data to fix: {data_to_fix} item{'s' if data_to_fix != 1 else ''}"]
    if problems:
        lines += ["", "Problems:"] + [f"  - {p}" for p in problems]
    lines += ["", "Nothing has gone to management. Review the draft and approve it"
              + (f" on the admin page: {admin_url}" if admin_url else " on the admin page.")]
    msg.set_content("\n".join(lines) + "\n")
    return msg


def build_password_reset_email(to: str, name: str, link: str, settings: MailSettings) -> EmailMessage:
    """The admin page's "choose a new password" link (works for 30 minutes, once)."""
    msg = EmailMessage()
    msg["Subject"] = "KOC Monthly Review – choose a new password"
    msg["From"] = settings.sender or "koc-review@localhost"
    msg["To"] = to
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="koc-review")
    msg.set_content("\n".join([
        f"Hello{' ' + name if name else ''},", "",
        "Someone asked to reset your password for the KOC Monthly Review admin page. To choose a new one, open:", "",
        link, "",
        "The link works for 30 minutes, once. If you didn't ask for this, ignore this email: your password stays the same.",
    ]) + "\n")
    return msg


# ---------- sending ----------
def send(msg: EmailMessage, settings: MailSettings, *, dry_run: bool, eml: Path, admin: bool = False,
         personal: bool = False) -> str:
    """Send the message (or, with dry_run, write it to eml). Returns what happened, for the log."""
    if dry_run:
        eml.parent.mkdir(parents=True, exist_ok=True)
        eml.write_bytes(bytes(msg))
        return f"dry run: written to {eml}"
    missing = settings.missing(admin=admin, personal=personal)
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
