#!/usr/bin/env bash
# Full journal dump for the two warning-positive boot windows + per-boot census.
set -u
echo "########## WINDOW iter14: 2026-12-27 04:01:38 .. 04:03:55 ##########"
journalctl --no-pager -o short-precise --since "2026-12-27 04:01:38" --until "2026-12-27 04:03:55" 2>/dev/null | head -400
echo
echo "########## WINDOW iter17: 2026-12-27 04:07:55 .. 04:09:25 ##########"
journalctl --no-pager -o short-precise --since "2026-12-27 04:07:55" --until "2026-12-27 04:09:25" 2>/dev/null | grep -Ei 'CreateLoginSession|logind|user@1000|login\[|pam|power off|Startup finished|kernel: Linux|systemd\[1\]: (Starting|Started|Reached)' | head -200
echo
echo "########## PER-BOOT CENSUS: CreateLoginSession timeouts / logind+user@ start ##########"
for b in $(journalctl --list-boots --no-pager | awk '{print $1}'); do
  first=$(journalctl -b "$b" --no-pager -o short-precise 2>/dev/null | head -1 | cut -c1-32)
  if [ "$b" = "-27" ] || [ "$b" -ge -2 ] 2>/dev/null; then :; fi
  cl=$(journalctl -b "$b" --no-pager -o short-precise 2>/dev/null | grep -c 'CreateLoginSession')
  li=$(journalctl -b "$b" --no-pager -o short-precise 2>/dev/null | grep -m1 'Started systemd-logind' | cut -c1-32)
  us=$(journalctl -b "$b" --no-pager -o short-precise 2>/dev/null | grep -m1 'Started user@1000' | cut -c1-32)
  ws=$(journalctl -b "$b" --no-pager -o short-precise 2>/dev/null | grep -c 'Failed to start the systemd user session')
  echo "boot[$b] first=[$first] CreateLoginSession=$cl logind_started=[$li] user1000_started=[$us] warn_in_journal=$ws"
done
