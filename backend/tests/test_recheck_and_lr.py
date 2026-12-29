"""A hand reading keeps ✓ while its query is unchanged and today's value is within 5% of it (5 points for a
percentage, ±1 for a count under 20); otherwise the card,
verify.md and the reading list say "⚠ Needs re-check: Power BI showed X when read on <date>, now Y". And the
Logistics Data to fix line lists only returns whose LR number is blank or in no MASTER row at all."""
import copy
import html as H

import pytest

from koc_review.config import load_config
from koc_review.delivery.reading_list import reading_list_markdown
from koc_review.powerbi.fetch import check_status, detail_query, kpi_query, read_on_label, to_verify_markdown

from test_data_accuracy import k, reading, result
from test_friendly_cards import needs_node, render, sample  # noqa: F401  (pytest fixture)

MASTER_LRS = "VAR __lrs = CALCULATETABLE(VALUES(MASTER[LR number]), ALL())"


# ---------- Logistics: returns not in the shipment sheet ----------
def test_unmatched_returns_are_looked_up_in_every_master_lr_number():
    """LR …5761 is booked 10 Nov in MASTER and 11 Nov on the return sheet. The month filter on the return's
    booking date (and the return's own row inside FILTER) reach MASTER through the Booking date relationship,
    so ALL(MASTER) still left MASTER cut down to the return's own booking date and 5761 was listed. The MASTER
    list must be read once with every filter removed, outside the row-by-row FILTER."""
    lg = next(d for d in load_config().departments if d.name == "Logistics")
    miss = lg.kpi("logistics_rto_not_in_master")
    for q in (kpi_query(miss, ["2026-11"]), detail_query(miss, "2026-11")):
        flat = " ".join(q.split())
        assert MASTER_LRS in flat and "ALL(MASTER)" not in flat
        assert flat.index(MASTER_LRS) < flat.index("FILTER('RTO shipment'")       # one list, not per return
        assert "LEN('RTO shipment'[LR number]) = 0 || NOT ('RTO shipment'[LR number] IN __lrs)" in flat
        assert "'RTO shipment'[Booking date] >= __start" in flat               # still the returns of the month
    assert "RIGHT('RTO shipment'[LR number], 4)" in miss.notice_detail and "with no LR number" in miss.notice_detail


# ---------- the rule ----------
def test_a_reading_within_tolerance_gives_the_tick():
    st = check_status(result([k("orders", [500, 541])], readings=[reading("orders", 541)]))[("Shop", "orders")]
    assert st["checked"] and st["recheck"] is None
    assert st["reading"] == {"value": "541", "on": "24 Dec 2026", "period": "Nov 2026"}
    near = check_status(result([k("orders", [500, 541])], readings=[reading("orders", 516)]))   # 541 is 4.8% over
    assert near[("Shop", "orders")]["checked"]
    pct = check_status(result([k("sales", [1, 105_000], "currency")], readings=[reading("sales", 100_000)]))
    assert pct[("Shop", "sales")]["checked"]                                                  # exactly 5%
    pts = check_status(result([k("leaving", [0.1, 0.069], "percent")], readings=[reading("leaving", 0.0814)]))
    assert pts[("Shop", "leaving")]["checked"]                                                # 1.2 points


def test_a_reading_outside_tolerance_needs_a_re_check():
    st = check_status(result([k("orders", [500, 541])], readings=[reading("orders", 515)]))[("Shop", "orders")]
    assert not st["checked"]                                                                  # 5.05% over
    assert st["recheck"] == st["why"] == "Needs re-check: Power BI showed 515 when read on 24 Dec 2026, now 541"
    r = reading("leaving", 0.131) | {"read_on": "2026-12"}                                   # 6.2 points
    st = check_status(result([k("leaving", [0.093, 0.069], "percent")], readings=[r]))[("Shop", "leaving")]
    assert st["recheck"] == "Needs re-check: Power BI showed 13.1% when read on Dec 2026, now 6.9%"
    assert check_status(result([k("leaving", [0.093, 0.069], "percent")], readings=[r | {"value": 0.119}])
                        )[("Shop", "leaving")]["checked"]                                     # 5.0 points
    own_tol = reading("orders", 500) | {"tolerance_pct": 10}                                 # the reading's own
    assert check_status(result([k("orders", [500, 541])], readings=[own_tol]))[("Shop", "orders")]["checked"]


