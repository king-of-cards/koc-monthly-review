"""Baseline targets, in-place kpis.yaml edits, and the targets sheet round-trip."""
import textwrap
from datetime import date

import pytest
import yaml

from koc_review import targets as T
from koc_review.config import load_config

MONTHS = ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]

YAML = textwrap.dedent("""\
    # top comment
    settings:
      default_warn_pct: 10
    departments:

    # ---- Shop
    - name: Shop
      report: Shop report
      owner: Shop head
      date_column: "Dates[Date]"
      kpis:
      - name: Total Orders          # same name in the other department
        page: Main
        measure: Orders
      - name: Delivered %
        page: Main
        format: percent
        ratio: {numerator: Delivered, denominator: Total Orders}
      - name: Delivered
        measure: Delivered
        hidden: true
      - name: Pending
        page: Main
        measure: Pending
        direction: lower
        combine: last
      - name: Sales
        page: Main
        measure: Sales
        format: currency
        target: 5000
        target_source: agreed
        target_basis: "agreed with the head"
      - name: Delay
        page: Main
        measure: Delay
        format: days
        direction: lower
        combine: average
      - name: Walk-ins
        page: Main
        measure: Walkins
        direction: neutral
      - name: Returns
        page: Main
        measure: Returns
        direction: lower
        confirm: true
      breakdowns:
      - name: Total Orders
        page: Main
        by: "Shop[Branch]"
        measure: Orders

    # ---- Calls
    - name: Calls
      report: Calls report
      owner: Sales head
      date_column: "Calls[Date]"
      kpis:
      - name: Total Orders
        page: Calls
        measure: Orders
    """)


def rec(values, **kw):
    return {"values": values, "error": None, **kw}


@pytest.fixture
def cfg(tmp_path):
    p = tmp_path / "kpis.yaml"
    p.write_text(YAML, encoding="utf-8")
    return load_config(p), p


@pytest.fixture
def result():
    return {"months": MONTHS, "departments": [
        {"name": "Shop", "kpis": [
            {"name": "Total Orders", **rec([None, 100, 110, 121, 130])},
            {"name": "Delivered %", **rec([None, 0.5, 0.9, 0.5, 0.8], numerator=[None, 50, 99, 60, 104],
                                          denominator=[None, 100, 110, 120, 130])},
            {"name": "Delivered", **rec([None, 50, 99, 60, 104])},
            {"name": "Pending", **rec([5, 10, 11, 12, 30])},
            {"name": "Sales", **rec([1000, 2000, 3000, 4000, 5000])},
            {"name": "Delay", **rec([None, None, None, 2.24, 3.0])},
            {"name": "Walk-ins", **rec([1, 2, 3, 4, 5])},
            {"name": "Returns", **rec([1, 2, 3, 4, 5])},
        ], "breakdowns": []},
        {"name": "Calls", "kpis": [{"name": "Total Orders", **rec([None, None, None, None, 1233])}],
         "breakdowns": []},
    ]}


def by_name(bases):
    return {(b.dept, b.kpi): b for b in bases}


# ---------- maths ----------
@pytest.mark.parametrize("value,fmt,expected", [
    (114.5, "number", 115), (114.49, "number", 114),
    (16959.47, "currency", 16960), (104.9, "currency", 100), (105, "currency", 110),
    (0.43728, "percent", 0.437), (0.43750, "percent", 0.438), (0.0072457, "percent", 0.007),
    (5.6857, "days", 5.7), (13.15, "minutes", 13.2),
])
def test_rounding(value, fmt, expected):
    assert T.round_target(value, fmt) == expected


def test_baselines_use_the_three_months_up_to_end(cfg, result):
    b = by_name(T.compute_baselines(cfg[0], result, "2026-10"))
    orders = b[("Shop", "Total Orders")]
    assert orders.target == 110 and orders.basis == "avg Aug–Oct 2026"   # (100+110+121)/3 = 110.3
    assert orders.months == ["2026-08", "2026-09", "2026-10"]           # November is not used


