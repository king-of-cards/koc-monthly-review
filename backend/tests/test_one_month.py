"""Strictly one month: every number is filtered to its month (or left out), checks over a date range,
the snapshot grace rule, and notes from hidden helper numbers."""
from datetime import date

from koc_review.config import KPI, ColumnSource, Department, Filter, load_config
from koc_review.powerbi.fetch import (_kpi_record, cross_checks, detail_query, fetch_department, filter_dax, kpi_query,
                                      notices, period_label, range_query, snapshot_too_late,
                                      to_verify_markdown)


# ---------- every configured query is month-filtered ----------
def test_every_configured_number_is_filtered_to_its_month():
    """A KPI, breakdown or segment without the month's date filter would show other months' data."""
    from koc_review.powerbi.fetch import breakdown_query, segment_query
    for d in load_config().departments:
        for k in d.kpis:
            if k.unavailable or k.ratio:
                continue
            body = kpi_query(k, ["2026-11"]).split("RETURN", 1)[1]
            if k.date_filter == "snapshot":
                assert "__start" not in body, (d.name, k.key)          # today's value: see the grace rule
                continue
            assert "< __end" in body, (d.name, k.key)
            if k.date_filter != "up_to_month_end":
                assert ">= __start" in body, (d.name, k.key)
        for b in d.breakdowns:
            q = breakdown_query(b, ["2026-11"])
            assert ">= __start" in q and "< __end" in q, (d.name, b.key)
        for s in d.segments:
            q = segment_query(s, ["2026-11"])
            assert ">= __start" in q and "< __end" in q, (d.name, s.key)


def test_status_counts_use_the_status_at_the_months_end():
    pw = next(d for d in load_config().departments if d.name == "Production Workflow")
    q = kpi_query(pw.kpi("production_jobs_completed"), ["2026-11"])
    assert "[last_modified_date] < __end" in q            # backed by the step history (a live check)
    for key in ("production_jobs_cancelled", "production_jobs_in_progress"):   # the report's own definition
        assert "__end" not in " ".join(f.op for f in pw.kpi(key).filters) and "before_month_end" not in \
            [f.op for f in pw.kpi(key).filters], key
    assert "[moved_at] < __end" in kpi_query(pw.kpi("production_turnaround_days"), ["2026-11"])
    hr = next(d for d in load_config().departments if d.name == "HR")
    assert "Employee Current Status" not in kpi_query(hr.kpi("hr_headcount"), ["2026-11"])


def test_month_end_filter_ops():
    assert filter_dax(Filter("T[Done]", "before_month_end")) == "'T'[Done] < __end"
    assert filter_dax(Filter("T[Done]", "from_month_end")) == "'T'[Done] >= __end"


# ---------- snapshots ----------
def test_snapshot_grace_period():
    assert not snapshot_too_late("2026-11", date(2026, 12, 1))
    assert not snapshot_too_late("2026-11", date(2026, 12, 3))
    assert snapshot_too_late("2026-11", date(2026, 12, 4))
    assert snapshot_too_late("2026-11", date(2026, 12, 24))
    assert not snapshot_too_late("2026-12", date(2027, 1, 2))          # across the year end


def test_a_late_snapshot_is_left_out_not_shown_as_the_months_value():
    k = KPI(name="Pending", page="P", column=ColumnSource("Jobs", "count_rows"), date_filter="snapshot",
            combine="last")
    calls = []

    class C:
        def execute_query(self, *a):
            calls.append(a)
            return [{"Y": 2026, "M": 11, "Value": 72}]
    recs, _, _ = fetch_department(C(), "w", "d", "D", Department("D", "R", kpis=[k]), ["2026-10", "2026-11"],
                                  today=date(2026, 12, 24))
    assert recs[0]["values"] == [None, None] and recs[0]["left_out"] and calls == []
    assert "left out" in recs[0]["warnings"][0]


# ---------- checks over a date range ----------
def test_range_query_covers_both_days():
    k = KPI(name="Sent", page="P", measure="Total Count", date_column="Kwik Engage[Campaign date]",
            filters=[Filter("Kwik Engage[Unique Number]", "eq", "Unique")])
    q = range_query(k, "2026-05-10", "2026-12-18")
    assert "VAR __start = DATE(2026, 5, 10)" in q and "VAR __end = DATE(2026, 12, 18) + 1" in q
    assert "'Kwik Engage'[Unique Number] = \"Unique\"" in q and "[Campaign date] >= __start" in q


def test_period_label():
    assert period_label("2026-11") == "Nov 2026"
    assert period_label("2026-05-10..2026-12-18") == "10 May – 18 Dec 2026"
    assert period_label("2025-12-01..2026-01-31") == "1 Dec 2025 – 31 Jan 2026"


def _rec(key, values, checks=None, **kw):
    r = _kpi_record(KPI(name=key, key=key, page="Kwik Engage Analytics", measure="M", date_column="D[Date]",
                        **kw), Department("Store", "POS"))
    return r | {"values": values, "checks": checks or []}


