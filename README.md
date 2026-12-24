# KOC Monthly Review

Automated monthly performance review for King of Cards. Every month it pulls KPIs from
the 8 Power BI reports in **Internal Reports**, compares every KPI with the store's own
history (its usual level, last month, its best and lowest month), calls it Better / Steady / Worse,
writes feedback, and emails management one interactive dashboard plus a PDF-ready report.
There are no targets.

```
Power BI (8 reports, read-only) → backend (Python, cron on the 3rd, 09:00 IST) → feedback (rules / AI)
                                → dashboard HTML (built from frontend/) → history (SQLite) → email
```

- **Deploy / schedule:** [docs/DEPLOY.md](docs/DEPLOY.md) (Linux server with cron, or Windows Task Scheduler)
- **When something needs a person:** [docs/OPERATIONS.md](docs/OPERATIONS.md) (expired login, failed
  report, licence, new KPI)

## Repo layout

```
backend/                 Python pipeline
  config/kpis.yaml       KPIs, owners, Power BI measures, tables (no code changes needed)
  src/koc_review/
    powerbi/             Step 1  fetch data (auth, DAX queries, discovery)
    analysis/            Steps 2-4  any From-To period: combine months, usual level, trend words,
                         Store Sales insights (store.py)
    feedback/            Step 5  rule-based + AI feedback
    render/              fill the dashboard template with the month's data
    delivery/            Step 6  history (SQLite), email, the monthly run
    main.py              CLI: python -m koc_review ...
  tests/
  output/                everything generated (git-ignored): fetch/, reports/, history/, email/, logs/
docs/                    DEPLOY.md, OPERATIONS.md, KPI_NAMES.md (old → new KPI names)
frontend/                Dashboard UI (Vite, vanilla JS)
  index.html             page shell with the __KOC_DATA__ placeholder
  src/main.js            dashboard logic (views, filters, charts)
  src/analysis.js        period rules, a port of backend analysis/period.py (parity-tested)
  src/styles.css
  src/sample-data.json   dev data: real structure, random numbers (`make-sample`), `npm run dev` only
```

`npm run build` produces **one self-contained `frontend/dist/index.html`** (works offline,
email-attachable). The backend uses it as a template and swaps in each month's JSON.

## Getting started

```bash
# frontend
cd frontend
npm install
npm run dev          # live dashboard with sample data at http://localhost:5173
npm run build        # -> dist/index.html (template the backend uses)

# backend
cd ../backend
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp ../.env.example ../.env
python -m koc_review check     # validate kpis.yaml
python -m koc_review sample    # render output/sample-dashboard.html from the dev sample
python -m koc_review analyze --sample   # trend table per department (Steps 2-4) from the dev sample
python -m pytest                # the analysis.js parity test needs node; skipped without it
```

### Commands

Needs `POWERBI_TENANT_ID`, `POWERBI_CLIENT_ID` and `POWERBI_WORKSPACE_ID` in `.env` (plus SMTP and,
optionally, an AI provider for the monthly run: see `.env.example`).

```bash
# the monthly run (what cron calls): login check, fetch 25 months, analyze, feedback, dashboard, history, email
python -m koc_review run                       # previous calendar month; exit 0 ok, 1 partial, 2 failed
python -m koc_review run --month 2026-11 --dry-run   # emails written to output/email/*.eml, not sent
python -m koc_review run --month 2026-11 --no-email
python -m koc_review history                   # runs: month, status, Better / Steady / Worse, feedback source

# the steps on their own
python -m koc_review login      # device code: open the URL, enter the code; cached in backend/.token_cache.json
python -m koc_review discover   # -> backend/output/discovery/discovery.json + discovery.md
python -m koc_review check      # kpis.yaml against discovery: pages, measures, columns
python -m koc_review fetch --months 25 --end 2026-11   # -> output/fetch/2026-11.json, fetch.md, verify.md
python -m koc_review analyze --from 2026-09 --to 2026-11 --compare prev   # prev | ly | custom
python -m koc_review render     # -> output/reports/2026-11-dashboard.html (latest fetch)
python -m koc_review make-sample   # rebuild frontend/src/sample-data.json, numbers randomised
python -m koc_review check                     # validate kpis.yaml
python -m koc_review sample                    # dashboard from the dev sample (random numbers)
```

Output of a run: `backend/output/reports/<YYYY-MM>-dashboard.html`, `backend/output/history/koc_review.db`
(tables runs, kpi_values, dept_summary, feedback; schema 2, see below) + `<YYYY-MM>.json` snapshot, `backend/output/email/*.eml`
(dry run), `backend/output/logs/<date>.log`.

