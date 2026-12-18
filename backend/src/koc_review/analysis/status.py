"""Step 3 - rate a KPI value: good (on track) / watch / bad (off track) / none.

Mirrors status() in frontend/src/main.js.
"""
from __future__ import annotations

from ..config import KPI
from .models import Status


def gap_pct(kpi: KPI, value: float) -> float:
    """How far the value is from target, in %, positive = better than target."""
    g = (value - kpi.target) / abs(kpi.target) * 100
    return g if kpi.higher_is_better else -g


def status(kpi: KPI, value: float | None) -> Status:
    # `not kpi.target` (rather than `is None`) matches the dashboard's `!k.target`:
    # a target of 0 is treated as "no target", since a % gap from 0 is undefined.
    if value is None or not kpi.target:
        return "none"
    g = gap_pct(kpi, value)
    if g >= 0:
        return "good"
    if g >= -kpi.warn_pct:
        return "watch"
    return "bad"
