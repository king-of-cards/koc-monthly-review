"""Targets: baseline targets from recent months, and the targets sheet for department heads.

  python -m koc_review targets --baseline --end 2026-10   recent average -> kpis.yaml (target_source: baseline)
  python -m koc_review targets --sheet                    -> output/targets/KOC_KPI_Targets.xlsx
  python -m koc_review targets --import <xlsx>            agreed targets -> kpis.yaml (target_source: agreed)

kpis.yaml is edited in place, line by line, so its comments and layout survive. A target whose
target_source is "agreed" is never replaced by a baseline.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from .config import KPI, MAX_PRIORITY, Config, Department
from .paths import OUTPUT_DIR

TARGETS_DIR = OUTPUT_DIR / "targets"
SHEET_FILE = TARGETS_DIR / "KOC_KPI_Targets.xlsx"
WINDOW = 3          # months in the baseline window, ending at --end
MIN_MONTHS = 2      # fewer months with data than this: no baseline


def scorable(k: KPI) -> bool:
    """KPIs that can get a target: scored, and not to-confirm / info / hidden / unavailable /
    error / neutral (config.KPI.scored already excludes all of those)."""
    return bool(k.scored) and not (k.confirm or k.info_only or k.hidden or k.unavailable
                                   or k.source_error or k.direction == "neutral")


def wants_target(k: KPI) -> bool:
    """KPIs the targets sheet asks a target for: the scorable ones, plus any with ask_target
    (e.g. Ad Spend needs a monthly budget before it can be scored)."""
    return scorable(k) or (bool(k.ask_target) and not k.hidden)


def not_scored_why(k: KPI) -> str:
    return ("to confirm" if k.confirm else "info only" if k.info_only else "error in source"
            if k.source_error else "no source yet" if k.unavailable else "neutral"
            if k.direction == "neutral" else "not scored")


def _round_half_up(x: float, step: float) -> float:
    return math.floor(x / step + 0.5) * step


def round_target(v: float, fmt: str) -> float | int:
    """Counts to whole numbers, ₹ to the nearest 10, % to 0.1 point, days/hours/minutes to 0.1."""
    if fmt == "number":
        return int(_round_half_up(v, 1))
    if fmt == "currency":
        return int(_round_half_up(v, 10))
    if fmt == "percent":                      # a fraction: 0.1 point = 0.001
        return round(_round_half_up(v, 0.001), 3)
    return round(_round_half_up(v, 0.1), 1)   # days, hours, minutes


def _month_label(key: str) -> str:
    return date(int(key[:4]), int(key[5:]), 1).strftime("%b")


def _basis(keys: list[str]) -> str:
    first, last = keys[0], keys[-1]
    year = last[:4]
    span = _month_label(first) if first == last else f"{_month_label(first)}–{_month_label(last)}"
    if first[:4] != last[:4]:
        span = f"{_month_label(first)} {first[:4]}–{_month_label(last)}"
    return f"avg {span} {year}"


@dataclass
class Baseline:
    dept: str
    kpi: str
    target: float | int | None
    basis: str
    months: list[str]
    skipped: str = ""            # reason, when no target was set


def baseline_for(k: KPI, rec: dict, months: list[str], end: str) -> Baseline:
    """Baseline for one (scorable) KPI from its fetch record; .skipped says why there is none."""
    if end not in months:
        raise ValueError(f"{end} is not in the fetched months ({months[0]} to {months[-1]})")
    e = months.index(end)
    window = list(range(max(0, e - WINDOW + 1), e + 1))
    if rec.get("error"):
        return Baseline("", k.name, None, "", [], f"fetch error: {rec['error']}")
    if k.ratio:
        num, den = rec.get("numerator") or [], rec.get("denominator") or []
        used = [i for i in window if i < len(num) and num[i] is not None and den[i]]
        value = sum(num[i] for i in used) / sum(den[i] for i in used) if used else None
    else:
        vals = rec.get("values") or []
        used = [i for i in window if i < len(vals) and vals[i] is not None]
        # sum KPIs: the target is monthly, so the average month; last / snapshot KPIs: the
        # average of the month-end values; average KPIs: the average of the monthly averages
        value = sum(vals[i] for i in used) / len(used) if used else None
    keys = [months[i] for i in used]
    if len(used) < MIN_MONTHS:
        return Baseline("", k.name, None, "", keys,
                        f"only {len(used)} month(s) with data in {months[window[0]]}..{end}")
    t = round_target(value, k.format)
    if t == 0:
        return Baseline("", k.name, None, "", keys, "baseline rounds to 0, which can't be scored against")
    return Baseline("", k.name, t, _basis(keys), keys)


def compute_baselines(config: Config, result: dict, end: str) -> list[Baseline]:
    by_dept = {d["name"]: {k["name"]: k for k in d["kpis"]} for d in result["departments"]}
    out = []
    for d in config.departments:
        recs = by_dept.get(d.name, {})
        for k in d.kpis:
            if not scorable(k):
                continue
            rec = recs.get(k.name) or {"error": "not in the fetch"}
            b = baseline_for(k, rec, result["months"], end)
            b.dept = d.name
            out.append(b)
    return out


# ---------- editing kpis.yaml in place ----------
_DEPT = re.compile(r"^- name:\s*(.+?)\s*$")
_SECTION = re.compile(r"^  ([a-z_]+):\s*(#.*)?$")
_ITEM = re.compile(r"^  - name:\s*(.+?)\s*$")
_FIELD = re.compile(r"^    ([a-z_]+):")
TARGET_FIELDS = ("target", "target_source", "target_basis", "warn_pct")


def _scalar(text: str) -> str:
    text = re.sub(r"\s+#.*$", "", text)
    v = yaml.safe_load(text)
    return str(v)


def _yaml_value(v: Any) -> str:
    if v is None:
        raise ValueError(f"unexpected value {v!r}")
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        return repr(v) if isinstance(v, float) else str(v)
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


def set_kpi_fields(text: str, dept: str, kpi: str, fields: dict[str, Any]) -> str:
    """Set (or, with value None, remove) fields of one KPI in the kpis.yaml text."""
    lines = text.split("\n")
    cur_dept, section, start = None, None, None
    for i, line in enumerate(lines):
        if m := _DEPT.match(line):
            cur_dept, section = _scalar(m.group(1)), None
            continue
        if m := _SECTION.match(line):
            section = m.group(1)
            continue
        if cur_dept == dept and section == "kpis" and (m := _ITEM.match(line)) and _scalar(m.group(1)) == kpi:
            start = i
            break
    if start is None:
        raise KeyError(f"{dept} / {kpi} not found in kpis.yaml")
    end = start + 1
    while end < len(lines) and lines[end].startswith("    "):   # the item's own lines
        end += 1
    block = [ln for ln in lines[start + 1:end]
             if not ((m := _FIELD.match(ln)) and m.group(1) in fields)]
    new = [f"    {key}: {_yaml_value(v)}" for key, v in fields.items() if v is not None]
    return "\n".join(lines[:start + 1] + block + new + lines[end:])


def apply_baselines(text: str, config: Config, baselines: list[Baseline]) -> tuple[str, list[Baseline], list[Baseline]]:
    """Write baseline targets; returns (text, written, kept_agreed).

    Only target / target_source / target_basis are written: warn_pct (set by hand or agreed on the
    sheet) is never touched, and an agreed target is never replaced."""
    written, kept = [], []
    kpis = {(d.name, k.name): k for d in config.departments for k in d.kpis}
    for b in baselines:
        k = kpis[(b.dept, b.kpi)]
        if k.target_source == "agreed":
            kept.append(b)
            continue
        if b.target is None:
            continue
        text = set_kpi_fields(text, b.dept, b.kpi, {"target": b.target, "target_source": "baseline",
                                                    "target_basis": b.basis})
        written.append(b)
    return text, written, kept


def clear_stale_baselines(text: str, config: Config) -> tuple[str, list[str]]:
    """Remove baseline targets from KPIs that are no longer scorable (marked to confirm, made
    neutral or info only...). Agreed targets stay. Returns (text, ['Dept / KPI', ...])."""
    removed = []
    for d in config.departments:
        for k in d.kpis:
            if k.target_source == "baseline" and not scorable(k):
                text = set_kpi_fields(text, d.name, k.name,
                                      {"target": None, "target_source": None, "target_basis": None})
                removed.append(f"{d.name} / {k.name}")
    return text, removed


# ---------- the targets sheet ----------
FORMAT_NAMES = {"number": "count", "currency": "₹", "percent": "%", "days": "days", "hours": "hours",
                "minutes": "minutes"}
KEY_HEAD = "Key KPI? (Y, max 3)"
HEADERS = ["KPI", "Page", "Higher/lower is better", "Format"]  # + baseline months, latest, baseline, then TAIL
TAIL = ["Agreed target", "Allowed margin % for Watch", KEY_HEAD, "Owner", "Notes"]
INFO_MARKER = "For information (not scored)"


def _numfmt(fmt: str) -> str:
    return {"percent": "0.0%", "currency": "₹#,##0", "number": "#,##0"}.get(fmt, "0.0")


def _sheet_title(name: str, used: set[str]) -> str:
    t = re.sub(r"[\[\]:*?/\\]", "", name)[:31] or "Sheet"
    base, n = t, 2
    while t in used:
        t = f"{base[:28]} {n}"
        n += 1
    used.add(t)
    return t


def sheet_months(result: dict, end: str | None = None) -> tuple[list[str], str]:
    """(the baseline window - the WINDOW months ending at end, default the month before the latest -,
    the latest month). For the Nov 2026 report: (['2026-08', '2026-09', '2026-10'], '2026-11')."""
    months = result["months"]
    latest = months[-1]
    end = end or (months[-2] if len(months) > 1 else latest)
    if end not in months:
        raise ValueError(f"{end} is not in the fetched months ({months[0]} to {months[-1]})")
    e = months.index(end)
    return months[max(0, e - WINDOW + 1):e + 1], latest


def write_sheet(config: Config, result: dict, out: Path = SHEET_FILE, end: str | None = None) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    window, latest = sheet_months(result, end)
    basis = _basis(window)                                   # "avg Aug–Oct 2026"
    by_dept = {d["name"]: {k["name"]: k for k in d["kpis"]} for d in result["departments"]}
    idx = {m: result["months"].index(m) for m in [*window, latest]}
    yellow = PatternFill("solid", fgColor="FFF59D")
    grey = PatternFill("solid", fgColor="EEEEEE")
    head = PatternFill("solid", fgColor="1D2C52")
    bold = Font(bold=True)
    label = lambda m: f"{_month_label(m)} {m[:4]}"            # noqa: E731
    baseline_head = f"Baseline ({basis})"
    latest_head = f"Latest ({label(latest)})"

    wb = Workbook()
    ins = wb.active
    ins.title = "Instructions"
    lines = [
        ("KOC KPI targets", True),
        ("", False),
        ("One tab per department. For each KPI, type the target you agree to in the yellow 'Agreed target' column.", False),
        ("Targets are per month. Counts and ₹ amounts add up over longer periods; rates and averages don't.", False),
        ("Percentages: type 45% (or 0.45). '45' is read as 45%.", False),
        ("'Allowed margin % for Watch': how far short of target still counts as Watch instead of Off track (default 10).", False),
        (f"'{baseline_head}' is the average of the three month columns before it, used until an agreed target is set.", False),
        (f"'{latest_head}' is the latest month, for reference; it is not part of the baseline.", False),
        (f"'{KEY_HEAD}': type Y for at most {MAX_PRIORITY} KPIs per department that matter most. They are listed "
         "first on the dashboard and in the email; scores are not affected.", False),
        ("Leave 'Agreed target' empty to keep the baseline. Don't change the KPI names or the tab layout.", False),
        ("KPIs under 'For information' are shown on the dashboard but not scored, so they need no target.", False),
        ("A few KPIs aren't scored yet but still ask for a number (see Notes): e.g. Ad Spend asks for the monthly ad "
         "budget. They are scored once that number is agreed.", False),
        ("", False),
        (f"Baseline months: {', '.join(label(m) for m in window)}. Latest month: {label(latest)}. "
         f"Generated {date.today().isoformat()}.", False),
    ]
    for r, (txt, b) in enumerate(lines, 1):
        ins.cell(r, 1, txt).font = Font(bold=b, size=14 if r == 1 else 11)
    ins.column_dimensions["A"].width = 120

    used: set[str] = {"Instructions"}
    cols = HEADERS + [label(m) for m in window] + [latest_head, baseline_head] + TAIL
    col = {h: c for c, h in enumerate(cols, 1)}
    value_cols = range(len(HEADERS) + 1, col[baseline_head] + 2)      # months, latest, baseline, agreed
    for d in config.departments:
        ws = wb.create_sheet(_sheet_title(d.name, used))
        ws.cell(1, 1, "Department").font = bold
        ws.cell(1, 2, d.name).font = Font(bold=True, size=13)
        ws.cell(2, 1, "Power BI report")
        ws.cell(2, 2, d.report)
        ws.cell(3, 1, "Owner")
        ws.cell(3, 2, d.owner)
        hr = 5
        for c, h in enumerate(cols, 1):
            cell = ws.cell(hr, c, h)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = head
            cell.alignment = Alignment(wrap_text=True, vertical="center")
        recs = by_dept.get(d.name, {})
        shown = [k for k in d.kpis if not k.hidden]
        scored_ks = [k for k in shown if wants_target(k)]
        info_ks = [k for k in shown if not wants_target(k)]

        def row(r: int, k: KPI, scored: bool) -> None:
            vals = (recs.get(k.name) or {}).get("values") or []
            at = lambda m: vals[idx[m]] if idx[m] < len(vals) else None   # noqa: E731
            direction = {"higher": "Higher", "lower": "Lower", "neutral": "Neither"}[k.direction]
            data = [k.name, k.page, direction, FORMAT_NAMES[k.format]]
            data += [at(m) for m in window] + [at(latest)]
            baseline = k.target if k.target_source == "baseline" else None
            agreed = k.target if k.target_source == "agreed" else None
            note = k.note
            if k.ask_target and not scorable(k):
                note = f"PLEASE PROVIDE: {k.ask_target}. Not scored until then ({not_scored_why(k)}). {note}".strip()
            elif not scored:
                note = f"Not scored ({not_scored_why(k)}). {note}".strip()
            if baseline is not None and k.target_basis and k.target_basis != basis:
                note = f"Baseline is the {k.target_basis} (months with data). {note}".strip()
            data += [baseline, agreed, k.warn_pct if scored else None, "Y" if k.priority else None, d.owner, note]
            for c, v in enumerate(data, 1):
                cell = ws.cell(r, c, v)
                if c in value_cols and isinstance(v, (int, float)):
                    cell.number_format = _numfmt(k.format)
            ws.cell(r, col[KEY_HEAD]).fill = yellow
            ws.cell(r, col[KEY_HEAD]).alignment = Alignment(horizontal="center")
            ag = ws.cell(r, col["Agreed target"])
            if scored:
                ag.fill = yellow
                ag.number_format = _numfmt(k.format)
            else:
                for c in range(1, len(cols) + 1):
                    if c != col[KEY_HEAD]:
                        ws.cell(r, c).fill = grey

        r = hr + 1
        for k in scored_ks:
            row(r, k, True)
            r += 1
        if info_ks:
            r += 1
            ws.cell(r, 1, INFO_MARKER).font = bold
            r += 1
            for k in info_ks:
                row(r, k, False)
                r += 1
        widths = [34, 26, 12, 9] + [12] * len(window) + [14, 16, 14, 14, 12, 20, 60]
        for c, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(c)].width = w
        ws.freeze_panes = ws.cell(hr + 1, 2)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    return out


# ---------- reading the sheet back ----------
@dataclass
class Imported:
    dept: str
    kpi: str
    target: float | None
    warn_pct: float | None
    priority: bool | None = None      # None: unchanged; True / False: set / clear priority


def _number(v: Any, fmt: str) -> float:
    """A cell value as a number in the config's units; raises ValueError if it isn't one."""
    pct_text = False
    if isinstance(v, str):
        s = v.strip().replace(",", "").replace("₹", "").replace(" ", "")
        if s.endswith("%"):
            s, pct_text = s[:-1], True
        v = float(s)                                  # ValueError if not a number
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ValueError(f"not a number: {v!r}")
    v = float(v)
    if fmt == "percent" and (pct_text or v > 1):      # '45%' or 45 -> 0.45
        v = v / 100
    return v


def read_sheet(path: Path, config: Config) -> tuple[list[Imported], list[str]]:
    from openpyxl import load_workbook

    wb = load_workbook(path, data_only=True)
    depts = {d.name: d for d in config.departments}
    got, problems = [], []
    for ws in wb.worksheets:
        if ws.title == "Instructions":
            continue
        dname = ws.cell(1, 2).value
        d: Department | None = depts.get(str(dname).strip()) if dname else None
        if d is None:
            problems.append(f"tab '{ws.title}': unknown department {dname!r} in cell B1")
            continue
        header_row = next((r for r in range(1, 15) if ws.cell(r, 1).value == "KPI"), None)
        if header_row is None:
            problems.append(f"tab '{ws.title}': no header row starting with 'KPI'")
            continue
        heads = {str(ws.cell(header_row, c).value).strip(): c for c in range(1, ws.max_column + 1)
                 if ws.cell(header_row, c).value}
        if "Agreed target" not in heads or "Allowed margin % for Watch" not in heads:
            problems.append(f"tab '{ws.title}': 'Agreed target' / 'Allowed margin % for Watch' column missing")
            continue
        kpis = {k.name: k for k in d.kpis}
        key_col = next((c for h, c in heads.items() if h.startswith("Key KPI")), None)
        keys: dict[str, bool] = {}        # KPI -> Y on the sheet (only when the column exists)
        rows: dict[str, Imported] = {}
        info_section = False
        for r in range(header_row + 1, ws.max_row + 1):
            name = ws.cell(r, 1).value
            if name == INFO_MARKER:
                info_section = True   # not scored: any value typed here is reported, not used
                continue
            if not name:
                continue
            name = str(name).strip()
            where = f"{d.name} / {name} (tab '{ws.title}', row {r})"
            k = kpis.get(name)
            if k is None:
                problems.append(f"{where}: no such KPI in kpis.yaml")
                continue
            if key_col:
                raw_k = ws.cell(r, key_col).value
                flag = str(raw_k).strip().lower() if raw_k is not None else ""
                if flag in ("y", "yes", "x", "true", "1"):
                    keys[name] = True
                elif flag in ("", "n", "no", "false", "0"):
                    keys[name] = False
                else:
                    problems.append(f"{where}: Key KPI {raw_k!r} should be Y or empty, ignored")
            raw_t, raw_m = ws.cell(r, heads["Agreed target"]).value, ws.cell(r, heads["Allowed margin % for Watch"]).value
            target = margin = None
            if info_section or not wants_target(k):
                if raw_t not in (None, ""):
                    problems.append(f"{where}: not scored ({not_scored_why(k)}), target ignored")
                continue
            if raw_t not in (None, ""):
                try:
                    target = _number(raw_t, k.format)
                    if target == 0:
                        problems.append(f"{where}: a target of 0 can't be scored against, ignored")
                        target = None
                except ValueError:
                    problems.append(f"{where}: agreed target {raw_t!r} isn't a number")
            if raw_m not in (None, ""):
                try:
                    margin = _number(raw_m, "number")
                    if not 0 <= margin <= 100:
                        problems.append(f"{where}: margin {raw_m!r} must be between 0 and 100")
                        margin = None
                except ValueError:
                    problems.append(f"{where}: margin {raw_m!r} isn't a number")
            if margin is not None and margin == k.warn_pct:
                margin = None
            if target is not None or margin is not None:
                rows[name] = Imported(d.name, name, target, margin)
        chosen = [n for n, v in keys.items() if v]
        if len(chosen) > MAX_PRIORITY:
            problems.append(f"{d.name} (tab '{ws.title}'): {len(chosen)} Key KPIs marked Y ({', '.join(chosen)}); "
                            f"at most {MAX_PRIORITY}, so the Key KPIs were left unchanged")
            keys = {}
        for name, flag in keys.items():
            if flag != kpis[name].priority:
                rows.setdefault(name, Imported(d.name, name, None, None)).priority = flag
        order = [k.name for k in d.kpis]
        got += sorted(rows.values(), key=lambda i: order.index(i.kpi))
    return got, problems


def apply_import(text: str, config: Config, items: list[Imported], today: date | None = None) -> str:
    kpis = {(d.name, k.name): k for d in config.departments for k in d.kpis}
    when = (today or date.today()).isoformat()
    for it in items:
        k = kpis[(it.dept, it.kpi)]
        fields: dict[str, Any] = {}
        if it.target is not None:
            fields.update(target=round_target(it.target, k.format) if k.format == "percent" else it.target,
                          target_source="agreed", target_basis=f"agreed via targets sheet {when}")
        if it.warn_pct is not None:
            fields["warn_pct"] = it.warn_pct
        if it.priority is not None:
            fields["priority"] = True if it.priority else None     # cleared: the line is removed
        text = set_kpi_fields(text, it.dept, it.kpi, fields)
    return text
