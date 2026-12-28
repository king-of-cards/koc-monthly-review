#!/usr/bin/env sh
# KOC Monthly Review: install (or replace) the cron line for the monthly run.
# It runs on the 3rd of every month at 09:00 IST and reports on the previous month (the last
# complete month), so the month's data has two days to settle.
# Usage: backend/scripts/install_cron.sh [--utc] [--no-email]
#   --utc: the server clock is UTC and cron has no CRON_TZ (e.g. Ubuntu/Debian: 03:30 UTC = 09:00 IST)
#   --no-email: run --no-email (the report website is the delivery: PUBLISH=cloudflare in .env)
set -eu
BACKEND=$(cd "$(dirname "$0")/.." && pwd)
UTC=no
ARGS=""
for a in "$@"; do
  case "$a" in
    --utc) UTC=yes ;;
    --no-email) ARGS=" --no-email" ;;
    *) echo "unknown option: $a (use --utc and/or --no-email)"; exit 1 ;;
  esac
done
CMD="cd $BACKEND && .venv/bin/python -m koc_review run$ARGS >> output/logs/cron.log 2>&1"
if [ "$UTC" = "yes" ]; then
  LINES="30 3 3 * * $CMD"
else
  LINES="CRON_TZ=Asia/Kolkata
0 9 3 * * $CMD"
fi
mkdir -p "$BACKEND/output/logs"
# drop an earlier KOC line (and its CRON_TZ line), keep everything else
( crontab -l 2>/dev/null | grep -v "koc_review run" | grep -v "^CRON_TZ=Asia/Kolkata$" || true; echo "$LINES" ) | crontab -
echo "Installed: the 3rd of every month at 09:00 IST, reporting on the previous month."
crontab -l | grep -B1 "koc_review run"
