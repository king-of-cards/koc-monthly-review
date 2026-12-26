"""This round: the month label, the current month so far (shown, never judged or saved), "data since"
and the history words, the ✓ Checked / ⚠ Not checked badges with their "how this is counted" tooltip,
the coverage table and the numbers-to-confirm workbook."""
import json
import re
import shutil
import sqlite3
import subprocess
from datetime import date
from pathlib import Path

import pytest

from fake_http import FakeSession, ok
from koc_review.analysis.checks import coverage, coverage_markdown, coverage_table, how_text
from koc_review.analysis.dashboard import build_dashboard_data, so_far_page
from koc_review.analysis.period import history_words
from koc_review.config import load_config
from koc_review.delivery import run as R
from koc_review.delivery.confirm import HEADERS, sheet_name, write_confirm_xlsx
from koc_review.paths import REPO_DIR
from koc_review.powerbi.client import PowerBIClient
from koc_review.powerbi.fetch import (
    check_status, checked_summary, fetch_so_far, so_far_query, so_far_window, to_verify_markdown,
)
from koc_review.render.dashboard import PLACEHOLDER

from test_powerbi_fetch import WS, fetched, kpi, write_cfg  # noqa: F401  (pytest fixture)

NODE = shutil.which("node")
VIEWS = REPO_DIR / "frontend" / "src" / "views.js"
ANALYSIS = REPO_DIR / "frontend" / "src" / "analysis.js"
RUNNER = Path(__file__).parent / "js" / "render.mjs"
needs_node = pytest.mark.skipif(NODE is None, reason="node not installed")
ENV = {"FEEDBACK_PROVIDER": "rules"}


def render(tmp_path, data, opts=None):
    f = tmp_path / "page-data.json"
    f.write_text(json.dumps(data), encoding="utf-8")
    args = [NODE, str(RUNNER), str(VIEWS), str(f)] + ([json.dumps(opts)] if opts else [])
    return json.loads(subprocess.run(args, capture_output=True, text=True, encoding="utf-8", check=True).stdout)


def checked_result(result):
    """The fetch with a saved hand reading of Orders and Flat agreeing with a different Power BI measure."""
    result["readings"] = [reading(result, "Orders", 130)]
    kpi(result, "Flat")["checks"] = [{"label": "Flat card", "measure": "Flat Card", "theirs": {"2026-11": 7},
                                      "same_query": False}]
    return result


def reading(result, name, value, period="2026-11"):
    k = kpi(result, name)
    return {"kpi": k["key"], "dept": "Shop", "name": name, "period": period, "value": value,
            "source": "Main / card", "read_on": "2026-12-24", "query_sha": k["query_sha"]}


SO_FAR = {"month": "2026-12", "from": "2026-12-01", "to": "2026-12-25", "days": 25, "prev_month": "2026-11",
          "prev_from": "2026-11-01", "prev_to": "2026-11-25",
          "values": {"Shop/orders": [101, 96], "Shop/delivered": [90, 80], "Shop/delivered_pct": [0.9, 0.8333]},
          "errors": []}


# ---------- 1. the month so far ----------
def test_so_far_window():
    w = so_far_window("2026-11", date(2026, 12, 26))
    assert (w["month"], w["from"], w["to"], w["days"]) == ("2026-12", "2026-12-01", "2026-12-25", 25)
    assert (w["prev_from"], w["prev_to"]) == ("2026-11-01", "2026-11-25")
    assert so_far_window("2026-02", date(2026, 3, 31))["prev_to"] == "2026-02-28"     # clamped to February
    assert so_far_window("2026-11", date(2026, 12, 1)) is None                          # no day has passed
    assert so_far_window("2026-10", date(2026, 12, 26)) is None                         # an earlier month's report


def test_so_far_query_is_one_aggregate_per_window():
    from koc_review.config import KPI
    q = so_far_query(KPI("Orders", page="P", measure="Total Orders", date_column="D[Date]"),
                     so_far_window("2026-11", date(2026, 12, 26)))
    assert '"N", INTEGER, "Y", INTEGER, "M", INTEGER, "D", INTEGER, {{1, 2026, 12, 25}, {0, 2026, 11, 25}}' in q
    assert "VAR __end = DATE([Y], [M], [D]) + 1" in q and "ADDCOLUMNS(" in q
    assert "CALCULATE([Total Orders], 'D'[Date] >= __start, 'D'[Date] < __end)" in q


