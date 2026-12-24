"""Rule-based feedback in plain words, each number compared with the last 3 months: Better -> wins, Worse -> priorities (biggest gap first),
housekeeping kept apart, Store and cross-department insight rules, never any target talk."""
import json
import re

import pytest

from koc_review.analysis.period import analyze_period
from koc_review.feedback.ai import BANNED, build_input, check_numbers
from koc_review.feedback.rules import build_feedback, record_text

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
    out = [fb["overall_summary"], *fb["top_priorities"], *fb["wins"], *fb["cross_department_insights"]]
    out += [a["action"] for a in fb["action_plan"]]
    for s in fb["sections"].values():
        out += [s["summary"], *s["went_well"], *s["needs_attention"], *s["recommendations"]]
    return out


# ---------- one line per KPI, vs its usual level ----------
def test_kpi_line_says_value_usual_level_gap_and_change():
    fb = feedback(kpi("Walk-ins", [1500, 1500, 1500, 1465, 1452, 1478, 1132]))
    assert fb["sections"]["D"]["needs_attention"] == [
        "Walk-ins: 1,132, lower than the last 3 months (average 1,465); lowest on record; "
        "down 23.4% from October's 1,478."]


@pytest.mark.parametrize("values,direction,where", [
    ([100, 100, 100, 100, 120], "higher", "went_well"),
    ([100, 100, 100, 100, 80], "higher", "needs_attention"),
    ([100, 100, 100, 100, 80], "lower", "went_well"),          # lower is better: below usual is good
    ([100, 100, 100, 100, 120], "lower", "needs_attention"),
])
def test_better_is_a_win_and_worse_a_priority(values, direction, where):
    fb = feedback(kpi("K", values, direction))
    sec = fb["sections"]["D"]
    other = "needs_attention" if where == "went_well" else "went_well"
    assert len(sec[where]) == 1 and sec[other] == []
    assert (len(fb["wins"]), len(fb["top_priorities"])) == ((1, 0) if where == "went_well" else (0, 1))


def test_steady_kpis_are_in_neither_list():
    fb = feedback(kpi("K", [100, 100, 100, 100, 103]))
    assert fb["wins"] == fb["top_priorities"] == [] and fb["sections"]["D"]["went_well"] == []
    assert fb["sections"]["D"]["summary"] == ("About the same as usual: 0 better, 1 about the same and 0 worse than "
                                              "the last 3 months. Only 1 number could be compared.")


def test_neutral_kpis_are_never_judged():
    fb = feedback(kpi("Ad spend", [100, 100, 100, 100, 250], "neutral", fmt="currency"))
    assert fb["wins"] == fb["top_priorities"] == [] and fb["action_plan"] == []
    assert not any("Ad spend" in t for t in fb["sections"]["D"]["went_well"] + fb["sections"]["D"]["needs_attention"])


def test_priorities_are_worse_kpis_biggest_gap_first():
    fb = feedback(kpi("A", [100, 100, 100, 100, 90]), kpi("B", [100, 100, 100, 100, 50]),
                  kpi("C", [100, 100, 100, 100, 130], "lower"), kpi("W", [100, 100, 100, 100, 150]))
    assert [p.split(" · ")[1].split(":")[0] for p in fb["top_priorities"]] == ["B", "C", "A"]
    assert fb["priority_groups"] == [{"title": "Worse than usual", "items": fb["top_priorities"]}]
    assert [a["priority"] for a in fb["action_plan"]] == ["High", "High", "Medium"]       # ≤ −20% is High
    assert fb["action_plan"][0]["action"] == ("B: 50 against a 3-month average of 100 (−50.0%). "
                                              "Ask the team what changed this month.")
    assert fb["wins"][0].startswith("D · W: 150, higher than the last 3 months (average 100)")
    assert [a.split(" – ")[1].split(":")[0] for a in fb["act_on"]] == ["B", "C", "A"]     # 3 things to act on


def test_act_on_puts_worse_headline_numbers_first():
    fb = feedback(kpi("A", [100] * 6 + [50]), kpi("B", [100] * 6 + [80], headline=True, action="Call the branches."),
                  kpi("C", [100] * 6 + [60]), kpi("D", [100] * 6 + [70]))
    assert len(fb["act_on"]) == 3
    assert fb["act_on"][0] == "D – B: 80 against a 3-month average of 100 (−20.0%). Call the branches. (Owner)"
    assert [a.split(" – ")[1].split(":")[0] for a in fb["act_on"][1:]] == ["A", "C"]


def test_no_priorities_when_nothing_is_worse():
    fb = feedback(kpi("A", [100, 100, 100, 100, 120]))
    assert fb["top_priorities"] == [] and fb["priority_groups"] == []


