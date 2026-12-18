"""Step 2 - compare a KPI with its target, last month and last year.

Mirrors pct / val / cmpPct / better in frontend/src/main.js.
"""
from __future__ import annotations

from collections.abc import Sequence

from ..config import KPI


def pct(a: float | None, b: float | None) -> float | None:
    """Percent change from b to a: (a - b) / |b| * 100. None if either is missing or b == 0."""
    if a is None or b is None or b == 0:
        return None
    return (a - b) / abs(b) * 100


def value_at(trend: Sequence[float | None], i: int) -> float | None:
    """trend[i], or None when i is outside the trend (no negative indexing)."""
    return trend[i] if 0 <= i < len(trend) else None


def vs_target(kpi: KPI, trend: Sequence[float | None], i: int) -> float | None:
    return pct(value_at(trend, i), kpi.target)


def vs_prev(trend: Sequence[float | None], i: int) -> float | None:
    return pct(value_at(trend, i), value_at(trend, i - 1))


def vs_last_year(trend: Sequence[float | None], i: int) -> float | None:
    return pct(value_at(trend, i), value_at(trend, i - 12))


def better(kpi: KPI, p: float | None) -> float | None:
    """Flip the sign for lower-is-better KPIs, so positive always means improvement."""
    if p is None:
        return None
    return p if kpi.higher_is_better else -p
