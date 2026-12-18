"""Loads config/kpis.yaml into typed objects."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .paths import CONFIG_FILE

FORMATS = {"number", "percent", "currency", "days", "hours", "minutes"}


def normalize_name(name: str) -> str:
    """Report names are compared ignoring case and extra spaces."""
    return re.sub(r"\s+", " ", name).strip().casefold()


@dataclass
class KPI:
    name: str
    format: str = "number"
    higher_is_better: bool = True
    target: float | None = None
    warn_pct: float = 10
    measure: str | None = None  # Power BI measure name


@dataclass
class Department:
    name: str
    report: str
    owner: str = ""
    kpis: list[KPI] = field(default_factory=list)


@dataclass
class Config:
    departments: list[Department]
    history_months: int = 13
    # Workspace reports deliberately left out of the review (skipped by discovery).
    excluded_reports: list[str] = field(default_factory=list)


def load_config(path: Path = CONFIG_FILE) -> Config:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    settings = raw.get("settings", {})
    default_warn = settings.get("default_warn_pct", 10)
    depts = []
    for d in raw.get("departments", []):
        kpis = []
        for k in d.get("kpis", []):
            fmt = k.get("format", "number")
            if fmt not in FORMATS:
                raise ValueError(f"{d['name']} / {k['name']}: unknown format '{fmt}'")
            kpis.append(KPI(
                name=k["name"], format=fmt,
                higher_is_better=k.get("higher_is_better", True),
                target=k.get("target"),
                warn_pct=k.get("warn_pct", default_warn),
                measure=k.get("measure"),
            ))
        depts.append(Department(d["name"], d["report"], d.get("owner", ""), kpis))
    excluded = list(settings.get("excluded_reports") or [])
    excluded_norm = {normalize_name(x) for x in excluded}
    clash = sorted(d.report for d in depts if normalize_name(d.report) in excluded_norm)
    if clash:
        raise ValueError(f"report(s) both configured and excluded: {', '.join(clash)}")
    return Config(depts, settings.get("history_months", 13), excluded)
