"""Step 1 - pull monthly values for every KPI, breakdown and segment in kpis.yaml.

One read-only DAX query per KPI (and per breakdown / segment): the query returns one aggregated
value per month (per group for breakdowns and segments), never individual rows. Ratio KPIs and
ratio columns are computed here from their parts. A failing KPI is recorded and the others carry on.
Segments with `top` keep their top keys and add the rest up under `others`, so free-text answers
never leave this step.
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from ..config import Breakdown, ColumnSource, Config, Department, Filter, KPI, Segment, check_source, parse_colref
from ..paths import OUTPUT_DIR
from .client import PowerBIClient, PowerBIError
from .discover import _match

FETCH_DIR = OUTPUT_DIR / "fetch"
SNAPSHOT_GRACE_DAYS = 3      # a snapshot (today's value) counts for the month only up to the 3rd of the next
CHECK_MONTHS = 3             # live checks are compared for the last 3 months
DRIFT_PCT = 0.5              # a check allows ±1 (counts) or ±0.5%, whichever is larger
Series = list[float | None]


# ---------- months ----------
def month_list(end: str, n: int) -> list[str]:
    """['2024-11', ..., '2026-11'] for end='2026-11', n=25."""
    y, m = (int(x) for x in end.split("-"))
    if not 1 <= m <= 12 or n < 1:
        raise ValueError(f"bad month '{end}' or count {n}")
    out = []
    for _ in range(n):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return out[::-1]


def last_full_month(today: date | None = None) -> str:
    t = today or date.today()
    return f"{t.year - 1}-12" if t.month == 1 else f"{t.year}-{t.month - 1:02d}"


# ---------- DAX building ----------
def q_table(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


def q_col(ref: str) -> str:
    table, column = parse_colref(ref)
    return f"{q_table(table)}[{column.replace(']', ']]')}]"


def q_value(v: Any) -> str:
    if isinstance(v, bool):
        return "TRUE()" if v else "FALSE()"
    if isinstance(v, (int, float)):
        return repr(v)
    return '"' + str(v).replace('"', '""') + '"'


def filter_dax(f: Filter) -> str:
    col = q_col(f.column)
    if f.op == "eq":
        return f"{col} = {q_value(f.value)}"
    if f.op == "ne":
        return f"{col} <> {q_value(f.value)}"
    if f.op == "in":
        values = f.value if isinstance(f.value, list) else [f.value]
        return f"{col} IN {{{', '.join(q_value(v) for v in values)}}}"
    if f.op == "not_in":
        values = f.value if isinstance(f.value, list) else [f.value]
        return f"NOT {col} IN {{{', '.join(q_value(v) for v in values)}}}"
    if f.op == "not_blank":
        return f"LEN({col}) > 0"
    if f.op == "blank":
        return f"LEN({col}) = 0"
    if f.op == "before_month_end":              # e.g. finished by the end of the month, not later
        return f"{col} < __end"
    if f.op == "from_month_end":
        return f"{col} >= __end"
    raise ValueError(f"unknown filter op {f.op}")


def value_dax(measure: str | None, column: ColumnSource | None, dax: str | None = None) -> str:
    if measure:
        return f"[{measure.replace(']', ']]')}]"
    if dax:
        return f"({' '.join(dax.split())})"
    assert column is not None
    if column.agg == "count_rows":
        return f"COUNTROWS({q_table(column.table)})"
    ref = q_col(f"{column.table}[{column.column}]")
    return {"sum": "SUM", "average": "AVERAGE", "distinct_count": "DISTINCTCOUNT"}[column.agg] + f"({ref})"


def describe_source(measure: str | None, column: ColumnSource | None, filters: list[Filter],
                    dax: str | None = None) -> str:
    """Human-readable source, e.g. 'measure [Total Orders]' or 'COUNTROWS(MASTER) where ...'."""
    text = (f"measure [{measure}]" if measure else f"DAX {' '.join(dax.split())}" if dax
            else value_dax(None, column).replace("'", ""))
    if filters:
        text += " where " + " and ".join(filter_dax(f).replace("'", "") for f in filters)
    return text


def _months_var(months: list[str]) -> str:
    rows = ", ".join(f"{{{int(m[:4])}, {int(m[5:])}}}" for m in months)
    return f'VAR __months = DATATABLE("Y", INTEGER, "M", INTEGER, {{{rows}}})'


def _date_filters(date_column: str | None, date_filter: str) -> list[str]:
    if date_filter == "snapshot":
        return []
    col = q_col(date_column)
    if date_filter == "up_to_month_end":
        return [f"{col} < __end"]
    return [f"{col} >= __start", f"{col} < __end"]


def kpi_query(k: KPI, months: list[str]) -> str:
    args = [value_dax(k.measure, k.column, k.dax)] + [filter_dax(f) for f in k.filters] \
        + _date_filters(k.date_column, k.date_filter)
    return "\n".join([
        "DEFINE", f"    {_months_var(months)}",
        "EVALUATE",
        "ADDCOLUMNS(",
        "    __months,",
        '    "Value",',
        "        VAR __start = DATE([Y], [M], 1)",
        "        VAR __end = EDATE(__start, 1)",
        f"        RETURN CALCULATE({', '.join(args)})",
        ")",
    ])


def detail_query(k: KPI, month: str) -> str:
    """The notice's {detail} text (kpis.yaml notice_detail) for one month, with the KPI's filters and dates."""
    return kpi_query(replace(k, measure=None, column=None, dax=k.notice_detail), [month])


def range_query(k: KPI, start: str, end: str) -> str:
    """One value for the days start..end (YYYY-MM-DD, both included): for verify.md checks of a card
    read off a report over a date range."""
    y0, m0, d0 = (int(x) for x in start.split("-"))
    y1, m1, d1 = (int(x) for x in end.split("-"))
    args = [value_dax(k.measure, k.column, k.dax)] + [filter_dax(f) for f in k.filters] \
        + _date_filters(k.date_column, k.date_filter)
    return "\n".join([
        "DEFINE",
        f"    VAR __start = DATE({y0}, {m0}, {d0})",
        f"    VAR __end = DATE({y1}, {m1}, {d1}) + 1",
        "EVALUATE",
        f'ROW("Value", CALCULATE({", ".join(args)}))',
    ])


def snapshot_too_late(end: str, today: date, grace_days: int = SNAPSHOT_GRACE_DAYS) -> bool:
    """A snapshot is today's value: it stands for the report month only when the run is within
    grace_days of the month's end (a run on 24 Dec would report December's state as November's)."""
    y, m = int(end[:4]), int(end[5:])
    first_next = date(y + (m == 12), m % 12 + 1, 1)
    return (today - first_next).days >= grace_days


def breakdown_query(b: Breakdown, months: list[str]) -> str:
    filters = [filter_dax(f) for f in b.filters] + _date_filters(b.date_column, "in_month")
    return "\n".join([
        "DEFINE", f"    {_months_var(months)}",
        "EVALUATE",
        "GENERATE(",
        "    __months,",
        "    VAR __start = DATE([Y], [M], 1)",
        "    VAR __end = EDATE(__start, 1)",
        "    RETURN FILTER(",
        "        ADDCOLUMNS(",
        f"            CALCULATETABLE(VALUES({q_col(b.by)}), {', '.join(filters)}),",
        f'            "Value", CALCULATE({", ".join([value_dax(b.measure, b.column)] + filters)})',
        "        ),",
        "        NOT ISBLANK([Value])",
        "    )",
        ")",
    ])


def segment_query(s: Segment, months: list[str]) -> str:
    """One row per month and key, with a value per fetched column (ratio columns are computed later)."""
    dates = _date_filters(s.date_column, "in_month")
    fetched = [c for c in s.columns if not c.computed]
    adds = []
    for c in fetched:
        args = [value_dax(c.measure, c.column, c.dax)] + [filter_dax(f) for f in c.filters] + dates
        adds.append(f'            "c_{c.key}", CALCULATE({", ".join(args)})')
    nonblank = " && ".join(f"ISBLANK([c_{c.key}])" for c in fetched)
    return "\n".join([
        "DEFINE", f"    {_months_var(months)}",
        "EVALUATE",
        "GENERATE(",
        "    __months,",
        "    VAR __start = DATE([Y], [M], 1)",
        "    VAR __end = EDATE(__start, 1)",
        "    RETURN FILTER(",
        "        ADDCOLUMNS(",
        f"            CALCULATETABLE(VALUES({q_col(s.by)}), {', '.join(dates)}),",
        ",\n".join(adds),
        "        ),",
        f"        NOT ({nonblank})",
        "    )",
        ")",
    ])


