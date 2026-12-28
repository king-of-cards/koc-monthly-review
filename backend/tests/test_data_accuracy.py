"""Consistency checks (numbers that must add up), "confirmed by totals", second sources and the reading
list for hand checks."""
import textwrap

import pytest

from koc_review.config import load_config
from koc_review.delivery.email import is_headline
from koc_review.delivery.reading_list import filter_text, reading_list_markdown, slicers
from koc_review.config import Filter, KPI
from koc_review.powerbi.fetch import check_status, consistency_checks, cross_checks, to_verify_markdown

MONTHS = ["2026-10", "2026-11"]


def k(key, values, fmt="number", **kw):
    return {"name": kw.pop("name", key.replace("_", " ").capitalize()), "key": key, "page": "Main", "format": fmt,
            "values": values, "error": None, "hidden": False, "confirm": False, "unavailable": False,
            "checks": [], "query_sha": f"sha-{key}", "source": "measure [X]", "filters": [], **kw}


def reading(key, value, period="2026-11"):
    return {"kpi": key, "dept": "Shop", "period": period, "value": value, "source": "Main / card",
            "read_on": "2026-12-24", "query_sha": f"sha-{key}"}


def result(kpis, totals=(), segments=(), breakdowns=(), readings=()):
    return {"months": MONTHS, "readings": list(readings), "departments": [{
        "name": "Shop", "report": "Shop report", "kpis": kpis, "totals": list(totals),
        "segments": list(segments), "breakdowns": list(breakdowns)}]}


WALKINS = {"label": "Ordered + not ordered = walk-ins", "total": "walkins", "parts": ["ordered", "not_ordered"],
           "allow": ["not_attended"], "note": ""}


def store(not_attended=1, not_ordered=634, walkins=1132):
    return [k("walkins", [1000, walkins]), k("ordered", [400, 497]), k("not_ordered", [600, not_ordered]),
            k("not_attended", [0, not_attended])]


# ---------- totals ----------
def test_totals_add_up_exactly_with_the_allowed_part():
    rows = [c for c in consistency_checks(result(store(), [WALKINS])) if c["kind"] == "totals"]
    nov = next(c for c in rows if c["month"] == "2026-11")
    assert nov["ok"] and nov["result"] == "adds up: 1,132 = 497 + 634 + 1 not attended"
    assert nov["terms"] == ["walkins", "ordered", "not_ordered", "not_attended"]
    oct_ = next(c for c in rows if c["month"] == "2026-10")
    assert oct_["ok"] and oct_["terms"] == ["walkins", "ordered", "not_ordered"]      # 1000 = 400 + 600


def test_a_gap_within_the_allowed_part_passes_but_confirms_nothing():
    (nov,) = [c for c in consistency_checks(result(store(not_attended=3), [WALKINS]))
              if c["kind"] == "totals" and c["month"] == "2026-11"]
    assert nov["ok"] and "gap 1, within 3 not attended" in nov["result"] and nov["terms"] == []


def test_a_failing_total_is_loud_in_verify_md_and_explains_the_badge():
    res = result(store(not_ordered=600), [WALKINS])
    (nov,) = [c for c in consistency_checks(res) if c["kind"] == "totals" and c["month"] == "2026-11"]
    assert nov["ok"] is False and nov["result"] == "FAILS: 1,132 but the parts add up to 1,097 (gap 35)"
    md = to_verify_markdown(res)
    assert md.splitlines()[2].startswith("> **⚠ 1 consistency check FAILS for Nov 2026**")
    assert "**FAILS: 1,132 but the parts add up to 1,097 (gap 35)**" in md
    st = check_status(res)
    assert st[("Shop", "not_ordered")]["why"].startswith("a consistency check fails: Ordered + not ordered = walk-ins")


def test_a_number_that_adds_up_with_confirmed_numbers_is_confirmed_by_totals():
    res = result(store(), [WALKINS], readings=[reading("walkins", 1132), reading("ordered", 497), reading("not_ordered", 634)])
    st = check_status(res)
    na = st[("Shop", "not_attended")]
    assert na["checked"] and na["basis"].startswith("confirmed by totals: Ordered + not ordered = walk-ins adds up "
                                                    "(1,132 = 497 + 634 + 1 not attended), and Walkins, Ordered, Not ordered match Power BI")
    # one unconfirmed term besides it: nothing can be worked out
    st = check_status(result(store(), [WALKINS], readings=[reading("walkins", 1132), reading("ordered", 497)]))
    assert not st[("Shop", "not_attended")]["checked"] and not st[("Shop", "not_ordered")]["checked"]


