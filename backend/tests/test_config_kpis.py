"""The KPI schema in kpis.yaml: sources, combine rules, scoring flags, validation."""
import json
import textwrap

import pytest

from koc_review.config import load_config, parse_colref
from koc_review.paths import DISCOVERY_DIR
from koc_review.powerbi.validate import check_config


def cfg_from(tmp_path, kpis: str, extra: str = ""):
    p = tmp_path / "kpis.yaml"
    p.write_text(textwrap.dedent("""\
        settings: {default_warn_pct: 7}
        departments:
        - name: D
          report: R
          date_column: "Dates[Date]"
        """) + textwrap.indent(textwrap.dedent(kpis), "  ") + textwrap.indent(textwrap.dedent(extra), "  "),
        encoding="utf-8")
    return load_config(p).departments[0]


def test_real_config_shape():
    cfg = load_config()
    assert [d.name for d in cfg.departments] == [
        "Amazon", "Logistics", "Production Workflow", "Store Sales (POS)",
        "Customer Support", "Sales Calls", "Social Media Ads", "HR"]
    assert sum(len(d.pages) for d in cfg.departments) == 31
    from koc_review.targets import scorable
    targeted = [k for d in cfg.departments for k in d.kpis if k.target is not None]
    # Every target is a baseline or agreed one, set only on KPIs that are scored.
    assert targeted
    assert all(k.target_source in ("baseline", "agreed") and k.target_basis for k in targeted)
    assert all(scorable(k) for k in targeted)


def test_prototype_kpis_come_first():
    first = {d.name: [k.name for k in d.kpis if not k.hidden][:3] for d in load_config().departments}
    assert first["Logistics"] == ["Shipments", "Avg Delivery Days", "RTO %"]
    assert first["Production Workflow"] == ["Total Orders", "Orders Completed", "In Progress"]
    assert first["Store Sales (POS)"] == ["Store Sales", "Bills", "AOV"]
    assert first["Sales Calls"] == ["Total Calls", "Connected %", "Missed Calls"]
    assert first["Social Media Ads"] == ["Ad Spend", "Leads", "Cost per Lead"]
    assert first["HR"] == ["Headcount", "Attrition %", "Attendance %"]


def test_no_measures_that_depend_on_today():
    banned = ("Current", "Previous", "Growth")
    for d in load_config().departments:
        for k in d.kpis:
            assert not (k.measure and any(b in k.measure for b in banned)), (d.name, k.name)


def test_real_config_matches_discovery():
    disc = DISCOVERY_DIR / "discovery.json"
    if not disc.exists():
        pytest.skip("no discovery.json on this machine")
    assert check_config(load_config(), json.loads(disc.read_text(encoding="utf-8"))) == []


def test_sources_and_defaults(tmp_path):
    d = cfg_from(tmp_path, """\
        kpis:
        - {name: Orders, page: P, measure: Total Orders}
        - {name: Days, page: P, column: {table: T, column: Delay, agg: average}, format: days,
           direction: lower, combine: average, date_column: "T[Created]", date_guessed: true}
        - {name: Done, page: P, column: {table: T, agg: count_rows},
           filter: [{column: "T[status]", value: COMPLETED}]}
        - {name: Rate, page: P, format: percent, ratio: {numerator: Done, denominator: [Orders, Done]}}
        - {name: Count, page: P2, measure: People, direction: neutral, combine: last}
        """)
    orders, days, done, rate, count = d.kpis
    assert orders.source_kind == "measure" and orders.date_column == "Dates[Date]"
    assert orders.combine == "sum" and orders.warn_pct == 7 and orders.scored
    assert days.column.agg == "average" and days.date_guessed and not days.higher_is_better
    assert done.filters[0].column == "T[status]" and done.filters[0].op == "eq"
    assert rate.combine == "ratio" and rate.ratio.denominator == ["Orders", "Done"]
    assert rate.date_column is None and not rate.date_guessed
    assert not count.scored  # neutral
    assert d.pages == ["P", "P2"]


def test_hidden_info_and_unavailable_are_not_scored(tmp_path):
    d = cfg_from(tmp_path, """\
        kpis:
        - {name: Helper, measure: X, hidden: true}
        - {name: Info, page: P, measure: Y, info_only: true}
        - {name: Missing, page: P, unavailable: true, confirm: true, note: no source}
        """)
    assert [k.scored for k in d.kpis] == [False, False, False]
    assert d.kpis[2].confirm and d.kpis[2].date_column is None
    assert d.pages == ["P"]


