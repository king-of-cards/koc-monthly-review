# Operating the KOC Monthly Review

What to do when something needs a person. Commands are run from `backend/`. On the server, Python
is `.venv/bin/python`; on the office PC it is `.venv\Scripts\python.exe`.

## Every month (normal case): sync → review → approve

Nothing is published to management until an admin approves it. Each month goes through three steps:

The **admin page** (`python -m koc_review serve`, behind Cloudflare Access; docs/DEPLOY.md section 14)
does all three with buttons: **🔄 Sync**, **👁 Review draft**, **✅ Approve & publish** and **↩ Reopen**.
They run the same code as the commands below, one at a time, and record your sign-in email as who did
it. Reviewers see Sync and Review only; approving and reopening are for admins ("Managing users" below). The commands still work, for the server or when the page is down.

1. **Sync** (a draft, can repeat). `schedule-tick` runs every day at 09:00 IST: from the 3rd to the
   10th it syncs the previous month (November from 3 to 10 December) unless it is already approved,
   and emails the admin "draft ready to review" (or what failed). It is set up with
   `backend/scripts/install_cron.sh` (Linux) or `backend\scripts\schedule_windows.cmd` (Windows); see
   docs/DEPLOY.md. Sync by hand (or with the page's 🔄 Sync) as teams fix their data:

   ```bash
   python -m koc_review run --month 2026-11
   ```

   A sync always saves the month as a **draft** and never publishes or emails management (only the
   admin is emailed when something failed). It writes the draft page and PDF, both with a
   "DRAFT – not approved" banner: `backend/output/reports/2026-11-dashboard.html` and
   `2026-11-draft.pdf`. Each new sync replaces the month's draft; earlier drafts stay in the history,
   marked `superseded`.
2. **Review** the draft page and PDF, `output/confirm/2026-11-reading-list.md` (numbers to read off
   Power BI, "⚠ Needs re-check" first) and the Data to fix list. Ask the teams to fix what is wrong,
   then sync again.
3. **Approve** (final, locked, published):

   ```bash
   python -m koc_review approve --month 2026-11 --by "Asha <asha@example.com>"
   ```

   It shows a short summary (month, run, when it was synced, how many numbers match Power BI, the
   Needs re-check list, how many Data to fix items, who wrote the feedback) and asks
   "Approve and publish? (y/N)". `--yes` skips the question. On yes it locks the run as the month's
   approved run, renders the final page and PDF without the banner (`2026-11-dashboard.html`,
   `2026-11-report.pdf`), rebuilds the report website with approved months only, publishes it when
   `PUBLISH=cloudflare` (the URLs go in the `reports` table) and sends the management email
   (`--no-email` to skip it). It refuses when the month has no draft.

   If Power BI was refreshed after the draft was synced, approve reads the month's numbers again and
   compares them with the draft, with the same tolerance as the re-check rule (within 5%, 5 points for
   a percentage, ±1 for a count under 20). Nothing changed: it approves as normal. Something changed:
   it lists what changed and refuses with "Sync again first". To approve the draft anyway:

   ```bash
   python -m koc_review approve --month 2026-11 --by "Asha" --force --reason "late orders, shown next month"
   ```

   A forced approval is recorded with who, why and what had changed, and `status` marks it "(forced)".

   **Old drafts**: the drafts synced before a month's approved run are kept for 90 days after the
   approval; then their detail rows are deleted. The run itself and its Better / Same / Worse summary
   stay in `history`, and so do the approved run and its logs.

```bash
python -m koc_review status           # each month: draft / approved, last synced, approved by / at, URL
python -m koc_review history          # every run: month, status, Better / Steady / Worse, feedback source
```

| Exit code / status of a sync | Meaning | Who is told |
|---|---|---|
| 0 / `ok` | The draft is ready to review | nobody (review it, then approve) |
| 1 / `partial` | A report or KPI failed; the rest is in the draft | admin email |
| 2 / `failed` | No draft (login, fetch or a crash), or the month is already approved | admin email (not for an approved month) |

Logs are in `backend/output/logs/<date>.log` (plus `cron.log` on the server).

**Change a month that is already approved**: an approved month is locked, and a sync refuses it.
Reopen it with the sync:

```bash
python -m koc_review run --month 2026-11 --reopen --by "Asha"
```

That sets the month back to draft (who and when are recorded) and makes a new draft; the month drops
off the website the next time it is published, until the new draft is approved. **Publish again
without syncing**: `python -m koc_review publish --month 2026-11` rebuilds the site (approved months
only) and uploads it; it refuses a month that is not approved. Drafts never leave this machine.

Later the admin page will have **Sync** and **Approve** buttons that call these same commands
(`run --month` and `approve --month --by --yes`).

**What else each run writes and prints:**

- **Matches Power BI count**: "41 of 87 numbers match Power BI". A number is ✓ Matches Power BI only when
  it is confirmed independently of our own query:
  1. a hand reading off the Power BI report, saved in `backend/tests/fixtures/power_bi_readings.json`
     together with a fingerprint of our query (if the query changes, the reading stops counting and the
     test suite fails until it is read again). It counts only while the query is unchanged and today's
     value for the period read is within 5% of the reading (5 points for a percentage, ±1 for a count
     under 20; or the reading's own `--tolerance-pct`, if larger); the newest reading of a period decides.
     Beyond that, or when the query changed, the number shows **⚠ Needs re-check: Power BI showed X when
     read on <date>, now Y** on its card, in "How is this counted?", in `verify.md` and at the top of the
     reading list (`output/confirm/<month>-reading-list.md`): read it again and save the new reading;
  2. a different Power BI measure that agrees this run (e.g. the Not Converted count for "walk-ins who
     didn't order"); or
  3. a ratio whose two parts are both ✓.
  A live check that runs the same query as ours is a **technical check**: it still runs and shows in
  `verify.md`, but it does not earn ✓. Everything else is ⚠ Not confirmed, with the reason. The list is
  in `backend/output/fetch/verify.md` under "Matches Power BI" and "Hand readings". The dashboard shows the
  badge, and a "how this is counted" ⓘ tooltip, on every number.
- **Saving a hand reading**: read the card on the Power BI report, then
  `python -m koc_review checks add --kpi <key> --month YYYY-MM --value <n> --source "<page / card>"`.
  It compares the value with our last fetch and refuses a mismatch (add `--force` to save anyway).
  `python -m koc_review checks list` shows every reading and whether it still counts. Commit the file.
- **Consistency checks**: numbers that must add up are checked every run (kpis.yaml `totals:` and
  `adds_up_to:`), for example printing + other sales = store sales, domestic + international = shipments,
  the Alert report's three counts = missing orders, branch / lead-source / budget-band rows = the month's
  walk-ins, and every ratio and percentage (between 0% and 100%). A failure is printed as
  `CONSISTENCY FAILS` in the run log and shown at the top of `verify.md`. A number that adds up exactly
  with numbers that are all ✓ shows ✓ "confirmed by totals".
- **Second sources**: `verify.md` lists, for every number without a hand reading, a second way to get it
  from the same dataset (another measure, or a count / sum on the raw table) and whether it agrees,
  disagrees (both values) or there is none (`no_second_source:` says what was searched).
- **Reading list**: `backend/output/confirm/<YYYY-MM>-reading-list.md`, every number still ⚠, grouped by
  report and page: the key, our value, the visual to read and the exact slicers. One person can read them
  page by page and save each with `checks add`. Numbers with no data that month are listed apart.
- **Numbers to confirm**: `backend/output/confirm/<YYYY-MM>-numbers-to-confirm.xlsx`, one sheet per
  department with every ⚠ Not confirmed number, its key, value, how it is counted, why it is not
  confirmed, the columns used and the exact DAX. Send each sheet to the department head. They fill in
  "Correct? (Y/N)", "Right value" and "Comments". A confirmed number is then saved with `checks add`.
- **Coverage table**: the first month with data per number, in the run output and in
  `backend/output/coverage/<YYYY-MM>-coverage.md` (see docs/DATA_COVERAGE.md).
- **The month so far**: the run also reads the current month up to yesterday (for example, 1–25 Dec)
  and the same days of the report month. It appears in the dashboard's Month list as "December 2026 – so far".
  It shows numbers only: it is never judged, never in the feedback or email, and never saved in the history.
  It appears only when the report month is the last complete month.
- **How a number is counted**: generated from kpis.yaml (tip, ratio, date column, month-end filters).
  A KPI can override it with `how:`, using {month_full}, {month}, {month_end} and {today}.

---

## Managing users

Who may use the admin page and see the reports is kept in the history database. Admins and reviewers
log in to the admin page with their **email and a password** (only a scrambled "hash" of it is stored).
The report website stays on Cloudflare Access (a one-time code by email).

| Role | Can |
|---|---|
| **Admin** | everything: sync, review drafts, approve, reopen, and add or change people (Users page) |
| **Reviewer** | sync and review drafts; not approve, reopen or change people |
| **Viewer** | see the published reports only (no admin page, so no password) |

Anyone else gets "That email and password don't match" on the login page.

**The first admin** (once, on the server):

```bash
python -m koc_review users create-admin --email asha@kingofcards.in --name "Asha"
```

It asks for the password twice (hidden). With `--temporary` (or with no terminal) it prints a one-time
temporary password instead, which must be changed at the first login. It only works while there is no
active admin.

**Passwords**: at least 10 characters, not the email address, and nothing common like "password123". A
few unrelated words together work well ("tall green lantern 42").

**Add someone**: admin page → **Users** → Add someone (email, name, role). Admins and reviewers get a
**temporary password**, shown once with a Copy button: give it to them in person or by phone, not by
email. When they log in with it, they must choose their own password before anything else.
**Change a role**: pick the new role next to the person → Change (a viewer made reviewer or admin gets a
temporary password).
**Reset a password**: **Reset password** next to the person: a new temporary password, shown once. It
logs them out everywhere and unlocks the account.
**Remove someone**: **Switch off**. They are logged out at once. Nobody is ever deleted, so their history
stays; **Switch back on** undoes it. The only active admin can't be switched off or made a reviewer or
viewer: make someone else an admin first.

**Change your own password**: **Change password** in the header. You stay logged in there and are logged
out everywhere else.

**Forgot password**: the login page's "Forgot your password?" emails a link that works for 30 minutes,
once (needs `SMTP_*`, `MAIL_FROM` and an `https://` `ADMIN_URL`). The page gives the same answer whether
or not the email is on the list. Without email set up it says "Ask an admin to reset your password."

**Locked out**: 5 wrong passwords in a row lock the account for 15 minutes ("Too many attempts. Try again
in 15 minutes."). Wait, or ask an admin to **Reset password** (unlocks at once). The page shows "locked
until …" next to the person. Too many tries from one connection (30 in 15 minutes) are refused the same
way.

**Logged out by itself**: after 8 hours without using the page, and whenever the password changes.

**Emergency** (nobody can log in, or the only admin forgot their password), on the server:

```bash
python -m koc_review users set-password --email asha@kingofcards.in     # asks for a new one
python -m koc_review users set-password --email asha@kingofcards.in --temporary
```

It works for admins and reviewers, unlocks the account and logs them out everywhere.

Every change is recorded in the `user_audit` table (who, what, which person, when): people added,
roles changed, switched off and on, logins, failed logins, lockouts, password changes and resets. The last
15 are listed under "Recent changes". Each person's last visit to the admin page is shown.

**Cloudflare Access** is updated by itself after each change (report website: every active user; admin
page: admins and reviewers; docs/DEPLOY.md section 15). If the page says "Cloudflare not connected",
also add or remove the email in Cloudflare Access by hand. To send the whole list again:

```bash
python -m koc_review users sync-access
python -m koc_review users list          # everyone, with role, status and last sign-in
```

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

## How a KPI is judged (there are no targets)

Every KPI is compared with one other month: last month by default (the dashboard's Compare with
calendar also offers the same month last year, any earlier month and **No comparison**, which shows
each number on its own with the "this month only" feedback). There are no averages. A KPI
is Better / Worse when it is more than `steady_pct` (default 5%, 25% for small numbers) away from
that month, the good or the bad way, otherwise About the same. Neutral KPIs only say More / Less /
Same. Nothing has to be agreed or imported.

To change how sensitive a KPI is, set `steady_pct:` on it in `kpis.yaml`. To stop judging a KPI,
set `judged: false` or `direction: neutral` (shown as Up / Down in grey). The old fields `target`,
`target_source`, `target_basis`, `warn_pct` and `ask_target` are refused by `check` with a message.

## Changing what a card says

Each headline KPI has its own sentences in `kpis.yaml`: `say_up`, `say_down`, `say_same`, `say_only`
(used with No comparison) and `meaning` (the line always on the card), for example
`say_down: "Fewer people visited our stores: {value} in {month}, down from {base} in {base_month}."`.
Placeholders: `{value} {base} {per100} {base_per100} {num} {den} {month} {base_month} {name} {Name}`.
Start with what happened, one idea per sentence, no semicolons. `python -m koc_review check` refuses an
unknown placeholder, a semicolon, `{per100}` on a number that is not a %, or `{num}` / `{den}` on one
that is not a ratio. A KPI without its own sentences gets plain ones made from its direction.

Records to fix (Alert report, `housekeeping: true`) also have `say_open`, what is still open without a
full stop (`"{value} orders are still missing from POS"`), and `fix`, the specific fix (`"Add them in
POS."`). Data to fix then says "46 orders are still missing from POS (62 in October). Add them in POS."

## Grouping drops that have one cause

A department's `follow_on` lists a root cause and the numbers that follow from it:

```yaml
follow_on:
- cause: store_walkins
  effects: [store_orders, store_sales, store_cards_ordered]
  action: "Fewer visitors means fewer chances to sell. Check local promotion, Google listings and ads."
```

When the cause got worse and some effects fell with it, the feedback has one item: the cause's
sentence, "Because of that, orders (539) and store sales (₹84.7 L) also fell.", and one action (the
group's `action`, else the cause's). Effects that did not fall with it stay on their own. A number with
no `action` gets none: there is no general "ask what changed". `importance` (1 = first) orders the
departments in the No comparison summary.

List the effects most important first: the sentence names the first three, then "(6 more in details)".
An effect with a long name can have `short:` for that list. A win (Better) is listed under What went well
only when it moved at least `min_win_pct` (default 10%, in `settings.kpi_defaults`) and `min_win_units`
(default 5 for counts and ₹, 5 points for %, 0.5 days or hours, 5 minutes), as the card rounds them; set
either on a KPI to change it. Numbers still to confirm are not under Data to fix: their ⚠ Not confirmed
badge says so.

## A cross-check in verify.md says MISMATCH

`backend/output/fetch/verify.md` (and the run log) compare:

- **Store Sales Orders** with the Orders card on the POS report's Over view page. A small difference
  usually means Power BI refreshed between the two reads: re-run `fetch`. A lasting difference means
  the card's measure changed: compare it in `discover` output.
- **Staff conversion**: the report's "Executive conv %" against our customers who ordered ÷
  customers attended, per executive. Names never appear in the mismatch line.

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
4. When it matches, replace `confirm: true` with `verified: true` and save the reading with
   `python -m koc_review checks add` (only a saved reading turns it ✓). Give it a plain `name`, a
   one-line `tip` ("what this means") and, for the dashboard, a `block`. It is judged against its
   previous month once that month has data; leave it unjudged with `info_only: true`,
   `judged: false` or `direction: neutral`. Add the rename to `docs/KPI_NAMES.md`.
5. Commit, then `git pull` on the server. If `frontend/` changed, also run `npm run build`.

Rules for KPIs: only aggregates, never row-level data (the HR and POS datasets hold Aadhaar,
salary, customer names and phone numbers). In the POS report, never fetch Quantity comparison,
Customer location rows, Bitespeed rows, Kwik Engage phone rows or Photographer rows: totals only.
Staff names may appear in the dashboard's staff table, never in the AI input. No measures that depend on today's date (Current/Previous
Month/Week/Day, Growth %).

## AI feedback

Set `FEEDBACK_PROVIDER` (`claude`, `gemini` or `ollama`) and its key or model in `.env`. The AI
gets only the computed summary (department and KPI names, values, the comparison month's value and change, trend words,
changes, momentum, notes, Store Sales aggregates), never row-level data or people's names. Its text
is checked: every number in it must appear in the input, it may not talk about targets (target,
goal, on / off track, missed), and trend words must match the input. If it fails (after one retry), or the call fails, the rule-based feedback is used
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
- **Test without sending**: `python -m koc_review run --month YYYY-MM --dry-run` writes the admin
  email (when something failed) to `backend/output/email/YYYY-MM-failure.eml`. The management email
  is sent only by `approve`.

## Stuck lock

"another run is in progress" with no run active means a crashed run left `backend/output/run.lock`
behind. Delete it. A lock older than 12 hours is ignored anyway.
