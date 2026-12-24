"""Emails: management and failure messages, dry-run .eml files, and sending via a mocked SMTP.

No real email is ever sent: smtplib is replaced by a fake in every sending test."""
import email
from email import policy

import pytest

from koc_review.analysis.period import analyze_period
from koc_review.delivery import email as M


def kpi(name, values, **kw):
    return {"name": name, "key": name.lower(), "page": "P", "format": "number", "dir": "higher", "combine": "sum",
            "steady": 5, "values": values, **kw}


MONTHS = ["July 2026", "August 2026", "September 2026", "October 2026", "November 2026"]


@pytest.fixture
def data():
    return {"months_full": MONTHS, "month_keys": ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11"], "depts": [
        {"name": "Shop", "owner": "Store manager", "kpis": [
            kpi("A", [10, 10, 10, 10, 12]), kpi("B", [10, 10, 10, 10, 5]), kpi("C", [10, 10, 10, 10, 10]),
            kpi("D", [1, 2, 3, 4, 5], confirm=True), kpi("E", [10, 10, 10, 10, 14])]},
        {"name": "HR <&>", "owner": "HR head", "kpis": [kpi("Attrition", [10, 10, 10, 10, 9], dir="lower")]},
    ]}


@pytest.fixture
def settings():
    return M.MailSettings(host="smtp.example.com", port=587, user="u", password="p", sender="review@example.com",
                          to=["ceo@example.com", "coo@example.com"], admin="it@example.com")


def fb():
    return {"source": "rules", "overall_summary": "Summary <b>text</b>.", "top_priorities": ["Fix B."],
            "action_plan": [{"priority": "High", "department": "Shop", "action": "Bring B back.", "owner": "Store manager"},
                            {"priority": "Low", "department": "HR <&>", "action": "Keep it up.", "owner": "HR head"}]}


def read(path):
    return email.message_from_bytes(path.read_bytes(), policy=policy.default)


def test_management_email_dry_run(data, settings, tmp_path):
    res = analyze_period(data, 4, 4, "prev")
    dash = tmp_path / "2026-11-dashboard.html"
    dash.write_text("<html>dashboard</html>", encoding="utf-8")
    msg = M.build_management_email(data, res, fb(), settings, dash, problems=["Sales Calls: report failed (HTTP 500)"])
    out = M.send(msg, settings, dry_run=True, eml=tmp_path / "email" / "2026-11.eml")
    assert out.startswith("dry run: written to")
    m = read(tmp_path / "email" / "2026-11.eml")
    # Shop: A +20% better, B −50% worse, C steady, E +40% better (D to confirm); HR: 9 vs 10, lower = better
    assert m["Subject"] == "KOC Monthly Review – November 2026 – Better 3 · Steady 1 · Worse 1"
    assert m["To"] == "ceo@example.com, coo@example.com" and m["From"] == "review@example.com"
    body = m.get_body(("html",)).get_content()
    assert "Mostly better than usual (each KPI vs its own usual level)" in body
    assert "HR &lt;&amp;&gt;" in body and "Summary &lt;b&gt;text&lt;/b&gt;" in body      # escaped
    assert "Better than usual, nothing below its usual level" in body                   # HR's verdict
    assert "Few KPIs" in body and "Judged on fewer than 3 KPIs: HR &lt;&amp;&gt;" in body
    assert "<th " in body and ">Usual level</th>" in body and ">October 2026</th>" in body
    assert "10 (+0.0%)" in body and "10 (−50.0%)" in body and ">Worse</span>" in body
    assert "Fix B." in body and "Bring B back." in body and "Keep it up." in body       # full action plan
    assert "Reports that failed this month" in body and "Sales Calls: report failed (HTTP 500)" in body
    assert "How to read this: Usual level = the average of the 3 months before." in body
    for word in ("target", "Health", "/100", "on track", "Off track", "points"):
        assert word not in body, word
    (att,) = list(m.iter_attachments())
    assert att.get_filename() == "2026-11-dashboard.html" and b"dashboard" in att.get_content().encode()
    text = m.get_body(("plain",)).get_content()
    assert "  HR <&>: Better 1 · Steady 0 · Worse 0 – Better than usual, nothing below its usual level (few KPIs)" in text
    assert "    - B: 5 | previous 10 (−50.0%) | usual 10 (−50.0%) | Worse" in text
    assert "target" not in text.lower()


def test_failure_email_for_an_expired_login(settings, tmp_path):
    msg = M.build_failure_email("2026-11", ["Power BI login expired"], settings, failed=True, login_expired=True,
                                log_file=tmp_path / "x.log")
    M.send(msg, settings, dry_run=True, eml=tmp_path / "2026-11-failure.eml", admin=True)
    m = read(tmp_path / "2026-11-failure.eml")
    assert m["To"] == "it@example.com" and m["Subject"] == "KOC Monthly Review – 2026-11 – run FAILED"
    text = m.get_content()
    assert "run python -m koc_review login on the server" in text and "--month 2026-11" in text


class FakeSMTP:
    sent, calls = [], []

    def __init__(self, host, port, timeout=None, **kw):
        FakeSMTP.calls.append(("connect", host, port))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, context=None):
        FakeSMTP.calls.append(("starttls",))

    def login(self, user, password):
        FakeSMTP.calls.append(("login", user))

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)


