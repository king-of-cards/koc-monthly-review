"""Rule-based feedback in plain sentences (analysis/say.py), each number compared with the comparison month
(last month): "in 30 seconds", What went well (Better), What needs work (Worse, each with an action), Data to
fix, the same three lists per department, store notes, the this-month-only version, never any target or
average talk, no semicolons, no sentence that starts with a number's name and a colon."""
import json
import re

import pytest

from koc_review.analysis.period import analyze_period
from koc_review.feedback.ai import BANNED, build_input, check_numbers
from koc_review.feedback.rules import FORMAT, build_feedback

MONTHS = ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
FULL = ["May 2026", "June 2026", "July 2026", "August 2026", "September 2026", "October 2026", "November 2026"]


def kpi(name, values, direction="higher", fmt="number", key=None, **flags):
    return {"name": name, "key": key or re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_"), "page": "P",
            "format": fmt, "dir": direction, "combine": "sum", "steady": 5, "values": values, **flags}


def dept(name, *kpis, owner="Owner", segments=()):
    return {"name": name, "owner": owner, "kpis": list(kpis), "segments": list(segments)}


def data_of(*depts):
    n = len(next(k for d in depts for k in d["kpis"] if k.get("values") is not None)["values"])
    return {"month_keys": MONTHS[-n:], "months_full": FULL[-n:],
            "months": [f[:3] + " 26" for f in FULL[-n:]], "depts": list(depts)}


def run(*depts):
    d = data_of(*depts)
    n = len(d["month_keys"])
    res = analyze_period(d, n - 1, n - 1, "prev")
    return d, res, build_feedback(d, res)


def feedback(*kpis):
    return run(dept("D", *kpis))[2]


def texts(fb):
    out = [*fb["in_30_seconds"], fb["overall_summary"], *fb["went_well"], *fb["data_to_fix"]]
    out += [t for x in fb["needs_work"] for t in (x["text"], x["action"])]
    for s in fb["sections"].values():
        out += [*s["went_well"], *s["data_to_fix"], *s.get("notes", [])]
        out += [t for x in s["needs_work"] for t in (x["text"], x["action"])]
    return out


# ---------- the shape ----------
def test_feedback_has_the_three_lists_for_the_company_and_each_department():
    fb = feedback(kpi("Walk-ins", [1500, 1500, 1500, 1465, 1452, 1778, 1132]))
    assert fb["format"] == FORMAT == 4 and fb["source"] == "rules"
    assert (fb["period"], fb["compared_with"]) == ("November 2026", "October 2026")
    assert set(fb) >= {"in_30_seconds", "overall_summary", "went_well", "needs_work", "data_to_fix", "sections", "housekeeping",
                       "this_month_only"}
    assert "_mentions" not in fb
    assert set(fb["sections"]["D"]) >= {"went_well", "needs_work", "data_to_fix", "housekeeping"}
    assert fb["overall_summary"] == " ".join(fb["in_30_seconds"])
    for old in ("top_priorities", "wins", "act_on", "action_plan", "priority_groups", "cross_department_insights"):
        assert old not in fb


# ---------- one line per number, against the comparison month ----------
def test_kpi_line_says_value_comparison_month_and_six_month_context():
    fb = feedback(kpi("Walk-ins", [1500, 1500, 1500, 1465, 1452, 1778, 1132]))
    line = "Walk-ins went down to 1,132 in November, from 1,778 in October. That's the lowest in 7 months."
    assert fb["sections"]["D"]["needs_work"] == [{"text": line, "action": ""}]     # no general action
    assert fb["needs_work"][0]["text"] == f"D · {line}"
    # six months of history: "in 6 months"; fewer: "since <month>"
    fb = feedback(kpi("Walk-ins", [None, 1500, 1500, 1465, 1452, 1778, 1132]))
    assert fb["needs_work"][0]["text"].endswith("That's the lowest in 6 months.")
    fb = feedback(kpi("Walk-ins", [None, None, 1500, 1465, 1452, 1778, 1132]))
    assert fb["needs_work"][0]["text"].endswith("That's the lowest since July.")


