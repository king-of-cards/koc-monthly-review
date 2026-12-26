"""Reading list for hand checks: output/confirm/<YYYY-MM>-reading-list.md.

Every number still ⚠ Not confirmed after the live checks, second sources and consistency checks, grouped by
report and page so one person can open each page once and read them in order: the KPI key, our value, the
visual / card (or table and column) to read, and the exact slicer settings (date column and range, other
filters). A value read off the report is saved with `python -m koc_review checks add`, which turns the
number ✓ from the next run. Numbers with no data for the month are listed apart: there is nothing to read.
Totals only: no names, phone numbers or customer rows.
"""
from __future__ import annotations

from calendar import monthrange
from datetime import date
from pathlib import Path

from ..config import KPI, Config, Department, Filter
from ..powerbi.fetch import fmt_value

_OPS = {"eq": "=", "ne": "≠", "in": "is one of", "not_in": "is not one of"}


def _day(y: int, m: int, d: int) -> str:
    return f"{d} {date(y, m, 1):%b %Y}"


def date_range(month: str) -> tuple[str, str]:
    """('1 Nov 2026', '30 Nov 2026') for '2026-11'."""
    y, m = int(month[:4]), int(month[5:])
    return _day(y, m, 1), _day(y, m, monthrange(y, m)[1])


def filter_text(f: Filter, month: str) -> str:
    """One slicer / filter in plain words: "Status = Cancelled", "Matter Approval is blank"."""
    col = f.column
    if f.op in _OPS:
        v = ", ".join(str(x) for x in f.value) if isinstance(f.value, list) else str(f.value)
        return f"{col} {_OPS[f.op]} {v}"
    if f.op == "blank":
        return f"{col} is blank"
    if f.op == "not_blank":
        return f"{col} is not blank"
    end = date_range(month)[1]
    if f.op == "before_month_end":
        return f"{col} on or before {end}"
    if f.op == "from_month_end":
        return f"{col} after {end}"
    return f"{col} {f.op} {f.value}"


def slicers(k: KPI, month: str) -> str:
    """The exact slicer settings to reproduce our number on the report page."""
    first, last = date_range(month)
    if k.date_filter == "snapshot":
        out = [f"no date slicer (today's value): read it between 1 and 3 {date(int(month[:4]) + (month[5:] == '12'), int(month[5:]) % 12 + 1, 1):%b}"]
    elif k.date_filter == "up_to_month_end":
        out = [f"{k.date_column}: everything up to {last}"]
    else:
        out = [f"{k.date_column}: {first} to {last}"]
    out += [filter_text(f, month) for f in k.filters]
    return "; ".join(out)


def what_to_read(k: KPI) -> str:
    """The visual / card, or the table and column, that shows the number on the report."""
    if k.read_at:
        return k.read_at
    card = next((c for c in k.checks if not c.get("kpi") and not c.get("info") and c.get("measure") == k.measure
                 and k.measure), None)
    if card:
        return f"{card['label']} (measure [{k.measure}])"
    if k.measure:
        return f"the card or table showing measure [{k.measure}]"
    if k.column:
        agg = {"count_rows": "number of rows", "sum": "sum", "average": "average",
               "distinct_count": "distinct count"}[k.column.agg]
        return (f"table '{k.column.table}', {agg}" if k.column.agg == "count_rows"
                else f"table '{k.column.table}', column [{k.column.column}] ({agg})")
    if k.dax:
        return "no card shows it as we count it: compare with the closest card, or the DAX in the confirm workbook"
    return ""


def reading_items(data: dict, config: Config) -> tuple[list[dict], list[dict]]:
    """(to read, no data): one item per ⚠ number of the report month; a ratio lists its unconfirmed parts."""
    b = len(data["month_keys"]) - 1
    month = data["month_keys"][b]
    cfg = {d.name: d for d in config.departments}
    read, empty = [], []
    for dd in data["depts"]:
        cd: Department | None = cfg.get(dd["name"])
        if cd is None:
            continue
        by = {k.key: k for k in cd.kpis}
        for k in dd["kpis"]:
            if k.get("checked") or k.get("unavailable"):
                continue
            ck = by.get(k["key"])
            if ck is None:
                continue
            v = (k.get("values") or [None] * (b + 1))[b]
            item = {"dept": cd.name, "report": cd.report, "page": ck.page, "key": ck.key, "name": ck.name,
                    "value": fmt_value(v, ck.format) if v is not None else None, "why": k.get("why") or ""}
            if v is None:
                empty.append(item)
                continue
            if ck.ratio:
                parts = []
                for p in ck.ratio.numerator + ck.ratio.denominator:
                    pk = by[p]
                    pv = next((x for x in dd["kpis"] if x["key"] == p), None)
                    if pv is not None:
                        continue                     # a shown part: ✓ already, or listed on its own
                    parts.append({"key": pk.key, "name": pk.name, "read": what_to_read(pk),
                                  "slicers": slicers(pk, month)})
                names = [by[p].name for p in ck.ratio.numerator + ck.ratio.denominator]
                item |= {"read": "worked out from " + " ÷ ".join(names) + ": read the part(s) not yet ✓"
                         + (" (below)" if parts else " (listed on this page)"), "slicers": "", "parts": parts}
            else:
                item |= {"read": what_to_read(ck), "slicers": slicers(ck, month), "parts": []}
            read.append(item)
    return read, empty


def reading_list_markdown(data: dict, config: Config) -> str:
    b = len(data["month_keys"]) - 1
    month = data["month_keys"][b]
    label = data["months_full"][b] if data.get("months_full") else month
    read, empty = reading_items(data, config)
    out = [f"# Reading list for hand checks — {label}", "",
           f"{len(read)} number{'s' if len(read) != 1 else ''} still ⚠ Not confirmed after the live checks, second "
           "sources and consistency checks, grouped by report and page. Open each page once, set the slicers as "
           "given, read the visual, and save each value with:", "",
           f"    python -m koc_review checks add --kpi <key> --month {month} --value <n> --source \"<page / visual>\"", "",
           "It compares the value with ours and refuses a mismatch (then tell us: the number needs fixing). "
           "A saved reading turns the number ✓ Matches Power BI from the next run.", ""]
    reports: dict[str, dict[str, list[dict]]] = {}
    for it in read:
        reports.setdefault(it["report"], {}).setdefault(it["page"] or "(no page)", []).append(it)
    for rep, pages in reports.items():
        out += [f"## {rep}", ""]
        for page, items in pages.items():
            out += [f"### Page: {page.strip()}", "",
                    "| Key | Number | Our value | Read | Slicers | Why it is ⚠ |", "|---|---|---:|---|---|---|"]
            for it in items:
                out.append(f"| `{it['key']}` | {it['name']} | {it['value']} | {it['read']} | {it['slicers']} | {it['why']} |")
                for p in it["parts"]:
                    out.append(f"| `{p['key']}` | ↳ {p['name']} (part) |  | {p['read']} | {p['slicers']} | part of {it['name']} |")
            out.append("")
    if empty:
        out += [f"## No {label} data: nothing to read", "",
                "Shown in the details as \"No data\", left out of the headlines.", ""]
        out += [f"- {it['report']} / {it['page'].strip()}: {it['name']} (`{it['key']}`)" for it in empty]
    return "\n".join(out) + "\n"


def write_reading_list(data: dict, out_dir: Path, config: Config) -> Path:
    month = data["month_keys"][-1]
    path = out_dir / "confirm" / f"{month}-reading-list.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(reading_list_markdown(data, config), encoding="utf-8")
    return path