def test_fetch_so_far_with_a_fake_client(tmp_path, fetched):
    result, _ = fetched
    cfg = write_cfg(tmp_path)
    seen = []

    def handler(body):
        dax = body["queries"][0]["query"]
        seen.append(dax)
        assert "__days" in dax                                  # only the so-far window query
        val = {"[Total Orders]": (40, 50), "[Delivered Orders]": (30, 45), "[Flat Measure]": (7, 7)}
        for m, (cur, prev) in val.items():
            if m in dax:
                return ok({"results": [{"tables": [{"rows": [{"[N]": 1, "[Value]": cur}, {"[N]": 0, "[Value]": prev}]}]}]})
        if "[Broken Measure]" in dax:
            return ok({"results": [{"tables": [{"rows": []}]}]})
        return ok({"results": [{"tables": [{"rows": []}]}]})
    client = PowerBIClient(lambda: "tok", sleep=lambda s: None, session=FakeSession(
        {("POST", f"/groups/{WS}/datasets/d1/executeQueries"): handler}))
    sf = fetch_so_far(client, WS, cfg, result, today=date(2026, 12, 26))
    assert sf["to"] == "2026-12-25" and sf["prev_to"] == "2026-11-25"
    assert sf["values"]["Shop/orders"] == [40, 50]
    assert sf["values"]["Shop/delivered_pct"] == pytest.approx([0.75, 0.9])   # worked out from its parts
    assert "Shop/delivered" not in sf["values"]                                # hidden helper not shown
    assert not any("Attendance" in k for k in sf["values"])                     # no source: not asked
    assert all("__days" in q for q in seen)
    assert fetch_so_far(client, WS, cfg, result, today=date(2027, 1, 5)) is None  # Nov is no longer the last month


def test_partial_month_is_never_saved_to_history_or_judged(tmp_path, fetched):
    result, _ = fetched
    res = json.loads(json.dumps(result))
    res["so_far"] = SO_FAR
    tpl = tmp_path / "index.html"
    tpl.write_text(f"<html><head></head><body>{PLACEHOLDER}</body></html>", encoding="utf-8")
    out = tmp_path / "output"
    rr = R.run_monthly("2026-11", no_email=True, out_dir=out, template=tpl, config=write_cfg(tmp_path), env=ENV,
                       fetcher=lambda m, c: json.loads(json.dumps(res)))
    assert rr.code in (R.OK, R.PARTIAL)
    hist = out / "history"
    assert sorted(p.name for p in hist.glob("*.json")) == ["2026-11.json"]          # no December run
    snap = (hist / "2026-11.json").read_text(encoding="utf-8")
    sd = json.loads(snap)["data"]
    assert "so_far" not in snap and "December" not in snap and sd["month_keys"][-1] == "2026-11"
    assert "2026-12" not in sd["month_keys"] and "1–25 Dec" not in snap
    months = [r[0] for r in sqlite3.connect(hist / "koc_review.db").execute("SELECT month FROM runs")]
    assert months == ["2026-11"]
    page = rr.dashboard.read_text(encoding="utf-8")
    assert '"so_far": {"month": "2026-12"' in page and '"range": "1–25 Dec"' in page
    log = rr.log_file.read_text(encoding="utf-8")
    assert "December 2026 so far (1–25 Dec): 3 numbers shown, not judged and not saved" in log
    # the written feedback and the email describe November only


