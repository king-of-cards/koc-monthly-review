"""Plain-text status table for a period (the `analyze` command)."""
from __future__ import annotations

from ..powerbi.fetch import fmt_value
from .period import STATE_LABELS, score_text

COMPARE_LABELS = {"prev": "previous period", "ly": "same period last year", "target": "target",
                  "custom": "custom range"}


def period_label(data: dict, a: int, b: int) -> str:
    full = data["months_full"]
    if a < 0 or b >= len(full) or a > b:
        return "outside the data"
    return full[a] if a == b else f"{full[a]} – {full[b]}"


def _change(r: dict) -> str:
    if r["base"] is None or r["delta_pct"] is None:
        return "no data"
    return f"{r['delta_pct']:+.1f}%"


def format_period(data: dict, res: dict) -> str:
    a, b, mode = res["from"], res["to"], res["compare"]
    head = f"{period_label(data, a, b)} vs {COMPARE_LABELS[mode]}"
    if res["compare_range"]:
        head += f" ({period_label(data, *res['compare_range'])})"
    lines = [head, "=" * len(head)]
    sc = res["score"]
    lines.append(f"Overall health: {sc['score']}/100 ({score_text(sc)})" if sc["score"] is not None
                 else "Overall health: not scored (no KPI has a target and data yet)")
    for d, rd in zip(data["depts"], res["depts"]):
        s = rd["score"]
        lines += ["", f"{d['name']}  ({d['report']})  "
                      + (f"health {s['score']}/100 ({score_text(s)})" if s["score"] is not None else "not scored")]
        for k, r in zip(d["kpis"], rd["kpis"]):
            pts = "" if r["points"] is None else f"{r['points']:g} pt"
            lines.append(f"  {k['name'][:34]:<34} {fmt_value(r['value'], k['format']) if r['value'] is not None else 'no data':>16}"
                         f"  {_change(r):>9}  {STATE_LABELS[r['state']]:<22} {pts}".rstrip())
    return "\n".join(lines)
