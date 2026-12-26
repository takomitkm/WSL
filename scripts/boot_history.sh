#!/usr/bin/env bash
# List per-boot "Startup finished" userspace durations across retained journals.
set -u
for b in $(journalctl --list-boots --no-pager | awk '{print $1}'); do
    t=$(journalctl -b "$b" --no-pager 2>/dev/null | grep -m1 'Startup finished')
    echo "$b :: $t"
done
echo '---- boots where wsl reported session failure ----'
for b in $(journalctl --list-boots --no-pager | awk '{print $1}'); do
    if journalctl -b "$b" --no-pager 2>/dev/null | grep -qi 'Failed to start the systemd user session'; then
        echo "BOOT $b HAS WARNING"
    fi
done
echo '---- landscape history ----'
journalctl --no-pager 2>/dev/null | grep -iE 'landscape-client.*(Starting|Finished|Failed|Startup|Timed out)' | head -40
