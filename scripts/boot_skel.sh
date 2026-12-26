#!/usr/bin/env bash
# For selected boots, print the timing skeleton: CreateLoginSession / login / logind / user@1000 / poweroff.
set -u
for b in -8 -6 -5 -3 0; do
  echo "################ BOOT $b ################"
  journalctl -b "$b" --no-pager -o short-precise 2>/dev/null | grep -Ei \
    'CreateLoginSession|pam_unix\(login|pam_unix\(systemd-user|Started systemd-logind|Starting systemd-logind|Started user@1000|Starting user@1000|New session|system will power off|Startup finished in [0-9.]+s\.$' \
    | cut -c1-200
done
echo "################ list-boots now ################"
journalctl --list-boots --no-pager | tail -8
