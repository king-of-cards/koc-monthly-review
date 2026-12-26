"""Rule-based feedback in plain words, each number compared with the comparison month (last month):
"in 30 seconds", What went well (Better), What needs work (Worse, each with an action), Data to fix,
the same three lists per department, store notes, never any target or average talk."""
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
    assert fb["format"] == FORMAT == 3 and fb["source"] == "rules"
    assert (fb["period"], fb["compared_with"]) == ("November 2026", "October 2026")
    assert set(fb) >= {"in_30_seconds", "overall_summary", "went_well", "needs_work", "data_to_fix", "sections", "housekeeping"}
    assert set(fb["sections"]["D"]) >= {"went_well", "needs_work", "data_to_fix", "housekeeping"}
    assert fb["overall_summary"] == " ".join(fb["in_30_seconds"])
    for old in ("top_priorities", "wins", "act_on", "action_plan", "priority_groups", "cross_department_insights"):
        assert old not in fb


# ---------- one line per number, against the comparison month ----------
def test_kpi_line_says_value_comparison_month_and_six_month_context():
    fb = feedback(kpi("Walk-ins", [1500, 1500, 1500, 1465, 1452, 1778, 1132]))
    assert fb["sections"]["D"]["needs_work"] == [{
        "text": "Walk-ins: 1,132, lower than October (1,778); lowest in 6 months.",
        "action": "Ask the Owner what changed since October."}]
    assert fb["needs_work"][0]["text"] == "D · Walk-ins: 1,132, lower than October (1,778); lowest in 6 months."


def test_a_run_of_months_is_said_as_rising_or_falling():
    fb = feedback(kpi("Calls", [100, 100, 100, 100, 90, 80, 70]))
    assert fb["sections"]["D"]["needs_work"][0]["text"] == "Calls: 70, lower than October (80); lowest in 6 months; falling for 3 months."
    fb = feedback(kpi("Waiting time", [100, 100, 100, 100, 90, 80, 70], "lower"))
    assert fb["sections"]["D"]["went_well"] == ["Waiting time: 70, lower than October (80); lowest in 6 months; falling for 3 months."]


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
    assert fb["in_30_seconds"][0] == ("November 2026 compared with October 2026: 0 better, 1 about the same and 0 worse "
                                      "(about the same).")


def test_neutral_kpis_are_never_judged():
    fb = feedback(kpi("Ad spend", [100, 100, 100, 100, 250], "neutral", fmt="currency"))
    assert fb["went_well"] == fb["needs_work"] == []
    assert not any("Ad spend" in t for t in texts(fb) if "Ad spend" in t and ("better" in t or "worse" in t))


def test_needs_work_is_biggest_drop_first_with_an_action_each():
    fb = feedback(kpi("A", [100, 100, 100, 100, 90]), kpi("B", [100, 100, 100, 100, 50]),
                  kpi("C", [100, 100, 100, 100, 130], "lower", action="Check the courier."),
                  kpi("W", [100, 100, 100, 100, 150]))
    assert [x["text"].split(" · ")[1].split(":")[0] for x in fb["needs_work"]] == ["B", "C", "A"]
    assert fb["needs_work"][1]["action"] == "Check the courier."
    assert all(x["action"] for x in fb["needs_work"])
    assert fb["went_well"] == ["D · W: 150, higher than October (100); highest since July 2026."]


def test_no_item_limit_and_each_number_in_one_list_only():
    ks = [kpi(f"K{i}", [100] * 6 + [50 + i]) for i in range(8)] + [kpi(f"G{i}", [100] * 6 + [150 + i]) for i in range(7)]
    fb = feedback(*ks)
    assert len(fb["needs_work"]) == 8 and len(fb["went_well"]) == 7
    named = [t.split(" · ")[1].split(":")[0] for t in fb["went_well"] + [x["text"] for x in fb["needs_work"]] + fb["data_to_fix"]]
    assert len(named) == len(set(named))


def test_headline_numbers_are_listed_first_in_their_department():
    fb = feedback(kpi("A", [100] * 6 + [120]), kpi("B", [100] * 6 + [110], headline=True))
    assert fb["sections"]["D"]["went_well"][0].startswith("B: ")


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
    assert groups["no_base"]["items"] == ["D · Young: no data for October"]
    assert groups["settle"]["items"] == ["D · Open: this month's figures are still coming in"]
    fix = fb["data_to_fix"]
    assert any(t.startswith("D · Orders missing in POS: 9") for t in fix)
    assert any(t.startswith("D · Confirm me") for t in fix) and any(t.startswith("D · Broken") for t in fix)
    assert not any("Young" in t or "Open" in t or "Empty" in t or "No source" in t for t in fix)   # FYI stays in the details
    assert fb["sections"]["D"]["data_to_fix"] and all(" · " not in t for t in fb["sections"]["D"]["data_to_fix"])
    body = " ".join(fb["went_well"] + [x["text"] for x in fb["needs_work"]] + fb["in_30_seconds"])
    for name in ("Confirm me", "No source", "Broken", "Empty", "Young", "Open", "Orders missing"):
        assert name not in body, name


def test_notes_go_to_data_to_fix_as_good_to_know():
    d = data_of(store_dept())
    d["notices"] = [{"dept": "Store Sales (POS)", "key": "store_missing_banjara", "value": 4,
                     "text": "Banjara Hills Hyderabad is not in the KOC branch group, so its missing orders are not counted (Nov: 4)"}]
    n = len(d["month_keys"])
    fb = build_feedback(d, analyze_period(d, n - 1, n - 1, "prev"))
    g = next(g for g in fb["housekeeping"] if g["title"] == "Good to know")
    assert g["items"] == ["Store Sales (POS) · Banjara Hills Hyderabad is not in the KOC branch group, so its missing "
                          "orders are not counted (Nov: 4)"]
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
    assert quick.startswith("November 2026 compared with October 2026: 1 better, 0 about the same and 3 worse")
    assert "1,132" in quick and "October" in quick and "more of them bought" in quick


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
    assert "20.9% (HSR Layout)" in notes and "74.7% (Jayanagar)" in notes
    assert "75.0%" in notes and "40.0%" in notes and "25.0%" in notes
    for name in ("Asha", "Ravi", "Meena", "New joiner"):
        assert name not in json.dumps(fb) and name not in json.dumps(build_input(d, res))


# ---------- the words ----------
WORDS = re.compile(r"\baverage\b|usual|3-month|three-month|baseline|momentum|\bsettled\b|attrition|\bstw\b|\bconv\b|\bdb\b|\bKPIs?\b", re.I)


def test_plain_words_no_average_and_every_number_comes_from_the_input():
    d, res, fb = run(store_dept(), dept("HR", kpi("Staff leaving %", [0.1] * 6 + [0.08], "lower", fmt="percent",
                                                  combine="average")))
    every = texts(fb) + [h for g in fb["housekeeping"] for h in [g["title"], *g["items"]]]
    for t in every:
        assert not BANNED.search(t), t
        assert not WORDS.search(t), t
    inp = build_input(d, res)
    assert check_numbers({k: v for k, v in fb.items() if k != "housekeeping"}, inp) == []
