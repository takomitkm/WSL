#!/usr/bin/env bash
# Robust per-boot timing using journalctl -o export (monotonic timestamps are immune
# to the rtc sync / batch-flush artifacts that corrupt short-precise wall-clock order).
# For each retained boot: t0=first record, login-request, logind Started, user@1000 Started,
# CreateLoginSession timeout — all as monotonic microseconds where available.
set -u
for b in $(journalctl --list-boots --no-pager | awk '{print $1}'); do
    first=$(journalctl -b "$b" -o monotonic --no-pager 2>/dev/null | head -1 | cut -c1-14)
    [ -z "$first" ] && continue
    # login[pid]: pam_unix(login:session) first occurrence  -> when /init sent the request
    lr=$(journalctl -b "$b" -o monotonic --no-pager 2>/dev/null | grep -m1 'pam_unix(login:session): session opened')
    ct=$(journalctl -b "$b" -o monotonic --no-pager 2>/dev/null | grep -m1 'CreateLoginSession')
    ls=$(journalctl -b "$b" -o monotonic --no-pager 2>/dev/null | grep -m1 'Started systemd-logind.service')
    us=$(journalctl -b "$b" -o monotonic --no-pager 2>/dev/null | grep -m1 'Started user@1000.service')
    [ -z "$ct" ] && continue   # only boots that hit a session timeout matter here
    echo "=== BOOT $b (boot0=$first) ==="
    echo "  login_req : ${lr:0:16} ${lr##*tkmnopc }"
    echo "  ctimeout  : ${ct:0:16} ${ct##*unknown }"
    echo "  logind_st : ${ls:0:16} ${ls##*tkmnopc }"
    echo "  user1000_st: ${us:0:16} ${us##*tkmnopc }"
done
echo "DONE"
