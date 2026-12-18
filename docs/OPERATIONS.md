# Operating the KOC Monthly Review

What to do when something needs a person. Commands are run from `backend/`. On the server, Python
is `.venv/bin/python`; on the office PC it is `.venv\Scripts\python.exe`.

## Every month (normal case)

The job runs on the 3rd at 09:00 IST and reports on the previous month. Management receives the
email with the dashboard attached. Check the result with:

```bash
python -m koc_review history          # month, status, overall score, feedback source
```

| Exit code / status | Meaning | Who is told |
|---|---|---|
| 0 / `ok` | Everything worked | management email |
| 1 / `partial` | A report or KPI failed; the rest were reported | management email (lists the failure) + admin email |
| 2 / `failed` | Nothing was reported (login, fetch or a crash) | admin email only |

Logs are in `backend/output/logs/<date>.log` (plus `cron.log` on the server).

**Re-run a month** (after fixing a problem):

```bash
python -m koc_review run --month 2026-11
```

A re-run replaces that month in the history; the old run is kept and marked `superseded`. To
rebuild the files without emailing anyone, add `--no-email`.

---

## The Power BI login has expired

**Symptom:** the admin gets "KOC Monthly Review – YYYY-MM – run FAILED", which says "The Power BI
login has expired" and gives the fix. `history` shows `failed`.

**Why:** the saved login (refresh token in `backend/.token_cache.json`) stops working after long
inactivity, a password change, MFA or a security-policy change, or when an admin revokes sessions.

**Fix:**

```bash
python -m koc_review login                 # on the server, over SSH; open the URL, enter the code
python -m koc_review run --month 2026-11   # re-run the month that failed
```

Sign in with the same Power BI account as before (Pro licence, access to Internal Reports). If you
logged in on the PC instead, copy `backend/.token_cache.json` to the server again (see DEPLOY.md
step 6).

## A report failed

**Symptom:** the run is `partial`. The management email and the dashboard both say "N problems in
this run" and list them. The admin gets a "finished with problems" email.

Typical causes:

- **"report 'X' not found in the workspace"**: the report was renamed, moved or deleted in Power
  BI. Put the new name in `report:` for that department in `backend/config/kpis.yaml`.
- **"DAX query failed … Column/measure 'X' cannot be found"**: someone renamed a measure or
  column in the report's dataset. Run `python -m koc_review discover` to list the current names,
  fix `measure:` / `column:` in `kpis.yaml`, then run `python -m koc_review check`.
- **HTTP 403 / permission**: the account lost access to the workspace or dataset. Ask the Power BI
  admin to restore Viewer (or Build) access on Internal Reports.
- **HTTP 429 / 5xx**: Power BI was busy. Just re-run.

Then re-run the month. A KPI that is known to be broken in Power BI itself can be marked
`source_error: "<why>"` in `kpis.yaml`. It then shows as "Error in source" and no longer counts
as a run problem.

## Targets change (the targets sheet)

Department heads agree targets in an Excel sheet.

1. Make the sheet: `python -m koc_review targets --sheet` creates
   `backend/output/targets/KOC_KPI_Targets.xlsx`. It has one tab per department; the last 3 months
   and the current baseline target are filled in.
2. Send it out. Heads fill in the yellow **Agreed target** column, and optionally the **Allowed
   margin % for Watch**. KPIs marked "PLEASE PROVIDE" (e.g. the Ad Spend budget) ask for a number
   even though they aren't scored yet.
3. Import it:

   ```bash
   python -m koc_review targets --import path/to/KOC_KPI_Targets_filled.xlsx
   ```

   The command lists what it imported and anything it couldn't read (text instead of a number, a
   margin outside 0–100, an unknown KPI). Fix those cells and import again. Imported targets are
   saved as `target_source: agreed`, and the baseline command never overwrites them.