def test_a_count_under_20_allows_one():
    def st(read, now):
        return check_status(result([k("joiners", [5, now])], readings=[reading("joiners", read)]))[("Shop", "joiners")]
    assert st(8, 9)["checked"] and st(8, 7)["checked"]
    assert st(8, 10)["recheck"] == "Needs re-check: Power BI showed 8 when read on 24 Dec 2026, now 10"
    assert st(19, 20)["checked"] and not st(19, 21)["checked"]
    assert st(20, 21)["checked"] and not st(20, 22)["checked"]                 # from 20: 5%


def test_a_changed_query_needs_a_re_check_and_names_the_reading():
    r = reading("orders", 541) | {"query_sha": "000000000000"}
    st = check_status(result([k("orders", [500, 541])], readings=[r]))[("Shop", "orders")]
    assert not st["checked"]
    assert st["recheck"] == ("Needs re-check: Power BI showed 541 when read on 24 Dec 2026, but how we count "
                             "this number has changed since")
    assert st["reading"] == {"value": "541", "on": "24 Dec 2026", "period": "Nov 2026"}
    newer = reading("orders", 540) | {"read_on": "2026-12-28"}                 # read again: the new one decides
    assert check_status(result([k("orders", [500, 541])], readings=[r, newer]))[("Shop", "orders")]["checked"]


def test_the_newest_reading_of_a_period_decides():
    old = reading("leaving", 0.131) | {"read_on": "2026-12"}
    new = reading("leaving", 0.069) | {"read_on": "2026-12-28", "source": "Main Dashboard / card"}
    st = check_status(result([k("leaving", [0.093, 0.069], "percent")], readings=[old, new]))[("Shop", "leaving")]
    assert st["checked"] and st["recheck"] is None and st["reading"]["on"] == "28 Dec 2026"
    st = check_status(result([k("leaving", [0.093, 0.069], "percent")], readings=[new, old | {"read_on": "2026-12-29"}]))
    assert st[("Shop", "leaving")]["recheck"]


def test_an_earlier_period_that_moved_also_needs_a_re_check():
    rs = [reading("orders", 541), reading("orders", 450, period="2026-10")]
    st = check_status(result([k("orders", [500, 541])], readings=rs))[("Shop", "orders")]
    assert not st["checked"]
    assert st["recheck"] == "Needs re-check: Power BI showed 450 for Oct 2026 when read on 24 Dec 2026, now 500"


def test_a_reading_with_no_value_today_gives_nothing():
    st = check_status(result([k("orders", [500, 541])], readings=[reading("orders", 400, period="2026-01")]))
    assert not st[("Shop", "orders")]["checked"] and not st[("Shop", "orders")]["recheck"]


def test_a_ratio_of_a_number_that_needs_a_re_check_says_so():
    kpis = [k("shipped", [70, 73], hidden=True), k("returned", [1, 2], hidden=True),
            k("returned_pct", [1 / 70, 2 / 73], "percent", ratio={"numerator": ["returned"], "denominator": ["shipped"]})]
    st = check_status(result(kpis, readings=[reading("shipped", 90), reading("returned", 2)]))
    assert st[("Shop", "returned_pct")]["recheck"] == ("Needs re-check: it is worked out from Shipped, and Power BI "
                                                       "showed 90 when read on 24 Dec 2026, now 73")


def test_read_on_label():
    assert read_on_label("2026-12-28") == "28 Dec 2026" and read_on_label("2026-12") == "Dec 2026"
    assert read_on_label(None) == "an earlier day"


