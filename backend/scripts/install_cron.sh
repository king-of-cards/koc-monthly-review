#!/usr/bin/env sh
# KOC Monthly Review: install (or replace) the cron line for the monthly run.
# It runs on the 3rd of every month at 09:00 IST and reports on the previous month (the last
# complete month), so the month's data has two days to settle.
# Usage: backend/scripts/install_cron.sh [--utc]   (--utc: the server clock is UTC and cron has no
# CRON_TZ, e.g. Ubuntu/Debian: schedule 03:30 UTC = 09:00 IST)
set -eu
BACKEND=$(cd "$(dirname "$0")/.." && pwd)
CMD="cd $BACKEND && .venv/bin/python -m koc_review run >> output/logs/cron.log 2>&1"
if [ "${1:-}" = "--utc" ]; then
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
