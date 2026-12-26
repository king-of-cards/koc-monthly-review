"""Numbers for department heads to confirm: output/confirm/<YYYY-MM>-numbers-to-confirm.xlsx.

One sheet per department, one row per number that is ⚠ Not confirmed (To confirm included), with the report
month's value, how it is counted and why it is not checked, plus empty columns for the head to fill in:
"Correct? (Y/N)", "Right value", "Comments". Totals only, like the dashboard: no names or customer rows.
"""
from __future__ import annotations

import re
from pathlib import Path

from ..config import Config
from ..powerbi.fetch import fmt_value, kpi_query

HEADERS = ["Number", "Key", "Value ({month})", "How it is counted", "Why it is not confirmed",
           "Columns used", "Exact DAX query ({month})", "Correct? (Y/N)", "Right value", "Comments"]
WIDTHS = [34, 28, 16, 60, 45, 50, 80, 15, 16, 40]
FILL_FROM = 7                         # the three columns the department head fills in
# A "Right value" read off the report is saved with:
#   python -m koc_review checks add --kpi <Key> --month YYYY-MM --value <n> --source "<page / card>"


def sheet_name(name: str, used: set[str]) -> str:
    """A valid, unique Excel sheet name (≤31 characters, none of []:*?/\\)."""
    base = re.sub(r"[\[\]:*?/\\]", "-", name).strip("'") or "Sheet"
    base = base[:31]
    out, n = base, 2
    while out.lower() in used:
        out = f"{base[:31 - len(str(n)) - 1]} {n}"
        n += 1
    used.add(out.lower())
    return out


def columns_used(k: dict) -> str:
    """'AVERAGE(order_line_items[Day Difference]); by order_line_items[order_date] (date column guessed)'."""
    s = k.get("src") or {}
    out = s.get("detail") or ""
    if s.get("filters"):
        out += " where " + " and ".join(s["filters"])
    if s.get("date_column"):
        out += f"; by {s['date_column']}" + (" (date column guessed)" if s.get("date_guessed") else "")
    elif k.get("snapshot"):
        out += "; today's value (no date filter)"
    return out


def exact_dax(config: Config | None, dept: str, key: str, month: str) -> str:
    """The DAX query the run sends for the report month (for a ratio: each part's query)."""
    if config is None:
        return ""
    d = next((d for d in config.departments if d.name == dept), None)
    by = {k.key: k for k in d.kpis} if d else {}
    k = by.get(key)
    if k is None or k.unavailable:
        return ""
    if k.ratio:
        parts = [(p, "numerator") for p in k.ratio.numerator] + [(p, "denominator") for p in k.ratio.denominator]
        return "\n\n".join(f"-- {role}: {by[p].name}\n{kpi_query(by[p], [month])}" for p, role in parts if p in by)
    return kpi_query(k, [month])


def rows_to_confirm(data: dict, config: Config | None = None) -> dict[str, list[list]]:
    """Department name -> rows [name, value text, how, why, columns used, exact DAX] for the not checked /
    to confirm numbers of the report month (the last month of the data)."""
    b = len(data["month_keys"]) - 1
    out: dict[str, list[list]] = {}
    for d in data["depts"]:
        rows = []
        for k in d["kpis"]:
            if k.get("checked") and not k.get("confirm"):
                continue
            v = (k.get("values") or [None] * (b + 1))[b]
            why = k.get("why") or ("to confirm" if k.get("confirm") else "")
            rows.append([k["name"], k["key"], fmt_value(v, k["format"]) if v is not None else "no value",
                         k.get("how") or "", why, columns_used(k),
                         exact_dax(config, d["name"], k["key"], data["month_keys"][b])])
        if rows:
            out[d["name"]] = rows
    return out


def write_confirm_xlsx(data: dict, out_dir: Path, config: Config | None = None) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    month_key = data["month_keys"][-1]
    month = data["months_full"][-1]
    path = out_dir / "confirm" / f"{month_key}-numbers-to-confirm.xlsx"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    wb.remove(wb.active)
    used: set[str] = set()
    head_fill = PatternFill("solid", fgColor="E8EEF5")
    fill_in = PatternFill("solid", fgColor="FFF8E1")
    by_dept = rows_to_confirm(data, config)
    for dept, rows in by_dept.items():
        ws = wb.create_sheet(sheet_name(dept, used))
        ws.append([h.format(month=month) for h in HEADERS])
        for r in rows:
            ws.append(r + ["", "", ""])
        for i, w in enumerate(WIDTHS, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        for c in ws[1]:
            c.font = Font(bold=True)
            c.fill = head_fill
            c.alignment = Alignment(vertical="top", wrap_text=True)
        for row in ws.iter_rows(min_row=2):
            for c in row:
                c.alignment = Alignment(vertical="top", wrap_text=True)
            for c in row[FILL_FROM:]:
                c.fill = fill_in
        ws.freeze_panes = "A2"
    if not by_dept:
        ws = wb.create_sheet("All checked")
        ws.append([f"Every {month} number matches Power BI: nothing to confirm."])
    wb.save(path)
    return path