def test_ratio_baseline_is_recomputed_from_sums_not_averaged(cfg, result):
    b = by_name(T.compute_baselines(cfg[0], result, "2026-10"))
    assert b[("Shop", "Delivered %")].target == 0.633   # (50+99+60)/(100+110+120)
    # with different month sizes, the recomputed ratio and the average of the % differ:
    result["departments"][0]["kpis"][1].update(numerator=[None, 1, 99, 60, 104], denominator=[None, 10, 110, 120, 130])
    b = by_name(T.compute_baselines(cfg[0], result, "2026-10"))
    assert b[("Shop", "Delivered %")].target == 0.667   # 160/240, not avg(0.1, 0.9, 0.5) = 0.5


def test_snapshot_last_kpi_uses_the_average_month_end_value(cfg, result):
    b = by_name(T.compute_baselines(cfg[0], result, "2026-10"))
    assert b[("Shop", "Pending")].target == 11   # (10+11+12)/3, not the last value 12


def test_too_little_data_is_skipped_with_a_reason(cfg, result):
    b = by_name(T.compute_baselines(cfg[0], result, "2026-10"))
    assert b[("Shop", "Delay")].target is None
    assert "only 1 month(s) with data in 2026-08..2026-10" in b[("Shop", "Delay")].skipped
    assert b[("Calls", "Total Orders")].skipped.startswith("only 0 month(s)")


def test_two_months_are_enough_and_the_basis_says_which(cfg, result):
    result["departments"][0]["kpis"][5]["values"] = [None, None, 2.0, 2.25, 3.0]
    b = by_name(T.compute_baselines(cfg[0], result, "2026-10"))
    assert b[("Shop", "Delay")].target == 2.1 and b[("Shop", "Delay")].basis == "avg Sep–Oct 2026"


def test_only_scorable_kpis_get_a_baseline(cfg, result):
    names = {k for _, k in by_name(T.compute_baselines(cfg[0], result, "2026-10"))}
    assert "Walk-ins" not in names and "Returns" not in names and "Delivered" not in names


def test_zero_baseline_and_fetch_errors_are_skipped(cfg, result):
    result["departments"][0]["kpis"][3]["values"] = [0, 0, 0, 0, 1]
    result["departments"][0]["kpis"][0]["error"] = "DAX failed"
    b = by_name(T.compute_baselines(cfg[0], result, "2026-10"))
    assert "rounds to 0" in b[("Shop", "Pending")].skipped
    assert b[("Shop", "Total Orders")].skipped == "fetch error: DAX failed"


def test_end_must_be_fetched(cfg, result):
    with pytest.raises(ValueError, match="2026-12 is not in the fetched months"):
        T.compute_baselines(cfg[0], result, "2026-12")


# ---------- writing kpis.yaml ----------
def test_apply_baselines_writes_in_place_and_never_overwrites_agreed(cfg, result):
    config, path = cfg
    bases = T.compute_baselines(config, result, "2026-10")
    text, written, kept = T.apply_baselines(path.read_text(encoding="utf-8"), config, bases)
    assert [(b.dept, b.kpi) for b in kept] == [("Shop", "Sales")]
    assert "# top comment" in text and "# ---- Calls" in text and "# same name in the other department" in text
    path.write_text(text, encoding="utf-8")
    new = {(d.name, k.name): k for d in load_config(path).departments for k in d.kpis}
    sales = new[("Shop", "Sales")]
    assert (sales.target, sales.target_source, sales.target_basis) == (5000, "agreed", "agreed with the head")
    orders = new[("Shop", "Total Orders")]
    assert (orders.target, orders.target_source, orders.target_basis) == (110, "baseline", "avg Aug–Oct 2026")
    assert new[("Calls", "Total Orders")].target is None          # same name, other department: untouched
    raw = yaml.safe_load(text)
    assert raw["departments"][0]["breakdowns"][0] == {"name": "Total Orders", "page": "Main",
                                                      "by": "Shop[Branch]", "measure": "Orders"}
    # running it again replaces the baseline instead of adding a second one
    text2, _, _ = T.apply_baselines(text, load_config(path), bases)
    assert text2.count("target_source: baseline") == text.count("target_source: baseline")


