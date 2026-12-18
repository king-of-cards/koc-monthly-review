"""Steps 2-4 - Compare each KPI (target, last month, last year), rate it
(on track / watch / off track) and compute department + overall health scores.
Also streak detection ("worse 3 months in a row") from history.

The rules mirror frontend/src/main.js exactly, so the backend (feedback, email)
and the dashboard always show the same statuses and scores.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from ..config import KPI, Config, Department
from .compare import better, value_at, vs_last_year, vs_prev, vs_target
from .health import count_statuses, health
from .models import DeptResult, KPIResult, Report, Streak
from .status import status
from .streaks import streak

# {department name: {KPI name: [13 monthly values, oldest first, last = report month]}}
Trends = Mapping[str, Mapping[str, Sequence[float | None]]]

__all__ = ["analyze", "Trends", "Report", "DeptResult", "KPIResult", "Streak"]


def analyze_kpi(dept: str, kpi: KPI, trend: Sequence[float | None], i: int) -> KPIResult:
    v = value_at(trend, i)
    t, p, ly = vs_target(kpi, trend, i), vs_prev(trend, i), vs_last_year(trend, i)
    return KPIResult(
        dept=dept, kpi=kpi,
        value=v, prev=value_at(trend, i - 1), last_year=value_at(trend, i - 12),
        status=status(kpi, v), prev_status=status(kpi, value_at(trend, i - 1)),
        vs_target_pct=t, vs_prev_pct=p, vs_ly_pct=ly,
        better_pct={"target": better(kpi, t), "prev": better(kpi, p), "ly": better(kpi, ly)},
        streak=streak(kpi, trend, i),
    )


def analyze_dept(dept: Department, trends: Mapping[str, Sequence[float | None]], i: int) -> DeptResult:
    results = [analyze_kpi(dept.name, k, trends.get(k.name, ()), i) for k in dept.kpis]
    return DeptResult(
        name=dept.name, owner=dept.owner, results=results,
        counts=count_statuses(r.status for r in results),
        score=health(r.status for r in results),
        prev_score=health(r.prev_status for r in results),
    )


def analyze(config: Config, trends: Trends, index: int | None = None) -> Report:
    """Analyse every KPI in the config against its trend.

    index is the report month's position in each trend; by default the last of
    config.history_months (12 for a 13-month trend). KPIs with no trend data
    get status "none" and don't count towards health scores.
    """
    i = config.history_months - 1 if index is None else index
    depts = [analyze_dept(d, trends.get(d.name, {}), i) for d in config.departments]
    results = [r for d in depts for r in d.results]
    return Report(
        index=i, departments=depts,
        counts=count_statuses(r.status for r in results),
        score=health(r.status for r in results),
        prev_score=health(r.prev_status for r in results),
    )
