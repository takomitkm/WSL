#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Census of user-session critical-path milestones for ALL retained journal boots.

Read-only. For each journal boot id, split epochs at repeated "Starting
systemd-journal-flush" occurrences (distro instance restarts inside one utility VM
share a boot id), and extract per-epoch monotonic milestones:

  anchor      = "kernel: Linux version" if present, else first journald record
  jflush_start/done, localfs, sysinit, basic, dbussock, logind_start, logind_done,
  pam_login (pam_unix(login:session) opened), user_start, user_done,
  userspace   (from systemd's own "Startup finished in ... (userspace)" line),
  timeouts    (count of CreateLoginSession timeout records and their t values).

Output: raw/latency_census.tsv (+ window label from the study timeline).
"""
import re
import subprocess
import sys
from pathlib import Path

WORK = Path(r"S:\apps\llm\agentwork\wsl-systemd-repro")
OUT = WORK / "raw" / "latency_census.tsv"

ROW = re.compile(r"^\[ *([\d.]+)\] \S+ (.*)$")

PATTERNS = [
    ("kernel", r"kernel: Linux version"),
    ("udevd_start", r"Starting systemd-udevd\.service"),
    ("udevd_done", r"Started systemd-udevd\.service"),
    ("netplan_done", r"Finished netplan-configure"),
    ("jflush_start", r"Starting systemd-journal-flush"),
    ("jflush_done", r"Finished systemd-journal-flush"),
    ("localfs", r"Reached target local-fs\.target"),
    ("sysinit", r"Reached target sysinit\.target"),
    ("basic", r"Reached target basic\.target"),
    ("dbussock", r"Listening on dbus\.socket"),
    ("logind_start", r"Starting systemd-logind\.service"),
    ("logind_done", r"Started systemd-logind\.service"),
    ("pam_login", r"pam_unix\(login:session\): session opened"),
    ("user_start", r"Starting user@1000\.service"),
    ("user_done", r"Started user@1000\.service"),
    ("timeout", r"CreateLoginSession:\d+: Timed out"),
    ("userspace_fin", r"systemd\[1\]: Startup finished in"),
]

LIST = re.compile(r"^\s*(-?\d+) ([0-9a-f]{32}) +\w+ (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")

WINDOWS = [
    ("historical", lambda t: t < "12-27 03:30"),
    ("phase2-cold20", lambda t: "12-27 03:30" <= t <= "12-27 04:20"),
    ("live-ab-stock", lambda t: "12-27 07:41" <= t <= "12-27 08:06"),
    ("live-ab-patched", lambda t: "12-27 09:20" <= t <= "12-27 09:41"),
]


def window_of(boot_first: str) -> str:
    for name, pred in WINDOWS:
        if pred(boot_first):
            return name
    return "other"


def gh_run(args):
    p = subprocess.run(args, capture_output=True, timeout=300)
    out = p.stdout.decode("utf-8", errors="replace")
    if "Linux version" not in out and p.stdout[:2] in (b"\xff\xfe", b"\xfe\xff"):
        out = p.stdout.decode("utf-16-le", errors="replace")
    return out


def norm_first(bfirst: str) -> str:
    # "Sun 2026-12-27 03:33:19 CST" -> "12-27 03:33:19"
    m = re.search(r"\d{4}-(\d{2}-\d{2} \d{2}:\d{2}:\d{2})", bfirst)
    return m.group(1) if m else bfirst


def main():
    lst = gh_run(["wsl.exe", "-d", "Ubuntu", "--", "journalctl", "--list-boots", "--no-pager"])
    boots = []
    for line in lst.splitlines():
        m = LIST.match(line)
        if m:
            boots.append((m.group(2), m.group(3).strip()))
    print("boots:", len(boots), file=sys.stderr)

    rows = []
    for bid, bfirst in boots:
        txt = gh_run(["wsl.exe", "-d", "Ubuntu", "--", "journalctl", "-b", bid,
                      "-o", "short-monotonic", "--no-pager"])
        events = []
        first_line_t = None
        for line in txt.splitlines():
            m = ROW.match(line)
            if not m:
                continue
            t = float(m.group(1))
            if first_line_t is None:
                first_line_t = t
            events.append((t, m.group(2)))
        if not events:
            continue
        # epochs split on repeated jflush_start
        idxs = [i for i, (_, msg) in enumerate(events) if "Starting systemd-journal-flush" in msg]
        bounds = [0] + [i for i in idxs[1:]] + [len(events)]
        # boot_first wall time (for window labels) from raw list-boots? use file-independent: skip
        rows.append((bid, bfirst, events, first_line_t, bounds))
    return rows


def epochs_of(bid, events, first_line_t, bounds):
    out = []
    for e in range(len(bounds) - 1):
        seg = events[bounds[e] : bounds[e + 1]]
        d = {"epoch": e + 1, "n": len(seg)}
        for name, pat in PATTERNS:
            for t, msg in seg:
                if re.search(pat, msg):
                    if name == "timeout":
                        d.setdefault("timeouts", []).append(round(t, 3))
                    elif name not in d:
                        d[name] = t
        kern = d.get("kernel")
        d["anchor"] = kern if kern is not None else (seg[0][0] if seg else None)
        d["anchor_kind"] = "kernel" if kern is not None else "instance"
        out.append(d)
    return out


def fmt(v):
    return "" if v is None else f"{v:.3f}"


if __name__ == "__main__":
    rows = main()
    hdr = ["boot", "epoch", "window", "anchor_kind", "n_events"] + [n for n, _ in PATTERNS if n != "timeout"] + \
          ["timeout_mono", "timeouts_n"]
    with OUT.open("w", encoding="utf-8", newline="\n") as f:
        f.write("\t".join(hdr) + "\n")
        for bid, bfirst, events, ft, bounds in rows:
            win = window_of(norm_first(bfirst))
            for d in epochs_of(bid, events, ft, bounds):
                vals = [d.get(x) for x in ("kernel", "udevd_start", "udevd_done", "netplan_done",
                                           "jflush_start", "jflush_done", "localfs",
                                           "sysinit", "basic", "dbussock", "logind_start",
                                           "logind_done", "pam_login", "user_start",
                                           "user_done", "userspace_fin")]
                # store anchor-adjusted? keep raw; compute in report
                tos = d.get("timeouts", [])
                f.write("\t".join([bid[:8], str(d["epoch"]), win, d["anchor_kind"], str(d["n"])] +
                                  [fmt(v) for v in vals] +
                                  ["|".join(fmt(t) for t in tos), str(len(tos))]) + "\n")
    print("wrote", OUT)
