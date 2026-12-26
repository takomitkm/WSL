#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 1 recon: WSL host state + Ubuntu baseline, all to UTF-8 files. Read-only."""
import subprocess
import sys
import time
from pathlib import Path

RAW = Path(r"S:\apps\llm\agentwork\wsl-systemd-repro\raw")
RAW.mkdir(parents=True, exist_ok=True)
PY = sys.executable


def run(cmd, out_path, timeout=120):
    """Run cmd, capture stdout/stderr, convert UTF-16LE if it looks like wsl.exe output."""
    t0 = time.time()
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
        rc, out, err = p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired as e:
        rc, out, err = -1, (e.stdout or b""), (e.stderr or b"")
    dt = time.time() - t0

    def dec(b):
        if not b:
            return ""
        # wsl.exe emits UTF-16LE; detect BOM or wide-NUL pattern.
        if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
            return b.decode("utf-16", errors="replace")
        if b"\x00" in b[:16]:
            return b.decode("utf-16le", errors="replace")
        return b.decode("utf-8", errors="replace")

    text = f"$ {' '.join(cmd)}\n[rc={rc}] [{dt:.2f}s]\n--- stdout ---\n{dec(out)}\n--- stderr ---\n{dec(err)}\n"
    Path(out_path).write_text(text, encoding="utf-8")
    print(f"[rc={rc}] {dt:.2f}s -> {Path(out_path).name}")
    return rc, dec(out), dec(err)


def main():
    # --- host ---
    run(["cmd.exe", "/c", "ver"], RAW / "host_ver.txt")
    run(["cmd.exe", "/c", "ver"], RAW / "host_winver.txt")  # winver is GUI; ver shows same build
    run(["wsl.exe", "--version"], RAW / "host_wsl_version.txt")
    run(["wsl.exe", "--status"], RAW / "host_wsl_status.txt")
    run(["wsl.exe", "-l", "-v"], RAW / "host_wsl_l_v.txt")
    run(["wsl.exe", "-l", "--running", "-v"], RAW / "host_wsl_running_v.txt", timeout=30)

    # --- baseline inside Ubuntu ---
    bash_cmds = [
        "cat /etc/os-release",
        "uname -a",
        "id",
        "systemd --version",
        "systemd-analyze time",
        "systemctl is-system-running",
        "systemctl status systemd-logind.service --no-pager",
        "systemctl status user@1000.service --no-pager",
        "systemctl --user is-system-running",
        "systemctl show systemd-logind.service -p LoadState -p ActiveState -p SubState -p UnitFileState",
        "systemctl show user@1000.service -p LoadState -p ActiveState -p SubState -p Result -p ActiveEnterTimestamp -p ActiveExitTimestamp",
        "loginctl list-sessions",
        "loginctl user-status",
        "systemctl list-units --all --state=failed --no-pager",
        "systemd-analyze blame | head -30",
        "systemd-analyze critical-chain user@1000.service",
        "journalctl -b -o short-precise -u systemd-logind.service -u user@1000.service --no-pager",
        "journalctl -b -o short-precise -p warning --no-pager | tail -80",
        "ls /var/lib/wsl 2>/dev/null; cat /mnt/c/Users/takomi/.wslconfig 2>/dev/null",
        "uptime; date --iso-8601=ns",
    ]
    for i, c in enumerate(bash_cmds, 1):
        run(["wsl.exe", "-d", "Ubuntu", "--", "bash", "-lc", c],
            RAW / f"baseline_{i:02d}.txt", timeout=180)


if __name__ == "__main__":
    main()
