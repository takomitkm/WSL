#!/usr/bin/env bash
# Exact per-boot timeline skeleton with kernel-start anchor for the 20 test boots.
set -u
for b in $(journalctl --list-boots --no-pager | awk '{print $1}' | grep -E '^-'); do
  first=$(journalctl -b "$b" --no-pager -o short-precise 2>/dev/null | grep -m1 'kernel: Linux version' | cut -c1-32)
  [ -z "$first" ] && continue
  t=$(journalctl -b "$b" --no-pager -o short-precise 2>/dev/null | grep -E \
    'CreateLoginSession|pam_unix\(login:session\): session opened|Starting systemd-logind.service|Started systemd-logind.service|Starting user@1000.service|Started user@1000.service|systemd\[1\]: Startup finished in [0-9.]+s\.$' \
    | cut -c1-32 | paste -sd'|' -)
  echo "BOOT[$b] kernel=$first | $t"
done
