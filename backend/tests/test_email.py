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
        {"name": "HR <&>", "owner": "HR head", "kpis": [kpi("Staff leaving", [10, 10, 10, 10, 9], dir="lower")]},
    ]}


@pytest.fixture
def settings():
    return M.MailSettings(host="smtp.example.com", port=587, user="u", password="p", sender="review@example.com",
                          to=["ceo@example.com", "coo@example.com"], admin="it@example.com")


def fb():
    return {"format": 3, "source": "rules", "in_30_seconds": ["Summary <b>text</b>."],
            "went_well": ["Shop · E: 14, higher than October (10)."],
            "needs_work": [{"text": "Shop · B: 5, lower than October (10).", "action": "Bring B back."}],
            "data_to_fix": ["Shop · D: 5 – to confirm against Power BI."]}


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
    # Shop: A +20% better, B −50% worse, C same, E +40% better (D to confirm); HR: 9 vs 10, lower = better
    assert m["Subject"] == "KOC Monthly Review – November 2026 – 3 better · 1 about the same · 1 worse than October"
    assert m["To"] == "ceo@example.com, coo@example.com" and m["From"] == "review@example.com"
    body = m.get_body(("html",)).get_content()
    assert ">Report for November 2026 (1–30 Nov)</h1>" in body and "Compared with October 2026" in body
    assert "Covers the last complete month" in body or "Covers an earlier month" in body
    assert "numbers match Power BI" in body
    assert "Mostly better" in body
    assert "HR &lt;&amp;&gt;" in body and "Summary &lt;b&gt;text&lt;/b&gt;" in body      # escaped
    assert "Better, nothing worse" in body                                             # HR's verdict
    assert body.index("November in 30 seconds") < body.index("✅ What went well") < body.index("⚠️ What needs work") \
        < body.index("🧹 Data to fix") < body.index(">Shop</h3>")
    assert "B went down to 5 in November, from 10 in October." in body                # the number's sentence
    assert "<i>Bring B back.</i>" in body
    assert "Sales Calls: report failed (HTTP 500)" in body
    assert "Each number is compared with October 2026" in body                         # the legend
    for word in ("target", "Health", "/100", "on track", "Off track", "points", "usual", "KPI", "average",
                 "3-month", "last 3 months", "momentum", "Steady", "attrition", "neither good nor bad"):
        assert word not in body, word
    (att,) = list(m.iter_attachments())
    assert att.get_filename() == "2026-11-dashboard.html" and b"dashboard" in att.get_content().encode()
    text = m.get_body(("plain",)).get_content()
    assert "HR <&>: Better, nothing worse. Compared with October 2026, 1 number got better." in text
    assert "  - B – 5. Worse. B went down to 5 in November, from 10 in October." in text
    assert "  - Shop · B: 5, lower than October (10).\n    Action: Bring B back." in text
    for word in ("target", "usual", "KPI", "average", "3-month"):
        assert word not in text, word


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


