"""Command line entry point.

  python -m koc_review check            validate config/kpis.yaml
  python -m koc_review sample           render the dashboard from the demo sample data
  python -m koc_review analyze --sample status table per department from the demo data

(`koc-review ...` works too where pip's .exe launchers aren't blocked.)
"""
from __future__ import annotations

import argparse
import json
import sys

from .config import load_config
from .paths import OUTPUT_DIR, SAMPLE_DATA_FILE
from .render.dashboard import render_dashboard


def cmd_check(_: argparse.Namespace) -> int:
    cfg = load_config()
    n = sum(len(d.kpis) for d in cfg.departments)
    no_target = [f"{d.name} / {k.name}" for d in cfg.departments for k in d.kpis if k.target is None]
    no_measure = sum(1 for d in cfg.departments for k in d.kpis if not k.measure)
    print(f"OK: {len(cfg.departments)} departments, {n} KPIs")
    if no_target:
        print(f"  {len(no_target)} KPI(s) without a target: " + ", ".join(no_target))
    if no_measure:
        print(f"  {no_measure} KPI(s) not yet mapped to a Power BI measure")
    return 0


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
    report = analyze(load_config(), trends_from_data(data))
    print(format_report(report, data.get("months_full", [None])[-1] or "Sample data"))
    return 0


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
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
