"""Fetch result -> dashboard data object, rules feedback, and the randomised dev sample."""
import json

from koc_review.analysis.dashboard import build_dashboard_data
from koc_review.analysis.period import analyze_period
from koc_review.analysis.sample_data import make_sample
from koc_review.analysis.text import format_period
from koc_review.paths import SAMPLE_DATA_FILE

from test_powerbi_fetch import fetched, seg_fetched, write_cfg  # noqa: F401  (pytest fixtures)


def dept(data, name="Shop"):
    return next(d for d in data["depts"] if d["name"] == name)


def k(data, name, dept_name="Shop"):
    return next(x for x in dept(data, dept_name)["kpis"] if x["name"] == name)


def test_shape(fetched, tmp_path):
    result, _ = fetched
    data = build_dashboard_data(result, write_cfg(tmp_path))
    assert data["version"] == 3
    assert data["month_keys"] == ["2026-08", "2026-09", "2026-10", "2026-11"]
    assert data["months"][-1] == "Nov 26" and data["months_full"][-1] == "November 2026"
    assert data["data_range"] == {"first": 0, "last": 3}
    assert data["default"] == {"from": 3, "to": 3, "compare": "prev"}
    shop = dept(data)
    assert [p["name"] for p in shop["pages"]] == ["Main", "Delay", "Branches", "Raw"]
    assert shop["pages"][3] == {"name": "Raw", "note": "raw data, no KPI", "confirm": True}
    names = [x["name"] for x in shop["kpis"]]
    assert "Delivered" not in names  # hidden helper
    d = k(data, "Delivered %")
    assert d["key"] == "delivered_pct" and d["block"] == "Main" and d["steady"] == 5 and d["judged"]
    assert "target" not in d and "warn" not in d
    assert d["combine"] == "ratio" and d["num"] == [90, 99, 96, 117] and d["den"] == [100, 110, 120, 130]
    assert k(data, "Late")["src"]["date_guessed"] is True
    assert k(data, "Broken")["error"] and k(data, "Broken")["values"] is None
    assert k(data, "Attendance %")["unavailable"] is True
    assert k(data, "X", "Missing")["error"]
    b = shop["breakdowns"][0]
    assert [3, "North", 50.0] in b["rows"] and [2, "North", 45.0] in b["rows"]
    assert "Orders[Branch]" in b["src"]["detail"]
    json.dumps(data)  # serialisable


def test_missing_data_stays_null_and_comparisons_say_no_data(fetched, tmp_path):
    result, _ = fetched
    data = build_dashboard_data(result, write_cfg(tmp_path))
    late = k(data, "Late")
    assert late["values"] == [2.5, 3.0, None, None]
    res = analyze_period(data, 3, 3, "prev")
    r = next(x for x in res["depts"][0]["kpis"] if x["name"] == "Late")
    assert r["value"] is None and r["state"] == "no_data" and r["delta_pct"] is None
    text = format_period(data, res)
    assert "Late" in text and "no data" in text
    assert "0.0 days" not in text


def test_rules_feedback(fetched, tmp_path):
    result, _ = fetched
    fb = build_dashboard_data(result, write_cfg(tmp_path))["fb"]
    assert fb["source"].startswith("rules")
    assert fb["period"] == "November 2026"
    assert fb["format"] == 3 and fb["compared_with"] == "October 2026"
    assert fb["in_30_seconds"][0].startswith("November 2026 compared with October 2026: 2 better, 1 about the same and 0 worse")
    assert 1 <= len(fb["in_30_seconds"]) <= 5 and isinstance(fb["needs_work"], list)
    assert "target" not in json.dumps(fb).lower()
    assert set(fb["sections"]) == {"Shop", "Missing"}
    # a source error is housekeeping, not an action
    errors = next(g for g in fb["housekeeping"] if g["title"] == "Problem reading the data – fix in Power BI")
    assert any("Broken" in h for h in errors["items"])
    assert not any("Broken" in x["text"] for x in fb["needs_work"])
    assert any("Broken" in t for t in fb["data_to_fix"])


def test_sample_keeps_structure_but_not_numbers(fetched, tmp_path):
    result, _ = fetched
    cfg = write_cfg(tmp_path)
    real = build_dashboard_data(result, cfg, with_feedback=False)
    s = make_sample(result, cfg, seed=1)
    assert s["month_keys"] == real["month_keys"] and s["generated"] == "sample"
    for rd, sd in zip(real["depts"], s["depts"]):
        assert [x["name"] for x in rd["kpis"]] == [x["name"] for x in sd["kpis"]]
        for rk, sk in zip(rd["kpis"], sd["kpis"]):
            rv, sv = rk["values"], sk["values"]
            assert (rv is None) == (sv is None)
            if rv:
                assert [v is None for v in rv] == [v is None for v in sv]  # gaps kept
                assert rv != sv
    assert make_sample(result, cfg, seed=1) == s  # reproducible
    assert "fb" in s


