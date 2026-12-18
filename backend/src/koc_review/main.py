"""Command line entry point.

  python -m koc_review check            validate config/kpis.yaml
  python -m koc_review sample           render the dashboard from the demo sample data
  python -m koc_review analyze --sample status table per department from the demo data
  python -m koc_review login            sign in to Power BI (device code, cached afterwards)
  python -m koc_review discover         reports, pages, measures -> output/discovery/
  python -m koc_review fetch --months 25 --end 2026-11   monthly KPI values -> output/fetch/

(`koc-review ...` works too where pip's .exe launchers aren't blocked.)
"""
from __future__ import annotations

import argparse
import json
import sys

from .config import config_from_dashboard_data, load_config
from .paths import OUTPUT_DIR, SAMPLE_DATA_FILE
from .render.dashboard import render_dashboard


def cmd_check(_: argparse.Namespace) -> int:
    from .paths import DISCOVERY_DIR
    from .powerbi.validate import check_config

    cfg = load_config()
    shown = [k for d in cfg.departments for k in d.kpis if not k.hidden]
    pages = sum(len(d.pages) for d in cfg.departments)
    breakdowns = sum(len(d.breakdowns) for d in cfg.departments)
    print(f"OK: {len(cfg.departments)} departments, {pages} pages, {len(shown)} KPIs "
          f"({sum(k.scored for k in shown)} scorable), {breakdowns} breakdowns")
    no_target = sum(1 for k in shown if k.scored and k.target is None)
    if no_target:
        print(f"  {no_target} scorable KPI(s) without a target yet (shown, not scored)")
    for label, items in (
            ("to confirm", [k.name for k in shown if k.confirm]),
            ("date column guessed", [k.name for k in shown if k.date_guessed]),
            ("no source yet", [k.name for k in shown if k.unavailable])):
        if items:
            print(f"  {len(items)} {label}: {', '.join(items)}")

    disc_file = DISCOVERY_DIR / "discovery.json"
    if not disc_file.exists():
        print("  (no discovery.json: run discover to check pages, measures and columns)")
        return 0
    problems = check_config(cfg, json.loads(disc_file.read_text(encoding="utf-8")))
    for p in problems:
        print(f"  ! {p}")
    print(f"  Checked against discovery.json: {'all names found' if not problems else f'{len(problems)} problem(s)'}")
    return 1 if problems else 0


def cmd_sample(args: argparse.Namespace) -> int:
    data = json.loads(SAMPLE_DATA_FILE.read_text(encoding="utf-8"))
    out = render_dashboard(data, OUTPUT_DIR / args.out)
    print(f"Dashboard written to {out}")
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    from .analysis import analyze
    from .analysis.report_text import format_report
    from .analysis.sample import load_sample_data, trends_from_data

    if not args.sample:
        print("Live Power BI data isn't wired up yet. Use: python -m koc_review analyze --sample",
              file=sys.stderr)
        return 2
    data = load_sample_data()
    report = analyze(config_from_dashboard_data(data), trends_from_data(data))
    print(format_report(report, data.get("months_full", [None])[-1] or "Sample data"))
    return 0


def cmd_login(_: argparse.Namespace) -> int:
    from .powerbi.auth import AuthError, login
    from .settings import load_powerbi_settings

    try:
        result = login(load_powerbi_settings())
    except AuthError as e:
        print(e, file=sys.stderr)
        return 1
    print(f"Logged in as {result.account}" + (" (saved login)" if result.from_cache else ""))
    return 0


def cmd_discover(_: argparse.Namespace) -> int:
    from .powerbi.auth import AuthError, get_token
    from .powerbi.client import PowerBIClient, PowerBIError
    from .powerbi.discover import discover, save
    from .settings import load_powerbi_settings

    settings = load_powerbi_settings()
    if not settings.workspace_id:
        print("Missing in .env: POWERBI_WORKSPACE_ID", file=sys.stderr)
        return 1
    client = PowerBIClient(lambda: get_token(settings))
    try:
        result = discover(client, settings.workspace_id, load_config())
    except (AuthError, PowerBIError) as e:
        print(e, file=sys.stderr)
        return 1
    json_path, md_path = save(result)

    failed = 0
    for r in result["reports"]:
        mark = "ERR" if r["errors"] else "OK "
        failed += bool(r["errors"])
        print(f"{mark} {r['department']:<20} {r['report_name']:<36} "
              f"{len(r['pages']):>2} pages {len(r['measures']):>3} measures {len(r['tables']):>2} tables")
        for e in r["errors"]:
            print(f"      ! {e}")
        for n in r.get("notes", []):
            print(f"      note: {n}")
    for e in result["workspace_errors"]:
        print(f"Workspace: ! {e}")
    print(f"Not configured: {', '.join(result['not_configured']) or 'none'}")
    print(f"Excluded:       {', '.join(result['excluded']) or 'none'}")
    print(f"\nSaved {json_path}\n      {md_path}")
    return 1 if failed or result["workspace_errors"] else 0


def cmd_fetch(args: argparse.Namespace) -> int:
    from .powerbi.auth import AuthError, get_token
    from .powerbi.client import PowerBIClient, PowerBIError
    from .powerbi.fetch import fetch, last_full_month, month_label, save
    from .settings import load_powerbi_settings

    settings = load_powerbi_settings()
    if not settings.workspace_id:
        print("Missing in .env: POWERBI_WORKSPACE_ID", file=sys.stderr)
        return 1
    end = args.end or last_full_month()
    client = PowerBIClient(lambda: get_token(settings))
    try:
        result = fetch(client, settings.workspace_id, load_config(), end, args.months)
    except (AuthError, PowerBIError, ValueError) as e:
        print(e, file=sys.stderr)
        return 1
    json_path, md_path = save(result)

    errors = 0
    for d in result["departments"]:
        ks = [k for k in d["kpis"] if not k["hidden"]]
        bad = [k for k in d["kpis"] if k["error"]] + [b for b in d["breakdowns"] if b["error"]]
        empty = [k for k in ks if not k["error"] and any(w.startswith(("no data", "blank in")) for w in k["warnings"])]
        errors += len(bad)
        print(f"{'ERR' if bad else 'OK '} {d['name']:<20} {len(ks):>2} KPIs  {len(bad)} errors  {len(empty)} blank")
        for x in bad:
            print(f"      ! {x['name']}: {x['error']}")
    print(f"\n{month_label(result['months'][0])} - {month_label(result['months'][-1])}"
          f"\nSaved {json_path}\n      {md_path}")
    return 1 if errors else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="koc-review")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="validate kpis.yaml").set_defaults(fn=cmd_check)
    s = sub.add_parser("sample", help="render dashboard from sample data")
    s.add_argument("--out", default="sample-dashboard.html")
    s.set_defaults(fn=cmd_sample)
    a = sub.add_parser("analyze", help="compare, rate and score every KPI")
    a.add_argument("--sample", action="store_true", help="use the demo data in frontend/src/sample-data.json")
    a.set_defaults(fn=cmd_analyze)
    sub.add_parser("login", help="sign in to Power BI (device code)").set_defaults(fn=cmd_login)
    sub.add_parser("discover", help="list reports, pages, datasets and measures in the workspace"
                   ).set_defaults(fn=cmd_discover)
    f = sub.add_parser("fetch", help="pull monthly KPI values from Power BI (read-only)")
    f.add_argument("--months", type=int, default=25, help="how many months, ending at --end (default 25)")
    f.add_argument("--end", help="last month, YYYY-MM (default: last full month)")
    f.set_defaults(fn=cmd_fetch)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
