"""Rule-based feedback: one comparison basis per line, housekeeping kept apart, insight rules."""
import re

import pytest

from koc_review.analysis.period import analyze_period
from koc_review.feedback.ai import build_input, check_numbers
from koc_review.feedback.rules import build_feedback, describe_change
from koc_review.powerbi.fetch import fmt_value

MONTHS = ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
FULL = ["May 2026", "June 2026", "July 2026", "August 2026", "September 2026", "October 2026", "November 2026"]


def kpi(name, values, direction="higher", fmt="number", **flags):
    return {"name": name, "page": "P", "format": fmt, "dir": direction, "combine": "sum", "target": None,
            "warn": 10, "scored": direction != "neutral", "values": values, **flags}


def dept(name, *kpis, owner="Owner"):
    return {"name": name, "owner": owner, "kpis": list(kpis)}


def data_of(*depts):
    n = len(depts[0]["kpis"][0]["values"])
    return {"month_keys": MONTHS[-n:], "months_full": FULL[-n:],
            "months": [f[:3] + " 26" for f in FULL[-n:]], "depts": list(depts)}


def run(*depts):
    d = data_of(*depts)
    n = len(d["month_keys"])
    res = analyze_period(d, n - 1, n - 1, "prev")
    return d, res, build_feedback(d, res)


def feedback(*kpis):
    return run(dept("D", *kpis))[2]


def texts(fb, skip=("housekeeping",)):
    """Every line of the feedback except the given keys (top level and per section)."""
    out = [fb["overall_summary"], *fb["top_priorities"], *fb["cross_department_insights"]]
    out += [g["title"] + " " + i for g in fb["priority_groups"] for i in g["items"]]
    out += [a["action"] for a in fb["action_plan"]]
    for s in fb["sections"].values():
        out += [s["summary"]] + [x for key in ("went_well", "needs_attention", "recommendations")
                                 if key not in skip for x in s[key]]
    return out


# ---------- wording ----------
@pytest.mark.parametrize("direction,values,expected", [
    ("higher", [100, 150], "K rose 50.0% to 150 (better)"),
    ("lower", [100, 150], "K rose 50.0% to 150 (worse)"),
    ("neutral", [100, 50], "K fell 50.0% to 50"),
])
def test_describe_change_still_separates_direction_and_judgement(direction, values, expected):
    d = data_of(dept("D", kpi("K", values, direction)))
    r = analyze_period(d, 1, 1, "prev")["depts"][0]["kpis"][0]
    assert describe_change(d["depts"][0]["kpis"][0], r) == expected


def test_judged_against_target_with_the_change_as_context():
    fb = feedback(kpi("Store Sales", [12_393_531, 8_394_938], fmt="currency", target=8_292_810))
    assert fb["sections"]["D"]["went_well"] == [
        "Store Sales ₹83,94,938, on target (₹82,92,810); down 32.3% from October's ₹1,23,93,531."]


@pytest.mark.parametrize("values,target,where,status", [
    ([100, 120], 100, "went_well", "on target"),          # on target, improved
    ([150, 120], 100, "went_well", "on target"),          # on target, got worse: still only went well
    ([50, 95], 100, "needs_attention", "slightly off target"),   # watch, improved: only needs attention
    ([50, 80], 100, "needs_attention", "off target"),     # off track, improved a lot
])
def test_a_kpi_is_in_exactly_one_list_decided_by_its_status(values, target, where, status):
    sec = feedback(kpi("K", values, target=target))["sections"]["D"]
    other = "needs_attention" if where == "went_well" else "went_well"
    assert len(sec[where]) == 1 and sec[where][0].startswith(f"K {values[1]}, {status} ({target});")
    assert sec[other] == []


def test_lower_is_better_kpi_up_and_off_target():
    fb = feedback(kpi("Cost per Lead", [35, 106], "lower", "currency", target=50))
    assert fb["sections"]["D"]["needs_attention"] == [
        "Cost per Lead ₹106, off target (₹50); up 202.9% from October's ₹35."]
    assert fb["sections"]["D"]["went_well"] == []


def test_no_kpi_in_both_lists_on_real_shaped_data():
    data, _, fb = run(*nov_depts())
    listed = 0
    for d in data["depts"]:
        sec = fb["sections"][d["name"]]
        for k in d["kpis"]:
            hits = [key for key in ("went_well", "needs_attention")
                    if any(x.startswith(k["name"] + " ") for x in sec[key])]
            assert len(hits) <= 1, (d["name"], k["name"], hits)
            listed += len(hits)
    assert listed == 11      # every judged KPI is listed once


