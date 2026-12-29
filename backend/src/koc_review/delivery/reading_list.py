"""Reading list for hand checks: output/confirm/<YYYY-MM>-reading-list.md.

Every number still ⚠ Not confirmed after the live checks, second sources and consistency checks, grouped by
report and page so one person can open each page once and read them in order: the KPI key, our value, the
visual / card (or table and column) to read, the exact slicer settings (date column and range, other
filters) and the ready `python -m koc_review checks add` command that saves the value read, which turns the
number ✓ from the next run (unless a second source disagrees or the number is To confirm: then it says so). Numbers with no data for the month are listed apart: there is nothing to read.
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


_HINTS = {"percent": "the % as a fraction: 0.041 for 4.1%", "currency": "in rupees: 5200000 for a card showing 5.20M",
          "days": "in days: 1.9", "number": "the count"}


def short_visual(k: KPI) -> str:
    """The visual, briefly, for the --source of the ready `checks add` command."""
    if k.read_at:
        return k.read_at.removeprefix("the ")
    if k.measure:
        return f"measure [{k.measure}]"
    if k.column:
        return (f"rows of '{k.column.table}'" if k.column.agg == "count_rows"
                else f"{k.column.table}[{k.column.column}] ({k.column.agg.replace('_', ' ')})")
    return "closest card"


def command(k: KPI, month: str, page: str = "") -> str:
    """The ready `checks add` command: only the value is left to fill in (page: a hidden part's ratio's page)."""
    first, last = date_range(month)
    src = f"{(k.page or page).strip() or 'report'} / {short_visual(k)} ({first} to {last}, other slicers default)"
    return f'python -m koc_review checks add --kpi {k.key} --month {month} --value <n> --source "{src.replace(chr(34), chr(39))}"'


def blocker(k: KPI, why: str, owner: str) -> str:
    """Why a hand reading alone won't turn the number ✓, if it won't."""
    who = (owner if owner.lower().startswith("the ") else f"the {owner}") if owner else "the department"
    if why.startswith("differs from a second Power BI source"):
        return f"A reading alone won't turn it ✓ while the second source disagrees: ask {who} which figure is right."
    if k.confirm:
        return (f"A reading alone won't turn it ✓: it is marked To confirm because what it should count is still "
                f"open: ask {who}.")
    return ""


def reading_items(data: dict, config: Config, readings: list[dict] | None = None) -> tuple[list[dict], list[dict]]:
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
            why = k.get("why") or ""
            saved = [r for r in readings or [] if r.get("kpi") == ck.key and r.get("period") == month]
            item = {"dept": cd.name, "report": cd.report, "page": ck.page, "key": ck.key, "name": ck.name,
                    "value": fmt_value(v, ck.format) if v is not None else None, "why": why,
                    "recheck": k.get("recheck"),
                    "blocker": blocker(ck, why, cd.owner),
                    "saved": [f"{fmt_value(r['value'], ck.format)} read {r.get('read_on') or 'earlier'} "
                              f"({r.get('source')})" for r in saved]}
            if v is None:
                empty.append(item)
                continue
            if ck.ratio:
                parts = []
                sides = [(p, "num") for p in ck.ratio.numerator] + [(p, "den") for p in ck.ratio.denominator]
                for p, side in sides:
                    pk = by[p]
                    if next((x for x in dd["kpis"] if x["key"] == p), None) is not None:
                        continue                     # a shown part: ✓ already, or listed on its own
                    single = len(ck.ratio.numerator if side == "num" else ck.ratio.denominator) == 1
                    pv = (k.get(side) or [None] * (b + 1))[b] if single else None
                    parts.append({"key": pk.key, "name": pk.name, "read": what_to_read(pk),
                                  "value": fmt_value(pv, k.get(f"{side}_format") or pk.format) if pv is not None else None,
                                  "slicers": slicers(pk, month), "cmd": command(pk, month, ck.page),
                                  "hint": _HINTS.get(pk.format, "")})
                names = [by[p].name for p in ck.ratio.numerator + ck.ratio.denominator]
                item |= {"read": "nothing for the % itself: it is worked out from " + " ÷ ".join(names)
                         + " and turns ✓ once " + ("they are" if len(names) > 1 else "it is") + " ✓. "
                         + ("Read the part(s) below." if parts else "Its parts are listed on this page."),
                         "slicers": "", "parts": parts, "cmd": "", "hint": ""}
            else:
                item |= {"read": what_to_read(ck), "slicers": slicers(ck, month), "parts": [],
                         "cmd": command(ck, month), "hint": _HINTS.get(ck.format, "")}
            read.append(item)
    return read, empty


def _entry(out: list[str], it: dict, label: str, month_label: str, part_of: str = "") -> None:
    title = f"#### `{it['key']}` · {it['name']}" + (f" (part of {part_of})" if part_of else "")
    out += [title, ""]
    out.append(f"- **Our {month_label} value:** {it['value'] if it.get('value') else 'shown only inside ' + part_of}")
    out.append(f"- **Read:** {it['read']}")
    if it.get("slicers"):
        out.append(f"- **Slicers:** {it['slicers']}; all other slicers at their default")
    if it.get("recheck"):
        out.append(f"- **⚠ {it['recheck']}.** Read it again: if Power BI now shows our value, save the new reading; "
                   "if not, tell us which figure is right.")
    elif it.get("why"):
        out.append(f"- **Why it is ⚠:** {it['why']}")
    for s in it.get("saved") or []:
        out.append(f"- **Reading already saved:** {s}")
    if it.get("blocker"):
        out.append(f"- **Note:** {it['blocker']}")
    if it.get("cmd"):
        out += [f"- **Save it** (`--value`: {it['hint']}):", "", f"  ```", f"  {it['cmd']}", "  ```"]
    out.append("")


def reading_list_markdown(data: dict, config: Config, readings: list[dict] | None = None) -> str:
    b = len(data["month_keys"]) - 1
    month = data["month_keys"][b]
    label = data["months_full"][b] if data.get("months_full") else month
    read, empty = reading_items(data, config, readings)
    first, last = date_range(month)
    out = [f"# Reading list for hand checks — {label}", "",
           f"{len(read)} number{'s' if len(read) != 1 else ''} still ⚠ Not confirmed after the live checks, second "
           "sources and consistency checks, grouped by report and page. Open each page once, set the slicers as "
           f"given (the date slicer to {first} to {last}, every other slicer at its default), read the visual, and "
           "run the number's command with the value you read in place of `<n>`. Add `--read-on YYYY-MM-DD` if you "
           "read it on an earlier day. The general form:", "",
           f"    python -m koc_review checks add --kpi <key> --month {month} --value <n> --source \"<page / visual>\"", "",
           "It compares the value with ours and refuses a mismatch (then tell us: the number needs fixing). "
           "A saved reading turns the number ✓ Matches Power BI from the next run, unless the number's note says "
           "a reading alone won't.", ""]
    rech = [it for it in read if it.get("recheck")]
    if rech:
        out += ["## ⚠ Needs re-check", "",
                "A saved reading that today's number no longer matches (more than 5% away, 5 points for a percentage, ±1 for a count under 20), or one whose query changed since. Read these "
                "first; each is also listed under its report below.", ""]
        out += [f"- {it['report']} / {it['name']} (`{it['key']}`): {it['recheck']}" for it in rech] + [""]
    reports: dict[str, dict[str, list[dict]]] = {}
    for it in read:
        reports.setdefault(it["report"], {}).setdefault(it["page"] or "(no page)", []).append(it)
    for rep, pages in reports.items():
        out += [f"## {rep}", ""]
        for page, items in pages.items():
            out += [f"### Page: {page.strip()}", ""]
            for it in items:
                _entry(out, it, label, label)
                for p in it["parts"]:
                    _entry(out, p, label, label, part_of=it["name"])
    if empty:
        out += [f"## No {label} data: nothing to read", "",
                "Shown in the details as \"No data\", left out of the headlines.", ""]
        out += [f"- {it['report']} / {it['page'].strip()}: {it['name']} (`{it['key']}`)" for it in empty]
    return "\n".join(out).rstrip("\n") + "\n"


def write_reading_list(data: dict, out_dir: Path, config: Config, readings: list[dict] | None = None) -> Path:
    month = data["month_keys"][-1]
    path = out_dir / "confirm" / f"{month}-reading-list.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(reading_list_markdown(data, config, readings), encoding="utf-8")
    return path
