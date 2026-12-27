#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Cold-start repro on the NEW per-distro WslReproS (S: drive), ORIGINAL 3.0.5 engine.

SAFETY: uses `wsl --terminate -d WslReproS` (stops ONLY this distro) to force a cold
start. NEVER `wsl --shutdown` (would kill the user's running Ubuntu). Detection must be
encoding-robust: wsl.exe writes the localhostForwarding header as UTF-16LE but the guest
`/init` warning as single-byte UTF-8, so we scan the RAW stderr bytes for both the ASCII
and the UTF-16LE-interpreted forms.
"""
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

WORK = Path(r"S:\apps\llm\agentwork\wsl-systemd-repro")
OUT = WORK / "raw" / "sdistro"
OUT.mkdir(parents=True, exist_ok=True)
LOG = OUT / "run.log"
DISTRO = "WslReproS"
PATTERN = re.compile(r"Failed to start the systemd user session", re.I)


def log(line: str) -> None:
    with LOG.open("a", encoding="utf-8") as f:
        f.write(f"{datetime.now().isoformat(timespec='milliseconds')} {line}\n")
    print(line.encode("ascii", errors="backslashreplace").decode("ascii"), flush=True)


def scan_warning(raw: bytes) -> bool:
    """Find the warning across encodings: raw bytes, utf-8, utf-16le, and the
    'captured-as-utf16le-then-recovered' mojibake form."""
    cands = [
        raw.decode("utf-8", errors="replace"),
        raw.decode("utf-16le", errors="replace"),
    ]
    # mojibake recovery: text decoded as utf-16le re-encoded then decoded as utf-8
    try:
        cands.append(raw.decode("utf-16le", errors="replace").encode("utf-16-le", errors="ignore").decode("utf-8", errors="replace"))
    except Exception:
        pass
    for c in cands:
        if PATTERN.search(c):
            return True
    # last resort: scan the raw bytes for the ASCII signature directly
    return b"Failed to start the systemd user session" in raw


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    start = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    warns = 0
    for i in range(start, start + n):
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        # per-distro terminate (SAFE: only WslReproS)
        subprocess.run(["wsl.exe", "--terminate", "-d", DISTRO], capture_output=True, timeout=60)
        time.sleep(5)
        t0 = time.time()
        p = subprocess.run(["wsl.exe", "-d", DISTRO, "--user", "repro", "--", "bash", "-lc", "exit 0"],
                           capture_output=True, timeout=180, stdin=subprocess.DEVNULL)
        secs = time.time() - t0
        raw = p.stdout + p.stderr
        text = raw.decode("utf-8", errors="replace")
        warn = scan_warning(raw)
        warns += warn

        # immediate guest state
        g = subprocess.run(["wsl.exe", "-d", DISTRO, "--user", "repro", "--", "bash", "-lc",
                            "date --iso-8601=ns; systemctl is-system-running; "
                            "systemctl show user@1000.service -p ActiveState -p SubState -p Result -p ActiveEnterTimestamp; "
                            "journalctl -b -o short-precise --no-pager 2>/dev/null | grep -Ei 'CreateLoginSession|Failed to start the systemd user session|Started user@1000|Started systemd-logind|login\\[|pam_unix\\(login' | head -25"],
                           capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
        gout = g.stdout.decode("utf-8", errors="replace")

        (OUT / f"siter{i:02d}_{stamp}.txt").write_text(
            f"launch rc={p.returncode} secs={secs:.2f} warning={warn}\n"
            f"--- raw stderr(hex head) ---\n{ (p.stderr[:200].hex()) }\n"
            f"--- stdout+stderr decoded utf-8 ---\n{text}\n"
            f"--- guest state ---\n{gout}\n", encoding="utf-8")

        log(f"[S iter {i:02d}] launch={secs:.2f}s rc={p.returncode} warning={warn} "
            f"{'*** REPRO ***' if warn else ''} -> siter{i:02d}_{stamp}.txt")

    log(f"S-distro batch done start={start} n={n} warnings={warns}")


if __name__ == "__main__":
    main()
