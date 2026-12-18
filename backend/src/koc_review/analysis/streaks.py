"""Streaks: "worse 3 months in a row", "improving 7 months in a row", "on target 4 months"."""
from __future__ import annotations

from collections.abc import Sequence

from ..config import KPI
from .compare import better, pct, value_at
from .models import Streak
from .status import status


def change_streak(kpi: KPI, trend: Sequence[float | None], i: int) -> tuple[str | None, int]:
    """Consecutive month-over-month moves in the same direction, ending at month i.

    A month that is flat, missing, or follows a zero value ends the streak.
    """
    direction: str | None = None
    months = 0
    j = i
    while j >= 1:
        b = better(kpi, pct(value_at(trend, j), value_at(trend, j - 1)))
        if not b:  # None or exactly 0
            break
        d = "improving" if b > 0 else "worse"
        if direction is None:
            direction = d
        elif d != direction:
            break
        months += 1
        j -= 1
    return direction, months


def on_target_streak(kpi: KPI, trend: Sequence[float | None], i: int) -> int:
    """Consecutive months, ending at month i, with status "good"."""
    months = 0
    j = i
    while j >= 0 and status(kpi, value_at(trend, j)) == "good":
        months += 1
        j -= 1
    return months


def streak(kpi: KPI, trend: Sequence[float | None], i: int) -> Streak:
    direction, months = change_streak(kpi, trend, i)
    return Streak(direction, months, on_target_streak(kpi, trend, i))