def test_a_number_with_its_own_sentence_templates():
    t = {"down": "Fewer people visited our stores: {value} in {month}, down from {base} in {base_month}.",
         "only": "{value} people visited our stores in {month}."}
    fb = feedback(kpi("Walk-ins", [None, 1500, 1500, 1465, 1452, 1778, 1132], say=t))
    assert fb["needs_work"][0]["text"] == ("D · Fewer people visited our stores: 1,132 in November, down from 1,778 in "
                                           "October. That's the lowest in 6 months.")
    assert fb["this_month_only"]["sections"]["D"]["this_month"] == []          # not a headline number
    fb = feedback(kpi("Walk-ins", [None, 1500, 1500, 1465, 1452, 1778, 1132], say=t, headline=True))
    assert fb["this_month_only"]["sections"]["D"]["this_month"] == [
        "1,132 people visited our stores in November."]


def test_a_run_of_months_is_said_as_rising_or_falling():
    fb = feedback(kpi("Calls", [100, 100, 100, 100, 90, 80, 70]))
    assert fb["sections"]["D"]["needs_work"][0]["text"] == ("Calls went down to 70 in November, from 80 in October. "
                                                            "That's the lowest in 7 months. It has got worse every month since August.")
    fb = feedback(kpi("Waiting time", [100, 100, 100, 100, 90, 80, 70], "lower"))
    assert fb["sections"]["D"]["went_well"] == ["Waiting time went down to 70 in November, from 80 in October. "
                                                "That's the lowest in 7 months. It has improved every month since August."]
    # the this-month-only version never says better or worse
    fb = feedback(kpi("Calls", [100, 100, 100, 100, 90, 80, 70], headline=True))
    assert fb["this_month_only"]["sections"]["D"]["this_month"] == ["In November, calls came to 70."]


@pytest.mark.parametrize("values,direction,where", [
    ([100, 100, 100, 100, 120], "higher", "went_well"),
    ([100, 100, 100, 100, 80], "higher", "needs_work"),
    ([100, 100, 100, 100, 80], "lower", "went_well"),          # lower is better: fewer is good
    ([100, 100, 100, 100, 120], "lower", "needs_work"),
])
def test_better_goes_to_went_well_and_worse_to_needs_work(values, direction, where):
    fb = feedback(kpi("K", values, direction))
    sec = fb["sections"]["D"]
    other = "needs_work" if where == "went_well" else "went_well"
    assert len(sec[where]) == 1 and sec[other] == []
    assert len(fb[where]) == 1 and fb[other] == []


def test_about_the_same_is_within_5_percent_of_last_month():
    fb = feedback(kpi("K", [1, 1, 1, 100, 105]))
    assert fb["went_well"] == fb["needs_work"] == []
    assert fb["in_30_seconds"][0] == "Compared with October 2026, 1 number stayed about the same."


def test_neutral_kpis_are_never_judged():
    fb = feedback(kpi("Ad spend", [100, 100, 100, 100, 250], "neutral", fmt="currency"))
    assert fb["went_well"] == fb["needs_work"] == []
    assert not any("Ad spend" in t for t in texts(fb) if "Ad spend" in t and ("better" in t or "worse" in t))


def test_needs_work_is_in_order_of_importance_with_specific_actions():
    fb = feedback(kpi("A", [100, 100, 100, 100, 90]), kpi("B", [100, 100, 100, 100, 50]),
                  kpi("C", [100, 100, 100, 100, 130], "lower", action="Check the courier."),
                  kpi("W", [100, 100, 100, 100, 150]))
    assert [x["text"].split(" · ")[1].split()[0] for x in fb["needs_work"]] == ["A", "B", "C"]   # kpis.yaml order
    assert [x["action"] for x in fb["needs_work"]] == ["", "", "Check the courier."]   # specific or none
    assert fb["went_well"] == ["D · W went up to 150 in November, from 100 in October. That's the highest since July."]


def test_no_item_limit_and_each_number_in_one_list_only():
    ks = [kpi(f"K{i}", [100] * 6 + [50 + i]) for i in range(8)] + [kpi(f"G{i}", [100] * 6 + [150 + i]) for i in range(7)]
    fb = feedback(*ks)
    assert len(fb["needs_work"]) == 8 and len(fb["went_well"]) == 7
    named = [t.split(" · ")[1].split()[0] for t in fb["went_well"] + [x["text"] for x in fb["needs_work"]] + fb["data_to_fix"]]
    assert len(named) == len(set(named))


def test_headline_numbers_are_listed_first_in_their_department():
    fb = feedback(kpi("A", [100] * 6 + [120]), kpi("B", [100] * 6 + [110], headline=True))
    assert fb["sections"]["D"]["went_well"][0].startswith("B went up")


