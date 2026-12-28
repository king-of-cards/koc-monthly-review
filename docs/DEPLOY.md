# Deploying the KOC Monthly Review

The review runs once a month on a small Linux server (AWS or GCP), or on the office PC with
Windows Task Scheduler. It needs outbound HTTPS to Power BI (`api.powerbi.com`,
`login.microsoftonline.com`), to your SMTP server, and to the AI provider if one is used.
It never writes to Power BI: the code only sends GET requests and DAX read queries. Optional: the history
in MySQL on AWS RDS (section 11) and the reports on a website on Cloudflare Pages behind Cloudflare
Access (section 12).

Allow about 30 minutes for the first setup.

---

## 1. Server

Any small instance will do: 1 vCPU and 1–2 GB RAM, for example AWS `t3.small` or GCP `e2-small`.

Recommended: Ubuntu 22.04/24.04, Debian 12 or Amazon Linux 2023.

| Need | Version |
|---|---|
| Python | 3.11 or newer |
| Node.js | 20 or newer (only for the one-off dashboard build) |
| git | any |

```bash
# Ubuntu / Debian
sudo apt update && sudo apt install -y git python3 python3-venv python3-pip nodejs npm
# Amazon Linux 2023
sudo dnf install -y git python3.11 nodejs npm cronie && sudo systemctl enable --now crond

python3 --version   # 3.11+
node --version      # v20+ (if the distro's Node is older, install it from nodesource.com)
```

Create a user for the job, so it doesn't run as root:

```bash
sudo useradd -m -s /bin/bash koc
sudo -iu koc
```

## 2. Clone

```bash
git clone https://github.com/king-of-cards/koc-monthly-review.git
cd koc-monthly-review
```

The examples below assume the repo is at `/home/koc/koc-monthly-review`.

## 3. Python environment

```bash
cd backend
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m pytest -q          # all tests should pass
```

## 4. Build the dashboard template

```bash
cd ../frontend
npm ci            # or: npm install
npm run build     # -> frontend/dist/index.html (one self-contained file)
```

Rebuild the template after every `git pull` that changes `frontend/`.

## 5. `.env`

```bash
cd ..
cp .env.example .env
chmod 600 .env
nano .env
```

| Key | Value |
|---|---|
| `POWERBI_AUTH_MODE` | `user` |
| `POWERBI_TENANT_ID`, `POWERBI_CLIENT_ID` | the Azure app registration's IDs (no client secret is used) |
| `POWERBI_WORKSPACE_ID` | `8968b793-d9b1-4b90-821a-cac75e2bd927` (Internal Reports) |
| `FEEDBACK_PROVIDER` | `rules` to start with; later `claude`, `gemini` or `ollama` |
| `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` / `OLLAMA_URL` + `OLLAMA_MODEL` | only for the provider you choose |
| `CLAUDE_MODEL` / `GEMINI_MODEL` | optional; defaults `claude-opus-5-5` / `gemini-3.5-flash-lite`. Change them here when a provider retires a model (the run log and `history` show the model used) |
| `GEMINI_FALLBACK_MODEL` | optional, empty by default: a Gemini model tried (with `GEMINI_API_KEY`) when the provider is still busy (HTTP 503 / 429) after every retry, before the rules. The run prints "Feedback written by: …" |
| `REPORT_PILOT` | `true` while the numbers are being verified: the email subject becomes "KOC Monthly Review (pilot) – …" and the dashboard and feedback report show "Pilot – numbers being verified". Default `false` |
| `SMTP_HOST`, `SMTP_PORT` | e.g. `smtp.office365.com` and `587` (STARTTLS); use `465` for SSL |
| `SMTP_USER`, `SMTP_PASSWORD` | the mailbox that sends; use an app password if the account has MFA |
| `MAIL_FROM` | the sending address |
| `MAIL_TO` | management recipients, comma-separated |
| `ADMIN_EMAIL` | who gets failure emails (expired login, failed report) |

`.env` is git-ignored. Never commit it, never paste it into chat or tickets.

## 6. First Power BI login (interactive, once)

```bash
cd backend
.venv/bin/python -m koc_review login
```

The command prints a URL and a code. Open the URL in any browser (a laptop or phone is fine),
enter the code, and sign in with the Power BI account that has a **Pro licence** and access to
**Internal Reports**. The login is then saved in `backend/.token_cache.json`, and monthly runs
sign in silently from it.

