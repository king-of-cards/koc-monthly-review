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
    assert m["Subject"] == "KOC Monthly Review – November 2026 – 3 better · 1 about the same · 1 worse than usual"
    assert m["To"] == "ceo@example.com, coo@example.com" and m["From"] == "review@example.com"
    body = m.get_body(("html",)).get_content()
    assert ">November 2026</h1>" in body
    assert "Mostly better than usual" in body
    assert "HR &lt;&amp;&gt;" in body and "Summary &lt;b&gt;text&lt;/b&gt;" in body      # escaped
    assert "Better than usual, nothing worse" in body                                  # HR's verdict
    assert "Judged on fewer than 3 numbers: HR &lt;&amp;&gt;" in body
    assert body.index("November in 30 seconds") < body.index("3 things to act on") < body.index(">Shop</h3>")
    assert "Lower than the last 3 months (average 10)" in body or ">Worse than usual</span>" in body
    assert "Bring B back." in body and "Keep it up." in body                           # full action plan
    assert "Sales Calls: report failed (HTTP 500)" in body
    assert "compared with the average of the last 3 months" in body                     # the legend
    for word in ("target", "Health", "/100", "on track", "Off track", "points", "usual level", "KPI",
                 "momentum", "Steady"):
        assert word not in body, word
    (att,) = list(m.iter_attachments())
    assert att.get_filename() == "2026-11-dashboard.html" and b"dashboard" in att.get_content().encode()
    text = m.get_body(("plain",)).get_content()
    assert "HR <&>: Better than usual, nothing worse (1 better · 0 about the same · 0 worse than usual)" in text
    assert "  - B: 5 – Worse than usual" in text
    assert "target" not in text.lower() and "usual level" not in text and "KPI" not in text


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


def test_act_on_wins_and_housekeeping(data, settings, tmp_path):
    res = analyze_period(data, 4, 4, "prev")
    f = fb() | {"in_30_seconds": ["Fewer people visited.", "More of them bought."],
                "act_on": ["Shop – B: 5 against a 3-month average of 10 (−50.0%). Bring it back."],
                "wins": ["Shop · E · 14, higher than the last 3 months (+40.0%)"],
                "housekeeping": [{"title": "Fix in the store records (Alert report)", "owner": "store manager",
                                  "count": 2, "items": ["Shop · A", "HR · H"]},
                                 {"title": "Being checked against Power BI", "owner": "report owner", "count": 1,
                                  "items": ["Shop · D"]},
                                 {"title": "No data this month", "owner": "FYI", "count": 0, "items": []}]}
    msg = M.build_management_email(data, res, f, settings, None)
    html = msg.get_body(("html",)).get_content()
    assert html.index("Fewer people visited.") < html.index("3 things to act on") < html.index("Bring it back.")
    assert html.index(">What went well<") < html.index("Shop · E · 14")
    assert html.index("Data housekeeping") > html.index("Action plan")
    assert html.index("Data housekeeping") < html.index("Fix in the store records (Alert report) (2)") \
        < html.index("Being checked against Power BI (1)")
    assert "· store manager" in html and "Shop · D" in html
    assert "No data this month" not in html                                      # empty group hidden
    text = msg.get_body(("plain",)).get_content()
    assert "November in 30 seconds:\n  - Fewer people visited.\n  - More of them bought." in text
    assert "3 things to act on:\n  1. Shop – B: 5 against" in text
    assert "What went well:\n  - Shop · E · 14" in text
    assert "  Fix in the store records (Alert report) (2) · store manager:\n    - Shop · A\n    - HR · H" in text
    assert "No data this month" not in text


def test_hidden_blocks_are_listed(data, settings):
    data["hidden_blocks"] = ["Store Sales (POS) / Google listing"]
    msg = M.build_management_email(data, analyze_period(data, 4, 4, "prev"), fb(), settings, None)
    assert "No November 2026 data, so not shown: Store Sales (POS) / Google listing" in msg.get_body(("plain",)).get_content()


def test_headline_numbers_first_with_comparison_and_what_to_do(settings, tmp_path):
    data = {"months_full": ["August 2026", "September 2026", "October 2026", "November 2026"],
            "month_keys": ["2026-08", "2026-09", "2026-10", "2026-11"], "depts": [
                {"name": "Shop", "owner": "Store manager", "kpis": [
                    kpi("Flat", [10, 10, 10, 10]),
                    kpi("Falling", [40, 30, 20, 12], headline=True, tip="People who came in.",
                        action="Check the opening hours."),
                    kpi("Rising", [4, 5, 8, 12], headline=True, verified=True),
                    kpi("Secret", [1, 2, 3, 4], hidden=True)]}]}
    res = analyze_period(data, 3, 3, "prev")
    msg = M.build_management_email(data, res, fb(), settings, None)
    body = msg.get_body(("html",)).get_content()
    text = msg.get_body(("plain",)).get_content()
    assert "Secret" not in body                                                   # hidden left out
    assert body.index(">Falling<") < body.index(">Rising<") < body.index(">Flat<")  # headline first
    assert "Lower than the last 3 months (average 30)" in body and "People who came in." in body
    assert "<b>What to do:</b> Check the opening hours." in body                  # worse headline only
    assert "Worse than usual, getting worse for 3 months" in body
    assert "Better than usual, getting better for 3 months" in body
    assert "Other numbers" in body
    assert "1 of 3 numbers checked against Power BI." in body                     # hidden not counted
    assert ("  * Falling: 12 – Worse than usual, getting worse for 3 months. Lower than the last 3 months "
            "(average 30). What to do: Check the opening hours.") in text
    assert "  - Flat: 10 – About the same" in text
    assert "Pilot" not in msg["Subject"] and "Pilot" not in body


def test_pilot_label_in_subject_and_body(data, settings):
    data["pilot"] = True
    res = analyze_period(data, 4, 4, "prev")
    msg = M.build_management_email(data, res, fb(), settings, None)
    assert msg["Subject"] == "KOC Monthly Review (pilot) – November 2026 – 3 better · 1 about the same · 1 worse than usual"
    assert "Pilot – numbers being checked" in msg.get_body(("html",)).get_content()
    assert M.subject("November 2026", None) == "KOC Monthly Review – November 2026 – too new to compare yet"