# ---------- running ----------
def _num(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _series(rows: list[dict], months: list[str]) -> Series:
    by_month = {f"{int(r['Y']):04d}-{int(r['M']):02d}": _num(r.get("Value")) for r in rows}
    return [by_month.get(m) for m in months]


def _warnings(values: Series, months: list[str]) -> list[str]:
    nums = [v for v in values if v is not None]
    if not nums:
        return ["no data in any month"]
    out = []
    missing = [m for m, v in zip(months[-3:], values[-3:]) if v is None]
    if missing:
        out.append(f"blank in {', '.join(missing)}")
    if len(nums) >= 3 and len(set(nums)) == 1:
        out.append("same value every month: the date filter may not reach this measure")
    return out


def blank_leading_zeros(values: Series) -> tuple[Series, int]:
    """Percentage measures often return 0 instead of blank before their data starts (POS to GMB
    conv% is 0.0% for the 18 months before the GMB table begins). Zeros before the first real
    value become None; zeros after it are kept. Returns (values, how many were blanked)."""
    out, n = list(values), 0
    for i, v in enumerate(out):
        if v is None:
            continue
        if v != 0:
            break
        out[i], n = None, n + 1
    return out, n


def _sum(series: list[Series], i: int) -> float | None:
    vals = [s[i] for s in series]
    return None if any(v is None for v in vals) else sum(vals)  # type: ignore[arg-type]


def _ratio(num: list[Series], den: list[Series], n: int) -> tuple[Series, Series, Series]:
    nums = [_sum(num, i) for i in range(n)]
    dens = [_sum(den, i) for i in range(n)]
    vals = [None if a is None or not b else a / b for a, b in zip(nums, dens)]
    return vals, nums, dens


def _kpi_record(k: KPI, d: Department | None = None) -> dict:
    names = {x.key: x.name for x in d.kpis} if d else {}
    if k.ratio:
        source = ("ratio: " + " + ".join(names.get(x, x) for x in k.ratio.numerator) + " ÷ "
                  + " + ".join(names.get(x, x) for x in k.ratio.denominator))
    elif k.unavailable:
        source = "no source yet"
    else:
        source = describe_source(k.measure, k.column, k.filters, k.dax)
    return {
        "name": k.name, "key": k.key, "page": k.page, "format": k.format, "direction": k.direction,
        "combine": k.combine, "judged": k.judged, "info_only": k.info_only, "hidden": k.hidden,
        "unavailable": k.unavailable, "confirm": k.confirm, "verified": k.verified, "note": k.note,
        "housekeeping": k.housekeeping, "source_error": k.source_error, "alternative_to": k.alternative_to,
        "checks": [dict(c) for c in k.checks], "notice": k.notice, "notice_detail": None, "fix_owner": k.fix_owner,
        **({"ratio": {"numerator": list(k.ratio.numerator), "denominator": list(k.ratio.denominator)}}
           if k.ratio else {}),
        "filters": [filter_dax(f).replace("'", "") for f in k.filters],
        "source": source, "date_column": k.date_column, "date_filter": k.date_filter,
        "date_guessed": k.date_guessed, "values": None, "error": None, "warnings": [],
        "query_sha": _query_sha(k, d) if d else None,       # matched against the hand readings
        "no_second_source": k.no_second_source, "read_at": k.read_at, "tip": k.tip,
    }


def _segment_source(s: Segment) -> str:
    parts = []
    for c in s.columns:
        if c.ratio:
            parts.append(f"{c.name} = {s.col(c.ratio[0]).name} ÷ {s.col(c.ratio[1]).name}")
        elif c.same_as:
            parts.append(f"{c.name}: {describe_source(c.measure, c.column, c.filters, c.dax)} "
                         f"(= {s.col(c.same_as[0]).name} ÷ {s.col(c.same_as[1]).name}, checked)")
        else:
            parts.append(f"{c.name}: {describe_source(c.measure, c.column, c.filters, c.dax)}")
    return "; ".join(parts) + f" by {s.by}"


def rollup(s: Segment, rows: list[dict]) -> list[dict]:
    """Keep the top `s.top` keys (by sort_by over all months; blank keys always kept) and add the rest
    up under `s.others`, month by month. Ratio columns are left for compute_ratios()."""
    if not s.top:
        return rows
    sort_col = s.col(s.sort_by)
    by = sort_col.ratio[1] if sort_col.ratio else sort_col.key
    totals: dict[Any, float] = {}
    for r in rows:
        if r["key"] is not None:
            totals[r["key"]] = totals.get(r["key"], 0) + (r["values"].get(by) or 0)
    keep = set(sorted(totals, key=lambda k: -totals[k])[:s.top])
    out, other = [], {}
    for r in rows:
        if r["key"] is None or r["key"] in keep:
            out.append(r)
            continue
        acc = other.setdefault(r["month"], {"month": r["month"], "key": s.others or "Other", "values": {}})
        for c in s.columns:
            if c.computed or c.same_as:
                continue
            v = r["values"].get(c.key)
            if v is not None:
                acc["values"][c.key] = (acc["values"].get(c.key) or 0) + v
    return out + list(other.values())


def compute_ratios(s: Segment, rows: list[dict]) -> list[dict]:
    for r in rows:
        for c in s.columns:
            if c.same_as and r["key"] == (s.others or "Other") and s.top:
                a, b = r["values"].get(c.same_as[0]), r["values"].get(c.same_as[1])
                r["values"][c.key] = None if a is None or not b else a / b
            if c.ratio:
                a, b = r["values"].get(c.ratio[0]), r["values"].get(c.ratio[1])
                r["values"][c.key] = None if a is None or not b else a / b
    return rows


def fetch_segment(client: PowerBIClient, ws: str, dataset_id: str, dataset_name: str, s: Segment,
                  months: list[str]) -> dict:
    rec = {"key": s.key, "name": s.name, "page": s.page, "by": s.by, "people": s.people,
           "same_as": {c.key: list(c.same_as) for c in s.columns if c.same_as},
           "source": _segment_source(s), "date_column": s.date_column, "date_guessed": s.date_guessed,
           "adds_up_to": [dict(x) for x in s.adds_up_to], "formats": {c.key: c.format for c in s.columns},
           "rows": None, "error": None, "warnings": []}
    _, by_col = parse_colref(s.by)
    try:
        raw = client.execute_query(ws, dataset_id, segment_query(s, months), dataset_name)
        rows = []
        for r in raw:
            key = r.get(by_col)
            key = None if key is None or (isinstance(key, str) and not key.strip()) else key
            vals = {c.key: _num(r.get(f"c_{c.key}")) for c in s.columns if not c.computed}
            rows.append({"month": f"{int(r['Y']):04d}-{int(r['M']):02d}", "key": key, "values": vals})
        # blank keys (None and "") come back as separate rows: add them up
        merged: dict[tuple, dict] = {}
        n_raw: dict[tuple, int] = {}
        for r in rows:
            mk = (r["month"], r["key"])
            m = merged.setdefault(mk, {"month": r["month"], "key": r["key"], "values": {}})
            n_raw[mk] = n_raw.get(mk, 0) + 1
            for c, v in r["values"].items():
                if v is not None:
                    m["values"][c] = (m["values"].get(c) or 0) + v
        for mk, m in merged.items():          # a rate can't be added up: recompute it from its parts
            if n_raw[mk] > 1:
                for c in s.columns:
                    if c.same_as:
                        a, b = m["values"].get(c.same_as[0]), m["values"].get(c.same_as[1])
                        m["values"][c.key] = None if a is None or not b else a / b
        rows = compute_ratios(s, rollup(s, list(merged.values())))
        for r in rows:
            if r["key"] is None:
                r["key"] = s.blank_label
        rec["rows"] = rows
        if not rows:
            rec["warnings"].append("no data in any month")
        elif not any(r["month"] == months[-1] for r in rows):
            rec["warnings"].append(f"blank in {months[-1]}")
    except PowerBIError as e:
        rec["error"] = str(e)
    except Exception as e:  # noqa: BLE001 - one segment must not stop the others
        rec["error"] = f"unexpected error: {type(e).__name__}: {e}"
    return rec


def _query_sha(k: KPI, d: Department) -> str | None:
    from .readings import query_sha
    try:
        return query_sha(k, d)
    except (KeyError, ValueError):
        return None


def fetch_department(client: PowerBIClient, ws: str, dataset_id: str, dataset_name: str,
                     d: Department, months: list[str], today: date | None = None
                     ) -> tuple[list[dict], list[dict], list[dict]]:
    today = today or date.today()
    records = {k.key: _kpi_record(k, d) for k in d.kpis}
    for k in d.kpis:
        rec = records[k.key]
        if k.unavailable or k.ratio:
            continue
        try:
            for c in k.checks:                    # our value over a live range check's dates
                if c.get("from"):
                    rows = client.execute_query(ws, dataset_id, range_query(k, c["from"], c["to"]), dataset_name)
                    rec.setdefault("range_values", {})[f"{c['from']}..{c['to']}"] = \
                        _num(rows[0].get("Value")) if rows else None
            if k.date_filter == "snapshot":
                # today's value, with no date filter: it stands for the last month only when the run
                # is close to that month's end; later it would be another month's state, so it is left out
                rec["values"] = [None] * len(months)
                if snapshot_too_late(months[-1], today):
                    rec["warnings"] = [f"today's value ({today.isoformat()}) is not {month_label(months[-1])}'s: "
                                       "left out (run within 3 days of the month's end to record it)"]
                    rec["left_out"] = True
                    continue
                rows = client.execute_query(ws, dataset_id, kpi_query(k, months[-1:]), dataset_name)
                rec["values"] = [None] * (len(months) - 1) + _series(rows, months[-1:])
                rec["warnings"] = [] if rec["values"][-1] is not None else ["no data"]
            else:
                rows = client.execute_query(ws, dataset_id, kpi_query(k, months), dataset_name)
                rec["values"] = _series(rows, months)
                blanked = 0
                if k.format == "percent":  # counts and amounts keep their zeros: they can be real
                    rec["values"], blanked = blank_leading_zeros(rec["values"])
                rec["warnings"] = _warnings(rec["values"], months)
                if blanked:
                    rec["warnings"].append(f"{blanked} leading 0% month(s) before the first real value "
                                           "treated as no data")
            if k.notice_detail and rec["values"] and rec["values"][-1]:
                rows = client.execute_query(ws, dataset_id, detail_query(k, months[-1]), dataset_name)
                rec["notice_detail"] = str(rows[0].get("Value") or "").strip() if rows else ""
        except PowerBIError as e:
            rec["error"] = str(e)
        except Exception as e:  # noqa: BLE001 - one KPI must not stop the others
            rec["error"] = f"unexpected error: {type(e).__name__}: {e}"

    for k in d.kpis:
        if not k.ratio:
            continue
        rec = records[k.key]
        parts = k.ratio.numerator + k.ratio.denominator
        failed = [records[p]["name"] for p in parts if records[p]["error"] or records[p]["values"] is None]
        if failed:
            rec["error"] = f"can't compute: {', '.join(failed)} failed"
            continue
        rec["values"], rec["numerator"], rec["denominator"] = _ratio(
            [records[p]["values"] for p in k.ratio.numerator],
            [records[p]["values"] for p in k.ratio.denominator], len(months))
        rec["warnings"] = _warnings(rec["values"], months)
        guessed = [records[p]["name"] for p in parts if records[p]["date_guessed"]]
        if guessed:
            rec["date_guessed"] = True
            rec["warnings"].append(f"uses a guessed date column via {', '.join(guessed)}")
        if any(records[p]["confirm"] for p in parts):
            rec["confirm"] = True
            rec["verified"] = False

    for k in d.kpis:                              # live checks: the card's measure with the page's filters
        if not k.unavailable:
            run_live_checks(client, ws, dataset_id, dataset_name, k, records[k.key], months)

    breakdowns = []
    for b in d.breakdowns:
        rec = {"name": b.name, "page": b.page, "by": b.by, "format": b.format, "combine": b.combine,
               "top": b.top, "source": describe_source(b.measure, b.column, b.filters),
               "date_column": b.date_column, "date_guessed": b.date_guessed, "confirm": b.confirm,
               "note": b.note, "adds_up_to": b.adds_up_to, "rows": None, "error": None, "warnings": []}
        _, by_col = parse_colref(b.by)
        try:
            rows = client.execute_query(ws, dataset_id, breakdown_query(b, months), dataset_name)
            rec["rows"] = [{"month": f"{int(r['Y']):04d}-{int(r['M']):02d}",
                            "key": r.get(by_col), "value": _num(r.get("Value"))} for r in rows]
            if not rec["rows"]:
                rec["warnings"].append("no data in any month")
            elif not any(r["month"] == months[-1] for r in rec["rows"]):
                rec["warnings"].append(f"blank in {months[-1]}")
        except PowerBIError as e:
            rec["error"] = str(e)
        except Exception as e:  # noqa: BLE001
            rec["error"] = f"unexpected error: {type(e).__name__}: {e}"
        breakdowns.append(rec)
    segments = [fetch_segment(client, ws, dataset_id, dataset_name, s, months) for s in d.segments]
    return [records[k.key] for k in d.kpis], breakdowns, segments


def run_live_checks(client: PowerBIClient, ws: str, dataset_id: str, dataset_name: str, k: KPI, rec: dict,
                    months: list[str]) -> None:
    """Query each live check (a Power BI card: its measure / column / dax with the page's filters) at run
    time: theirs = {YYYY-MM: value} for the last CHECK_MONTHS months, or {"from..to": value} for a date
    range. same_query: the card's query is exactly ours (it confirms the definition, not a second source)."""
    for c in rec.get("checks") or []:
        if not any(c.get(x) for x in ("measure", "column", "dax")):
            continue
        src = check_source(k, c)
        try:
            if c.get("from"):
                rows = client.execute_query(ws, dataset_id, range_query(src, c["from"], c["to"]), dataset_name)
                c["theirs"] = {f"{c['from']}..{c['to']}": _num(rows[0].get("Value")) if rows else None}
                c["same_query"] = not k.ratio and range_query(src, c["from"], c["to"]) == range_query(k, c["from"], c["to"])
            else:
                ms = months[-CHECK_MONTHS:]
                rows = client.execute_query(ws, dataset_id, kpi_query(src, ms), dataset_name)
                c["theirs"] = dict(zip(ms, _series(rows, ms)))
                c["same_query"] = not k.ratio and kpi_query(src, ms) == kpi_query(k, ms)
        except Exception as e:  # noqa: BLE001 - a failed check is reported, the KPI stays
            c["error"] = str(e)[:300]


def fetch(client: PowerBIClient, workspace_id: str, config: Config, end: str, n_months: int,
          today: date | None = None) -> dict:
    months = month_list(end, n_months)
    reports = client.list_reports(workspace_id)
    result: dict[str, Any] = {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "workspace_id": workspace_id, "end": end, "months": months, "departments": [],
    }
    for d in config.departments:
        dep: dict[str, Any] = {"name": d.name, "report": d.report, "owner": d.owner, "dataset_id": None,
                               "error": None, "kpis": [], "breakdowns": [], "segments": [],
                               "data_starts": d.data_starts, "note": d.note,
                               "totals": [dict(t) for t in d.totals],
                               "page_notes": [{"page": n.page, "note": n.note, "confirm": n.confirm}
                                              for n in d.page_notes]}
        result["departments"].append(dep)
        report, _ = _match(d.report, reports)
        if report is None or not report.get("datasetId"):
            dep["error"] = f"report '{d.report}' not found in the workspace (or has no dataset)"
            dep["kpis"] = [_kpi_record(k, d) | {"error": dep["error"]} for k in d.kpis]
            continue
        dep["dataset_id"] = report["datasetId"]
        dep["kpis"], dep["breakdowns"], dep["segments"] = fetch_department(
            client, workspace_id, report["datasetId"], d.report, d, months, today)
    return result


# ---------- the current month so far (shown, never judged or saved) ----------
def so_far_window(report_month: str, today: date | None = None) -> dict | None:
    """The month after the report month, day 1 to yesterday, and the same days of the report month.

    Only when the report month is the last complete month and at least one day of the current month
    has passed (None otherwise: an earlier month's report has no "so far")."""
    today = today or date.today()
    if report_month != last_full_month(today) or today.day < 2:
        return None
    days = today.day - 1
    cur = date(today.year, today.month, 1)
    py, pm = int(report_month[:4]), int(report_month[5:])
    nxt = date(py + (pm == 12), pm % 12 + 1, 1)
    prev_days = min(days, (nxt - date(py, pm, 1)).days)
    return {"month": f"{cur:%Y-%m}", "from": cur.isoformat(), "to": date(cur.year, cur.month, days).isoformat(),
            "days": days, "prev_month": report_month, "prev_from": date(py, pm, 1).isoformat(),
            "prev_to": date(py, pm, prev_days).isoformat()}


def so_far_query(k: KPI, w: dict) -> str:
    """Two values: N=1 the current month's days 1..yesterday, N=0 the same days of the month before."""
    rows = []
    for n, to in ((1, w["to"]), (0, w["prev_to"])):
        y, m, d = (int(x) for x in to.split("-"))
        rows.append(f"{{{n}, {y}, {m}, {d}}}")
    args = [value_dax(k.measure, k.column, k.dax)] + [filter_dax(f) for f in k.filters] \
        + _date_filters(k.date_column, k.date_filter)
    return "\n".join([
        "DEFINE",
        f'    VAR __days = DATATABLE("N", INTEGER, "Y", INTEGER, "M", INTEGER, "D", INTEGER, {{{", ".join(rows)}}})',
        "EVALUATE",
        "ADDCOLUMNS(",
        "    __days,",
        '    "Value",',
        "        VAR __start = DATE([Y], [M], 1)",
        "        VAR __end = DATE([Y], [M], [D]) + 1",
        f"        RETURN CALCULATE({', '.join(args)})",
        ")",
    ])


def fetch_so_far(client: PowerBIClient, ws: str, config: Config, result: dict,
                 today: date | None = None) -> dict | None:
    """{month, from, to, days, prev_month, prev_from, prev_to, values: {"dept/key": [current, same days
    before]}, errors} for every shown KPI. Aggregates only, like the monthly fetch. A snapshot (today's
    value) has no earlier value; ratios are worked out from their parts."""
    w = so_far_window(result["end"], today)
    if w is None:
        return None
    ids = {d["name"]: d.get("dataset_id") for d in result["departments"]}
    values: dict[str, list[float | None]] = {}
    errors: list[str] = []
    for d in config.departments:
        if not ids.get(d.name):
            continue
        got: dict[str, list[float | None]] = {}
        for k in d.kpis:
            if k.unavailable or k.ratio:
                continue
            try:
                if k.date_filter == "snapshot":
                    rows = client.execute_query(ws, ids[d.name], kpi_query(k, [w["month"]]), d.report)
                    got[k.key] = [_num(rows[0].get("Value")) if rows else None, None]
                else:
                    rows = client.execute_query(ws, ids[d.name], so_far_query(k, w), d.report)
                    by = {int(r.get("N", -1)): _num(r.get("Value")) for r in rows}
                    got[k.key] = [by.get(1), by.get(0)]
            except Exception as e:  # noqa: BLE001 - one number must not stop the others
                errors.append(f"{d.name} / {k.name}: {e}"[:300])
        for k in d.kpis:
            if k.ratio and all(p in got for p in k.ratio.numerator + k.ratio.denominator):
                vals, _, _ = _ratio([got[p] for p in k.ratio.numerator], [got[p] for p in k.ratio.denominator], 2)
                got[k.key] = vals
        shown = {k.key for k in d.kpis if not k.hidden}
        values.update({f"{d.name}/{key}": v for key, v in got.items() if key in shown})
    return {**w, "values": values, "errors": errors}


# ---------- output ----------
def month_label(m: str) -> str:
    return date(int(m[:4]), int(m[5:]), 1).strftime("%b %Y")


def period_label(m: str) -> str:
    """'Nov 2026' for a month, '10 May – 18 Dec 2026' for a range 'YYYY-MM-DD..YYYY-MM-DD'."""
    if ".." not in m:
        return month_label(m)
    a, b = (date.fromisoformat(x) for x in m.split(".."))
    left = f"{a.day} {a:%b}" + ("" if a.year == b.year else f" {a.year}")
    return f"{left} – {b.day} {b:%b} {b.year}"


def notices(result: dict) -> list[dict]:
    """Hidden helper KPIs with a `notice`, for the report month, when their value is above 0:
    [{dept, key, value, text}] ({n}, {month}, {detail} (notice_detail), {s} ("" for 1, else "s") and
    {it} ("it" for 1, else "them") in the text are filled in)."""
    months = result["months"]
    out = []
    for d in result["departments"]:
        for k in d["kpis"]:
            if not k.get("notice") or k.get("error") or not k.get("values"):
                continue
            v = k["values"][-1]
            if v:
                one = v == 1
                text = k["notice"].replace("{n}", fmt_value(v, k["format"])) \
                    .replace("{month}", date(int(months[-1][:4]), int(months[-1][5:]), 1).strftime("%B")) \
                    .replace("{detail}", k.get("notice_detail") or "").replace(" ()", "") \
                    .replace("{s}", "" if one else "s").replace("{it}", "it" if one else "them")
                if k.get("fix_owner"):                       # "Logistics team: add parcel ..."
                    text = f"{k['fix_owner']}: {text}"
                else:
                    text = text[:1].upper() + text[1:]
                out.append({"dept": d["name"], "key": k["key"], "value": v, "text": text})
    return out


def group_in(n: float) -> str:
    """Indian digit grouping, like the dashboard's en-IN format: 12,34,567 (rounded half up)."""
    r = int(abs(n) + 0.5)
    s = str(r)
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ("-" if n < 0 and r else "") + ",".join(parts + [tail])


def fmt_value(v: float | None, fmt: str) -> str:
    if v is None:
        return "—"
    if fmt == "percent":
        return f"{v * 100:.1f}%"
    if fmt == "currency":
        return "₹" + group_in(v)
    if fmt in ("days", "hours", "minutes"):
        return f"{v:.1f} " + {"days": "days", "hours": "hrs", "minutes": "min"}[fmt]
    return group_in(v) if float(v).is_integer() or abs(v) >= 100 else f"{v:.2f}"


def fmt_plain(v: float | None, fmt: str) -> str:
    """fmt_value for sentences: large ₹ amounts in lakh / crore (₹84.6 lakh, ₹1.24 crore)."""
    if v is not None and fmt == "currency" and abs(v) >= 1e5:
        if abs(v) >= 1e7:
            return f"₹{v / 1e7:.2f} crore"
        return f"₹{v / 1e5:.1f} lakh"
    return fmt_value(v, fmt)


def _cell(s: Any) -> str:
    return str(s if s is not None else "").replace("|", "\\|").replace("\n", " ")


def issues(k: dict) -> list[str]:
    out = []
    if k["error"]:
        out.append("**ERROR**")
    out += k["warnings"]
    if k["date_guessed"] and not any("guessed" in w for w in k["warnings"]):
        out.append("date column guessed")
    if k.get("source_error"):
        out.append(f"error in source: {k['source_error']}")
    if k["unavailable"]:
        out.append("no source yet")
    if k["confirm"]:
        out.append("to confirm" + (f": {k['note']}" if k["note"] else ""))
    return out


def to_markdown(result: dict) -> str:
    months = result["months"]
    last3 = months[-3:]
    kpis = [k | {"dept": d["name"]} for d in result["departments"] for k in d["kpis"]]
    shown = [k for k in kpis if not k["hidden"]]
    errors = [k for k in kpis if k["error"]]
    blank = [k for k in kpis if not k["error"] and not k["unavailable"]
             and any(w.startswith(("no data", "blank in")) for w in k["warnings"])]
    flat = [k for k in kpis if any(w.startswith("same value") for w in k["warnings"])]
    guessed = [k for k in kpis if k["date_guessed"]]
    names = {(k["dept"], k.get("key")): k["name"] for k in kpis}
    out = [f"# Power BI fetch — {month_label(months[-1])}", "",
           f"{len(months)} months ({month_label(months[0])} – {month_label(months[-1])}) · "
           f"generated {result['generated']}", "",
           f"{len(shown)} KPIs (+{len(kpis) - len(shown)} helpers) · {len(errors)} errors · "
           f"{len(blank)} blank/empty · {len(flat)} flat · {len(guessed)} with a guessed date column", "",
           "| Department | Page | KPI | " + " | ".join(month_label(m) for m in last3)
           + " | Source | Date column | Issues |",
           "|---|---|---|" + "---:|" * len(last3) + "---|---|---|"]
    for k in _with_alternatives_after(kpis):
        vals = (k["values"] or [None] * len(months))[-3:]
        name = k["name"] + (f" _(alternative to {names.get((k['dept'], k['alternative_to']), k['alternative_to'])})_"
                            if k.get("alternative_to")
                            else " _(helper)_" if k["hidden"] else "")
        date_col = (k["date_column"] or "—") + (" (guessed)" if k["date_guessed"] and k["date_column"] else "")
        out.append(f"| {_cell(k['dept'])} | {_cell(k['page'] or '—')} | {_cell(name)} | "
                   + " | ".join(fmt_value(v, k["format"]) for v in vals)
                   + f" | {_cell(k['source'])} | {_cell(date_col)} | {_cell('; '.join(issues(k)))} |")

    def section(title: str, items: list[dict], detail) -> None:
        out.extend(["", f"## {title} ({len(items)})", ""])
        out.extend([f"- {k['dept']} / {k['name']}: {detail(k)}" for k in items] or ["- none"])

    section("Errors", errors, lambda k: k["error"])
    section("Blank or empty", blank, lambda k: "; ".join(k["warnings"]))
    section("Same value every month", flat, lambda k: k["source"])
    section("Guessed date column", guessed,
            lambda k: k["date_column"] or "; ".join(w for w in k["warnings"] if "guessed" in w))

    out += ["", f"## Breakdowns — {month_label(months[-1])}", ""]
    for d in result["departments"]:
        for b in d["breakdowns"]:
            head = f"**{d['name']} / {b['name']}** ({b['page']}; {b['source']} by {b['by']})"
            if b["error"]:
                out += [head, "", f"- ERROR: {b['error']}", ""]
                continue
            latest = sorted((r for r in b["rows"] if r["month"] == months[-1] and r["value"] is not None),
                            key=lambda r: -r["value"])
            out += [head + (f" — {'; '.join(b['warnings'])}" if b["warnings"] else ""), ""]
            out += [f"- {_cell(r['key']) or '(blank)'}: {fmt_value(r['value'], b['format'])}"
                    for r in latest[:b["top"]]] or ["- no data this month"]
            if len(latest) > b["top"]:
                out.append(f"- … {len(latest) - b['top']} more")
            out.append("")
    for d in result["departments"]:
        for sg in d.get("segments") or []:
            head = f"**{d['name']} / {sg['name']}** ({sg['page']}; {sg['source']})"
            if sg["error"]:
                out += [head, "", f"- ERROR: {sg['error']}", ""]
                continue
            out += [head + (f" — {'; '.join(sg['warnings'])}" if sg["warnings"] else ""), ""]
            latest = [r for r in sg["rows"] if r["month"] == months[-1]]
            if sg.get("people"):
                out += [f"- {len(latest)} people this month (names not listed here)", ""]
                continue
            first = next(iter(latest[0]["values"]), None) if latest else None
            latest.sort(key=lambda r: -(r["values"].get(first) or 0))
            out += [f"- {_cell(r['key'])}: " + ", ".join(f"{c} {v:,.4g}" if v is not None else f"{c} —"
                                                         for c, v in r["values"].items())
                    for r in latest[:12]] or ["- no data this month"]
            out.append("")
    notes = [(d["name"], n) for d in result["departments"] for n in d["page_notes"]]
    if notes:
        out += ["## Pages without a KPI", ""]
        out += [f"- {dn} / {n['page']}: {n['note']}" + (" (to confirm)" if n["confirm"] else "") for dn, n in notes]
    return "\n".join(out).rstrip() + "\n"


def _with_alternatives_after(kpis: list[dict]) -> list[dict]:
    """Same order, but each 'alternative_to' KPI right after the KPI it is an alternative to."""
    alts = [k for k in kpis if k.get("alternative_to")]
    out = []
    for k in kpis:
        if k.get("alternative_to"):
            continue
        out.append(k)
        out += [a for a in alts if a["alternative_to"] == k.get("key") and a["dept"] == k["dept"]]
    return out


def _date_hint(k: dict, month: str) -> str:
    if k.get("date_filter") == "snapshot":
        return "current snapshot, all dates" + ("; " + "; ".join(k["filters"]) if k.get("filters") else "")
    if not k.get("date_column"):
        return ""
    when = f"up to the end of {month}" if k.get("date_filter") == "up_to_month_end" else f"= {month}"
    hint = f"{k['date_column']} {when}"
    if k.get("filters"):
        hint += "; " + "; ".join(k["filters"])
    return hint + (" (date column guessed)" if k.get("date_guessed") else "")


def to_verify_markdown(result: dict, per_page: int = 2) -> str:
    """Checklist for the end month: a headline KPI or two per page, with an empty Power BI column."""
    months = result["months"]
    month = month_label(months[-1])
    cons = consistency_checks(result)
    fails = [c for c in cons if c["ok"] is False and c["month"] == months[-1]]
    out = [f"# Check against Power BI — {month}", ""]
    if fails:
        out += [f"> **⚠ {len(fails)} consistency check{'s' if len(fails) > 1 else ''} FAIL{'' if len(fails) > 1 else 'S'} "
                f"for {month}** (numbers that must add up don't): see \"Consistency checks\" below.", ""]
        out += [f"> - {_cell(c['dept'])}: {_cell(c['label'])}: {_cell(c['result'])}" for c in fails] + [""]
    out += [f"For each row, open the report page in Power BI, set the date filter to **{month}** "
           "(as in the last column) and write down the value Power BI shows. ☑ = already verified.", "",
           "| ✓ | Report | Page | KPI | Our value | Power BI value | How we filter |",
           "|---|---|---|---|---:|---:|---|"]
    for d in result["departments"]:
        kpis = [k | {"dept": d["name"]} for k in d["kpis"]]
        by_page: dict[str, list[dict]] = {}
        for k in kpis:
            if k["page"] and not k["hidden"] and not k["unavailable"]:
                by_page.setdefault(k["page"], []).append(k)
        alts = {k["alternative_to"]: k for k in kpis if k.get("alternative_to")}
        pages = list(by_page) + [b["page"] for b in d["breakdowns"] if b["page"] not in by_page]
        for page in dict.fromkeys(pages):
            rows = []
            for k in by_page.get(page, [])[:per_page]:
                rows.append(k)
                if k.get("key") in alts:
                    rows.append(alts[k["key"]] | {"page": page})
            for k in rows:
                v = None if k["error"] or not k["values"] else k["values"][-1]
                ours = "error" if k["error"] else fmt_value(v, k["format"]) if v is not None else "no data"
                label = k["name"] + (" (alternative)" if k.get("alternative_to") else "")
                out.append(f"| {'☑' if k.get('verified') else '☐'} | {_cell(d['report'])} | {_cell(page)} | {_cell(label)} | {ours} |  | "
                           f"{_cell(_date_hint(k, month))} |")
            if page not in by_page:
                for b in [b for b in d["breakdowns"] if b["page"] == page][:1]:
                    latest = sorted((r for r in (b["rows"] or []) if r["month"] == months[-1]
                                     and r["value"] is not None), key=lambda r: -r["value"])[:per_page]
                    for r in latest:
                        out.append(f"| ☐ | {_cell(d['report'])} | {_cell(page)} | {_cell(b['name'])}: "
                                   f"{_cell(r['key'])} | {fmt_value(r['value'], b['format'])} |  | "
                                   f"{_cell(_date_hint({'date_column': b['date_column'], 'date_guessed': b['date_guessed']}, month))} |")
                    if not latest:
                        out.append(f"| ☐ | {_cell(d['report'])} | {_cell(page)} | {_cell(b['name'])} | "
                                   f"{'error' if b['error'] else 'no data'} |  |  |")
    out += consistency_markdown(cons, months)
    checks = cross_checks(result)
    out += ["", "## Cross-checks with Power BI (queried live this run)", "",
            "Each check queries the report's own card or table (its measure with the page's filters) at run time. "
            "A gap of ±1 (counts) or ±0.5%, whichever is larger, is allowed for data that changed between queries. "
            "**technical check** = the card is the same query as ours (same measure and filters): it shows the query runs "
            "the same way, but it does not confirm the number, so it never earns ✓. **independent** = a different "
            "measure; when it agrees the number shows ✓ Matches Power BI.", ""]
    if checks:
        out += ["| Report | Page | Ours | Their figure | Kind | Month | Our value | Their value | Result |",
                "|---|---|---|---|---|---|---:|---:|---|"]
        for c in checks:
            out.append(f"| {_cell(c['report'])} | {_cell(c['page'])} | {_cell(c['kpi'])} | {_cell(c['label'])} | "
                       f"{c.get('kind') or 'technical check'} | {period_label(c['month'])} | {c['ours_text']} | "
                       f"{c['theirs_text']} | {c['result']} |")
        out += [""] + list(dict.fromkeys(f"- {_cell(c['kpi'])} / {_cell(c['label'])}: {c['note']}"
                                         for c in checks if c.get("note")))
    else:
        out.append("- none configured (kpis.yaml `check:`)")
    out += hand_readings_markdown(result)
    status = check_status(result)
    n_ok, n_all = checked_summary(status)
    out += ["", f"## Matches Power BI — {month}", "",
            f"**{n_ok} of {n_all} numbers match Power BI** (✓ = confirmed independently: a saved hand reading "
            "of the same query, a different measure that agrees, or a ratio of two ✓ numbers; ⚠ = not confirmed yet, "
            "with why)", "",
            "| Report | KPI | | Why |", "|---|---|---|---|"]
    names0 = {(d["name"], k.get("key") or k["name"]): (d["report"], k["name"]) for d in result["departments"] for k in d["kpis"]}
    rech = [(names0[key], st["recheck"]) for key, st in status.items() if st.get("recheck")]
    if rech:
        out[-2:-2] = ["### ⚠ Needs re-check", ""] + [f"- {_cell(rep)} / {_cell(name)}: {_cell(t)}"
                                                    for (rep, name), t in rech] + [""]
    names = {(d["name"], k.get("key") or k["name"]): (d["report"], k["name"]) for d in result["departments"] for k in d["kpis"]}
    for key, st in status.items():
        rep, name = names[key]
        mark = "✓ Matches Power BI" if st["checked"] else "⚠ Needs re-check" if st.get("recheck") else "⚠ Not confirmed"
        out.append(f"| {_cell(rep)} | {_cell(name)} | {mark} | "
                   f"{_cell(st['basis'] or st['why'])} |")
    out += second_source_markdown(result, status, checks)
    gone = [(d["report"], k["name"], k.get("note") or "") for d in result["departments"] for k in d["kpis"]
            if k.get("hidden") and k.get("unavailable")]
    if gone:
        out += ["", "## Hidden until confirmed", ""] + [f"- {_cell(r)} / {_cell(n)}: {_cell(why)}" for r, n, why in gone]
    ns = notices(result)
    if ns:
        out += ["", "## Notes", ""] + [f"- {_cell(n['dept'])}: {_cell(n['text'])}" for n in ns]
    sc = segment_checks(result)
    if sc:
        out += ["", "## Power BI rate measures vs our own calculation", "",
                "| Report | Segment | Column | Month | Rows | Result |", "|---|---|---|---|---:|---|"]
        out += [f"| {_cell(c['report'])} | {_cell(c['segment'])} | {_cell(c['column'])} | {month_label(c['month'])} | "
                f"{c['rows']} | {c['result']} |" for c in sc]
    return "\n".join(out) + "\n"


def consistency_markdown(cons: list[dict], months: list[str]) -> list[str]:
    """verify.md: every consistency check, for the last CHECK_MONTHS months (newest first)."""
    ms = months[-CHECK_MONTHS:][::-1]
    out = ["", "## Consistency checks (numbers that must add up)", "",
           "Run every month on this fetch: totals = their parts, table rows = the month's total, every ratio = its "
           "parts recomputed, every percentage between 0% and 100%. A number that adds up exactly with numbers that "
           "match Power BI shows ✓ (\"confirmed by totals\"). **FAILS** = something in it is wrong.", ""]
    if not cons:
        return out + ["- none configured (kpis.yaml `totals:` / `adds_up_to:`)"]
    out += ["| Report | Check | " + " | ".join(month_label(m) for m in ms) + " |",
            "|---|---|" + "---|" * len(ms)]
    seen: dict[tuple, dict] = {}
    for c in cons:
        seen.setdefault((c["report"], c["kind"] if c["kind"] in ("ratio", "range") else c["label"]), {})[c["month"]] = c
    for (rep, _), by_m in seen.items():
        label = next(iter(by_m.values()))["label"]
        cells = []
        for m in ms:
            c = by_m.get(m)
            cells.append("" if not c else f"**{_cell(c['result'])}**" if c["ok"] is False else _cell(c["result"]))
        out.append(f"| {_cell(rep)} | {_cell(label)} | " + " | ".join(cells) + " |")
    notes = list(dict.fromkeys(f"- {_cell(c['label'])}: {_cell(c['note'])}" for c in cons if c.get("note")))
    return out + ([""] + notes if notes else [])


def second_source_markdown(result: dict, status: dict, checks: list[dict]) -> list[str]:
    """verify.md: for every number not confirmed by a hand reading, its second source in Power BI:
    agrees / disagrees (both values) / none (and what was searched)."""
    month = result["months"][-1]
    out = ["", f"## Second source for every number — {month_label(month)}", "",
           "Another way to get the same figure from the same Power BI dataset (a different measure, or a count / sum "
           "on the raw table with the page's filters), compared this run. Numbers with a saved hand reading are left out.", "",
           "| Report | KPI | Second source | Result |", "|---|---|---|---|"]
    for d in result["departments"]:
        for k in d["kpis"]:
            key = k.get("key") or k["name"]
            st = status.get((d["name"], key))
            if not st or (st["basis"] or "").startswith("hand reading"):
                continue
            mine = [c for c in checks if c["dept"] == d["name"] and c["kpi"] == k["name"] and c["month"] == month
                    and (c.get("independent") or c["result"].startswith("info"))]
            if mine:
                for c in mine:
                    res = c["result"]
                    word = ("agrees" if _good(res) else "**disagrees**" if res.startswith("MISMATCH") else
                            "shown for information" if res.startswith("info") else res)
                    out.append(f"| {_cell(d['report'])} | {_cell(k['name'])} | {_cell(c['label'])} | {word}: ours "
                               f"{c['ours_text']}, second source {c['theirs_text']} |")
            elif k.get("ratio"):
                out.append(f"| {_cell(d['report'])} | {_cell(k['name'])} | its parts | "
                           f"{_cell(st['basis'] or st['why'])} |")
            elif (st["basis"] or "").startswith("confirmed by totals"):
                out.append(f"| {_cell(d['report'])} | {_cell(k['name'])} | totals | {_cell(st['basis'])} |")
            elif k.get("unavailable"):
                out.append(f"| {_cell(d['report'])} | {_cell(k['name'])} | – | no data source yet |")
            elif k.get("error") or not k.get("values") or k["values"][-1] is None:
                out.append(f"| {_cell(d['report'])} | {_cell(k['name'])} | – | no {month_label(month)} data: nothing to compare |")
            else:
                out.append(f"| {_cell(d['report'])} | {_cell(k['name'])} | none | "
                           f"{_cell(k.get('no_second_source') or 'not searched yet')} |")
    return out


def read_on_label(read_on: str | None) -> str:
    """'2026-12-28' -> '28 Dec 2026', '2026-12' -> 'Dec 2026'."""
    if not read_on:
        return "an earlier day"
    try:
        if len(read_on) == 7:
            return month_label(read_on)
        d = date.fromisoformat(read_on)
        return f"{d.day} {d:%b %Y}"
    except ValueError:
        return read_on


def reading_now(r: dict, k: dict, months: list[str]) -> float | None:
    """Today's value of the number for the reading's period (a month or a 'start..end' range), if fetched."""
    if ".." in r["period"]:
        return (k.get("range_values") or {}).get(r["period"])
    vals = k.get("values") or []
    i = months.index(r["period"]) if r["period"] in months else None
    return vals[i] if i is not None and i < len(vals) else None


READING_PCT = 5              # a hand reading keeps ✓ while today's value is within 5% of it
READING_POINTS = 0.05        # a percentage: within 5 points
READING_SMALL = 20           # a count under 20: within ±1


def reading_gap(read: float, fmt: str, tol_pct: float = 0) -> float:
    """How far today's value may be from a hand reading and keep ✓: 5 points for a percentage, ±1 for a
    count under 20, else 5% (or the reading's own tolerance_pct, if larger)."""
    if fmt == "percent":
        return max(READING_POINTS, abs(read) * tol_pct / 100)
    if fmt == "number" and abs(read) < READING_SMALL:
        return 1.0
    return abs(read) * max(READING_PCT, tol_pct) / 100


def reading_state(r: dict, k: dict, months: list[str]) -> tuple[str, float | None]:
    """('agrees' | 'differs' | 'unknown', today's value): a reading counts only while today's value for its
    period is within reading_gap of it."""
    now = reading_now(r, k, months)
    if now is None:
        return "unknown", None
    ok = abs(now - r["value"]) <= reading_gap(r["value"], k["format"], r.get("tolerance_pct") or 0) + 1e-9
    return ("agrees" if ok else "differs"), now


def reading_vs_text(r: dict, k: dict, now: float | None) -> str:
    """verify.md: today's value against the reading, with the allowed gap."""
    if now is None:
        return "not fetched this run"
    gap = reading_gap(r["value"], k["format"], r.get("tolerance_pct") or 0)
    lim = (f"{gap * 100:g} points" if k["format"] == "percent" else "±1" if gap == 1.0 and k["format"] == "number"
           else f"{max(READING_PCT, r.get('tolerance_pct') or 0):g}%")
    diff = now - r["value"]
    d_txt = f"{diff * 100:+.2f} points" if k["format"] == "percent" else f"{diff:+,.4g}"
    if abs(diff) <= gap + 1e-9:
        return "match" if abs(diff) < 1e-9 else f"within {lim} (now − read = {d_txt})"
    return f"**⚠ Needs re-check** (now − read = {d_txt}; over {lim})"


def stale_text(r: dict, k: dict, report_month: str) -> str:
    """The query changed since the reading."""
    per = "" if r["period"] == report_month else f" for {period_label(r['period'])}"
    return (f"Needs re-check: Power BI showed {fmt_value(r['value'], k['format'])}{per} when read on "
            f"{read_on_label(r.get('read_on'))}, but how we count this number has changed since")


def recheck_text(r: dict, k: dict, now: float, report_month: str) -> str:
    """'Needs re-check: Power BI showed 8.1% when read on Dec 2026, now 6.9%' (the period named when it is
    not the report month)."""
    per = "" if r["period"] == report_month else f" for {period_label(r['period'])}"
    return (f"Needs re-check: Power BI showed {fmt_value(r['value'], k['format'])}{per} when read on "
            f"{read_on_label(r.get('read_on'))}, now {fmt_value(now, k['format'])}")


def hand_readings_markdown(result: dict, readings: list[dict] | None = None) -> list[str]:
    """verify.md: every saved hand reading, whether its query is still ours, and our value now."""
    from .readings import load_readings
    if readings is None:
        readings = result["readings"] if "readings" in result else load_readings()
    recs = {(d["name"], k.get("key")): (d, k) for d in result["departments"] for k in d["kpis"]}
    rows = []
    for r in readings:
        hit = recs.get((r.get("dept"), r.get("kpi")))
        if not hit:
            continue
        d, k = hit
        same = bool(k.get("query_sha")) and r.get("query_sha") == k.get("query_sha")
        now = reading_now(r, k, result["months"])
        vs = reading_vs_text(r, k, now)
        rows.append(f"| {_cell(d['report'])} | {_cell(k['name'])} | {period_label(r['period'])} | "
                    f"{fmt_value(r['value'], k['format'])} | {_cell(r.get('source') or '')} | {r.get('read_on') or ''} | "
                    f"{'same' if same else '**changed: read it again**'} | "
                    f"{fmt_value(now, k['format']) if now is not None else '—'} | {vs} |")
    if not rows:
        return []
    return ["", "## Hand readings (independent confirmation)", "",
            "Numbers a person read off the report, saved with `python -m koc_review checks add`. A reading gives ✓ while "
            "the number's query is the same as when it was read and today's value for that period (\"Now\") is within "
            "5% of it (5 points for a percentage, ±1 for a count under 20). Outside that, or when the query changed, "
            "the number shows ⚠ Needs re-check: read it again.", "",
            "| Report | Number | Period | Read | Where | Read on | Query | Now | Now vs read |",
            "|---|---|---|---:|---|---|---|---:|---|"] + rows


def segment_checks(result: dict, config_segments: dict | None = None) -> list[dict]:
    """Segment columns with same_as (a Power BI rate measure that should equal num ÷ den): per month,
    how many rows agree within 0.05 percentage points. People segments never list names."""
    months = result["months"]
    out = []
    for d in result["departments"]:
        for sg in d.get("segments") or []:
            for col, (num, den) in (sg.get("same_as") or {}).items():
                for m in months[-3:]:
                    rows = [r for r in sg.get("rows") or [] if r["month"] == m and r["values"].get(col) is not None
                            and r["values"].get(den)]
                    if not rows:
                        continue
                    bad = [r for r in rows if abs(r["values"][col] - (r["values"].get(num) or 0) / r["values"][den]) > 0.0005]
                    worst = max((abs(r["values"][col] - (r["values"].get(num) or 0) / r["values"][den]) for r in rows),
                                default=0)
                    who = "" if sg.get("people") or not bad else " (" + ", ".join(str(r["key"]) for r in bad[:5]) + ")"
                    out.append({"dept": d["name"], "report": d["report"], "segment": sg["name"], "column": col,
                                "month": m, "rows": len(rows), "mismatches": len(bad),
                                "result": "match" if not bad else
                                f"MISMATCH in {len(bad)} of {len(rows)} rows, up to {worst * 100:.1f} points{who}"})
    return out


# ---------- consistency checks: numbers that must add up, run every month ----------
def _eps(total: float) -> float:
    """Sums from the same fetch must agree up to rounding."""
    return max(0.01, abs(total) * 1e-6) if abs(total) > 2 else 1e-4


def _month_values(d: dict, months: list[str]) -> dict[str, dict[str, float | None]]:
    """{KPI key: {month: value}} for the department's KPIs (hidden helpers too)."""
    out = {}
    for k in d["kpis"]:
        vals = k.get("values") if not k.get("error") else None
        out[k.get("key") or k["name"]] = {m: (vals[i] if vals and i < len(vals) else None) for i, m in enumerate(months)}
    return out


def consistency_checks(result: dict) -> list[dict]:
    """Numbers that must agree with each other, for the last CHECK_MONTHS months (a failure is shown loudly
    in verify.md and the run log):
      totals     kpis.yaml `totals`: a total = its parts added up (`allow`: parts that may make up a gap)
      rows       a segment column / breakdown's rows add up to a KPI (`adds_up_to`)
      ratio      every ratio KPI = its numerator ÷ denominator, recomputed from the parts
      range      every percentage (KPIs and segment rates) is between 0% and 100%
    Each row: {dept, report, kind, label, month, ok, result, terms (totals: the KPI keys that add up exactly,
    for "confirmed by totals"), note}. People segments never list names."""
    months = result["months"]
    ms = months[-CHECK_MONTHS:]
    out = []
    for d in result["departments"]:
        vals = _month_values(d, months)
        by_key = {k.get("key") or k["name"]: k for k in d["kpis"]}
        name = lambda key: by_key[key]["name"] if key in by_key else key   # noqa: E731

        def row(kind: str, label: str, m: str, ok: bool | None, res: str, terms=None, note: str = "") -> None:
            out.append({"dept": d["name"], "report": d["report"], "kind": kind, "label": label, "month": m,
                        "ok": ok, "result": res, "terms": terms or [], "note": note})
        for t in d.get("totals") or []:
            fmt = by_key[t["parts"][0]]["format"] if t["parts"][0] in by_key else "number"
            for m in ms:
                tv = t["total"] if not isinstance(t["total"], str) else vals.get(t["total"], {}).get(m)
                pv = [vals.get(p, {}).get(m) for p in t["parts"]]
                av = [vals.get(p, {}).get(m) for p in t["allow"]]
                if tv is None or any(v is None for v in pv) or any(v is None for v in av):
                    row("totals", t["label"], m, None, "no value", note=t["note"])
                    continue
                total_text = fmt_value(tv, fmt) if isinstance(t["total"], str) else fmt_value(tv, "percent" if tv == 1 else fmt)
                parts_sum, extra = sum(pv), sum(av)
                eps = _eps(tv)
                gap = tv - parts_sum
                shown = " + ".join(fmt_value(v, fmt) for v in pv)
                if abs(gap) <= eps:
                    row("totals", t["label"], m, True, f"adds up: {total_text} = {shown}",
                        ([t["total"]] if isinstance(t["total"], str) else []) + t["parts"], t["note"])
                elif t["allow"] and -eps <= gap <= extra + eps:
                    exact = abs(gap - extra) <= eps
                    allow_text = " + ".join(f"{fmt_value(v, fmt)} {name(a).lower()}" for a, v in zip(t["allow"], av))
                    row("totals", t["label"], m, True,
                        f"adds up: {total_text} = {shown}" + (f" + {allow_text}" if exact else
                                                               f" (gap {fmt_value(gap, fmt)}, within {allow_text})"),
                        (([t["total"]] if isinstance(t["total"], str) else []) + t["parts"] + t["allow"]) if exact else [],
                        t["note"])
                else:
                    row("totals", t["label"], m, False,
                        f"FAILS: {total_text} but the parts add up to {fmt_value(parts_sum, fmt)} "
                        f"(gap {fmt_value(gap, fmt)})", note=t["note"])
        for sg in d.get("segments") or []:
            for x in sg.get("adds_up_to") or []:
                k = by_key.get(x["kpi"])
                label = f"{sg['name']}: the rows' {x['column'].replace('_', ' ')} {'add up to' if x['rule'] == 'equal' else 'are at most'} {name(x['kpi']).lower()}"
                for m in ms:
                    rows = [r for r in sg.get("rows") or [] if r["month"] == m]
                    tv = vals.get(x["kpi"], {}).get(m)
                    if sg.get("error") or not rows or tv is None:
                        row("rows", label, m, None, "no value")
                        continue
                    total = sum(r["values"].get(x["column"]) or 0 for r in rows)
                    fmt = k["format"] if k else "number"
                    ok = abs(total - tv) <= _eps(tv) if x["rule"] == "equal" else total <= tv + _eps(tv)
                    row("rows", label, m, ok,
                        (f"adds up: {len(rows)} rows = {fmt_value(total, fmt)}" if ok and x["rule"] == "equal" else
                         f"ok: {len(rows)} rows = {fmt_value(total, fmt)} ≤ {fmt_value(tv, fmt)}" if ok else
                         f"FAILS: {len(rows)} rows add up to {fmt_value(total, fmt)}, the total is {fmt_value(tv, fmt)}"))
        for b in d.get("breakdowns") or []:
            if not b.get("adds_up_to"):
                continue
            label = f"{b['name']}: the rows add up to {name(b['adds_up_to']).lower()}"
            for m in ms:
                rows = [r for r in b.get("rows") or [] if r["month"] == m]
                tv = vals.get(b["adds_up_to"], {}).get(m)
                if b.get("error") or not rows or tv is None:
                    row("rows", label, m, None, "no value")
                    continue
                total = sum(r["value"] or 0 for r in rows)
                ok = abs(total - tv) <= _eps(tv)
                row("rows", label, m, ok, f"adds up: {len(rows)} rows = {fmt_value(total, 'number')}" if ok else
                    f"FAILS: {len(rows)} rows add up to {fmt_value(total, 'number')}, the total is {fmt_value(tv, 'number')}")
        for m in ms:
            # every ratio = its parts recomputed
            ratios = [k for k in d["kpis"] if k.get("ratio") and not k.get("unavailable")]
            bad, n = [], 0
            for k in ratios:
                v = vals[k["key"]].get(m)
                num = [vals.get(p, {}).get(m) for p in k["ratio"]["numerator"]]
                den = [vals.get(p, {}).get(m) for p in k["ratio"]["denominator"]]
                if v is None or any(x is None for x in num + den) or not sum(den):
                    continue
                n += 1
                again = sum(num) / sum(den)
                if abs(v - again) > max(1e-9, abs(again) * 1e-6):
                    bad.append(f"{k['name']} {fmt_value(v, k['format'])} but {fmt_value(again, k['format'])} from its parts")
            if n:
                row("ratio", f"{n} ratio{'s' if n > 1 else ''} = numerator ÷ denominator", m, not bad,
                    "all equal their parts recomputed" if not bad else "FAILS: " + "; ".join(bad))
            # every percentage between 0% and 100%
            pct, out_of = 0, []
            for k in d["kpis"]:
                v = vals[k.get("key") or k["name"]].get(m)
                if k.get("format") == "percent" and v is not None:
                    pct += 1
                    if not -1e-9 <= v <= 1 + 1e-9:
                        out_of.append(f"{k['name']} {fmt_value(v, 'percent')}")
            for sg in d.get("segments") or []:
                fmts = {c: f for c, f in (sg.get("formats") or {}).items()}
                pcols = set(sg.get("same_as") or {}) | {c for c, f in fmts.items() if f == "percent"}
                for r in sg.get("rows") or []:
                    if r["month"] != m:
                        continue
                    for c in pcols:
                        v = r["values"].get(c)
                        if v is not None:
                            pct += 1
                            if not -1e-9 <= v <= 1 + 1e-9:
                                who = "a person" if sg.get("people") else str(r["key"])
                                out_of.append(f"{sg['name']} {c.replace('_', ' ')} for {who} {fmt_value(v, 'percent')}")
            if pct:
                row("range", f"{pct} percentage{'s' if pct > 1 else ''} between 0% and 100%", m, not out_of,
                    "all between 0% and 100%" if not out_of else "FAILS: " + "; ".join(out_of[:6])
                    + (f" and {len(out_of) - 6} more" if len(out_of) > 6 else ""))
    return out


def _good(res: str) -> bool:
    """A cross-check result that counts as checked: equal, or within the check's tolerance."""
    return res.startswith("match") or (res.startswith("info (") and "within" in res)


def check_status(result: dict, readings: list[dict] | None = None) -> dict[tuple[str, str], dict]:
    """(department, KPI key) -> {checked, basis, why} for every shown KPI, for the report month.

    ✓ Matches Power BI: only when the number is confirmed independently:
      - a hand reading in the readings file (a person saw the value on the report) whose query
        fingerprint is the number's current query, or
      - a live check with a different measure that agrees this run (e.g. Not Converted count), or
      - a ratio whose parts are both ✓.
    A live check that is the same query as ours is a technical check: it runs, but earns no ✓.
    ⚠ anything else, with why. A disagreeing independent check this run, To confirm, or no value
    always means ⚠."""
    from .readings import load_readings
    if readings is None:                          # a result may carry its own (tests); else the readings file
        readings = result["readings"] if "readings" in result else load_readings()
    month = result["months"][-1]
    checks = [c for c in cross_checks(result) if c["month"] == month]
    consistency = [c for c in consistency_checks(result) if c["month"] == month]
    out = {}
    for d in result["departments"]:
        raw: dict[str, dict] = {}                 # every KPI, hidden ratio parts too
        for k in d["kpis"]:
            key = k.get("key") or k["name"]
            mine = [c for c in checks if c["dept"] == d["name"] and c["kpi"] == k["name"]]
            indep = [c for c in mine if c.get("independent")]
            good = [c for c in indep if _good(c["result"])]
            bad = [c for c in indep if c["result"].startswith("MISMATCH")]
            tech = [c for c in mine if c.get("kind") == "technical check"]
            mine_r = [r for r in readings if r.get("kpi") == key and r.get("dept", d["name"]) == d["name"]]
            same_q = [r for r in mine_r if k.get("query_sha") and r.get("query_sha") == k["query_sha"]]
            latest: dict[str, dict] = {}          # the newest reading of each period decides
            for r in mine_r:
                if r["period"] not in latest or (r.get("read_on") or "") >= (latest[r["period"]].get("read_on") or ""):
                    latest[r["period"]] = r
            fresh, recheck, shown = [], None, None
            for r in latest.values():
                if r not in same_q:
                    text = stale_text(r, k, month)
                else:
                    state, now = reading_state(r, k, result["months"])
                    if state == "agrees":
                        fresh.append(r)
                    text = recheck_text(r, k, now, month) if state == "differs" else None
                if text and (recheck is None or r["period"] == month):
                    recheck = text
                if r["period"] == month or shown is None:
                    shown = r                         # the reading "How is this counted?" names
            v = None if k.get("error") or not k.get("values") else k["values"][-1]
            ok = v is not None and not k.get("confirm") and not k.get("unavailable") and not bad and not recheck
            raw[key] = {"k": k, "v": v, "good": good, "bad": bad, "tech": tech, "fresh": fresh, "recheck": recheck,
                        "reading": shown and {"value": fmt_value(shown["value"], k["format"]),
                                              "on": read_on_label(shown.get("read_on")),
                                              "period": period_label(shown["period"])},
                        "stale": [r for r in mine_r if r not in same_q], "ok": ok,
                        "checked": ok and bool(fresh or good)}
        by_key = {key: x["k"] for key, x in raw.items()}
        for key, x in raw.items():
            if not x["checked"]:
                continue
            k = x["k"]
            if x["fresh"]:
                r = next((r for r in x["fresh"] if r["period"] == month), x["fresh"][-1])
                x["basis"] = (f"hand reading on the Power BI report ({r.get('source') or 'report'}, read "
                              f"{r.get('read_on') or 'earlier'}): {fmt_value(r['value'], k['format'])} for {period_label(r['period'])}")
            else:
                g = x["good"][0]
                x["basis"] = f"a second Power BI source agrees: \"{g['label']}\" ({g['theirs_text']})"
        # then, until nothing changes: a ratio of two confirmed numbers, and "confirmed by totals" (a
        # consistency check that adds up exactly, where every other number in it is confirmed)
        sums = [c for c in consistency if c["dept"] == d["name"] and c["kind"] == "totals" and c["ok"] and c["terms"]]
        changed = True
        while changed:
            changed = False
            for key, x in raw.items():
                if x["checked"] or not x["ok"]:
                    continue
                k = x["k"]
                parts = (k.get("ratio") or {}).get("numerator", []) + (k.get("ratio") or {}).get("denominator", [])
                if parts and all(raw.get(p, {}).get("checked") for p in parts):
                    x["checked"], changed = True, True
                    x["basis"] = "worked out from " + " and ".join(by_key[p]["name"] for p in parts) + ", both match Power BI"
                    continue
                for c in sums:
                    others = [t for t in c["terms"] if t != key]
                    if key in c["terms"] and others and all(raw.get(t, {}).get("checked") for t in others):
                        x["checked"], changed = True, True
                        x["basis"] = (f"confirmed by totals: {c['label']} adds up ({c['result'].removeprefix('adds up: ')}), "
                                      "and " + ", ".join(by_key[t]["name"] for t in others) + " match Power BI")
                        break
        for key, x in raw.items():
            k = x["k"]
            if k.get("hidden"):
                continue
            basis = why = None
            recheck = x["recheck"] or next((f"Needs re-check: it is worked out from {by_key[p]['name']}, and "
                                            + raw[p]["recheck"].removeprefix("Needs re-check: ")
                                            for p in (k.get("ratio") or {}).get("numerator", [])
                                            + (k.get("ratio") or {}).get("denominator", [])
                                            if raw.get(p, {}).get("recheck")), None)
            parts = (k.get("ratio") or {}).get("numerator", []) + (k.get("ratio") or {}).get("denominator", [])
            if x["checked"]:
                basis = x["basis"]
            else:
                unchecked = [by_key[p]["name"] for p in parts if p in raw and not raw[p]["checked"]]
                fails = [c for c in consistency if c["dept"] == d["name"] and c["ok"] is False
                         and key in _terms_of(c, d)]
                why = recheck or _why_not_checked(k, x["v"], x["bad"], month, unchecked, x, fails)
            out[(d["name"], key)] = {"checked": x["checked"], "basis": basis, "why": why, "recheck": recheck,
                                     "reading": x.get("reading")}
    return out


def _terms_of(c: dict, d: dict) -> list[str]:
    """The KPI keys a failing totals check is about."""
    t = next((t for t in d.get("totals") or [] if t["label"] == c["label"]), None)
    if c["kind"] != "totals" or not t:
        return []
    return ([t["total"]] if isinstance(t["total"], str) else []) + t["parts"] + t["allow"]


def _why_not_checked(k: dict, v: float | None, bad: list[dict], month: str, unchecked: list[str] | None = None,
                     x: dict | None = None, fails: list[dict] | None = None) -> str:
    x = x or {}
    src = k.get("source") or ""
    if k.get("unavailable"):
        return "no data source yet"
    if k.get("error"):
        return "could not be read from Power BI this run"
    if k.get("confirm"):
        return "to confirm: a new calculation nobody has compared with Power BI yet" + \
            (f" ({k['note']})" if k.get("note") else "")
    if v is None:
        return f"no {month_label(month)} value to compare"
    if bad:
        return f"differs from a second Power BI source, \"{bad[0]['label']}\" ({bad[0]['theirs_text']})"
    if fails:
        return f"a consistency check fails: {fails[0]['label']} ({fails[0]['result'].removeprefix('FAILS: ')})"
    if x.get("stale"):
        r = x["stale"][-1]
        return (f"the query changed since the hand reading of {r.get('read_on') or 'earlier'}: read it again "
                f"(python -m koc_review checks add --kpi {k.get('key')} ...)")
    if k.get("date_filter") == "snapshot":
        return "today's value: Power BI has no card for the month's end"
    if "__end" in " ".join(k.get("filters") or []) or "__end" in src:
        return "counts the status at the month's end; Power BI's cards show today's status"
    if x.get("tech") and not (src.startswith("ratio:") or k.get("ratio")):
        return ("only a technical check: the Power BI card is the same query as ours, so nobody has "
                "confirmed the number itself yet")
    if k.get("verified") and not (src.startswith("ratio:") or k.get("ratio")):
        return "compared by hand earlier, but that reading was not saved"
    if src.startswith("ratio:") or k.get("ratio"):
        if unchecked:
            return f"worked out from {' and '.join(unchecked)}, which {'is' if len(unchecked) == 1 else 'are'} not checked"
        return "calculated from two numbers; Power BI has no card showing it"
    if k.get("no_second_source"):
        return f"no second source in Power BI: {k['no_second_source']}"
    if k.get("combine") == "average" or "AVERAGE(" in src:
        return "a calculated average; Power BI has no card showing it"
    return "no independent Power BI figure compared with it yet"


def checked_summary(status: dict) -> tuple[int, int]:
    """(confirmed, shown) - "32 of 45 numbers match Power BI"."""
    return sum(1 for s in status.values() if s["checked"]), len(status)


def allowed_gap(theirs: float, fmt: str, tol_pct: float = 0) -> float:
    """±1 for counts or ±0.5% (or the check's own tolerance_pct), whichever is larger."""
    return max(1.0 if fmt == "number" else 0.0, abs(theirs) * max(DRIFT_PCT, tol_pct) / 100)


def compare(v: float | None, theirs: float | None, fmt: str, tol_pct: float = 0, info: bool = False) -> str:
    """'match', 'info (...within ...)' (allowed drift: counts as checked), 'info (...shown, not checked)',
    'MISMATCH (...)' or 'no value'."""
    if v is None or theirs is None:
        return "no value"
    diff = v - theirs
    rel = diff / abs(theirs) * 100 if theirs else None
    p = "" if rel is None else f", {rel:+.1f}%" if abs(rel) >= 0.1 else f", {rel:+.2f}%"
    d_txt = f"{diff:+,.0f}" if fmt in ("number", "currency") else f"{diff:+,.4g}"
    same = abs(diff) < 0.5 if fmt in ("number", "currency") else abs(diff) < 1e-6
    if same:
        return "match"
    if info:
        return f"info (ours − theirs = {d_txt}{p}; shown, not checked)"
    gap = allowed_gap(theirs, fmt, tol_pct)
    if abs(diff) <= gap + 1e-9:
        lim = f"±{max(DRIFT_PCT, tol_pct):g}%" if fmt != "number" or gap > 1 else "±1"
        return f"info (ours − theirs = {d_txt}{p}; within {lim})"
    return f"MISMATCH (ours − theirs = {d_txt}{p}; over {'±1 / ' if fmt == 'number' else ''}±{max(DRIFT_PCT, tol_pct):g}%)"


def cross_checks(result: dict) -> list[dict]:
    """KPIs with a `check` vs our fetched value, month by month. A check is a Power BI card queried live
    this run (theirs: {YYYY-MM: value} for the last 3 months, or {from..to: value}), or another fetched KPI
    of the department (kpi: key; the last 3 months). Old fetch files may still hold hand readings (values). Equal is "match"; a gap within tolerance_pct of theirs is "info (...)", shown but
    not flagged; otherwise "MISMATCH (ours − theirs = d, p%)"; "no value" when either side has none."""
    months = result["months"]
    out = []
    for d in result["departments"]:
        by_key = {k["key"]: k for k in d["kpis"]}

        def val(k: dict, m: str):
            return None if not k or k["error"] or not k["values"] else k["values"][months.index(m)]
        for k in d["kpis"]:
            for c in k.get("checks") or []:
                others = [by_key.get(x) for x in (c["kpi"] if isinstance(c.get("kpi"), list) else [c.get("kpi")])]

                def total(m: str):                  # one KPI, or the sum of several (None if any is missing)
                    vs = [val(o, m) for o in others]
                    return None if any(v is None for v in vs) else sum(vs)
                if c.get("kpi"):
                    pairs = [(m, total(m)) for m in months[-CHECK_MONTHS:]]
                elif "theirs" in c or c.get("error"):           # live: queried this run
                    pairs = sorted((c.get("theirs") or {months[-1]: None}).items())
                elif c.get("value") is not None:                # an old fetch file: a hand reading
                    pairs = [(f"{c['from']}..{c['to']}", c["value"])]
                else:
                    pairs = [(m, t) for m, t in sorted((c.get("values") or {}).items()) if m in months]
                for m, theirs in pairs:
                    v = (k.get("range_values") or {}).get(m) if ".." in m else val(k, m)
                    res = compare(v, theirs, k["format"], c.get("tolerance_pct") or 0, bool(c.get("info")))
                    if c.get("error"):
                        res = f"no value (the check's query failed: {c['error'][:120]})"
                    elif res == "match" and c.get("same_query"):
                        res = "match (same query as ours)"
                    out.append({"dept": d["name"], "report": d["report"], "page": c.get("page") or k["page"] or "",
                                "kpi": k["name"], "label": c["label"], "month": m, "ours": v, "theirs": theirs,
                                "ours_text": fmt_value(v, k["format"]) if v is not None else "no data",
                                "theirs_text": fmt_value(theirs, k["format"]) if theirs is not None else "no data",
                                "result": res, "note": c.get("note") or "",
                                # an info check is shown for context: it never confirms or disputes a number
                                "independent": bool(("theirs" in c or c.get("error")) and c.get("same_query") is False
                                                    and not c.get("info")),
                                "kind": ("information" if c.get("info") else
                                         "technical check" if not (("theirs" in c) and c.get("same_query") is False)
                                         else "independent")})
    return out


def save(result: dict, out_dir: Path = FETCH_DIR) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    j, m = out_dir / f"{result['end']}.json", out_dir / "fetch.md"
    j.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    m.write_text(to_markdown(result), encoding="utf-8")
    (out_dir / "verify.md").write_text(to_verify_markdown(result), encoding="utf-8")
    return j, m
