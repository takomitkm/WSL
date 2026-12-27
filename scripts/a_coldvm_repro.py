#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A: true cold-VM repro test for the NEW S-drive distro WslReproS on the ORIGINAL 3.0.5 engine.

Per iteration (user-authorized global shutdown):
  1. wsl --shutdown (kills whole utility VM incl. user's Ubuntu; pre-checked: no live user work)
  2. wait 5s
  3. timed `wsl -d WslReproS` (default user repro), capture stdout/stderr/rc RAW BYTES
  4. encoding-robust warning detection (self-tested on known positive)
  5. immediate guest anchors: boot id, kernel->login->logind->user@1000 timeline
  6. per-iteration file written before next round.
"""
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

WORK = Path(r"S:\apps\llm\agentwork\wsl-systemd-repro")
OUT = Path(sys.argv[3]) if len(sys.argv) > 3 else (WORK / "raw" / "sdistro-cold")
OUT.mkdir(parents=True, exist_ok=True)
LOG = OUT / "run.log"
DISTRO = "WslReproS"
PATTERN = re.compile(rb"Failed to start the systemd user session", re.I)


def log(line: str) -> None:
    with LOG.open("a", encoding="utf-8") as f:
        f.write(f"{datetime.now().isoformat(timespec='milliseconds')} {line}\n")
    print(line.encode("ascii", errors="backslashreplace").decode("ascii"), flush=True)


def dec(b: bytes) -> str:
    if not b:
        return ""
    if b[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in b[:16]:
        return b.decode("utf-16le", errors="replace")
    return b.decode("utf-8", errors="replace")


def scan(raw: bytes) -> bool:
    if PATTERN.search(raw):
        return True
    # mixed-encoding recovery (UTF-16LE host header + single-byte guest warning line)
    t = dec(raw)
    try:
        rec = t.encode("utf-16-le", errors="ignore").decode("utf-8", errors="ignore")
        if "failed to start the systemd user session" in rec.lower():
            return True
    except Exception:
        pass
    return "failed to start the systemd user session" in t.lower()


GUEST = (
    "date --iso-8601=ns; journalctl --list-boots --no-pager | tail -2; "
    "systemctl is-system-running; "
    "journalctl -b -o short-precise --no-pager 2>/dev/null | "
    r"grep -Ei 'Linux version|pam_unix\(login:session\): session opened|CreateLoginSession|"
    r"Started systemd-logind|Starting user@1000|Started user@1000|user session' | head -14"
)


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    warns = 0
    for i in range(1, n + 1):
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        subprocess.run(["wsl.exe", "--shutdown"], capture_output=True, timeout=60)
        time.sleep(5)
        t0 = time.time()
        p = subprocess.run(["wsl.exe", "-d", DISTRO], capture_output=True, timeout=240,
                           stdin=subprocess.DEVNULL)
        secs = time.time() - t0
        raw = p.stdout + p.stderr
        warn = scan(raw)
        warns += warn

        g = subprocess.run(["wsl.exe", "-d", DISTRO, "--", "bash", "-lc", GUEST],
                           capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
        gout = dec(g.stdout)

        (OUT / f"c{i:02d}_{stamp}.txt").write_text(
            f"launch rc={p.returncode} secs={secs:.2f} warning={warn}\n"
            f"--- stdout+stderr (utf-8 replace) ---\n{dec(raw)}\n"
            f"--- guest anchors ---\n{gout}\n", encoding="utf-8")

        log(f"[cold {i:02d}] launch={secs:.2f}s rc={p.returncode} warning={warn}"
            f"{'  *** REPRO ***' if warn else ''} -> c{i:02d}_{stamp}.txt")

    log(f"A batch done n={n} warnings={warns}")


if __name__ == "__main__":
    main()
