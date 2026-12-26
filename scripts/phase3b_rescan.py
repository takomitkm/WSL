#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rescan every launch/bundle file for the warning across encodings.

Root cause of the missed detection: wsl.exe writes the localhostForwarding header
as UTF-16LE but the 'Failed to start the systemd user session' line as single-byte;
the whole buffer was decoded as UTF-16LE at capture time, so the warning became CJK
mojibake. Recover by re-encoding the saved text to UTF-16LE then decoding UTF-8.
"""
import re
from pathlib import Path

ROUNDS = Path(r"S:\apps\llm\agentwork\wsl-systemd-repro\raw\rounds")
PATTERN = re.compile(r"Failed to start the systemd user session", re.I)


def variants(text: str):
    yield "raw", text
    # recover mixed-encoding that was captured as utf-16le
    try:
        rec = text.encode("utf-16-le", errors="ignore").decode("utf-8", errors="replace")
        yield "utf16le->utf8", rec
    except Exception:
        pass
    try:
        rec2 = text.encode("utf-16-le", errors="ignore").decode("cp1252", errors="replace")
        yield "utf16le->cp1252", rec2
    except Exception:
        pass


def hits(path: Path):
    text = path.read_text(encoding="utf-8", errors="replace")
    for label, v in variants(text):
        if PATTERN.search(v):
            m = PATTERN.search(v)
            snippet = v[max(0, m.start() - 8):m.start() + 95]
            return label, snippet
    return None, None


def main():
    warm = []
    lines = []
    for lp in sorted(ROUNDS.glob("iter*_launch.txt")):
        stem = lp.name.replace("_launch.txt", "")
        rc_l, sn_l = hits(lp)
        b = ROUNDS / f"{stem}_bundle.txt"
        rc_b, sn_b = hits(b) if b.exists() else (None, None)
        r = ROUNDS / f"{stem}_recheck.txt"
        rc_r, sn_r = hits(r) if r.exists() else (None, None)
        flagged = any(x for x in (rc_l, rc_b, rc_r))
        if flagged:
            warm.append(stem)
        line = (f"{stem}: launch[{rc_l or '-'}] bundle[{rc_b or '-'}] recheck[{rc_r or '-'}]"
                + ("   <<< WARNING" if flagged else ""))
        lines.append(line)
        for s in (sn_l, sn_b, sn_r):
            if s:
                lines.append(f"    snippet: {s!r}")
        # stdout only ASCII-safe summary
        print(line.encode("ascii", errors="backslashreplace").decode("ascii"))
    lines.append("")
    lines.append(f"WARNING-POSITIVE rounds: {warm or 'NONE'}")
    lines.append(f"count = {len(warm)} / 20")
    print(f"\nWARNING-POSITIVE rounds: {warm or 'NONE'}  count={len(warm)}/20")
    (ROUNDS.parent / "rescan_report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"full report -> {ROUNDS.parent / 'rescan_report.txt'}")


if __name__ == "__main__":
    main()
