import json

import pytest

from fake_http import FakeResponse, FakeSession, err, ok, rows
from koc_review.config import load_config
from koc_review.powerbi.client import PowerBIClient
from koc_review.powerbi.discover import (
    COLUMNS_DAX, MEASURES_DAX, MEASURES_FALLBACK_DAX, TABLES_DAX, TABLES_FALLBACK_DAX,
    discover, save, to_markdown,
)

WS = "ws1"
CONFIG = load_config()
# The 8 configured reports, each on its own dataset; Logistics and Amazon share one.
REPORTS = {d.report: (f"r{i}", f"d{i}") for i, d in enumerate(CONFIG.departments)}
REPORTS["KOC Logistics"] = ("r1", "d0")


def q(dataset: str) -> str:
    return f"/groups/{WS}/datasets/{dataset}/executeQueries"


def measure(name, table="Sales", expr="SUM(Sales[Amount])", fmt="#,0"):
    return {"[ID]": 1, "[Name]": name, "[Table]": table, "[Expression]": expr, "[FormatString]": fmt,
            "[DisplayFolder]": None, "[IsHidden]": False}


def base_routes(report_list=None):
    report_list = report_list if report_list is not None else (
        [{"id": rid, "name": name, "datasetId": did, "webUrl": f"https://app.powerbi.com/{rid}"}
         for name, (rid, did) in REPORTS.items()]
        + [{"id": "rx1", "name": "POS dashboard_final", "datasetId": "dx"},
           {"id": "rx2", "name": "KOC Daily stock adding Report", "datasetId": "dx"},
           {"id": "rz", "name": "Old test report", "datasetId": "dz"}])
    routes = {
        ("GET", f"/groups/{WS}/reports"): ok({"value": report_list}),
        ("GET", f"/groups/{WS}/datasets"): ok({"value": [{"id": f"d{i}", "name": f"Dataset {i}"} for i in range(8)]}),
    }
    for rid, did in set(REPORTS.values()):
        routes[("GET", f"/groups/{WS}/reports/{rid}/pages")] = ok({"value": [
            {"name": "ReportSection1", "displayName": "Overview", "order": 0},
            {"name": "ReportSection2", "displayName": "Detail | trend", "order": 1}]})
        routes[("POST", q(did), MEASURES_DAX)] = rows(measure(f"Total {did}"), measure("On Time %", fmt="0.0%"))
        routes[("POST", q(did), TABLES_DAX)] = rows({"[Name]": "Sales", "[IsHidden]": False})
        routes[("POST", q(did), COLUMNS_DAX)] = rows({"[Table]": "Sales", "[Name]": "Amount", "[DataType]": "Decimal"},
                                                     {"[Table]": "Sales", "[Name]": "Date", "[DataType]": "DateTime"})
    return routes


def run(routes):
    session = FakeSession(routes)
    client = PowerBIClient(lambda: "tok", session=session, sleep=lambda s: None)
    return discover(client, WS, CONFIG), session


def by_dept(result, dept):
    return next(r for r in result["reports"] if r["department"] == dept)


def test_happy_path_all_8_reports():
    result, session = run(base_routes())
    assert [r["department"] for r in result["reports"]] == [d.name for d in CONFIG.departments]
    assert all(r["found"] and not r["errors"] for r in result["reports"])
    amazon = by_dept(result, "Amazon")
    assert amazon["report_id"] == "r0" and amazon["dataset_id"] == "d0" and amazon["dataset_name"] == "Dataset 0"
    assert amazon["pages"][1] == {"name": "ReportSection2", "display_name": "Detail | trend", "order": 1}
    assert amazon["measures"][1] == {"name": "On Time %", "table": "Sales", "expression": "SUM(Sales[Amount])",
                                     "format_string": "0.0%", "display_folder": None, "is_hidden": False}
    assert amazon["measures_source"] == "INFO.VIEW.MEASURES()"
    assert [c["name"] for c in amazon["columns"]] == ["Amount", "Date"]


def test_excluded_and_not_configured():
    result, session = run(base_routes())
    assert result["excluded"] == ["KOC Daily stock adding Report", "POS dashboard_final"]
    assert result["not_configured"] == ["Old test report"]
    # excluded / unconfigured reports are never opened
    assert session.count("GET", "/reports/rx1/") == session.count("GET", "/reports/rz/") == 0
    assert session.count("POST", "/datasets/dx/") == session.count("POST", "/datasets/dz/") == 0


def test_exclusion_ignores_case_and_spacing():
    # The real workspace has "POS Dashboard_Final" while kpis.yaml says "POS dashboard_final".
    routes = base_routes()
    reports = routes[("GET", f"/groups/{WS}/reports")].json()["value"]
    for r in reports:
        if r["name"] == "POS dashboard_final":
            r["name"] = "POS Dashboard_Final"
    reports += [{"id": "ry1", "name": "KOC Callyzer Analytics (1)", "datasetId": "dy"},
                {"id": "ry2", "name": "Report  usage metrics report", "datasetId": "dy"}]
    result, session = run(routes)
    assert sorted(result["excluded"]) == sorted([
        "KOC Daily stock adding Report", "POS Dashboard_Final",
        "KOC Callyzer Analytics (1)", "Report  usage metrics report"])
    assert result["not_configured"] == ["Old test report"]
    assert by_dept(result, "Sales Calls")["report_id"] == "r5"   # the real one, not the "(1)" copy
    assert session.count("GET", "/reports/ry1/") == session.count("GET", "/reports/ry2/") == 0
    assert session.count("POST", "/datasets/dy/") == 0


def test_only_reads_and_queries():
    _, session = run(base_routes())
    assert {c["method"] for c in session.calls} <= {"GET", "POST"}
    assert all(c["path"].endswith("/executeQueries") for c in session.calls if c["method"] == "POST")


