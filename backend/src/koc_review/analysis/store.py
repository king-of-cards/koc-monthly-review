"""Store Sales insights: fixed rules over the Store Sales KPIs and segments, for one analysed period.

Used by the rule-based feedback (as insight lines) and by the AI input (the same lines plus small
aggregate tables). Each rule fires only when its numbers exist. Staff are never named here: only
"N executives, the top one converts X%" style aggregates leave this module.

  footfall vs conversion  walk-ins and conversion rate vs the compare period: fewer walk-ins but higher
                          conversion -> a footfall problem, not selling (and the other three cases)
  budget captured         budget captured % vs the compare period and the average of the 3 months before
  branch gaps             best / weakest branch conversion (branches with enough walk-ins), and the
                          biggest mover in store sales vs the compare period
  lead sources            the lead source that converts best / worst (enough walk-ins)
  staff                   spread of executive conversion rates, no names
  follow-up backlog       carts awaiting a reply / still to be contacted
  missing data            walk-ins with no lead source / budget band
"""
from __future__ import annotations

from ..powerbi.fetch import fmt_plain, fmt_value
from .period import segment_period

MOVE = 1.0        # a change under 1% counts as flat for these rules


def _find(data: dict, res: dict, key: str) -> tuple[dict, dict] | None:
    for d, rd in zip(data["depts"], res["depts"]):
        for k, r in zip(d["kpis"], rd["kpis"]):
            if k.get("key") == key:
                return k, r
    return None


def store_dept(data: dict) -> int | None:
    """Index of the department that holds the Store Sales KPIs (store_walkins), or None."""
    for i, d in enumerate(data["depts"]):
        if any(k.get("key") == "store_walkins" for k in d["kpis"]):
            return i
    return None


def _usable(x: tuple[dict, dict] | None) -> bool:
    if not x:
        return False
    k, r = x
    return (r["value"] is not None and not k.get("error") and not k.get("unavailable")
            and r["state"] not in ("no_data", "not_settled", "error", "no_source"))


def _v(k: dict, v: float | None) -> str:
    return fmt_plain(v, k["format"]) if v is not None else "no data"


def _n(v: float | None) -> str | None:
    return None if v is None else fmt_value(v, "number")


def _dir(p: float | None) -> int:
    return 0 if p is None or abs(p) < MOVE else (1 if p > 0 else -1)


def _seg(data: dict, di: int, key: str) -> dict | None:
    return next((s for s in data["depts"][di].get("segments") or [] if s["key"] == key and not s.get("error")), None)


def _rows(seg: dict, a: int, b: int) -> list[dict]:
    idx = {c["key"]: j for j, c in enumerate(seg["columns"])}
    return [{"key": r["key"], **{c: r["values"][j] for c, j in idx.items()}} for r in segment_period(seg, a, b)]


def _ranked(seg: dict, rows: list[dict]) -> list[dict]:
    rb, rm = seg.get("rank_by"), seg.get("rank_min")
    blank = {"(not filled in)", "(no branch)", "(not recorded)", "(no reason yet)"}
    out = [r for r in rows if r.get(rb) is not None and r["key"] not in blank
           and (not rm or (r.get(rm[0]) or 0) >= rm[1])]
    return sorted(out, key=lambda r: -r[rb])