def test_set_kpi_fields_removes_with_none(cfg):
    _, path = cfg
    text = T.set_kpi_fields(path.read_text(encoding="utf-8"), "Shop", "Sales",
                            {"target": None, "target_source": None, "target_basis": None})
    path.write_text(text, encoding="utf-8")
    assert next(k for k in load_config(path).departments[0].kpis if k.name == "Sales").target is None
    with pytest.raises(KeyError):
        T.set_kpi_fields(text, "Shop", "Nope", {"target": 1})


# ---------- the sheet ----------
def test_sheet_round_trip(cfg, result, tmp_path):
    from openpyxl import load_workbook

    config, path = cfg
    text, _, _ = T.apply_baselines(path.read_text(encoding="utf-8"), config,
                                   T.compute_baselines(config, result, "2026-10"))
    path.write_text(text, encoding="utf-8")
    config = load_config(path)
    out = T.write_sheet(config, result, tmp_path / "t.xlsx")

    wb = load_workbook(out)
    assert wb.sheetnames == ["Instructions", "Shop", "Calls"]
    ws = wb["Shop"]
    header = [c.value for c in ws[5]]
    # the month columns are the baseline window (Aug-Oct for the Nov report), the latest month apart
    assert header == ["KPI", "Page", "Higher/lower is better", "Format", "Aug 2026", "Sep 2026", "Oct 2026",
                      "Latest (Nov 2026)", "Baseline (avg Aug–Oct 2026)", "Agreed target",
                      "Allowed margin % for Watch", "Key KPI? (Y, max 3)", "Owner", "Notes"]
    c = {h: n for n, h in enumerate(header, 1)}
    AG, MG = c["Agreed target"], c["Allowed margin % for Watch"]
    rows = {ws.cell(r, 1).value: r for r in range(6, ws.max_row + 1) if ws.cell(r, 1).value}
    assert list(rows)[:5] == ["Total Orders", "Delivered %", "Pending", "Sales", "Delay"]
    assert T.INFO_MARKER in rows and rows["Walk-ins"] > rows[T.INFO_MARKER] and rows["Returns"] > rows[T.INFO_MARKER]
    r = rows["Total Orders"]
    # Aug 100, Sep 110, Oct 121 average to the baseline 110; Nov 130 is the latest month
    assert [ws.cell(r, n).value for n in range(5, 13)] == [100, 110, 121, 130, 110, None, 10, None]
    assert ws.cell(r, c["Owner"]).value == "Shop head"
    assert ws.cell(r, AG).fill.fgColor.rgb.endswith("FFF59D")     # agreed target is yellow
    assert ws.cell(rows["Sales"], AG).value == 5000               # an agreed target is prefilled

    # a department head fills it in
    ws.cell(rows["Total Orders"], AG).value = 125
    ws.cell(rows["Total Orders"], MG).value = 5
    ws.cell(rows["Delivered %"], AG).value = "70%"
    ws.cell(rows["Pending"], AG).value = "about ten"
    ws.cell(rows["Delay"], AG).value = 2.5
    ws.cell(rows["Walk-ins"], AG).value = 4                      # neutral: not scorable
    ws.cell(rows["Pending"] + 0, MG).value = 150                  # margin out of range
    ws.insert_rows(rows["Delay"] + 1)
    ws.cell(rows["Delay"] + 1, 1).value = "Ghost KPI"
    ws.cell(rows["Delay"] + 1, AG).value = 3
    wb["Calls"].cell(6, AG).value = 45
    wb.save(out)

    items, problems = T.read_sheet(out, config)
    got = {(i.dept, i.kpi): (i.target, i.warn_pct) for i in items}
    assert got == {("Shop", "Total Orders"): (125, 5), ("Shop", "Delivered %"): (0.7, None),
                   ("Shop", "Delay"): (2.5, None), ("Shop", "Sales"): (5000, None),
                   ("Calls", "Total Orders"): (45, None)}
    joined = "\n".join(problems)
    assert "Shop / Pending (tab 'Shop'" in joined and "'about ten' isn't a number" in joined
    assert "margin 150 must be between 0 and 100" in joined
    assert "Shop / Walk-ins" in joined and "target ignored" in joined
    assert "Shop / Ghost KPI" in joined and "no such KPI" in joined

    text = T.apply_import(path.read_text(encoding="utf-8"), config, items, today=date(2026, 12, 18))
    path.write_text(text, encoding="utf-8")
    new = {(d.name, k.name): k for d in load_config(path).departments for k in d.kpis}
    t = new[("Shop", "Total Orders")]
    assert (t.target, t.target_source, t.warn_pct) == (125, "agreed", 5)
    assert t.target_basis == "agreed via targets sheet 2026-12-18"
    assert new[("Shop", "Delivered %")].target == 0.7 and new[("Shop", "Delivered %")].target_source == "agreed"
    assert new[("Shop", "Pending")].target_source == "baseline"   # unreadable value: left as it was
    assert new[("Calls", "Total Orders")].target == 45

    # agreed targets now survive a new baseline run
    _, _, kept = T.apply_baselines(text, load_config(path), T.compute_baselines(load_config(path), result, "2026-10"))
    assert ("Shop", "Total Orders") in {(b.dept, b.kpi) for b in kept}


