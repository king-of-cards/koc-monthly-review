"""Step 1 - pull monthly values for every KPI and breakdown in kpis.yaml.

One read-only DAX query per KPI (and per breakdown): the query returns one aggregated value per
month (per group for breakdowns), never individual rows. Ratio KPIs are computed here from their
numerator / denominator KPIs. A failing KPI is recorded and the others carry on.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from ..config import Breakdown, ColumnSource, Config, Department, Filter, KPI, parse_colref
from ..paths import OUTPUT_DIR
from .client import PowerBIClient, PowerBIError
from .discover import _match

FETCH_DIR = OUTPUT_DIR / "fetch"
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
    raise ValueError(f"unknown filter op {f.op}")


def value_dax(measure: str | None, column: ColumnSource | None) -> str:
    if measure:
        return f"[{measure.replace(']', ']]')}]"
    assert column is not None
    if column.agg == "count_rows":
        return f"COUNTROWS({q_table(column.table)})"
    ref = q_col(f"{column.table}[{column.column}]")
    return {"sum": "SUM", "average": "AVERAGE", "distinct_count": "DISTINCTCOUNT"}[column.agg] + f"({ref})"


def describe_source(measure: str | None, column: ColumnSource | None, filters: list[Filter]) -> str:
    """Human-readable source, e.g. 'measure [Total Orders]' or 'COUNTROWS(MASTER) where ...'."""
    text = f"measure [{measure}]" if measure else value_dax(None, column).replace("'", "")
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
    args = [value_dax(k.measure, k.column)] + [filter_dax(f) for f in k.filters] \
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


def _kpi_record(k: KPI) -> dict:
    if k.ratio:
        source = "ratio: " + " + ".join(k.ratio.numerator) + " ÷ " + " + ".join(k.ratio.denominator)
    elif k.unavailable:
        source = "no source yet"
    else:
        source = describe_source(k.measure, k.column, k.filters)
    return {
        "name": k.name, "page": k.page, "format": k.format, "direction": k.direction,
        "combine": k.combine, "scored": k.scored, "info_only": k.info_only, "hidden": k.hidden,
        "unavailable": k.unavailable, "confirm": k.confirm, "verified": k.verified, "note": k.note,
        "source_error": k.source_error, "alternative_to": k.alternative_to,
        "filters": [filter_dax(f).replace("'", "") for f in k.filters],
        "source": source, "date_column": k.date_column, "date_filter": k.date_filter,
        "date_guessed": k.date_guessed, "values": None, "error": None, "warnings": [],
    }


def fetch_department(client: PowerBIClient, ws: str, dataset_id: str, dataset_name: str,
                     d: Department, months: list[str]) -> tuple[list[dict], list[dict]]:
    records = {k.name: _kpi_record(k) for k in d.kpis}
    for k in d.kpis:
        rec = records[k.name]
        if k.unavailable or k.ratio:
            continue
        try:
            if k.date_filter == "snapshot":
                # today's value, with no date filter: recorded for the last month only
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
        except PowerBIError as e:
            rec["error"] = str(e)
        except Exception as e:  # noqa: BLE001 - one KPI must not stop the others
            rec["error"] = f"unexpected error: {type(e).__name__}: {e}"

    for k in d.kpis:
        if not k.ratio:
            continue
        rec = records[k.name]
        parts = k.ratio.numerator + k.ratio.denominator
        failed = [p for p in parts if records[p]["error"] or records[p]["values"] is None]
        if failed:
            rec["error"] = f"can't compute: {', '.join(failed)} failed"
            continue
        rec["values"], rec["numerator"], rec["denominator"] = _ratio(
            [records[p]["values"] for p in k.ratio.numerator],
            [records[p]["values"] for p in k.ratio.denominator], len(months))
        rec["warnings"] = _warnings(rec["values"], months)
        guessed = [p for p in parts if records[p]["date_guessed"]]
        if guessed:
            rec["date_guessed"] = True
            rec["warnings"].append(f"uses a guessed date column via {', '.join(guessed)}")
        if any(records[p]["confirm"] for p in parts):
            rec["confirm"] = True
            rec["verified"] = False

    breakdowns = []
    for b in d.breakdowns:
        rec = {"name": b.name, "page": b.page, "by": b.by, "format": b.format, "combine": b.combine,
               "top": b.top, "source": describe_source(b.measure, b.column, b.filters),
               "date_column": b.date_column, "date_guessed": b.date_guessed, "confirm": b.confirm,
               "note": b.note, "rows": None, "error": None, "warnings": []}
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
    return [records[k.name] for k in d.kpis], breakdowns


def fetch(client: PowerBIClient, workspace_id: str, config: Config, end: str, n_months: int) -> dict:
    months = month_list(end, n_months)
    reports = client.list_reports(workspace_id)
    result: dict[str, Any] = {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "workspace_id": workspace_id, "end": end, "months": months, "departments": [],
    }
    for d in config.departments:
        dep: dict[str, Any] = {"name": d.name, "report": d.report, "owner": d.owner, "dataset_id": None,
                               "error": None, "kpis": [], "breakdowns": [],
                               "data_starts": d.data_starts, "note": d.note,
                               "page_notes": [{"page": n.page, "note": n.note, "confirm": n.confirm}
                                              for n in d.page_notes]}
        result["departments"].append(dep)
        report, _ = _match(d.report, reports)
        if report is None or not report.get("datasetId"):
            dep["error"] = f"report '{d.report}' not found in the workspace (or has no dataset)"
            dep["kpis"] = [_kpi_record(k) | {"error": dep["error"]} for k in d.kpis]
            continue
        dep["dataset_id"] = report["datasetId"]
        dep["kpis"], dep["breakdowns"] = fetch_department(
            client, workspace_id, report["datasetId"], d.report, d, months)
    return result


# ---------- output ----------
def month_label(m: str) -> str:
    return date(int(m[:4]), int(m[5:]), 1).strftime("%b %Y")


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
        name = k["name"] + (f" _(alternative to {k['alternative_to']})_" if k.get("alternative_to")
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
        out += [a for a in alts if a["alternative_to"] == k["name"] and a["dept"] == k["dept"]]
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
    out = [f"# Check against Power BI — {month}", "",
           f"For each row, open the report page in Power BI, set the date filter to **{month}** "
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
                if k["name"] in alts:
                    rows.append(alts[k["name"]] | {"page": page})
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
    return "\n".join(out) + "\n"


def save(result: dict, out_dir: Path = FETCH_DIR) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    j, m = out_dir / f"{result['end']}.json", out_dir / "fetch.md"
    j.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    m.write_text(to_markdown(result), encoding="utf-8")
    (out_dir / "verify.md").write_text(to_verify_markdown(result), encoding="utf-8")
    return j, m
