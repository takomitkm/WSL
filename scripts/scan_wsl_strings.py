#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Scan installed WSL binaries for initrd path/override strings (read-only)."""
import glob
import os
import re

ROOT = r"C:\Program Files\WSL"
pats = [rb"initrd", rb"Initrd", rb"INITRD", rb"kernelCommandLine", rb"kernel_command_line", rb"kernel\b"]
files = []
for ext in ("*.exe", "*.dll", "*.sys"):
    files += glob.glob(os.path.join(ROOT, ext))
    files += glob.glob(os.path.join(ROOT, "tools", ext))

for f in sorted(files):
    try:
        b = open(f, "rb").read()
    except OSError:
        continue
    hits = set()
    for m in re.finditer(rb"[\x20-\x7e]{4,}", b):
        s = m.group(0)
        if b"initrd" in s.lower() or b"Initrd" in s:
            hits.add(s.decode("ascii", "ignore")[:120])
    if hits:
        print("==", os.path.basename(f))
        for h in sorted(hits)[:15]:
            print("   ", h)
