"""Build analysis input from the dashboard's demo data (frontend/src/sample-data.json).

Used by tests and `python -m koc_review analyze --sample` until Power BI is wired up.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..paths import SAMPLE_DATA_FILE


def load_sample_data(path: Path = SAMPLE_DATA_FILE) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def trends_from_data(data: dict) -> dict[str, dict[str, list[float | None]]]:
    """{dept: {kpi: trend}} from a dashboard data object."""
    return {d["name"]: {k["name"]: list(k["trend"]) for k in d["kpis"]} for d in data["depts"]}


def load_sample_trends(path: Path = SAMPLE_DATA_FILE) -> dict[str, dict[str, list[float | None]]]:
    return trends_from_data(load_sample_data(path))