def test_breakdowns_and_page_notes(tmp_path):
    d = cfg_from(tmp_path, "kpis: []\n", """\
        breakdowns:
        - {name: Sales by branch, page: B, by: "Orders[Branch]",
           column: {table: Orders, column: total, agg: sum}, format: currency, top: 10}
        page_notes:
        - {page: Raw, note: "raw data, no KPI", confirm: true}
        """)
    b = d.breakdowns[0]
    assert (b.by, b.top, b.date_column, b.format) == ("Orders[Branch]", 10, "Dates[Date]", "currency")
    assert d.page_notes[0].confirm and d.pages == ["B", "Raw"]


@pytest.mark.parametrize("kpi,error", [
    ("{name: A, page: P}", "exactly one of measure / column / ratio"),
    ("{name: A, page: P, measure: M, column: {table: T, agg: count_rows}}", "exactly one"),
    ("{name: A, page: P, measure: M, direction: up}", "unknown direction"),
    ("{name: A, page: P, measure: M, combine: median}", "unknown combine"),
    ("{name: A, page: P, measure: M, format: pct}", "unknown format"),
    ("{name: A, page: P, column: {table: T, agg: max, column: c}}", "unknown agg"),
    ("{name: A, page: P, column: {table: T, agg: sum}}", "needs a column"),
    ("{name: A, page: P, ratio: {numerator: X, denominator: Y}}", "unknown KPI 'X'"),
    ("{name: A, page: P, measure: M, combine: ratio}", "needs a ratio source"),
    ("{name: A, page: P, measure: M, direction: neutral, scored: true}", "can't be scored"),
    ("{name: A, measure: M}", "needs a page"),
    ("{name: A, page: P, measure: M, date_column: 'no brackets'}", r"expected 'Table\[Column\]'"),
    ("{name: A, page: P, measure: M, filter: [{column: 'T[c]', op: like}]}", "unknown filter op"),
    ("{name: A, page: P, unavailable: true, measure: M}", "can't have a source"),
])
def test_validation_errors(tmp_path, kpi, error):
    with pytest.raises(ValueError, match=error):
        cfg_from(tmp_path, f"kpis:\n- {kpi}\n")


def test_ratio_of_ratio_and_duplicates_rejected(tmp_path):
    with pytest.raises(ValueError, match="ratio of a ratio"):
        cfg_from(tmp_path, """\
            kpis:
            - {name: A, page: P, measure: M}
            - {name: B, page: P, ratio: {numerator: A, denominator: A}}
            - {name: C, page: P, ratio: {numerator: B, denominator: A}}
            """)
    with pytest.raises(ValueError, match="duplicate KPI names: A"):
        cfg_from(tmp_path, "kpis:\n- {name: A, page: P, measure: M}\n- {name: A, page: P, measure: N}\n")


def test_parse_colref():
    assert parse_colref("Date Dimension[Date]") == ("Date Dimension", "Date")
    assert parse_colref("'Photographer''s Master data'[Date]".replace("''", "'")) == ("Photographer's Master data", "Date")
    assert parse_colref("wf_step_movements[Order Created Time Difference (Days)]") == (
        "wf_step_movements", "Order Created Time Difference (Days)")


def test_validate_flags_unknown_names_and_uncovered_pages():
    disc = {"reports": [{"report_name": "R", "found": True,
                         "pages": [{"display_name": "P", "order": 0}, {"display_name": "Q ", "order": 1}],
                         "measures": [{"name": "Total Orders"}],
                         "tables": [{"name": "Dates"}, {"name": "T"}],
                         "columns": [{"table": "Dates", "name": "Date"}, {"table": "T", "name": "status"}]}]}
    from koc_review.config import Config, Department, Filter, KPI
    d = Department("D", "R", kpis=[
        KPI("A", measure="Total Orders", page="P", date_column="Dates[Date]"),
        KPI("B", measure="Nope", page="Missing page", date_column="Dates[Created]",
            filters=[Filter("T[stat]", "eq", "x")]),
    ])
    problems = check_config(Config([d]), disc)
    assert "D / B: page 'Missing page' not in the report" in problems
    assert "D / B: measure 'Nope' not in the dataset" in problems
    assert "D / B date_column: column 'Dates[Created]' not in the dataset" in problems
    assert "D / B filter: column 'T[stat]' not in the dataset" in problems
    assert "D: page 'Q ' has no KPI, breakdown or note" in problems
    assert check_config(Config([Department("X", "Other")]), disc) == [
        "X: report 'Other' not in discovery.json (run discover)"]


def test_confirm_and_source_error_are_never_scored(tmp_path):
    d = cfg_from(tmp_path, """\
        kpis:
        - {name: A, page: P, measure: M, confirm: true}
        - {name: B, page: P, measure: N, source_error: "measure is broken"}
        - {name: C, page: P, measure: O}
        - {name: A2, measure: M2, hidden: true, alternative_to: A}
        """)
    a, b, c, a2 = d.kpis
    assert (a.scored, b.scored, c.scored, a2.scored) == (False, False, True, False)
    assert b.source_error == "measure is broken" and a2.alternative_to == "A"
    with pytest.raises(ValueError, match="can't be scored"):
        cfg_from(tmp_path, "kpis:\n- {name: A, page: P, measure: M, confirm: true, scored: true}\n")
    with pytest.raises(ValueError, match="alternative_to unknown KPI 'Z'"):
        cfg_from(tmp_path, "kpis:\n- {name: A, measure: M, hidden: true, alternative_to: Z}\n")