def test_sample_people_segments_are_anonymised_and_rates_consistent():
    import random

    from koc_review.analysis.sample_data import _random_segment
    seg = {"people": True, "columns": [
        {"key": "attended"}, {"key": "ordered"}, {"key": "rate", "same_as": ["ordered", "attended"]},
        {"key": "conv", "ratio": ["ordered", "attended"]}],
        "rows": [[3, "Asha", [10.0, 4.0, 0.4, None]], [3, "Ravi", [20.0, 5.0, 0.25, None]],
                 [2, "Asha", [5.0, 1.0, 0.2, None]]]}
    _random_segment(random.Random(1), seg)
    assert {r[1] for r in seg["rows"]} == {"Executive 1", "Executive 2"}
    for _, _, (att, ordered, rate, conv) in seg["rows"]:
        assert ordered <= att and rate == ordered / att and conv == ordered / att


def test_checked_in_sample_is_the_new_shape():
    data = json.loads(SAMPLE_DATA_FILE.read_text(encoding="utf-8"))
    assert data["version"] == 3 and data["generated"] == "sample"
    res = analyze_period(data, data["default"]["from"], data["default"]["to"], data["default"]["compare"])
    assert res["summary"]["judged"] > 0             # the dev sample shows Better / Steady / Worse
    for d in data["depts"]:
        for b in d["breakdowns"]:
            if "executive" in b["name"].lower():
                assert all(r[1].startswith("Executive ") for r in b["rows"])
        for sg in d["segments"]:
            if sg["people"]:                             # staff names never reach the sample
                assert sg["rows"] and all(r[1].startswith("Executive ") for r in sg["rows"])
    store = next(d for d in data["depts"] if d["name"] == "Store Sales (POS)")
    assert {s["key"] for s in store["segments"]} >= {"store_branches", "store_staff", "store_lead_sources"}
    assert store["blocks"][:2] == ["Footfall & conversion", "Sales value"]


def test_sample_notes_hide_real_counts():
    from koc_review.analysis.sample_data import _scrub
    assert _scrub("Includes canceled orders (1,285 so far).") == "Includes canceled orders (… so far)."
    assert _scrub("check it is a fraction (0.05 = 5%).") == "check it is a fraction (0.05 = 5%)."
    assert "1,285" not in SAMPLE_DATA_FILE.read_text(encoding="utf-8")


def test_settle_months_marks_the_report_month_unsettled(fetched, tmp_path):
    result, _ = fetched
    cfg = write_cfg(tmp_path)
    shop = cfg.departments[0]
    shop.kpi("Delivered %").settle_months = 1
    data = build_dashboard_data(result, cfg)
    d = k(data, "Delivered %")
    assert d["settle"] == 1 and d["settled_to"] == 2              # Oct (index 2) settled, Nov not
    assert k(data, "Orders")["settled_to"] is None
    res = analyze_period(data, 3, 3, "prev")
    r = next(x for x in res["depts"][0]["kpis"] if x["name"] == "Delivered %")
    assert r["state"] == "not_settled" and r["value"] == 0.9
    assert analyze_period(data, 2, 2, "prev")["depts"][0]["kpis"][1]["state"] != "not_settled"


def test_confirm_set_in_config_after_the_fetch_still_counts(fetched, tmp_path):
    result, _ = fetched
    cfg = write_cfg(tmp_path)
    o = cfg.departments[0].kpi("Orders")
    o.confirm, o.judged = True, False             # marked to confirm after the fetch was made
    data = build_dashboard_data(result, cfg)
    assert k(data, "Orders")["confirm"] is True
    assert analyze_period(data, 3, 3, "prev")["depts"][0]["kpis"][0]["state"] == "to_confirm"


def test_a_segment_with_hide_until_filled_is_left_off_while_every_key_is_blank(seg_fetched, tmp_path):
    from test_powerbi_fetch import seg_cfg
    cfg = seg_cfg(tmp_path)
    src = next(s for s in cfg.departments[0].segments if s.key == "sources")
    src.hide_until_filled = True
    fsrc = next(s for s in seg_fetched["departments"][0]["segments"] if s["key"] == "sources")
    filled = [r["key"] for r in fsrc["rows"]]
    assert any(k not in (None, "", "(not filled in)") for k in filled)
    keys = lambda: {s["key"] for s in build_dashboard_data(seg_fetched, cfg, with_feedback=False)["depts"][0]["segments"]}
    assert keys() == {"staff", "sources"}                               # has real values: shown
    for r in fsrc["rows"]:
        r["key"] = "(not filled in)"
    assert keys() == {"staff"}                                          # all blank: hidden
    src.hide_until_filled = False
    assert keys() == {"staff", "sources"}


def test_report_month_is_the_last_month_and_empty_blocks_are_listed(fetched, tmp_path):
    from koc_review.analysis.dashboard import hidden_blocks
    result, _ = fetched
    data = build_dashboard_data(result, write_cfg(tmp_path))
    last = len(data["month_keys"]) - 1
    assert data["default"]["to"] == last and data["default"]["from"] == last
    assert data["hidden_blocks"] == hidden_blocks(data, last)
    for d in data["depts"]:                                    # a block with only empty numbers is hidden
        for kp in d["kpis"]:
            kp["values"] = [1] * last + [None] if kp.get("values") else kp.get("values")
        for b in d.get("breakdowns") or []:
            b["rows"] = [r for r in b["rows"] if r[0] != last]
        for sg in d.get("segments") or []:
            sg["rows"] = [r for r in sg["rows"] if r[0] != last]
    hidden = hidden_blocks(data, last)
    assert hidden and all(" / " in h for h in hidden)