@needs_node
def test_so_far_view_shows_numbers_only(tmp_path, fetched):
    result, _ = fetched
    data = build_dashboard_data(result, write_cfg(tmp_path), with_feedback=True)
    next(k for k in data["depts"][0]["kpis"] if k["name"] == "Orders")["headline"] = True
    data["so_far"] = so_far_page(SO_FAR, data)
    assert data["so_far"]["as_of"] == "25 Dec" and data["so_far"]["prev_range"] == "1–25 Nov"
    out = render(tmp_path, data, {"month": "sofar"})
    html = out["html"]
    assert out["months"][0] == {"value": "sofar", "label": "December 2026 – so far", "sofar": True}
    assert out["months"][1]["value"] == 3                                    # the report month stays the default after it
    assert "December 2026 so far (1–25 Dec) – incomplete, not judged" in html
    assert "in the same days of November, 1–25 Nov." in html
    assert 'class="pill' not in html and "chg good" not in html and "chg bad" not in html   # no colours
    assert "in 30 seconds" not in html and "What went well" not in html                       # no feedback
    assert "better ·" not in html and "Highest" not in html and "Lowest" not in html          # no counts, no high/low
    assert "class=\"mini\"" not in html
    # the default view is still November, judged
    nov = render(tmp_path, data)["html"]
    assert "Report for November 2026 (1–30 Nov)" in nov and 'class="pill' in nov


# ---------- 3. data since and the history words ----------
def r6(first, at_high=True, trend="better"):
    return {"first": first, "trend": trend, "six": {"at_high": at_high, "at_low": not at_high, "months": 6}}


def test_history_words_fit_the_history():
    mf = [f"M{i}" for i in range(12)]
    assert history_words(r6(11), 11, mf) == "First month of data"                 # one month: never "in N months"
    assert history_words(r6(8), 11, mf) == "Highest since M8"                       # 4 months
    assert history_words(r6(7, at_high=False), 11, mf) == "Lowest since M7"         # 5 months
    assert history_words(r6(6), 11, mf) == "Highest in 6 months"                    # 6 months
    assert history_words(r6(0), 11, mf) == "Highest in 6 months"
    assert history_words(r6(0, trend=None), 11, mf) is None                         # not judged
    assert history_words(r6(11), 11, mf, housekeeping=True) is None
    assert history_words({"first": None}, 11, mf) is None


@needs_node
def test_history_words_js_matches_python(tmp_path):
    mf = [f"M{i}" for i in range(12)]
    cases = [(r6(11), 11), (r6(8), 11), (r6(7, at_high=False), 11), (r6(6), 11), (r6(0, trend=None), 11),
             ({"first": None}, 11)]
    script = (f"import {{ historyWords }} from {json.dumps(ANALYSIS.as_uri())};"
              f"const cases = {json.dumps(cases)}; const mf = {json.dumps(mf)};"
              "process.stdout.write(JSON.stringify(cases.map(([r, b]) => historyWords(r, b, mf))));")
    got = json.loads(subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True,
                                    encoding="utf-8", check=True).stdout)
    assert got == [history_words(r, b, mf) for r, b in cases]


@needs_node
def test_data_since_under_each_department(tmp_path, fetched):
    result, _ = fetched
    data = build_dashboard_data(result, write_cfg(tmp_path), with_feedback=False)
    html = render(tmp_path, data)["html"]
    assert '<div class="since">Data since August 2026 (4 months)</div>' in html
    assert "the highest since August." in html and "highest in 6 months" not in html   # Orders: 4 months of data
    one = render(tmp_path, data, {"month": 0})["html"]                                 # the first month
    assert "Data since August 2026 (first month of data)" in one and "This is the first month we have figures for." in one
    assert not re.search(r"(highest|lowest) in \d+ months", one, re.I)


def test_rising_streaks_only_count_months_with_data():
    from koc_review.analysis.period import momentum
    k = {"dir": "higher", "values": [None, None, 5, 6, 7], "combine": "sum", "judged": True}
    m = momentum(k, 4)
    assert m is None or m["months"] <= 3