def test_three_lists_and_housekeeping(data, settings, tmp_path):
    res = analyze_period(data, 4, 4, "prev")
    f = fb() | {"in_30_seconds": ["Fewer people visited.", "More of them bought."],
                "housekeeping": [{"key": "action", "title": "Fix in the store records (Alert report)", "owner": "store manager",
                                  "count": 2, "items": ["Shop · A", "HR · H"]},
                                 {"key": "confirm", "title": "To confirm against Power BI", "owner": "report owner", "count": 1,
                                  "items": ["Shop · D"]},
                                 {"key": "no_data", "title": "No data this month", "owner": "FYI", "count": 0, "items": []}]}
    msg = M.build_management_email(data, res, f, settings, None)
    html = msg.get_body(("html",)).get_content()
    assert html.index("Fewer people visited.") < html.index("What went well") < html.index("Shop · E: 14")
    assert html.index("What needs work") < html.index("Bring B back.") < html.index("Data to fix")
    assert html.index("Data housekeeping") < html.index("Fix in the store records (Alert report) (2)") \
        < html.index("To confirm against Power BI (1)")
    assert "· store manager" in html and "Shop · D" in html
    assert "No data this month" not in html                                      # empty group hidden
    text = msg.get_body(("plain",)).get_content()
    assert "November in 30 seconds:\n  - Fewer people visited.\n  - More of them bought." in text
    assert "What went well:\n  - Shop · E: 14" in text
    assert "Data to fix:\n  - Shop · D: 5" in text
    assert "  Fix in the store records (Alert report) (2) · store manager:\n    - Shop · A\n    - HR · H" in text
    assert "No data this month" not in text
    empty = M.build_management_email(data, res, {"source": "rules"}, settings, None).get_body(("plain",)).get_content()
    assert "Nothing was better." in empty and "Nothing was worse." in empty and "Nothing to fix." in empty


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
                    kpi("Shipments", [60, 62, 68, 73], headline=True, dir="neutral"),
                    kpi("Secret", [1, 2, 3, 4], hidden=True)]}]}
    res = analyze_period(data, 3, 3, "prev")
    msg = M.build_management_email(data, res, fb(), settings, None)
    body = msg.get_body(("html",)).get_content()
    text = msg.get_body(("plain",)).get_content()
    assert "Secret" not in body                                                   # hidden left out
    assert body.index(">Falling<") < body.index(">Rising<") < body.index(">Flat<")  # headline first
    assert "Falling went down to 12 in November, from 20 in October." in body and "People who came in." in body
    assert "<b>What to do:</b> Check the opening hours." in body                  # worse headline only
    assert "lowest since August. It has got worse every month since August." in body   # 4 months of data: "since"
    assert "highest since August. It has improved every month since August." in body
    assert "Shipments went up to 73 in November, from 68 in October." in body     # neutral: grey, not judged
    assert "Other numbers" in body
    assert "· 1 of 4 numbers match Power BI</p>" in body                     # hidden not counted
    assert ("  * Falling – 12. Worse. Falling went down to 12 in November, from 20 in October. That's the lowest since "
            "August. It has got worse every month since August. What to do: Check the opening hours.") in text
    assert "  * Shipments – 73. Shipments went up to 73 in November, from 68 in October. That's the highest since August." in text
    assert "  - Flat – 10. About the same. Flat stayed about the same at 10, close to 10 in October." in text
    assert "Pilot" not in msg["Subject"] and "Pilot" not in body


def test_same_month_last_year_only_when_it_has_data(settings):
    keys = [f"2025-{m:02d}" for m in range(11, 13)] + [f"2026-{m:02d}" for m in range(1, 12)]
    full = [f"M{i}" for i in range(len(keys) - 2)] + ["October 2026", "November 2026"]
    data = {"months_full": full, "month_keys": keys, "depts": [{"name": "Shop", "kpis": [
        kpi("Orders", [100] + [None] * 10 + [80, 90], headline=True),
        kpi("Calls", [None] * 11 + [80, 90], headline=True)]}]}
    res = analyze_period(data, 12, 12, "prev")
    text = M.build_management_email(data, res, fb(), settings, None).get_body(("plain",)).get_content()
    assert "  * Orders – 90. Better. Orders went up to 90 in November, from 80 in October. In M0 it was 100." in text
    calls = next(line for line in text.splitlines() if line.startswith("  * Calls"))
    assert "last year" not in calls


def test_pilot_label_in_subject_and_body(data, settings):
    data["pilot"] = True
    res = analyze_period(data, 4, 4, "prev")
    msg = M.build_management_email(data, res, fb(), settings, None)
    assert msg["Subject"] == "KOC Monthly Review (pilot) – November 2026 – 3 better · 1 about the same · 1 worse than October"
    assert "Pilot – numbers being checked" in msg.get_body(("html",)).get_content()
    assert M.subject("November 2026", None) == "KOC Monthly Review – November 2026 – nothing to compare with yet"
