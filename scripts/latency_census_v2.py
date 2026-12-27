#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Monotonic-true census of user-session critical-path milestones, ALL retained boots.

journalctl's DISPLAY monotonic (short-monotonic) is reconstructed from realtime
anchors and shifts when hv_utils RTC sync steps the clock; the stored
__MONOTONIC field in `-o export` is authoritative (for kmsg = kernel timestamp
since VM boot; for journal records = CLOCK_MONOTONIC at receipt). This script
parses -o export and emits one row per instance epoch:

  anchor      = kmsg "Linux version" __MONOTONIC (true VM-kernel time)
  inst_first  = first systemd[1]/journald record of the epoch
  jflush_start/done, localfs, sysinit, basic, dbussock, logind_start/done,
  pam_login, user_start/done, graph_fin (systemd[1] "Startup finished"),
  timeout (each CreateLoginSession timeout), uptime_proxy fields.

Epoch split: each kmsg "Linux version" starts a new distro instance inside one
journal boot (WSL re-creates /init per instance; same VM => same boot id).

Read-only. Output: raw/latency_census_v2.tsv (seconds).
"""
import re
import subprocess
import sys
from pathlib import Path

WORK = Path(r"S:\apps\llm\agentwork\wsl-systemd-repro")
OUT = WORK / "raw" / "latency_census_v2.tsv"

LIST = re.compile(r"^\s*(-?\d+) ([0-9a-f]{32}) +\w+ (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")

MILES = [
    ("banner", r"kernel: Linux version|Linux version"),
    ("jflush_start", r"Starting systemd-journal-flush"),
    ("udevd_start", r"Starting systemd-udevd"),
    ("udevd_done", r"Started systemd-udevd"),
    ("netplan_done", r"Finished netplan-configure"),
    ("jflush_done", r"Finished systemd-journal-flush"),
    ("localfs", r"Reached target local-fs\.target"),
    ("sysinit", r"Reached target sysinit\.target"),
    ("basic", r"Reached target basic\.target"),
    ("dbussock", r"Listening on dbus\.socket"),
    ("logind_start", r"Starting systemd-logind\.service"),
    ("logind_done", r"Started systemd-logind\.service"),
    ("pam_login", r"pam_unix\(login:session\): session opened"),
    ("dbus_done", r"Started dbus\.service"),
    ("user_start", r"Starting user@1000\.service"),
    ("user_done", r"Started user@1000\.service"),
    ("graph_fin", r"Startup finished in"),
    ("timeout", r"CreateLoginSession:\d+: Timed out"),
]
PAT = [(n, re.compile(p)) for n, p in MILES]

REC = re.compile(r"^(__MONOTONIC_TIMESTAMP|MESSAGE|SYSLOG_IDENTIFIER|_COMM|_PID)=(.*)$")


def wsl(args, timeout=300):
    p = subprocess.run(args, capture_output=True, timeout=timeout)
    return p.stdout.decode("utf-8", errors="replace")


def epochs_of_boot(text):
    """Yield list of dicts of milestone __MONOTONIC (seconds) per instance epoch."""
    eps = []
    cur = None

    def new_epoch():
        nonlocal cur
        cur = {"timeouts": [], "recs": 0, "first_inst": None}
        eps.append(cur)

    for block in text.split("\n\n"):
        mono = msg = ident = comm = pid = None
        for line in block.splitlines():
            m = REC.match(line)
            if not m:
                continue
            k, v = m.group(1), m.group(2)
            if k == "__MONOTONIC_TIMESTAMP":
                try:
                    mono = int(v) / 1e6
                except ValueError:
                    pass
            elif k == "MESSAGE":
                msg = v
            elif k == "SYSLOG_IDENTIFIER":
                ident = v
            elif k == "_COMM":
                comm = v
            elif k == "_PID":
                pid = v
        if mono is None or msg is None:
            continue
        if ident == "kernel" and "Linux version" in msg:
            new_epoch()
        if cur is None:
            new_epoch()  # events with no banner (e.g. instance start before journald captured kmsg)
        cur["recs"] += 1
        if cur["first_inst"] is None:
            cur["first_inst"] = mono
        if ident == "kernel":
            cur["last_kmsg"] = mono
        elif ident == "systemd" and cur.get("first_sysd") is None:
            cur["first_sysd"] = mono
        for name, pat in PAT:
            if pat.search(msg):
                if name == "timeout":
                    cur["timeouts"].append(round(mono, 3))
                elif name == "banner":
                    cur.setdefault("banner", mono)
                elif name == "graph_fin" and ident == "systemd" and comm == "systemd" and pid == "1" and "graph_fin" not in cur:
                    m2 = re.search(r"Startup finished in ([0-9.]+)s", msg)
                    if m2:
                        cur["graph_fin"] = mono
                        cur["userspace_s"] = float(m2.group(1))
                elif name == "timeout" or name in ("jflush_start", "udevd_start", "udevd_done",
                        "netplan_done", "jflush_done", "localfs", "sysinit", "basic", "dbussock",
                        "logind_start", "logind_done", "pam_login", "dbus_done", "user_start",
                        "user_done"):
                    if name not in cur:
                        cur[name] = mono
    return eps


COLS = ["banner", "first_inst", "last_kmsg", "first_sysd", "udevd_start", "udevd_done", "netplan_done", "jflush_start",
        "jflush_done", "localfs", "sysinit", "basic", "dbussock", "logind_start", "logind_done",
        "dbus_done", "pam_login", "user_start", "user_done", "graph_fin", "userspace_s"]


def main():
    lst = wsl(["wsl.exe", "-d", "Ubuntu", "--", "journalctl", "--list-boots", "--no-pager"])
    boots = []
    for line in lst.splitlines():
        m = LIST.match(line)
        if m:
            boots.append((m.group(2), m.group(3)))
    print("boots:", len(boots), file=sys.stderr)

    with OUT.open("w", encoding="utf-8", newline="\n") as f:
        f.write("\t".join(["boot", "boot_first", "epoch", "recs", "timeout_mono", "timeouts_n"] + COLS) + "\n")
        for bid, bfirst in boots:
            text = wsl(["wsl.exe", "-d", "Ubuntu", "--", "journalctl", "-b", bid, "-o", "export", "--no-pager"])
            for i, e in enumerate(epochs_of_boot(text)):
                vals = []
                for c in COLS:
                    v = e.get(c)
                    vals.append("" if v is None else (f"{v:.3f}" if isinstance(v, float) and c != "userspace_s" else f"{v:g}"))
                tos = e.get("timeouts", [])
                f.write("\t".join([bid[:8], bfirst, str(i + 1), str(e["recs"]),
                                   "|".join(f"{t:g}" for t in tos), str(len(tos))] + vals) + "\n")
            print("done", bid[:8], file=sys.stderr)
    print("wrote", OUT)


if __name__ == "__main__":
    main()