def test_nov_2026_verification_against_power_bi():
    cfg = {d.name: d for d in load_config().departments}
    verified = {
        "Amazon": ["Total Orders", "Delivered %", "Delivered Value"],
        "Logistics": ["Shipments", "Profit", "Shipping Cost / Order", "Shipping Cost / Order (Domestic)",
                      "Shipping Cost / Order (International)"],
        "Production Workflow": ["Total Orders", "Orders Completed", "In Progress", "Cancelled"],
        "Store Sales (POS)": ["Store Sales", "Bills", "AOV", "Gross Walk-ins", "Conversion Rate %"],
        "Customer Support": ["Chats Attended", "Avg Response Time", "Conversion Rate", "Net Conversion"],
        "Sales Calls": ["Total Calls", "Missed Calls", "Unique Unknown Numbers", "Connected %"],
        "Social Media Ads": ["Ad Spend", "Leads", "Paid reach", "Organic reach"],
        "HR": ["Headcount", "Attrition %", "Retention %", "New Joiners", "On Notice Period"],
    }
    for dept, names in verified.items():
        for n in names:
            k = cfg[dept].kpi(n)
            assert k.verified and not k.date_guessed, (dept, n)
            # confirm on a verified KPI = right number, waiting for an agreed target
            assert not k.confirm or k.ask_target, (dept, n)
    # exactly these 34, no others (the dashboard's coverage page counts the same flag)
    all_verified = {(d.name, k.name) for d in cfg.values() for k in d.kpis if k.verified}
    assert all_verified == {(d, n) for d, names in verified.items() for n in names}
    assert len(all_verified) == 34
    still = {
        "Store Sales (POS)": ["Total Abandoned Carts", "Recovered %", "Non Recorded Orders %",
                              "Quantity Difference", "WhatsApp messages sent"],
        "Sales Calls": ["Callback %"],
        "Production Workflow": ["Avg Order Delay", "Pending Matter Approvals"],
    }
    for dept, names in still.items():
        for n in names:
            k = cfg[dept].kpi(n)
            assert k.confirm and not k.verified and not k.scored, (dept, n)
    pos = cfg["Store Sales (POS)"]
    assert pos.kpi("Store Sales").column.table == "spin_interaction_outcome"
    assert all(k.name != "Store Sales (store orders)" for k in pos.kpis)
    assert all("grand_total" not in str(k.column) for k in pos.kpis)
    assert all("grand_total" not in str(b.column) for b in pos.breakdowns)
    assert pos.kpi("AOV").ratio.denominator == ["Converted Customers"]
    assert pos.kpi("Distinct Pincode Count").source_error
    assert all(k.name not in ("Resolved %", "Unattended Chats") for k in cfg["Customer Support"].kpis)
    pw = cfg["Production Workflow"]
    assert pw.kpi("Orders Completed").date_column == "order_line_items[Created date only]"
    pma = pw.kpi("Pending Matter Approvals")
    assert pma.date_filter == "snapshot" and pma.date_column is None
    assert any(f.op == "not_in" and f.value == ["CANCELLED", "COMPLETED"] for f in pma.filters)
    assert cfg["Logistics"].kpi("Shipping Cost / Order").info_only
    assert cfg["Sales Calls"].data_starts == "2026-11-27"
    hc = cfg["HR"].kpi("Headcount")
    assert hc.filters[0].value == "Active Employee"
    assert hc.note == "History counts only people active today; earlier months are understated."


def test_verified_rules(tmp_path):
    k = cfg_from(tmp_path, "kpis:\n- {name: A, page: P, measure: M, verified: true, date_guessed: true}\n").kpis[0]
    assert k.verified and not k.date_guessed
    # verified + confirm: number checked, waiting for an agreed target (not scored)
    c = cfg_from(tmp_path, "kpis:\n- {name: A, page: P, measure: M, verified: true, confirm: true}\n").kpis[0]
    assert c.verified and c.confirm and not c.scored
    with pytest.raises(ValueError, match="verified KPI can't also be unavailable or in error"):
        cfg_from(tmp_path, "kpis:\n- {name: A, page: P, measure: M, verified: true, source_error: x}\n")
    s = cfg_from(tmp_path, "kpis:\n- {name: A, page: P, measure: M, date_filter: snapshot, combine: last}\n").kpis[0]
    assert s.date_column is None and s.date_filter == "snapshot"
