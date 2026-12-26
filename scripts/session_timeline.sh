#!/usr/bin/env bash
# Forensic timeline for the two warning-positive boots (read-only).
# usage: session_timeline.sh <YYYY-MM-DD> <HH:MM:SS>  (boot anchor approx)
set -u
start="${1:-2026-12-27 04:07:50}"
end="${2:-2026-12-27 04:10:30}"
echo "### window: $start .. $end"
journalctl --no-pager -o short-precise --since "$start" --until "$end" 2>/dev/null \
  | grep -Ei 'wslbridge|session|user@|logind|pam|systemd-user|getty|login' \
  | head -120
