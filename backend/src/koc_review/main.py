"""Command line entry point.

  python -m koc_review check            validate config/kpis.yaml
  python -m koc_review sample           render the dashboard from the dev sample (random numbers)
  python -m koc_review analyze          status table for a period, from the latest fetch
        [--fetch FILE | --sample] [--from YYYY-MM] [--to YYYY-MM] [--compare prev|ly|target|custom]
        [--custom-from YYYY-MM --custom-to YYYY-MM]
  python -m koc_review render           dashboard HTML from the latest fetch -> output/reports/
  python -m koc_review targets --baseline --end 2026-10   baseline targets (avg of 3 months) -> kpis.yaml
  python -m koc_review targets --sheet  targets sheet for department heads -> output/targets/
  python -m koc_review targets --import FILE   agreed targets from the filled-in sheet -> kpis.yaml
  python -m koc_review run [--month YYYY-MM] [--dry-run] [--no-email]   the whole monthly run (exit 0/1/2)
  python -m koc_review history          list runs (output/history/koc_review.db): month, status, score
  python -m koc_review make-sample      rebuild frontend/src/sample-data.json from a fetch, numbers randomised
  python -m koc_review login            sign in to Power BI (device code, cached afterwards)
  python -m koc_review discover         reports, pages, measures -> output/discovery/
  python -m koc_review fetch --months 25 --end 2026-11   monthly KPI values -> output/fetch/

(`koc-review ...` works too where pip's .exe launchers aren't blocked.)
"""
from __future__ import annotations

import argparse
import json
import sys

from pathlib import Path

from .config import load_config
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
    print(f"  {sum(k.verified for k in shown)} verified against Power BI")
    key = {d.name: [k.name for k in d.kpis if k.priority] for d in cfg.departments}
    if any(key.values()):
        print(f"  key KPIs (priority, max 3 per department): "
              + "; ".join(f"{d}: {', '.join(ks)}" for d, ks in key.items() if ks))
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


def _fetch_file(arg: str | None) -> Path:
    from .powerbi.fetch import FETCH_DIR
    if arg:
        return Path(arg)
    files = sorted(FETCH_DIR.glob("[0-9][0-9][0-9][0-9]-[0-9][0-9].json"))
    if not files:
        raise FileNotFoundError(f"No fetch output in {FETCH_DIR}. Run: python -m koc_review fetch")
    return files[-1]


def _load_data(args: argparse.Namespace) -> dict:
    """Dashboard data object from the dev sample or a fetch file."""
    if getattr(args, "sample", False):
        return json.loads(SAMPLE_DATA_FILE.read_text(encoding="utf-8"))
    from .analysis.dashboard import build_dashboard_data
    result = json.loads(_fetch_file(args.fetch).read_text(encoding="utf-8"))
    return build_dashboard_data(result, load_config())


def _month_index(data: dict, key: str | None, default: int) -> int:
    if key is None:
        return default
    if key not in data["month_keys"]:
        raise ValueError(f"{key} is not in the data ({data['month_keys'][0]} to {data['month_keys'][-1]})")
    return data["month_keys"].index(key)


def cmd_analyze(args: argparse.Namespace) -> int:
    from .analysis.period import analyze_period
    from .analysis.text import format_period

    try:
        data = _load_data(args)
        b = _month_index(data, args.to, data["default"]["to"])
        a = _month_index(data, args.from_, b)
        custom = None
        if args.compare == "custom":
            if not (args.custom_from and args.custom_to):
                raise ValueError("--compare custom needs --custom-from and --custom-to")
            custom = (_month_index(data, args.custom_from, 0), _month_index(data, args.custom_to, 0))
        if a > b:
            raise ValueError("--from is after --to")
    except (OSError, ValueError) as e:
        print(e, file=sys.stderr)
        return 2
    print(format_period(data, analyze_period(data, a, b, args.compare, custom)))
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    try:
        src = _fetch_file(args.fetch)
        args.fetch = str(src)
        data = _load_data(args)
        from .settings import report_pilot
        data["pilot"] = report_pilot()
        out = OUTPUT_DIR / "reports" / (args.out or f"{src.stem}-dashboard.html")
        render_dashboard(data, out)
    except (OSError, ValueError) as e:
        print(e, file=sys.stderr)
        return 1
    print(f"Dashboard for {data['month_label']} written to {out}")
    return 0