# ---------- data to fix and housekeeping ----------
def test_data_to_fix_lists_records_and_numbers_to_confirm_and_nothing_else_mentions_them():
    fb = feedback(
        kpi("Good", [100, 100, 100, 100, 120]),
        kpi("Confirm me", [1, 2, 3, 4, 5], confirm=True, note="check the page"),
        kpi("No source", None, unavailable=True),
        kpi("Broken", None, error="Column 'X' cannot be found."),
        kpi("Empty", [1, 2, 3, 4, None]),
        kpi("Young", [None, None, None, None, 5]),
        kpi("Open", [1, 2, 3, 4, 5], settled_to=3),
        kpi("Orders missing in POS", [5, 6, 7, 8, 9], housekeeping=True, block="Data housekeeping"),
        kpi("Nothing to fix", [5, 6, 7, 8, 0], housekeeping=True))
    groups = {g["key"]: g for g in fb["housekeeping"]}
    assert list(groups) == ["action", "confirm", "errors", "no_base", "settle", "no_data", "no_source"]
    assert groups["no_base"]["items"] == ["D · There is no October 2026 figure for young to compare with."]
    assert groups["settle"]["items"] == ["D · November's figures for open are still coming in."]
    fix = fb["data_to_fix"]
    assert "D · Orders missing in POS is still 9 (8 in October). Fix this in the store records." in fix
    assert not any("Confirm me" in x for x in fix)                     # on its ⚠ Not confirmed badge instead
    assert any("Confirm me is 5" in x for g in fb["housekeeping"] for x in g["items"])
    assert "D · Broken could not be read from Power BI. Fix it in Power BI." in fix
    assert not any("Young" in t or "Open" in t or "Empty" in t or "No source" in t for t in fix)   # FYI stays in the details
    assert fb["sections"]["D"]["data_to_fix"] and all(" · " not in t for t in fb["sections"]["D"]["data_to_fix"])
    body = " ".join(fb["went_well"] + [x["text"] for x in fb["needs_work"]] + fb["in_30_seconds"])
    for name in ("Confirm me", "No source", "Broken", "Empty", "Young", "Open", "Orders missing"):
        assert name not in body, name


def test_notes_go_to_data_to_fix_as_good_to_know():
    d = data_of(store_dept())
    d["notices"] = [{"dept": "Store Sales (POS)", "key": "store_missing_banjara", "value": 4,
                     "text": "Banjara Hills Hyderabad is not in the KOC branch group. Its 4 missing orders from November are not counted."}]
    n = len(d["month_keys"])
    fb = build_feedback(d, analyze_period(d, n - 1, n - 1, "prev"))
    g = next(g for g in fb["housekeeping"] if g["title"] == "Good to know")
    assert g["items"] == ["Store Sales (POS) · Banjara Hills Hyderabad is not in the KOC branch group. Its 4 missing "
                          "orders from November are not counted."]
    assert any("Banjara Hills" in t for t in fb["sections"]["Store Sales (POS)"]["data_to_fix"])


# ---------- in 30 seconds and store notes ----------
def store_dept(**extra):
    w = kpi("Walk-ins", [1500, 1400, 1500, 1465, 1452, 1778, 1132], key="store_walkins")
    c = kpi("Customers who ordered", [500, 500, 500, 509, 520, 690, 497], key="store_customers_ordered")
    conv = {"name": "Conversion rate", "key": "store_conversion_rate", "page": "P", "format": "percent",
            "dir": "higher", "combine": "ratio", "steady": 5, "values": None,
            "num": c["values"], "den": w["values"]}
    sales = kpi("Store sales", [9e6, 9e6, 9e6, 9e6, 9e6, 12393531, 8464398], fmt="currency", key="store_sales")
    return dept("Store Sales (POS)", w, c, conv, sales, owner="Store manager", **extra)


def test_in_30_seconds_tells_the_store_story_against_last_month():
    _, _, fb = run(store_dept())
    quick = " ".join(fb["in_30_seconds"])
    assert 2 <= len(fb["in_30_seconds"]) <= 5
    assert fb["in_30_seconds"][0] == "Compared with October 2026, 1 number got better and 3 got worse."
    assert fb["in_30_seconds"][1] == ("Walk-ins went down to 1,132 in November, from 1,778 in October. Conversion rate went up "
                                      "to 44% in November, from 39% in October. So the problem is getting people in, not "
                                      "selling to them.")
    assert "Store sales went down to ₹84.6 L in November, from ₹1.24 Cr in October." in quick
    only = fb["this_month_only"]["in_30_seconds"]
    assert only[0] == "In November, walk-ins came to 1,132. In November, conversion rate came to 44%."
    assert not any(re.search(r"better|worse|up from|down from|compared", t, re.I) for t in only)