def test_neutral_kpis_are_never_judged():
    fb = feedback(kpi("Shipments", [100, 200], "neutral"), kpi("K", [1, 2], target=1))
    sec = fb["sections"]["D"]
    assert not any("Shipments" in x for x in sec["went_well"] + sec["needs_attention"] + sec["recommendations"])
    assert not any("Shipments" in x for x in fb["top_priorities"] + [a["action"] for a in fb["action_plan"]])
    _, _, fb = run(*nov_depts())
    for x in texts(fb):
        if "Ad Spend" in x or "Chats Attended" in x:
            assert not re.search(r"\b(better|worse)\b", x), x


def test_peak_month_wording():
    rising = [10, 11, 12, 13, 14, 20, 15]           # October is the 6-month high
    fb = feedback(kpi("Bills", rising, target=10))
    assert "down 25.0% from October's 6-month high of 20" in fb["sections"]["D"]["went_well"][0]
    not_peak = [10, 25, 12, 13, 14, 20, 15]          # June was higher
    assert "6-month high" not in feedback(kpi("Bills", not_peak, target=10))["sections"]["D"]["went_well"][0]
    short = [14, 20, 15]                               # fewer than 6 months: can't say
    assert "6-month high" not in feedback(kpi("Bills", short, target=10))["sections"]["D"]["went_well"][0]
    gap = [10, None, 12, 13, 14, 20, 15]
    assert "6-month high" not in feedback(kpi("Bills", gap, target=10))["sections"]["D"]["went_well"][0]


# ---------- priorities ----------
def test_priorities_are_grouped_off_track_then_watch_worst_gap_first_and_no_admin_items():
    fb = feedback(kpi("A", [100, 80], target=100),            # off track, -20%
                  kpi("B", [100, 50], target=100),            # off track, -50%
                  kpi("C", [100, 95], target=100),            # watch
                  kpi("OK", [100, 120], target=100),
                  kpi("Pending", [1, 2], confirm=True), kpi("NoTarget", [1, 2]))
    assert [g["title"] for g in fb["priority_groups"]] == ["Off track", "Watch"]
    assert fb["priority_groups"][0]["items"] == [
        "D · B · 50 vs target 100 · down 50.0% from October's 100",
        "D · A · 80 vs target 100 · down 20.0% from October's 100"]
    assert fb["priority_groups"][1]["items"] == ["D · C · 95 vs target 100 · down 5.0% from October's 100"]
    assert fb["top_priorities"][0] == "Off track · D · B · 50 vs target 100 · down 50.0% from October's 100"
    assert not any(re.search(r"confirm|agree|target for", p, re.I) for p in fb["top_priorities"])


# ---------- housekeeping ----------
def housekeeping_kpis():
    return [kpi("Pending", [1, 2], confirm=True),
            kpi("Verified", [1, 2], confirm=True, verified=True),
            kpi("Empty", [5, None], target=5),
            kpi("Broken", [None, None], error="Integer vs Text"),
            kpi("Sourceless", [None, None], unavailable=True),
            kpi("NoTarget", [1, 2]),
            kpi("Unsettled", [100, 40], target=100, settled_to=0)]


def test_housekeeping_lists_every_data_problem_and_nothing_else_mentions_them():
    fb = feedback(*housekeeping_kpis(), kpi("Fine", [100, 120], target=100), kpi("Bad", [100, 50], target=100))
    hk = fb["housekeeping"]
    assert [(g["title"], g["owner"], g["count"], g["items"]) for g in hk] == [
        ("Agree targets", "department heads", 2, ["D · Verified: numbers verified", "D · NoTarget"]),
        ("Confirm against Power BI", "report owner", 1, ["D · Pending"]),
        ("Not settled yet", "FYI", 1, ["D · Unsettled: latest month still open"]),
        ("No data this month", "FYI", 1, ["D · Empty"]),
        ("Source errors – fix in Power BI", "report owner", 1, ["D · Broken: Integer vs Text"]),
        ("No Power BI source yet", "FYI", 1, ["D · Sourceless"]),
    ]   # no unreliable baselines here: that (empty) group is left out
    assert fb["sections"]["D"]["housekeeping"] == [
        g | {"items": [i.removeprefix("D · ") for i in g["items"]]} for g in hk]
    names = ("Pending", "Verified", "Empty", "Broken", "Sourceless", "NoTarget", "Unsettled")
    for line in texts(fb):
        assert not any(n in line for n in names), line
    assert [a["action"] for a in fb["action_plan"]] == ["Investigate Bad: 50 vs target 100."]


