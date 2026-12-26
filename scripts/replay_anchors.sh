#!/usr/bin/env bash
# Replay anchors for the 5 timeout boots (correct boot-id mapping 2026-12-27 05:3x):
#  -9 86a268b5=iter12  -7 1012d462=iter14  -6 503e67d8=iter15  -4 e9f37985=iter17  -1 2ce76768=iter20
set -u
declare -A IDS=(
  [iter12]=86a268b5fbac4e1295276c685f340f48
  [iter14]=1012d462f05e4ad6a2020dc668651b5e
  [iter15]=503e67d8f9034e21a029b85cb056c20c
  [iter17]=e9f37985c99844789b20fcebf43b467f
  [iter20]=2ce767682e0a47b79c08144807ec4bb5
)
for name in iter12 iter14 iter15 iter17 iter20; do
  b=${IDS[$name]}
  echo "==== $name ($b) ===="
  journalctl -b "$b" -o short-precise --no-pager 2>/dev/null | grep -E \
    'Linux version|pam_unix\(login:session\): session opened|CreateLoginSession|Starting systemd-logind.service|Started systemd-logind.service|Starting user@1000.service|Started user@1000.service|systemd\[1\]: Startup finished in [0-9.]+s\.$' \
    | sed -E 's/ tkmnopc / | /' | head -14
done
echo DONE
