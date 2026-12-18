"""Result objects produced by the analysis step."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from ..config import KPI

Status = Literal["good", "watch", "bad", "none"]
STATUSES: tuple[Status, ...] = ("good", "watch", "bad", "none")

# Comparison modes, same keys as the dashboard's CMP table.
COMPARISONS = ("target", "prev", "ly")


@dataclass
class Streak:
    """How the KPI has been moving up to the report month.

    direction: "improving" or "worse" (judged by higher_is_better), None if the
               latest month did not move or can't be compared.
    months:    consecutive month-over-month moves in that direction.
    on_target: consecutive months (ending at the report month) rated "good".
    """
    direction: Literal["improving", "worse"] | None = None
    months: int = 0
    on_target: int = 0


@dataclass
class KPIResult:
    dept: str
    kpi: KPI
    value: float | None
    prev: float | None              # last month (index - 1)
    last_year: float | None         # same month last year (index - 12)
    status: Status
    prev_status: Status             # status last month, for the previous health score
    vs_target_pct: float | None
    vs_prev_pct: float | None
    vs_ly_pct: float | None
    # Each comparison with its sign flipped for lower-is-better KPIs,
    # so positive always means "better". Keys: "target", "prev", "ly".
    better_pct: dict[str, float | None] = field(default_factory=dict)
    streak: Streak = field(default_factory=Streak)


@dataclass
class DeptResult:
    name: str
    owner: str
    results: list[KPIResult]
    counts: dict[str, int]
    score: int | None
    prev_score: int | None


@dataclass
class Report:
    index: int                      # position of the report month in the trends
    departments: list[DeptResult]
    counts: dict[str, int]
    score: int | None
    prev_score: int | None

    @property
    def results(self) -> list[KPIResult]:
        return [r for d in self.departments for r in d.results]

    def dept(self, name: str) -> DeptResult:
        return next(d for d in self.departments if d.name == name)

    def kpi(self, dept: str, kpi: str) -> KPIResult:
        return next(r for r in self.dept(dept).results if r.kpi.name == kpi)
