import json
import textwrap
from datetime import date

import pytest

from fake_http import FakeResponse, FakeSession, ok
from koc_review.config import Breakdown, ColumnSource, Filter, KPI, load_config
from koc_review.powerbi.client import PowerBIClient
from koc_review.powerbi.fetch import (
    breakdown_query, describe_source, fetch, filter_dax, kpi_query, last_full_month, month_list, save,
    to_markdown,
)

WS = "ws1"
MONTHS = month_list("2026-11", 4)   # Aug - Nov 2026


def test_month_list():
    assert month_list("2026-11", 25)[0] == "2024-11" and month_list("2026-11", 25)[-1] == "2026-11"
    assert month_list("2026-02", 3) == ["2025-12", "2026-01", "2026-02"]
    with pytest.raises(ValueError):
        month_list("2026-13", 3)


def test_last_full_month():
    assert last_full_month(date(2026, 12, 18)) == "2026-11"
    assert last_full_month(date(2027, 1, 3)) == "2026-12"


def test_kpi_query_measure_by_month():
    k = KPI("Orders", measure="Total Orders", page="P", date_column="Date Dimension[Date]")
    q = kpi_query(k, ["2026-10", "2026-11"])
    assert 'DATATABLE("Y", INTEGER, "M", INTEGER, {{2026, 10}, {2026, 11}})' in q
    assert "ADDCOLUMNS(\n    __months," in q
    assert ("RETURN CALCULATE([Total Orders], 'Date Dimension'[Date] >= __start, "
            "'Date Dimension'[Date] < __end)") in q


def test_kpi_query_column_filters_quoting_and_snapshot():
    k = KPI("Pending", page="P", column=ColumnSource("Photographer's data", "count_rows"),
            filters=[Filter("Photographer's data[status]", "eq", 'IN "PROGRESS"'),
                     Filter("Photographer's data[Matter]", "not_blank"),
                     Filter("Photographer's data[n]", "in", [1, 2])],
            date_column="Photographer's data[created]", date_filter="up_to_month_end")
    q = kpi_query(k, MONTHS)
    assert "COUNTROWS('Photographer''s data')" in q
    assert """'Photographer''s data'[status] = "IN ""PROGRESS\"\"""" in q
    assert "LEN('Photographer''s data'[Matter]) > 0" in q
    assert "'Photographer''s data'[n] IN {1, 2}" in q
    assert "'Photographer''s data'[created] < __end" in q and ">= __start" not in q


def test_kpi_query_aggregations_and_bracket_escape():
    q = kpi_query(KPI("A", page="P", column=ColumnSource("T", "average", "Duration (mins)"),
                      date_column="T[D]"), MONTHS)
    assert "AVERAGE('T'[Duration (mins)])" in q
    assert "DISTINCTCOUNT('T'[x])" in kpi_query(
        KPI("B", page="P", column=ColumnSource("T", "distinct_count", "x"), date_column="T[D]"), MONTHS)
    assert "[Odd]]name]" in kpi_query(KPI("C", page="P", measure="Odd]name", date_column="T[D]"), MONTHS)


def test_breakdown_query_groups_inside_each_month():
    b = Breakdown("Sales by branch", "B", "order_order[Branch]",
                  column=ColumnSource("order_order", "sum", "grand_total"), date_column="order_order[Created Date]")
    q = breakdown_query(b, MONTHS)
    assert "GENERATE(\n    __months," in q
    assert "CALCULATETABLE(VALUES('order_order'[Branch]), 'order_order'[Created Date] >= __start" in q
    assert '"Value", CALCULATE(SUM(\'order_order\'[grand_total]),' in q
    assert "NOT ISBLANK([Value])" in q


def test_every_real_query_is_an_aggregate_by_month():
    """Never row-level data: each query only evaluates a months table with aggregated values."""
    for d in load_config().departments:
        for k in d.kpis:
            if k.measure or k.column:
                q = kpi_query(k, MONTHS)
                assert q.splitlines()[2:4] == ["EVALUATE", "ADDCOLUMNS("], k.name
                assert "CALCULATE(" in q
        for b in d.breakdowns:
            q = breakdown_query(b, MONTHS)
            assert q.splitlines()[2:4] == ["EVALUATE", "GENERATE("]
            assert "VALUES(" in q and "SELECTCOLUMNS" not in q


