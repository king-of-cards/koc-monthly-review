"""Check kpis.yaml against discovery.json: every page, measure, table and column must exist."""
from __future__ import annotations

from ..config import Config, Department, Filter, normalize_name, parse_colref


def _report_index(discovery: dict) -> dict[str, dict]:
    return {normalize_name(r["report_name"]): r for r in discovery.get("reports", [])}


class _Model:
    def __init__(self, r: dict):
        self.pages = {normalize_name(p["display_name"] or "") for p in r.get("pages", [])}
        self.all_pages = [p["display_name"] for p in sorted(r.get("pages", []), key=lambda p: p.get("order") or 0)]
        self.measures = {m["name"] for m in r.get("measures", [])}
        self.columns = {(c["table"], c["name"]) for c in r.get("columns", [])}
        self.tables = {t["name"] for t in r.get("tables", [])}


def _check_colref(m: _Model, ref: str, what: str) -> list[str]:
    table, column = parse_colref(ref)
    if table not in m.tables:
        return [f"{what}: table '{table}' not in the dataset"]
    if (table, column) not in m.columns:
        return [f"{what}: column '{table}[{column}]' not in the dataset"]
    return []


def _check_filters(m: _Model, filters: list[Filter], what: str) -> list[str]:
    return [p for f in filters for p in _check_colref(m, f.column, f"{what} filter")]


def check_department(d: Department, r: dict) -> list[str]:
    m, out = _Model(r), []
    for k in d.kpis:
        what = f"{d.name} / {k.name}"
        if k.page and normalize_name(k.page) not in m.pages:
            out.append(f"{what}: page '{k.page}' not in the report")
        if k.measure and k.measure not in m.measures:
            out.append(f"{what}: measure '{k.measure}' not in the dataset")
        if k.column:
            if k.column.table not in m.tables:
                out.append(f"{what}: table '{k.column.table}' not in the dataset")
            elif k.column.column and (k.column.table, k.column.column) not in m.columns:
                out.append(f"{what}: column '{k.column.table}[{k.column.column}]' not in the dataset")
        if k.date_column:
            out += _check_colref(m, k.date_column, f"{what} date_column")
        out += _check_filters(m, k.filters, what)
    for b in d.breakdowns:
        what = f"{d.name} / breakdown {b.name}"
        if normalize_name(b.page) not in m.pages:
            out.append(f"{what}: page '{b.page}' not in the report")
        if b.measure and b.measure not in m.measures:
            out.append(f"{what}: measure '{b.measure}' not in the dataset")
        out += _check_colref(m, b.by, f"{what} by")
        if b.date_column:
            out += _check_colref(m, b.date_column, f"{what} date_column")
        out += _check_filters(m, b.filters, what)
    for sg in d.segments:
        what = f"{d.name} / segment {sg.name}"
        if normalize_name(sg.page) not in m.pages:
            out.append(f"{what}: page '{sg.page}' not in the report")
        out += _check_colref(m, sg.by, f"{what} by")
        if sg.date_column:
            out += _check_colref(m, sg.date_column, f"{what} date_column")
        for c in sg.columns:
            cw = f"{what} / {c.name}"
            if c.measure and c.measure not in m.measures:
                out.append(f"{cw}: measure '{c.measure}' not in the dataset")
            if c.column:
                if c.column.table not in m.tables:
                    out.append(f"{cw}: table '{c.column.table}' not in the dataset")
                elif c.column.column and (c.column.table, c.column.column) not in m.columns:
                    out.append(f"{cw}: column '{c.column.table}[{c.column.column}]' not in the dataset")
            out += _check_filters(m, c.filters, cw)
    for n in d.page_notes:
        if normalize_name(n.page) not in m.pages:
            out.append(f"{d.name}: page note for unknown page '{n.page}'")
    covered = {normalize_name(p) for p in d.pages}
    for p in m.all_pages:
        if normalize_name(p) not in covered:
            out.append(f"{d.name}: page '{p}' has no KPI, breakdown or note")
    return out


def check_config(config: Config, discovery: dict) -> list[str]:
    """Problems found; empty when kpis.yaml matches the workspace."""
    idx, out = _report_index(discovery), []
    for d in config.departments:
        r = idx.get(normalize_name(d.report))
        if r is None or not r.get("found", True):
            out.append(f"{d.name}: report '{d.report}' not in discovery.json (run discover)")
            continue
        out += check_department(d, r)
    return out
