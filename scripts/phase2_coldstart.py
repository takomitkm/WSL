#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 2: 20 independent cold-start trials for the WSL systemd-user-session warning.

Per trial:
  1. verify no podman distro running (else abort with evidence)
  2. wsl --shutdown, wait 5s
  3. timed `wsl -d Ubuntu` (stdin=NUL -> shell exits at EOF, but WSL's session
     init happens during startup); capture stdout/stderr/rc verbatim
  4. immediate in-guest bundle (systemctl state + boot journal)
  5. sleep 30s, recheck bundle
  6. write raw files immediately; derived CSV comes later from analyze.py
Read-only inside the guest.
"""
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

WORK = Path(r"S:\apps\llm\agentwork\wsl-systemd-repro")
ROUNDS = WORK / "raw" / "rounds"
ROUNDS.mkdir(parents=True, exist_ok=True)
LOG = WORK / "raw" / "phase2_run.log"
DISTRO = "Ubuntu"
N = 20
PATTERN = re.compile(r"Failed to start the systemd user session", re.I)


def dec(b: bytes) -> str:
    if not b:
        return ""
    if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return b.decode("utf-16", errors="replace")
    if b"\x00" in b[:16]:
        return b.decode("utf-16le", errors="replace")
    return b.decode("utf-8", errors="replace")


def run(cmd, timeout=180, stdin=None):
    t0 = time.time()
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=stdin)
        return p.returncode, dec(p.stdout), dec(p.stderr), time.time() - t0
    except subprocess.TimeoutExpired as e:
        return -1, dec(e.stdout or b""), "TIMEOUT " + dec(e.stderr or b""), time.time() - t0


def log(line: str) -> None:
    stamp = datetime.now().isoformat(timespec="milliseconds")
    with LOG.open("a", encoding="utf-8") as f:
        f.write(f"{stamp} {line}\n")
    print(line, flush=True)


BUNDLE = r"""
echo "== date =="
date --iso-8601=ns
echo "== uptime =="
uptime
echo "== sys-running =="
systemctl is-system-running 2>&1
echo "== logind-show =="
systemctl show systemd-logind.service -p LoadState -p ActiveState -p SubState -p UnitFileState -p ExecMainStartTimestamp -p ActiveEnterTimestamp 2>&1
echo "== user-show =="
systemctl show user@1000.service -p LoadState -p ActiveState -p SubState -p Result -p ActiveEnterTimestamp -p ActiveExitTimestamp -p ExecMainStartTimestamp 2>&1
echo "== user-cli-running =="
systemctl --user is-system-running 2>&1
echo "== analyze-time =="
systemd-analyze time 2>&1
echo "== journal-units =="
journalctl -b -o short-precise -u systemd-logind.service -u user@1000.service --no-pager 2>&1
echo "== journal-wsl-msgs =="
journalctl -b -o short-precise --no-pager 2>&1 | grep -Ei 'wsl:|systemd user session|Failed to start the systemd|pam_systemd|Failed to create session|Failed to spawn executor' || echo "(no matches)"
echo "== journal-user-fail =="
journalctl -b -o short-precise --no-pager 2>&1 | grep -Ei 'user@|logind' | grep -Ei 'fail|error|timeout|slow' || echo "(no matches)"
echo "== end =="
"""

RECHECK = r"""
echo "== date =="
date --iso-8601=ns
echo "== sys-running =="
systemctl is-system-running 2>&1
echo "== user-show =="
systemctl show user@1000.service -p ActiveState -p SubState -p Result -p ActiveEnterTimestamp 2>&1
echo "== user-cli-running =="
systemctl --user is-system-running 2>&1
echo "== end =="
"""


def write(path: Path, header: str, out: str, err: str, rc: int, secs: float) -> None:
    path.write_text(f"{header}\n[rc={rc}] [{secs:.2f}s]\n--- stdout ---\n{out}\n--- stderr ---\n{err}\n",
                    encoding="utf-8")


def main():
    start = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    stop = int(sys.argv[2]) if len(sys.argv) > 2 else N
    for i in range(start, stop + 1):
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        prefix = ROUNDS / f"iter{i:02d}_{stamp}"

        # guard: podman must not be running
        rc, out, err, _ = run(["wsl.exe", "-l", "-v"], timeout=30)
        if re.search(r"podman-machine-default\s+Running", out, re.I):
            log(f"[iter {i}] ABORT: podman distro running - check user tasks")
            sys.exit(2)

        # cold shutdown
        rc_s, out_s, err_s, _ = run(["wsl.exe", "--shutdown"], timeout=60)
        write(prefix.with_name(prefix.name + "_shutdown.txt"),
              "$ wsl --shutdown", out_s, err_s, rc_s, 0)
        time.sleep(5)

        # cold start (this is the timed launch; stdin=NUL so shell exits at EOF)
        rc, out, err, secs = run(["wsl.exe", "-d", DISTRO], timeout=180,
                                 stdin=subprocess.DEVNULL)
        write(prefix.with_name(prefix.name + "_launch.txt"),
              f"$ wsl -d {DISTRO}", out, err, rc, secs)
        warning = bool(PATTERN.search(out + err))

        # immediate in-guest bundle
        rc2, bout, berr, _ = run(["wsl.exe", "-d", DISTRO, "--", "bash", "-lc", BUNDLE],
                                 timeout=180, stdin=subprocess.DEVNULL)
        write(prefix.with_name(prefix.name + "_bundle.txt"),
              "$ wsl bundle (immediate)", bout, berr, rc2, 0)

        # +30s recheck
        time.sleep(30)
        rc3, rout, rerr, _ = run(["wsl.exe", "-d", DISTRO, "--", "bash", "-lc", RECHECK],
                                 timeout=120, stdin=subprocess.DEVNULL)
        write(prefix.with_name(prefix.name + "_recheck.txt"),
              "$ wsl recheck (+30s)", rout, rerr, rc3, 0)

        log(f"[iter {i:02d}] launch={secs:.2f}s rc={rc} warning={warning} "
            f"bundle_rc={rc2} recheck_rc={rc3} -> {prefix.name}")
        if warning:
            log(f"[iter {i:02d}] *** WARNING REPRODUCED - see {prefix.name}_launch.txt ***")

    log(f"phase2 done range={start}..{stop}")


if __name__ == "__main__":
    main()