def test_describe_source():
    assert describe_source("Total Orders", None, []) == "measure [Total Orders]"
    assert describe_source(None, ColumnSource("MASTER", "count_rows"), [Filter("MASTER[Type]", "eq", "x")]) == \
        'COUNTROWS(MASTER) where MASTER[Type] = "x"'


# ---------- fetch with mocked HTTP ----------
def write_cfg(tmp_path):
    p = tmp_path / "kpis.yaml"
    p.write_text(textwrap.dedent("""\
        departments:
        - name: Shop
          report: Shop report
          date_column: "Dates[Date]"
          kpis:
          - {name: Orders, page: Main, measure: Total Orders}
          - {name: Delivered %, page: Main, format: percent, ratio: {numerator: Delivered, denominator: Orders}}
          - {name: Delivered, measure: Delivered Orders, hidden: true}
          - {name: Broken, page: Main, measure: Broken Measure}
          - {name: Broken %, page: Main, format: percent, ratio: {numerator: Broken, denominator: Orders}}
          - {name: Late, page: Delay, column: {table: Jobs, column: Delay, agg: average}, format: days,
             combine: average, direction: lower, date_column: "Jobs[Day]", date_guessed: true}
          - {name: Flat, page: Delay, measure: Flat Measure}
          - {name: Attendance %, page: Main, format: percent, unavailable: true, confirm: true, note: none yet}
          breakdowns:
          - {name: Orders by branch, page: Branches, by: "Orders[Branch]", measure: Total Orders, top: 2}
          page_notes:
          - {page: Raw, note: "raw data, no KPI", confirm: true}
        - name: Missing
          report: Not in workspace
          date_column: "D[Date]"
          kpis:
          - {name: X, page: P, measure: M}
        """), encoding="utf-8")
    return load_config(p)


def month_rows(values):
    return {"results": [{"tables": [{"rows": [
        {"[Y]": int(m[:4]), "[M]": int(m[5:]), "[Value]": v} for m, v in zip(MONTHS, values) if v is not None]}]}]}


def handler(body):
    dax = body["queries"][0]["query"]
    if "GENERATE(" in dax:
        rows = [{"[Y]": 2026, "[M]": 11, "Orders[Branch]": b, "[Value]": v}
                for b, v in (("North", 50), ("South", 30), ("East", 20))]
        rows.append({"[Y]": 2026, "[M]": 10, "Orders[Branch]": "North", "[Value]": 45})
        return ok({"results": [{"tables": [{"rows": rows}]}]})
    if "[Total Orders]" in dax:
        return ok(month_rows([100, 110, 120, 130]))
    if "[Delivered Orders]" in dax:
        return ok(month_rows([90, 99, 96, 117]))
    if "[Broken Measure]" in dax:
        return FakeResponse(400, {"error": {"code": "DatasetExecuteQueriesError", "pbi.error": {
            "details": [{"detail": {"value": "Column 'X' cannot be found."}}]}}})
    if "AVERAGE('Jobs'[Delay])" in dax:
        return ok(month_rows([2.5, 3.0, None, None]))
    if "[Flat Measure]" in dax:
        return ok(month_rows([7, 7, 7, 7]))
    raise AssertionError(f"unexpected query: {dax}")


@pytest.fixture
def fetched(tmp_path):
    cfg = write_cfg(tmp_path)
    session = FakeSession({
        ("GET", f"/groups/{WS}/reports"): ok({"value": [{"id": "r1", "name": "Shop report", "datasetId": "d1"}]}),
        ("POST", f"/groups/{WS}/datasets/d1/executeQueries"): handler,
    })
    client = PowerBIClient(lambda: "tok", session=session, sleep=lambda s: None)
    return fetch(client, WS, cfg, "2026-11", 4), session


def kpi(result, name, dept="Shop"):
    d = next(d for d in result["departments"] if d["name"] == dept)
    return next(k for k in d["kpis"] if k["name"] == name)


