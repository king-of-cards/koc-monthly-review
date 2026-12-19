"""Build the dashboard data object (the JSON injected into frontend/dist/index.html).

Input: a fetch result (output/fetch/<end>.json) and the config. Missing values stay null.

Shape (version 2):
  month_keys / months / months_full   one entry per month, oldest first
  data_range {first, last}            month indexes with any data
  default {from, to, compare}         the period the written feedback describes
  depts[]  name, report, owner,
           pages[] {name, note, confirm}               every configured page, in order
  problems[]                          reports / KPIs that failed in a `run` (shown as a notice); optional
  depts[].error                       the whole report failed to fetch (its KPIs carry the error too)
  depts[].data_starts                 YYYY-MM-DD when the source's data begins (that month is partial)
           kpis[]  name, page, format, dir, combine, target, target_source, target_basis, warn, scored, confirm, verified, priority, snapshot, info,
                   settle (months), settled_to (last month index that is settled; null = all),
                   unavailable, error, note, values[], num[]/den[] (ratios),
                   src {detail, filters, date_column, date_guessed}
           breakdowns[] name, page, format, combine, top, src, error, rows [[month, key, value]]
  fb       written feedback for the default period (rules, until AI feedback exists)
Hidden helper KPIs are left out: ratios carry their numerator / denominator series.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from ..config import Config
from .period import analyze_period


def _label(key: str, full: bool) -> str:
    d = date(int(key[:4]), int(key[5:]), 1)
    return d.strftime("%B %Y") if full else d.strftime("%b %y")


def _data_range(depts: list[dict], n: int) -> dict:
    have = [i for d in depts for k in d["kpis"] for i in range(n)
            if (k.get("values") or [None] * n)[i] is not None]
    return {"first": min(have), "last": max(have)} if have else {"first": None, "last": None}


def build_dashboard_data(result: dict, config: Config, with_feedback: bool = True) -> dict:
    keys = result["months"]
    by_name = {d["name"]: d for d in result["departments"]}
    depts = []
    for cd in config.departments:
        fd = by_name.get(cd.name, {"kpis": [], "breakdowns": [], "error": "not fetched"})
        fk = {k["name"]: k for k in fd["kpis"]}
        kpis = []
        for k in cd.kpis:
            if k.hidden:
                continue
            r = fk.get(k.name) or {"values": None, "error": fd.get("error") or "not fetched"}
            src_detail = r.get("source") or ""
            kpis.append({
                "name": k.name, "page": k.page, "format": k.format, "dir": k.direction,
                "combine": k.combine, "target": k.target, "warn": k.warn_pct, "scored": k.scored,
                "target_source": k.target_source or None, "target_basis": k.target_basis or None,
                "confirm": bool(r.get("confirm") or k.confirm), "verified": bool(r.get("verified", k.verified)),
                "priority": k.priority,
                "snapshot": k.date_filter == "snapshot", "info": k.info_only, "unavailable": k.unavailable,
                "error": k.source_error or r.get("error"), "note": k.note,
                "settle": k.settle_months or None,
                "settled_to": len(keys) - 1 - k.settle_months if k.settle_months else None,
                "values": r.get("values"),
                **({"num": r.get("numerator"), "den": r.get("denominator")} if k.ratio else {}),
                "src": {"detail": src_detail, "filters": r.get("filters") or [], "date_column": k.date_column,
                        "date_guessed": bool(r.get("date_guessed", k.date_guessed))},
            })
        bds = []
        fb_by = {b["name"]: b for b in fd.get("breakdowns", [])}
        for b in cd.breakdowns:
            r = fb_by.get(b.name, {})
            rows = [[keys.index(x["month"]), x["key"], x["value"]] for x in (r.get("rows") or [])
                    if x["month"] in keys]
            bds.append({"name": b.name, "page": b.page, "format": b.format, "combine": b.combine,
                        "top": b.top, "error": r.get("error") or (None if r else "not fetched"),
                        "src": {"detail": f"{r.get('source', '')} by {b.by}".strip(),
                                "date_column": b.date_column, "date_guessed": b.date_guessed},
                        "rows": rows})
        notes = {n.page: n for n in cd.page_notes}
        pages = [{"name": p, "note": notes[p].note if p in notes else None,
                  "confirm": notes[p].confirm if p in notes else False} for p in cd.pages]
        depts.append({"name": cd.name, "report": cd.report, "owner": cd.owner, "error": fd.get("error"),
                      "data_starts": cd.data_starts or None, "note": cd.note or None,
                      "pages": pages, "kpis": kpis, "breakdowns": bds})

    rng = _data_range(depts, len(keys))
    last = rng["last"] if rng["last"] is not None else len(keys) - 1
    data = {
        "version": 2,
        "month_keys": keys,
        "months": [_label(k, False) for k in keys],
        "months_full": [_label(k, True) for k in keys],
        "month_label": _label(keys[last], True),
        "generated": result.get("generated") or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "data_range": rng,
        "default": {"from": last, "to": last, "compare": "prev"},
        "depts": depts,
    }
    if with_feedback:
        from ..feedback.rules import build_feedback
        data["fb"] = build_feedback(data, analyze_period(data, last, last, "prev"))
    return data
