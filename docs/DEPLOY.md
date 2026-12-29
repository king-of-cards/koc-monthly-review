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

## 8. Schedule: a daily sync at 09:00 IST

`schedule-tick` runs every day at 09:00 IST. From the 3rd to the 10th of each month it syncs the
previous month (November from 3 to 10 December), unless that month is already approved, and emails the
admin (`ADMIN_EMAIL`) a short note: the draft is ready (how many numbers match Power BI, Needs re-check,
Data to fix), or what failed. Other days it does nothing. It never publishes and never emails
management: an admin approves the month (admin page, or `python -m koc_review approve`; see
docs/OPERATIONS.md). Waiting until the 3rd gives the month's data two days to settle.

The quick way: `backend/scripts/install_cron.sh` (add `--utc` on Ubuntu/Debian with a UTC clock).
It installs or replaces the line below (and removes the old monthly `koc_review run` line). By hand,
`crontab -e`:

**If your cron supports `CRON_TZ`** (cronie: Amazon Linux, RHEL, Fedora):

```cron
CRON_TZ=Asia/Kolkata
0 9 * * * cd /home/koc/koc-monthly-review/backend && .venv/bin/python -m koc_review schedule-tick >> output/logs/cron.log 2>&1
```

**On Ubuntu/Debian** the default cron ignores `CRON_TZ`: keep UTC and schedule 03:30 UTC (09:00 IST):

```cron
30 3 * * * cd /home/koc/koc-monthly-review/backend && .venv/bin/python -m koc_review schedule-tick >> output/logs/cron.log 2>&1
```

Check it with `crontab -l`, and the months with `.venv/bin/python -m koc_review status`. Try a day by
hand: `python -m koc_review schedule-tick --dry-run` (the admin email goes to `output/email/`).

A sync takes a lock (`backend/output/run.lock`), so two syncs (or a sync and an approval) never
overlap, whether they come from cron, the command line or the admin page. A lock older than 12 hours
is treated as left over from a crash.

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

## 13. Publishing happens at approval

A sync never uploads anything. When an admin approves a month, the report website is rebuilt with the
approved months only and uploaded (with `PUBLISH=cloudflare`), and the management email is sent
(skip it with `approve --no-email` when the website is the delivery). See docs/OPERATIONS.md.

---

## Running from the office PC (Windows Task Scheduler)

Use this instead of a server, or as a stopgap. The PC must be switched on at 09:00 on the sync days
(the 3rd to the 10th).

1. Set up the repo, the venv, `npm run build`, `.env` and `python -m koc_review login`, as above.
   On this PC, always run Python as `backend\.venv\Scripts\python.exe -m ...`: Application Control
   blocks the `.exe` launchers.
2. Test it: `backend\.venv\Scripts\python.exe -m koc_review run --month 2026-11 --dry-run`.
3. Create the task, as the Windows user who ran `login`: run `backend\scripts\schedule_windows.cmd`
   from **Command Prompt** (add `--with-admin` to also start the admin app at start-up, section 14
   Option B). It creates or replaces the task "KOC Monthly Review", which runs `schedule-tick` every day
   at 09:00. By hand (in `cmd.exe`, because PowerShell 5.1 mangles the `\"` quoting):

   ```bat
   schtasks /Create /TN "KOC Monthly Review" /SC DAILY /ST 09:00 /TR "\"C:\koc-monthly-review\koc-monthly-review\backend\.venv\Scripts\python.exe\" -m koc_review schedule-tick"
   ```

   (All paths in the code are absolute, so the task needs no working directory.)

   The PC's clock must be on India Standard Time. The task runs as the user who created it, and the
   saved login in `backend\.token_cache.json` belongs to that user.
4. In Task Scheduler (`taskschd.msc`), open the task's **Settings** tab and tick **Run task as soon
   as possible after a scheduled start is missed**. A PC that was off at 09:00 then catches up.
