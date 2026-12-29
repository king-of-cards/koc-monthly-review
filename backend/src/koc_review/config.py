"""Loads config/kpis.yaml into typed objects.

Each KPI belongs to a report page and has exactly one source:
  measure: "<Power BI measure>"
  column:  {table, column, agg: sum | average | count_rows | distinct_count}
  dax:     "<a scalar DAX expression>"   (aggregates only; evaluated per month like a measure)
  ratio:   {numerator: <kpi key> or [<key>, ...], denominator: <key> or [...]}  (computed by us)
plus optional filters, and a date_column ('Table[Column]') used to cut it by month.

KPIs are judged against the store's own history (analysis/period.py), never against targets.
Segments are small multi-column tables (per branch, per executive, per lead source...).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .analysis.say import ONLY_PLACEHOLDERS, PLACEHOLDERS, TEMPLATE_KINDS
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
# before_month_end / from_month_end: a second date column cut at the end of the month (e.g. a job
# finished by 30 Nov: last_modified_date < 1 Dec), so a status changed later is not counted.
FILTER_OPS = {"eq", "ne", "in", "not_in", "not_blank", "blank", "before_month_end", "from_month_end"}
MAX_HEADLINE = 5
# in_month: date in the month; up_to_month_end: everything up to the month end;
# snapshot: no date filter, today's value, shown for the last fetched month only
DATE_FILTERS = {"in_month", "up_to_month_end", "snapshot"}
DEFAULT_STEADY_PCT = 5.0        # within ±5% of the comparison month = About the same
# Fields that belonged to the old target-based scoring: refused with a clear message.
REMOVED_FIELDS = ("target", "target_source", "target_basis", "warn_pct", "ask_target")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_KEY = re.compile(r"^[a-z][a-z0-9_]*$")
_MONTH = re.compile(r"^\d{4}-\d{2}$")

_COLREF = re.compile(r"^'?(?P<table>.+?)'?\[(?P<column>[^\]]+)\]$")


def normalize_name(name: str) -> str:
    """Report and page names are compared ignoring case and extra spaces."""
    return re.sub(r"\s+", " ", name).strip().casefold()


def slug(name: str) -> str:
    """'Walk-ins not attended' -> 'walk_ins_not_attended', 'Delivered %' -> 'delivered_pct' (a default key)."""
    s = re.sub(r"[^a-z0-9]+", "_", name.lower().replace("%", " pct ")).strip("_")
    return s if s and s[0].isalpha() else f"k_{s}"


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
    numerator: list[str]        # KPI keys, summed
    denominator: list[str]


@dataclass
class KPI:
    name: str                               # plain display name ("Walk-ins not attended")
    key: str = ""                           # snake_case, stable ("store_walkins_not_attended")
    tip: str = ""                           # one line: what this means (dashboard tooltip)
    how: str = ""                           # "how this is counted" ({month}, {month_end}, {today}); default
                                            # built from tip, date column, filters (analysis/checks.py)
    format: str = "number"
    direction: str = "higher"               # higher | lower | neutral
    steady_pct: float = DEFAULT_STEADY_PCT  # within ±this % of the comparison month = About the same
    measure: str | None = None              # Power BI measure name
    dax: str | None = None                  # scalar DAX expression (aggregate)
    # --- Power BI source and placement ---
    page: str = ""
    block: str = ""                         # display group ("Footfall & conversion"); default: the page
    column: ColumnSource | None = None
    ratio: RatioSource | None = None
    filters: list[Filter] = field(default_factory=list)
    combine: str = "sum"
    date_column: str | None = None
    date_filter: str = "in_month"
    date_guessed: bool = False              # no relationship / several candidates: check it
    # --- how it is shown and judged ---
    judged: bool | None = None              # gets Better / Steady / Worse (default: unless flagged below)
    info_only: bool = False
    unavailable: bool = False               # no source yet
    hidden: bool = False                    # helper for a ratio, not shown
    confirm: bool = False                   # shown as "to confirm", not judged until checked
    verified: bool = False                  # checked against Power BI by hand: shown as "Verified"
    housekeeping: bool = False              # a data-quality count: shown as an action item, never a trend
    source_error: str = ""                  # known bug in the Power BI measure: "error in source"
    alternative_to: str = ""                # hidden variant of another KPI, fetched to compare
    settle_months: int = 0                  # a month is judged only once it is this many months old
    priority: bool = False                  # key KPI: listed first (max 3 per department)
    headline: bool = False                  # one of the department's 3-5 headline numbers on the dashboard
    action: str = ""                        # why it matters / what to do, shown when it got worse
    notice: str = ""                        # hidden helper: a note shown when its month value is above 0
    notice_detail: str = ""                 # text DAX for the notice's {detail} (the report month only)
    checks: list[dict] = field(default_factory=list)   # verify.md cross-checks (see `check` in kpis.yaml)
    note: str = ""
    no_second_source: str = ""              # searched for a second source and found none: what was looked at
    read_at: str = ""                       # the visual / card to read on the report (reading list)
    # --- plain sentences (analysis/say.py): templates; a missing one is made from the name ---
    say: dict = field(default_factory=dict)  # {up, down, same, only}: from say_up / say_down / say_same / say_only
    meaning: str = ""                       # the card's always-visible line (default: tip)
    short: str = ""                         # the name in a follow-on list ("people who found us on Google and visited")
    # a win (Better) is listed under What went well only when it moved at least this much, both ways:
    min_win_pct: float = 10.0               # per cent of the comparison month's value
    min_win_units: float | None = None      # in the number's own units (% numbers: points); None = by format
    say_open: str = ""                      # housekeeping: what is still open, no full stop ("{value} orders are still missing")
    fix: str = ""                           # housekeeping: the specific fix ("Add them to the billing system.")
    # --- the friendly card (frontend views.js) and Data to fix ---
    why_matters: str = ""                   # `why`: one plain sentence on what the number means for the business
    unit: str = ""                          # shown after the number ("walk-ins", "out of every 100 visitors")
    diff_up: str = ""                       # the comparison when it rose, with {diff}: "{diff} slower"
    diff_down: str = ""                     # ... when it fell: "{diff} faster"
    head: dict = field(default_factory=dict)  # {up, down, same}: the card's headline (default: say_* before ":")
    fix_owner: str = ""                     # who fixes a Data to fix item ("Store managers", "Logistics team")
    fix_todo: str = ""                      # what they do, lower case, {value}: "add the {value} orders ..."
    confirm_owner: str = ""                 # not yet confirmed: who is asked ("the HR head")
    confirm_question: str = ""              # ... and what ("0 or 2 on notice")
    num_format: str = ""                    # a ratio's parts, for {num} / {den} (from the parts' formats)
    den_format: str = ""

    def __post_init__(self) -> None:
        if not self.key:
            self.key = slug(self.name)
        if self.judged is None:
            self.judged = not (self.info_only or self.hidden or self.unavailable or self.confirm
                               or self.source_error or self.housekeeping)

    @property
    def higher_is_better(self) -> bool:
        return self.direction != "lower"

    @property
    def source_kind(self) -> str | None:
        return ("measure" if self.measure else "dax" if self.dax else "column" if self.column
                else "ratio" if self.ratio else None)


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
    adds_up_to: str = ""                    # KPI key the month's rows must add up to (consistency check)


@dataclass
class SegmentColumn:
    key: str
    name: str
    format: str = "number"
    measure: str | None = None
    column: ColumnSource | None = None
    dax: str | None = None
    filters: list[Filter] = field(default_factory=list)
    ratio: tuple[str, str] | None = None    # (numerator column key, denominator column key)
    # a Power BI rate measure that should equal numerator ÷ denominator: used as fetched for single
    # months, recomputed from the parts for longer periods, and checked against them in verify.md
    same_as: tuple[str, str] | None = None
    tip: str = ""

    @property
    def computed(self) -> bool:
        return self.ratio is not None


@dataclass
class Segment:
    """A multi-column table cut by one column (per branch, per executive, per lead source...)."""
    key: str
    name: str
    page: str
    by: str                                 # 'Table[Column]'
    columns: list[SegmentColumn]
    block: str = ""
    date_column: str | None = None
    date_guessed: bool = False
    people: bool = False                    # keys are people's names: dashboard only, never to the AI
    top: int | None = None                  # keep the top N keys (by sort_by over the window) ...
    others: str = ""                        # ... and add the rest up under this label
    blank_label: str = "(not filled in)"
    sort_by: str = ""                       # column key to order rows by (default: the first column)
    rank_by: str = ""                       # column key for best / weakest (e.g. conversion rate)
    rank_min: tuple[str, float] | None = None   # (column key, minimum) to be ranked: no 100% from 2 walk-ins
    movers_by: str = ""                     # column key for the biggest movers vs last month
    tip: str = ""
    note: str = ""
    confirm: bool = False
    hide_until_filled: bool = False         # left off the dashboard while every row's `by` value is blank
    # consistency checks: [{column, kpi, rule: equal | at_most}]: the month's rows add up to the KPI
    adds_up_to: list[dict] = field(default_factory=list)

    def col(self, key: str) -> SegmentColumn:
        return next(c for c in self.columns if c.key == key)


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
    segments: list[Segment] = field(default_factory=list)
    # consistency checks: [{label, total: <KPI key> or a number, parts: [keys], allow: [keys], note}]
    totals: list[dict] = field(default_factory=list)
    # cause -> effect groups for the feedback: [{cause: key, effects: [keys], action}] (when the cause got
    # worse, the effects that fell with it are one item, not one each)
    follow_on: list[dict] = field(default_factory=list)
    importance: int = 99                    # order in the "No comparison" feedback (1 = first)

    def kpi(self, name_or_key: str) -> KPI:
        return next(k for k in self.kpis if name_or_key in (k.key, k.name))

    @property
    def pages(self) -> list[str]:
        """Pages this config covers, in first-seen order."""
        seen: dict[str, None] = {}
        for p in ([k.page for k in self.kpis] + [s.page for s in self.segments]
                  + [b.page for b in self.breakdowns] + [n.page for n in self.page_notes]):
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


def _check_key(key: str, where: str) -> None:
    if not _KEY.match(key):
        raise ValueError(f"{where}: key '{key}' must be snake_case (a-z, 0-9, _), starting with a letter")


def _check_templates(kpi: KPI, where: str) -> None:
    """Sentence templates: known placeholders only (say_only has no comparison month), no semicolons."""
    for kind, tpl in list(kpi.say.items()) + ([("open", kpi.say_open)] if kpi.say_open else []):
        allowed = ONLY_PLACEHOLDERS if kind in ("only", "open") else PLACEHOLDERS
        bad = [p for p in re.findall(r"\{(\w+)\}", tpl) if p not in allowed]
        if bad:
            raise ValueError(f"{where}: say_{kind} uses unknown placeholder(s) {', '.join(sorted(set(bad)))} "
                             f"(use {', '.join(allowed)})")
        if ";" in tpl:
            raise ValueError(f"{where}: say_{kind} has a semicolon: write two sentences")
        if ("{per100}" in tpl or "{base_per100}" in tpl) and kpi.format != "percent":
            raise ValueError(f"{where}: say_{kind} uses {{per100}}, which is for % numbers only")
        if ("{num}" in tpl or "{den}" in tpl) and not kpi.ratio:
            raise ValueError(f"{where}: say_{kind} uses {{num}} / {{den}}, which are for ratio numbers only")


def _kpi(k: dict, dept: dict, defaults: dict, default_steady: float) -> KPI:
    where = f"{dept['name']} / {k.get('name')}"
    old = [f for f in REMOVED_FIELDS if f in k]
    if old:
        raise ValueError(f"{where}: {', '.join(old)} no longer exist(s): KPIs are compared with their own "
                         "history (the comparison month), not targets. Remove the field(s).")
    get = lambda key, fallback=None: k.get(key, defaults.get(key, fallback))  # noqa: E731
    ratio = None
    if k.get("ratio"):
        ratio = RatioSource(_list(k["ratio"]["numerator"]), _list(k["ratio"]["denominator"]))
    judged = k.get("judged", k.get("scored"))           # `scored` is the old name
    kpi = KPI(
        name=k["name"], key=str(k.get("key") or ""), tip=str(k.get("tip") or ""), how=str(k.get("how") or ""),
        format=get("format", "number"), measure=k.get("measure"), dax=k.get("dax"),
        page=k.get("page", ""), block=str(k.get("block") or ""),
        direction=k.get("direction") or defaults.get("direction", "higher"),
        steady_pct=float(k.get("steady_pct", default_steady)),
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
        judged=judged, info_only=bool(k.get("info_only", False)),
        unavailable=bool(k.get("unavailable", False)), hidden=bool(k.get("hidden", False)),
        confirm=bool(k.get("confirm", False)), verified=bool(k.get("verified", False)),
        housekeeping=bool(k.get("housekeeping", False)),
        source_error=k.get("source_error", ""),
        alternative_to=k.get("alternative_to", ""), note=k.get("note", ""),
        settle_months=k.get("settle_months", 0), priority=bool(k.get("priority", False)),
        headline=bool(k.get("headline", False)), action=str(k.get("action") or ""),
        notice=str(k.get("notice") or ""), notice_detail=str(k.get("notice_detail") or ""),
        checks=_checks(k.get("check")),
        no_second_source=str(k.get("no_second_source") or ""), read_at=str(k.get("read_at") or ""),
        say={kind: str(k[f"say_{kind}"]).strip() for kind in TEMPLATE_KINDS if k.get(f"say_{kind}")},
        meaning=str(k.get("meaning") or "").strip(),
        say_open=str(k.get("say_open") or "").strip().rstrip("."), fix=str(k.get("fix") or "").strip(),
        short=str(k.get("short") or "").strip(),
        why_matters=str(k.get("why") or "").strip(), unit=str(k.get("unit") or "").strip(),
        diff_up=str(k.get("diff_up") or "").strip(), diff_down=str(k.get("diff_down") or "").strip(),
        head={kind: str(k[f"head_{kind}"]).strip() for kind in ("up", "down", "same") if k.get(f"head_{kind}")},
        fix_owner=str(k.get("fix_owner") or "").strip(), fix_todo=str(k.get("fix_todo") or "").strip().rstrip("."),
        confirm_owner=str(k.get("confirm_owner") or "").strip(),
        confirm_question=str(k.get("confirm_question") or "").strip().rstrip("."),
        min_win_pct=float(get("min_win_pct", 10.0)),
        min_win_units=None if get("min_win_units") is None else float(get("min_win_units")),
    )
    _check_templates(kpi, where)
    if kpi.min_win_pct < 0 or (kpi.min_win_units is not None and kpi.min_win_units < 0):
        raise ValueError(f"{where}: min_win_pct and min_win_units can't be negative")
    _check_key(kpi.key, where)
    _check_choice(kpi.format, FORMATS, "format", where)
    _check_choice(kpi.direction, DIRECTIONS, "direction", where)
    _check_choice(kpi.combine, COMBINES, "combine", where)
    _check_choice(kpi.date_filter, DATE_FILTERS, "date_filter", where)
    if not 0 <= kpi.steady_pct <= 100:
        raise ValueError(f"{where}: steady_pct must be between 0 and 100")
    if isinstance(kpi.settle_months, bool) or not isinstance(kpi.settle_months, int) or kpi.settle_months < 0:
        raise ValueError(f"{where}: settle_months must be a whole number of months (0 or more)")
    sources = [s for s in ("measure", "dax", "column", "ratio") if k.get(s)]
    if kpi.unavailable:
        if sources:
            raise ValueError(f"{where}: unavailable KPIs can't have a source")
        kpi.judged = False
    elif len(sources) != 1:
        raise ValueError(f"{where}: needs exactly one of measure / dax / column / ratio (got {sources or 'none'})")
    if kpi.ratio and kpi.combine != "ratio":
        raise ValueError(f"{where}: ratio KPIs must use combine: ratio")
    if kpi.combine == "ratio" and not kpi.ratio:
        raise ValueError(f"{where}: combine: ratio needs a ratio source")
    # verified + confirm is allowed: the number matches Power BI, but its meaning is still to agree
    if kpi.verified and (kpi.source_error or kpi.unavailable):
        raise ValueError(f"{where}: a verified KPI can't also be unavailable or in error")
    if (kpi.measure or kpi.dax or kpi.column) and not kpi.date_column and kpi.date_filter != "snapshot":
        raise ValueError(f"{where}: needs a date_column (or a department date_column)")
    if kpi.date_column:
        parse_colref(kpi.date_column)
    if kpi.judged and (kpi.info_only or kpi.hidden or kpi.confirm or kpi.source_error or kpi.housekeeping):
        raise ValueError(f"{where}: info_only, hidden, to-confirm, source-error and housekeeping KPIs "
                         "can't be judged")
    if not kpi.page and not kpi.hidden:
        raise ValueError(f"{where}: needs a page")
    if kpi.headline and kpi.hidden:
        raise ValueError(f"{where}: a hidden KPI can't be a headline number")
    if kpi.notice and not kpi.hidden:
        raise ValueError(f"{where}: notice is for hidden helper KPIs")
    if kpi.headline and not kpi.why_matters:
        raise ValueError(f"{where}: a headline number needs `why` (one plain sentence: why it matters)")
    if (kpi.notice or (kpi.housekeeping and not kpi.hidden)) and not kpi.fix_owner:
        raise ValueError(f"{where}: a Data to fix item needs `fix_owner` (who fixes it)")
    for f in ("diff_up", "diff_down"):
        if getattr(kpi, f) and "{diff}" not in getattr(kpi, f):
            raise ValueError(f"{where}: {f} needs {{diff}}")
    if kpi.notice_detail and "{detail}" not in kpi.notice:
        raise ValueError(f"{where}: notice_detail needs a notice with {{detail}}")
    for c in kpi.checks:
        if not isinstance(c, dict) or not c.get("label"):
            raise ValueError(f"{where}: check needs a label")
        if c.get("values") is not None or c.get("value") is not None:
            raise ValueError(f"{where}: check '{c['label']}': hand readings (values / value) are not used any more. "
                             "Give the card's measure, column or dax and the page's filters: it is queried live")
        live = [x for x in ("measure", "column", "dax") if c.get(x)]
        if len(live) + bool(c.get("kpi")) != 1:
            raise ValueError(f"{where}: check '{c['label']}' needs one of measure / column / dax (the card, queried "
                             "live with the page's filters) or kpi (another KPI's key)")
        if c.get("from") or c.get("to"):
            if not live or not (_DAY.match(str(c.get("from", ""))) and _DAY.match(str(c.get("to", "")))) \
                    or str(c["from"]) > str(c["to"]):
                raise ValueError(f"{where}: a range check needs a live source and from <= to (YYYY-MM-DD)")
            c["from"], c["to"] = str(c["from"]), str(c["to"])
        if live:
            if kpi.ratio and not c.get("date_column"):
                raise ValueError(f"{where}: a live check on a ratio needs its own date_column")
            check_source(kpi, c, where)                 # validates the source and filters
        if not isinstance(c.get("info", False), bool):
            raise ValueError(f"{where}: check info must be true or false")
        tol = c.setdefault("tolerance_pct", 0)
        if not isinstance(tol, (int, float)) or tol < 0:
            raise ValueError(f"{where}: check tolerance_pct must be a number ≥ 0")
    return kpi


def check_source(kpi: KPI, c: dict, where: str = "") -> KPI:
    """The card a live check queries: its measure / column / dax with the page's filters (`filter`), on
    the check's date_column (default: the KPI's) and date_filter (default: the KPI's)."""
    return KPI(name=f"{kpi.name} – {c['label']}", key=f"{kpi.key}__check", page=c.get("page") or kpi.page,
               format=kpi.format, measure=c.get("measure"), dax=c.get("dax"),
               column=_column(c.get("column"), where), filters=_filters(c.get("filter"), where),
               date_column=c.get("date_column") or kpi.date_column,
               date_filter=c.get("date_filter") or kpi.date_filter, hidden=True)


def _checks(raw) -> list[dict]:
    """`check:` is one check or a list of them."""
    if raw is None:
        return []
    return [dict(c) if isinstance(c, dict) else c for c in (raw if isinstance(raw, list) else [raw])]


def _breakdown(b: dict, dept: dict) -> Breakdown:
    where = f"{dept['name']} / breakdown {b.get('name')}"
    bd = Breakdown(
        name=b["name"], page=b["page"], by=b["by"], measure=b.get("measure"),
        column=_column(b.get("column"), where), filters=_filters(b.get("filter"), where),
        date_column=b.get("date_column", dept.get("date_column")),
        date_guessed=bool(b.get("date_guessed", dept.get("date_guessed", False))),
        format=b.get("format", "number"), combine=b.get("combine", "sum"),
        top=int(b.get("top", 5)), confirm=bool(b.get("confirm", False)), note=b.get("note", ""),
        adds_up_to=str(b.get("adds_up_to") or ""))
    parse_colref(bd.by)
    if bool(bd.measure) == bool(bd.column):
        raise ValueError(f"{where}: needs exactly one of measure / column")
    if not bd.date_column:
        raise ValueError(f"{where}: needs a date_column")
    _check_choice(bd.format, FORMATS, "format", where)
    _check_choice(bd.combine, COMBINES - {"ratio"}, "combine", where)
    return bd


def _segment(s: dict, dept: dict) -> Segment:
    where = f"{dept['name']} / segment {s.get('name')}"
    cols = []
    for c in _list(s.get("columns")):
        cw = f"{where} / {c.get('name')}"
        ratio = None
        if c.get("ratio"):
            r = _list(c["ratio"])
            if len(r) != 2:
                raise ValueError(f"{cw}: ratio is [numerator column key, denominator column key]")
            ratio = (r[0], r[1])
        same_as = None
        if c.get("same_as"):
            r = _list(c["same_as"])
            if len(r) != 2:
                raise ValueError(f"{cw}: same_as is [numerator column key, denominator column key]")
            same_as = (r[0], r[1])
        col = SegmentColumn(key=c.get("key") or slug(c["name"]), name=c["name"], same_as=same_as,
                            format=c.get("format", "percent" if ratio or same_as else "number"),
                            measure=c.get("measure"), column=_column(c.get("column"), cw), dax=c.get("dax"),
                            filters=_filters(c.get("filter"), cw), ratio=ratio, tip=str(c.get("tip") or ""))
        _check_key(col.key, cw)
        _check_choice(col.format, FORMATS, "format", cw)
        n = sum(bool(x) for x in (col.measure, col.column, col.dax, col.ratio))
        if n != 1:
            raise ValueError(f"{cw}: needs exactly one of measure / column / dax / ratio")
        if col.same_as and col.ratio:
            raise ValueError(f"{cw}: same_as is for fetched columns, not ratio columns")
        cols.append(col)
    keys = [c.key for c in cols]
    if not cols:
        raise ValueError(f"{where}: needs columns")
    if len(set(keys)) != len(keys):
        raise ValueError(f"{where}: duplicate column keys")
    for c in cols:
        if c.same_as and not all(x in keys and not next(y for y in cols if y.key == x).ratio
                                 and not next(y for y in cols if y.key == x).same_as for x in c.same_as):
            raise ValueError(f"{where} / {c.name}: same_as must refer to fetched count columns of this segment")
        if c.ratio and not all(x in keys and not next(y for y in cols if y.key == x).ratio for x in c.ratio):
            raise ValueError(f"{where} / {c.name}: ratio must refer to fetched columns of this segment")
    rank_min = None
    if s.get("rank_min"):
        rm = s["rank_min"]
        rank_min = (rm["column"], float(rm["min"]))
    seg = Segment(
        key=s.get("key") or slug(s["name"]), name=s["name"], page=s["page"], by=s["by"], columns=cols,
        block=str(s.get("block") or ""), date_column=s.get("date_column", dept.get("date_column")),
        date_guessed=bool(s.get("date_guessed", dept.get("date_guessed", False))),
        people=bool(s.get("people", False)), top=s.get("top"), others=str(s.get("others") or ""),
        blank_label=str(s.get("blank_label") or "(not filled in)"),
        sort_by=s.get("sort_by") or cols[0].key, rank_by=s.get("rank_by") or "", rank_min=rank_min,
        movers_by=s.get("movers_by") or "", tip=str(s.get("tip") or ""), note=str(s.get("note") or ""),
        confirm=bool(s.get("confirm", False)), hide_until_filled=bool(s.get("hide_until_filled", False)),
        adds_up_to=[dict(x) for x in _list(s.get("adds_up_to"))])
    _check_key(seg.key, where)
    for x in seg.adds_up_to:
        if x.get("column") not in keys or not x.get("kpi") or x.setdefault("rule", "equal") not in ("equal", "at_most"):
            raise ValueError(f"{where}: adds_up_to needs a column of this segment, a kpi and rule equal | at_most")
    parse_colref(seg.by)
    if not seg.date_column:
        raise ValueError(f"{where}: needs a date_column")
    parse_colref(seg.date_column)
    for ref in (seg.sort_by, seg.rank_by, seg.movers_by, rank_min[0] if rank_min else ""):
        if ref and ref not in keys:
            raise ValueError(f"{where}: unknown column key '{ref}'")
    if seg.others and not seg.top:
        raise ValueError(f"{where}: others needs top")
    return seg


def _totals(raw: Any, dept: str, by_ref: dict[str, KPI]) -> list[dict]:
    """Consistency checks: total = the parts added up (allow: extra parts that may make up a gap)."""
    out = []
    for t in _list(raw):
        where = f"{dept} / totals '{t.get('label')}'"
        if not t.get("label") or not t.get("parts"):
            raise ValueError(f"{where}: needs a label and parts")
        total = t.get("total")
        if isinstance(total, bool) or not isinstance(total, (str, int, float)):
            raise ValueError(f"{where}: total is a KPI key or a number")
        refs = ([total] if isinstance(total, str) else []) + _list(t["parts"]) + _list(t.get("allow"))
        for ref in refs:
            if ref not in by_ref:
                raise ValueError(f"{where}: unknown KPI '{ref}'")
        out.append({"label": t["label"], "total": by_ref[total].key if isinstance(total, str) else float(total),
                    "parts": [by_ref[r].key for r in _list(t["parts"])],
                    "allow": [by_ref[r].key for r in _list(t.get("allow"))], "note": str(t.get("note") or "")})
    return out


# cause: the first number explains the others ("Because of that, ... also fell."); together: numbers that
# moved the same way side by side, joined with "and" (no cause claimed)
GROUP_TYPES = ("cause", "together")


def _follow_on(raw: Any, dept: str, by_ref: dict[str, KPI]) -> list[dict]:
    """Cause -> effect groups: {cause, effects: [...], action}; KPI names or keys, stored as keys."""
    out, seen = [], set()
    for g in _list(raw):
        where = f"{dept} / follow_on"
        if not isinstance(g, dict) or not g.get("cause") or not _list(g.get("effects")):
            raise ValueError(f"{where}: each group needs a cause and effects")
        refs = [g["cause"]] + _list(g["effects"])
        for ref in refs:
            if ref not in by_ref:
                raise ValueError(f"{where}: unknown KPI '{ref}'")
        keys = [by_ref[r].key for r in refs]
        if len(set(keys)) != len(keys) or set(keys[1:]) & seen:
            raise ValueError(f"{where}: a KPI is listed twice (as cause and effect, or in two groups)")
        seen |= set(keys[1:])
        kind = g.get("type", "cause")
        if kind not in GROUP_TYPES:
            raise ValueError(f"{where}: type must be one of {', '.join(GROUP_TYPES)}")
        say = {d_: str(g[f"say_{d_}"]).strip() for d_ in ("up", "down") if g.get(f"say_{d_}")}
        if say and kind != "together":
            raise ValueError(f"{where}: say_up / say_down are for together groups")
        if any(";" in t for t in say.values()):
            raise ValueError(f"{where}: a group sentence has a semicolon: write two sentences")
        out.append({"cause": keys[0], "effects": keys[1:], "action": str(g.get("action") or "").strip(),
                    "type": kind, **({"say": say} if say else {})})
    return out


def _importance(v: Any, dept: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise ValueError(f"{dept}: importance must be a whole number from 1")
    return v


MAX_PRIORITY = 3   # key KPIs per department


def load_config(path: Path = CONFIG_FILE) -> Config:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    settings = raw.get("settings", {})
    if "default_warn_pct" in settings:
        raise ValueError("settings.default_warn_pct no longer exists: use default_steady_pct")
    default_steady = float(settings.get("default_steady_pct", DEFAULT_STEADY_PCT))
    defaults = settings.get("kpi_defaults", {}) or {}
    depts = []
    all_keys: dict[str, str] = {}
    for d in raw.get("departments", []):
        kpis = [_kpi(k, d, defaults, default_steady) for k in d.get("kpis", [])]
        names = [k.name for k in kpis]
        keys = [k.key for k in kpis]
        for label, xs in (("names", names), ("keys", keys)):
            dupes = sorted({n for n in xs if xs.count(n) > 1})
            if dupes:
                raise ValueError(f"{d['name']}: duplicate KPI {label}: {', '.join(dupes)}")
        segments = [_segment(s, d) for s in d.get("segments", []) or []]
        local = keys + [s.key for s in segments]
        dupes = sorted({x for x in local if local.count(x) > 1})
        if dupes:
            raise ValueError(f"{d['name']}: key(s) used twice (KPIs and segments share one list): {', '.join(dupes)}")
        for key in local:
            if key in all_keys:
                raise ValueError(f"key '{key}' is used in both {all_keys[key]} and {d['name']}")
            all_keys[key] = d["name"]
        key = [k.name for k in kpis if k.priority]
        if len(key) > MAX_PRIORITY:
            raise ValueError(f"{d['name']}: {len(key)} KPIs have priority: true ({', '.join(key)}); "
                             f"at most {MAX_PRIORITY} per department")
        heads = [k.name for k in kpis if k.headline]
        if len(heads) > MAX_HEADLINE:
            raise ValueError(f"{d['name']}: {len(heads)} KPIs have headline: true ({', '.join(heads)}); "
                             f"at most {MAX_HEADLINE} per department")
        hidden_key = [k.name for k in kpis if k.priority and k.hidden]
        if hidden_key:
            raise ValueError(f"{d['name']}: hidden KPI(s) can't be priority: {', '.join(hidden_key)}")
        by_ref = {k.key: k for k in kpis} | {k.name: k for k in kpis}
        for k in kpis:
            if k.ratio:
                for part in ("numerator", "denominator"):
                    refs = []
                    for ref in getattr(k.ratio, part):
                        if ref not in by_ref:
                            raise ValueError(f"{d['name']} / {k.name}: ratio refers to unknown KPI '{ref}'")
                        if by_ref[ref].ratio:
                            raise ValueError(f"{d['name']} / {k.name}: ratio of a ratio ('{ref}') isn't supported")
                        refs.append(by_ref[ref].key)
                    setattr(k.ratio, part, refs)          # always keys from here on
                    setattr(k, "num_format" if part == "numerator" else "den_format", by_ref[refs[0]].format)
            for c in k.checks:
                if c.get("kpi"):
                    refs = c["kpi"] if isinstance(c["kpi"], list) else [c["kpi"]]
                    for ref in refs:
                        if not isinstance(ref, str) or ref not in by_ref or by_ref[ref] is k:
                            raise ValueError(f"{d['name']} / {k.name}: check refers to unknown KPI '{ref}'")
                    keys_ = [by_ref[ref].key for ref in refs]
                    c["kpi"] = keys_ if isinstance(c["kpi"], list) else keys_[0]   # a list is summed
            if k.alternative_to:
                if k.alternative_to not in by_ref:
                    raise ValueError(f"{d['name']} / {k.name}: alternative_to unknown KPI '{k.alternative_to}'")
                k.alternative_to = by_ref[k.alternative_to].key
        breakdowns = [_breakdown(b, d) for b in d.get("breakdowns", []) or []]
        for x in [s_ for seg in segments for s_ in seg.adds_up_to] + [{"kpi": b.adds_up_to} for b in breakdowns if b.adds_up_to]:
            if x["kpi"] not in by_ref:
                raise ValueError(f"{d['name']}: adds_up_to refers to unknown KPI '{x['kpi']}'")
            x["kpi"] = by_ref[x["kpi"]].key
        for b in breakdowns:
            if b.adds_up_to:
                b.adds_up_to = by_ref[b.adds_up_to].key
        depts.append(Department(
            d["name"], d["report"], d.get("owner", ""), kpis, breakdowns,
            [PageNote(p["page"], p.get("note", ""), bool(p.get("confirm", False)))
             for p in d.get("page_notes", []) or []],
            str(d.get("data_starts") or ""), d.get("note", ""), segments,
            _totals(d.get("totals"), d["name"], by_ref), _follow_on(d.get("follow_on"), d["name"], by_ref),
            _importance(d.get("importance", 99), d["name"]),
        ))
        if depts[-1].data_starts and not _DAY.match(depts[-1].data_starts):
            raise ValueError(f"{d['name']}: data_starts must be YYYY-MM-DD")
    excluded = list(settings.get("excluded_reports") or [])
    excluded_norm = {normalize_name(x) for x in excluded}
    clash = sorted(d.report for d in depts if normalize_name(d.report) in excluded_norm)
    if clash:
        raise ValueError(f"report(s) both configured and excluded: {', '.join(clash)}")
    return Config(depts, settings.get("history_months", 13), excluded)
