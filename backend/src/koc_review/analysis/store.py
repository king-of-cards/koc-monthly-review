"""Store Sales insights: fixed rules over the Store Sales KPIs and segments, for one analysed period.

Plain sentences, numbers rounded as the page shows them (analysis/say.py fmt_read).
Used by the rule-based feedback (as insight lines) and by the AI input (the same lines plus small
aggregate tables). Each rule fires only when its numbers exist. Staff are never named here: only
"N executives, the top one converts X%" style aggregates leave this module.

  footfall vs conversion  walk-ins and conversion rate vs the compare period: fewer walk-ins but higher
                          conversion -> a footfall problem, not selling (and the other three cases)
  branch gaps             best / weakest branch conversion (branches with enough walk-ins), and the
                          biggest mover in store sales vs the compare period
  lead sources            the lead source that converts best / worst (enough walk-ins)
  staff                   spread of executive conversion rates, no names
  follow-up backlog       carts awaiting a reply / still to be contacted
  missing data            walk-ins with no lead source / budget band
"""
from __future__ import annotations

from .period import segment_period
from .say import fmt_read, per100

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
    return fmt_read(v, k["format"]) if v is not None else "no data"


def _n(v: float | None) -> str | None:
    return None if v is None else fmt_read(v, "number")


def _p(v: float) -> str:
    """A share as the number out of every 100, as the page rounds it."""
    return per100(v)


def _dir(p: float | None) -> int:
    return 0 if p is None or abs(p) < MOVE else (1 if p > 0 else -1)


def _seg(data: dict, di: int, key: str) -> dict | None:
    return next((s for s in data["depts"][di].get("segments") or [] if s["key"] == key and not s.get("error")), None)


def _rows(seg: dict, a: int, b: int) -> list[dict]:
    idx = {c["key"]: j for j, c in enumerate(seg["columns"])}
    return [{"key": r["key"], **{c: r["values"][j] for c, j in idx.items()}} for r in segment_period(seg, a, b)]