5. Test the task once: right-click it and choose **Run**, then check `python -m koc_review history`
   and `backend\output\logs\`.

To stop it: `Unregister-ScheduledTask -TaskName "KOC Monthly Review"` (or `schtasks /Delete /TN "KOC Monthly Review"`).

---

## 14. The admin app (Sync, Review, Approve)

`python -m koc_review serve` is a small web app for admins: the list of months with their status, and
**🔄 Sync**, **👁 Review draft**, **✅ Approve & publish** and **↩ Reopen** buttons. They call the same
code as the command line (`run`, `approve`, reopen), one job at a time (shared with the command line's
lock), and show the progress live. Managers keep using the report website (section 12); the admin app
is separate, for admins and reviewers only (roles: docs/OPERATIONS.md "Managing users").

**Sign-in.** Every page needs an **email + password** login (admins and reviewers; docs/OPERATIONS.md
"Managing users"). The app never faces the internet directly: it listens on `127.0.0.1:8085` and is
reached through a **Cloudflare Tunnel**. When `CF_ACCESS_TEAM_DOMAIN` and `CF_ACCESS_AUD` are set,
**Cloudflare Access** is an extra layer in front: Access signs every request it lets through, and the app
checks that signature on every request (the team's public keys, the audience, the expiry) before the
login page even shows. Both must pass. What the person may do is their role in the `users` table. The
signed-in email is recorded as who synced, approved or reopened.

**HTTPS is required.** The login cookie is `Secure` (also HttpOnly, SameSite=Lax, 8 hours, sliding
while in use), so browsers only send it over HTTPS. The Cloudflare Tunnel hostname is HTTPS already. Never
open the app over plain `http://` from another computer: logging in will seem to work and then bounce
back to the login page. (`http://127.0.0.1` / `http://localhost` on the server itself is fine for
testing: browsers treat it as secure.) Password reset links are only emailed when `ADMIN_URL` starts with
`https://`.

Set in `.env`:

| Key | Value |
|---|---|
| `CF_ACCESS_TEAM_DOMAIN` | your Zero Trust team domain, e.g. `kingofcards.cloudflareaccess.com` |
| `CF_ACCESS_AUD` | the Access application's **Application Audience (AUD) Tag** (step 4 below) |
| `ADMIN_URL` | the admin app's `https://` address: linked in the daily sync email and in password reset emails |
| `SMTP_*`, `MAIL_FROM` | (section 5) also send the "forgot password" links; without them the page says "Ask an admin" |

The first admin is made on the server: `python -m koc_review users create-admin --email … --name "…"`
(docs/OPERATIONS.md).

`ADMIN_DEV_USER` and `ADMIN_DEV_SKIP_LOGIN` are for local development only. With `serve --host 127.0.0.1`,
`ADMIN_DEV_USER` skips the Cloudflare check for requests from the same computer that did not come through
Cloudflare; the login page still applies unless `ADMIN_DEV_SKIP_LOGIN=true` is also set. **Never set
either on a server**; `serve` refuses to start with them on any other address.

### Option A: AWS EC2 (recommended)

1. **Instance**: Ubuntu 24.04, t3.small is enough, in the **same region as the RDS database**. Security
   group: no inbound rules are needed for the app (the tunnel connects outwards); SSH from your IP only.
2. **Install** as in sections 1–7 (Python 3.12 venv, `pip install -e .`, `npm run build`, `.env`,
   `python -m koc_review login`), plus Chromium for the PDFs:

   ```bash
   sudo apt install -y chromium-browser || sudo snap install chromium
   # if it isn't found automatically, set BROWSER_PATH=/snap/bin/chromium in .env
   ```
3. **The app as a service**, `/etc/systemd/system/koc-admin.service`:

   ```ini
   [Unit]
   Description=KOC Monthly Review admin app
   After=network-online.target

   [Service]
   User=koc
   WorkingDirectory=/home/koc/koc-monthly-review/backend
   ExecStart=/home/koc/koc-monthly-review/backend/.venv/bin/python -m koc_review serve --host 127.0.0.1 --port 8085
   Restart=on-failure

   [Install]
   WantedBy=multi-user.target
   ```

   ```bash
   sudo systemctl daemon-reload && sudo systemctl enable --now koc-admin
   systemctl status koc-admin            # logs: journalctl -u koc-admin
   ```
4. **Cloudflare Tunnel and Access** (Cloudflare dashboard → Zero Trust):
   - Networks → Tunnels → **Create a tunnel** (cloudflared), name it `koc-admin`, and run the install
     command it shows on the server (`sudo cloudflared service install <token>`).
   - In the tunnel, add a **public hostname**: `admin-reports.<your domain>` (or a hostname Cloudflare
     provides) → service `http://localhost:8085`.
   - (Recommended, an extra layer in front of the password login) Access → Applications → **Add an
     application** → Self-hosted, the same hostname. Policy: **Allow**,
     include **Emails** = the admins only. Copy its **Application Audience (AUD) Tag** into
     `CF_ACCESS_AUD`, and the team domain into `CF_ACCESS_TEAM_DOMAIN`; then
     `sudo systemctl restart koc-admin`.