def store_insights(data: dict, res: dict, base_label: str | None = None) -> dict:
    """{"lines": [insight sentences], "facts": {aggregates for the AI}} ({} parts when no Store dept)."""
    di = store_dept(data)
    if di is None:
        return {"lines": [], "facts": {}}
    a, b = res["from"], res["to"]
    rng = res.get("compare_range")
    rng = rng if rng and rng[0] >= 0 else None
    since = f" compared with {base_label}" if base_label else ""
    lines: list[str] = []
    facts: dict = {}
    get = lambda key: _find(data, res, key)  # noqa: E731

    # ---- footfall vs conversion
    wi, cr = get("store_walkins"), get("store_conversion_rate")
    if _usable(wi) and _usable(cr) and wi[1]["delta_pct"] is not None and cr[1]["base"] is not None and rng:
        (wk, wr), (ck, crr) = wi, cr
        w, c = _dir(wr["delta_pct"]), _dir(crr["delta_pct"])
        walk = (f"walk-ins {'fell' if w < 0 else 'rose' if w > 0 else 'held'} "
                f"{abs(wr['delta_pct']):.1f}% to {_v(wk, wr['value'])}" if w else f"walk-ins held at {_v(wk, wr['value'])}")
        conv = f"conversion rate {_v(ck, crr['base'])} → {_v(ck, crr['value'])}"
        if w < 0 and c > 0:
            text = f"Fewer visitors, but more of them bought{since}: {walk}, {conv}. The issue is getting people into the stores, not selling to them."
        elif w > 0 and c < 0:
            text = f"More visitors, but fewer of them bought{since}: {walk}, {conv}. The stores turned fewer visitors into orders: look at selling, not at bringing people in."
        elif w < 0 and c < 0:
            text = f"Fewer visitors, and fewer of them bought{since}: {walk}, {conv}. Both bringing people in and selling need a look."
        elif w > 0 and c > 0:
            text = f"More visitors, and more of them bought{since}: {walk}, {conv}."
        elif w == 0 and c:
            text = f"About as many visitors, and {'more' if c > 0 else 'fewer'} of them bought{since}: {walk}, {conv}."
        elif c == 0 and w:
            text = f"The same share of visitors bought, {walk}{since} ({conv}): sales follow the number of visitors."
        else:
            text = None
        if text:
            lines.append(text)
        facts["footfall_vs_conversion"] = text

    # ---- budget captured
    bc = get("store_budget_captured")
    if _usable(bc):
        k, r = bc
        parts = [f"Budget captured {_v(k, r['value'])}"]
        if r["base"] is not None and base_label:
            parts.append(f"{'up' if r['value'] > r['base'] else 'down' if r['value'] < r['base'] else 'unchanged'} "
                         f"from {_v(k, r['base'])} in {base_label}")
        if r["usual"] is not None:
            parts.append(f"average of the last 3 months {_v(k, r['usual'])}")
        lines.append(", ".join(parts) + " (budget won ÷ the budget walk-ins gave).")

    # ---- branches
    seg = _seg(data, di, "store_branches")
    if seg:
        now = _rows(seg, a, b)
        ranked = _ranked(seg, now)
        if len(ranked) >= 2:
            top, low = ranked[0], ranked[-1]
            lines.append(f"Branch conversion ranges from {low['conversion_rate'] * 100:.1f}% ({low['key']}) to "
                         f"{top['conversion_rate'] * 100:.1f}% ({top['key']}) among branches with "
                         f"{seg['rank_min'][1]:g}+ walk-ins.")
        if rng:
            before = {r["key"]: r for r in _rows(seg, rng[0], rng[1])}
            moves = [(r, before[r["key"]]) for r in now if r["key"] in before
                     and r.get("store_sales") is not None and before[r["key"]].get("store_sales")]
            if moves:
                r, p = max(moves, key=lambda m: abs(m[0]["store_sales"] - m[1]["store_sales"]))
                ch = (r["store_sales"] - p["store_sales"]) / abs(p["store_sales"]) * 100
                lines.append(f"Biggest branch move in store sales{since}: {r['key']} {fmt_plain(r['store_sales'], 'currency')} "
                             f"({'up' if ch > 0 else 'down'} {abs(ch):.1f}% from {fmt_plain(p['store_sales'], 'currency')}).")
        facts["branches"] = [{"branch": r["key"], "walk_ins": _n(r.get("walkins")),
                              "customers_who_ordered": _n(r.get("customers_ordered")),
                              "conversion_rate": fmt_value(r["conversion_rate"], "percent") if r.get("conversion_rate") is not None else None,
                              "store_sales": fmt_value(r["store_sales"], "currency") if r.get("store_sales") is not None else None}
                             for r in sorted(now, key=lambda r: -(r.get("store_sales") or 0))]

    # ---- lead sources
    seg = _seg(data, di, "store_lead_sources")
    if seg:
        ranked = _ranked(seg, _rows(seg, a, b))
        if len(ranked) >= 2:
            top, low = ranked[0], ranked[-1]
            lines.append(f"Walk-ins from {top['key']} convert best ({top['conversion_rate'] * 100:.1f}%), "
                         f"{low['key']} worst ({low['conversion_rate'] * 100:.1f}%).")
        facts["lead_sources"] = [{"source": r["key"], "walk_ins": _n(r["walkins"]),
                                  "conversion_rate": fmt_value(r["conversion_rate"], "percent")
                                  if r.get("conversion_rate") is not None else None} for r in ranked]

    # ---- staff: aggregates only, never names
    seg = _seg(data, di, "store_staff")
    if seg:
        ranked = _ranked(seg, _rows(seg, a, b))
        if len(ranked) >= 2:
            top, low = ranked[0]["conversion_rate"], ranked[-1]["conversion_rate"]
            mid = sorted(r["conversion_rate"] for r in ranked)[len(ranked) // 2]
            text = (f"Staff: {len(ranked)} executives attended {seg['rank_min'][1]:g}+ customers; the top executive converts "
                    f"{top * 100:.1f}%, the median {mid * 100:.1f}%, the lowest {low * 100:.1f}%.")
            lines.append(text)
            facts["staff"] = text

    # ---- follow-up backlog
    carts, wait, todo = get("store_carts"), get("store_carts_awaiting"), get("store_carts_to_contact")
    if _usable(carts) and _usable(wait) and carts[1]["value"]:
        share = wait[1]["value"] / carts[1]["value"] * 100
        text = (f"Follow-up backlog: {_v(wait[0], wait[1]['value'])} of {_v(carts[0], carts[1]['value'])} abandoned "
                f"online carts ({share:.0f}%) still await a reply")
        if _usable(todo):
            text += f"; {_v(todo[0], todo[1]['value'])} have not been contacted at all"
        lines.append(text + ".")
        facts["follow_up_backlog"] = text + "."

    # ---- missing lead source / budget data
    ls, bb = get("store_lead_source_missing"), get("store_budget_band_blank")
    miss = [f"{_v(x[0], x[1]['value'])} of walk-ins have {what}" for x, what in
            ((ls, "no lead source"), (bb, "no budget band")) if _usable(x)]
    if miss:
        text = "Missing data: " + " and ".join(miss) + ", which hides where customers come from and what they want to spend."
        lines.append(text)
        facts["missing_data"] = text
    return {"lines": lines, "facts": {k: v for k, v in facts.items() if v}}