def test_fetch_values_and_ratios(fetched):
    result, _ = fetched
    assert result["months"] == ["2026-08", "2026-09", "2026-10", "2026-11"]
    assert kpi(result, "Orders")["values"] == [100, 110, 120, 130]
    d = kpi(result, "Delivered %")
    assert d["values"] == pytest.approx([0.9, 0.9, 0.8, 0.9])
    assert d["numerator"] == [90, 99, 96, 117] and d["denominator"] == [100, 110, 120, 130]
    assert d["source"] == "ratio: Delivered ÷ Orders" and d["error"] is None


def test_one_failing_kpi_does_not_stop_the_others(fetched):
    result, _ = fetched
    assert "Column 'X' cannot be found." in kpi(result, "Broken")["error"]
    assert kpi(result, "Broken %")["error"] == "can't compute: Broken failed"
    assert kpi(result, "Late")["values"] == [2.5, 3.0, None, None]


def test_warnings(fetched):
    result, _ = fetched
    assert kpi(result, "Late")["warnings"] == ["blank in 2026-10, 2026-11"]
    assert kpi(result, "Flat")["warnings"] == ["same value every month: the date filter may not reach this measure"]
    att = kpi(result, "Attendance %")
    assert att["values"] is None and att["error"] is None and att["source"] == "no source yet"


def test_unavailable_and_missing_report(fetched):
    result, session = fetched
    missing = next(d for d in result["departments"] if d["name"] == "Missing")
    assert "not found in the workspace" in missing["error"] and "not found" in missing["kpis"][0]["error"]
    # the unavailable KPI and the ratios are never queried; only reads and executeQueries
    assert session.count("POST", "executeQueries") == 6
    assert {c["method"] for c in session.calls} == {"GET", "POST"}


def test_breakdowns(fetched):
    result, _ = fetched
    b = result["departments"][0]["breakdowns"][0]
    assert {"month": "2026-11", "key": "North", "value": 50.0} in b["rows"]
    assert b["error"] is None and b["warnings"] == []


def test_markdown_and_files(fetched, tmp_path):
    result, _ = fetched
    j, m = save(result, tmp_path / "fetch")
    assert j.name == "2026-11.json" and json.loads(j.read_text(encoding="utf-8"))["end"] == "2026-11"
    md = m.read_text(encoding="utf-8")
    assert "| Department | Page | KPI | Sep 2026 | Oct 2026 | Nov 2026 | Source | Date column | Issues |" in md
    assert "| Shop | Main | Orders | 110 | 120 | 130 | measure [Total Orders] | Dates[Date] |  |" in md
    assert "| Shop | Main | Delivered % | 90.0% | 80.0% | 90.0% | ratio: Delivered ÷ Orders | — |" in md
    assert "| Shop | Delay | Late | 3.0 days | — | — |" in md and "Jobs[Day] (guessed)" in md
    assert "Delivered _(helper)_" in md
    assert "## Errors (3)" in md          # Broken, Broken %, Missing / X
    assert "- Shop / Late: blank in 2026-10, 2026-11" in md
    assert "## Guessed date column (1)" in md
    assert "- North: 50\n- South: 30\n- … 1 more" in md
    assert "- Shop / Raw: raw data, no KPI (to confirm)" in md
    assert "to confirm: none yet" in md


def test_markdown_handles_breakdown_error():
    result = {"generated": "t", "months": MONTHS, "end": "2026-11", "departments": [{
        "name": "D", "kpis": [], "page_notes": [], "breakdowns": [{
            "name": "B", "page": "P", "source": "s", "by": "T[c]", "error": "boom", "rows": None,
            "warnings": [], "format": "number", "top": 3}]}]}
    assert "- ERROR: boom" in to_markdown(result)