def test_store_branch_and_staff_notes_never_name_staff():
    staff = {"key": "store_staff", "name": "Staff", "people": True, "sort_by": "customers_attended",
             "rank_by": "conversion_rate", "rank_min": ["customers_attended", 10], "movers_by": None,
             "columns": [{"key": "customers_attended"}, {"key": "customers_ordered"},
                         {"key": "conversion_rate", "same_as": ["customers_ordered", "customers_attended"]}],
             "rows": [[6, "Asha Rao", [40, 30, 0.75]], [6, "Ravi Kumar", [20, 5, 0.25]],
                      [6, "Meena", [30, 12, 0.4]], [6, "New joiner", [3, 3, 1.0]]]}
    branches = {"key": "store_branches", "name": "Branches", "people": False, "sort_by": "store_sales",
                "rank_by": "conversion_rate", "rank_min": ["walkins", 20], "movers_by": "store_sales",
                "columns": [{"key": "walkins"}, {"key": "customers_ordered"},
                            {"key": "conversion_rate", "ratio": ["customers_ordered", "walkins"]}, {"key": "store_sales"}],
                "rows": [[5, "Jayanagar", [90, 60, None, 700000]], [6, "Jayanagar", [91, 68, None, 738708]],
                         [5, "HSR Layout", [150, 40, None, 1500000]], [6, "HSR Layout", [158, 33, None, 1192145]],
                         [6, "Tiny", [5, 5, None, 1000]]]}
    d, res, fb = run(store_dept(segments=[staff, branches]))
    notes = " ".join(fb["sections"]["Store Sales (POS)"]["notes"])
    assert ("Among branches with enough visitors, Jayanagar turned the most into buyers: 75 out of every 100. "
            "HSR Layout turned the fewest: 21 out of every 100.") in notes
    assert ("Among store executives with enough customers, the best turned 75 out of every 100 visitors into buyers. "
            "The middle one turned 40 and the lowest 25.") in notes
    for name in ("Asha", "Ravi", "Meena", "New joiner"):
        assert name not in json.dumps(fb) and name not in json.dumps(build_input(d, res))


# ---------- the words ----------
WORDS = re.compile(r"(?<!on )\baverage\b|usual|3-month|three-month|baseline|momentum|\bsettled\b|attrition|\bstw\b|\bconv\b|"
                   r"\bdb\b|\bKPIs?\b|\bmeasures?\b|\bratios?\b", re.I)


def test_plain_words_no_average_and_every_number_comes_from_the_input():
    d, res, fb = run(store_dept(), dept("HR", kpi("Staff leaving %", [0.1] * 6 + [0.08], "lower", fmt="percent",
                                                  combine="average")))
    every = texts(fb) + [h for g in fb["housekeeping"] for h in [g["title"], *g["items"]]]
    for t in every:
        assert not BANNED.search(t), t
        assert not WORDS.search(t), t
    inp = build_input(d, res)
    assert check_numbers({k: v for k, v in fb.items() if k != "housekeeping"}, inp) == []


# ---------- feedback polish: follow-on groups, no general action, open records, No comparison order ----------
def store_with_follow_on(**over):
    ks = [kpi("Walk-ins", [1500] * 5 + [1778, 1132], key="store_walkins", action="Bring more people in."),
          kpi("Orders", [700] * 5 + [753, 539], key="store_orders"),
          kpi("Store sales", [1e7] * 5 + [12_400_000, 8_470_000], fmt="currency", key="store_sales"),
          kpi("Cards ordered", [2e5] * 5 + [280_000, 130_000], key="store_cards_ordered"),
          kpi("Average order value", [18000] * 5 + [17968, 17037], fmt="currency", key="store_aov",
              action="Show higher-value cards."),
          kpi("Walk-ins not attended", [3] * 6 + [1], "lower", key="store_walkins_not_attended")]
    d = dept("Store Sales (POS)", *ks)
    d["follow_on"] = [{"cause": "store_walkins", "action": over.get("action", ""),
                       "effects": ["store_orders", "store_sales", "store_cards_ordered", "store_walkins_not_attended"]}]
    return run(d)


