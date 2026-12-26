#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Final results.csv builder: multi-encoding warning detector + journal timeline fields."""
import csv
import re
from pathlib import Path

WORK = Path(r"S:\apps\llm\agentwork\wsl-systemd-repro")
ROUNDS = WORK / "raw" / "rounds"
CSV_PATH = WORK / "results.csv"
PATTERN = re.compile(r"Failed to start the systemd user session", re.I)


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""


def section(text: str, name: str) -> str:
    m = re.search(rf"== {re.escape(name)} ==\n(.*?)(?=\n== |\n== end ==)", text, re.S)
    return m.group(1).strip() if m else ""


def field(text: str, key: str) -> str:
    m = re.search(rf"^{key}=(.*)$", text, re.M)
    return m.group(1).strip() if m else ""


def warning_via_recovery(text: str) -> str:
    """Return 'yes' if warning present literally OR after utf16le->utf8 round-trip."""
    if PATTERN.search(text):
        return "yes"
    try:
        rec = text.encode("utf-16-le", errors="ignore").decode("utf-8", errors="replace")
        if PATTERN.search(rec):
            return "yes (recovered from mixed-encoding stderr)"
    except Exception:
        pass
    return "no"


def main():
    hdr = ["iteration", "cold_start", "warning_detected", "wsl_exit_code",
           "systemd_state_initial", "logind_state", "user_manager_state_initial",
           "user_manager_state_after_30s", "user_systemd_state_after_30s",
           "systemd_boot_duration", "user_manager_active_timestamp",
           "wsl_launch_secs", "journal_fail_markers", "notes"]
    rows = []
    for lp in sorted(ROUNDS.glob("iter*_launch.txt")):
        stem = lp.name.replace("_launch.txt", "")
        it = int(re.match(r"iter(\d+)_", stem).group(1))
        launch = read(lp)
        bundle = read(ROUNDS / f"{stem}_bundle.txt")
        recheck = read(ROUNDS / f"{stem}_recheck.txt")
        rc_m = re.search(r"\[rc=(-?\d+)\] \[([\d.]+)s\]", launch)
        rc = rc_m.group(1) if rc_m else ""
        lsecs = rc_m.group(2) if rc_m else ""

        w = warning_via_recovery(launch)
        bus_err = "Failed to connect to system scope bus" in bundle
        sys0 = "system-bus-unavailable" if bus_err else section(bundle, "sys-running")
        um0 = field(section(bundle, "user-show"), "ActiveState")
        if um0 == "active":
            um0 += "/" + field(section(bundle, "user-show"), "SubState")
        um0r = field(section(bundle, "user-show"), "Result")
        um0_str = (um0 + "/" + um0r) if um0 else "unknown"
        rc_um = field(section(recheck, "user-show"), "ActiveState")
        if rc_um == "active":
            rc_um += "/" + field(section(recheck, "user-show"), "SubState")
        rc_cli = section(recheck, "user-cli-running")
        boot = section(bundle, "analyze-time").splitlines()[0] if section(bundle, "analyze-time") else ""
        aet = field(section(bundle, "user-show"), "ActiveEnterTimestamp")
        ju = section(bundle, "journal-units")
        m = re.search(r"(Dec 27 \d\d:\d\d:\d\d\.\d+).*Started user@1000\.service", ju)
        u_ts = m.group(1) if m else aet
        jf = section(bundle, "journal-user-fail")
        notes = []
        if w != "no":
            notes.append("WARNING ON STDERR (recovered from mixed-encoding)")
        if bus_err:
            notes.append("systemd system bus not ready at immediate bundle")
        if "Bootup is not yet finished" in bundle:
            notes.append("systemd-analyze: Bootup is not yet finished")
        if jf and jf != "(no matches)":
            notes.append("journal fail markers present")
        rows.append([it, "yes", w, rc, sys0,
                     field(section(bundle, "logind-show"), "ActiveState") or "unavailable",
                     um0_str, rc_um or "unknown", rc_cli or "unknown",
                     boot or "unknown", u_ts or "unknown", lsecs,
                     jf if jf and jf != "(no matches)" else "",
                     "; ".join(notes)])

    with CSV_PATH.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(hdr)
        w.writerows(rows)
    print(f"wrote {CSV_PATH}: {len(rows)} rows, warnings={sum(1 for r in rows if r[2] != 'no')}")
    for r in rows:
        if r[2] != "no" or r[4] == "system-bus-unavailable":
            print(f"  iter{r[0]:02d}: warn={r[2]} sys0={r[4]} um0={r[6]} um30={r[7]} "
                  f"boot={r[9]} launch={r[11]}s")


if __name__ == "__main__":
    main()