def test_confirmed_by_totals_then_a_ratio_of_it():
    kpis = [k("sales", [10, 100]), k("printing", [6, 60]), k("other", [4, 40]),
            k("other_share", [0.4, 0.4], "percent", ratio={"numerator": ["other"], "denominator": ["sales"]})]
    t = {"label": "Printing + other = sales", "total": "sales", "parts": ["printing", "other"], "allow": [], "note": ""}
    st = check_status(result(kpis, [t], readings=[reading("sales", 100), reading("printing", 60)]))
    assert st[("Shop", "other")]["basis"].startswith("confirmed by totals")
    assert st[("Shop", "other_share")]["basis"] == "worked out from Other and Sales, both match Power BI"


def test_a_constant_total_like_100_percent():
    kpis = [k("leaving", [0.1, 0.069], "percent"), k("staying", [0.9, 0.931], "percent")]
    t = {"label": "Leaving + staying = 100%", "total": 1.0, "parts": ["leaving", "staying"], "allow": [], "note": ""}
    rows = [c for c in consistency_checks(result(kpis, [t])) if c["kind"] == "totals"]
    assert all(c["ok"] for c in rows) and rows[-1]["result"] == "adds up: 100.0% = 6.9% + 93.1%"
    st = check_status(result(kpis, [t], readings=[reading("leaving", 0.069)]))
    assert st[("Shop", "staying")]["checked"]                 # 100% - a confirmed number


# ---------- rows, ratios, percentages ----------
def test_segment_and_breakdown_rows_add_up_to_their_kpi():
    seg = {"name": "Branches", "people": False, "error": None, "formats": {"walkins": "number", "rate": "percent"},
           "same_as": {}, "adds_up_to": [{"column": "walkins", "kpi": "walkins", "rule": "equal"},
                                         {"column": "walkins", "kpi": "walkins", "rule": "at_most"}],
           "rows": [{"month": "2026-11", "key": "A", "values": {"walkins": 1000, "rate": 0.5}},
                    {"month": "2026-11", "key": "B", "values": {"walkins": 130, "rate": 1.2}}]}
    bd = {"name": "By courier", "error": None, "adds_up_to": "walkins",
          "rows": [{"month": "2026-11", "key": "X", "value": 1132}]}
    rows = [c for c in consistency_checks(result(store(), segments=[seg], breakdowns=[bd])) if c["month"] == "2026-11"]
    by = {c["label"]: c for c in rows}
    assert by["Branches: the rows' walkins add up to walkins"]["result"] == "FAILS: 2 rows add up to 1,130, the total is 1,132"
    assert by["Branches: the rows' walkins are at most walkins"]["ok"]
    assert by["By courier: the rows add up to walkins"]["result"] == "adds up: 1 rows = 1,132"
    rng = next(c for c in rows if c["kind"] == "range")
    assert rng["ok"] is False and "Branches rate for B 120.0%" in rng["result"]


def test_people_rows_never_name_anyone():
    seg = {"name": "Staff", "people": True, "error": None, "formats": {}, "same_as": {"rate": ["a", "b"]},
           "adds_up_to": [], "rows": [{"month": "2026-11", "key": "Priya", "values": {"rate": 1.5}}]}
    rows = consistency_checks(result(store(), segments=[seg]))
    text = " ".join(c["result"] for c in rows)
    assert "Priya" not in text and "for a person 150.0%" in text


def test_ratio_recomputed_and_percent_range():
    kpis = [k("num", [1, 2]), k("den", [4, 4]),
            k("share", [0.25, 0.75], "percent", ratio={"numerator": ["num"], "denominator": ["den"]}),
            k("rate", [0.5, 1.54], "percent")]
    rows = {(c["kind"], c["month"]): c for c in consistency_checks(result(kpis))}
    assert rows[("ratio", "2026-10")]["ok"]
    assert rows[("ratio", "2026-11")]["result"] == "FAILS: Share 75.0% but 50.0% from its parts"
    assert rows[("range", "2026-11")]["result"] == "FAILS: Rate 154.0%"


