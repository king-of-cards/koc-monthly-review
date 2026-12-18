# KOC Monthly Review

Automated monthly performance review for King of Cards. Every month it pulls KPIs from
the 8 Power BI reports in **Internal Reports**, compares them with targets, last month and
last year, rates each KPI (on track / watch / off track), writes feedback, and emails
management one interactive dashboard plus a PDF-ready report.

```
Power BI (8 reports) → backend (Python, cron on the 1st) → feedback (rules / AI)
                     → dashboard HTML (built from frontend/) → email
```

## Repo layout

```
backend/                 Python pipeline
  config/kpis.yaml       KPIs, targets, owners, Power BI measures (no code changes needed)
  src/koc_review/
    powerbi/             Step 1  fetch data (auth, DAX queries, discovery)
    analysis/            Steps 2-4  compare, rate, health scores, streaks
    feedback/            Step 5  rule-based + AI feedback
    render/              fill the dashboard template with the month's data
    delivery/            Step 6  save history, send email
    main.py              CLI: python -m koc_review ...
  tests/
  output/                generated dashboards (git-ignored)
frontend/                Dashboard UI (Vite, vanilla JS)
  index.html             page shell with the __KOC_DATA__ placeholder
  src/main.js            dashboard logic (views, filters, charts)
  src/styles.css
  src/sample-data.json   demo data, used by `npm run dev` only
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
python -m koc_review sample    # render output/sample-dashboard.html from sample data
python -m koc_review analyze --sample   # status table per department (Steps 2-4) from sample data
python -m pytest
```

### Power BI (read-only)

Needs `POWERBI_TENANT_ID`, `POWERBI_CLIENT_ID` and `POWERBI_WORKSPACE_ID` in `.env`.

```bash
python -m koc_review login      # device code: open the URL, enter the code; cached in backend/.token_cache.json
python -m koc_review discover   # -> backend/output/discovery/discovery.json + discovery.md
```

The client only sends GET requests and `POST datasets/{id}/executeQueries` (DAX reads);
anything else is refused in code. Discovery lists every page and measure of the 8 configured
reports so the `measure:` fields in `kpis.yaml` can be filled in. Reports in
`settings.excluded_reports` are skipped; other workspace reports are listed as "not configured".

The `python -m` forms work everywhere, including Windows machines where Application Control
blocks pip's `.exe` launchers; where launchers aren't blocked, `koc-review check` / `koc-review sample` also work.

## Data contract (backend → frontend)

The JSON injected into the page has: `month_label`, `months` / `months_full` (13 months,
oldest first, last = report month), `generated`, `depts[]` (name, report, owner, `kpis[]`
with `name, format, hib, target, warn, trend[13]`, `breakdowns[]`), and `fb` (feedback:
overall summary, priorities, insights, action plan, per-department sections, source).
See `frontend/src/sample-data.json` for a full example.

## Status

- [x] Repo scaffold, dashboard UI, config loader, template rendering
- [ ] Power BI auth + discovery + fetch
- [ ] Analysis (status, health, streaks)
- [ ] Rule-based feedback, then AI providers
- [ ] Email delivery + history, cron