5. **The daily sync**: `backend/scripts/install_cron.sh --utc` (section 8).
6. **RDS security group**: allow inbound **MySQL/Aurora (3306)** from the EC2 instance only: either the
   instance's security group as the source (best), or its private IP `/32`. If the database is reached
   over the internet, allow the instance's public (Elastic) IP `/32`. Never `0.0.0.0/0`.

Check: open `https://admin-reports.<your domain>/`; Cloudflare asks you to sign in, then the months
list shows "Signed in as <your email>".

### Option B: an always-on Windows PC

1. Set up the repo as in "Running from the office PC" above.
2. `backend\scripts\schedule_windows.cmd --with-admin` creates both tasks: the daily `schedule-tick`
   at 09:00, and the admin app (`serve --host 127.0.0.1 --port 8085`) at start-up.
3. Install **cloudflared** (from Cloudflare's downloads page) and run the tunnel as a Windows service:
   `cloudflared.exe service install <token>` (from the tunnel's page, step 4 of Option A), with the
   public hostname pointing to `http://localhost:8085`, and the same Access application.
4. The RDS security group must allow the office's public IP on 3306 (`/32`), as in Option A step 6.

Windows Application Control may block `cloudflared.exe` (it blocks unsigned or unknown `.exe` files;
this is also why Python is always run as `.venv\Scripts\python.exe -m ...`). If it does, use Option A.

### Packages

FastAPI, uvicorn (the plain one, not `uvicorn[standard]`) and PyJWT are pure Python. FastAPI needs
pydantic, whose core is a compiled wheel, and PyJWT checks signatures with `cryptography` (also
compiled); both are already installed for the sign-in library (msal) and load under Application Control
on the office PC. Run the app as `python -m koc_review serve`, never through an `.exe` launcher.

---

## 15. Users and Cloudflare Access

Who may see what is kept in the history database (`users` table; docs/OPERATIONS.md "Managing users").
When an admin adds someone, changes a role or switches someone off or on, the app updates Cloudflare
Access to match:

| Access application | Who is allowed |
|---|---|
| the report website (Pages, section 12) | every active user: admins, reviewers, viewers |
| the admin page (section 14) | active admins and reviewers |

For each, the app keeps one **reusable Access policy** of its own, "KOC Monthly Review – report users
(managed)" and "KOC Monthly Review – admin users (managed)", and rewrites its email list. The first sync
creates the policy and attaches it to the app (first in order); the app's other settings and policies are
kept.

**1. The API token.** Cloudflare dashboard → My Profile → **API Tokens** → Create Token → **Custom token**:
- Permissions: **Account** · **Access: Apps and Policies** · **Edit**
- Account resources: Include · your account
- (optional) Client IP filtering: the server's IP

Copy it into `CLOUDFLARE_ACCESS_API_TOKEN`. It is separate from the Pages token (`CLOUDFLARE_API_TOKEN`)
and is never logged or shown. `CLOUDFLARE_ACCOUNT_ID` (section 12) is used for both.

**2. The two application ids.** Zero Trust → Access → **Applications** → open the application → the id
is in the address bar (`…/access/apps/<id>/…`), or on its Overview tab as "Application ID". Or list them:

```bash
curl -s -H "Authorization: Bearer $CLOUDFLARE_ACCESS_API_TOKEN" \
  "https://api.cloudflare.com/client/v4/accounts/$CLOUDFLARE_ACCOUNT_ID/access/apps" | python -m json.tool | grep -E '"(id|name|domain)"'
```

Put the report website's id in `CF_ACCESS_REPORTS_APP_ID` and the admin page's in `CF_ACCESS_ADMIN_APP_ID`
(the admin page's AUD tag stays in `CF_ACCESS_AUD`). Restart the admin app.

**3. First sync.** `python -m koc_review users sync-access` (or "Send the whole list to Cloudflare now"
on the Users page). It prints "Cloudflare updated: N people allowed on …" for each app.

**4. Remove the old hand-made policies.** If the apps still have an older "allow these emails" policy
(the *Management* policy of section 12, the admins policy of section 14), delete it once the managed one
is in place: Cloudflare lets someone in if **any** Allow policy matches, so a person switched off here
would still get in through the old one.

Without these settings the app keeps working: the Users page says "Cloudflare not connected: also add
this email in Cloudflare Access by hand". If an update fails (for example the token lacks the
permission), the page says so; fix it and press "Send the whole list to Cloudflare now".

Someone switched off loses the admin page at once (the app checks the list on every click). Their
Cloudflare session to the report website lasts until it expires (the application's session duration,
24 hours by default); shorten it in the application's settings if that matters.