# ---------- second sources ----------
def test_an_info_check_never_confirms_or_disputes():
    kp = k("walkins", [1000, 1132], checks=[{"label": "All walk-ins", "measure": "Gross walkins", "info": True,
                                             "same_query": False, "theirs": {"2026-10": 1000, "2026-11": 1132}}])
    res = result([kp])
    (c,) = [c for c in cross_checks(res) if c["month"] == "2026-11"]
    assert c["result"] == "match" and not c["independent"] and c["kind"] == "information"
    st = check_status(res)[("Shop", "walkins")]
    assert not st["checked"] and not st["why"].startswith("only a technical check")


def test_second_source_table_in_verify_md():
    agree = k("cancelled", [3, 4], checks=[{"label": "Raw rows", "column": {}, "same_query": False,
                                             "theirs": {"2026-10": 3, "2026-11": 4}}])
    differ = k("printing", [5, 5198679], "currency", checks=[{"label": "Flagged Yes", "column": {}, "same_query": False,
                                                              "theirs": {"2026-10": 5, "2026-11": 5296329}}])
    none = k("gmb", [1, 7016], no_second_source="GMB[Count] is the only source")
    empty = k("carts", [None, None])
    md = to_verify_markdown(result([agree, differ, none, empty]))
    assert "| Shop report | Cancelled | Raw rows | agrees: ours 4, second source 4 |" in md
    assert "| Shop report | Printing | Flagged Yes | **disagrees**: ours ₹51,98,679, second source ₹52,96,329 |" in md
    assert "| Shop report | Gmb | none | GMB[Count] is the only source |" in md
    assert "| Shop report | Carts | – | no Nov 2026 data: nothing to compare |" in md
    st = check_status(result([agree, differ, none]))
    assert st[("Shop", "cancelled")]["basis"] == 'a second Power BI source agrees: "Raw rows" (4)'
    assert st[("Shop", "printing")]["why"] == 'differs from a second Power BI source, "Flagged Yes" (₹52,96,329)'
    assert st[("Shop", "gmb")]["why"] == "no second source in Power BI: GMB[Count] is the only source"


# ---------- config ----------
def test_totals_config_is_validated(tmp_path):
    base = """\
        departments:
        - name: Shop
          report: Shop report
          date_column: "D[Date]"
          kpis:
          - {name: A, page: P, measure: A}
          - {name: B, page: P, measure: B}
          totals:
        """
    p = tmp_path / "kpis.yaml"
    p.write_text(textwrap.dedent(base) + "  - {label: A = B, total: a, parts: [b]}\n", encoding="utf-8")
    assert load_config(p).departments[0].totals == [{"label": "A = B", "total": "a", "parts": ["b"], "allow": [], "note": ""}]
    p.write_text(textwrap.dedent(base) + "  - {label: A = C, total: a, parts: [c]}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown KPI 'c'"):
        load_config(p)


def test_real_config_consistency_checks():
    cfg = {d.name: d for d in load_config().departments}
    labels = {t["label"] for d in cfg.values() for t in d.totals}
    assert {"Printing sales + other sales = store sales", "Domestic + international shipments = shipments",
            "Domestic + international shipping cost = shipping cost",
            "Reason given + awaiting reason + still to be added = orders missing in POS",
            "Customers who ordered + walk-ins who didn't order = walk-ins",
            "Staff leaving % + staff staying % = 100%"} <= labels
    pos = cfg["Store Sales (POS)"]
    sums = {s.key: [x["kpi"] for x in s.adds_up_to] for s in pos.segments}
    assert sums["store_branches"] == ["store_walkins", "store_customers_ordered", "store_sales"]
    assert "store_walkins" in sums["store_staff"] and "store_walkins" in sums["store_lead_sources"]
    assert "store_walkins" in sums["store_budget_bands"]
    assert all(b.adds_up_to == "hr_headcount" for b in cfg["HR"].breakdowns)
    bite = next(s for s in pos.segments if s.key == "store_bitespeed_reasons")
    assert bite.columns[0].dax and "SUMMARIZE(Segregated" in bite.columns[0].dax     # same count as the KPI
    assert pos.kpi("store_bitespeed_enquiries").dax.split() == bite.columns[0].dax.split()


# ---------- reading list ----------
def test_slicers_and_filters_in_plain_words():
    kp = KPI(name="Cancelled", page="P", measure="M", date_column="Main sheet[Date]",
             filters=[Filter("Main sheet[Status]", "eq", "Cancelled"), Filter("T[Done]", "before_month_end"),
                      Filter("T[Kind]", "in", ["A", "B"])])
    assert slicers(kp, "2026-11") == ("Main sheet[Date]: 1 Nov 2026 to 30 Nov 2026; Main sheet[Status] = Cancelled; "
                                      "T[Done] on or before 30 Nov 2026; T[Kind] is one of A, B")
    assert filter_text(Filter("X[Y]", "blank"), "2026-11") == "X[Y] is blank"