**Feedback.** `FEEDBACK_PROVIDER=rules|claude|gemini|ollama` in `.env`. The AI gets only the computed
summary (no row-level data, no names: staff come only as aggregates such as "the top executive converts
72.5%"). Every number in its answer must match a number in the input, it may not say target / goal /
on track / off track / missed, and trend words (momentum, N-month high, best month since …) must match
the input; the answer must have the rule-based shape. If not (after one retry), or if the call fails,
the rule-based feedback is used and the reason recorded.

`verify.md` is a checklist of one or two headline KPIs per page with an empty "Power BI value"
column, for checking our numbers against the reports by hand. It also holds automatic cross-checks:
Store Sales Orders vs the Over view page's Orders card, Cards ordered vs the Over view card and vs
the POS order quantity (Quantity db), and staff conversion (the report's
"Executive conv %") vs our own customers who ordered ÷ customers attended. A difference is flagged
MISMATCH there and in the run log.

### How KPIs are judged (no targets)

- A period is any From-To range of months. Months combine per KPI (`combine` in kpis.yaml):
  sum, average, ratio (sum of numerators / sum of denominators) or last. Months without data
  are skipped, never counted as 0; a period with no data shows "no data".
- **Usual level** = the average of the 3 months before the period (ratios recomputed from their
  parts). With fewer than 2 of those months there is no usual level ("Not enough history").
- **Better / Steady / Worse** vs the usual level, using the KPI's direction. Steady = within ±5%
  (`steady_pct` per KPI; 25% for small-volume KPIs). Neutral KPIs show **Up / Down** in grey, never
  Better / Worse.
- **Momentum** ▲ / ▼ = moved the better / worse way 2+ months in a row. Each KPI also shows last
  month (or the chosen comparison: previous period, same period last year, custom range) with the
  % change, and its highest and lowest month in the last 6 months.
- Department summary "4 better · 2 about the same · 3 worse than usual" plus a one-line verdict from the counts; the
  same overall. Fewer than 3 judged KPIs is tagged **Few KPIs**.
- Not judged: KPIs marked `confirm`, `info_only`, `hidden`, `unavailable`, `judged: false`, with a
  `source_error`, without data or history; months not settled yet (`settle_months`). Data
  housekeeping KPIs (Alert report items) are action items, never trends.
- Priorities = the Worse KPIs, biggest gap first; wins = the Better KPIs.

### Strictly one month, in plain words (from `feature/simple-ui`)

- Every number is filtered to its month. Counts that depend on a status (production jobs completed,
  in progress, cancelled; turnaround steps) use the status at the month's end
  (`before_month_end` / `from_month_end` filter ops), not today's. HR headcount uses the month's own
  record (`Employee Master Data[Status]`), not today's status.
- Snapshot numbers (`date_filter: snapshot`, today's value) are recorded only when the run is within 3
  days of the month's end; later they are left out with a warning (run log: "Left out ...").
- A details block with no data for the report month shows "No November 2026 data" and is listed in
  the run log ("Blocks hidden for no ... data"). `tests/test_render_month.py` renders the page with a
  marker month after the report month and fails if anything changes.
- The page and the email are written for managers: the month, "<Month> in 30 seconds", "3 things to
  act on", 3-5 headline numbers per department (value, "Lower than the last 3 months (average …)",
  a 6-month mini chart, what to do when worse), everything else under "See details" (opened when
  printing). The labels are Better than usual / About the same / Worse than usual. The AI and the
  rules follow `PLAIN_RULES` (feedback/rules.py); the AI answer is rejected if it says "usual level",
  "momentum", "settled", "baseline", "KPI", "Stw", "conv" or "db".
- An AI provider answering HTTP 503 or 429 is retried after 30 s, 60 s and 120 s (each attempt
  logged) before the rule-based feedback is used.

### History schema 2

`kpi_values` gained `kpi_key`, `usual`, `vs_usual` and `basis` ('usual'; rows from before have
'target' and keep their old target / status / points columns). New table `dept_summary` (run, dept,
better, steady, worse, up, down, judged, verdict). The old `scores` table is kept, never written;
`history` shows those runs as "old score N/100". The first run after the upgrade copies the database
to `koc_review.pre-v2.db`, and an old-style month snapshot is kept as `<month>.targets.json`.

The client only sends GET requests and `POST datasets/{id}/executeQueries` (DAX reads);
anything else is refused in code. Discovery lists every page and measure of the 8 configured
reports so the `measure:` fields in `kpis.yaml` can be filled in. Reports in
`settings.excluded_reports` are skipped; other workspace reports are listed as "not configured".

The `python -m` forms work everywhere, including Windows machines where Application Control
blocks pip's `.exe` launchers; where launchers aren't blocked, `koc-review check` / `koc-review sample` also work.

## Data contract (backend → frontend)

Version 3, built by `analysis/dashboard.py` from a fetch: `month_keys` / `months` /
`months_full` (oldest first), `data_range {first, last}`, `default {from, to, compare}`,
`depts[]` (name, report, owner, `pages[]`, `kpis[]` with monthly `values` (null = no data),
`num`/`den` for ratios, `key`, `tip`, `block`, `steady`, flags and `src`, `breakdowns[]` and
`segments[]` (per-branch / per-executive tables) with `rows`), and `fb`
(feedback for the default period). See `frontend/src/sample-data.json` for a full example.

## Status

- [x] Repo scaffold, dashboard UI, config loader, template rendering
- [x] Power BI auth + discovery + fetch (read-only)
- [x] Analysis for any period (usual level, Better / Steady / Worse, momentum, 6-month high / low, settling)
- [x] 34 KPIs verified against Power BI by hand
- [x] Store Sales (POS) insights: branches, staff, lead sources, Google listing, follow-ups, housekeeping
- [x] Rule-based feedback; AI feedback (claude / gemini / ollama) with a number guard rail and fallback
- [x] History (SQLite + JSON snapshots), management + admin emails, `run` command with lock and log
- [x] Deployment + operations docs (cron on the 3rd at 09:00 IST, Windows Task Scheduler)
- [ ] KPIs still "to confirm" (e.g. Card text awaiting approval) checked against Power BI
- [ ] Server set up, SMTP + recipients in `.env`, AI provider chosen (see docs/DEPLOY.md)