def test_verify_checklist_headline_kpis_and_alternative():
    from koc_review.powerbi.fetch import to_verify_markdown

    def k(name, page, values, **kw):
        return {"name": name, "key": kw.get("key", name), "page": page, "format": kw.get("format", "number"), "values": values,
                "error": kw.get("error"), "hidden": kw.get("hidden", False), "unavailable": False,
                "alternative_to": kw.get("alternative_to", ""), "date_column": kw.get("date_column", "D[Date]"),
                "date_filter": "in_month", "date_guessed": kw.get("guessed", False),
                "filters": kw.get("filters", [])}
    result = {"months": MONTHS, "departments": [{
        "name": "POS", "report": "POS report", "page_notes": [],
        "kpis": [k("Store Sales", "Main", [1, 2, 3, 400000], format="currency", guessed=True),
                 k("Bills", "Main", [1, 2, 3, 532]),
                 k("AOV", "Main", [1, 2, 3, 900], format="currency"),        # third on the page: left out
                 k("Store Sales (store orders)", "", [1, 2, 3, 390000], format="currency", hidden=True,
                   alternative_to="Store Sales"),      # alternative_to holds the other KPI's key
                 k("Walk-ins", "Over view ", [1, 2, 3, None]),
                 k("Broken", "Alert", None, error="boom", filters=['T[x] = "y"'])],
        "breakdowns": [{"name": "Sales by branch", "page": "Branches", "format": "currency", "error": None,
                        "date_column": "O[Created]", "date_guessed": True,
                        "rows": [{"month": "2026-11", "key": "Nakoda", "value": 6335253.0},
                                 {"month": "2026-11", "key": "HSR", "value": 1722825.0},
                                 {"month": "2026-11", "key": "Small", "value": 5.0}]}]}]}
    md = to_verify_markdown(result)
    assert "# Check against Power BI — Nov 2026" in md
    assert "| ☐ | POS report | Main | Store Sales | ₹4,00,000 |  | D[Date] = Nov 2026 (date column guessed) |" in md
    assert "| ☐ | POS report | Main | Store Sales (store orders) (alternative) | ₹3,90,000 |  |" in md
    assert "| Bills | 532 |" in md and "AOV" not in md.split("## Matches Power BI")[0]
    assert "| Walk-ins | no data |" in md                    # missing stays "no data", never 0
    assert '| Broken | error |  | D[Date] = Nov 2026; T[x] = "y" |' in md
    assert "Sales by branch: Nakoda | ₹63,35,253 |" in md and "Sales by branch: HSR" in md and "Small" not in md


def test_not_in_filter_and_snapshot_query():
    f = Filter("wf[status]", "not_in", ["CANCELLED", "COMPLETED"])
    assert filter_dax(f) == """NOT 'wf'[status] IN {"CANCELLED", "COMPLETED"}"""
    k = KPI(name="Pending", page="P", column=ColumnSource("Jobs", "count_rows"), filters=[f],
            date_filter="snapshot", combine="last")
    q = kpi_query(k, ["2026-11"])
    assert "__start" not in q.split("RETURN")[1] and 'NOT \'wf\'[status] IN' in q
    assert '{{2026, 11}}' in q


def test_snapshot_kpi_is_recorded_for_the_last_month_only():
    from koc_review.config import Department
    from koc_review.powerbi.fetch import fetch_department
    k = KPI(name="Pending", page="P", column=ColumnSource("Jobs", "count_rows"), date_filter="snapshot",
            combine="last", verified=False)
    calls = []

    class C:
        def execute_query(self, ws, ds, dax, name):
            calls.append(dax)
            return [{"Y": 2026, "M": 11, "Value": 30}]
    recs, _, _ = fetch_department(C(), "w", "d", "D", Department("D", "R", kpis=[k]), ["2026-09", "2026-10", "2026-11"],
                                  today=date(2026, 12, 2))
    assert recs[0]["values"] == [None, None, 30.0] and recs[0]["warnings"] == []
    assert len(calls) == 1 and "{2026, 9}" not in calls[0]


def test_blank_leading_zeros():
    from koc_review.powerbi.fetch import blank_leading_zeros
    assert blank_leading_zeros([None, 0.0, 0.0, 0.16, 0.0, 0.2]) == ([None, None, None, 0.16, 0.0, 0.2], 2)
    assert blank_leading_zeros([None, None]) == ([None, None], 0)
    assert blank_leading_zeros([0.0, 0.0]) == ([None, None], 2)


