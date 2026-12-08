#!/usr/bin/env bash
# Unattended daily run: choose a topic, research, write, fact-check, render, (optionally) upload.
# Example crontab entry (06:17 every day, and again later to finish an interrupted run):
#   17 6,12 * * * /path/to/current-event/scripts/daily.sh >> /path/to/current-event/runs/cron.log 2>&1
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f .venv/bin/activate ]; then . .venv/bin/activate; fi
mkdir -p runs
exec 9>runs/.daily.lock
flock -n 9 || { echo "$(date -Is) another run is active"; exit 0; }
exec explainer daily
