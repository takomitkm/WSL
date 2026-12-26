#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 5: 5 warm-start controls. No wsl --shutdown - instance stays running.
Each call reuses the running instance; records whether the warning appears.
NOT counted in the 20 cold-start stats."""
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

WORK = Path(r"S:\apps\llm\agentwork\wsl-systemd-repro")
ROUNDS = WORK / "raw" / "rounds"
LOG = WORK / "raw" / "phase5_run.log"
PATTERN = re.compile(r"Failed to start the systemd user session", re.I)


def dec(b):
    return b.decode("utf-16le", errors="replace") if b"\x00" in b[:16] else b.decode("utf-8", errors="replace")


def main():
    for i in range(1, 6):
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        t0 = time.time()
        p = subprocess.run(["wsl.exe", "-d", "Ubuntu"], capture_output=True,
                           timeout=60, stdin=subprocess.DEVNULL)
        secs = time.time() - t0
        out, err = dec(p.stdout), dec(p.stderr)
        w = bool(PATTERN.search(out + err))
        (ROUNDS / f"warm{i:02d}_{stamp}.txt").write_text(
            f"$ wsl -d Ubuntu (warm)\n[rc={p.returncode}] [{secs:.2f}s] warning={w}\n--- stdout ---\n{out}\n--- stderr ---\n{err}\n",
            encoding="utf-8")
        with LOG.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now().isoformat(timespec='seconds')} warm{i:02d} rc={p.returncode} secs={secs:.2f} warning={w}\n")
        time.sleep(3)


if __name__ == "__main__":
    main()
