#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 3: parse raw round files -> results.csv + timeline analysis. Read-only over evidence."""
import csv
import re
from pathlib import Path

WORK = Path(r"S:\apps\llm\agentwork\wsl-systemd-repro")
ROUNDS = WORK / "raw" / "rounds"
CSV_PATH = WORK / "results.csv"

WARNING = re.compile(r"Failed to start the systemd user session", re.I)


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""


def field(text: str, key: str) -> str:
    m = re.search(rf"^{key}=(.*)$", text, re.M)
    return m.group(1).strip() if m else ""


def section(text: str, name: str) -> str:
    m = re.search(rf"== {re.escape(name)} ==\n(.*?)(?=\n== |\n== end ==)", text, re.S)
    return m.group(1).strip() if m else ""


def journal_user_line(text: str):
    """Return (started_ts, duration_str or None) for user@1000 from journal section."""
    ju = section(text, "journal-units")
    m_start = re.search(r"(\w{3} \d+ \d\d:\d\d:\d\d\.\d+).*Starting user@1000\.service", ju)
    m_done = re.search(r"(\w{3} \d+ \d\d:\d\d:\d\d\.\d+).*Started user@1000\.service", ju)
    return (m_start.group(1) if m_start else "", m_done.group(1) if m_done else "")


def main():
    launches = sorted(ROUNDS.glob("iter*_launch.txt"))
    rows = []
    timelines = []
    for lp in launches:
        stem = lp.name.replace("_launch.txt", "")
        m = re.match(r"iter(\d+)_(.+)", stem)
        if not m:
            continue
        it, stamp = int(m.group(1)), m.group(2)
        launch = read(lp)
        bundle = read(ROUNDS / f"{stem}_bundle.txt")
        recheck = read(ROUNDS / f"{stem}_recheck.txt")

        rc_m = re.search(r"\[rc=(-?\d+)\] \[([\d.]+)s\]", launch)
        rc = rc_m.group(1) if rc_m else ""
        lsecs = rc_m.group(2) if rc_m else ""
        warning = "yes" if WARNING.search(launch) else "no"
        # second channel: guest journal wsl-messages grep
        jw = section(bundle, "journal-wsl-msgs")
        journal_warning = "yes" if WARNING.search(jw) else "no"

        sys0 = section(bundle, "sys-running")
        logind_state = field(section(bundle, "logind-show"), "ActiveState")
        um0 = field(section(bundle, "user-show"), "ActiveState") + "/" + field(section(bundle, "user-show"), "SubState")
        um0res = field(section(bundle, "user-show"), "Result")
        usercli0 = section(bundle, "user-cli-running")
        analyze = section(bundle, "analyze-time")
        boot_m = re.search(r"Startup finished in ([\w. ]+?) \(userspace\)", analyze)
        boot = boot_m.group(1) if boot_m else analyze.splitlines()[0] if analyze else ""
        u_start, u_done = journal_user_line(bundle)
        # recheck +30s
        rc_um = field(section(recheck, "user-show"), "ActiveState") + "/" + field(section(recheck, "user-show"), "SubState")
        rc_cli = section(recheck, "user-cli-running")
        aet = field(section(bundle, "user-show"), "ActiveEnterTimestamp")

        # failure markers in journal for this boot
        jf = section(bundle, "journal-user-fail")
        ju = section(bundle, "journal-units")

        rows.append([it, "yes", warning + ("/journal" if journal_warning == "yes" else ""), rc,
                     sys0, logind_state, um0 + ("/" + um0res if um0res else ""), usercli0,
                     rc_um, rc_cli, boot, aet or u_done, lsecs,
                     (jf if jf and jf != "(no matches)" else "")])

        timelines.append((it, stamp, ju))

    hdr = ["iteration", "cold_start", "warning_detected", "wsl_exit_code",
           "systemd_state_initial", "logind_state", "user_manager_state_initial",
           "user_manager_cli_running",
           "user_manager_state_after_30s", "user_systemd_state_after_30s",
           "systemd_boot_duration", "user_manager_active_timestamp",
           "wsl_launch_secs", "journal_fail_markers"]
    with CSV_PATH.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(hdr)
        w.writerows(rows)
    print(f"wrote {CSV_PATH} with {len(rows)} rows")

    # console timeline summary
    for it, stamp, ju in timelines:
        lines = [l for l in ju.splitlines() if re.search(r"(logind|user@1000)", l)]
        first = lines[0][:32] if lines else "?"
        started = next((l[:32] for l in lines if "Started user@1000" in l), "?")
        print(f"iter{it:02d} ({stamp}): first_logind_line={first}  user@started={started}")


if __name__ == "__main__":
    main()
