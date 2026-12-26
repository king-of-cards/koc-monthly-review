"""Hand readings: numbers read off the Power BI report pages by a person, saved in the readings file
(backend/tests/fixtures/power_bi_readings.json, also the tests' fixture).

A reading is what lets a number show ✓ "Matches Power BI": it confirms the number independently, because a
person saw the same value on the report. Each reading stores the fingerprint (query_sha) of the query the
number used when it was read. If the query changes later, the reading no longer counts (and the fixture
test fails) until the number is read again: `python -m koc_review checks add ...`.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any

from ..config import KPI, Department
from ..paths import BACKEND_DIR

READINGS_FILE = BACKEND_DIR / "tests" / "fixtures" / "power_bi_readings.json"
_FIXED_MONTH = ["2000-01"]                      # the query text without the month, for the fingerprint


def query_sha(k: KPI, dept: Department) -> str:
    """12 hex characters: the query the number runs (a ratio: its parts' queries and how they combine)."""
    from .fetch import kpi_query                 # fetch imports this module
    if k.ratio:
        by = {x.key: x for x in dept.kpis}
        text = "ratio|" + "+".join(query_sha(by[p], dept) for p in k.ratio.numerator) + "|÷|" \
            + "+".join(query_sha(by[p], dept) for p in k.ratio.denominator)
    elif k.unavailable:
        text = "unavailable"
    else:
        text = kpi_query(k, _FIXED_MONTH)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def load_readings(path: Path | None = None) -> list[dict]:
    p = path or READINGS_FILE
    if not p.exists():
        return []
    return list(json.loads(p.read_text(encoding="utf-8")).get("readings") or [])


def find_kpi(config, key: str) -> tuple[Department, KPI]:
    for d in config.departments:
        for k in d.kpis:
            if k.key == key:
                return d, k
    raise ValueError(f"no KPI with key '{key}' in kpis.yaml")


def add_reading(config, key: str, period: str, value: float, source: str, *, path: Path | None = None,
                today: date | None = None, tolerance_pct: float | None = None) -> dict:
    """Append a reading (replacing an earlier one for the same KPI, period and source) and return it."""
    d, k = find_kpi(config, key)
    if k.unavailable:
        raise ValueError(f"{k.name} has no data source, so there is nothing to confirm")
    p = path or READINGS_FILE
    doc: dict[str, Any] = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"readings": []}
    r = {"kpi": k.key, "dept": d.name, "name": k.name, "period": period, "value": value, "source": source,
         "read_on": (today or date.today()).isoformat(), "query_sha": query_sha(k, d)}
    if tolerance_pct:
        r["tolerance_pct"] = tolerance_pct
    doc["readings"] = [x for x in doc.get("readings") or []
                       if not (x["kpi"] == k.key and x["period"] == period and x.get("source") == source)] + [r]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return r