def test_only_percent_kpis_lose_their_leading_zeros():
    from koc_review.config import Department
    from koc_review.powerbi.fetch import fetch_department
    pct = KPI(name="GMB conv%", page="P", measure="Conv", format="percent", combine="average",
              date_column="D[Date]")
    cnt = KPI(name="On Notice", page="P", measure="Notice", date_column="D[Date]")

    class C:
        def execute_query(self, ws, ds, dax, name):
            return [{"Y": 2026, "M": m, "Value": v} for m, v in ((9, 0), (10, 0), (11, 0.16 if "Conv" in dax else 1))]
    recs, _, _ = fetch_department(C(), "w", "d", "D", Department("D", "R", kpis=[pct, cnt]),
                               ["2026-09", "2026-10", "2026-11"])
    assert recs[0]["values"] == [None, None, 0.16]
    assert "2 leading 0% month(s) before the first real value treated as no data" in recs[0]["warnings"]
    assert recs[1]["values"] == [0.0, 0.0, 1.0]   # a zero count can be real


# ---------- segments (per branch, per executive, ...) ----------
def seg_cfg(tmp_path):
    p = tmp_path / "seg.yaml"
    p.write_text(textwrap.dedent("""\
        departments:
        - name: Store
          report: Store report
          date_column: "Dates[Date]"
          kpis:
          - {name: Orders, key: store_orders, page: Main, measure: Total order count,
             check: {page: Over view, label: Orders (monthly table), measure: Order lines count}}
          segments:
          - key: staff
            name: Staff
            page: Exec
            by: "I[Attended by]"
            people: true
            sort_by: attended
            rank_by: rate
            columns:
            - {key: attended, name: Customers attended, column: {table: I, column: customer_id, agg: distinct_count}}
            - {key: ordered, name: Customers who ordered, measure: Converted}
            - {key: rate, name: Conversion rate, format: percent, measure: Executive conv %, same_as: [ordered, attended]}
          - key: sources
            name: Where customers come from
            page: Main
            by: "C[referral_source]"
            top: 2
            others: Other answers
            blank_label: (not filled in)
            sort_by: walkins
            columns:
            - {key: walkins, name: Walk-ins, measure: Gross walkins}
            - {key: ordered, name: Ordered, measure: Converted}
            - {key: rate, name: Conversion, format: percent, ratio: [ordered, walkins]}
        """), encoding="utf-8")
    return load_config(p)


def seg_handler(body):
    dax = body["queries"][0]["query"]
    if "GENERATE(" in dax and "Attended by" in dax:
        return ok({"results": [{"tables": [{"rows": [
            {"[Y]": 2026, "[M]": 11, "I[Attended by]": "Asha", "[c_attended]": 10, "[c_ordered]": 4, "[c_rate]": 0.4},
            {"[Y]": 2026, "[M]": 11, "I[Attended by]": "Ravi", "[c_attended]": 20, "[c_ordered]": 5, "[c_rate]": 0.25},
            {"[Y]": 2026, "[M]": 11, "I[Attended by]": None, "[c_attended]": 2, "[c_ordered]": 1, "[c_rate]": 0.5},
            {"[Y]": 2026, "[M]": 11, "I[Attended by]": "", "[c_attended]": 2, "[c_ordered]": 0, "[c_rate]": 0.0},
        ]}]}]})
    if "GENERATE(" in dax and "referral_source" in dax:
        rows = [("Google", 100, 50), ("Direct", 80, 40), ("Friend Ravi", 3, 1), ("Instagram", 10, 2), (None, 7, 1)]
        return ok({"results": [{"tables": [{"rows": [
            {"[Y]": 2026, "[M]": 11, "C[referral_source]": k, "[c_walkins]": w, "[c_ordered]": o}
            for k, w, o in rows]}]}]})
    if "[Total order count]" in dax:
        return ok(month_rows([500, 600, 700, 532]))
    if "[Order lines count]" in dax:                    # the monthly table's card, queried live
        assert "{2026, 9}, {2026, 10}, {2026, 11}" in dax and "{2026, 8}" not in dax    # last 3 months
        return ok(month_rows([None, 600, 700, 538]))
    raise AssertionError(f"unexpected query: {dax}")