# ---------- 4. checked badges and tooltips ----------
def test_badge_counts_match_verify_md(tmp_path, fetched):
    result = checked_result(fetched[0])
    n, m = checked_summary(check_status(result))
    assert (n, m) == (2, 8)                       # Orders (☑), Flat (card) of 8 shown (7 Shop + 1 Missing)
    md = to_verify_markdown(result)
    assert f"**{n} of {m} numbers match Power BI**" in md
    data = build_dashboard_data(result, write_cfg(tmp_path), with_feedback=False)
    assert data["checked"] == [n, m]
    ks = [k for d in data["depts"] for k in d["kpis"]]
    assert sum(k["checked"] for k in ks) == n and len(ks) == m
    flat = next(k for k in ks if k["name"] == "Flat")
    assert flat["basis"] == 'a second Power BI source agrees: "Flat card" (7)'
    late = next(k for k in ks if k["name"] == "Late")
    assert late["why"] == "no Nov 2026 value to compare"
    pct = next(k for k in ks if k["name"] == "Delivered %")
    assert pct["why"] == "worked out from Delivered, which is not checked"
    att = next(k for k in ks if k["name"] == "Attendance %")
    assert att["why"] == "no data source yet"


@needs_node
def test_every_number_has_a_badge_and_a_tooltip(tmp_path, fetched):
    result = checked_result(fetched[0])
    data = build_dashboard_data(result, write_cfg(tmp_path), with_feedback=False)
    for d in data["depts"]:                       # show every number as a headline tile, so all are on the page
        for k in d["kpis"]:
            k["headline"] = True
    html = render(tmp_path, data)["html"]
    ks = [k for d in data["depts"] for k in d["kpis"]]
    assert all(k["how"] for k in ks)
    for k in ks:
        assert f'aria-label="How {k["name"]} is counted"' in html, k["name"]
    assert html.count('<span class="ck ok" title=') == 2
    assert html.count('<span class="ck no" title=') == len(ks) - 2
    assert "2 of 8 numbers match Power BI" in html
    assert "Generated " in html and "Covers the last complete month" in html


def test_how_text_has_the_period_and_the_status_date():
    cfg = load_config()
    d = next(d for d in cfg.departments if any(k.key == "logistics_delivery_days" for k in d.kpis))
    k = next(k for k in d.kpis if k.key == "logistics_delivery_days")
    assert how_text(k, d, "2026-11", date(2026, 12, 26)) == \
        "Average days from booking to delivery for shipments booked in November 2026; delivery status as of 26 Dec 2026."
    # every shown KPI of the real config has a line naming its period
    for d in cfg.departments:
        for k in d.kpis:
            if not k.hidden:
                t = how_text(k, d, "2026-11", date(2026, 12, 26))
                assert t.endswith(".") and ("November 2026" in t or "30 Nov 2026" in t or "26 Dec 2026" in t), (k.name, t)


# ---------- 5. numbers to confirm ----------
def test_confirm_workbook(tmp_path, fetched):
    from openpyxl import load_workbook
    result = checked_result(fetched[0])
    data = build_dashboard_data(result, write_cfg(tmp_path), with_feedback=False)
    p = write_confirm_xlsx(data, tmp_path)
    assert p == tmp_path / "confirm" / "2026-11-numbers-to-confirm.xlsx" and p.exists()
    wb = load_workbook(p)
    assert wb.sheetnames == ["Shop", "Missing"]
    ws = wb["Shop"]
    head = [c.value for c in ws[1]]
    assert head == [h.format(month="November 2026") for h in HEADERS]
    assert head[-3:] == ["Correct? (Y/N)", "Right value", "Comments"]
    names = [r[0].value for r in ws.iter_rows(min_row=2)]
    assert "Orders" not in names and "Flat" not in names                     # checked: not asked
    assert set(names) == {"Delivered %", "Broken", "Broken %", "Late", "Attendance %"}
    row = next(r for r in ws.iter_rows(min_row=2) if r[0].value == "Delivered %")
    assert row[1].value == "delivered_pct" and row[2].value == "90.0%" and "worked out as Delivered ÷ Orders" in row[3].value
    assert row[4].value == "worked out from Delivered, which is not checked"
    assert all(c.value in (None, "") for c in row[7:])                        # left for the department head
    assert sheet_name("Production Workflow: Orders [new] and more", set()) == "Production Workflow- Orders -ne"   # 31 characters


