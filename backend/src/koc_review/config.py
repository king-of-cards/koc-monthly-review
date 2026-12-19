"""Loads config/kpis.yaml into typed objects.

Each KPI belongs to a report page and has exactly one source:
  measure: "<Power BI measure>"
  column:  {table, column, agg: sum | average | count_rows | distinct_count}
  ratio:   {numerator: <kpi> or [<kpi>, ...], denominator: <kpi> or [...]}  (computed by us)
plus optional filters, and a date_column ('Table[Column]') used to cut it by month.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .paths import CONFIG_FILE

FORMATS = {"number", "percent", "currency", "days", "hours", "minutes"}
DIRECTIONS = {"higher", "lower", "neutral"}
AGGS = {"sum", "average", "count_rows", "distinct_count"}
# How monthly values combine into a longer period:
#   sum      counts and amounts
#   average  days / times / rates we can't rebuild (mean of the months)
#   ratio    recomputed as sum(numerator) / sum(denominator), never averaged
#   last     snapshots (headcount, pending at month end): the period's last month
COMBINES = {"sum", "average", "ratio", "last"}
FILTER_OPS = {"eq", "ne", "in", "not_in", "not_blank", "blank"}
# in_month: date in the month; up_to_month_end: everything up to the month end;
# snapshot: no date filter, today's value, shown for the last fetched month only
DATE_FILTERS = {"in_month", "up_to_month_end", "snapshot"}
# where a target comes from: baseline = recent average (python -m koc_review targets --baseline),
# agreed = set by the department head (targets sheet, --import); agreed is never overwritten
TARGET_SOURCES = {"", "baseline", "agreed"}
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_COLREF = re.compile(r"^'?(?P<table>.+?)'?\[(?P<column>[^\]]+)\]$")


def normalize_name(name: str) -> str:
    """Report and page names are compared ignoring case and extra spaces."""
    return re.sub(r"\s+", " ", name).strip().casefold()


def parse_colref(ref: str) -> tuple[str, str]:
    """'Date Dimension[Date]' -> ('Date Dimension', 'Date')."""
    m = _COLREF.match(ref.strip())
    if not m:
        raise ValueError(f"expected 'Table[Column]', got {ref!r}")
    return m["table"], m["column"]


@dataclass
class Filter:
    column: str                 # 'Table[Column]'
    op: str = "eq"
    value: Any = None


@dataclass
class ColumnSource:
    table: str
    agg: str
    column: str | None = None   # not needed for count_rows


@dataclass
class RatioSource:
    numerator: list[str]        # KPI names, summed
    denominator: list[str]


@dataclass
class KPI:
    name: str
    format: str = "number"
    higher_is_better: bool = True
    target: float | None = None
    warn_pct: float = 10
    target_source: str = ""                 # baseline | agreed ("" = typed in by hand)
    target_basis: str = ""                  # e.g. "avg Aug–Oct 2026"
    measure: str | None = None              # Power BI measure name
    # --- Power BI source and placement ---
    page: str = ""
    direction: str | None = None            # higher | lower | neutral (default from higher_is_better)
    column: ColumnSource | None = None
    ratio: RatioSource | None = None
    filters: list[Filter] = field(default_factory=list)
    combine: str = "sum"
    date_column: str | None = None
    date_filter: str = "in_month"
    date_guessed: bool = False              # no relationship / several candidates: check it
    # --- how it is shown and scored ---
    scored: bool | None = None              # default: has a direction and isn't info/hidden/unavailable
    info_only: bool = False
    unavailable: bool = False               # no source yet
    hidden: bool = False                    # helper for a ratio, not shown
    confirm: bool = False                   # shown as "to confirm", never scored until verified
    verified: bool = False                  # checked against Power BI by hand: shown as "Verified"
    source_error: str = ""                  # known bug in the Power BI measure: "error in source"
    alternative_to: str = ""                # hidden variant of another KPI, fetched to compare
    settle_months: int = 0                  # a month is scored only once it is this many months old
    ask_target: str = ""                    # not scored yet, but the targets sheet asks for this
    priority: bool = False                  # key KPI: listed first (max 3 per department); no effect on scores
    note: str = ""

    def __post_init__(self) -> None:
        if self.direction is None:
            self.direction = "higher" if self.higher_is_better else "lower"
        self.higher_is_better = self.direction != "lower"
        if self.scored is None:
            self.scored = (self.direction != "neutral" and not self.info_only and not self.hidden
                           and not self.unavailable and not self.confirm and not self.source_error)

    @property
    def source_kind(self) -> str | None:
        return "measure" if self.measure else "column" if self.column else "ratio" if self.ratio else None


@dataclass
class Breakdown:
    name: str
    page: str
    by: str                                 # 'Table[Column]' to group by
    measure: str | None = None
    column: ColumnSource | None = None
    filters: list[Filter] = field(default_factory=list)
    date_column: str | None = None
    date_guessed: bool = False
    format: str = "number"
    combine: str = "sum"
    top: int = 5
    confirm: bool = False
    note: str = ""


@dataclass
class PageNote:
    page: str
    note: str
    confirm: bool = False


@dataclass
class Department:
    name: str
    report: str
    owner: str = ""
    kpis: list[KPI] = field(default_factory=list)
    breakdowns: list[Breakdown] = field(default_factory=list)
    page_notes: list[PageNote] = field(default_factory=list)
    data_starts: str = ""                   # YYYY-MM-DD when the source's data begins (partial month)
    note: str = ""

    def kpi(self, name: str) -> KPI:
        return next(k for k in self.kpis if k.name == name)

    @property
    def pages(self) -> list[str]:
        """Pages this config covers, in first-seen order."""
        seen: dict[str, None] = {}
        for p in [k.page for k in self.kpis] + [b.page for b in self.breakdowns] + [n.page for n in self.page_notes]:
            if p:  # hidden ratio helpers have no page
                seen.setdefault(p, None)
        return list(seen)


@dataclass
class Config:
    departments: list[Department]
    history_months: int = 13
    # Workspace reports deliberately left out of the review (skipped by discovery).
    excluded_reports: list[str] = field(default_factory=list)


# ---------- loading ----------
def _list(v: Any) -> list:
    return [] if v is None else v if isinstance(v, list) else [v]


def _filters(raw: Any, where: str) -> list[Filter]:
    out = []
    for f in _list(raw):
        flt = Filter(f["column"], f.get("op", "eq"), f.get("value"))
        if flt.op not in FILTER_OPS:
            raise ValueError(f"{where}: unknown filter op '{flt.op}'")
        parse_colref(flt.column)
        out.append(flt)
    return out


def _column(raw: dict | None, where: str) -> ColumnSource | None:
    if raw is None:
        return None
    src = ColumnSource(raw["table"], raw.get("agg", "sum"), raw.get("column"))
    if src.agg not in AGGS:
        raise ValueError(f"{where}: unknown agg '{src.agg}'")
    if src.agg != "count_rows" and not src.column:
        raise ValueError(f"{where}: agg '{src.agg}' needs a column")
    return src


def _check_choice(value: str, allowed: set[str], what: str, where: str) -> None:
    if value not in allowed:
        raise ValueError(f"{where}: unknown {what} '{value}' (use {', '.join(sorted(allowed))})")


def _kpi(k: dict, dept: dict, defaults: dict, default_warn: float) -> KPI:
    where = f"{dept['name']} / {k.get('name')}"
    get = lambda key, fallback=None: k.get(key, defaults.get(key, fallback))  # noqa: E731
    ratio = None
    if k.get("ratio"):
        ratio = RatioSource(_list(k["ratio"]["numerator"]), _list(k["ratio"]["denominator"]))
    direction = k.get("direction")
    if direction is None and "higher_is_better" in k:      # old style
        direction = "higher" if k["higher_is_better"] else "lower"
    kpi = KPI(
        name=k["name"], format=get("format", "number"), target=k.get("target"),
        warn_pct=k.get("warn_pct", default_warn), measure=k.get("measure"),
        target_source=str(k.get("target_source") or ""), target_basis=str(k.get("target_basis") or ""),
        page=k.get("page", ""), direction=direction or defaults.get("direction", "higher"),
        column=_column(k.get("column"), where), ratio=ratio,
        filters=_filters(k.get("filter"), where),
        combine=k.get("combine") or ("ratio" if ratio else defaults.get("combine", "sum")),
        date_column=None if ratio or k.get("unavailable") or k.get("date_filter") == "snapshot"
        else k.get("date_column", dept.get("date_column")),
        date_filter=k.get("date_filter", "in_month"),
        # a ratio's date comes from its parts, so it isn't "guessed" itself
        # (a verified KPI's date column has been checked against Power BI)
        date_guessed=False if ratio or k.get("unavailable") or k.get("verified")
        or k.get("date_filter") == "snapshot"
        else bool(k.get("date_guessed", dept.get("date_guessed", False))),
        scored=k.get("scored"), info_only=bool(k.get("info_only", False)),
        unavailable=bool(k.get("unavailable", False)), hidden=bool(k.get("hidden", False)),
        confirm=bool(k.get("confirm", False)), verified=bool(k.get("verified", False)),
        source_error=k.get("source_error", ""),
        alternative_to=k.get("alternative_to", ""), note=k.get("note", ""),
        settle_months=k.get("settle_months", 0), ask_target=str(k.get("ask_target") or ""),
        priority=bool(k.get("priority", False)),
    )
    _check_choice(kpi.format, FORMATS, "format", where)
    _check_choice(kpi.direction, DIRECTIONS, "direction", where)
    _check_choice(kpi.combine, COMBINES, "combine", where)
    _check_choice(kpi.date_filter, DATE_FILTERS, "date_filter", where)
    _check_choice(kpi.target_source, TARGET_SOURCES, "target_source", where)
    if kpi.target is not None and not isinstance(kpi.target, (int, float)):
        raise ValueError(f"{where}: target must be a number")
    if isinstance(kpi.settle_months, bool) or not isinstance(kpi.settle_months, int) or kpi.settle_months < 0:
        raise ValueError(f"{where}: settle_months must be a whole number of months (0 or more)")
    if kpi.target_source and kpi.target is None:
        raise ValueError(f"{where}: target_source without a target")
    sources = [s for s in ("measure", "column", "ratio") if k.get(s)]
    if kpi.unavailable:
        if sources:
            raise ValueError(f"{where}: unavailable KPIs can't have a source")
        kpi.scored = False
    elif len(sources) != 1:
        raise ValueError(f"{where}: needs exactly one of measure / column / ratio (got {sources or 'none'})")
    if kpi.ratio and kpi.combine != "ratio":
        raise ValueError(f"{where}: ratio KPIs must use combine: ratio")
    if kpi.combine == "ratio" and not kpi.ratio:
        raise ValueError(f"{where}: combine: ratio needs a ratio source")
    # verified + confirm is allowed: the number matches Power BI, but the KPI waits for an agreed
    # target (e.g. history that uses today's status) before it is scored
    if kpi.verified and (kpi.source_error or kpi.unavailable):
        raise ValueError(f"{where}: a verified KPI can't also be unavailable or in error")
    if (kpi.measure or kpi.column) and not kpi.date_column and kpi.date_filter != "snapshot":
        raise ValueError(f"{where}: needs a date_column (or a department date_column)")
    if kpi.date_column:
        parse_colref(kpi.date_column)
    if kpi.scored and (kpi.direction == "neutral" or kpi.info_only or kpi.hidden
                       or kpi.confirm or kpi.source_error):
        raise ValueError(f"{where}: neutral, info_only, hidden, to-confirm and source-error KPIs "
                         "can't be scored")
    if not kpi.page and not kpi.hidden:
        raise ValueError(f"{where}: needs a page")
    return kpi


def _breakdown(b: dict, dept: dict) -> Breakdown:
    where = f"{dept['name']} / breakdown {b.get('name')}"
    bd = Breakdown(
        name=b["name"], page=b["page"], by=b["by"], measure=b.get("measure"),
        column=_column(b.get("column"), where), filters=_filters(b.get("filter"), where),
        date_column=b.get("date_column", dept.get("date_column")),
        date_guessed=bool(b.get("date_guessed", dept.get("date_guessed", False))),
        format=b.get("format", "number"), combine=b.get("combine", "sum"),
        top=int(b.get("top", 5)), confirm=bool(b.get("confirm", False)), note=b.get("note", ""))
    parse_colref(bd.by)
    if bool(bd.measure) == bool(bd.column):
        raise ValueError(f"{where}: needs exactly one of measure / column")
    if not bd.date_column:
        raise ValueError(f"{where}: needs a date_column")
    _check_choice(bd.format, FORMATS, "format", where)
    _check_choice(bd.combine, COMBINES - {"ratio"}, "combine", where)
    return bd


MAX_PRIORITY = 3   # key KPIs per department


def load_config(path: Path = CONFIG_FILE) -> Config:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    settings = raw.get("settings", {})
    default_warn = settings.get("default_warn_pct", 10)
    defaults = settings.get("kpi_defaults", {}) or {}
    depts = []
    for d in raw.get("departments", []):
        kpis = [_kpi(k, d, defaults, default_warn) for k in d.get("kpis", [])]
        names = [k.name for k in kpis]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"{d['name']}: duplicate KPI names: {', '.join(dupes)}")
        key = [k.name for k in kpis if k.priority]
        if len(key) > MAX_PRIORITY:
            raise ValueError(f"{d['name']}: {len(key)} KPIs have priority: true ({', '.join(key)}); "
                             f"at most {MAX_PRIORITY} per department")
        hidden_key = [k.name for k in kpis if k.priority and k.hidden]
        if hidden_key:
            raise ValueError(f"{d['name']}: hidden KPI(s) can't be priority: {', '.join(hidden_key)}")
        for k in kpis:
            for ref in (k.ratio.numerator + k.ratio.denominator) if k.ratio else []:
                if ref not in names:
                    raise ValueError(f"{d['name']} / {k.name}: ratio refers to unknown KPI '{ref}'")
                if kpis[names.index(ref)].ratio:
                    raise ValueError(f"{d['name']} / {k.name}: ratio of a ratio ('{ref}') isn't supported")
            if k.alternative_to and k.alternative_to not in names:
                raise ValueError(f"{d['name']} / {k.name}: alternative_to unknown KPI '{k.alternative_to}'")
        depts.append(Department(
            d["name"], d["report"], d.get("owner", ""), kpis,
            [_breakdown(b, d) for b in d.get("breakdowns", []) or []],
            [PageNote(p["page"], p.get("note", ""), bool(p.get("confirm", False)))
             for p in d.get("page_notes", []) or []],
            str(d.get("data_starts") or ""), d.get("note", ""),
        ))
        if depts[-1].data_starts and not _DAY.match(depts[-1].data_starts):
            raise ValueError(f"{d['name']}: data_starts must be YYYY-MM-DD")
    excluded = list(settings.get("excluded_reports") or [])
    excluded_norm = {normalize_name(x) for x in excluded}
    clash = sorted(d.report for d in depts if normalize_name(d.report) in excluded_norm)
    if clash:
        raise ValueError(f"report(s) both configured and excluded: {', '.join(clash)}")
    return Config(depts, settings.get("history_months", 13), excluded)