def test_a_root_cause_and_the_drops_it_explains_are_one_item():
    _, _, fb = store_with_follow_on(action="Fewer visitors: check local promotion.")
    work = fb["sections"]["Store Sales (POS)"]["needs_work"]
    assert work[0] == {"text": "Walk-ins went down to 1,132 in November, from 1,778 in October. That's the lowest in 7 "
                               "months. Because of that, orders (539), store sales (₹84.7 L) and cards ordered (1.3 L) "
                               "also fell.",
                       "action": "Fewer visitors: check local promotion."}
    assert [x["text"].split()[0] for x in work] == ["Walk-ins", "Average"]          # AOV needs its own action
    assert fb["needs_work"][0]["text"].startswith("Store Sales (POS) · Walk-ins went down")
    assert not any(x["text"].startswith(("Orders", "Store sales", "Cards")) for x in work)
    # an effect that moved the other way (walk-ins not attended 3 -> 1, better) stays on its own, and is
    # too small a change to list as a win
    assert fb["sections"]["Store Sales (POS)"]["went_well"] == []


def test_without_a_group_action_the_cause_keeps_its_own():
    _, _, fb = store_with_follow_on()
    assert fb["sections"]["Store Sales (POS)"]["needs_work"][0]["action"] == "Bring more people in."


def test_a_follow_on_sentence_names_at_most_three_numbers():
    from koc_review.feedback.rules import because
    cause = {"r": {"value": 1, "base": 2}}
    effects = [{"k": {"name": f"N{i}", "format": "number"}, "r": {"value": i}} for i in range(1, 10)]
    assert because(cause, effects) == "Because of that, N1 (1), N2 (2) and N3 (3) also fell (6 more in details)."
    assert because(cause, effects[:3]) == "Because of that, N1 (1), N2 (2) and N3 (3) also fell."
    assert because({"r": {"value": 3, "base": 2}}, effects[:1]) == "Because of that, N1 (1) also rose."


def test_no_general_action_when_a_number_has_no_specific_one():
    fb = feedback(kpi("Leads", [100] * 6 + [50]))
    assert fb["needs_work"][0]["action"] == "" and "what changed" not in json.dumps(fb)


def test_data_to_fix_says_what_is_still_open_and_the_fix():
    k = kpi("Orders missing in POS", [5] * 5 + [62, 46], "lower", key="store_orders_missing_in_pos",
            housekeeping=True, say_open="{value} orders are still missing from POS", fix="Add them in POS.")
    fb = feedback(k)
    assert fb["data_to_fix"] == ["D · 46 orders are still missing from POS (62 in October). Add them in POS."]
    assert fb["this_month_only"]["data_to_fix"] == ["D · 46 orders are still missing from POS. Add them in POS."]
    assert fb["in_30_seconds"][-1] == "46 orders are still missing from POS."


def test_the_no_comparison_summary_follows_importance_with_no_highs_or_lows():
    def head(name, key, vals):
        return kpi(name, vals, key=key, headline=True)
    ds = [dept("Amazon", head("Amazon orders", "amazon_orders", [10] * 6 + [99])),
          dept("HR", head("Active employees", "hr_headcount", [80] * 6 + [87])),
          dept("Customer Support", head("Chats answered", "support_chats", [500] * 6 + [900])),
          dept("Logistics", head("Shipments", "logistics_shipments", [60] * 6 + [73]))]
    for d_, imp in zip(ds, (8, 7, 3, 4)):
        d_["importance"] = imp
    only = run(*ds)[2]["this_month_only"]["in_30_seconds"]
    assert [t.split(",")[1].split()[0] for t in only] == ["chats", "shipments", "active", "Amazon"]
    assert not any(re.search(r"highest|lowest|every month since", t) for t in only)


def test_a_win_needs_a_big_enough_change():
    from koc_review.feedback.rules import small_win

    def r(v, base):
        return {"value": v, "base": base, "delta_pct": (v - base) / base * 100}
    k = {"format": "number", "min_win": {"pct": 10.0, "units": 5.0}}
    assert small_win(k, r(1, 3))                 # 3 -> 1: -67%, but only 2 fewer
    assert small_win(k, r(105, 100))             # 5 more, but only 5%
    assert not small_win(k, r(120, 100))
    pct = {"format": "percent", "min_win": {"pct": 10.0, "units": 0.05}}
    assert not small_win(pct, r(0.44, 0.39))     # 5 points, 13%
    assert small_win(pct, r(0.42, 0.40))
    fb = feedback(kpi("Tiny", [3] * 6 + [1], "lower"), kpi("Big", [100] * 6 + [130]),
                  kpi("Picky", [100] * 6 + [130], min_win={"pct": 50.0, "units": 1.0}))
    assert [t.split(" · ")[1].split()[0] for t in fb["went_well"]] == ["Big"]