def test_range_and_info_checks():
    sales = _rec("sales", [1313737, 712374], [
        {"label": "Net total conv", "measure": "Net Total Converted Value", "from": "2026-05-10", "to": "2026-12-18",
         "tolerance_pct": 1, "theirs": {"2026-05-10..2026-12-18": 4.02e6}},          # queried live
        {"label": "Net Total db", "kpi": "db", "info": True}])
    sales["format"] = "currency"
    sales["range_values"] = {"2026-05-10..2026-12-18": 4019525}
    db = _rec("db", [967484, 356265], hidden=True)
    result = {"months": ["2026-10", "2026-11"], "end": "2026-11", "departments": [{
        "name": "Store", "report": "POS", "breakdowns": [], "segments": [], "error": None,
        "kpis": [sales, db]}]}
    got = {(c["label"], c["month"]): c["result"] for c in cross_checks(result)}
    assert got[("Net total conv", "2026-05-10..2026-12-18")].startswith("info (ours − theirs = -475")
    assert "within ±1%" in got[("Net total conv", "2026-05-10..2026-12-18")]
    assert got[("Net Total db", "2026-11")] == "info (ours − theirs = +356,109, +100.0%; shown, not checked)"
    md = to_verify_markdown(result)
    assert "10 May – 18 Dec 2026" in md and "MISMATCH" not in md


# ---------- notes from hidden helpers ----------
def test_notice_shown_only_when_above_zero():
    text = "Banjara Hills Hyderabad is not in the KOC branch group. Its {n} missing orders from {month} are not counted."
    rec = _rec("banjara", [1, 4], hidden=True, notice=text)
    result = {"months": ["2026-10", "2026-11"], "end": "2026-11", "departments": [{
        "name": "Store Sales", "report": "POS", "breakdowns": [], "segments": [], "error": None,
        "kpis": [rec]}]}
    (n,) = notices(result)
    assert n["text"].endswith("Its 4 missing orders from November are not counted.") and n["dept"] == "Store Sales"
    assert "## Notes" in to_verify_markdown(result) and "Its 4 missing orders from November" in to_verify_markdown(result)
    rec["values"] = [1, 0]
    assert notices(result) == [] and "(Nov:" not in to_verify_markdown(result)


def test_notice_detail_and_plurals():
    text = "{n} returned parcel{s} not found in the shipment log ({detail}). Add {it} to MASTER."
    rec = _rec("missing", [0, 1], hidden=True, notice=text)
    result = {"months": ["2026-10", "2026-11"], "end": "2026-11", "departments": [{
        "name": "KOC Logistics", "report": "KOC Logistics", "breakdowns": [], "segments": [], "error": None,
        "kpis": [rec]}]}
    rec["notice_detail"] = "LR …0854 booked 4 Nov"
    assert notices(result)[0]["text"] == \
        "1 returned parcel not found in the shipment log (LR …0854 booked 4 Nov). Add it to MASTER."
    rec["values"], rec["notice_detail"] = [0, 2], "LR …0854 booked 4 Nov, no LR number booked 9 Nov"
    assert notices(result)[0]["text"] == ("2 returned parcels not found in the shipment log "
                                          "(LR …0854 booked 4 Nov, no LR number booked 9 Nov). Add them to MASTER.")
    rec["notice_detail"] = None                     # the detail query failed or was empty: no empty brackets
    assert notices(result)[0]["text"] == "2 returned parcels not found in the shipment log. Add them to MASTER."


def test_returned_shipments_match_by_lr_number():
    lg = next(d for d in load_config().departments if d.name == "Logistics")
    rto = lg.kpi("logistics_rto_shipments")
    assert rto.date_column == "MASTER[Booking date]" and "[LR number] IN VALUES(MASTER[LR number])" in rto.dax
    assert "ALLNOBLANKROW" in rto.dax and "LEN('RTO shipment'[LR number]) > 0" in rto.dax   # no blank-LR matches
    (c,) = rto.checks
    assert "INTERSECT" in c["dax"] and "Booking date" not in c["dax"]       # LR recount, not the date logic
    assert not rto.read_at                                                  # no card shows this count
    miss = lg.kpi("logistics_rto_not_in_master")
    assert miss.hidden and miss.date_column == "RTO shipment[Booking date]"
    assert "{detail}" in miss.notice and "to the shipment sheet" in miss.notice and miss.fix_owner == "Logistics team"
    q = detail_query(miss, "2026-11")
    assert "CONCATENATEX" in q and 'RIGHT(\'RTO shipment\'[LR number], 4)' in q
    assert "'RTO shipment'[Booking date] >= __start" in q and "{2026, 11}" in q


def test_notice_detail_needs_a_detail_placeholder():
    import pytest
    from koc_review.config import _kpi
    k = {"name": "x", "dax": "1", "date_column": "T[D]", "hidden": True, "notice": "{n} things", "notice_detail": '"a"', "fix_owner": "Logistics team"}
    with pytest.raises(ValueError, match="notice_detail"):
        _kpi(k, {"name": "D"}, {}, 10)
    assert _kpi(k | {"notice": "{n} things ({detail})"}, {"name": "D"}, {}, 10).notice_detail == '"a"'


def test_banjara_hills_and_whatsapp_are_configured():
    pos = next(d for d in load_config().departments if d.name == "Store Sales")
    b = pos.kpi("store_missing_banjara")
    assert b.hidden and "{n}" in b.notice and "Banjara Hills" in b.notice
    sales = pos.kpi("store_wa_sales")
    assert sales.settle_months == 1 and sales.verified
    for key in ("store_wa_sent", "store_wa_delivered_pct", "store_wa_buyers", "store_wa_sales", "store_wa_sales_db"):
        q = kpi_query(pos.kpi(key), ["2026-11"])
        assert "[Unique Number] = \"Unique\"" in q and "[Present in POS] = \"Yes\"" in q, key
        assert "[Campaign date] >= __start" in q, key
    checks = {(c["label"], c.get("from")): c for c in sales.checks}
    assert any(c.get("info") and c.get("kpi") == "store_wa_sales_db" for c in sales.checks)
    assert sales.checks and not any("values" in c or "value" in c for c in sales.checks)     # all live
    assert checks
