# KOC Monthly Review

Automated monthly performance review for King of Cards. Every month it pulls KPIs from
the 8 Power BI reports in **Internal Reports**, compares them with targets, last month and
last year, rates each KPI (on track / watch / off track), writes feedback, and emails
management one interactive dashboard plus a PDF-ready report.

```
Power BI (8 reports, read-only) → backend (Python, cron on the 3rd, 09:00 IST) → feedback (rules / AI)
                                → dashboard HTML (built from frontend/) → history (SQLite) → email
```

- **Deploy / schedule:** [docs/DEPLOY.md](docs/DEPLOY.md) (Linux server with cron, or Windows Task Scheduler)
- **When something needs a person:** [docs/OPERATIONS.md](docs/OPERATIONS.md) (expired login, failed
  report, new targets, licence, new KPI)

## Repo layout

```
backend/                 Python pipeline
  config/kpis.yaml       KPIs, targets, owners, Power BI measures (no code changes needed)
  src/koc_review/
    powerbi/             Step 1  fetch data (auth, DAX queries, discovery)
    analysis/            Steps 2-4  any From-To period: combine months, compare, rate, score
    feedback/            Step 5  rule-based + AI feedback
    render/              fill the dashboard template with the month's data
    delivery/            Step 6  history (SQLite), email, the monthly run
    targets.py           baseline targets, targets sheet export / import
    main.py              CLI: python -m koc_review ...
  tests/
  output/                everything generated (git-ignored): fetch/, reports/, history/, email/, logs/, targets/
docs/                    DEPLOY.md, OPERATIONS.md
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
python -m koc_review analyze --sample   # status table per department (Steps 2-4) from the dev sample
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
python -m koc_review history                   # runs: month, status, overall score, feedback source

# the steps on their own
python -m koc_review login      # device code: open the URL, enter the code; cached in backend/.token_cache.json
python -m koc_review discover   # -> backend/output/discovery/discovery.json + discovery.md
python -m koc_review check      # kpis.yaml against discovery: pages, measures, columns
python -m koc_review fetch --months 25 --end 2026-11   # -> output/fetch/2026-11.json, fetch.md, verify.md
python -m koc_review analyze --from 2026-09 --to 2026-11 --compare prev   # prev | ly | target | custom
python -m koc_review render     # -> output/reports/2026-11-dashboard.html (latest fetch)
python -m koc_review make-sample   # rebuild frontend/src/sample-data.json, numbers randomised
python -m koc_review targets --baseline --end 2026-10   # baseline targets = avg of the 3 months up to --end
python -m koc_review targets --sheet   # -> output/targets/KOC_KPI_Targets.xlsx for department heads
python -m koc_review targets --import filled.xlsx   # agreed targets + margins back into kpis.yaml
python -m koc_review check                     # validate kpis.yaml
python -m koc_review sample                    # dashboard from the dev sample (random numbers)
```

Output of a run: `backend/output/reports/<YYYY-MM>-dashboard.html`, `backend/output/history/koc_review.db`
(tables runs, kpi_values, scores, feedback) + `<YYYY-MM>.json` snapshot, `backend/output/email/*.eml`
(dry run), `backend/output/logs/<date>.log`.

**Feedback.** `FEEDBACK_PROVIDER=rules|claude|gemini|ollama` in `.env`. The AI gets only the computed
summary (no row-level data, no breakdowns by person). Every number in its answer must match a number in
the input, and the answer must have the rule-based shape. If not, or if the call fails, the rule-based
feedback is used and the reason recorded.

Baseline targets (`target_source: baseline`) are a stand-in until department heads agree real ones.
Ratio KPIs are recomputed from summed numerators/denominators; a KPI with fewer than 2 months of
data in the window is skipped. Re-running `--baseline` never overwrites a `target_source: agreed` target.

`verify.md` is a checklist of one or two headline KPIs per page with an empty "Power BI value"
column, for checking our numbers against the reports by hand.

### How KPIs are scored

- A period is any From-To range of months. Months combine per KPI (`combine` in kpis.yaml):
  sum, average, ratio (sum of numerators / sum of denominators) or last. Months without data
  are skipped, never counted as 0; a period with no data shows "no data".
- Compare with the previous period (default), the same period last year, the target, or a
  custom range. A comparison with no data shows "no data".
- Points: on track 1, watch 0.5, off track 0. Score = points / scored KPIs x 100, shown with
  its working ("4.5 of 6 = 75").
- Shown but never scored: KPIs marked `confirm`, `info_only`, `hidden`, `unavailable`, neutral
  (`direction: neutral`), with a `source_error`, or without a target or data; months not settled
  yet (`settle_months`).
- A department score based on fewer than 3 scored KPIs is marked **Low confidence** (grey). It still
  counts toward the overall score.

The client only sends GET requests and `POST datasets/{id}/executeQueries` (DAX reads);
anything else is refused in code. Discovery lists every page and measure of the 8 configured
reports so the `measure:` fields in `kpis.yaml` can be filled in. Reports in
`settings.excluded_reports` are skipped; other workspace reports are listed as "not configured".

The `python -m` forms work everywhere, including Windows machines where Application Control
blocks pip's `.exe` launchers; where launchers aren't blocked, `koc-review check` / `koc-review sample` also work.

## Data contract (backend → frontend)

Version 2, built by `analysis/dashboard.py` from a fetch: `month_keys` / `months` /
`months_full` (oldest first), `data_range {first, last}`, `default {from, to, compare}`,
`depts[]` (name, report, owner, `pages[]`, `kpis[]` with monthly `values` (null = no data),
`num`/`den` for ratios, flags, target and `src`, `breakdowns[]` with `rows`), and `fb`
(feedback for the default period). See `frontend/src/sample-data.json` for a full example.

## Status

- [x] Repo scaffold, dashboard UI, config loader, template rendering
- [x] Power BI auth + discovery + fetch (read-only)
- [x] Analysis for any period (status, points, health with working, low confidence, settling)
- [x] 34 KPIs verified against Power BI by hand
- [x] Baseline targets (avg of 3 months) + targets sheet for department heads (export / import)
- [x] Rule-based feedback; AI feedback (claude / gemini / ollama) with a number guard rail and fallback
- [x] History (SQLite + JSON snapshots), management + admin emails, `run` command with lock and log
- [x] Deployment + operations docs (cron on the 3rd at 09:00 IST, Windows Task Scheduler)
- [ ] Agreed targets from department heads (targets sheet sent, waiting)
- [ ] KPIs still "to confirm" (e.g. Pending Matter Approvals) checked against Power BI
- [ ] Server set up, SMTP + recipients in `.env`, AI provider chosen (see docs/DEPLOY.md)