def cmd_targets(args: argparse.Namespace) -> int:
    from . import targets as T
    from .paths import CONFIG_FILE

    cfg = load_config()
    if args.import_file:
        items, problems = T.read_sheet(Path(args.import_file), cfg)
        text = T.apply_import(CONFIG_FILE.read_text(encoding="utf-8"), cfg, items)
        CONFIG_FILE.write_text(text, encoding="utf-8")
        load_config()  # the edited file must still load
        for it in items:
            parts = ([f"target {it.target:g}"] if it.target is not None else []) + \
                    ([f"margin {it.warn_pct:g}%"] if it.warn_pct is not None else []) + \
                    ([{True: "key KPI", False: "no longer a key KPI"}[it.priority]] if it.priority is not None else [])
            k = next(d for d in cfg.departments if d.name == it.dept).kpi(it.kpi)
            later = "" if T.scorable(k) or it.target is None else \
                f"  (saved; still not scored: {T.not_scored_why(k)} - switch it on in kpis.yaml)"
            print(f"  {it.dept} / {it.kpi}: {', '.join(parts)}{later}")
        print(f"Imported {len(items)} KPI(s) into {CONFIG_FILE} (targets: target_source agreed; Key KPI? -> priority)")
        for p in problems:
            print(f"  ! {p}")
        return 1 if problems else 0
    try:
        result = json.loads(_fetch_file(args.fetch).read_text(encoding="utf-8"))
    except OSError as e:
        print(e, file=sys.stderr)
        return 1
    if args.sheet:
        try:
            out = T.write_sheet(cfg, result, end=args.end)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        except PermissionError as e:
            print(f"Can't write {e.filename}: it is probably open in Excel. Close it and run this again.",
                  file=sys.stderr)
            return 1
        print(f"Targets sheet written to {out}")
        return 0
    if not args.baseline:
        print("Use --baseline, --sheet or --import FILE", file=sys.stderr)
        return 2
    end = args.end or result["months"][-2]
    try:
        bases = T.compute_baselines(cfg, result, end)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    text, written, kept = T.apply_baselines(CONFIG_FILE.read_text(encoding="utf-8"), cfg, bases)
    text, removed = T.clear_stale_baselines(text, cfg)
    CONFIG_FILE.write_text(text, encoding="utf-8")
    load_config()
    from .powerbi.fetch import fmt_value
    fmts = {(d.name, k.name): k.format for d in cfg.departments for k in d.kpis}
    for b in written:
        print(f"  {b.dept} / {b.kpi}: {fmt_value(b.target, fmts[(b.dept, b.kpi)])} ({b.basis})")
    print(f"Baseline targets written for {len(written)} KPI(s) into {CONFIG_FILE}")
    for b in kept:
        print(f"  kept agreed target: {b.dept} / {b.kpi}")
    for name in removed:
        print(f"  removed baseline target (no longer scored): {name}")
    skipped = [b for b in bases if b.skipped]
    if skipped:
        print(f"Skipped {len(skipped)} KPI(s):")
        for b in skipped:
            print(f"  - {b.dept} / {b.kpi}: {b.skipped}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    from .delivery.run import run_monthly
    from .powerbi.fetch import last_full_month

    month = args.month or last_full_month()
    try:
        rr = run_monthly(month, dry_run=args.dry_run, no_email=args.no_email)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    print(f"\nRun {rr.run_id}: {month} {rr.status}" + (f", overall health {rr.score}/100" if rr.score is not None else ""))
    for p in rr.problems:
        print(f"  ! {p}")
    for label, path in (("Dashboard", rr.dashboard), ("Snapshot", rr.snapshot), ("Log", rr.log_file)):
        if path:
            print(f"  {label}: {path}")
    for e in rr.emails:
        print(f"  Email: {e}")
    return rr.code


def cmd_history(_: argparse.Namespace) -> int:
    from .delivery.history import format_runs, list_runs
    print(format_runs(list_runs()))
    return 0


def cmd_make_sample(args: argparse.Namespace) -> int:
    from .analysis.sample_data import make_sample

    try:
        result = json.loads(_fetch_file(args.fetch).read_text(encoding="utf-8"))
    except OSError as e:
        print(e, file=sys.stderr)
        return 1
    data = make_sample(result, load_config(), args.seed)
    SAMPLE_DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"Sample data (random numbers, real structure) written to {SAMPLE_DATA_FILE}")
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
    a = sub.add_parser("analyze", help="compare, rate and score every KPI for a period")
    src = a.add_mutually_exclusive_group()
    src.add_argument("--fetch", help="fetch output file (default: the latest in output/fetch)")
    src.add_argument("--sample", action="store_true", help="use frontend/src/sample-data.json")
    a.add_argument("--from", dest="from_", help="first month, YYYY-MM (default: same as --to)")
    a.add_argument("--to", help="last month, YYYY-MM (default: the last month with data)")
    a.add_argument("--compare", choices=("prev", "ly", "target", "custom"), default="prev")
    a.add_argument("--custom-from")
    a.add_argument("--custom-to")
    a.set_defaults(fn=cmd_analyze)
    r = sub.add_parser("render", help="dashboard HTML from a fetch -> output/reports/")
    r.add_argument("--fetch", help="fetch output file (default: the latest in output/fetch)")
    r.add_argument("--out", help="file name in output/reports (default: <month>-dashboard.html)")
    r.set_defaults(fn=cmd_render)
    t = sub.add_parser("targets", help="baseline targets, the targets sheet, or import agreed targets")
    t.add_argument("--baseline", action="store_true", help="write baseline targets (avg of 3 months up to --end)")
    t.add_argument("--end", help="last month of the baseline window, YYYY-MM (default: the month before the fetch end)")
    t.add_argument("--sheet", action="store_true", help="write output/targets/KOC_KPI_Targets.xlsx")
    t.add_argument("--import", dest="import_file", metavar="XLSX", help="read agreed targets from a filled-in sheet")
    t.add_argument("--fetch", help="fetch output file (default: the latest in output/fetch)")
    t.set_defaults(fn=cmd_targets)
    rn = sub.add_parser("run", help="the monthly run: fetch, analyze, feedback, dashboard, history, email")
    rn.add_argument("--month", help="YYYY-MM (default: the previous calendar month)")
    rn.add_argument("--dry-run", action="store_true", help="write the emails to output/email/*.eml instead of sending")
    rn.add_argument("--no-email", action="store_true", help="skip email")
    rn.set_defaults(fn=cmd_run)
    sub.add_parser("history", help="list monthly runs: month, status, overall score").set_defaults(fn=cmd_history)
    m = sub.add_parser("make-sample", help="rebuild the dev sample from a fetch, numbers randomised")
    m.add_argument("--fetch", help="fetch output file (default: the latest in output/fetch)")
    m.add_argument("--seed", type=int, default=7)
    m.set_defaults(fn=cmd_make_sample)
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