@pytest.fixture
def seg_fetched(tmp_path):
    session = FakeSession({
        ("GET", f"/groups/{WS}/reports"): ok({"value": [{"id": "r1", "name": "Store report", "datasetId": "d1"}]}),
        ("POST", f"/groups/{WS}/datasets/d1/executeQueries"): seg_handler,
    })
    client = PowerBIClient(lambda: "tok", session=session, sleep=lambda s: None)
    return fetch(client, WS, seg_cfg(tmp_path), "2026-11", 4)


def test_segment_query_is_an_aggregate_per_month_and_key(tmp_path):
    from koc_review.powerbi.fetch import segment_query
    s = seg_cfg(tmp_path).departments[0].segments[0]
    q = segment_query(s, MONTHS)
    assert q.splitlines()[2:4] == ["EVALUATE", "GENERATE("]
    assert "VALUES('I'[Attended by])" in q and "SELECTCOLUMNS" not in q
    assert '"c_attended", CALCULATE(DISTINCTCOUNT(\'I\'[customer_id])' in q
    assert '"c_rate", CALCULATE([Executive conv %]' in q


def test_every_real_segment_query_is_an_aggregate():
    from koc_review.powerbi.fetch import segment_query
    for d in load_config().departments:
        for s in d.segments:
            q = segment_query(s, MONTHS)
            assert q.splitlines()[2:4] == ["EVALUATE", "GENERATE("], s.key
            assert "VALUES(" in q and "SELECTCOLUMNS" not in q and "CALCULATE(" in q


def test_segment_rows_blank_keys_merge_and_rates_are_recomputed(seg_fetched):
    staff = seg_fetched["departments"][0]["segments"][0]
    rows = {r["key"]: r["values"] for r in staff["rows"]}
    assert staff["people"] is True and staff["same_as"] == {"rate": ["ordered", "attended"]}
    assert rows["Asha"] == {"attended": 10, "ordered": 4, "rate": 0.4}
    # None and "" are one blank row; its rate is 1 / 4, not 0.5 + 0.0
    assert rows["(not filled in)"]["attended"] == 4 and rows["(not filled in)"]["rate"] == 0.25


def test_segment_top_n_rolls_the_rest_into_others(seg_fetched):
    src = seg_fetched["departments"][0]["segments"][1]
    rows = {r["key"]: r["values"] for r in src["rows"]}
    assert set(rows) == {"Google", "Direct", "Other answers", "(not filled in)"}     # free text never kept
    assert rows["Other answers"] == {"walkins": 13, "ordered": 3, "rate": 3 / 13}
    assert rows["Google"]["rate"] == 0.5


def test_verify_lists_the_orders_cross_check_and_the_staff_rate_check(seg_fetched):
    from koc_review.powerbi.fetch import cross_checks, segment_checks, to_verify_markdown
    checks = {c["month"]: c for c in cross_checks(seg_fetched)}
    assert checks["2026-11"]["result"] == "MISMATCH (ours − theirs = -6, -1.1%; over ±1 / ±0.5%)"
    assert checks["2026-10"]["result"] == "match" and checks["2026-09"]["result"] == "match"
    assert set(checks) == {"2026-09", "2026-10", "2026-11"}
    sc = [c for c in segment_checks(seg_fetched) if c["month"] == "2026-11"]
    assert sc[0]["rows"] == 3 and sc[0]["mismatches"] == 0 and sc[0]["result"] == "match"
    md = to_verify_markdown(seg_fetched)
    assert "| Store report | Over view | Orders | Orders (monthly table) | independent | Nov 2026 | 532 | 538 | MISMATCH" in md
    assert "Executive conv %" not in md or "Asha" not in md
    assert "Asha" not in md and "Ravi" not in md                 # people tables never list names here


def test_staff_rate_mismatch_never_names_the_person(seg_fetched):
    from koc_review.powerbi.fetch import segment_checks
    staff = seg_fetched["departments"][0]["segments"][0]
    for r in staff["rows"]:
        if r["key"] == "Asha":
            r["values"]["rate"] = 0.9
    c = next(c for c in segment_checks(seg_fetched) if c["month"] == "2026-11")
    assert c["mismatches"] == 1 and "Asha" not in c["result"] and c["result"].startswith("MISMATCH in 1 of 3 rows")