def test_send_uses_starttls_and_login(monkeypatch, data, settings):
    FakeSMTP.sent, FakeSMTP.calls = [], []
    monkeypatch.setattr(M.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(M.smtplib, "SMTP_SSL", lambda *a, **k: pytest.fail("SSL not expected on 587"))
    msg = M.build_management_email(data, analyze_period(data, 4, 4, "prev"), fb(), settings, None)
    assert M.send(msg, settings, dry_run=False, eml=None) == "sent to ceo@example.com, coo@example.com"
    assert FakeSMTP.calls == [("connect", "smtp.example.com", 587), ("starttls",), ("login", "u")]
    assert FakeSMTP.sent[0]["Subject"].startswith("KOC Monthly Review – November 2026")


def test_missing_settings_are_reported_not_sent(monkeypatch, data):
    monkeypatch.setattr(M.smtplib, "SMTP", lambda *a, **k: pytest.fail("must not connect"))
    s = M.MailSettings()
    msg = M.build_failure_email("2026-11", ["x"], s, failed=True)
    with pytest.raises(RuntimeError, match="SMTP_HOST, MAIL_FROM, ADMIN_EMAIL not set"):
        M.send(msg, s, dry_run=False, eml=None, admin=True)


def test_settings_from_env():
    s = M.load_mail_settings({"SMTP_HOST": "h", "SMTP_PORT": "465", "MAIL_TO": " a@x.com, b@x.com ,",
                              "MAIL_FROM": "f@x.com", "ADMIN_EMAIL": "it@x.com"})
    assert (s.host, s.port, s.to, s.admin) == ("h", 465, ["a@x.com", "b@x.com"], "it@x.com")
    assert M.load_mail_settings({"SMTP_PORT": "abc"}).port == 587


def test_priority_groups_wins_and_housekeeping_last(data, settings, tmp_path):
    res = analyze_period(data, 4, 4, "prev")
    f = fb() | {"priority_groups": [{"title": "Worse than usual", "items": ["Shop · B · 5 vs usual 10 (−50.0%)"]}],
                "wins": ["Shop · E · 14 vs usual 10 (+40.0%)"],
                "housekeeping": [{"title": "Fix in the source data (Alert report)", "owner": "store manager",
                                  "count": 2, "items": ["Shop · A", "HR · H"]},
                                 {"title": "Confirm against Power BI", "owner": "report owner", "count": 1,
                                  "items": ["Shop · D"]},
                                 {"title": "No data this month", "owner": "FYI", "count": 0, "items": []}]}
    msg = M.build_management_email(data, res, f, settings, None)
    html = msg.get_body(("html",)).get_content()
    assert html.index("Worse than usual") < html.index("Shop · B · 5 vs usual 10") < html.index(">Wins<")
    assert html.index(">Wins<") < html.index("Shop · E · 14 vs usual 10 (+40.0%)")
    assert html.index("Data housekeeping") > html.index("Action plan")
    assert html.index("Data housekeeping") < html.index("Fix in the source data (Alert report) (2)") \
        < html.index("Confirm against Power BI (1)")
    assert "· store manager" in html and "Shop · D" in html
    assert "No data this month" not in html                                      # empty group hidden
    assert "<h3" not in html[html.index("Data housekeeping"):]                  # the last section
    text = msg.get_body(("plain",)).get_content()
    assert "  Worse than usual:\n    1. Shop · B · 5 vs usual 10 (−50.0%)" in text
    assert "Wins:\n  - Shop · E · 14 vs usual 10 (+40.0%)" in text
    assert text.index("Data housekeeping:") > text.index("Top priorities:")
    assert "  Fix in the source data (Alert report) (2) · store manager:\n    - Shop · A\n    - HR · H" in text
    assert "  Confirm against Power BI (1) · report owner:\n    - Shop · D" in text
    assert "No data this month" not in text


def test_kpis_listed_key_first_with_momentum_and_trust(settings, tmp_path):
    data = {"months_full": ["Sep 2026", "October 2026", "November 2026"],
            "month_keys": ["2026-09", "2026-10", "2026-11"], "depts": [
                {"name": "Shop", "owner": "Store manager", "kpis": [
                    kpi("Falling", [30, 20, 12]), kpi("Rising", [5, 8, 12], priority=True, verified=True),
                    kpi("Flat", [10, 10, 10]), kpi("Secret", [1, 2, 3], hidden=True)]}]}
    res = analyze_period(data, 2, 2, "prev")
    msg = M.build_management_email(data, res, fb(), settings, None)
    body = msg.get_body(("html",)).get_content()
    text = msg.get_body(("plain",)).get_content()
    assert "KPIs by department" in body and "Secret" not in body                      # hidden KPIs left out
    assert body.index(">Rising") < body.index(">Falling") < body.index(">Flat")   # key KPI first
    assert ">Key</span>" in body and "▲ 2 months" in body and "▼ 2 months" in body
    assert "1 ▲ · 1 ▼" in body
    assert "Trust: 1 of 3 KPIs verified<" in body                                 # hidden not counted
    assert "- Rising [Key]: 12 ▲ 2 months | previous 8 (+50.0%) | usual 6.50 (+84.6%) | Better" in text
    assert text.index("Rising [Key]") < text.index("- Falling")
    assert "    Trust: 1 of 3 KPIs verified" in text
    assert "Pilot" not in msg["Subject"] and "Pilot" not in body


def test_pilot_label_in_subject_and_body(data, settings):
    data["pilot"] = True
    res = analyze_period(data, 4, 4, "prev")
    msg = M.build_management_email(data, res, fb(), settings, None)
    assert msg["Subject"] == "KOC Monthly Review (pilot) – November 2026 – Better 3 · Steady 1 · Worse 1"
    assert "Pilot – numbers being verified" in msg.get_body(("html",)).get_content()
    assert M.subject("November 2026", None) == "KOC Monthly Review – November 2026 – not enough history yet"
