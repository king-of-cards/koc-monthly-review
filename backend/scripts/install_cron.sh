#!/usr/bin/env sh
# KOC Monthly Review: install (or replace) the daily cron line for the automatic sync.
# `schedule-tick` runs every day at 09:00 IST. From the 3rd to the 10th it syncs the previous month (a
# draft, never published) unless that month is already approved, and emails the admin a short note.
# Other days it does nothing. Approving and publishing is done by an admin (admin page or `approve`).
# Usage: backend/scripts/install_cron.sh [--utc]
#   --utc: the server clock is UTC and cron has no CRON_TZ (e.g. Ubuntu/Debian: 03:30 UTC = 09:00 IST)
set -eu
BACKEND=$(cd "$(dirname "$0")/.." && pwd)
UTC=no
for a in "$@"; do
  case "$a" in
    --utc) UTC=yes ;;
    *) echo "unknown option: $a (use --utc)"; exit 1 ;;
  esac
done
CMD="cd $BACKEND && .venv/bin/python -m koc_review schedule-tick >> output/logs/cron.log 2>&1"
if [ "$UTC" = "yes" ]; then
  LINES="30 3 * * * $CMD"
else
  LINES="CRON_TZ=Asia/Kolkata
0 9 * * * $CMD"
fi
mkdir -p "$BACKEND/output/logs"
# drop earlier KOC lines (the old monthly run, an earlier tick, their CRON_TZ line), keep everything else
( crontab -l 2>/dev/null | grep -v "koc_review run" | grep -v "koc_review schedule-tick" \
    | grep -v "^CRON_TZ=Asia/Kolkata$" || true; echo "$LINES" ) | crontab -
echo "Installed: every day at 09:00 IST (syncs the previous month from the 3rd to the 10th)."
crontab -l | grep -B1 "koc_review schedule-tick"
