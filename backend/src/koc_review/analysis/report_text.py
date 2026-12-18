"""Plain-text status tables for the CLI (ASCII only, so it prints on any Windows console)."""
from __future__ import annotations

from .models import DeptResult, KPIResult, Report

STATUS_LABEL = {"good": "On track", "watch": "Watch", "bad": "Off track", "none": "No target"}
UNIT = {"days": " days", "hours": " hrs", "minutes": " min"}


def group_in(n: float) -> str:
    """Indian digit grouping, like the dashboard's en-IN format: 12,34,567."""
    s = str(abs(round(n)))
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ("-" if n < 0 and round(n) else "") + ",".join(parts + [tail])


def fmt_value(v: float | None, fmt: str) -> str:
    if v is None:
        return "-"
    if fmt == "percent":
        return f"{v * 100:.1f}%"
    if fmt == "currency":
        return "Rs " + group_in(v)
    if fmt in UNIT:
        return f"{v:.1f}{UNIT[fmt]}"
    return group_in(v)


def fmt_change(p: float | None) -> str:
    return "-" if p is None else f"{p:+.1f}%"


def fmt_streak(r: KPIResult) -> str:
    s = r.streak
    notes = []
    if s.direction and s.months >= 2:
        notes.append(f"{s.direction} {s.months} mo")
    if s.on_target >= 3:
        notes.append(f"on target {s.on_target} mo")
    return ", ".join(notes)


def fmt_score(score: int | None, prev: int | None) -> str:
    if score is None:
        return "no targets"
    if prev is None or prev == score:
        change = "" if prev is None else " (no change)"
    else:
        change = f" ({score - prev:+d} vs last month)"
    return f"{score}/100{change}"


def _counts(c: dict[str, int]) -> str:
    return f"{c['good']} on track / {c['watch']} watch / {c['bad']} off track / {c['none']} no target"


def format_dept(d: DeptResult) -> str:
    head = ["KPI", "Value", "Target", "vs target", "vs last mo", "vs last yr", "Status", "Streak"]
    rows = [[
        r.kpi.name, fmt_value(r.value, r.kpi.format), fmt_value(r.kpi.target, r.kpi.format),
        fmt_change(r.vs_target_pct), fmt_change(r.vs_prev_pct), fmt_change(r.vs_ly_pct),
        STATUS_LABEL[r.status], fmt_streak(r),
    ] for r in d.results]
    widths = [max(len(x[i]) for x in [head, *rows]) for i in range(len(head))]
    right = {1, 2, 3, 4, 5}

    def line(cells: list[str]) -> str:
        return "  ".join(c.rjust(w) if i in right else c.ljust(w)
                         for i, (c, w) in enumerate(zip(cells, widths))).rstrip()

    owner = f" - owner: {d.owner}" if d.owner else ""
    title = f"{d.name}{owner}  |  health {fmt_score(d.score, d.prev_score)}  |  {_counts(d.counts)}"
    return "\n".join([title, line(head), line(["-" * w for w in widths]), *map(line, rows)])


def format_report(report: Report, month: str) -> str:
    n = sum(report.counts.values())
    top = (f"KOC Monthly Review - {month}\n"
           f"Overall health {fmt_score(report.score, report.prev_score)}  |  "
           f"{n} KPIs: {_counts(report.counts)}")
    return "\n\n".join([top, *map(format_dept, report.departments)])
