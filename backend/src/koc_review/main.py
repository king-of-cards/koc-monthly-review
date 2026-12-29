"""Command line entry point.

  python -m koc_review check            validate config/kpis.yaml
  python -m koc_review sample           render the dashboard from the dev sample (random numbers)
  python -m koc_review analyze          trend table for a period (vs the month before), from the latest fetch
        [--fetch FILE | --sample] [--from YYYY-MM] [--to YYYY-MM] [--compare prev|ly|custom]
        [--custom-from YYYY-MM --custom-to YYYY-MM]
  python -m koc_review render           dashboard HTML from the latest fetch -> output/reports/
  python -m koc_review run [--month YYYY-MM] [--dry-run] [--no-email] [--reopen --by NAME]
                                        SYNC: the month's DRAFT, never published (exit 0/1/2)
  python -m koc_review approve --month YYYY-MM --by "<name or email>" [--yes] [--no-email]
        [--force --reason "<why>"]
                                        APPROVE the draft: locked, final report + PDF, published, emailed
  python -m koc_review status           each month: draft / approved, synced, approved by / at, URL
  python -m koc_review serve [--host 127.0.0.1] [--port 8085]   the admin web app (Sync / Review / Approve)
  python -m koc_review users create-admin --email <email> --name "<name>" [--temporary]
                                        the first admin (once): asks for a password, or prints a temporary one
  python -m koc_review users set-password --email <email> [--temporary]   emergency password reset
  python -m koc_review users list       who may use the admin page and the reports, with their roles
  python -m koc_review users sync-access   send the whole list to Cloudflare Access
  python -m koc_review schedule-tick    daily: syncs the previous month from the 3rd to the 10th, emails the admin
  python -m koc_review publish --month YYYY-MM   rebuild and upload the site (approved months only)
  python -m koc_review history          list runs (output/history/koc_review.db): month, status, Better/Steady/Worse
  python -m koc_review make-sample      rebuild frontend/src/sample-data.json from a fetch, numbers randomised
  python -m koc_review login            sign in to Power BI (device code, cached afterwards)
  python -m koc_review discover         reports, pages, measures -> output/discovery/
  python -m koc_review fetch --months 25 --end 2026-11   monthly KPI values -> output/fetch/
  python -m koc_review checks add --kpi <key> --month YYYY-MM --value <n> --source "<page / card>"
        [--read-on YYYY-MM-DD] [--tolerance-pct P] [--force]
                                        save a hand reading off the Power BI report: the number shows ✓
  python -m koc_review checks list      the saved hand readings and whether each still counts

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
    segments = sum(len(d.segments) for d in cfg.departments)
    print(f"OK: {len(cfg.departments)} departments, {pages} pages, {len(shown)} KPIs "
          f"({sum(k.judged for k in shown)} judged vs the month before), {breakdowns} breakdowns, "
          f"{segments} tables")
    print(f"  {sum(k.verified for k in shown)} verified against Power BI")
    key = {d.name: [k.name for k in d.kpis if k.priority] for d in cfg.departments}
    if any(key.values()):
        print(f"  key KPIs (priority, max 3 per department): "
              + "; ".join(f"{d}: {', '.join(ks)}" for d, ks in key.items() if ks))
    for label, items in (
            ("to confirm", [k.name for k in shown if k.confirm]),
            ("data housekeeping", [k.name for k in shown if k.housekeeping]),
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


def cmd_run(args: argparse.Namespace) -> int:
    from .delivery.run import run_monthly
    from .powerbi.fetch import last_full_month

    month = args.month or last_full_month()
    try:
        rr = run_monthly(month, dry_run=args.dry_run, no_email=args.no_email, reopen=args.reopen, by=args.by,
                         reason=args.reason)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    kind = "DRAFT" if rr.snapshot else "not saved"
    print(f"\nRun {rr.run_id}: {month} {rr.status} ({kind})" + (f", {rr.summary}" if rr.summary else ""))
    for p in rr.problems:
        print(f"  ! {p}")
    if rr.feedback_by:
        print(f"  Feedback written by: {rr.feedback_by}")
    for label, path in (("Draft report", rr.dashboard), ("Draft PDF", rr.pdf), ("Numbers to confirm", rr.confirm_file),
                        ("Reading list", rr.reading_list), ("Snapshot", rr.snapshot),
                        ("History database", rr.database), ("Log", rr.log_file)):
        if path:
            print(f"  {label}: {path}")
    for e in rr.emails:
        print(f"  Email: {e}")
    if rr.snapshot:
        print(f"  Not published. Review the draft, then: python -m koc_review approve --month {month} --by \"<name>\"")
    return rr.code


def cmd_approve(args: argparse.Namespace) -> int:
    from .delivery.approve import approve_month
    from .powerbi.fetch import month_list
    try:
        month_list(args.month, 1)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    return approve_month(args.month, args.by, yes=args.yes, no_email=args.no_email, force=args.force,
                         reason=args.reason).code


def cmd_serve(args: argparse.Namespace) -> int:
    """The admin web app (admin/app.py), behind Cloudflare Access; see docs/DEPLOY.md."""
    from .admin.auth import admin_settings
    from .settings import read_env
    env = read_env()
    s = admin_settings(env, args.host)
    if (s.dev_user or s.dev_skip_login) and args.host != "127.0.0.1":
        print("ADMIN_DEV_USER and ADMIN_DEV_SKIP_LOGIN only work with --host 127.0.0.1. Remove them from .env "
              "to serve on another address.", file=sys.stderr)
        return 2
    if s.skip_login:
        print(f"Local development: signed in as {s.dev_user} without a password, for requests from this computer "
              "(ADMIN_DEV_USER + ADMIN_DEV_SKIP_LOGIN). Never set these on the server.")
    elif s.dev_bypass:
        print(f"Local development: the Cloudflare check is skipped for requests from this computer (ADMIN_DEV_USER); "
              "the login page still applies. Never set ADMIN_DEV_USER on the server.")
    elif not s.configured:
        print("Cloudflare Access isn't set up (CF_ACCESS_TEAM_DOMAIN, CF_ACCESS_AUD): the password login is the only "
              "layer. Serve it over HTTPS only (the sign-in cookie is Secure).")
    try:
        import uvicorn
        from .admin.app import create_app
    except ImportError as e:
        print(f"The admin app needs FastAPI and uvicorn: python -m pip install -e . ({e})", file=sys.stderr)
        return 2
    print(f"Admin app: http://{args.host}:{args.port}/  (Ctrl+C to stop)")
    uvicorn.run(create_app(env, bind_host=args.host), host=args.host, port=args.port, log_level="info",
                proxy_headers=False, server_header=False)
    return 0


def cmd_schedule_tick(args: argparse.Namespace) -> int:
    from datetime import date
    from .delivery.schedule import tick
    today = date.fromisoformat(args.date) if args.date else None
    return tick(today, dry_run=args.dry_run).code


def cmd_status(_: argparse.Namespace) -> int:
    from .delivery.db import DatabaseError, open_database
    from .delivery.history import format_months, list_months
    try:
        db = open_database()
    except DatabaseError as e:
        print(f"History database: {e}", file=sys.stderr)
        return 2
    try:
        print(f"History: {db.label}\n")
        print(format_months(list_months(db), where=db.label))
    finally:
        db.close()
    return 0


def format_users(people: list[dict]) -> str:
    from .admin.users import ROLE_WORDS
    if not people:
        return "Nobody yet: python -m koc_review users create-admin --email <email> --name \"<name>\""
    w = max(len(u["email"]) for u in people)
    lines = [f"{'Email':<{w}}  {'Name':<24} {'Role':<9} {'Status':<13} Last signed in (UTC)", "-" * (w + 70)]
    for u in people:
        lines.append(f"{u['email']:<{w}}  {(u['name'] or '')[:24]:<24} {ROLE_WORDS.get(u['role'], u['role']):<9} "
                     f"{'active' if u['active'] else 'switched off':<13} {(u.get('last_login_at') or '—')[:16].replace('T', ' ')}")
    return "\n".join(lines)


def cmd_users(args: argparse.Namespace) -> int:
    """users create-admin / list / sync-access."""
    import getpass

    from .admin import users as U
    from .admin.access import access_settings, sync_access
    from .delivery.db import DatabaseError, open_database
    from .settings import read_env
    env = read_env()
    try:
        db = open_database(env)
    except DatabaseError as e:
        print(f"History database: {e}", file=sys.stderr)
        return 2
    try:
        if args.action == "list":
            print(f"History: {db.label}\n")
            print(format_users(U.list_users(db)))
            if not U.has_users(db):
                fb = [a for a in (env.get("ADMIN_EMAILS") or "").split(",") if a.strip()]
                if fb:
                    print(f"\nUntil someone is added, ADMIN_EMAILS count as admins: {', '.join(a.strip() for a in fb)}")
            return 0
        if args.action in ("create-admin", "set-password"):
            from .admin import login as L
            from .admin import passwords as P
            by = f"terminal ({getpass.getuser()})"
            try:
                if args.action == "create-admin":
                    if U.active_admins(db):                         # say so before asking for a password
                        raise U.UserError("There is already an active admin. Ask them to add you on the admin page "
                                          "(Users), or use `users list` to see who it is.")
                    pw = None if args.temporary else ask_password(U.clean_email(args.email))
                    u = U.create_admin(db, args.email, args.name, by=by)
                else:
                    u = U.get_user(db, args.email)
                    if not u:
                        raise U.UserError(f"{args.email} is not on the list (python -m koc_review users list).")
                    if u["role"] not in L.ADMIN_ROLES:
                        raise U.UserError("Viewers don't need a password: they see the reports through Cloudflare.")
                    pw = None if args.temporary else ask_password(u["email"])
                if pw is None:
                    temp = L.give_temporary_password(db, u["email"], by, "temporary password from the terminal")
                else:
                    L.set_password(db, u["email"], pw, by, action="password changed" if args.action == "create-admin"
                                   else "password reset", detail="from the terminal")
            except (U.UserError, P.PasswordError) as e:
                print(f"Not done: {e}", file=sys.stderr)
                return 2
            except (EOFError, KeyboardInterrupt):
                print("\nNot done: no password given.", file=sys.stderr)
                return 2
            head = (f"{u['name']} ({u['email']}) is the admin. They can add everyone else on the admin page (Users)."
                    if args.action == "create-admin" else
                    f"{u['email']} has a new password and is logged out everywhere; the account is unlocked.")
            print(head)
            if pw is None:
                print(f"Temporary password (shown once; they must change it when they log in): {temp}")
            if args.action == "set-password":
                return 0
        r = sync_access(U.access_lists(db), access_settings(env))
        if not r.connected:
            print("Cloudflare not connected (CLOUDFLARE_ACCOUNT_ID, CLOUDFLARE_ACCESS_API_TOKEN, CF_ACCESS_REPORTS_APP_ID, "
                  "CF_ACCESS_ADMIN_APP_ID in .env): also add the emails in Cloudflare Access by hand.")
            return 0 if args.action == "create-admin" else 1
        for line in r.done + r.problems:
            print(line)
        return 0 if r.ok else 1
    finally:
        db.close()


def ask_password(email: str, tries: int = 3) -> str | None:
    """Ask for a password twice (hidden). None (-> a temporary password) when there is no terminal."""
    import getpass

    from .admin import passwords as P
    if not sys.stdin.isatty():
        print("No terminal to type a password in: making a temporary one instead.")
        return None
    for _ in range(tries):
        pw = getpass.getpass(f"New password for {email} (at least {P.MIN_LENGTH} characters, hidden): ")
        try:
            P.check_rules(pw, email)
        except P.PasswordError as e:
            print(e)
            continue
        if getpass.getpass("The same password again: ") != pw:
            print("The two passwords are different. Try again.")
            continue
        return pw
    raise P.PasswordError("no acceptable password after 3 tries")


def cmd_history(_: argparse.Namespace) -> int:
    from .delivery.db import DatabaseError, open_database
    from .delivery.history import format_runs, list_runs
    try:
        db = open_database()
    except DatabaseError as e:
        print(f"History database: {e}", file=sys.stderr)
        return 2
    try:
        print(format_runs(list_runs(db), where=db.label))
    finally:
        db.close()
    return 0


def cmd_db(args: argparse.Namespace) -> int:
    """db check: connect, server version, table counts. db migrate-from-sqlite: copy the SQLite history
    into MySQL (one-off, safe to repeat)."""
    from .delivery.db import DB_FILE, DatabaseError, backend, check_text, connect_sqlite, copy_database, migrate, \
        open_database
    from .settings import read_env
    env = read_env()
    try:
        if args.action == "check":
            db = open_database(env)
            try:
                print(check_text(db))
            finally:
                db.close()
            return 0
        if backend(env) != "mysql":
            print("Set DB_BACKEND=mysql (and the MYSQL_* settings) in .env first: this copies the SQLite "
                  "history into MySQL.", file=sys.stderr)
            return 2
        src_path = Path(args.sqlite) if args.sqlite else DB_FILE
        if not src_path.exists():
            print(f"No SQLite history at {src_path}", file=sys.stderr)
            return 2
        src = connect_sqlite(src_path)
        try:
            migrate(src)                                  # brings an old file to the current schema first
            dst = open_database(env)
            try:
                print(f"Copying {src.label} -> {dst.label}")
                counts = copy_database(src, dst)
            finally:
                dst.close()
        finally:
            src.close()
        print(f"\n{'Table':16} {'Copied':>8} {'Now in MySQL':>13}")
        print("-" * 39)
        for table, (copied, now_in) in counts.items():
            print(f"{table:16} {copied:>8} {now_in:>13}")
        print("\nDone. Running it again copies nothing new.")
        return 0
    except DatabaseError as e:
        print(f"History database: {e}", file=sys.stderr)
        return 2


def cmd_publish(args: argparse.Namespace) -> int:
    """Rebuild the report website from the history and upload it, without fetching anything."""
    from .delivery import history
    from .delivery.db import DatabaseError, open_database
    from .delivery.publish import PublishError, file_facts, publish_settings, publish_site
    from .delivery.site import build_site, month_name
    from .paths import OUTPUT_DIR
    from .powerbi.fetch import month_list
    from .settings import read_env
    month_list(args.month, 1)
    env = read_env()
    try:
        ps = publish_settings(env)
        db = open_database(env)
    except (DatabaseError, PublishError) as e:
        print(e, file=sys.stderr)
        return 2
    try:
        run_id = history.approved_run_id(args.month, db)
        if run_id is None:
            state = history.month_state(args.month, db)
            why = ("is a draft, not approved" if state else f"is not in the history ({db.label})")
            print(f"{month_name(args.month)} {why}: only approved months are published. Sync it with "
                  f"python -m koc_review run --month {args.month}, review it, then python -m koc_review approve "
                  f"--month {args.month} --by \"<name>\".", file=sys.stderr)
            return 2
        site = build_site(db, OUTPUT_DIR, run_month=args.month, env=env, log=lambda m: print(f"  ! {m}"))
        pdf = OUTPUT_DIR / "reports" / f"{args.month}-report.pdf"
        print(f"Report website: {site.site_dir} ({len(site.months)} months)")
        if args.month in site.pdfs:
            print(f"PDF: {pdf} ({pdf.stat().st_size // 1024} KB)")
        if not ps.on:
            print("PUBLISH=off in .env: the site was built locally, nothing uploaded.")
            return 1
        try:
            dep = publish_site(site.site_dir, ps)
        except PublishError as e:
            print(f"Publish failed: {e}", file=sys.stderr)
            return 2
        page, pdf_url = ps.urls(args.month)
        size, checksum = file_facts(pdf) if args.month in site.pdfs else (None, None)
        history.add_report(run_id, args.month, page, pdf_url if size else "", size, checksum, db=db)
        print(f"Published: {page} ({dep['files']} files, {dep['uploaded']} new)")
        return 0
    finally:
        db.close()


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


def _our_value(key: str, period: str, fetch_dir: Path) -> tuple[float | None, str | None, str | None]:
    """(our value, format, the fetch file) for the KPI and month in the newest fetch that has that month."""
    files = sorted(fetch_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for f in files:
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if period not in r.get("months", []):
            continue
        for d in r.get("departments", []):
            for k in d.get("kpis", []):
                if k.get("key") == key and k.get("values"):
                    return k["values"][r["months"].index(period)], k.get("format"), str(f)
    return None, None, None


def cmd_checks(args) -> int:
    import re
    from .powerbi.fetch import compare, fmt_value
    from .powerbi.readings import READINGS_FILE, add_reading, find_kpi, load_readings, query_sha
    cfg = load_config()
    path = Path(args.file) if getattr(args, "file", None) else READINGS_FILE
    if args.action == "list":
        for r in load_readings(path):
            try:
                d, k = find_kpi(cfg, r["kpi"])
                state = "counts" if query_sha(k, d) == r.get("query_sha") else "QUERY CHANGED: read it again"
            except ValueError:
                state = "KPI no longer in kpis.yaml"
            print(f"{r['kpi']:<42} {r['period']:<24} {r['value']!s:>14}  {r.get('read_on', ''):<10}  {state}")
        return 0
    if not re.match(r"^\d{4}-\d{2}$", args.month):
        print("--month must be YYYY-MM", file=sys.stderr)
        return 2
    read_on = None
    if args.read_on:
        from datetime import date
        try:
            read_on = date.fromisoformat(args.read_on)
        except ValueError:
            print("--read-on must be YYYY-MM-DD", file=sys.stderr)
            return 2
        if read_on > date.today():
            print("--read-on can't be in the future", file=sys.stderr)
            return 2
    try:
        d, k = find_kpi(cfg, args.kpi)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    ours, fmt, src = _our_value(k.key, args.month, OUTPUT_DIR / "fetch")
    if ours is not None:
        res = compare(ours, args.value, fmt or k.format, args.tolerance_pct or 0)
        print(f"Ours for {args.month} ({src}): {fmt_value(ours, fmt or k.format)} · read: "
              f"{fmt_value(args.value, fmt or k.format)} -> {res}")
        if res.startswith("MISMATCH") and not args.force:
            print("Not saved: the reading disagrees with our number. Check the page's filters and month, or "
                  "save it anyway with --force (the number will still show ✓ only while the query is unchanged).",
                  file=sys.stderr)
            return 1
    else:
        print(f"No fetched value for {k.name} in {args.month} to compare with: saved as read.")
    try:
        r = add_reading(cfg, k.key, args.month, args.value, args.source, path=path, tolerance_pct=args.tolerance_pct,
                        today=read_on)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    print(f"Saved to {path}: {r['name']} {args.month} = {args.value} ({args.source}), query {r['query_sha']}.")
    print("It shows ✓ Matches Power BI from the next run (or `python -m koc_review render`).")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):      # ₹ and → in KPI names on a cp1252 Windows console
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog="koc-review")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="validate kpis.yaml").set_defaults(fn=cmd_check)
    s = sub.add_parser("sample", help="render dashboard from sample data")
    s.add_argument("--out", default="sample-dashboard.html")
    s.set_defaults(fn=cmd_sample)
    a = sub.add_parser("analyze", help="every KPI for a period vs the period before")
    src = a.add_mutually_exclusive_group()
    src.add_argument("--fetch", help="fetch output file (default: the latest in output/fetch)")
    src.add_argument("--sample", action="store_true", help="use frontend/src/sample-data.json")
    a.add_argument("--from", dest="from_", help="first month, YYYY-MM (default: same as --to)")
    a.add_argument("--to", help="last month, YYYY-MM (default: the last month with data)")
    a.add_argument("--compare", choices=("prev", "ly", "custom"), default="prev")
    a.add_argument("--custom-from")
    a.add_argument("--custom-to")
    a.set_defaults(fn=cmd_analyze)
    r = sub.add_parser("render", help="dashboard HTML from a fetch -> output/reports/")
    r.add_argument("--fetch", help="fetch output file (default: the latest in output/fetch)")
    r.add_argument("--out", help="file name in output/reports (default: <month>-dashboard.html)")
    r.set_defaults(fn=cmd_render)
    rn = sub.add_parser("run", help="SYNC: fetch, analyze, feedback and save the month's DRAFT (never published)")
    rn.add_argument("--month", help="YYYY-MM (default: the previous calendar month)")
    rn.add_argument("--dry-run", action="store_true", help="write the admin email to output/email/*.eml instead of sending")
    rn.add_argument("--no-email", action="store_true", help="skip email")
    rn.add_argument("--reopen", action="store_true", help="sync an approved month again: it goes back to draft")
    rn.add_argument("--by", help="who syncs (and reopens, with --reopen; default: the computer's user name)")
    rn.add_argument("--reason", help="why it is reopened (with --reopen)")
    rn.set_defaults(fn=cmd_run)
    sub.add_parser("history", help="list monthly runs: month, status, Better/Steady/Worse").set_defaults(fn=cmd_history)
    ap = sub.add_parser("approve", help="APPROVE a month's draft: lock it, final report + PDF, publish, email")
    ap.add_argument("--month", required=True, help="YYYY-MM")
    ap.add_argument("--by", required=True, help='who approves: "<name or email>"')
    ap.add_argument("--yes", action="store_true", help="don't ask \"Approve and publish? (y/N)\"")
    ap.add_argument("--no-email", action="store_true", help="don't send the management email")
    ap.add_argument("--force", action="store_true",
                    help="approve even if the numbers changed since the draft (needs --reason; recorded)")
    ap.add_argument("--reason", help="why it is approved with --force")
    ap.set_defaults(fn=cmd_approve)
    sub.add_parser("status", help="each month: draft / approved, last synced, approved by / at, published URL"
                   ).set_defaults(fn=cmd_status)
    sv = sub.add_parser("serve", help="the admin web app: Sync, Review, Approve (behind Cloudflare Access)")
    sv.add_argument("--host", default="127.0.0.1", help="address to listen on (default 127.0.0.1)")
    sv.add_argument("--port", type=int, default=8085)
    sv.set_defaults(fn=cmd_serve)
    us = sub.add_parser("users", help="who may use the admin page and see the reports (roles; Cloudflare Access)")
    uss = us.add_subparsers(dest="action", required=True)
    ca = uss.add_parser("create-admin", help="make the first admin (only while there is no active admin)")
    ca.add_argument("--email", required=True)
    ca.add_argument("--name", required=True)
    ca.add_argument("--temporary", action="store_true",
                    help="print a one-time temporary password instead of asking for one (changed at first login)")
    ca.set_defaults(fn=cmd_users)
    sp = uss.add_parser("set-password", help="emergency: set an admin's or reviewer's password from the terminal "
                        "(unlocks the account, logs them out everywhere)")
    sp.add_argument("--email", required=True)
    sp.add_argument("--temporary", action="store_true", help="print a one-time temporary password instead of asking")
    sp.set_defaults(fn=cmd_users)
    uss.add_parser("list", help="everyone on the list, with role, status and last sign-in").set_defaults(fn=cmd_users)
    uss.add_parser("sync-access", help="send the whole list to Cloudflare Access (report website and admin page)"
                   ).set_defaults(fn=cmd_users)
    tk = sub.add_parser("schedule-tick", help="run daily: from the 3rd to the 10th, sync the previous month "
                        "(unless approved) and email the admin")
    tk.add_argument("--dry-run", action="store_true", help="write the admin email to output/email/ instead of sending")
    tk.add_argument("--date", help=argparse.SUPPRESS)
    tk.set_defaults(fn=cmd_schedule_tick)
    dbp = sub.add_parser("db", help="the history database (DB_BACKEND=sqlite|mysql in .env)")
    dbs = dbp.add_subparsers(dest="action", required=True)
    dbs.add_parser("check", help="connect, show the server version and rows per table").set_defaults(fn=cmd_db)
    dm = dbs.add_parser("migrate-from-sqlite", help="copy the SQLite history into MySQL (safe to repeat)")
    dm.add_argument("--sqlite", help="the SQLite file (default: backend/output/history/koc_review.db)")
    dm.set_defaults(fn=cmd_db)
    pb = sub.add_parser("publish", help="rebuild the report website (approved months) and upload it (no fetch)")
    pb.add_argument("--month", required=True, help="YYYY-MM: the month whose report is published")
    pb.set_defaults(fn=cmd_publish)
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
    ck = sub.add_parser("checks", help="hand readings off the Power BI report (what makes a number ✓)")
    cks = ck.add_subparsers(dest="action", required=True)
    ca = cks.add_parser("add", help="save a hand reading: --kpi KEY --month YYYY-MM --value N --source TEXT")
    ca.add_argument("--kpi", required=True, help="the KPI key in kpis.yaml (e.g. store_orders)")
    ca.add_argument("--month", required=True, help="the month the report page was set to, YYYY-MM")
    ca.add_argument("--value", required=True, type=float, help="the number on the card (a %% as a fraction: 0.672)")
    ca.add_argument("--source", required=True, help='where it was read, e.g. "Over view / Orders (monthly table)"')
    ca.add_argument("--tolerance-pct", type=float, default=0, help="the card is rounded: allow this %% gap")
    ca.add_argument("--force", action="store_true", help="save even if it disagrees with our fetched number")
    ca.add_argument("--read-on", help="the day it was read, YYYY-MM-DD (default: today)")
    ca.add_argument("--file", help=argparse.SUPPRESS)
    ca.set_defaults(fn=cmd_checks)
    cl = cks.add_parser("list", help="the saved readings and whether each still counts")
    cl.add_argument("--file", help=argparse.SUPPRESS)
    cl.set_defaults(fn=cmd_checks)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
