"""Per number: "how this is counted" (one plain line for the dashboard tooltip and the confirm sheet),
and data coverage (first month with data, months available, gaps) per KPI and department.

The checked / not checked status itself comes from the fetch (powerbi/fetch.py check_status), so the
dashboard badges and verify.md always count the same thing.
"""
from __future__ import annotations

import re
from calendar import monthrange
from datetime import date

from ..config import KPI, Config, Department, parse_colref


def _month_words(key: str) -> tuple[str, str, str]:
    """('November 2026', '30 Nov 2026', 'November') for '2026-11'."""
    y, m = int(key[:4]), int(key[5:])
    d = date(y, m, 1)
    return d.strftime("%B %Y"), f"{monthrange(y, m)[1]} {d:%b %Y}", d.strftime("%B")


def _day(d: date) -> str:
    return f"{d.day} {d:%b %Y}"


def _col_words(ref: str | None) -> str | None:
    """'MASTER[Booking date]' -> 'booking date'; a plain 'Date' column says nothing, so None."""
    if not ref:
        return None
    _, col = parse_colref(ref)
    words = re.sub(r"[_\s]+", " ", col).strip().lower()
    words = re.sub(r"\b(only|dim|dimension)\b", "", words).strip()
    return None if words in ("", "date") else words


def _status_words(k: KPI) -> str | None:
    """'status on 30 Nov 2026' (month-end filters) / 'status as of <today>' (today's status) / None."""
    text = " ".join([k.dax or "", k.measure or "", *(f"{f.column} {f.op}" for f in k.filters)]).lower()
    if any(f.op in ("before_month_end", "from_month_end") for f in k.filters) or "__end" in (k.dax or ""):
        return "month_end"
    if "status" in text:
        return "today"
    return None


def how_text(k: KPI, dept: Department, month: str, today: date) -> str:
    """One plain line: what is counted, for which period, and as of when.

    'Orders received on Amazon in November 2026.' / 'Share of the month's Amazon orders that have been
    delivered, worked out as Delivered orders ÷ Amazon orders, in November 2026; status as of 26 Dec 2026.'
    A KPI's own `how:` (kpis.yaml) wins; {month}, {month_end} and {today} are filled in."""
    full, end, mname = _month_words(month)
    if k.how:
        return k.how.format(month=mname, month_full=full, month_end=end, today=_day(today))
    by_key = {x.key: x for x in dept.kpis}
    base = (k.tip or k.name).strip().rstrip(".")
    said_month = bool(re.search(r"\bthe month('s)?\b", base))
    base = base.replace("the month's", f"{full}'s").replace("the month", full)
    parts = [base]
    src = k
    if k.ratio:
        num = " + ".join(by_key[x].name if x in by_key else x for x in k.ratio.numerator)
        den = " + ".join(by_key[x].name if x in by_key else x for x in k.ratio.denominator)
        parts[0] += f", worked out as {num} ÷ {den}"
        src = by_key.get(k.ratio.numerator[0], k)
    if src.date_filter == "snapshot" or k.date_filter == "snapshot":
        parts.append(f"today's value, as of {_day(today)}")
    elif src.date_filter == "up_to_month_end":
        parts.append(f"everything up to {end}")
    else:
        col = _col_words(src.date_column)
        if not said_month:
            parts[0] += f" in {full}" + (f" (by {col})" if col else "")
        elif col:
            parts[0] += f" (by {col})"
    st = _status_words(src)
    if st == "month_end":
        parts.append(f"status on {end}")
    elif st == "today":
        parts.append(f"status as of {_day(today)}")
    return "; ".join(parts) + "."


def how_texts(config: Config, month: str, today: date) -> dict[tuple[str, str], str]:
    """(department, KPI key) -> how_text, for every shown KPI."""
    return {(d.name, k.key): how_text(k, d, month, today) for d in config.departments for k in d.kpis
            if not k.hidden}


# ---------- coverage ----------
def _label(key: str) -> str:
    return date(int(key[:4]), int(key[5:]), 1).strftime("%b %Y")


