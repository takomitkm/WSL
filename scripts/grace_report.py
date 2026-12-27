#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the markdown evidence tables that justify the grace window (60 s).

Inputs (from grace_evidence.py):
  raw/boot_timings.tsv   - per-boot cold-start stage timings (monotonic seconds)
  raw/grace_evidence.tsv - per-timeout episodes: time from the 10 s budget expiry
                           to user@1000.service 'Started' (required grace)
Output:
  raw/grace_basis.md     - tables + rationale text (English, UTF-8)
"""
import sys
from collections import defaultdict
from pathlib import Path

RAW = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
    r"S:\apps\llm\agentwork\wsl-systemd-repro\raw")
OUT = RAW / "grace_basis.md"


def read_tsv(name):
    lines = (RAW / name).read_text(encoding="utf-8").splitlines()
    hdr = lines[0].split("\t")
    rows = []
    for ln in lines[1:]:
        if not ln.strip():
            continue
        vals = ln.split("\t")
        rows.append(dict(zip(hdr, vals)))
    return rows


def fnum(v):
    if v == "" or v is None:
        return None
    try:
        return float(v)
    except ValueError:
        return None


def pct(vals, p):
    v = sorted(vals)
    return v[min(len(v) - 1, max(0, int(round(p * (len(v) - 1)))))]


def window_of(boot_first):
    # format "MM-DD HH:MM:SS"
    t = boot_first
    if "12-27 03:30" <= t <= "12-27 04:20":
        return "phase2-cold20"
    if "12-27 07:41" <= t <= "12-27 08:06":
        return "live-ab-stock-cold20"
    if "12-27 09:20" <= t <= "12-27 09:41":
        return "live-ab-patched"
    if t < "12-27 03:30":
        return "historical-dec25-26"
    return "other"


def fmt_row(label, vals):
    if not vals:
        return f"| {label} | - | - | - | - | - |"
    return (f"| {label} | {len(vals)} | {min(vals):.2f} | {pct(vals, 0.5):.2f} | "
            f"{pct(vals, 0.9):.2f} | {max(vals):.2f} |")


def main():
    trows = read_tsv("boot_timings.tsv")
    grows = read_tsv("grace_evidence.tsv")

    md = []
    md.append("# Grace-window evidence basis (LoginSessionGraceTimeout = 60 s)")
    md.append("")
    md.append("Source: `journalctl -o short-monotonic` on the test distro (read-only).")
    md.append("Timestamps are monotonic seconds since the boot; wall-clock kmsg line "
              "ordering is not used (RTC-sync artifact).")
    md.append("")

    stage_cols = [
        ("k_to_logind_start", "kernel -> logind Starting"),
        ("k_to_logind_started", "kernel -> logind Started"),
        ("k_to_pam_login", "kernel -> login PAM session opened"),
        ("k_to_user_start", "kernel -> user@1000 Starting"),
        ("k_to_user_started", "kernel -> user@1000 Started"),
        ("pam_to_user_started", "PAM session opened -> user@1000 Started"),
        ("logind_started_to_user_started", "logind Started -> user@1000 Started"),
        ("duration_logind_started", "logind Starting -> Started (service duration)"),
        ("duration_user_started", "user@1000 Starting -> Started (unit duration)"),
    ]

    by_win = defaultdict(list)
    for r in trows:
        by_win[window_of(r["boot_first"])].append(r)

    for win in ("phase2-cold20", "live-ab-stock-cold20", "live-ab-patched",
                "historical-dec25-26"):
        rows = by_win.get(win, [])
        if not rows:
            continue
        md.append(f"## Boots in window `{win}` (n={len(rows)})")
        md.append("")
        md.append("| stage (seconds) | n | min | p50 | p90 | max |")
        md.append("|---|---|---|---|---|---|")
        for col, label in stage_cols:
            vals = [fnum(r[col]) for r in rows]
            vals = [v for v in vals if v is not None]
            md.append(fmt_row(label, vals))
        md.append("")

    # timeout episodes (required grace = time from 10s-budget expiry to unit Started)
    md.append("## Timeout episodes: required extra wait (grace) beyond the 10 s budget")
    md.append("")
    md.append("For each boot where `CreateLoginSession:3017: Timed out waiting for user "
              "session` appears, d = (monotonic time of `Started user@1000.service`) - "
              "(monotonic time of the timeout record). A grace window must be >= d.")
    md.append("")
    md.append("| window | episodes | resolved | min d | p50 d | max d |")
    md.append("|---|---|---|---|---|---|")
    for win in ("phase2-cold20", "live-ab-stock-cold20", "live-ab-patched",
                "historical-dec25-26"):
        rows = [r for r in grows if window_of(r["boot_first"]) == win]
        ds = [fnum(r["d_user_started"]) for r in rows if r["d_user_started"]]
        if not rows:
            continue
        if ds:
            md.append(f"| {win} | {len(rows)} | {len(ds)} | {min(ds):.2f} | "
                      f"{pct(ds, 0.5):.2f} | {max(ds):.2f} |")
        else:
            md.append(f"| {win} | {len(rows)} | 0 | - | - | - |")
    md.append("")

    # resolved episode detail (phase2)
    ph = [(r, fnum(r["d_user_started"])) for r in grows
          if window_of(r["boot_first"]) == "phase2-cold20" and r["d_user_started"]]
    ph.sort(key=lambda x: x[1])
    md.append("### Resolved episodes in phase2 (the 20-round cold-start study)")
    md.append("")
    md.append("| boot_first | boot_id | seq | timeout_mono | required grace d (s) |")
    md.append("|---|---|---|---|---|")
    for r, d in ph:
        md.append(f"| {r['boot_first']} | `{r['boot_id'][:8]}` | {r['seq']} | "
                  f"{r['timeout_mono']} | {d:.3f} |")
    md.append("")

    md.append("## Why 60 s")
    md.append("")
    all_d = [fnum(r["d_user_started"]) for r in grows if r["d_user_started"]]
    cur_d = [d for d in all_d if d is not None]
    if cur_d:
        md.append(f"- Across all retained boots with a parsed timeout episode, d ranges "
                  f"{min(cur_d):.1f}–{max(cur_d):.1f} s (n={len(cur_d)}).")
    if ph:
        worst = max(d for _, d in ph)
        md.append(f"- In the controlled 20-round cold-start study, the worst observed "
                  f"required grace is {worst:.1f} s (>60 s needed would false-warn).")
        md.append(f"- 60 s grace covers all {len(ph)}/{len(ph)} resolved phase2 episodes; "
                  f"headroom over the worst = {60 - worst:.1f} s "
                  f"({60 / worst:.2f}x).")
    md.append("- Fail-fast paths bound the other direction: unit `failed`, or the "
              "`login` leader exiting non-zero / by signal, returns immediately.")
    md.append("- The windows sum to `BootInitTimeout` (10 s) + 60 s = 70 s from the "
              "request; past that a genuine failure is reported as before.")
    md.append("")

    OUT.write_text("\n".join(md) + "\n", encoding="utf-8")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