# ---------- records ----------
def test_best_month_since_and_on_record():
    d = data_of(dept("D", kpi("K", [50, 10, 20, 30, 40, 45, 60]), kpi("L", [10, 9, 8, 7, 6, 5, 4], "lower"),
                     kpi("N", [10, 90, 20, 30, 40, 50, 60]), kpi("S", [10, 20, 30, 40])))
    ks = d["depts"][0]["kpis"]
    assert record_text(ks[0], 6, FULL) == "best month on record"
    assert record_text(ks[1], 6, FULL) == "best month on record"          # lower is better: a low is the best
    assert record_text(ks[2], 6, FULL) == "best month since June 2026"
    assert record_text(ks[3], 3, FULL) == "best month on record"
    assert record_text(kpi("U", [100, 90, 80, 70]), 3, FULL) == "lowest on record"
    assert record_text(kpi("R", [10, 50, 40, 45]), 3, FULL) is None       # beaten only 2 months back
    assert record_text(kpi("T", [10, 20]), 1, FULL) is None               # too little history


# ---------- housekeeping ----------
def test_housekeeping_lists_every_data_problem_and_nothing_else_mentions_them():
    fb = feedback(
        kpi("Good", [100, 100, 100, 100, 120]),
        kpi("Confirm me", [1, 2, 3, 4, 5], confirm=True, note="check the page"),
        kpi("No source", None, unavailable=True),
        kpi("Broken", None, error="Column 'X' cannot be found."),
        kpi("Empty", [1, 2, 3, 4, None]),
        kpi("Young", [None, None, None, 4, 5]),
        kpi("Open", [1, 2, 3, 4, 5], settled_to=3),
        kpi("Orders missing in POS", [5, 6, 7, 8, 9], housekeeping=True, block="Data housekeeping"),
        kpi("Nothing to fix", [5, 6, 7, 8, 0], housekeeping=True))
    groups = {g["title"]: g for g in fb["housekeeping"]}
    assert list(groups) == ["Fix in the store records (Alert report)", "Being checked against Power BI",
                            "Too new to compare", "Too early to judge", "No data this month",
                            "Problem reading the data – fix in Power BI", "No data source yet"]
    assert groups["Fix in the store records (Alert report)"]["items"] == [
        "D · Orders missing in POS: 9 (up 12.5% from October's 8)"]
    assert groups["Being checked against Power BI"]["items"] == ["D · Confirm me"]
    assert groups["Too new to compare"]["items"] == ["D · Young: 1 of the 3 months before have data"]
    assert groups["Too early to judge"]["items"] == ["D · Open: this month's figures are still coming in"]
    body = " ".join(texts(fb))
    for name in ("Confirm me", "No source", "Broken", "Empty", "Young", "Open", "Orders missing"):
        assert name not in body, name
    assert fb["sections"]["D"]["housekeeping"][0]["items"] == ["Orders missing in POS: 9 (up 12.5% from October's 8)"]


# ---------- insights ----------
def store_dept(**extra):
    w = kpi("Walk-ins", [1500, 1400, 1500, 1465, 1452, 1778, 1132], key="store_walkins")
    c = kpi("Customers who ordered", [500, 500, 500, 509, 520, 690, 497], key="store_customers_ordered")
    conv = {"name": "Conversion rate", "key": "store_conversion_rate", "page": "P", "format": "percent",
            "dir": "higher", "combine": "ratio", "steady": 5, "values": None,
            "num": c["values"], "den": w["values"]}
    sales = kpi("Store sales", [9e6, 9e6, 9e6, 9e6, 9e6, 12393531, 8464398], fmt="currency", key="store_sales")
    return dept("Store Sales (POS)", w, c, conv, sales, owner="Store manager", **extra)


def test_store_footfall_vs_conversion_insight():
    _, _, fb = run(store_dept())
    ins = fb["cross_department_insights"]
    assert ("Store: Fewer visitors, but more of them bought compared with October: walk-ins fell 36.3% to 1,132, "
            "conversion rate 38.8% → 43.9%. The issue is getting people into the stores, not selling to them.") in ins
    quick = " ".join(fb["in_30_seconds"])
    assert 2 <= len(fb["in_30_seconds"]) <= 5
    assert "Fewer people visited the stores (1,132, lowest in 6 months" in quick and "but more of them bought" in quick
    assert "1 number was better than usual" in quick


def test_store_branch_and_staff_insights_never_name_staff():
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
    ins = " ".join(fb["cross_department_insights"])
    assert "Branch conversion ranges from 20.9% (HSR Layout) to 74.7% (Jayanagar) among branches with 20+ walk-ins" in ins
    assert "Biggest branch move in store sales compared with October: HSR Layout ₹11.9 lakh (down 20.5% from ₹15.0 lakh)" in ins
    assert ("Staff: 3 executives attended 10+ customers; the top executive converts 75.0%, the median 40.0%, "
            "the lowest 25.0%.") in ins
    for name in ("Asha", "Ravi", "Meena", "New joiner"):
        assert name not in json.dumps(fb) and name not in json.dumps(build_input(d, res))