def test_baseline_skips_confirm_kpis_and_keeps_a_hand_set_warn_pct(cfg, result):
    config, path = cfg
    text = T.set_kpi_fields(path.read_text(encoding="utf-8"), "Shop", "Total Orders", {"warn_pct": 25})
    # a verified number that waits for an agreed target (confirm) gets no baseline either
    text = T.set_kpi_fields(text, "Shop", "Delay", {"verified": True, "confirm": True})
    path.write_text(text, encoding="utf-8")
    config = load_config(path)
    bases = T.compute_baselines(config, result, "2026-10")
    assert {k for _, k in by_name(bases)} == {"Total Orders", "Delivered %", "Pending", "Sales"}
    text, written, _ = T.apply_baselines(text, config, bases)
    path.write_text(text, encoding="utf-8")
    k = load_config(path).departments[0].kpis[0]
    assert (k.target, k.target_source, k.warn_pct) == (110, "baseline", 25)
    assert text.count("    warn_pct:") == 1


def test_stale_baselines_are_removed_from_kpis_no_longer_scored(cfg, result):
    config, path = cfg
    text, _, _ = T.apply_baselines(path.read_text(encoding="utf-8"), config,
                                   T.compute_baselines(config, result, "2026-10"))
    # later Total Orders is made neutral and Sales (agreed) is marked to confirm
    text = T.set_kpi_fields(text, "Shop", "Total Orders", {"direction": "neutral"})
    text = T.set_kpi_fields(text, "Shop", "Sales", {"confirm": True})
    path.write_text(text, encoding="utf-8")
    text, removed = T.clear_stale_baselines(text, load_config(path))
    assert removed == ["Shop / Total Orders"]                     # the agreed Sales target stays
    path.write_text(text, encoding="utf-8")
    new = {k.name: k for k in load_config(path).departments[0].kpis}
    assert new["Total Orders"].target is None and new["Total Orders"].target_source == ""
    assert new["Sales"].target == 5000 and new["Pending"].target_source == "baseline"


