"""Discovery: what's in the workspace, so KPIs in kpis.yaml can be mapped to real measures.

For each configured report: id, pages, dataset, measures (with DAX), tables and columns.
A failure on one report is recorded in its "errors" and the others carry on.
Results: backend/output/discovery/discovery.json + discovery.md.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import Config, normalize_name
from ..paths import DISCOVERY_DIR
from .client import PowerBIClient, PowerBIError

MEASURES_DAX = "EVALUATE INFO.VIEW.MEASURES()"
MEASURES_FALLBACK_DAX = "EVALUATE INFO.MEASURES()"
TABLES_FALLBACK_DAX = "EVALUATE INFO.TABLES()"   # to name TableIDs from INFO.MEASURES()
TABLES_DAX = "EVALUATE INFO.VIEW.TABLES()"
COLUMNS_DAX = "EVALUATE INFO.VIEW.COLUMNS()"


@dataclass
class ReportDiscovery:
    department: str
    report_name: str                    # as configured in kpis.yaml
    found: bool = False
    matched_name: str | None = None     # actual name in the workspace, if matched loosely
    report_id: str | None = None
    web_url: str | None = None
    dataset_id: str | None = None
    dataset_name: str | None = None
    pages: list[dict] = field(default_factory=list)
    measures: list[dict] = field(default_factory=list)
    measures_source: str | None = None  # which DAX query produced the measures
    tables: list[dict] = field(default_factory=list)
    columns: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)   # warnings, e.g. loose name match
    errors: list[str] = field(default_factory=list)


_norm = normalize_name  # ignore case and extra spaces when comparing report names


def _pick(row: dict, *keys: str) -> Any:
    for k in keys:
        if k in row and row[k] is not None:
            return row[k]
    return None


def _measures_view(rows: list[dict]) -> list[dict]:
    return [{
        "name": _pick(r, "Name"), "table": _pick(r, "Table"),
        "expression": _pick(r, "Expression"), "format_string": _pick(r, "FormatString"),
        "display_folder": _pick(r, "DisplayFolder"), "is_hidden": _pick(r, "IsHidden"),
    } for r in rows]


def _measures_fallback(rows: list[dict], table_names: dict) -> list[dict]:
    return [{
        "name": _pick(r, "Name"),
        "table": table_names.get(_pick(r, "TableID"), _pick(r, "TableID")),
        "expression": _pick(r, "Expression"), "format_string": _pick(r, "FormatString"),
        "display_folder": _pick(r, "DisplayFolder"), "is_hidden": _pick(r, "IsHidden"),
    } for r in rows]


class _DatasetInfo:
    """Measures / tables / columns of one dataset, fetched once even if several reports share it."""

    def __init__(self, client: PowerBIClient, workspace_id: str):
        self.client, self.ws = client, workspace_id
        self._cache: dict[str, dict] = {}

    def get(self, dataset_id: str, dataset_name: str) -> dict:
        if dataset_id not in self._cache:
            self._cache[dataset_id] = self._fetch(dataset_id, dataset_name)
        return self._cache[dataset_id]

    def _q(self, dataset_id: str, name: str, dax: str) -> list[dict]:
        return self.client.execute_query(self.ws, dataset_id, dax, dataset_name=name)

    def _fetch(self, dataset_id: str, name: str) -> dict:
        out: dict[str, Any] = {"measures": [], "measures_source": None, "tables": [], "columns": [],
                               "errors": []}
        try:
            out["measures"] = _measures_view(self._q(dataset_id, name, MEASURES_DAX))
            out["measures_source"] = "INFO.VIEW.MEASURES()"
        except PowerBIError as first:
            try:
                rows = self._q(dataset_id, name, MEASURES_FALLBACK_DAX)
                try:
                    tables = {_pick(t, "ID"): _pick(t, "Name")
                              for t in self._q(dataset_id, name, TABLES_FALLBACK_DAX)}
                except PowerBIError:
                    tables = {}
                out["measures"] = _measures_fallback(rows, tables)
                out["measures_source"] = "INFO.MEASURES()"
            except PowerBIError as second:
                out["errors"] += [f"measures (INFO.VIEW.MEASURES): {first}",
                                  f"measures (INFO.MEASURES fallback): {second}"]
        try:
            out["tables"] = [{"name": _pick(r, "Name"), "description": _pick(r, "Description"),
                              "is_hidden": _pick(r, "IsHidden")}
                             for r in self._q(dataset_id, name, TABLES_DAX)]
        except PowerBIError as e:
            out["errors"].append(f"tables: {e}")
        try:
            out["columns"] = [{"table": _pick(r, "Table"), "name": _pick(r, "Name"),
                               "data_type": _pick(r, "DataType"), "is_hidden": _pick(r, "IsHidden")}
                              for r in self._q(dataset_id, name, COLUMNS_DAX)]
        except PowerBIError as e:
            out["errors"].append(f"columns: {e}")
        return out


def _match(wanted: str, reports: list[dict]) -> tuple[dict | None, str | None]:
    """(report, note). Exact name first, then ignoring case and extra spaces."""
    exact = [r for r in reports if r.get("name") == wanted]
    loose = exact or [r for r in reports if _norm(r.get("name", "")) == _norm(wanted)]
    if not loose:
        return None, None
    note = None
    if len(loose) > 1:
        note = f"{len(loose)} reports named '{wanted}' in the workspace; used id {loose[0].get('id')}"
    elif not exact:
        note = f"matched '{loose[0].get('name')}' ignoring case/spacing"
    return loose[0], note


def discover(client: PowerBIClient, workspace_id: str, config: Config) -> dict:
    """Never raises for a single report's problem; only if the workspace can't be listed."""
    reports = client.list_reports(workspace_id)
    result: dict[str, Any] = {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "workspace_id": workspace_id,
        "workspace_errors": [],
    }
    try:
        datasets = {d["id"]: d for d in client.list_datasets(workspace_id)}
    except PowerBIError as e:
        datasets = {}
        result["workspace_errors"].append(f"datasets: {e}")

    ds_info = _DatasetInfo(client, workspace_id)
    used_ids: set[str] = set()
    found: list[ReportDiscovery] = []
    for dept in config.departments:
        rd = ReportDiscovery(dept.name, dept.report)
        found.append(rd)
        try:
            report, note = _match(dept.report, reports)
            if report is None:
                rd.errors.append(f"report '{dept.report}' not found in the workspace")
                continue
            rd.found = True
            rd.report_id, rd.web_url = report.get("id"), report.get("webUrl")
            used_ids.add(rd.report_id)
            if note:
                rd.matched_name = report.get("name")
                rd.notes.append(note)
            try:
                rd.pages = [{"name": p.get("name"), "display_name": p.get("displayName"),
                             "order": p.get("order")}
                            for p in client.report_pages(workspace_id, rd.report_id, dept.report)]
            except PowerBIError as e:
                rd.errors.append(f"pages: {e}")
            rd.dataset_id = report.get("datasetId")
            if not rd.dataset_id:
                rd.errors.append("report has no datasetId (paginated report or dataset in another workspace?)")
                continue
            rd.dataset_name = (datasets.get(rd.dataset_id) or {}).get("name")
            if rd.dataset_id not in datasets and datasets:
                rd.errors.append(f"dataset {rd.dataset_id} isn't in this workspace's dataset list "
                                 "(shared from another workspace?)")
            info = ds_info.get(rd.dataset_id, rd.dataset_name or "")
            rd.measures, rd.measures_source = info["measures"], info["measures_source"]
            rd.tables, rd.columns = info["tables"], info["columns"]
            rd.errors += info["errors"]
        except Exception as e:  # noqa: BLE001 - one report must not stop the others
            rd.errors.append(f"unexpected error: {type(e).__name__}: {e}")

    excluded = {_norm(x) for x in config.excluded_reports}

    def is_excluded(r: dict) -> bool:
        return _norm(r.get("name", "")) in excluded

    result["reports"] = [asdict(r) for r in found]
    result["excluded"] = sorted(r["name"] for r in reports if is_excluded(r))
    result["not_configured"] = sorted(r["name"] for r in reports
                                      if r.get("id") not in used_ids and not is_excluded(r))
    return result


# ---------- output ----------
def _cell(v: Any, limit: int = 0) -> str:
    s = "" if v is None else re.sub(r"\s+", " ", str(v)).strip()
    if limit and len(s) > limit:
        s = s[:limit - 1] + "…"
    return s.replace("|", "\\|")


def to_markdown(result: dict) -> str:
    out = ["# Power BI discovery", "",
           f"Workspace `{result['workspace_id']}` · generated {result['generated']}", ""]
    out += ["| Department | Report | Found | Pages | Measures | Tables | Errors |",
            "|---|---|---|---:|---:|---:|---:|"]
    for r in result["reports"]:
        out.append(f"| {_cell(r['department'])} | {_cell(r['report_name'])} | {'yes' if r['found'] else '**no**'} "
                   f"| {len(r['pages'])} | {len(r['measures'])} | {len(r['tables'])} | {len(r['errors'])} |")
    for e in result.get("workspace_errors", []):
        out += ["", f"- Workspace error: {_cell(e)}"]
    out += ["", "Not configured (in the workspace but not in kpis.yaml): "
            + (", ".join(result["not_configured"]) or "none"),
            "", "Excluded (settings.excluded_reports): " + (", ".join(result["excluded"]) or "none"), ""]

    for r in result["reports"]:
        out += [f"## {r['department']} — {r['report_name']}", ""]
        if r.get("matched_name"):
            out.append(f"- Workspace name: {r['matched_name']}")
        out += [f"- Report id: `{r['report_id'] or '-'}`",
                f"- Dataset: {r['dataset_name'] or '-'} (`{r['dataset_id'] or '-'}`)",
                f"- Measures from: {r['measures_source'] or '-'}", ""]
        if r.get("notes"):
            out += ["**Notes**", ""] + [f"- {_cell(n)}" for n in r["notes"]] + [""]
        if r["errors"]:
            out += ["**Errors**", ""] + [f"- {_cell(e)}" for e in r["errors"]] + [""]
        if r["pages"]:
            out += ["### Pages", "", "| # | Display name | Name |", "|---:|---|---|"]
            out += [f"| {_cell(p['order'])} | {_cell(p['display_name'])} | `{_cell(p['name'])}` |"
                    for p in r["pages"]] + [""]
        if r["measures"]:
            out += ["### Measures", "", "| Table | Measure | Format | Expression |", "|---|---|---|---|"]
            for m in sorted(r["measures"], key=lambda m: (str(m["table"]), str(m["name"]))):
                expr = _cell(m["expression"], 200)
                out.append(f"| {_cell(m['table'])} | {_cell(m['name'])} | {_cell(m['format_string'])} | "
                           + (f"`{expr}`" if expr else "") + " |")
            out += ["", "_Expressions are shortened to 200 characters; full text in discovery.json._", ""]
        if r["tables"]:
            cols: dict[str, list[str]] = {}
            for c in r["columns"]:
                cols.setdefault(str(c["table"]), []).append(str(c["name"]))
            out += ["### Tables and columns", ""]
            for t in r["tables"]:
                names = cols.get(str(t["name"]), [])
                out.append(f"- **{_cell(t['name'])}** ({len(names)}): {_cell(', '.join(names))}")
            out.append("")
    return "\n".join(out).rstrip() + "\n"


def save(result: dict, out_dir: Path = DISCOVERY_DIR) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    j, m = out_dir / "discovery.json", out_dir / "discovery.md"
    j.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    m.write_text(to_markdown(result), encoding="utf-8")
    return j, m