def test_run_writes_the_workbook_and_the_coverage(tmp_path, fetched):
    result, _ = fetched
    tpl = tmp_path / "index.html"
    tpl.write_text(f"<html><head></head><body>{PLACEHOLDER}</body></html>", encoding="utf-8")
    out = tmp_path / "output"
    rr = R.run_monthly("2026-11", no_email=True, out_dir=out, template=tpl, config=write_cfg(tmp_path), env=ENV,
                       fetcher=lambda m, c: json.loads(json.dumps(result)))
    assert rr.confirm_file == out / "confirm" / "2026-11-numbers-to-confirm.xlsx" and rr.confirm_file.exists()
    log = rr.log_file.read_text(encoding="utf-8")
    assert f"Numbers to confirm: {rr.confirm_file}" in log
    assert "0 of 8 numbers match Power BI (confirmed independently)" in log
    assert re.search(r"Shop report\s+Shop\s+Orders\s+Aug 2026\s+4\s+none", log)
    assert (out / "coverage" / "2026-11-coverage.md").exists()


def test_coverage_rows_and_table(fetched):
    result, _ = fetched
    rows = coverage(result)
    late = next(r for r in rows if r["kpi"] == "Late")
    assert (late["first"], late["months"], late["gaps"]) == ("Aug 2026", 2, ["Oct 2026", "Nov 2026"])
    att = next(r for r in rows if r["kpi"] == "Attendance %")
    assert att["first"] is None and att["note"] == "no data source yet"
    lines = coverage_table(rows)
    assert lines[0].startswith("Report") and "First month" in lines[0] and "Gaps" in lines[0]
    md = coverage_markdown(rows, "2026-11")
    assert "| Shop report | Shop | Aug 2026 | 4 |" in md


def test_a_ratio_is_checked_when_both_parts_are(tmp_path, fetched):
    result = checked_result(fetched[0])
    result["readings"].append(reading(result, "Delivered", 117))  # the hidden numerator, read by hand
    st = check_status(result)
    assert st[("Shop", "delivered_pct")]["checked"]
    assert st[("Shop", "delivered_pct")]["basis"] == "worked out from Delivered and Orders, both match Power BI"
    assert checked_summary(st) == (3, 8)
    kpi(result, "Orders")["checks"] = [{"label": "Orders card", "measure": "C", "theirs": {"2026-11": 200},
                                        "same_query": False}]
    st = check_status(result)                                      # a mismatch on a part un-checks both
    assert not st[("Shop", "orders")]["checked"] and not st[("Shop", "delivered_pct")]["checked"]
    assert st[("Shop", "delivered_pct")]["why"] == "worked out from Orders, which is not checked"


def test_the_workbook_has_the_exact_dax(tmp_path, fetched):
    from openpyxl import load_workbook
    cfg = write_cfg(tmp_path)
    data = build_dashboard_data(fetched[0], cfg, with_feedback=False)
    p = write_confirm_xlsx(data, tmp_path, cfg)
    ws = load_workbook(p)["Shop"]
    late = next(r for r in ws.iter_rows(min_row=2) if r[0].value == "Late")
    assert late[5].value == "AVERAGE(Jobs[Delay]); by Jobs[Day] (date column guessed)"
    assert "AVERAGE('Jobs'[Delay])" in late[6].value and "{2026, 11}" in late[6].value
    pct = next(r for r in ws.iter_rows(min_row=2) if r[0].value == "Delivered %")
    assert "-- numerator: Delivered" in pct[6].value and "[Delivered Orders]" in pct[6].value


def test_real_config_workbook_lists_order_delay_with_its_dax():
    from koc_review.delivery.confirm import exact_dax
    cfg = load_config()
    q = exact_dax(cfg, "Production Workflow", "production_order_delay_days", "2026-11")
    # fixed: the report's [Day Difference] is today minus the order date (the order's age), not a delay
    assert "Day Difference" not in q and "DATEDIFF(order_line_items[order_date], order_line_items[Created date only], DAY)" in q
    assert "'order_line_items'[order_date] >= __start" in q
    hr = next(d for d in cfg.departments if d.name == "HR")
    k = next(k for k in hr.kpis if k.key == "hr_headcount")
    assert how_text(k, hr, "2026-11", date(2026, 12, 26)).endswith("as of 30 Nov 2026.")
    assert "26 Dec" not in how_text(k, hr, "2026-11", date(2026, 12, 26))