def test_shared_dataset_is_queried_once():
    result, session = run(base_routes())
    assert session.count("POST", "/datasets/d0/", MEASURES_DAX) == 1
    assert by_dept(result, "Logistics")["measures"] == by_dept(result, "Amazon")["measures"]


def test_falls_back_to_info_measures():
    routes = base_routes()
    routes[("POST", q("d2"), MEASURES_DAX)] = FakeResponse(400, {"error": {"code": "DatasetExecuteQueriesError"}})
    routes[("POST", q("d2"), MEASURES_FALLBACK_DAX)] = rows(
        {"[ID]": 9, "[TableID]": 55, "[Name]": "Orders Done", "[Expression]": "COUNTROWS(Jobs)", "[FormatString]": "0"})
    routes[("POST", q("d2"), TABLES_FALLBACK_DAX)] = rows({"[ID]": 55, "[Name]": "Jobs"})
    result, _ = run(routes)
    pw = by_dept(result, "Production Workflow")
    assert pw["measures_source"] == "INFO.MEASURES()"
    assert pw["measures"][0]["name"] == "Orders Done" and pw["measures"][0]["table"] == "Jobs"
    assert pw["errors"] == []


def test_one_report_failing_does_not_stop_the_others():
    routes = base_routes()
    for dax in (MEASURES_DAX, MEASURES_FALLBACK_DAX, TABLES_DAX, COLUMNS_DAX):
        routes[("POST", q("d3"), dax)] = err(403, "PowerBINotAuthorizedException")
    routes[("GET", f"/groups/{WS}/reports/r5/pages")] = err(500, "InternalError", "boom")
    result, _ = run(routes)
    pos = by_dept(result, "Store Sales (POS)")
    assert pos["found"] and pos["pages"] and pos["measures"] == []
    assert len(pos["errors"]) == 4
    assert all("No Build permission on dataset 'Dataset 3'" in e for e in pos["errors"])
    calls = by_dept(result, "Sales Calls")
    assert calls["pages"] == [] and calls["measures"] and "pages:" in calls["errors"][0]
    others = [r for r in result["reports"] if r["department"] not in ("Store Sales (POS)", "Sales Calls")]
    assert all(r["measures"] and not r["errors"] for r in others)


def test_unexpected_exception_is_recorded_not_raised():
    routes = base_routes()
    routes[("GET", f"/groups/{WS}/reports/r4/pages")] = lambda body: (_ for _ in ()).throw(ConnectionError("reset"))
    result, _ = run(routes)
    cs = by_dept(result, "Customer Support")
    assert cs["errors"] == ["unexpected error: ConnectionError: reset"]
    assert by_dept(result, "Sales Calls")["measures"]


def test_missing_report_and_loose_name_match():
    routes = base_routes()
    reports = [r for r in routes[("GET", f"/groups/{WS}/reports")].json()["value"] if r["name"] != "HR Analytics Dashboard"]
    for r in reports:
        if r["name"] == "KOC customer support":
            r["name"] = "KOC Customer  Support"
    routes[("GET", f"/groups/{WS}/reports")] = ok({"value": reports})
    result, _ = run(routes)
    hr = by_dept(result, "HR")
    assert not hr["found"] and hr["errors"] == ["report 'HR Analytics Dashboard' not found in the workspace"]
    cs = by_dept(result, "Customer Support")
    assert cs["found"] and cs["matched_name"] == "KOC Customer  Support" and not cs["errors"]
    assert "ignoring case/spacing" in cs["notes"][0]
    assert "KOC Customer  Support" not in result["not_configured"]


def test_datasets_list_failure_is_a_workspace_error():
    routes = base_routes()
    routes[("GET", f"/groups/{WS}/datasets")] = err(403, "Unauthorized")
    result, _ = run(routes)
    assert "datasets:" in result["workspace_errors"][0]
    assert by_dept(result, "Amazon")["measures"]


def test_save_writes_json_and_markdown(tmp_path):
    routes = base_routes()
    routes[("POST", q("d3"), MEASURES_DAX)] = rows(measure("Store Sales", expr="SUMX(\n  Bills,\n  Bills[Amt] )", fmt=None))
    for dax in (TABLES_DAX, COLUMNS_DAX):
        routes[("POST", q("d3"), dax)] = err(403)
    result, _ = run(routes)
    j, m = save(result, tmp_path / "discovery")
    assert json.loads(j.read_text(encoding="utf-8"))["reports"][0]["department"] == "Amazon"
    md = m.read_text(encoding="utf-8")
    assert md.count("\n## ") == 8
    assert "## Store Sales (POS) — KOC POS Analytics Dashboard (Beta)" in md
    assert "| 1 | Detail \\| trend | `ReportSection2` |" in md          # pipes escaped in tables
    assert "`SUMX( Bills, Bills[Amt] )`" in md                          # newlines collapsed
    assert "**Errors**" in md and "tables: No Build permission" in md
    assert "Not configured (in the workspace but not in kpis.yaml): Old test report" in md


def test_markdown_shortens_long_expressions():
    routes = base_routes()
    routes[("POST", q("d0"), MEASURES_DAX)] = rows(measure("Long", expr="X" * 500))
    result, _ = run(routes)
    md = to_markdown(result)
    assert "X" * 199 + "…" in md and "X" * 200 not in md
    assert by_dept(result, "Amazon")["measures"][0]["expression"] == "X" * 500  # full text kept in JSON


def test_workspace_listing_failure_raises():
    from koc_review.powerbi.client import PowerBIAuthError
    with pytest.raises(PowerBIAuthError):
        run({("GET", f"/groups/{WS}/reports"): err(401)})
