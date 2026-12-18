"""Step 4 - health scores (0-100) for a department or the whole business.

Mirrors health() / countSt() in frontend/src/main.js.
"""
from __future__ import annotations

import math
from collections.abc import Iterable

from .models import STATUSES, Status

WEIGHTS = {"good": 1.0, "watch": 0.5, "bad": 0.0}


def js_round(x: float) -> int:
    """Round half up, like JavaScript's Math.round (Python's round() goes half to even)."""
    return math.floor(x + 0.5)


def health(statuses: Iterable[Status]) -> int | None:
    """good=1, watch=0.5, bad=0, "none" left out. None if no KPI has a target."""
    rated = [s for s in statuses if s != "none"]
    if not rated:
        return None
    return js_round(100 * sum(WEIGHTS[s] for s in rated) / len(rated))


def count_statuses(statuses: Iterable[Status]) -> dict[str, int]:
    counts = dict.fromkeys(STATUSES, 0)
    for s in statuses:
        counts[s] += 1
    return counts