def test_missing_lead_source_and_budget_data_insight():
    hk = dict(housekeeping=True, fmt="percent", combine="average")
    _, _, fb = run(store_dept(), )
    d = store_dept()
    d["kpis"] += [kpi("Walk-ins with lead source missing (%)", [0.1] * 6 + [0.2], key="store_lead_source_missing", **hk),
                  kpi("Walk-ins with budget band blank (%)", [0.1] * 6 + [0.223], key="store_budget_band_blank", **hk)]
    _, _, fb = run(d)
    assert ("Store: Missing data: 20.0% of walk-ins have no lead source and 22.3% of walk-ins have no budget band, "
            "which hides where customers come from and what they want to spend.") in fb["cross_department_insights"]


def test_social_spend_vs_results_and_furthest_below_usual():
    social = dept("Social Media Ads",
                  kpi("Ad spend", [1e5] * 6 + [2.74e5], "neutral", fmt="currency", key="social_ad_spend"),
                  kpi("Leads (messages)", [3100] * 6 + [2589], key="social_leads"),
                  owner="Social media lead")
    _, _, fb = run(social)
    ins = fb["cross_department_insights"]
    assert ins[0] == ("Ad spend and what it brought (change from October): Ad spend rose 174.0% to ₹2.7 lakh while "
                      "Leads (messages) fell 16.5% to 2,589.")
    assert ins[-1] == ("Furthest worse than usual: Social Media Ads · Leads (messages) 2,589 against a 3-month "
                       "average of 3,100 (−16.5%).")
    assert fb["sections"]["Social Media Ads"]["recommendations"] == [
        "Leads (messages) 2,589 against a 3-month average of 3,100 (−16.5%), with Ad spend +174.0% from October: "
        "ask what changed in the campaigns and audiences with the Social media lead."]


def test_an_insight_needs_its_kpis():
    social = dept("Social Media Ads", kpi("Leads (messages)", [3100] * 6 + [2589], key="social_leads"))
    _, _, fb = run(social)
    assert not any(i.startswith("Ad spend and what it brought") for i in fb["cross_department_insights"])


# ---------- the words ----------
def test_never_target_talk_and_every_number_comes_from_the_input():
    d, res, fb = run(store_dept(), dept("HR", kpi("Staff leaving %", [0.1] * 6 + [0.08], "lower", fmt="percent",
                                                  combine="average")))
    for t in texts(fb):
        assert not BANNED.search(t), t
    inp = build_input(d, res)
    assert check_numbers({k: v for k, v in fb.items() if k != "housekeeping"}, inp) == []


def test_summary_counts_and_verdict():
    fb = feedback(kpi("A", [100] * 6 + [120]), kpi("B", [100] * 6 + [80]), kpi("C", [100] * 6 + [130]))
    assert fb["overall_summary"].startswith(
        "November 2026: across 1 department, 2 numbers were better than usual, 0 about the same and 1 worse "
        "(mostly better than usual).")


def test_headline_numbers_are_listed_first_in_their_department():
    fb = feedback(kpi("A", [100] * 6 + [120]), kpi("B", [100] * 6 + [110], headline=True))
    assert fb["sections"]["D"]["went_well"][0].startswith("B: ")


JARGON = re.compile(r"usual level|momentum|\bsettled\b|baseline|\bstw\b|\bconv\b|\bdb\b|\bKPIs?\b", re.I)


def test_rules_use_plain_words():
    d, res, fb = run(store_dept(), dept("HR", kpi("Staff leaving %", [0.1] * 6 + [0.08], "lower", fmt="percent",
                                                  combine="average")))
    every = texts(fb) + fb["in_30_seconds"] + fb["act_on"] + [h for g in fb["housekeeping"] for h in [g["title"], *g["items"]]]
    for t in every:
        assert not JARGON.search(t), t


def test_notes_go_under_data_housekeeping():
    d = data_of(store_dept())
    d["notices"] = [{"dept": "Store Sales (POS)", "key": "store_missing_banjara", "value": 4,
                     "text": "Banjara Hills Hyderabad is not in the KOC branch group, so its missing orders are not counted (Nov: 4)"}]
    n = len(d["month_keys"])
    fb = build_feedback(d, analyze_period(d, n - 1, n - 1, "prev"))
    g = next(g for g in fb["housekeeping"] if g["title"] == "Good to know")
    assert g["items"] == ["Store Sales (POS) · Banjara Hills Hyderabad is not in the KOC branch group, so its missing "
                          "orders are not counted (Nov: 4)"]