def test_a_follow_on_list_uses_the_short_name():
    from koc_review.feedback.rules import because
    e = {"k": {"name": "Out of every 100 people who found us on Google, how many visited", "format": "percent",
               "short": "people who found us on Google and visited"}, "r": {"value": 0.16}}
    assert because({"r": {"value": 1, "base": 2}}, [e]) == \
        "Because of that, people who found us on Google and visited (16%) also fell."


def google_and_walkins():
    ks = [kpi("Walk-ins", [1500] * 5 + [1778, 1132], key="store_walkins"),
          kpi("Orders", [700] * 5 + [753, 539], key="store_orders"),
          kpi("Times our Google listing was seen", [7000] * 5 + [7489, 7016], key="store_gmb_profile_count"),
          kpi("Google visit share", None, fmt="percent", combine="ratio", key="store_gmb_walkin_pct",
              num=[1500] * 5 + [1772, 1126], den=[7000] * 5 + [7489, 7016])]
    d = dept("Store Sales (POS)", *ks)
    d["follow_on"] = [
        {"type": "cause", "cause": "store_walkins", "effects": ["store_orders"], "action": ""},
        {"type": "together", "cause": "store_gmb_profile_count", "effects": ["store_gmb_walkin_pct"],
         "action": "Refresh the Google listing photos and offers, and reply to reviews.",
         "say": {"down": "Fewer people saw our Google listing ({value} times, down from {base}), and fewer of those "
                         "who saw it visited a store: {e1_per100} out of 100, down from {e1_base_per100}."}}]
    return run(d)[2]


def test_because_of_that_only_for_cause_groups_and_together_groups_join_with_and():
    fb = google_and_walkins()
    work = fb["sections"]["Store Sales (POS)"]["needs_work"]
    because = [x["text"] for x in work if "Because of that" in x["text"]]
    assert len(because) == 1 and because[0].startswith("Walk-ins went down")
    assert {"text": "Fewer people saw our Google listing (7,016 times, down from 7,489), and fewer of those who saw it "
                    "visited a store: 16 out of 100, down from 24.",
            "action": "Refresh the Google listing photos and offers, and reply to reviews."} in work
    assert len(work) == 2                                 # four numbers, two items


def test_a_together_group_without_its_own_wording_joins_the_sentences():
    from koc_review.feedback.rules import Ctx, together
    d, res, _ = run(dept("D", kpi("A", [10] * 6 + [5]), kpi("B", [20] * 6 + [10])))
    rows = [{"k": k, "r": r} for k, r in zip(d["depts"][0]["kpis"], res["depts"][0]["kpis"])]
    assert together(Ctx(d, res), rows[0], rows[1:], {}) == \
        "A went down to 5 in November, from 10 in October, and b went down to 10 in November, from 20 in October."


def test_lists_are_in_order_of_importance_with_cause_groups_first():
    hr = dept("HR", kpi("Staff", [10] * 6 + [5], key="hr_x", headline=True))
    hr["importance"] = 7
    store = dept("Store Sales (POS)", kpi("Carts", [100] * 6 + [50], key="store_carts"),
                 kpi("Walk-ins", [1500] * 6 + [1000], key="store_walkins"),
                 kpi("Orders", [700] * 6 + [500], key="store_orders"))
    store["importance"] = 1
    support = dept("Customer Support", kpi("Chats", [100] * 6 + [50], key="support_chats", headline=True))
    support["importance"] = 3
    amazon = dept("Amazon", kpi("Amazon orders", [100] * 6 + [50], key="amazon_orders"),
                  kpi("Delivered value", [100] * 6 + [50], key="amazon_delivered_value"))
    amazon["importance"] = 8
    amazon["follow_on"] = [{"type": "cause", "cause": "amazon_orders", "effects": ["amazon_delivered_value"], "action": ""}]
    store["follow_on"] = [{"type": "cause", "cause": "store_walkins", "effects": ["store_orders"], "action": ""}]
    fb = run(hr, amazon, store, support)[2]
    firsts = [x["text"].split(" · ")[1].split(" went")[0] for x in fb["needs_work"]]
    assert firsts == ["Walk-ins", "Amazon orders", "Carts", "Chats", "Staff"]
