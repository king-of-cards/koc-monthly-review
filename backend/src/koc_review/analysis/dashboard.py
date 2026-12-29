"""Build the dashboard data object (the JSON injected into frontend/dist/index.html).

Input: a fetch result (output/fetch/<end>.json) and the config. Missing values stay null.

Shape (version 3):
  month_keys / months / months_full   one entry per month, oldest first
  data_range {first, last}            month indexes with any data
  default {from, to, compare}         the period the written feedback describes
  depts[]  name, report, owner,
           pages[] {name, note, confirm}               every configured page, in order
           blocks[]                                    display groups in order (a KPI's block, else its page)
  problems[]                          reports / KPIs that failed in a `run` (shown as a notice); optional
  depts[].error                       the whole report failed to fetch (its KPIs carry the error too)
  depts[].data_starts                 YYYY-MM-DD when the source's data begins (that month is partial)
           kpis[]  name, key, tip, meaning (the card's line), say {up, down, same, only} (sentence templates),
                   how (how this is counted), page, block, format, dir, combine, steady (%),
                   judged, confirm, verified = checked (✓ matched against Power BI this run), basis / why,
                   priority, snapshot, info, housekeeping, settle (months), settled_to (last month index that
                   is settled; null = all), unavailable, error, note, values[], num[]/den[] and num_format / den_format (ratios),
                   src {detail, filters, date_column, date_guessed}
           breakdowns[] name, page, format, combine, top, src, error, rows [[month, key, value]]
           segments[]   key, name, page, block, people, tip, note, confirm, columns [{key, name, format,
                        ratio, same_as, tip}], sort_by, rank_by, rank_min, movers_by, src, error,
                        rows [[month, key, [value per column]]]
  fb       written feedback for the default period
Hidden helper KPIs are left out: ratios carry their numerator / denominator series.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from ..config import Config
from ..powerbi.fetch import check_status, checked_summary, last_full_month, notices
from .checks import how_texts
from .period import period_value, segment_period, analyze_period

# Details blocks with a plain title (frontend/src/views.js BLOCK_INFO); other blocks go under "More numbers".
BLOCK_TITLES = {"Footfall & conversion": "Visitors and buying", "Sales value": "Sales and budgets",
                "Google listing": "Google listing", "Follow-ups": "Follow-ups", "Data housekeeping": "Records to fix",
                "Branches": "Branches", "Staff": "Staff", "Where customers come from": "Where customers come from"}
OTHER_TITLE = "More numbers"


def hidden_blocks(data: dict, b: int) -> list[str]:
    """'Department / block' for every details block with no data in month b (shown as one line,
    "No November 2026 data"). Same grouping as the dashboard: headline numbers are not in a block;
    known blocks keep their plain title, the rest go under "More numbers"; each breakdown is its own."""
    out = []
    for d in data["depts"]:
        groups: dict[str, list[bool]] = {}
        order = [BLOCK_TITLES[n] for n in d.get("blocks") or [] if n in BLOCK_TITLES]
        for t in order:
            groups.setdefault(t, [])

        def put(block: str, has: bool) -> None:
            t = BLOCK_TITLES.get(block, OTHER_TITLE)
            groups.setdefault(t, []).append(has)
        for k in d["kpis"]:
            has = period_value(k, b, b)["value"] is not None
            if not k.get("headline") or not has or k.get("unavailable"):   # a headline with no data is in the details
                # the dashboard always lists a moved headline (with why), so its block is shown
                put(k.get("block") or k.get("page"), (has and not k.get("unavailable")) or bool(k.get("headline")))
        for s in d.get("segments") or []:
            put(s.get("block") or s.get("page"), not s.get("error") and bool(segment_period(s, b, b)))
        for x in d.get("breakdowns") or []:
            groups.setdefault(x["name"], []).append(not x.get("error") and any(i == b and v is not None for i, _, v in x["rows"]))
        out += [f"{d['name']} / {t}" for t, has in groups.items() if has and not any(has)]
    return out


def _label(key: str, full: bool) -> str:
    d = date(int(key[:4]), int(key[5:]), 1)
    return d.strftime("%B %Y") if full else d.strftime("%b %y")


def _data_range(depts: list[dict], n: int) -> dict:
    have = [i for d in depts for k in d["kpis"] for i in range(n)
            if (k.get("values") or [None] * n)[i] is not None]
    return {"first": min(have), "last": max(have)} if have else {"first": None, "last": None}


def _generated_on(result: dict) -> date:
    """The local date of the fetch (the 'status as of' date)."""
    try:
        return datetime.fromisoformat(result["generated"]).astimezone().date()
    except (KeyError, TypeError, ValueError):
        return date.today()


# the smallest change in the number's own units that counts as a win (% numbers: 0.05 = 5 points)
MIN_WIN_UNITS = {"number": 5.0, "currency": 5.0, "percent": 0.05, "days": 0.5, "hours": 0.5, "minutes": 5.0}


def the(owner: str | None) -> str:
    """'Store manager' -> 'the store manager'; 'HR head' -> 'the HR head' (an acronym keeps its capitals)."""
    if not owner:
        return ""
    first = owner.split()[0]
    return "the " + (owner if first.isupper() else owner[0].lower() + owner[1:])


def build_dashboard_data(result: dict, config: Config, with_feedback: bool = True) -> dict:
    keys = result["months"]
    today = _generated_on(result)
    status = check_status(result)
    hows = how_texts(config, keys[-1], today)
    by_name = {d["name"]: d for d in result["departments"]}
    depts = []
    for cd in config.departments:
        fd = by_name.get(cd.name, {"kpis": [], "breakdowns": [], "segments": [], "error": "not fetched"})
        fk = {k.get("key") or k["name"]: k for k in fd["kpis"]}
        kpis = []
        for k in cd.kpis:
            if k.hidden:
                continue
            r = fk.get(k.key) or {"values": None, "error": fd.get("error") or "not fetched"}
            st = status.get((cd.name, k.key)) or {"checked": False, "basis": None, "why": "not fetched"}
            kpis.append({
                "name": k.name, "key": k.key, "tip": k.tip or None, "page": k.page, "block": k.block or k.page,
                "format": k.format, "dir": k.direction, "combine": k.combine, "steady": k.steady_pct,
                "judged": k.judged,
                "confirm": bool(r.get("confirm") or k.confirm),
                # ✓ Matches Power BI (confirmed independently, fetch.check_status); trust counts use it
                "verified": st["checked"], "checked": st["checked"], "basis": st["basis"],
                # a hand reading that today's value no longer matches: ⚠ Needs re-check, said on the card
                "recheck": st.get("recheck"), "reading": st.get("reading"),
                # a number still to confirm says so on its ⚠ Not confirmed badge (not under Data to fix)
                "why": (f"a new number that still has to be checked against Power BI"
                        f"{' – ' + st['why'] if st['why'] else ''}") if (r.get("confirm") or k.confirm) and not st["checked"]
                and not k.unavailable and r.get("values") is not None and "confirm" not in (st["why"] or "")
                else st["why"],
                "how": hows.get((cd.name, k.key)) or "",
                "priority": k.priority, "headline": k.headline, "action": k.action or None,
                "housekeeping": k.housekeeping,
                "snapshot": k.date_filter == "snapshot", "info": k.info_only, "unavailable": k.unavailable,
                "error": k.source_error or r.get("error"), "note": k.note,
                "settle": k.settle_months or None,
                "settled_to": len(keys) - 1 - k.settle_months if k.settle_months else None,
                "values": r.get("values"),
                **({"num": r.get("numerator"), "den": r.get("denominator"),
                    "num_format": k.num_format or None, "den_format": k.den_format or None} if k.ratio else {}),
                # plain sentences (analysis/say.py): the KPI's templates and its always-visible card line
                "say": dict(k.say) or None, "meaning": k.meaning or None,
                "say_open": k.say_open or None, "fix": k.fix or None, "short": k.short or None,
                # the friendly card: why it matters, unit, comparison words, headline; Data to fix owner;
                # who is asked to confirm a number that is not yet confirmed, and what
                "matters": k.why_matters or None, "unit": k.unit or None,
                "diff": {"up": k.diff_up, "down": k.diff_down} if (k.diff_up or k.diff_down) else None,
                "head": dict(k.head) or None,
                "fix_owner": k.fix_owner or None, "fix_todo": k.fix_todo or None,
                "confirm_owner": k.confirm_owner or the(cd.owner) or None,
                "confirm_question": k.confirm_question or None,
                "min_win": {"pct": k.min_win_pct, "units": MIN_WIN_UNITS.get(k.format, 5.0) if k.min_win_units is None
                            else k.min_win_units / 100 if k.format == "percent" else k.min_win_units},
                "src": {"detail": r.get("source") or "", "filters": r.get("filters") or [],
                        "date_column": k.date_column, "date_guessed": bool(r.get("date_guessed", k.date_guessed))},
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
        segs = []
        fs_by = {s.get("key"): s for s in fd.get("segments", []) or []}
        for s in cd.segments:
            r = fs_by.get(s.key, {})
            ckeys = [c.key for c in s.columns]
            rows = [[keys.index(x["month"]), x["key"], [x["values"].get(c) for c in ckeys]]
                    for x in (r.get("rows") or []) if x["month"] in keys]
            if s.hide_until_filled and not r.get("error") and all(x[1] in (None, "", s.blank_label) for x in rows):
                continue                    # e.g. Bitespeed reasons: shown once the team fills the column
            segs.append({"key": s.key, "name": s.name, "page": s.page, "block": s.block or s.page,
                         "people": s.people, "tip": s.tip or None, "note": s.note or None, "confirm": s.confirm,
                         "columns": [{"key": c.key, "name": c.name, "format": c.format,
                                      "ratio": list(c.ratio) if c.ratio else None,
                                      "same_as": list(c.same_as) if c.same_as else None, "tip": c.tip or None}
                                     for c in s.columns],
                         "sort_by": s.sort_by, "rank_by": s.rank_by or None,
                         "rank_min": list(s.rank_min) if s.rank_min else None, "movers_by": s.movers_by or None,
                         "error": r.get("error") or (None if r else fd.get("error") or "not fetched"),
                         "src": {"detail": r.get("source") or "", "date_column": s.date_column,
                                 "date_guessed": s.date_guessed},
                         "rows": rows})
        notes = {n.page: n for n in cd.page_notes}
        pages = [{"name": p, "note": notes[p].note if p in notes else None,
                  "confirm": notes[p].confirm if p in notes else False} for p in cd.pages]
        blocks = list(dict.fromkeys([k["block"] for k in kpis] + [s["block"] for s in segs]))
        depts.append({"name": cd.name, "report": cd.report, "owner": cd.owner, "error": fd.get("error"),
                      "data_starts": cd.data_starts or None, "note": cd.note or None,
                      "pages": pages, "blocks": blocks, "kpis": kpis, "breakdowns": bds, "segments": segs,
                      "follow_on": cd.follow_on, "importance": cd.importance})

    rng = _data_range(depts, len(keys))
    last = len(keys) - 1                # the report month: the last month fetched, data or not
    data = {
        "version": 3,
        "month_keys": keys,
        "months": [_label(k, False) for k in keys],
        "months_full": [_label(k, True) for k in keys],
        "month_label": _label(keys[last], True),
        "generated": result.get("generated") or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "generated_on": today.isoformat(),                 # "Generated 26 Dec 2026"
        "last_complete": last_full_month(today),           # "Covers the last complete month" when it is the report month
        "checked": list(checked_summary(status)),          # [checked, shown]: "32 of 45 numbers checked"
        "data_range": rng,
        "default": {"from": last, "to": last, "compare": "prev"},
        "depts": depts,
        "notices": notices(result),
    }
    data["hidden_blocks"] = hidden_blocks(data, last)
    if with_feedback:
        from ..feedback.rules import build_feedback
        data["fb"] = build_feedback(data, analyze_period(data, last, last, "prev"))
    return data


def _range_words(a: str, b: str) -> str:
    """'1–25 Dec' for 2026-12-01..2026-12-25."""
    x, y = date.fromisoformat(a), date.fromisoformat(b)
    return f"{x.day}–{y.day} {y:%b}" if x != y else f"{y.day} {y:%b}"


def so_far_page(so_far: dict | None, data: dict) -> dict | None:
    """What the page shows for the current month so far (fetch_so_far's result), or None.

    {month, name 'December 2026', range '1–25 Dec', prev_name 'November', prev_range '1–25 Nov',
     as_of '25 Dec', values {"dept/key": [current, same days before]}}. Shown only: never judged,
    never in the written feedback, never saved in the history."""
    if not so_far or not so_far.get("values"):
        return None
    if so_far.get("prev_month") != data["month_keys"][-1]:
        return None
    cur = date.fromisoformat(so_far["to"])
    prev = date.fromisoformat(so_far["prev_from"])
    return {"month": so_far["month"], "name": cur.strftime("%B %Y"),
            "range": _range_words(so_far["from"], so_far["to"]),
            "prev_name": prev.strftime("%B"), "prev_range": _range_words(so_far["prev_from"], so_far["prev_to"]),
            "as_of": f"{cur.day} {cur:%b}", "values": so_far["values"]}