def test_sheet_asks_for_a_target_on_unscored_kpis_with_ask_target(cfg, result, tmp_path):
    from openpyxl import load_workbook

    config, path = cfg
    text = T.set_kpi_fields(path.read_text(encoding="utf-8"), "Shop", "Walk-ins",
                            {"ask_target": "the monthly budget (₹)", "note": "Judge against the budget."})
    text = T.set_kpi_fields(text, "Shop", "Returns", {"info_only": True})
    path.write_text(text, encoding="utf-8")
    config = load_config(path)
    out = T.write_sheet(config, result, tmp_path / "t.xlsx")
    wb = load_workbook(out)
    ws = wb["Shop"]
    rows = {ws.cell(r, 1).value: r for r in range(6, ws.max_row + 1) if ws.cell(r, 1).value}
    c = {ws.cell(5, n).value: n for n in range(1, ws.max_column + 1)}
    r = rows["Walk-ins"]
    assert r < rows[T.INFO_MARKER] < rows["Returns"]              # asked for, above "For information"
    assert ws.cell(r, c["Agreed target"]).fill.fgColor.rgb.endswith("FFF59D")
    assert ws.cell(r, c["Notes"]).value.startswith("PLEASE PROVIDE: the monthly budget (₹). Not scored until then (neutral)")
    assert ws.cell(rows["Returns"], c["Notes"]).value == "Not scored (to confirm)."

    ws.cell(r, c["Agreed target"]).value = 150000
    ws.cell(rows["Returns"], c["Agreed target"]).value = 3        # not asked for: ignored, reported
    wb.save(out)
    items, problems = T.read_sheet(out, config)
    # (Sales comes back too: its agreed target is prefilled on the sheet)
    assert [(i.kpi, i.target) for i in items] == [("Sales", 5000), ("Walk-ins", 150000)]
    assert any("Shop / Returns" in p and "not scored (to confirm)" in p for p in problems)
    text = T.apply_import(text, config, items, today=date(2026, 12, 18))
    path.write_text(text, encoding="utf-8")
    w = next(k for k in load_config(path).departments[0].kpis if k.name == "Walk-ins")
    assert (w.target, w.target_source) == (150000, "agreed") and not w.scored   # saved, still unscored
    # an agreed target on an unscored KPI is not a stale baseline: it stays
    assert T.clear_stale_baselines(text, load_config(path))[1] == []


@pytest.mark.parametrize("raw,fmt,expected", [
    (45, "percent", 0.45), ("45%", "percent", 0.45), (0.45, "percent", 0.45), ("12.5 %", "percent", 0.125),
    ("₹1,20,000", "currency", 120000), (" 7 ", "number", 7),
])
def test_number_parsing(raw, fmt, expected):
    assert T._number(raw, fmt) == pytest.approx(expected)


@pytest.mark.parametrize("raw", ["n/a", "", True, float("nan")])
def test_number_parsing_rejects(raw):
    with pytest.raises(ValueError):
        T._number(raw, "number")


# ---------- months on the sheet, Key KPIs ----------
def test_sheet_months_are_the_baseline_window_and_the_latest_month(result):
    assert T.sheet_months(result) == (["2026-08", "2026-09", "2026-10"], "2026-11")
    assert T.sheet_months(result, "2026-09") == (["2026-07", "2026-08", "2026-09"], "2026-11")
    with pytest.raises(ValueError):
        T.sheet_months(result, "2025-01")


def test_sheet_notes_a_kpi_whose_baseline_used_fewer_months(cfg, result, tmp_path):
    from openpyxl import load_workbook

    config, path = cfg
    text, _, _ = T.apply_baselines(path.read_text(encoding="utf-8"), config,
                                   T.compute_baselines(config, result, "2026-10"))
    text = T.set_kpi_fields(text, "Shop", "Pending", {"target_basis": "avg Sep–Oct 2026"})
    path.write_text(text, encoding="utf-8")
    ws = load_workbook(T.write_sheet(load_config(path), result, tmp_path / "t.xlsx"))["Shop"]
    c = {ws.cell(5, n).value: n for n in range(1, ws.max_column + 1)}
    rows = {ws.cell(r, 1).value: r for r in range(6, ws.max_row + 1) if ws.cell(r, 1).value}
    assert ws.cell(rows["Pending"], c["Notes"]).value.startswith("Baseline is the avg Sep–Oct 2026 (months with data).")
    assert ws.cell(rows["Total Orders"], c["Notes"]).value in (None, "")


