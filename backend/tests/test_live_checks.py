"""Live cross-checks: each kpis.yaml check queries the report's own card (its measure with the page's
filters) at run time. The numbers read off the pages by hand up to 24 Dec 2026 are kept only as this
one-off fixture."""
import json
from pathlib import Path

import pytest

from fake_http import FakeSession, ok
from koc_review.config import KPI, Filter, load_config
from koc_review.powerbi.client import PowerBIClient
from koc_review.powerbi.fetch import (
    _kpi_record, allowed_gap, check_status, compare, cross_checks, run_live_checks,
)

FIX = json.loads((Path(__file__).parent / "fixtures" / "power_bi_readings.json").read_text(encoding="utf-8"))
CARDS = [r for r in FIX["readings"] if r["read_on"] == "2026-12-24"]          # the cards read on 24 Dec
OURS_ON_26_DEC = {"store_orders": 539, "store_wa_sent": 74, "store_wa_delivered_pct": 0.6622}
WS = "ws1"


def test_every_hand_reading_now_has_a_live_check():
    pos = next(d for d in load_config().departments if d.name == "Store Sales (POS)")
    assert len(CARDS) == 22
    for r in CARDS:
        k = pos.kpi(r["kpi"])
        label = r["source"].split(" / ", 1)[1]
        c = next((c for c in k.checks if c["label"] == label), None)
        assert c is not None, (r["kpi"], label)
        assert any(c.get(x) for x in ("measure", "column", "dax")) and "values" not in c and "value" not in c
        assert (".." in r["period"]) == bool(c.get("from"))
    # nothing in kpis.yaml is typed in by hand any more
    for d in load_config().departments:
        for k in d.kpis:
            assert not any("values" in c or "value" in c for c in k.checks), k.name


def test_the_new_live_checks_are_configured():
    pos = next(d for d in load_config().departments if d.name == "Store Sales (POS)")
    want = {"store_customer_budget": "Full Potential Budget", "store_budget_won": "Converted Budget",
            "store_walkins_not_ordered": "Not Converted count", "store_walkins_not_attended": "Non Interaction"}
    for key, measure in want.items():
        (c,) = pos.kpi(key).checks
        assert c["measure"] == measure and c["page"] == "Over view " and c["date_column"] == "Date Dimension[Date]"


@pytest.mark.parametrize("ours, theirs, fmt, want", [
    (539, 538, "number", "info (ours − theirs = +1, +0.2%; within ±0.5%)"),         # 0.5% of 538 = 2.7 > 1
    (74, 73, "number", "info (ours − theirs = +1, +1.4%; within ±1)"),
    (75, 73, "number", "MISMATCH (ours − theirs = +2, +2.7%; over ±1 / ±0.5%)"),
    (1005, 1000, "number", "info (ours − theirs = +5, +0.5%; within ±0.5%)"),       # ±0.5% when larger
    (1006, 1000, "number", "MISMATCH (ours − theirs = +6, +0.6%; over ±1 / ±0.5%)"),
    (0.6622, 0.6712, "percent", "MISMATCH (ours − theirs = -0.009, -1.3%; over ±0.5%)"),
    (538, 538, "number", "match"),
])
def test_drift_tolerance(ours, theirs, fmt, want):
    assert compare(ours, theirs, fmt) == want
    assert allowed_gap(73, "number") == 1 and allowed_gap(1000, "number") == 5


def test_the_24_dec_readings_against_our_26_dec_values():
    """Data moved between 24 and 26 Dec: within the drift allowance for the two counts, not for the %."""
    got = {}
    for r in CARDS:
        if r["period"] == "2026-11" and r["kpi"] in OURS_ON_26_DEC:
            fmt = "percent" if r["kpi"].endswith("_pct") else "number"
            got[r["kpi"]] = compare(OURS_ON_26_DEC[r["kpi"]], r["value"], fmt)
    assert got["store_orders"].startswith("info (") and "within" in got["store_orders"]
    assert got["store_wa_sent"].startswith("info (") and "within ±1" in got["store_wa_sent"]
    assert got["store_wa_delivered_pct"].startswith("MISMATCH")