**Alternative: copy the saved login from the office PC.** The token cache is a plain file, so you
can copy it instead of logging in on the server:

```bash
# from the PC (Git Bash), once you have logged in there
scp backend/.token_cache.json koc@SERVER:/home/koc/koc-monthly-review/backend/.token_cache.json
# on the server
chmod 600 /home/koc/koc-monthly-review/backend/.token_cache.json
```

The cache holds a refresh token, which is as sensitive as a password. Keep it at `chmod 600`,
never commit it (it is git-ignored), and never email it.

Check the login:

```bash
.venv/bin/python -m koc_review check
.venv/bin/python -m koc_review fetch --months 2      # quick read-only test against Power BI
```

## 7. Test with a dry run

```bash
.venv/bin/python -m koc_review run --month 2026-11 --dry-run
echo "exit code: $?"      # 0 ok, 1 partial (a report failed), 2 failed
.venv/bin/python -m koc_review history
```

A dry run reads Power BI and writes everything as normal, but the emails go to files instead of
being sent:

- `backend/output/reports/2026-11-dashboard.html`: the dashboard
- `backend/output/history/koc_review.db` and `backend/output/history/2026-11.json`: the history
- `backend/output/email/2026-11.eml`: the management email (open it in Outlook or Thunderbird to check)
- `backend/output/logs/<today>.log`: the log

When the `.eml` looks right, send one real email to yourself. Temporarily set `MAIL_TO` to your own
address and run `run --month 2026-11` without `--dry-run`.

## 8. Schedule: the 3rd of each month at 09:00 IST

The run happens on the 3rd of the next month: November is reported on 3 December. The wait gives
the month's data two days to settle (late deliveries, back-dated entries). Without `--month` it reports
on the previous calendar month (the last complete month). It also records today's-value numbers
(such as Card text awaiting approval), which only count for the month within 3 days of its end.

The quick way: `backend/scripts/install_cron.sh` (add `--utc` on Ubuntu/Debian with a UTC clock).
It installs or replaces the line below. To do it by hand:

```bash
crontab -e
```

**If your cron supports `CRON_TZ`** (cronie: Amazon Linux, RHEL, Fedora), add:

```cron
CRON_TZ=Asia/Kolkata
0 9 3 * * cd /home/koc/koc-monthly-review/backend && .venv/bin/python -m koc_review run >> output/logs/cron.log 2>&1
```

**On Ubuntu/Debian** the default cron ignores `CRON_TZ`. There, either set the server's time zone
(`sudo timedatectl set-timezone Asia/Kolkata`) and use the line without `CRON_TZ`, or keep UTC and
schedule 03:30 UTC, which is 09:00 IST:

```cron
30 3 3 * * cd /home/koc/koc-monthly-review/backend && .venv/bin/python -m koc_review run >> output/logs/cron.log 2>&1
```

Check that it is installed with `crontab -l`. After the 3rd, check the run with
`.venv/bin/python -m koc_review history`.

The run takes a lock (`backend/output/run.lock`), so two runs can never overlap. A lock older than
12 hours is treated as left over from a crash.

## 9. Updating

```bash
cd /home/koc/koc-monthly-review
git pull
cd backend && .venv/bin/python -m pip install -e ".[dev]" && .venv/bin/python -m pytest -q
cd ../frontend && npm ci && npm run build
```

## 10. Backups

With the default `DB_BACKEND=sqlite`, everything that can't be rebuilt from git lives in
`backend/output/history/`: the SQLite database and the monthly JSON snapshots. Back up that folder
(an S3/GCS bucket or a disk snapshot), together with `.env` and `backend/.token_cache.json` stored
somewhere safe. With `DB_BACKEND=mysql` the history is in RDS: keep RDS automated backups on (section
11); the JSON snapshots are still written locally as a second copy.

## 11. History in MySQL (AWS RDS)

