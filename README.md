# KOC Monthly Review

Automated monthly performance review for King of Cards. Every month it pulls KPIs from
the 8 Power BI reports in **Internal Reports**, compares every KPI with the store's own
history (last month by default, its highest and lowest month of the last 6), calls it Better /
About the same / Worse,
writes feedback, and emails management one interactive dashboard plus a PDF-ready report.
There are no targets.

```
Power BI (8 reports, read-only) → backend (Python, daily sync 3rd–10th, 09:00 IST) → feedback (rules / AI)
                                → dashboard HTML (built from frontend/) → history (SQLite) → email
```

- **Deploy / schedule:** [docs/DEPLOY.md](docs/DEPLOY.md) (Linux server with cron, or Windows Task Scheduler;
  the admin page with Sync / Review / Approve buttons, behind Cloudflare Access)
- **When something needs a person:** [docs/OPERATIONS.md](docs/OPERATIONS.md) (expired login, failed
  report, licence, new KPI)

## Repo layout

```
backend/                 Python pipeline
  config/kpis.yaml       KPIs, owners, Power BI measures, tables (no code changes needed)
  src/koc_review/
    powerbi/             Step 1  fetch data (auth, DAX queries, discovery)
    analysis/            Steps 2-4  any From-To period: combine months, comparison, trend words,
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
# every month: SYNC (a draft, can repeat) -> REVIEW -> APPROVE (final, locked, published): docs/OPERATIONS.md
python -m koc_review run                       # SYNC the previous calendar month (what cron calls): a DRAFT, never published
python -m koc_review run --month 2026-11 --dry-run   # the admin email written to output/email/*.eml, not sent
python -m koc_review run --month 2026-11 --reopen --by "Asha"   # sync an approved month again (back to draft)
python -m koc_review approve --month 2026-11 --by "Asha"        # summary, "Approve and publish? (y/N)", then publish + email
#   (Power BI refreshed since the sync: re-reads the month; changed numbers refuse unless --force --reason "<why>")
python -m koc_review status                    # each month: draft / approved, synced, approved by / at, URL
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
- There are **no averages**. Every number is compared with one other month: **last month** by
  default, or the same month last year (only when it has data), or any chosen earlier month
  (ratios recomputed from their parts). Without data for that month: "Nothing to compare with".
- **Better / About the same / Worse** vs that month, using the KPI's direction (lower-is-better:
  fewer = Better). About the same = within ±5% (`steady_pct` per KPI; 25% for small-volume KPIs).
  Neutral KPIs (Shipments, Ad spend) show only **More than / Less than / Same as October** in grey.
- Context: ▲ / ▼ % change, "Highest / Lowest in 6 months", "Rising / Falling for N months" (2+
  moves the same way) and "Same month last year: X" when that month has data.
- Department summary "4 better · 2 about the same · 3 worse" plus a one-line verdict from the
  counts; the same overall. Fewer than 3 judged KPIs is tagged **Few KPIs**.
- Not judged: KPIs marked `confirm`, `info_only`, `hidden`, `unavailable`, `judged: false`, with a
  `source_error`, without data or history; months not settled yet (`settle_months`). Data
  housekeeping KPIs (Alert report items) are action items, never trends.
- Feedback (format 4): "<Month> in 30 seconds", then ✅ What went well (Better, biggest change
  first) · ⚠️ What needs work (Worse, each with an action) · 🧹 Data to fix (records, numbers to
  confirm, read errors, notes), for the company and per department. No item limits; a number is in
  one list only.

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
- The page and the email are written for managers. At the top of the page: two calendar buttons,
  **📅 Month** (report month by default, any earlier month with data; months without data and future
  months are greyed out, the current month shows "so far") and **vs 📅 Compare with** (quick buttons
  Last month and Same month last year – disabled without data – or any month before the selected one).
  Hover or click opens a popover calendar (a bottom sheet on phones; keyboard: Tab, Enter, arrows, Esc);
  printed, only the sentence "November 2026 compared with October 2026" shows. All 25 fetched months are embedded, so
  both recompute everything at once (numbers, ▲/▼ %, colours, 6-month high / low, counts, tables);
  every section header and the print view name the selection. Then the written feedback (stored for
  the selected month in `output/history/<month>.json` when that month was run, else "No written
  feedback for <month>"; it always compares with the month before, which the page says when another
  comparison is picked), then one card per department: its three lists, 3-5 headline numbers
  (a plain sentence, a 6-month mini chart, what to do when worse), and "See
  details". The AI and the rules follow `PLAIN_RULES` (feedback/rules.py); the AI answer is rejected
  if it says "average" (outside a number's name), "usual level", "3-month", "baseline", "attrition",
  "momentum", "settled", "KPI", "Stw", "conv" or "db". Data to fix always comes from the rules; an AI
  item about a not-judged number is dropped, and a Better / Worse number the AI left out gets the
  rule-based line.
- A new month-end calculation with no Power BI card to check it against (Production "Jobs in
  progress on 30 Nov") is marked "To confirm" and not judged until it is confirmed.
- An AI provider answering HTTP 503 or 429 is retried after 30 s, 60 s and 120 s (each attempt
  logged). If it is still busy and `GEMINI_FALLBACK_MODEL` is set, that Gemini model is tried (one
  more wait) before the rule-based feedback is used. The run prints "Feedback written by: …".

### Plain sentences (from `feature/plain-language`)

- Every sentence starts with what happened, in plain words: "Fewer people visited our stores: 1,132 in
  November, down from 1,778 in October. That's the lowest in 6 months." One idea per sentence, at most
  ~20 words (the AI check rejects over 30), no semicolons, no numbers in brackets, no jargon.
- Each KPI can have its own sentences in kpis.yaml: `say_up`, `say_down`, `say_same`, `say_only` (no
  comparison) and `meaning` (the line always on the card). Placeholders: `{value} {base} {per100}
  {base_per100} {num} {den} {month} {base_month} {name} {Name}` (`say_only`: no base ones; `per100` for %
  numbers, `num` / `den` for ratios). Missing ones are made from the direction ("{Name} went up to
  {value} in {month}, from {base} in {base_month}."). Every headline KPI has hand-written ones.
- One number format for cards, sentences, email and the AI input (`analysis/say.py`, ported line by
  line to `frontend/src/say.js`): whole %, 1 decimal under 10%; ₹ in full under ₹1 L, then ₹84.7 L /
  ₹1.45 Cr; days to 1 decimal. Exact values only in tooltips. `tests/test_plain_language.py` checks that
  every number in every sentence is a value the page shows for that month and comparison.
- "Highest in N months" counts all months with figures (25 now); there is no "best ever".
- **No comparison** (a quick button in the Compare with calendar): cards show only the number, its
  meaning and the 6-month bars, with no colours, Better / Worse, ▲ / ▼ or counts; the written feedback
  switches to the "this month only" version, which the AI writes in the same request (rules too).
  Both versions are stored in history; older months (format 3) show their comparison version only.

### Feedback polish (from `feature/feedback-polish`)

- A root cause and the drops it explains are one item (`follow_on` in kpis.yaml): "Fewer people visited
  our stores: … Because of that, orders (539), store sales (₹84.7 L) … also fell." with one action.
- No general action: a number without a specific `action` gets none.
- Data to fix names who fixes each item and what to do (`fix_owner`, `fix_todo`): "Store managers: add the
  46 orders missing from the billing system (62 in October)." Cancelled orders are information in the details.
- The AI must copy the card's high / low / run sentences word for word (`card_context`) and write money
  shares as "out of every ₹100"; the wording check rejects anything else, and a general "what changed".
- No comparison: the summary goes stores, sales calls, support, logistics, production, social media, HR,
  Amazon (`importance`), with no highs, lows or runs.
- A follow-on sentence names three effects, then "(N more in details)"; the two Google numbers are one
  item. Wins need a minimum change (`min_win_pct` / `min_win_units`): 3 → 1 is not listed. Numbers to
  confirm are on their ⚠ Not confirmed badge, not under Data to fix.

### Friendly cards (from `feature/friendly-cards`)

- Every card, in order: the name, what happened in plain words (green / grey / red), the number with its
  unit ("6.9 out of every 100 staff"), what it counts (`meaning`), the comparison in words ("October:
  6.3 days · almost 1 day faster", `diff_up` / `diff_down`), the last 6 months, "💡 Why it matters"
  (`why`, required for headline numbers), "What to do" only when worse, and a closed "How is this
  counted?" with the period, source and check.
- No technical words (KPI, RTO, GMB, conv, Stw, db, POS, measure, metric, baseline) on the page, email or
  PDF outside "How is this counted?" (`tests/test_friendly_cards.py`); see docs/KPI_NAMES.md.
- ⚠ Not yet confirmed says who is asked (`confirm_owner`, `confirm_question`); a Help page (sidebar) in
  8 lines; the PDF is the short version for management (no details, store branch and staff tables as an
  appendix).

### History schema 3

Schema 3 adds `kpi_values.base` (the comparison month's value) and `change_pct`, with basis 'prev';
rows written with the 3-month average (schema 2, basis 'usual') keep `usual` / `vs_usual`. The first
run after the upgrade copies the database to `koc_review.pre-v3.db`. Schema 2 added `kpi_key`,
`usual`, `vs_usual` and `basis` (rows from before have 'target' and keep their old target / status /
points columns). New table `dept_summary` (run, dept,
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
(feedback for the default period). Each KPI also has `checked` (✓ confirmed independently against Power BI: a saved hand reading that today's value still matches within tolerance, a different measure that agrees, or a ratio of two ✓ parts; a reading it no longer matches gives `recheck`, "⚠ Needs re-check"),
`basis` / `why` and `how` ("how this is counted"). The data also has `generated_on`, `last_complete` and
`checked [n, of]`. At render time only (not saved in the history) the run adds `feedback_by_month` and `so_far` (the
current month to yesterday vs the same days of the report month). See `frontend/src/sample-data.json`
for a full example.

## Status

- [x] Repo scaffold, dashboard UI, config loader, template rendering
- [x] Power BI auth + discovery + fetch (read-only)
- [x] Analysis for any period (comparison month, Better / About the same / Worse, rising / falling, 6-month high / low, settling)
- [x] 34 KPIs verified against Power BI by hand
- [x] Store Sales insights: branches, staff, lead sources, Google listing, follow-ups, housekeeping
- [x] Rule-based feedback; AI feedback (claude / gemini / ollama) with a number guard rail and fallback
- [x] History (SQLite + JSON snapshots), management + admin emails, `run` command with lock and log
- [x] Deployment + operations docs (daily schedule-tick at 09:00 IST, Windows Task Scheduler)
- [x] Admin page (`serve`): Sync / Review draft / Approve & publish / Reopen, behind Cloudflare Access
- [x] Users and roles (admin / reviewer / viewer) in the database, kept in step with Cloudflare Access
- [x] Admin page login: email + password (argon2id), lockout, temporary passwords, reset links
- [x] ✓ Matches Power BI / ⚠ Not confirmed badges (independent confirmation only; `checks add` saves hand readings), how-counted tooltips, numbers-to-confirm xlsx, data coverage, month so far
- [ ] KPIs still "to confirm" (e.g. Card text awaiting approval) checked against Power BI
- [ ] Server set up, SMTP + recipients in `.env`, AI provider chosen (see docs/DEPLOY.md)
