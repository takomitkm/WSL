#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Per-episode evidence for the login-session grace window (read-only).

For every "CreateLoginSession:NNNN: Timed out waiting for user session" record in the
retained Ubuntu journal, measure how long AFTER the timeout user@1000.service actually
reached 'Started' — i.e. exactly the extra wait a grace period must cover for that
episode. Unit of analysis: the episode (timeout -> next 'Started user@1000.service'
within the same kernel boot), because one WSL kernel boot can contain many distro
instances/restarts. The retry loop runs a real BootInitTimeout (10 s) window before
the timeout message, so the timeout record's journal receive time is the end of the
original budget; the required grace for that episode is d = t(user@Started) - t(timeout).

Timestamps use `journalctl -o short-monotonic` (immune to the RTC-sync / batch-flush
artifacts that reorder the wall-clock kmsg-derived 'unknown:' lines — see AGENTS notes).

Usage: python grace_evidence.py [out_dir]
Writes: grace_evidence.tsv + grace_evidence_summary.txt (UTF-8).
"""
import re
import statistics
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
    r"S:\apps\llm\agentwork\wsl-systemd-repro\raw")
OUT.mkdir(parents=True, exist_ok=True)
TSV = OUT / "grace_evidence.tsv"
SUM = OUT / "grace_evidence_summary.txt"
DISTRO = "Ubuntu"
CST = timezone(timedelta(hours=8))

RE_KERNEL = re.compile(r"kernel: Linux version")
RE_TIMEOUT = re.compile(r"CreateLoginSession:\d+: Timed out waiting for user session")
RE_PAM_LOGIN = re.compile(r"pam_unix\(login:session\): session opened for user \S+\(uid=1000\)")
RE_LOGIND_START = re.compile(r"Starting systemd-logind\.service")
RE_LOGIND_STARTED = re.compile(r"Started systemd-logind\.service")
RE_USER_START = re.compile(r"Starting user@1000\.service")
RE_USER_STARTED = re.compile(r"Started user@1000\.service")
MON = re.compile(r"^\[\s*(-?\d+\.\d+)\]\s+\S+\s+(.*)$")

# current study era starts at the first phase2 cold-start boot (Dec 27 03:33 CST);
# everything before that is the historical (pre-startup-optimization) degraded era.
ERA_START = datetime(2026, 12, 27, 3, 33, tzinfo=CST)


def run_journal(args):
    cmd = ["wsl.exe", "-d", DISTRO, "--", "journalctl", "--no-pager"] + args
    p = subprocess.run(cmd, capture_output=True, timeout=300, stdin=subprocess.DEVNULL)
    return p.stdout.decode("utf-8", "replace")


GREP_E = ("kernel: Linux version|CreateLoginSession:[0-9]+: Timed out waiting for user session"
          "|pam_unix\\(login:session\\): session opened for user [^ ]+\\(uid=1000\\)"
          "|Starting systemd-logind\\.service|Started systemd-logind\\.service"
          "|Starting user@1000\\.service|Started user@1000\\.service")


def boot_lines(bid):
    """Filtered journal lines for one boot (guest-side grep to keep transfer small)."""
    cmd = ["wsl.exe", "-d", DISTRO, "--", "bash", "-c",
           f"journalctl --no-pager -o short-monotonic -b {bid} | grep -E '{GREP_E}'"]
    p = subprocess.run(cmd, capture_output=True, timeout=300, stdin=subprocess.DEVNULL)
    return p.stdout.decode("utf-8", "replace")


def list_boots():
    """[(idx, boot_id, first_entry_dt)] from --list-boots."""
    out = run_journal(["--list-boots"])
    boots = []
    for line in out.splitlines():
        m = re.match(r"^\s*(-?\d+)\s+([0-9a-f]{32}) (.*)$", line)
        if not m:
            continue
        idx, bid, rest = m.groups()
        try:
            first = datetime.strptime(rest.split(" CST")[0].strip()[:25], "%a %Y-%m-%d %H:%M:%S")
            first = first.replace(tzinfo=CST)
        except ValueError:
            first = None
        boots.append((idx, bid, first))
    return boots


def classify(msg):
    if RE_KERNEL.search(msg):
        return "kernel"
    if RE_TIMEOUT.search(msg):
        return "timeout"
    if RE_PAM_LOGIN.search(msg):
        return "pam_login"
    if RE_LOGIND_START.search(msg):
        return "logind_start"
    if RE_LOGIND_STARTED.search(msg):
        return "logind_started"
    if RE_USER_START.search(msg):
        return "user_start"
    if RE_USER_STARTED.search(msg):
        return "user_started"
    return None


def episodes_for_boot(boot_idx, boot_id, text):
    """Yield dict rows: every timeout resolves to the next user@Started in the boot."""
    ev = []
    kernel_t = None
    for line in text.splitlines():
        m = MON.match(line)
        if not m:
            continue
        t = float(m.group(1))
        msg = m.group(2)
        kind = classify(msg)
        if kind is None:
            continue
        if kind == "kernel" and kernel_t is None:
            kernel_t = t
        ev.append((t, kind))

    open_timeouts = []  # list of dicts for unresolved timeout episodes
    rows = []
    seq = 0
    for t, kind in ev:
        if kind == "timeout":
            seq += 1
            open_timeouts.append({
                "seq": seq, "tt": t,
                "marks": {"pam": "", "lg_start": "", "lg_started": "", "u_start": ""},
            })
            continue
        if not open_timeouts:
            continue
        for p in open_timeouts:
            dt = t - p["tt"]
            mm = p["marks"]
            if kind == "pam_login":
                if not mm["pam"]:
                    mm["pam"] = f"{dt:+.3f}"
            elif kind in ("logind_start", "logind_started", "user_start"):
                key = {"logind_start": "lg_start", "logind_started": "lg_started",
                       "user_start": "u_start"}[kind]
                if not mm[key]:
                    mm[key] = f"{dt:+.3f}"
            elif kind == "user_started":
                rows.append({
                    "boot_idx": boot_idx, "boot_id": boot_id, "seq": p["seq"],
                    "timeout_mono": f"{p['tt']:.3f}",
                    "d_logind_start": mm["lg_start"], "d_logind_started": mm["lg_started"],
                    "d_pam_login": mm["pam"], "d_user_start": mm["u_start"],
                    "d_user_started": f"{dt:+.3f}",
                    "kernel_mono": f"{kernel_t:.3f}" if kernel_t is not None else "",
                    "d_kernel_to_user_started": f"{t - kernel_t:.3f}" if kernel_t is not None else "",
                })
        if kind == "user_started":
            open_timeouts = []
    for p in open_timeouts:
        rows.append({
            "boot_idx": boot_idx, "boot_id": boot_id, "seq": p["seq"],
            "timeout_mono": f"{p['tt']:.3f}", "d_logind_start": "", "d_logind_started": "",
            "d_pam_login": "", "d_user_start": "", "d_user_started": "",
            "kernel_mono": f"{kernel_t:.3f}" if kernel_t is not None else "",
            "d_kernel_to_user_started": "",
        })
    return rows


def pct(sorted_vals, p):
    n = len(sorted_vals)
    i = min(n - 1, max(0, int(round(p * (n - 1)))))
    return sorted_vals[i]


def timings_for_boot(boot_idx, boot_id, text):
    """First-occurrence anchors for every boot: kernel, login PAM, logind start/started,
    user@1000 start/started (monotonic seconds)."""
    first = {}
    for line in text.splitlines():
        m = MON.match(line)
        if not m:
            continue
        kind = classify(m.group(2))
        if kind and kind not in first:
            first[kind] = float(m.group(1))
    k = first.get("kernel")
    if k is None:
        return None

    def d(a, b):
        return f"{first[a] - first[b]:.3f}" if a in first and b in first else ""
    return {
        "boot_idx": boot_idx, "boot_id": boot_id,
        "k_to_logind_start": d("logind_start", "kernel"),
        "k_to_logind_started": d("logind_started", "kernel"),
        "k_to_pam_login": d("pam_login", "kernel"),
        "k_to_user_start": d("user_start", "kernel"),
        "k_to_user_started": d("user_started", "kernel"),
        "pam_to_user_started": d("user_started", "pam_login"),
        "logind_started_to_user_started": d("user_started", "logind_started"),
        "duration_logind_started": d("logind_started", "logind_start"),
        "duration_user_started": d("user_started", "user_start"),
    }


def main():
    boots = list_boots()
    rows = []
    trows = []
    for idx, bid, first in boots:
        if first is None:
            continue
        text = boot_lines(bid)
        if not text:
            continue
        t = timings_for_boot(idx, bid, text)
        if t:
            t["era"] = "current" if first >= ERA_START else "historical"
            t["boot_first"] = first.strftime("%m-%d %H:%M:%S")
            trows.append(t)
        if "Timed out waiting for user session" not in text:
            continue
        era = "current" if first >= ERA_START else "historical"
        for r in episodes_for_boot(idx, bid, text):
            r["era"] = era
            r["boot_first"] = first.strftime("%m-%d %H:%M:%S")
            rows.append(r)

    tcols = ["boot_idx", "boot_id", "boot_first", "era",
             "k_to_logind_start", "k_to_logind_started", "k_to_pam_login",
             "k_to_user_start", "k_to_user_started", "pam_to_user_started",
             "logind_started_to_user_started", "duration_logind_started",
             "duration_user_started"]
    with (OUT / "boot_timings.tsv").open("w", encoding="utf-8", newline="") as f:
        f.write("\t".join(tcols) + "\n")
        for r in trows:
            f.write("\t".join(str(r[c]) for c in tcols) + "\n")

    cols = ["boot_idx", "boot_id", "boot_first", "era", "seq", "timeout_mono",
            "kernel_mono", "d_logind_start", "d_logind_started", "d_pam_login",
            "d_user_start", "d_user_started", "d_kernel_to_user_started"]
    with TSV.open("w", encoding="utf-8", newline="") as f:
        f.write("\t".join(cols) + "\n")
        for r in rows:
            f.write("\t".join(str(r[c]) for c in cols) + "\n")

    lines = [f"episodes_total={len(rows)} (boots with timeouts: "
             f"{len(set(r['boot_idx'] for r in rows))}/{len(boots)})"]
    lines.append(f"boots_with_timings={len(trows)}")
    for era in ("current", "historical"):
        sel_t = [r for r in trows if r["era"] == era and r["k_to_user_started"]]
        if not sel_t:
            continue
        lines.append(f"\n== boot timings era={era} (n={len(sel_t)}) ==")
        for col, label in (("k_to_logind_start", "kernel->logind Starting"),
                           ("k_to_logind_started", "kernel->logind Started"),
                           ("k_to_pam_login", "kernel->PAM login session opened"),
                           ("k_to_user_start", "kernel->user@1000 Starting"),
                           ("k_to_user_started", "kernel->user@1000 Started"),
                           ("pam_to_user_started", "PAM login->user@1000 Started"),
                           ("logind_started_to_user_started", "logind Started->user@1000 Started"),
                           ("duration_logind_started", "logind Starting->Started"),
                           ("duration_user_started", "user@1000 Starting->Started")):
            vals = sorted(float(r[col]) for r in sel_t if r[col])
            if vals:
                lines.append(f"  {label:42s} n={len(vals):2d} min={vals[0]:6.2f} "
                             f"p50={pct(vals, 0.5):6.2f} p90={pct(vals, 0.9):6.2f} "
                             f"max={vals[-1]:6.2f}")
    for era in ("current", "historical"):
        sel = [r for r in rows if r["era"] == era]
        resolved = [float(r["d_user_started"]) for r in sel if r["d_user_started"]]
        unresolved = len(sel) - len(resolved)
        lines.append(f"\n== era={era}: episodes={len(sel)} resolved={len(resolved)} "
                     f"unresolved_in_boot={unresolved}")
        if resolved:
            vals = sorted(resolved)
            lines.append(f"   required extra wait d (timeout -> user@1000 Started): "
                         f"min={vals[0]:.2f} p50={pct(vals, 0.5):.2f} p90={pct(vals, 0.9):.2f} "
                         f"p100={vals[-1]:.2f}")
            lines.append(f"   all d: {['%.1f' % v for v in vals]}")
            for g in (10, 20, 30, 45, 60, 90, 120):
                cov = sum(1 for v in vals if v <= g)
                lines.append(f"   grace {g:>3}s covers {cov}/{len(vals)} = {100.0 * cov / len(vals):.1f}%")
        ks = [float(r["d_kernel_to_user_started"]) for r in sel if r["d_kernel_to_user_started"]]
        if ks:
            ksv = sorted(ks)
            lines.append(f"   kernel->user@Started bound: p50={pct(ksv, 0.5):.1f} "
                         f"p95={pct(ksv, 0.95):.1f} max={ksv[-1]:.1f}")
    # chain-segment medians for the current era (logind/PAM timeline ask)
    cur = [r for r in rows if r["era"] == "current" and r["d_user_started"]]
    for key, label in (("d_logind_start", "timeout->logind Starting"),
                       ("d_logind_started", "timeout->logind Started"),
                       ("d_pam_login", "timeout->PAM login session opened"),
                       ("d_user_start", "timeout->user@1000 Starting"),
                       ("d_user_started", "timeout->user@1000 Started (required grace)")):
        vals = sorted(float(r[key]) for r in cur if r[key])
        if vals:
            lines.append(f"\ncurrent-era {label}: n={len(vals)} min={vals[0]:+.2f} "
                         f"med={statistics.median(vals):+.2f} max={vals[-1]:+.2f}")
    lines.append(f"\ngenerated={datetime.now(CST).isoformat(timespec='seconds')} "
                 f"source=journalctl -o short-monotonic distro={DISTRO} (read-only)")
    SUM.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.stderr.write(f"DONE rows={len(rows)} -> {TSV}\n")


if __name__ == "__main__":
    main()