def test_reading_list_groups_by_report_and_page_and_lists_no_data_apart(tmp_path):
    p = tmp_path / "kpis.yaml"
    p.write_text(textwrap.dedent("""\
        departments:
        - name: Shop
          report: Shop report
          date_column: "D[Date]"
          kpis:
          - {name: Profile count, key: gmb_count, page: GMB, column: {table: GMB, column: Count, agg: sum}, read_at: "the GMB page's total"}
          - {name: Walk-ins, key: walkins, page: Main, measure: Gross walkins}
          - {name: Carts, key: carts, page: Carts, measure: Total Carts}
          - {name: Rate, key: rate, page: GMB, format: percent, ratio: {numerator: helper, denominator: walkins}}
          - {name: Helper, key: helper, measure: H, hidden: true}
        """), encoding="utf-8")
    cfg = load_config(p)
    data = {"month_keys": MONTHS, "months_full": ["October 2026", "November 2026"], "depts": [{"name": "Shop", "kpis": [
        {"key": "gmb_count", "format": "number", "values": [1, 7016], "checked": False, "why": "no second source"},
        {"key": "walkins", "format": "number", "values": [1, 1132], "checked": True},
        {"key": "carts", "format": "number", "values": [None, None], "checked": False, "why": "no Nov value"},
        {"key": "rate", "format": "percent", "values": [0.1, 0.2], "checked": False, "why": "worked out from Helper",
         "num": [5, 226], "den": [50, 1130], "num_format": "number"}]}]}
    md = reading_list_markdown(data, cfg, readings=[{"kpi": "gmb_count", "period": "2026-11", "value": 7000,
                                                      "read_on": "2026-12-26", "source": "GMB / total"}])
    assert "# Reading list for hand checks — November 2026" in md and "2 numbers still ⚠" in md
    assert md.index("## Shop report") < md.index("### Page: GMB")
    entry = md[md.index("#### `gmb_count` · Profile count"):md.index("#### `rate`")]
    assert "- **Our November 2026 value:** 7,016" in entry
    assert "- **Read:** the GMB page's total" in entry
    assert "- **Slicers:** D[Date]: 1 Nov 2026 to 30 Nov 2026; all other slicers at their default" in entry
    assert "- **Why it is ⚠:** no second source" in entry
    assert "- **Reading already saved:** 7,000 read 2026-12-26 (GMB / total)" in entry
    assert ('python -m koc_review checks add --kpi gmb_count --month 2026-11 --value <n> --source '
            '"GMB / GMB page\'s total (1 Nov 2026 to 30 Nov 2026, other slicers default)"') in entry
    rate = md[md.index("#### `rate`"):md.index("#### `helper`")]
    assert "turns ✓ once they are ✓" in rate and "checks add" not in rate      # a ratio: read its parts
    helper = md[md.index("#### `helper` · Helper (part of Rate)"):]
    assert "- **Our November 2026 value:** 226" in helper                       # from the ratio's numerator
    assert "the card or table showing measure [H]" in helper and "--kpi helper" in helper
    assert '--kpi helper --month 2026-11 --value <n> --source "GMB / measure [H]' in helper   # the ratio's page
    assert "`walkins`" not in md                                   # ✓ already
    assert "## No November 2026 data: nothing to read" in md and "- Shop report / Carts: Carts (`carts`)" in md
    assert "python -m koc_review checks add --kpi <key> --month 2026-11" in md


def test_reading_list_says_when_a_reading_alone_will_not_confirm():
    from koc_review.config import KPI
    from koc_review.delivery.reading_list import blocker
    k = KPI(name="X", key="x", measure="M")
    assert "second source disagrees: ask the Store head" in blocker(
        k, 'differs from a second Power BI source, "Y" (2)', "the Store head")
    assert "marked To confirm" in blocker(KPI(name="X", key="x", measure="M", confirm=True), "to confirm: ...", "")
    assert blocker(k, "no second source in Power BI: ...", "HR head") == ""


def test_a_headline_with_no_data_is_not_a_headline_in_the_email():
    assert is_headline({"headline": True}, {"value": 5})
    assert not is_headline({"headline": True}, {"value": None})
    assert not is_headline({"headline": True, "unavailable": True}, {"value": 1})