4. Review the change (`git diff backend/config/kpis.yaml`), commit it, and pull it on the server.
   The next run uses the new targets. To apply them to a month at once, re-run that month.

**Baseline targets** (the average of the last 3 months, used until targets are agreed) can be
refreshed with `python -m koc_review targets --baseline --end YYYY-MM`. This touches only
`baseline` targets, never `agreed` ones or hand-set margins.

For a KPI that is waiting for a target (Ad Spend, In Progress, Orders Completed), once the number
is imported, switch the KPI on in `kpis.yaml`: remove `confirm: true`, or change
`direction: neutral` to `lower`, and remove `ask_target`. Otherwise it stays "not scored".

## The Power BI licence or trial ends

The API (`executeQueries`) needs the signed-in account to have a **Power BI Pro** (or Premium Per
User) licence, unless the workspace is on a Premium/Fabric capacity.

**Symptom:** every report fails with HTTP 401/403, or login works but no dataset can be queried.
The run is `failed` or `partial` with every department listed.

**Fix:** assign a Pro licence to the account in the Microsoft 365 admin centre (Billing →
Licences), wait about 15 minutes, then re-run the month. If a different account gets the licence,
run `python -m koc_review login` with that account. That account also needs access to the
Internal Reports workspace.

## A new KPI is added

1. Find it in Power BI: `python -m koc_review discover` lists every page, measure and table in
   `backend/output/discovery/discovery.md`.
2. Add it to the department in `backend/config/kpis.yaml`: `name`, `page`, and one source
   (`measure:`, `column:` or `ratio:`), plus `format`, `direction` and `combine`. The header of the
   file explains every option. Start with `confirm: true` until the number has been checked.
3. Check it: `python -m koc_review check`, then `python -m koc_review fetch --months 3`. Compare
   the value in `backend/output/fetch/fetch.md` (and `verify.md`) with the Power BI report.
4. When it matches, replace `confirm: true` with `verified: true`. Give it a target (agreed, or
   `targets --baseline`), or leave it unscored with `info_only: true` / `direction: neutral`.
5. Commit, then `git pull` on the server. If `frontend/` changed, also run `npm run build`.

Rules for KPIs: only aggregates, never row-level data (the HR and POS datasets hold Aadhaar,
salary and phone numbers). No measures that depend on today's date (Current/Previous
Month/Week/Day, Growth %).

## AI feedback

Set `FEEDBACK_PROVIDER` (`claude`, `gemini` or `ollama`) and its key or model in `.env`. The AI
gets only the computed summary (department and KPI names, values, targets, statuses, changes,
streaks, notes), never row-level data or people's names. Its text is checked: every number in it
must appear in the input. If it doesn't, or the call fails, the rule-based feedback is used
instead. The reason is in the log and in the history (`feedback_source`), and the dashboard shows
"Feedback by rules". Switch back at any time with `FEEDBACK_PROVIDER=rules`.

Small gaps in the AI's answer are filled, not rejected: a missing list becomes empty, a missing
summary or department section comes from the rule-based feedback. Each gap is logged as
"AI feedback gap filled: …". An answer that isn't usable JSON is retried once with the reason;
after that the rules are used. What the model actually returned is saved to
`backend/output/logs/<YYYY-MM>-ai-response.json` (git-ignored; it holds only the model's answers,
no keys or prompts).

## Email problems

- **Authentication failed**: check `SMTP_USER` / `SMTP_PASSWORD`. Microsoft 365 needs SMTP AUTH
  enabled for the mailbox, or an app password if the account has MFA.
- **Nothing arrives**: check the spam folder, and that `MAIL_FROM` may send from that mailbox.
- **Test without sending**: `python -m koc_review run --month YYYY-MM --dry-run` writes
  `backend/output/email/YYYY-MM.eml`; open it in Outlook.

## Stuck lock

"another run is in progress" with no run active means a crashed run left `backend/output/run.lock`
behind. Delete it. A lock older than 12 hours is ignored anyway.