The history (runs, every month's numbers, feedback, checks, coverage, published reports, run logs)
can live in a MySQL database on AWS RDS instead of the local SQLite file. The tables are created
automatically on the first connection. Only aggregates are stored, never customer names, phone
numbers, addresses or raw rows. Staff names are stored in `breakdowns` (the per-staff table), so keep
access to the database admin-only.

**a. Create the RDS instance.** In the AWS console: RDS → Create database → MySQL 8.0, template
*Free tier* or *Production*, a `db.t4g.micro` is enough. Note the master user and password. Under
*Connectivity*: same VPC as the server; *Public access* **No** if the review runs on an AWS server in
that VPC (Yes only if it runs from the office PC, and then lock the security group to the office IP).
Turn on *Automated backups* (7 days or more).

**b. Security group: port 3306.** Edit the RDS instance's security group → Inbound rules → Add rule:
type *MYSQL/Aurora*, port **3306**, source = the review server's security group (or the office PC's
public IP as `x.x.x.x/32`). Never `0.0.0.0/0`.

**c. Create the database and its user** (once, as the master user; from the server:
`sudo apt install -y mysql-client` or `sudo dnf install -y mariadb105`, then
`mysql -h <endpoint> -u admin -p`):

```sql
CREATE DATABASE koc_review CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'koc_review'@'%' IDENTIFIED BY 'a-long-random-password';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX ON koc_review.* TO 'koc_review'@'%';
FLUSH PRIVILEGES;
```