def test_fetch_markdown_lists_people_segments_without_names(seg_fetched, tmp_path):
    _, m = save(seg_fetched, tmp_path / "fetch")
    md = m.read_text(encoding="utf-8")
    assert "Staff" in md and "Asha" not in md and "Google" in md


def test_a_check_against_another_kpi_compares_the_last_3_months():
    from koc_review.powerbi.fetch import cross_checks, to_verify_markdown
    from koc_review.config import KPI
    from koc_review.powerbi.fetch import _kpi_record

    def k(key, name, values, checks=None):
        r = _kpi_record(KPI(name=name, key=key, page="Over view", measure="M", date_column="D[Date]",
                            hidden=checks is None))
        return r | {"values": values, "checks": checks or []}
    result = {"months": ["2026-08", "2026-09", "2026-10", "2026-11"], "end": "2026-11", "departments": [{
        "name": "Store", "report": "POS", "breakdowns": [], "segments": [], "error": None, "kpis": [
            k("cards", "Cards ordered", [1, 100, 98, 133139], [
                {"kpi": "qdb", "label": "Quantity db", "tolerance_pct": 0, "note": "gap note"},
                {"kpi": "qdb", "label": "Quantity db (2%)", "tolerance_pct": 2}]),
            k("qdb", "Cards on billed orders", [5, 100, 100, 156372])]}]}
    got = {(c["label"], c["month"]): c["result"] for c in cross_checks(result)}
    assert ("Quantity db", "2026-08") not in got                       # last 3 months only
    assert got[("Quantity db", "2026-09")] == "match"
    assert got[("Quantity db", "2026-10")] == "MISMATCH (ours − theirs = -2, -2.0%; over ±1 / ±0.5%)"
    result["departments"][0]["kpis"][0]["values"][1] = 165171                # Sep 2026, live
    result["departments"][0]["kpis"][1]["values"][1] = 165217
    small = next(c for c in cross_checks(result) if c["month"] == "2026-09" and c["label"] == "Quantity db")
    assert small["result"] == "info (ours − theirs = -46, -0.03%; within ±0.5%)"   # not "-0.0%"; drift allowed
    assert got[("Quantity db (2%)", "2026-10")] == "info (ours − theirs = -2, -2.0%; within ±2%)"
    assert got[("Quantity db (2%)", "2026-11")] == "MISMATCH (ours − theirs = -23,233, -14.9%; over ±1 / ±2%)"
    assert got[("Quantity db", "2026-11")] == "MISMATCH (ours − theirs = -23,233, -14.9%; over ±1 / ±0.5%)"
    result["departments"][0]["kpis"][1]["values"][3] = None
    assert {c["result"] for c in cross_checks(result) if c["month"] == "2026-11"} == {"no value"}
    md = to_verify_markdown(result)
    assert md.count("gap note") == 1                                  # one note, not one per month


def test_a_check_against_several_kpis_compares_with_their_sum():
    from koc_review.config import KPI
    from koc_review.powerbi.fetch import _kpi_record, cross_checks

    def k(key, values, checks=None):
        r = _kpi_record(KPI(name=key, key=key, page="Alert report", measure="M", date_column="D[Date]"))
        return r | {"values": values, "checks": checks or []}
    result = {"months": ["2026-09", "2026-10", "2026-11"], "end": "2026-11", "departments": [{
        "name": "Store", "report": "POS", "breakdowns": [], "segments": [], "error": None, "kpis": [
            k("missing", [10, 50, 46], [{"kpi": ["reason", "pending", "to_add"], "label": "sum"}]),
            k("reason", [5, 30, 38]), k("pending", [5, 10, 8]), k("to_add", [None, 11, 0])]}]}
    got = {c["month"]: c["result"] for c in cross_checks(result)}
    assert got == {"2026-09": "no value", "2026-10": "info (ours − theirs = -1, -2.0%; within ±1)", "2026-11": "match"}