def test_run_live_checks_queries_the_card_with_the_page_filters():
    """A fake Power BI returns the 24 Dec readings for the card's own query."""
    page = [Filter("Kwik Engage[Unique Number]", "eq", "Unique")]
    k = KPI("WhatsApp messages sent", key="wa", page="Kwik", measure="Total Count", filters=page,
            date_column="Kwik Engage[Campaign date]",
            checks=[{"label": "Total messages card", "measure": "Total Count",
                     "filter": [{"column": "Kwik Engage[Unique Number]", "value": "Unique"}], "tolerance_pct": 0},
                    {"label": "Total messages card (10 May – 18 Dec)", "measure": "Total Count",
                     "filter": [{"column": "Kwik Engage[Unique Number]", "value": "Unique"}],
                     "from": "2026-05-10", "to": "2026-12-18", "tolerance_pct": 0},
                    {"label": "Another card", "measure": "Other Count", "tolerance_pct": 0}])
    seen = []

    def handler(body):
        dax = body["queries"][0]["query"]
        seen.append(dax)
        if "ROW(" in dax:
            return ok({"results": [{"tables": [{"rows": [{"[Value]": 692}]}]}]})
        if "[Other Count]" in dax:
            return ok({"results": [{"tables": [{"rows": [{"[Y]": 2026, "[M]": 11, "[Value]": 80}]}]}]})
        return ok({"results": [{"tables": [{"rows": [{"[Y]": 2026, "[M]": 10, "[Value]": 166},
                                                     {"[Y]": 2026, "[M]": 11, "[Value]": 73}]}]}]})
    client = PowerBIClient(lambda: "tok", sleep=lambda s: None,
                           session=FakeSession({("POST", f"/groups/{WS}/datasets/d1/executeQueries"): handler}))
    rec = _kpi_record(k) | {"values": [160, 166, 74]}
    rec["range_values"] = {"2026-05-10..2026-12-18": 693}
    run_live_checks(client, WS, "d1", "POS", k, rec, ["2026-09", "2026-10", "2026-11"])
    month, rng, other = rec["checks"]
    assert month["theirs"] == {"2026-09": None, "2026-10": 166, "2026-11": 73} and month["same_query"] is True
    assert rng["theirs"] == {"2026-05-10..2026-12-18": 692} and rng["same_query"] is True
    assert other["same_query"] is False
    assert all('[Unique Number] = "Unique"' in q for q in seen if "Total Count" in q)       # the page's filter
    assert k.checks[0].get("theirs") is None                                                # config untouched
    result = {"months": ["2026-09", "2026-10", "2026-11"], "end": "2026-11", "departments": [{
        "name": "Store", "report": "POS", "breakdowns": [], "segments": [], "error": None, "kpis": [rec]}]}
    got = {(c["label"], c["month"]): c["result"] for c in cross_checks(result)}
    assert got[("Total messages card", "2026-10")] == "match (same query as ours)"
    assert got[("Total messages card", "2026-11")] == "info (ours − theirs = +1, +1.4%; within ±1)"
    assert got[("Total messages card", "2026-09")] == "no value"
    assert got[("Total messages card (10 May – 18 Dec)", "2026-05-10..2026-12-18")].endswith("within ±0.5%)")
    assert got[("Another card", "2026-11")].startswith("MISMATCH")
    assert not check_status(result)[("Store", "wa")]["checked"]          # a mismatch this run: ⚠


def test_a_failed_check_query_is_reported_not_fatal():
    k = KPI("A", key="a", page="P", measure="M", date_column="D[Date]",
            checks=[{"label": "card", "measure": "Broken", "tolerance_pct": 0}])

    def handler(body):
        return ok({"results": [{"error": {"code": "x", "message": "boom"}}]}) if "Broken" in body["queries"][0]["query"] \
            else ok({"results": [{"tables": [{"rows": []}]}]})
    client = PowerBIClient(lambda: "tok", sleep=lambda s: None,
                           session=FakeSession({("POST", f"/groups/{WS}/datasets/d1/executeQueries"): handler}))
    rec = _kpi_record(k) | {"values": [1, 2, 3]}
    run_live_checks(client, WS, "d1", "R", k, rec, ["2026-09", "2026-10", "2026-11"])
    result = {"months": ["2026-09", "2026-10", "2026-11"], "end": "2026-11", "departments": [{
        "name": "D", "report": "R", "breakdowns": [], "segments": [], "error": None, "kpis": [rec]}]}
    (c,) = cross_checks(result)
    assert c["result"].startswith("no value (the check's query failed")