def logistics_international(sep=58_677.6):
    return kpi("Shipping Cost / Order (International)", [8_000, 8_807, 12_710, 12_162.6, sep, 20_575, 14_736.7],
               "lower", "currency", target=27_750, target_source="baseline", target_basis="avg Aug–Oct 2026")


def test_unreliable_baseline_goes_to_housekeeping_only():
    _, _, fb = run(dept("Logistics", logistics_international(), kpi("Avg Delivery Days", [6] * 5 + [6.3, 5.7],
                                                                    "lower", "days", target=5.9)))
    assert fb["housekeeping"] == [{
        "title": "Unreliable baselines – agree a target", "owner": "department heads", "count": 1,
        "items": ["Logistics · Shipping Cost / Order (International): baseline ₹27,750 (avg Aug–Oct 2026): "
                  "September 2026 was ₹58,678, more than twice the other months (₹12,163 and ₹20,575)"]}]
    for line in texts(fb):
        assert "International" not in line, line
    # not scored: only Avg Delivery Days counts
    assert fb["sections"]["Logistics"]["summary"].startswith("Health 100/100 (1 of 1 = 100; based on 1 KPI")


@pytest.mark.parametrize("sep,flagged", [(58_677.6, True), (33_000, True), (32_737.6, False), (20_000, False)])
def test_baseline_outlier_rule_is_more_than_twice_the_median_of_the_other_two(sep, flagged):
    # the other two are 12,162.6 and 20,575: median 16,368.8, twice that 32,737.6
    _, _, fb = run(dept("Logistics", logistics_international(sep)))
    assert bool(fb["housekeeping"]) is flagged


# ---------- insights ----------
def nov_depts():
    """Shaped like the real November 2026 data (May–Nov 2026)."""
    return [
        dept("Store Sales (POS)",
             kpi("Store Sales", [6_100_000, 6_010_449, 5_420_847, 4_675_277, 7_809_634, 12_393_531, 8_394_938],
                 fmt="currency", target=8_292_810),
             kpi("Bills", [390, 393, 393, 388, 551, 752, 532], target=564),
             kpi("Gross Walk-ins", [1_200, 1_214, 1_279, 1_228, 1_389, 1_778, 1_132], target=1_465),
             kpi("Conversion Rate %", [0.27, 0.277, 0.284, 0.284, 0.349, 0.388, 0.437], fmt="percent", target=0.34),
             owner="Store manager"),
        dept("Social Media Ads",
             kpi("Ad Spend", [230_000, 238_400, 249_574, 159_643, 193_546, 107_742, 274_013], "neutral", "currency"),
             kpi("Leads", [2_200, 2_267, 2_815, 2_774, 3_582, 3_111, 2_589], target=3_156),
             kpi("Cost per Lead", [101, 105.161, 88.659, 57.55, 54.033, 34.633, 105.837], "lower", "currency",
                 target=50),
             kpi("Paid reach", [7e6, 7_787_561, 13_165_794, 8_183_552, 9_139_508, 5_111_044, 16_904_406],
                 target=7_478_035),
             owner="Marketing head"),
        dept("Customer Support",
             kpi("Chats Attended", [4_000, 4_500, 4_737, 4_806, 7_291, 6_740, 10_765], "neutral"),
             kpi("Conversion Rate", [0.01, 0.01, 0.01, 0.01, 0.009, 0.0095, 0.007], fmt="percent", target=0.01),
             kpi("Avg Response Time", [4, 4, 3.919, 3.481, 4.352, 4.023, 3.153], "lower", "minutes", target=4),
             owner="Support lead"),
        dept("Logistics", logistics_international(),
             kpi("Avg Delivery Days", [6, 6.4, 5.1, 5.5, 5.7, 6.348, 5.686], "lower", "days", target=5.9),
             owner="Logistics head"),
        dept("Sales Calls", kpi("Total Calls", [1, 2, 3, 4, 5, 6, 7]), owner="Sales head"),
        dept("HR", kpi("Attrition %", [0.08, 0.083, 0.09, 0.072, 0.133, 0.093, 0.081], "lower", "percent",
                       target=0.099), owner="HR head"),
    ]


def insights_of(*depts):
    return run(*depts)[2]["cross_department_insights"]


def without(depts, dept_name, kpi_name):
    return [dept(d["name"], *[k for k in d["kpis"] if k["name"] != kpi_name], owner=d["owner"])
            if d["name"] == dept_name else d for d in depts]


