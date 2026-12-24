"""Plain-text trend table for a period (the `analyze` command): every number vs the 3 months before."""
from __future__ import annotations

from ..powerbi.fetch import fmt_value
from .period import STATE_LABELS, summary_text

COMPARE_LABELS = {"prev": "previous period", "ly": "same period last year", "custom": "custom range"}


def period_label(data: dict, a: int, b: int) -> str:
    full = data["months_full"]
    if a < 0 or b >= len(full) or a > b:
        return "outside the data"
    return full[a] if a == b else f"{full[a]} – {full[b]}"


def _pct(p: float | None) -> str:
    return "" if p is None else f"{p:+.1f}%"


def format_period(data: dict, res: dict) -> str:
    a, b, mode = res["from"], res["to"], res["compare"]
    head = f"{period_label(data, a, b)} vs {COMPARE_LABELS[mode]}"
    if res["compare_range"]:
        head += f" ({period_label(data, *res['compare_range'])})"
    lines = [head, "=" * len(head)]
    sm = res["summary"]
    lines.append(f"Overall vs the last 3 months: {summary_text(sm)} – {sm['verdict']}")
    lines.append(f"{'':36}{'This period':>16}  {'Change':>8}  {'3-month avg':>16}  {'vs avg':>8}  Trend")
    for d, rd in zip(data["depts"], res["depts"]):
        s = rd["summary"]
        lines += ["", f"{d['name']}  ({d['report']})  {summary_text(s)} – {s['verdict']}"]
        for k, r in zip(d["kpis"], rd["kpis"]):
            val = fmt_value(r["value"], k["format"]) if r["value"] is not None else "no data"
            usual = fmt_value(r["usual"], k["format"]) if r.get("usual") is not None else "—"
            mom = r.get("momentum")
            arrow = f" {'▲' if mom['dir'] == 'improving' else '▼'}{mom['months']}" if mom else ""
            lines.append(f"  {k['name'][:34]:<34}{val:>16}  {_pct(r['delta_pct']):>8}  {usual:>16}  "
                         f"{_pct(r.get('vs_usual')):>8}  {STATE_LABELS[r['state']]}{arrow}".rstrip())
    return "\n".join(lines)