def coverage(result: dict, config: Config | None = None) -> list[dict]:
    """One row per shown KPI: {report, dept, kpi, headline, first, months, gaps, note} from the fetched
    series (up to the report month). first: 'May 2026' or None; months: months with data; gaps: months
    with no data between the first month and the report month. A run of 0s before the first real value
    is noted (the source probably did not record it yet)."""
    keys = result["months"]
    heads = {(d.name, k.key) for d in config.departments for k in d.kpis if k.headline} if config else set()
    rows = []
    for d in result["departments"]:
        for k in d["kpis"]:
            if k.get("hidden"):
                continue
            vals = k.get("values") or [None] * len(keys)
            have = [i for i, v in enumerate(vals) if v is not None]
            note = ""
            if k.get("error"):
                note = "could not be read"
            elif k.get("unavailable"):
                note = "no data source yet"
            elif k.get("date_filter") == "snapshot":
                note = "today's value only (recorded within 3 days of the month's end)"
            first = have[0] if have else None
            real = next((i for i in have if vals[i] != 0), None)
            if first is not None and real is not None and real - first >= 3:
                note = f"0 in every month before {_label(keys[real])} (probably not recorded yet)"
            gaps = [keys[i] for i in range(first, len(keys)) if vals[i] is None] if first is not None else []
            rows.append({"report": d.get("report") or d["name"], "dept": d["name"], "kpi": k["name"],
                         "headline": (d["name"], k.get("key")) in heads,
                         "first": _label(keys[first]) if first is not None else None,
                         "first_key": keys[first] if first is not None else None,
                         "months": len(have), "gaps": [_label(g) for g in gaps], "note": note})
    return rows


def dept_coverage(rows: list[dict]) -> list[dict]:
    """Per department: the first month its headline numbers have data (all its numbers when no headline
    number has any), as on the dashboard's "Data since May 2026 (7 months)"."""
    out: dict[str, dict] = {}
    with_head = {r["dept"] for r in rows if r.get("headline") and r["first_key"]}
    for r in rows:
        if r["dept"] in with_head and not r.get("headline"):
            out.setdefault(r["dept"], {"report": r["report"], "dept": r["dept"], "first_key": None})
            continue
        x = out.setdefault(r["dept"], {"report": r["report"], "dept": r["dept"], "first_key": None})
        if r["first_key"] and (x["first_key"] is None or r["first_key"] < x["first_key"]):
            x["first_key"] = r["first_key"]
    return list(out.values())


def _gap_text(gaps: list[str]) -> str:
    if not gaps:
        return "none"
    return ", ".join(gaps) if len(gaps) <= 4 else f"{', '.join(gaps[:3])} … ({len(gaps)} months)"


def coverage_table(rows: list[dict]) -> list[str]:
    """Plain-text lines for the run output."""
    w = [max(len(str(r[c] or "—")) for r in rows) if rows else 4 for c in ("report", "dept", "kpi")]
    head = f"{'Report':<{w[0]}}  {'Department':<{w[1]}}  {'KPI':<{w[2]}}  {'First month':<11}  {'Months':>6}  Gaps"
    out = [head, "-" * len(head)]
    for r in rows:
        gaps = _gap_text(r["gaps"]) + (f" ({r['note']})" if r["note"] else "")
        out.append(f"{r['report']:<{w[0]}}  {r['dept']:<{w[1]}}  {r['kpi']:<{w[2]}}  {r['first'] or '—':<11}  "
                   f"{r['months']:>6}  {gaps}")
    return out


def coverage_markdown(rows: list[dict], end: str) -> str:
    def cell(s) -> str:
        return str(s if s is not None else "—").replace("|", "\\|")
    depts = dept_coverage(rows)
    out = [f"## By department (up to {_label(end)})", "", "| Report | Department | Data since | Months |",
           "|---|---|---|---:|"]
    for d in depts:
        n = (int(end[:4]) - int(d["first_key"][:4])) * 12 + int(end[5:]) - int(d["first_key"][5:]) + 1 \
            if d["first_key"] else 0
        out.append(f"| {cell(d['report'])} | {cell(d['dept'])} | {cell(_label(d['first_key']) if d['first_key'] else None)} | {n} |")
    out += ["", "## By number", "", "| Report | Department | KPI | First month with data | Months with data | Gaps (no data) |",
            "|---|---|---|---|---:|---|"]
    for r in rows:
        gaps = _gap_text(r["gaps"]) + (f" ({r['note']})" if r["note"] else "")
        out.append(f"| {cell(r['report'])} | {cell(r['dept'])} | {cell(r['kpi'])} | {cell(r['first'])} | "
                   f"{r['months']} | {cell(gaps)} |")
    return "\n".join(out) + "\n"