def test_all_insight_rules_fire_on_real_shaped_data():
    ins = insights_of(*nov_depts())
    assert ins == [
        "Spend vs results (change vs October): Ad Spend rose 154.3% to ₹2,74,013 while Leads fell 16.8% to "
        "2,589; Cost per Lead rose 205.6% to ₹106.",
        "Reach vs leads (change vs October): Paid reach rose 230.7% to 1,69,04,406 while Leads fell 16.8% to 2,589.",
        "Store funnel (change vs October): Gross Walk-ins fell 36.3% from October's 6-month high to 1,132, "
        "Bills fell 29.3% from October's 6-month high to 532 and Store Sales fell 32.3% from October's 6-month "
        "high to ₹83,94,938; Conversion Rate % rose 12.6% to 43.7%.",
        "Support load vs outcome (change vs October): Chats Attended rose 59.7% to 10,765; Conversion Rate fell "
        "26.3% to 0.7% and Avg Response Time fell 21.6% to 3.2 min.",
        "Largest drop among scored KPIs (change vs October): Store Sales (POS) · Gross Walk-ins fell 36.3% from "
        "October's 6-month high to 1,132.",
    ]


@pytest.mark.parametrize("dept_name,kpi_name,gone", [
    ("Social Media Ads", "Ad Spend", "Spend vs results"),
    ("Social Media Ads", "Leads", "Spend vs results"),
    ("Social Media Ads", "Paid reach", "Reach vs leads"),
    ("Store Sales (POS)", "Bills", "Store funnel"),
    ("Store Sales (POS)", "Gross Walk-ins", "Store funnel"),
    ("Customer Support", "Chats Attended", "Support load"),
])
def test_an_insight_needs_its_kpis(dept_name, kpi_name, gone):
    ins = insights_of(*without(nov_depts(), dept_name, kpi_name))
    assert not any(x.startswith(gone) for x in ins)
    assert any(x.startswith("Largest drop") for x in ins)       # the other rules still fire


def test_insights_need_a_previous_value_and_skip_kpis_to_confirm():
    depts = nov_depts()
    depts[1]["kpis"][0]["values"][-2] = None              # no October Ad Spend
    assert not any(x.startswith("Spend vs results") for x in insights_of(*depts))
    depts = nov_depts()
    depts[2]["kpis"][0]["confirm"] = True                  # Chats Attended to confirm
    assert not any(x.startswith("Support load") for x in insights_of(*depts))


def test_spend_and_results_moving_together_say_and():
    depts = nov_depts()
    depts[1]["kpis"][1]["values"][-1] = 4_000             # Leads up too
    ins = insights_of(*depts)
    assert ins[0].startswith("Spend vs results (change vs October): Ad Spend rose 154.3% to ₹2,74,013 and Leads "
                             "rose 28.6% to 4,000")


def test_largest_drop_ignores_neutral_and_lower_is_better_kpis_and_needs_a_drop():
    ins = insights_of(dept("D", kpi("Spend", [100, 10], "neutral"), kpi("Time", [100, 20], "lower", target=50),
                           kpi("Orders", [100, 90], target=50), kpi("Bills", [100, 70], target=50)))
    assert ins == ["Largest drop among scored KPIs (change vs October): D · Bills fell 30.0% to 70."]
    assert insights_of(dept("D", kpi("Orders", [100, 110], target=50))) == []


# ---------- recommendations, action plan, summary ----------
def test_recommendations_are_one_question_per_gap_naming_the_owner():
    _, _, fb = run(*nov_depts())
    social = fb["sections"]["Social Media Ads"]
    assert social["recommendations"] == [
        "Cost per Lead +205.6% while Ad Spend +154.3% and Leads −16.8% (₹106 vs target ₹50): review where the "
        "spend went with Marketing head.",
        "Leads −16.8% while Ad Spend +154.3% (2,589 vs target 3,156): review campaign targeting with Marketing head.",
    ]
    store = fb["sections"]["Store Sales (POS)"]["recommendations"]
    assert store == [
        "Gross Walk-ins 1,132 vs target 1,465: what changed in footfall? Review with Store manager.",
        "Bills −29.3% and Gross Walk-ins −36.3% (532 vs target 564): how much is footfall and how much is "
        "in-store conversion? Review with Store manager.",
    ]
    all_recs = [r for s in fb["sections"].values() for r in s["recommendations"]]
    assert not any("Agree a plan" in r for r in all_recs)
    assert len(all_recs) == sum(len(s["needs_attention"]) for s in fb["sections"].values())


