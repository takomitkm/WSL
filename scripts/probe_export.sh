#!/usr/bin/env bash
set -u
B=e9f37985c99844789b20fcebf43b467f
echo "### export sample around CreateLoginSession (boot $B)"
journalctl -b "$B" -o export --no-pager 2>&1 | grep -B4 -A12 'CreateLoginSession' | head -40
echo "### __MONOTONIC presence check"
journalctl -b "$B" -o export --no-pager 2>&1 | grep -c '^__MONOTONIC=' || true
echo "### short-precise anchors"
journalctl -b "$B" -o short-precise --no-pager 2>&1 | grep -E \
  'Linux version|pam_unix\(login:session\): session opened|CreateLoginSession|Starting systemd-logind.service|Started systemd-logind.service|Starting user@1000.service|Started user@1000.service|Startup finished in [0-9.]+s\.$' \
  | head -20