(`CREATE`, `ALTER` and `INDEX` let the review create and upgrade its own tables. `'%'` can be narrowed
to the server's private IP range, e.g. `'koc_review'@'10.0.%'`.)

**d. `.env`:**

```ini
DB_BACKEND=mysql
MYSQL_HOST=koc-review.xxxxxxxx.ap-south-1.rds.amazonaws.com
MYSQL_PORT=3306
MYSQL_DATABASE=koc_review
MYSQL_USER=koc_review
MYSQL_PASSWORD=a-long-random-password
MYSQL_SSL=true
# optional, to also verify the server's certificate:
# MYSQL_SSL_CA=/home/koc/rds-global-bundle.pem   (https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem)
```

`MYSQL_DB` works as another name for `MYSQL_DATABASE`. `MYSQL_USER` can also be the RDS master user
(e.g. `admin`) instead of the `koc_review` user from step c: simpler, but that user can change every
database on the instance, so a dedicated user is safer. The password is never written to a log, the
console or the database (every log line is scrubbed).

**e. Check the connection:**

```bash
.venv/bin/python -m koc_review db check
```

It prints the server version, the schema version and the rows in every table. A failure says
what's wrong (wrong host, port closed in the security group, wrong password).

**f. Copy the existing history (once):**

```bash
.venv/bin/python -m koc_review db migrate-from-sqlite
```

It copies `backend/output/history/koc_review.db` into MySQL and prints the rows per table. Running it
again copies nothing new. Keep the SQLite file as a backup.

From then on every run writes to MySQL, all of a run in one transaction. If MySQL can't be reached the
run stops at once with a clear message (and an admin email), before fetching anything: nothing is
written anywhere. To go back to SQLite, set `DB_BACKEND=sqlite`.

## 12. Report website on Cloudflare Pages

Every run builds a static website in `backend/output/site/` from the history: an index of every
month (newest first) with **Open report** and **Download PDF**, and `/<YYYY-MM>/` with that month's
dashboard and `report.pdf`. Each month's page is rebuilt from the database on every run, so all months
stay consistent. The site is marked `noindex` and has a `robots.txt` that disallows everything.
Logging in is handled by Cloudflare Access (no login code in the site).

**PDF.** The PDF is printed by headless Edge or Chrome. Windows has Edge already. On a Linux server
install Chromium once: `sudo apt install -y chromium` (Debian) / `sudo snap install chromium`
(Ubuntu) / `sudo dnf install -y chromium` (Amazon Linux 2023 with EPEL), or set `BROWSER_PATH` in
`.env` to the browser.

**a. Create the Pages project** (once). Cloudflare dashboard → *Workers & Pages* → *Create* → *Pages*
→ *Use direct upload* → project name **koc-monthly-review** → upload any small folder (it is replaced
by the first real publish). The site is then at `https://koc-monthly-review.pages.dev`.

**b. Custom domain** (optional). In the project → *Custom domains* → *Set up a custom domain* →
`reports.kingofcards.in` (the DNS record is added for you when the domain is on Cloudflare).

**c. Protect it with Cloudflare Access.** *Zero Trust* → *Access* → *Applications* → *Add an
application* → **Self-hosted**:
- Application name: KOC Monthly Review. Session duration: e.g. 24 hours.
- Application domain: `koc-monthly-review.pages.dev`; add a second domain `*.koc-monthly-review.pages.dev`
  (the per-deployment preview URLs) and, if used, `reports.kingofcards.in`.
- Policy: name *Management*, action **Allow**, include **Emails** → the addresses allowed to read the
  reports (or *Emails ending in* `@kingofcards.in`).
- Authentication: **One-time PIN** (Zero Trust → Settings → Authentication → Login methods → add
  One-time PIN if it isn't listed). Readers get a 6-digit code by email; no passwords to manage.

Open the site in a private window: you should see the Cloudflare Access login, not the report.

**d. API token.** *My Profile* → *API Tokens* → *Create Token* → *Create Custom Token*: permission
**Account → Cloudflare Pages → Edit**, account resources = your account. Copy the token (shown once).

**e. Account ID.** Dashboard → *Workers & Pages* → the right-hand column (*Account ID*), or the
32-character ID in the dashboard URL.

**f. `.env`:**

```ini
PUBLISH=cloudflare
CLOUDFLARE_ACCOUNT_ID=0123456789abcdef0123456789abcdef
CLOUDFLARE_API_TOKEN=the-token
CLOUDFLARE_PAGES_PROJECT=koc-monthly-review
PUBLIC_BASE_URL=https://reports.kingofcards.in      # or https://koc-monthly-review.pages.dev
```

The token is never logged. `run --dry-run` builds the site and the PDF locally but never uploads.
To publish a month again without fetching from Power BI:

```bash
.venv/bin/python -m koc_review publish --month 2026-11
```

After a successful upload the run prints the report's URL and adds a row to the `reports` table
(month, page URL, PDF URL, time, PDF size and SHA-256).

## 13. Schedule with the website instead of email

When the website is the delivery, schedule the run without email (the 3rd at 09:00 IST, as in
section 8):

```bash
backend/scripts/install_cron.sh --no-email            # add --utc on Ubuntu/Debian with a UTC clock
```

which installs

```cron
CRON_TZ=Asia/Kolkata
0 9 3 * * cd /home/koc/koc-monthly-review/backend && .venv/bin/python -m koc_review run --no-email >> output/logs/cron.log 2>&1
```

(or `30 3 3 * * ...` with `--utc`). On the office PC: `backend\scripts\schedule_windows.cmd --no-email`.
With `--no-email` the admin gets no failure email either: check `python -m koc_review history` after
the 3rd, or the run log in `backend/output/logs/`.

---

## Running from the office PC (Windows Task Scheduler)

Use this instead of a server, or as a stopgap. The PC must be switched on at 09:00 on the 3rd.

1. Set up the repo, the venv, `npm run build`, `.env` and `python -m koc_review login`, as above.
   On this PC, always run Python as `backend\.venv\Scripts\python.exe -m ...`: Application Control
   blocks the `.exe` launchers.
2. Test it: `backend\.venv\Scripts\python.exe -m koc_review run --month 2026-11 --dry-run`.
3. Create the task, as the Windows user who ran `login`: run `backend\scripts\schedule_windows.cmd`
   from **Command Prompt**. It creates or replaces the task "KOC Monthly Review", which runs on the 3rd of
   every month at 09:00 and reports on the previous month. To do it by hand (in `cmd.exe`, because
   PowerShell 5.1 mangles the `\"` quoting):

   ```bat
   schtasks /Create /TN "KOC Monthly Review" /SC MONTHLY /D 3 /ST 09:00 /TR "\"C:\koc-monthly-review\koc-monthly-review\backend\.venv\Scripts\python.exe\" -m koc_review run"
   ```

   (PowerShell's `New-ScheduledTaskTrigger` has no monthly option, so use `schtasks`. All paths
   in the code are absolute, so the task needs no working directory.)

   The PC's clock must be on India Standard Time. The task runs as the user who created it, and the
   saved login in `backend\.token_cache.json` belongs to that user.
4. In Task Scheduler (`taskschd.msc`), open the task's **Settings** tab and tick **Run task as soon
   as possible after a scheduled start is missed**. A PC that was off at 09:00 then catches up.
5. Test the task once: right-click it and choose **Run**, then check `python -m koc_review history`
   and `backend\output\logs\`.

To stop it: `Unregister-ScheduledTask -TaskName "KOC Monthly Review"` (or `schtasks /Delete /TN "KOC Monthly Review"`).
