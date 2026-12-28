"""The KPI schema in kpis.yaml: sources, combine rules, keys, judged flags, segments, validation."""
import json
import re
import textwrap

import pytest

from koc_review.config import load_config, parse_colref
from koc_review.paths import CONFIG_FILE, DISCOVERY_DIR


def CONFIG_TEXT() -> str:  # noqa: N802
    return "\n".join(line.split("#")[0] for line in CONFIG_FILE.read_text(encoding="utf-8").splitlines())
from koc_review.powerbi.validate import check_config


def cfg_from(tmp_path, kpis: str, extra: str = ""):
    p = tmp_path / "kpis.yaml"
    p.write_text(textwrap.dedent("""\
        settings: {default_steady_pct: 7}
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
        "Amazon", "Logistics", "Production Workflow", "Store Sales",
        "Customer Support", "Sales Calls", "Social Media Ads", "HR"]
    assert sum(len(d.pages) for d in cfg.departments) == 31
    keys = [k.key for d in cfg.departments for k in d.kpis] + [s.key for d in cfg.departments for s in d.segments]
    assert len(keys) == len(set(keys))                       # one key list across all departments
    assert all(k.tip for d in cfg.departments for k in d.kpis if not k.hidden)   # every KPI says what it means
    text = CONFIG_TEXT()
    for old in ("target:", "target_source", "target_basis", "warn_pct", "ask_target"):
        assert old not in text


def test_prototype_kpis_come_first():
    first = {d.name: [k.name for k in d.kpis if not k.hidden][:3] for d in load_config().departments}
    assert first["Logistics"] == ["Shipments", "Average delivery time", "Shipments returned %"]
    assert first["Production Workflow"] == ["Orders received", "Jobs completed", "Jobs still in progress"]
    assert first["Store Sales"] == ["Walk-ins", "Customers who ordered", "Conversion rate"]
    assert first["Sales Calls"] == ["Calls", "Calls answered %", "Missed calls"]
    assert first["Social Media Ads"] == ["Ad spend", "Leads (messages)", "Cost per lead"]
    assert first["HR"] == ["Active employees", "Staff leaving %", "Attendance %"]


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
    assert orders.combine == "sum" and orders.steady_pct == 7 and orders.judged and orders.key == "orders"
    assert days.column.agg == "average" and days.date_guessed and not days.higher_is_better
    assert done.filters[0].column == "T[status]" and done.filters[0].op == "eq"
    assert rate.combine == "ratio" and rate.ratio.denominator == ["orders", "done"]   # names resolved to keys
    assert rate.date_column is None and not rate.date_guessed
    assert count.judged  # neutral: Up / Down, never Better / Worse
    assert d.pages == ["P", "P2"]


def test_hidden_info_and_unavailable_are_not_judged(tmp_path):
    d = cfg_from(tmp_path, """\
        kpis:
        - {name: Helper, measure: X, hidden: true}
        - {name: Info, page: P, measure: Y, info_only: true}
        - {name: Missing, page: P, unavailable: true, confirm: true, note: no source}
        """)
    assert [k.judged for k in d.kpis] == [False, False, False]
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
    ("{name: A, page: P}", "exactly one of measure / dax / column / ratio"),
    ("{name: A, page: P, measure: M, column: {table: T, agg: count_rows}}", "exactly one"),
    ("{name: A, page: P, measure: M, direction: up}", "unknown direction"),
    ("{name: A, page: P, measure: M, combine: median}", "unknown combine"),
    ("{name: A, page: P, measure: M, format: pct}", "unknown format"),
    ("{name: A, page: P, column: {table: T, agg: max, column: c}}", "unknown agg"),
    ("{name: A, page: P, column: {table: T, agg: sum}}", "needs a column"),
    ("{name: A, page: P, ratio: {numerator: X, denominator: Y}}", "unknown KPI 'X'"),
    ("{name: A, page: P, measure: M, combine: ratio}", "needs a ratio source"),
    ("{name: A, page: P, measure: M, info_only: true, judged: true}", "can't be judged"),
    ("{name: A, page: P, measure: M, target: 5}", "no longer exist"),
    ("{name: A, page: P, measure: M, warn_pct: 10}", "no longer exist"),
    ("{name: A, page: P, measure: M, ask_target: true}", "no longer exist"),
    ("{name: A, page: P, measure: M, steady_pct: 120}", "steady_pct must be between"),
    ("{name: A, key: Bad-Key, page: P, measure: M}", "snake_case"),
    ("{name: A, page: P, measure: M, check: {label: x}}", "needs one of measure / column / dax"),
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
    with pytest.raises(ValueError, match="duplicate KPI"):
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


def test_confirm_source_error_and_housekeeping_are_never_judged(tmp_path):
    d = cfg_from(tmp_path, """\
        kpis:
        - {name: A, page: P, measure: M, confirm: true}
        - {name: B, page: P, measure: N, source_error: "measure is broken"}
        - {name: C, page: P, measure: O}
        - {name: A2, measure: M2, hidden: true, alternative_to: A}
        - {name: Fix me, page: P, measure: H, housekeeping: true, fix_owner: Store managers}
        """)
    a, b, c, a2, h = d.kpis
    assert (a.judged, b.judged, c.judged, a2.judged, h.judged) == (False, False, True, False, False)
    assert b.source_error == "measure is broken" and a2.alternative_to == "a"     # resolved to the key
    with pytest.raises(ValueError, match="can't be judged"):
        cfg_from(tmp_path, "kpis:\n- {name: A, page: P, measure: M, confirm: true, judged: true}\n")
    with pytest.raises(ValueError, match="alternative_to unknown KPI 'Z'"):
        cfg_from(tmp_path, "kpis:\n- {name: A, measure: M, hidden: true, alternative_to: Z}\n")


def test_nov_2026_verification_against_power_bi():
    cfg = {d.name: d for d in load_config().departments}
    verified = {
        "Amazon": ["amazon_orders", "amazon_delivered_pct", "amazon_delivered_value"],
        "Logistics": ["logistics_shipments", "logistics_profit", "logistics_cost_per_shipment",
                      "logistics_cost_per_shipment_domestic", "logistics_cost_per_shipment_international"],
        # jobs completed / in progress / cancelled now count status as of the month's end, which no
        # Power BI card shows (the cards use today's status), so they are no longer verified
        "Production Workflow": ["production_orders"],
        "Store Sales": ["store_sales", "store_orders", "store_aov", "store_walkins", "store_customers_ordered",
                              "store_cards_ordered", "store_wa_sent", "store_wa_delivered_pct", "store_wa_buyers",
                              "store_wa_sales", "store_orders_missing_in_pos", "store_missing_with_reason",
                              "store_missing_awaiting_reason", "store_orders_to_add", "store_cancelled_orders"],
        "Customer Support": ["support_chats", "support_reply_minutes", "support_chat_conversion",
                             "support_website_sales"],
        "Sales Calls": ["calls_total", "calls_missed", "calls_new_numbers", "calls_answered_pct"],
        "Social Media Ads": ["social_ad_spend", "social_leads", "social_paid_reach", "social_organic_reach"],
        "HR": ["hr_attrition", "hr_retention", "hr_new_joiners", "hr_on_notice"],
    }
    for dept, keys in verified.items():
        for key in keys:
            k = cfg[dept].kpi(key)
            assert k.verified and not k.date_guessed, (dept, key)
    # exactly these 40, no others (the dashboard's coverage page counts the same flag)
    all_verified = {(d.name, k.key) for d in cfg.values() for k in d.kpis if k.verified}
    assert all_verified == {(d, n) for d, keys in verified.items() for n in keys}
    assert len(all_verified) == 40
    cb = cfg["Sales Calls"].kpi("calls_callback_pct")          # hidden until confirmed (over 100%)
    assert cb.hidden and cb.unavailable and "over 100%" in cb.note and cb.ratio is None
    still = {"Store Sales": ["store_bitespeed_enquiries"],
             "Production Workflow": ["production_order_delay_days", "production_matter_pending"]}
    for dept, keys in still.items():
        for key in keys:
            k = cfg[dept].kpi(key)
            assert k.confirm and not k.verified and not k.judged, (dept, key)
    pos = cfg["Store Sales"]
    assert pos.kpi("store_sales").column.table == "spin_interaction_outcome"
    assert all("grand_total" not in str(k.column) for k in pos.kpis)
    assert all("grand_total" not in str(b.column) for b in pos.breakdowns)
    assert pos.kpi("store_aov").ratio.denominator == ["store_customers_ordered"]
    assert pos.kpi("store_conversion_rate").ratio.numerator == ["store_customers_ordered"]
    assert pos.kpi("store_conversion_rate").ratio.denominator == ["store_walkins"]
    assert pos.kpi("store_orders").name == "Orders" and pos.kpi("store_orders").measure == "Total order count"
    oc = pos.kpi("store_orders").checks[0]
    assert oc["measure"] == "Total order count" and "values" not in oc        # queried live, no hand reading
    assert all(k.name not in ("Resolved %", "Unattended Chats") for k in cfg["Customer Support"].kpis)
    pw = cfg["Production Workflow"]
    assert pw.kpi("production_jobs_completed").date_column == "order_line_items[Created date only]"
    assert any(f.op == "before_month_end" for f in pw.kpi("production_jobs_completed").filters)
    # cancelled / in progress: the report's own definition (today's status); the step history has no
    # cancellation dates, so a month-end count isn't supported
    assert not any(f.op == "before_month_end" for f in pw.kpi("production_jobs_cancelled").filters)
    assert pw.kpi("production_jobs_in_progress").dax is None
    assert any("is_end_step" in (c.get("dax") or "") for c in pw.kpi("production_jobs_completed").checks)
    pma = pw.kpi("production_matter_pending")
    assert pma.date_filter == "snapshot" and pma.date_column is None
    assert any(f.op == "not_in" and f.value == ["CANCELLED", "COMPLETED"] for f in pma.filters)
    assert cfg["Logistics"].kpi("logistics_cost_per_shipment").info_only
    assert cfg["Sales Calls"].data_starts == "2026-11-27"
    hc = cfg["HR"].kpi("hr_headcount")
    assert hc.filters[0].value == "Active Employee" and hc.filters[0].column == "Employee Master Data[Status]"
    assert not hc.verified


def test_store_sales_blocks_segments_and_privacy():
    pos = load_config().department("Store Sales") if hasattr(load_config(), "department") else \
        next(d for d in load_config().departments if d.name == "Store Sales")
    blocks = list(dict.fromkeys(k.block for k in pos.kpis if not k.hidden))
    for b in ("Footfall & conversion", "Sales value", "Google listing", "Follow-ups", "Data housekeeping"):
        assert b in blocks, b
    assert all(k.housekeeping or k.info_only for k in pos.kpis if k.block == "Data housekeeping" and not k.hidden)
    assert pos.kpi("store_cancelled_orders").info_only        # information in the details, not Data to fix
    segs = {s.key: s for s in pos.segments}
    assert set(segs) == {"store_branches", "store_staff", "store_lead_sources", "store_budget_bands",
                         "store_gmb_branches", "store_bitespeed_reasons"}
    staff = segs["store_staff"]
    assert staff.people and not any(s.people for k, s in segs.items() if k != "store_staff")
    rate = staff.col("conversion_rate")
    assert rate.measure == "Executive conv %" and rate.same_as == ("customers_ordered", "customers_attended")
    assert segs["store_branches"].col("conversion_rate").ratio == ("customers_ordered", "walkins")
    # never row-level customer data: no KPI or segment reads names, phone numbers or row-level pages
    banned = re.compile(r"phone|mobile|customer_name|\[name\]|email", re.I)
    for k in pos.kpis:
        assert not banned.search(" ".join(filter(None, [k.measure, k.dax, str(k.column), k.date_column]))), k.name
        for c in k.checks:                                  # live check queries follow the same rule
            assert not banned.search(" ".join(str(c.get(x) or "") for x in ("measure", "dax", "column", "filter",
                                                                             "date_column"))), (k.name, c["label"])
    for s in pos.segments:
        assert not banned.search(s.by), s.key
    pages = {k.page for k in pos.kpis} | {s.page for s in pos.segments}
    assert not pages & {"Quantity comparison report", "Customer location"}
    assert "Bills" not in {k.name for k in pos.kpis}


def test_segments_parse_and_validate(tmp_path):
    d = cfg_from(tmp_path, "kpis: []\n", """\
        segments:
        - key: by_branch
          name: Branches
          page: B
          by: "T[Branch]"
          top: 2
          others: Other branches
          columns:
          - {key: walkins, name: Walk-ins, measure: W}
          - {key: ordered, name: Ordered, column: {table: T, column: id, agg: distinct_count}}
          - {key: rate, name: Conversion, format: percent, ratio: [ordered, walkins]}
          - {key: pbi_rate, name: PBI rate, format: percent, measure: R, same_as: [ordered, walkins]}
        """)
    s = d.segments[0]
    assert s.key == "by_branch" and s.col("rate").computed and s.col("pbi_rate").same_as == ("ordered", "walkins")
    assert d.pages == ["B"]
    with pytest.raises(ValueError, match="ratio must refer to fetched columns"):
        cfg_from(tmp_path, "kpis: []\n", """\
            segments:
            - {key: s, name: S, page: B, by: "T[x]", columns: [{key: a, name: A, measure: M},
               {key: r, name: R, ratio: [a, nope]}]}
            """)
    with pytest.raises(ValueError, match="same_as must refer"):
        cfg_from(tmp_path, "kpis: []\n", """\
            segments:
            - {key: s, name: S, page: B, by: "T[x]", columns: [{key: a, name: A, measure: M},
               {key: r, name: R, ratio: [a, a]}, {key: q, name: Q, measure: N, same_as: [r, a]}]}
            """)


def test_keys_are_unique_across_kpis_and_segments(tmp_path):
    with pytest.raises(ValueError, match="key"):
        cfg_from(tmp_path, "kpis:\n- {name: A, key: x, page: P, measure: M}\n", """\
            segments:
            - {key: x, name: S, page: B, by: "T[x]", columns: [{key: a, name: A, measure: M}]}
            """)


def test_verified_rules(tmp_path):
    k = cfg_from(tmp_path, "kpis:\n- {name: A, page: P, measure: M, verified: true, date_guessed: true}\n").kpis[0]
    assert k.verified and not k.date_guessed
    # verified + confirm: number checked, meaning still to agree (not judged)
    c = cfg_from(tmp_path, "kpis:\n- {name: A, page: P, measure: M, verified: true, confirm: true}\n").kpis[0]
    assert c.verified and c.confirm and not c.judged
    with pytest.raises(ValueError, match="verified KPI can't also be unavailable or in error"):
        cfg_from(tmp_path, "kpis:\n- {name: A, page: P, measure: M, verified: true, source_error: x}\n")
    s = cfg_from(tmp_path, "kpis:\n- {name: A, page: P, measure: M, date_filter: snapshot, combine: last}\n").kpis[0]
    assert s.date_column is None and s.date_filter == "snapshot"


def test_store_fixes_cards_ordered_whatsapp_buyers_and_bitespeed_reasons():
    pos = next(d for d in load_config().departments if d.name == "Store Sales")
    cards = pos.kpi("store_cards_ordered")
    assert cards.name == "Cards ordered" and cards.measure == "Converted Quantity (Stw)"
    assert cards.verified and cards.judged and not cards.confirm
    assert cards.date_column == "Date Dimension[Date]" and not cards.date_guessed
    card, other = cards.checks
    assert card["measure"] == "Converted Quantity (Stw)" and "values" not in card
    assert other["kpi"] == "store_cards_quantity_db" and other["tolerance_pct"] == 20
    qdb = pos.kpi("store_cards_quantity_db")
    assert qdb.hidden and qdb.column.column == "Quantity db" and qdb.date_column == "Date Dimension[Date]"
    assert pos.kpi("store_wa_buyers").settle_months == 1
    assert next(s for s in pos.segments if s.key == "store_bitespeed_reasons").hide_until_filled


@pytest.mark.parametrize("check, err", [
    ("{kpi: nope, label: x}", "check refers to unknown KPI 'nope'"),
    ("{kpi: a, label: x}", "check refers to unknown KPI 'a'"),                # not itself
    ("{kpi: b, label: x, values: {'2026-11': 1}}", "hand readings (values / value) are not used any more"),
    ("{label: x, measure: C, kpi: b}", "needs one of measure / column / dax"),
    ("{label: x, measure: C, filter: [{column: bad}]}", "expected 'Table[Column]'"),
    ("{kpi: b, label: x, tolerance_pct: -1}", "tolerance_pct"),
    ("[{label: x, measure: C}, {label: y}]", "needs one of measure / column / dax"),
    ("{label: x, value: 5, from: '2026-05-10', to: '2026-12-18'}", "hand readings"),
    ("{label: x, measure: C, from: '2026-05-10'}", "a range check needs a live source"),
    ("{label: x, measure: C, from: '2026-12-18', to: '2026-05-10'}", "from <= to"),
    ("{kpi: b, label: x, from: '2026-05-10', to: '2026-12-18'}", "a range check needs a live source"),
    ("{label: x, measure: C, from: '2026-05-10', to: '2026-12-18', info: 1}", "info must be true or false"),
])
def test_check_options_are_validated(tmp_path, check, err):
    p = tmp_path / "k.yaml"
    p.write_text(f"""departments:
- name: D
  report: R
  date_column: "T[Date]"
  kpis:
  - {{name: A, key: a, page: P, measure: M, check: {check}}}
  - {{name: B, key: b, hidden: true, measure: N}}
""", encoding="utf-8")
    with pytest.raises(ValueError, match=re.escape(err)):
        load_config(p)


def test_a_check_against_another_kpi_resolves_its_name_to_the_key(tmp_path):
    p = tmp_path / "k.yaml"
    p.write_text("""departments:
- name: D
  report: R
  date_column: "T[Date]"
  kpis:
  - {name: A, key: a, page: P, measure: M, check: {kpi: Bee, label: x, tolerance_pct: 2}}
  - {name: Bee, key: b, hidden: true, measure: N}
""", encoding="utf-8")
    (c,) = load_config(p).departments[0].kpi("a").checks
    assert c == {"kpi": "b", "label": "x", "tolerance_pct": 2}


def test_alert_report_cards_use_backend_created_date_and_the_koc_branch_group():
    pos = next(d for d in load_config().departments if d.name == "Store Sales")
    names = {"store_orders_missing_in_pos": ("Orders missing from the billing system", 46),
             "store_missing_with_reason": ("Missing orders with reason given", 38),
             "store_missing_awaiting_reason": ("Missing orders awaiting reason", 8),
             "store_orders_to_add": ("Orders still to be added", 0)}
    for key, (name, nov) in names.items():
        k = pos.kpi(key)
        assert k.name == name and k.housekeeping and k.verified and not k.date_guessed
        assert k.date_column == "Order Summary Table[Created Date]"
        assert [(f.column, f.value) for f in k.filters] == [("Order Summary Table[Branch (groups)]", "KOC")]
        assert k.checks[0]["dax"] == k.dax and k.checks[0]["filter"] == [
            {"column": "Order Summary Table[Branch (groups)]", "value": "KOC"}]       # the card, queried live
        assert "LEN('Order Summary Table'[Present in POS]) = 0" in k.dax and k.dax.startswith("IF(COUNTROWS(")
    assert pos.kpi("store_orders_missing_in_pos").checks[1]["kpi"] == [
        "store_missing_with_reason", "store_missing_awaiting_reason", "store_orders_to_add"]
    c = pos.kpi("store_cancelled_orders")
    assert c.name == "Cancelled orders" and c.date_column == "order_order[Created Date]"
    assert 'Cancelled Status] = "Yes"' in c.dax and c.checks[0]["dax"] == c.dax
    assert all(k.key != "store_cancellations_no_reason" for k in pos.kpis)


def test_a_check_can_sum_several_kpis_and_each_must_exist(tmp_path):
    p = tmp_path / "k.yaml"
    body = """departments:
- name: D
  report: R
  date_column: "T[Date]"
  kpis:
  - {{name: A, key: a, page: P, measure: M, check: {{kpi: {refs}, label: x}}}}
  - {{name: B, key: b, hidden: true, measure: N}}
  - {{name: C, key: c, hidden: true, measure: O}}
"""
    p.write_text(body.format(refs="[b, C]"), encoding="utf-8")
    assert load_config(p).departments[0].kpi("a").checks[0]["kpi"] == ["b", "c"]
    p.write_text(body.format(refs="[b, nope]"), encoding="utf-8")
    with pytest.raises(ValueError, match="unknown KPI 'nope'"):
        load_config(p)


FOLLOW_KPIS = """\
kpis:
- {name: Walk-ins, key: walkins, page: P, measure: W}
- {name: Orders, key: orders, page: P, measure: O}
- {name: Sales, key: sales, page: P, measure: S, format: currency}
"""


def test_follow_on_groups_and_importance_are_read_as_keys(tmp_path):
    d = cfg_from(tmp_path, FOLLOW_KPIS, "importance: 2\nfollow_on:\n- {cause: Walk-ins, effects: [orders, Sales], action: Do X.}\n")
    assert d.importance == 2
    assert d.follow_on == [{"cause": "walkins", "effects": ["orders", "sales"], "action": "Do X.", "type": "cause"}]


@pytest.mark.parametrize("extra, err", [
    ("follow_on:\n- {cause: walkins}\n", "needs a cause and effects"),
    ("follow_on:\n- {cause: walkins, effects: [nope]}\n", "unknown KPI 'nope'"),
    ("follow_on:\n- {cause: walkins, effects: [walkins]}\n", "listed twice"),
    ("follow_on:\n- {cause: walkins, effects: [orders]}\n- {cause: sales, effects: [orders]}\n", "listed twice"),
    ("importance: 0\n", "importance must be a whole number"),
    ("follow_on:\n- {cause: walkins, effects: [orders], type: maybe}\n", "type must be one of cause, together"),
    ("follow_on:\n- {cause: walkins, effects: [orders], say_down: x}\n", "say_up / say_down are for together groups"),
])
def test_bad_follow_on_and_importance_are_refused(tmp_path, extra, err):
    with pytest.raises(ValueError, match=re.escape(err)):
        cfg_from(tmp_path, FOLLOW_KPIS, extra)


def test_the_store_groups_walk_ins_with_what_follows_from_them():
    pos = next(d for d in load_config().departments if d.name == "Store Sales")
    g = pos.follow_on[0]
    assert g["cause"] == "store_walkins" and pos.importance == 1
    assert {"store_orders", "store_customers_ordered", "store_sales", "store_cards_ordered", "store_printing_sales",
            "store_other_sales", "store_customer_budget", "store_budget_won"} <= set(g["effects"])
    names = {k.key: k.name for k in pos.kpis}
    assert names["store_gmb_walkin_pct"] == "Out of every 100 people who found us on Google, how many visited"
    assert names["store_gmb_profile_count"] == "Times our Google listing was seen"
    assert names["store_gmb_walkins"] == "Visits from Google"
    assert names["store_customer_budget"] == "Budget customers planned to spend"
    opens = [k for k in pos.kpis if k.housekeeping and not k.hidden]
    assert opens and all(k.say_open and k.fix for k in opens)


def test_min_win_and_the_google_group(tmp_path):
    d = cfg_from(tmp_path, FOLLOW_KPIS.replace("measure: O}", "measure: O, min_win_pct: 25, min_win_units: 2}"))
    o = d.kpi("orders")
    assert (o.min_win_pct, o.min_win_units) == (25.0, 2.0) and d.kpi("walkins").min_win_units is None
    with pytest.raises(ValueError, match="can't be negative"):
        cfg_from(tmp_path, FOLLOW_KPIS.replace("measure: O}", "measure: O, min_win_pct: -1}"))
    pos = next(x for x in load_config().departments if x.name == "Store Sales")
    google = next(g for g in pos.follow_on if g["cause"] == "store_gmb_profile_count")
    assert {k: google[k] for k in ("cause", "effects", "action", "type")} == {
        "cause": "store_gmb_profile_count", "effects": ["store_gmb_walkin_pct"], "type": "together",
        "action": "Refresh the Google listing photos and offers, and reply to reviews."}
    assert {g["cause"] for d in load_config().departments for g in d.follow_on if g["type"] == "cause"} == \
        {"store_walkins", "production_orders", "amazon_orders"}
    assert pos.follow_on[0]["effects"][:3] == ["store_orders", "store_sales", "store_cards_ordered"]
    banjara = pos.kpi("store_missing_banjara").notice
    assert banjara.startswith("add Banjara Hills Hyderabad to the KOC branch group")
    assert pos.kpi("store_missing_banjara").fix_owner == "Power BI team"