def test_key_kpis_round_trip_through_the_sheet(cfg, result, tmp_path):
    from openpyxl import load_workbook

    config, path = cfg
    path.write_text(T.set_kpi_fields(path.read_text(encoding="utf-8"), "Shop", "Pending", {"priority": True}),
                    encoding="utf-8")
    config = load_config(path)
    out = T.write_sheet(config, result, tmp_path / "t.xlsx")
    wb = load_workbook(out)
    ws = wb["Shop"]
    c = {ws.cell(5, n).value: n for n in range(1, ws.max_column + 1)}
    K = c["Key KPI? (Y, max 3)"]
    rows = {ws.cell(r, 1).value: r for r in range(6, ws.max_row + 1) if ws.cell(r, 1).value}
    assert ws.cell(rows["Pending"], K).value == "Y"                 # prefilled from kpis.yaml
    ws.cell(rows["Pending"], K).value = None                       # no longer key
    ws.cell(rows["Total Orders"], K).value = "y"
    ws.cell(rows["Walk-ins"], K).value = "Yes"                      # info KPIs may be key too
    ws.cell(rows["Delay"], K).value = "maybe"
    wb.save(out)
    items, problems = T.read_sheet(out, config)
    got = {i.kpi: (i.target, i.priority) for i in items if i.dept == "Shop"}
    assert got["Total Orders"] == (None, True) and got["Walk-ins"] == (None, True)
    assert got["Pending"] == (None, False) and got["Sales"] == (5000, None)
    assert any("Shop / Delay" in p and "'maybe' should be Y or empty" in p for p in problems)
    text = T.apply_import(path.read_text(encoding="utf-8"), config, items, today=date(2026, 12, 18))
    path.write_text(text, encoding="utf-8")
    new = {k.name: k for k in load_config(path).departments[0].kpis}
    assert new["Total Orders"].priority and new["Walk-ins"].priority and not new["Pending"].priority
    assert "priority: false" not in text                            # cleared = line removed
    assert new["Total Orders"].target_source == ""                  # a key flag alone sets no target


def test_more_than_three_key_kpis_are_refused(cfg, result, tmp_path):
    from openpyxl import load_workbook

    config, path = cfg
    out = T.write_sheet(config, result, tmp_path / "t.xlsx")
    wb = load_workbook(out)
    ws = wb["Shop"]
    c = {ws.cell(5, n).value: n for n in range(1, ws.max_column + 1)}
    rows = {ws.cell(r, 1).value: r for r in range(6, ws.max_row + 1) if ws.cell(r, 1).value}
    for name in ("Total Orders", "Delivered %", "Pending", "Sales"):
        ws.cell(rows[name], c["Key KPI? (Y, max 3)"]).value = "Y"
    wb.save(out)
    items, problems = T.read_sheet(out, config)
    assert not any(i.priority for i in items)
    assert any("4 Key KPIs marked Y" in p and "at most 3" in p for p in problems)


def test_config_allows_at_most_three_priority_kpis(cfg):
    _, path = cfg
    text = path.read_text(encoding="utf-8")
    for name in ("Total Orders", "Delivered %", "Pending"):
        text = T.set_kpi_fields(text, "Shop", name, {"priority": True})
    path.write_text(text, encoding="utf-8")
    shop = load_config(path).departments[0]
    assert [k.name for k in shop.kpis if k.priority] == ["Total Orders", "Delivered %", "Pending"]
    path.write_text(T.set_kpi_fields(text, "Shop", "Sales", {"priority": True}), encoding="utf-8")
    with pytest.raises(ValueError, match="4 KPIs have priority: true .* at most 3 per department"):
        load_config(path)
    one = T.set_kpi_fields(path.read_text(encoding="utf-8").replace("    priority: true\n", ""), "Shop", "Delivered",
                           {"priority": True})
    path.write_text(one, encoding="utf-8")
    with pytest.raises(ValueError, match="hidden KPI\\(s\\) can't be priority: Delivered"):
        load_config(path)