# ---------- where it shows ----------
def test_verify_md_lists_re_checks():
    md = to_verify_markdown(result([k("orders", [500, 541])], readings=[reading("orders", 500)]))
    assert "### ⚠ Needs re-check" in md
    assert "- Shop report / Orders: Needs re-check: Power BI showed 500 when read on 24 Dec 2026, now 541" in md
    assert "| Shop report | Orders | ⚠ Needs re-check | Needs re-check: Power BI showed 500" in md
    assert "| 541 | **⚠ Needs re-check** (now − read = +41; over 5%) |" in md
    md = to_verify_markdown(result([k("orders", [500, 541])], readings=[reading("orders", 530)]))
    assert "| 541 | within 5% (now − read = +11) |" in md                            # the hand readings table


def test_reading_list_puts_re_checks_first(sample):
    d = copy.deepcopy(sample)
    store = next(x for x in d["depts"] if x["name"] == "Store Sales")
    kk = next(x for x in store["kpis"] if x["key"] == "store_walkins")
    kk["checked"], kk["recheck"] = False, "Needs re-check: Power BI showed 1,126 when read on 24 Dec 2026, now 1,132"
    md = reading_list_markdown(d, load_config())
    head = md.split("\n## ", 2)
    assert head[1].startswith("⚠ Needs re-check")
    assert "(`store_walkins`): Needs re-check: Power BI showed 1,126 when read on 24 Dec 2026, now 1,132" in head[1]
    assert "- **⚠ Needs re-check: Power BI showed 1,126 when read on 24 Dec 2026, now 1,132.** Read it again" in md


@needs_node
def test_the_card_says_needs_re_check_and_how_shows_the_gap(sample, tmp_path):
    d = copy.deepcopy(sample)
    hr = next(x for x in d["depts"] if x["name"] == "HR")
    kk = next(x for x in hr["kpis"] if x["key"] == "hr_attrition")
    text = "Needs re-check: Power BI showed 8.1% when read on Dec 2026, now 6.9%"
    kk.update(checked=False, verified=False, basis=None, why=text, recheck=text, reading=None)
    html = render(tmp_path, d)["html"]
    i = html.index('<span class="tn">Staff leaving %</span>')
    tile = html[i: html.index("</details>", i) + 10]
    assert '⚠ Needs re-check</span>' in tile and "Not yet confirmed" not in tile
    assert f'<div class="recheck">⚠ {text}</div>' in tile                             # always visible
    how = tile[tile.index('<details class="how">'):]
    assert f"{text}. Someone needs to read it off the Power BI report again." in how
    assert "someone read the same number" not in html
    kk.update(checked=True, verified=True, recheck=None, why=None,                    # ✓: the reading in full
              basis="hand reading on the Power BI report (Main / card, read 2026-12-28): 6.9% for Nov 2026",
              reading={"value": "6.9%", "on": "28 Dec 2026", "period": "Nov 2026"})
    html = render(tmp_path, d)["html"]
    i = html.index('<span class="tn">Staff leaving %</span>')
    tile = html[i: html.index("</details>", i)]
    assert "✓ Matches Power BI" in tile and 'class="recheck"' not in tile
    assert "Checked: someone read 6.9% for Nov 2026 off the Power BI report on 28 Dec 2026." in tile
    kk["basis"] = 'a second Power BI source agrees: "Recount" (6.9%)'                    # ✓ another way
    html = render(tmp_path, d)["html"]
    i = html.index('<span class="tn">Staff leaving %</span>')
    tile = html[i: html.index("</details>", i)]
    assert ('Checked: a second Power BI source agrees: "Recount" (6.9%). Hand reading: Power BI showed 6.9% '
            "for Nov 2026 when read on 28 Dec 2026.") in H.unescape(tile)


def test_the_saved_staff_leaving_reading_is_the_fresh_one():
    from koc_review.powerbi.readings import load_readings
    rs = [r for r in load_readings() if r["kpi"] == "hr_attrition" and r["period"] == "2026-11"]
    assert [(r["value"], r["read_on"]) for r in rs] == [(0.069, "2026-12-28")]
    st = check_status(result([k("hr_attrition", [0.093, 0.06896551724137931], "percent")],
                             readings=[r | {"dept": "Shop", "query_sha": "sha-hr_attrition"} for r in rs]))
    assert st[("Shop", "hr_attrition")]["checked"]