def test_generic_recommendation_is_a_question():
    fb = feedback(kpi("Orders", [100, 80], target=100))
    assert fb["sections"]["D"]["recommendations"] == [
        "Orders 80 vs target 100: what changed since October? Review with Owner."]


def test_executive_summary_order_and_length():
    _, _, fb = run(*nov_depts())
    s = fb["overall_summary"]
    sentences = re.split(r"(?<=\.)\s+(?=[A-Z])", s)
    assert 3 <= len(sentences) <= 5, sentences
    assert sentences[0].startswith("November 2026: overall health ")
    assert sentences[1].startswith("Store: Store Sales fell 32.3%")
    assert sentences[2].startswith("Social: Ad Spend rose 154.3% to ₹2,74,013 while Leads fell 16.8%")
    assert sentences[3].startswith("Support: Chats Attended rose 59.7%")
    assert sentences[4].startswith("Logistics 100/100 (1 KPI, low confidence) with every judged KPI on target; "
                                   "HR 100/100 (1 KPI, low confidence) with every judged KPI on target")
    # low-confidence departments not written above get a clause; then what's not scored
    assert s.endswith("; Customer Support 50/100 (2 KPIs, low confidence) rests on few KPIs; "
                      "Sales Calls is not scored yet; and 2 items are listed under Data housekeeping.")


def test_department_line_says_what_the_score_rests_on():
    fb = feedback(kpi("A", [1, 2], target=1))
    assert fb["sections"]["D"]["summary"].startswith("Health 100/100 (1 of 1 = 100; based on 1 KPI, low confidence)")
    fb = feedback(*[kpi(n, [1, 2], target=1) for n in "ABC"])
    assert fb["sections"]["D"]["summary"].startswith("Health 100/100 (3 of 3 = 100; based on 3 KPIs)")


def test_every_number_in_the_text_comes_from_the_input():
    data, res, fb = run(*nov_depts())
    inp = build_input(data, res)
    inp["monthly"] = [fmt_value(v, k["format"]) for d in data["depts"] for k in d["kpis"]
                      for v in k["values"] if v is not None]
    assert check_numbers(fb, inp) == []
    fb["cross_department_insights"].append("Leads fell 17.9% to 2,589.")
    assert check_numbers(fb, inp) == ["'17.9%' in cross_department_insights[5]"]


def test_counts_match_the_lists():
    data, res, fb = run(*nov_depts(), dept("Amazon", kpi("Cancelled Orders", [1, 1, 1, 4, 3, 10, 4], "lower",
                                                        target=6, target_source="baseline",
                                                        target_basis="avg Aug–Oct 2026"),
                                            kpi("Total Orders", [1, 2, 3, 8, 13, 20, 13], target=14)))
    for rd in res["depts"]:
        sec, c = fb["sections"][rd["name"]], rd["counts"]
        assert c["good"] == len(sec["went_well"]), rd["name"]
        assert c["watch"] + c["bad"] == len(sec["needs_attention"]), rd["name"]
    off = next(g for g in fb["priority_groups"] if g["title"] == "Off track")["items"]
    watch = next(g for g in fb["priority_groups"] if g["title"] == "Watch")["items"]
    assert res["counts"]["bad"] == len(off) and res["counts"]["watch"] == len(watch)
    c = res["counts"]
    assert (f"with {c['good']} of {c['good'] + c['watch'] + c['bad']} scored KPIs on target, "
            f"{c['watch']} slightly off and {c['bad']} off target.") in fb["overall_summary"]
    assert c["baseline_unreliable"] == 2       # Logistics International + Amazon Cancelled Orders
    amazon = fb["sections"]["Amazon"]
    assert amazon["summary"].startswith("Health 50/100 (0.5 of 1 = 50; based on 1 KPI, low confidence): "
                                        "0 on track, 1 watch, 0 off track.")


def test_key_kpis_are_listed_first_in_their_department():
    fb = feedback(kpi("A", [100, 120], target=100), kpi("B", [100, 120], target=100, priority=True),
                  kpi("C", [100, 50], target=100), kpi("D", [100, 95], target=100, priority=True))
    sec = fb["sections"]["D"]
    assert [x.split(" ")[0] for x in sec["went_well"]] == ["B", "A"]
    assert [x.split(" ")[0] for x in sec["needs_attention"]] == ["D", "C"]     # key first, then worst first
    assert [x.split(" ")[0] for x in sec["recommendations"]] == ["D", "C"]