def _ranked(seg: dict, rows: list[dict]) -> list[dict]:
    rb, rm = seg.get("rank_by"), seg.get("rank_min")
    blank = {"(not filled in)", "(no branch)", "(not recorded)", "(no reason yet)", "(blank)", "NA", "N/A", "na", "-", ""}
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
    lines: list[str] = []
    facts: dict = {}
    get = lambda key: _find(data, res, key)  # noqa: E731

    # ---- footfall vs conversion (the cards give the numbers; this says what they mean together)
    wi, cr = get("store_walkins"), get("store_conversion_rate")
    if _usable(wi) and _usable(cr) and wi[1]["delta_pct"] is not None and cr[1]["base"] is not None and rng:
        w, c = _dir(wi[1]["delta_pct"]), _dir(cr[1]["delta_pct"])
        text = {
            (-1, 1): f"Fewer people came into the stores than in {base_label}, but more of them bought. "
                     "The problem is getting people in, not selling to them.",
            (1, -1): f"More people came into the stores than in {base_label}, but fewer of them bought. "
                     "Look at selling, not at bringing people in.",
            (-1, -1): f"Fewer people came in than in {base_label}, and fewer of them bought. "
                      "Both bringing people in and selling need a look.",
            (1, 1): f"More people came into the stores than in {base_label}, and more of them bought.",
            (0, 1): f"About as many people came in as in {base_label}, and more of them bought.",
            (0, -1): f"About as many people came in as in {base_label}, but fewer of them bought.",
            (1, 0): "About the same share of visitors bought, so sales followed the rise in visitors.",
            (-1, 0): "About the same share of visitors bought, so sales followed the drop in visitors.",
        }.get((w, c))
        if text:
            lines.append(text)
        facts["footfall_vs_conversion"] = text

    # ---- branches
    seg = _seg(data, di, "store_branches")
    if seg:
        now = _rows(seg, a, b)
        ranked = _ranked(seg, now)
        if len(ranked) >= 2:
            top, low = ranked[0], ranked[-1]
            lines.append(f"Among branches with enough visitors, {top['key']} turned the most into buyers: "
                         f"{_p(top['conversion_rate'])} out of every 100. {low['key']} turned the fewest: "
                         f"{_p(low['conversion_rate'])} out of every 100.")
        if rng:
            before = {r["key"]: r for r in _rows(seg, rng[0], rng[1])}
            moves = [(r, before[r["key"]]) for r in now if r["key"] in before
                     and r.get("store_sales") is not None and before[r["key"]].get("store_sales")]
            if moves:
                r, p = max(moves, key=lambda m: abs(m[0]["store_sales"] - m[1]["store_sales"]))
                up = r["store_sales"] > p["store_sales"]
                lines.append(f"{r['key']} saw the biggest change in sales: {fmt_read(r['store_sales'], 'currency')}, "
                             f"{'up' if up else 'down'} from {fmt_read(p['store_sales'], 'currency')} in {base_label}.")
        facts["branches"] = [{"branch": r["key"], "walk_ins": _n(r.get("walkins")),
                              "customers_who_ordered": _n(r.get("customers_ordered")),
                              "conversion_rate": fmt_read(r["conversion_rate"], "percent") if r.get("conversion_rate") is not None else None,
                              "store_sales": fmt_read(r["store_sales"], "currency") if r.get("store_sales") is not None else None}
                             for r in sorted(now, key=lambda r: -(r.get("store_sales") or 0))]

    # ---- lead sources
    seg = _seg(data, di, "store_lead_sources")
    if seg:
        ranked = _ranked(seg, _rows(seg, a, b))
        if len(ranked) >= 2:
            top, low = ranked[0], ranked[-1]
            lines.append(f"Visitors who came through {top['key']} bought most often: {_p(top['conversion_rate'])} "
                         f"out of every 100. Those from {low['key']} bought least often: {_p(low['conversion_rate'])} "
                         "out of every 100.")
        facts["lead_sources"] = [{"source": r["key"], "walk_ins": _n(r["walkins"]),
                                  "conversion_rate": fmt_read(r["conversion_rate"], "percent")
                                  if r.get("conversion_rate") is not None else None} for r in ranked]

    # ---- staff: aggregates only, never names
    seg = _seg(data, di, "store_staff")
    if seg:
        ranked = _ranked(seg, _rows(seg, a, b))
        if len(ranked) >= 2:
            top, low = ranked[0]["conversion_rate"], ranked[-1]["conversion_rate"]
            mid = sorted(r["conversion_rate"] for r in ranked)[len(ranked) // 2]
            text = (f"Among store executives with enough customers, the best turned {_p(top)} out of every 100 "
                    f"visitors into buyers. The middle one turned {_p(mid)} and the lowest {_p(low)}.")
            lines.append(text)
            facts["staff"] = text

    # ---- follow-up backlog
    carts, wait, todo = get("store_carts"), get("store_carts_awaiting"), get("store_carts_to_contact")
    if _usable(carts) and _usable(wait) and carts[1]["value"]:
        text = (f"{_v(wait[0], wait[1]['value'])} of the {_v(carts[0], carts[1]['value'])} abandoned online carts "
                "are still waiting for a reply.")
        if _usable(todo):
            text += f" {_v(todo[0], todo[1]['value'])} have not been contacted at all."
        lines.append(text)
        facts["follow_up_backlog"] = text

    # ---- missing lead source / budget data
    ls, bb = get("store_lead_source_missing"), get("store_budget_band_blank")
    miss = [f"{_v(x[0], x[1]['value'])} of walk-ins have {what}" for x, what in
            ((ls, "no lead source"), (bb, "no budget band")) if _usable(x)]
    if miss:
        text = " and ".join(miss) + ". That hides where customers come from and what they want to spend."
        text = text[:1].upper() + text[1:]
        lines.append(text)
        facts["missing_data"] = text
    return {"lines": lines, "facts": {k: v for k, v in facts.items() if v}}
