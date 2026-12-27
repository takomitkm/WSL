#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Analyze latency_census_v2.tsv: phase attribution of the cold-start user-session chain.

Outputs:
  raw/latency_phases.tsv   - per-boot phase durations (seconds)
  raw/latency_analysis.md  - correlation / attribution tables

Phase model (true CLOCK_MONOTONIC domain, journald-stamped records):
  H   = VM+kernel boot before PID1  -> not in journal; proxied by host launch_secs - userspace
  U1  = PID1 start -> journald first record (preJ = anchor - pid1)
  U2  = journald -> Reached basic (or logind start)
  U3  = logind start -> user@1000 Started
  request = CreateLoginSession arrival = timeout_mono - 10 (stock builds)
"""
import statistics as st
import sys
from pathlib import Path

RAW = Path(r"S:\apps\llm\agentwork\wsl-systemd-repro\raw")
OUT = Path(r"S:\apps\llm\agentwork\wsl-systemd-repro\raw\latency_phases.tsv")
MD = Path(r"S:\apps\llm\agentwork\wsl-systemd-repro\raw\latency_analysis.md")


def load():
    rows = []
    with RAW.joinpath("latency_census_v2.tsv").open(encoding="utf-8") as f:
        hdr = f.readline().rstrip("\n").split("\t")
        for ln in f:
            if ln.strip():
                rows.append(dict(zip(hdr, ln.rstrip("\n").split("\t"))))
    return rows


def fn(r, k):
    try:
        return float(r[k])
    except (ValueError, TypeError):
        return None


def q(vals, p):
    v = sorted(vals)
    return v[min(len(v) - 1, max(0, int(round(p * (len(v) - 1)))))] if v else None


def fmt2(v):
    return ("%.2f" % v) if v is not None else "-"


def main():
    win = sys.argv[1] if len(sys.argv) > 1 else "03:30|04:20"
    lo, hi = win.split("|")
    rows = [r for r in load()
            if r["epoch"] == "1" and r["boot_first"][5:10] == "12-27"
            and lo <= r["boot_first"][11:16] <= hi]

    data = []
    for r in rows:
        gf, us = fn(r, "graph_fin"), fn(r, "userspace_s")
        pid1 = gf - us if (gf and us) else None
        anchor, ls, ud = fn(r, "banner"), fn(r, "logind_start"), fn(r, "user_done")
        jf = (fn(r, "jflush_done") or 0) - (fn(r, "jflush_start") or 0)
        u1 = anchor - pid1 if pid1 and anchor else None
        u2 = ls - anchor if ls and anchor else None
        u3 = ud - ls if ud and ls else None
        tot = ud - pid1 if ud and pid1 else None
        tos = [float(x) for x in r["timeout_mono"].split("|") if x] if r["timeout_mono"] else []
        req = (tos[0] - 10.0) if tos else None
        data.append(dict(boot=r["boot"], first=r["boot_first"][11:19], anchor=anchor, pid1=pid1,
                         u1=u1, jflush=jf, u2=u2, u3=u3, tot=tot, req=req, n_to=len(tos)))

    with OUT.open("w", encoding="utf-8", newline="\n") as f:
        f.write("boot\tfirst\tpid1\tanchor\tU1_pid1_to_journald\tjflush_dur\tU2_anchor_to_logindS\tU3_logindS_to_userDone\ttotal_userspace\trequest\ttimeouts\n")
        for d in sorted(data, key=lambda x: (x["tot"] is None, x["tot"])):
            f.write("\t".join([
                d["boot"], d["first"],
                f"{d['pid1']:.2f}" if d["pid1"] else "",
                f"{d['anchor']:.2f}" if d["anchor"] else "",
                f"{d['u1']:.2f}" if d["u1"] is not None else "",
                f"{d['jflush']:.2f}" if d["jflush"] else "",
                f"{d['u2']:.2f}" if d["u2"] is not None else "",
                f"{d['u3']:.2f}" if d["u3"] is not None else "",
                f"{d['tot']:.2f}" if d["tot"] is not None else "",
                f"{d['req']:.2f}" if d["req"] is not None else "",
                str(d["n_to"]),
            ]) + "\n")

    md = ["# Cold-start phase attribution (window %s)" % win, ""]
    md.append("`pid1 = Startup-finished record time - systemd userspace time`; `anchor = banner/journald first record (export __MONOTONIC)`.")
    md.append("")
    md.append("| boot | pid1 | anchor | U1=anchor-pid1 | jflush | U2=anchor->logindS | U3=logindS->userDone | total userspace | req | to# |")
    md.append("|---|---|---|---|---|---|---|---|---|---|")
    for d in sorted(data, key=lambda x: (x["tot"] is None, x["tot"])):
        md.append("| {boot} {first} | {pid} | {an} | {u1} | {jf} | {u2} | {u3} | {tt} | {rq} | {n} |".format(
            boot=d["boot"], first=d["first"], pid=fmt2(d["pid1"]), an=fmt2(d["anchor"]), u1=fmt2(d["u1"]),
            jf=fmt2(d["jflush"]), u2=fmt2(d["u2"]), u3=fmt2(d["u3"]), tt=fmt2(d["tot"]), rq=fmt2(d["req"]), n=d["n_to"]))

    def corr(k1, k2):
        pts = [(d[k1], d[k2]) for d in data if d[k1] is not None and d[k2] is not None]
        if len(pts) < 4:
            return None, len(pts)
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        try:
            return st.correlation(xs, ys), len(pts)
        except st.StatisticsError:
            return None, len(pts)

    md += ["", "## Correlations with anchor->userDone (total visible chain)", ""]
    for key in ("u1", "jflush", "u2", "u3", "pid1", "anchor", "req"):
        c, n = corr(key, "tot")
        md.append(f"- {key}: r={('%.3f' % c) if c else 'n/a'} (n={n})")
    c, n = corr("u1", "u2")
    md.append(f"- u1 vs u2: r={('%.3f' % c) if c else 'n/a'} (n={n})")
    c, n = corr("u1", "jflush")
    md.append(f"- u1 vs jflush: r={('%.3f' % c) if c else 'n/a'} (n={n})")
    md.append("- corr(anchor->logindS, jflush): r=%.3f" % corr("u2", "jflush")[0])
    md += ["", "## Timeout episodes: where was the chain when request timed out?", ""]
    md.append("| boot | req (true) | anchor | pid1 | logindS | userDone | logindS-req | userDone-req |")
    md.append("|---|---|---|---|---|---|---|---|")
    with RAW.joinpath("latency_census_v2.tsv").open(encoding="utf-8") as f:
        hdr2 = f.readline().rstrip("\n").split("\t")
        for ln in f:
            r = dict(zip(hdr2, ln.rstrip("\n").split("\t")))
            if r["epoch"] != "1" or not r["timeouts_n"] or int(r["timeouts_n"]) == 0:
                continue
            if r["boot_first"][5:10] != "12-27":
                continue
            if not (lo <= r["boot_first"][11:16] <= hi):
                continue
            tos = [float(x) for x in r["timeout_mono"].split("|") if x]
            req = tos[0] - 10.0 if tos else None
            ls, ud = fn(r, "logind_start"), fn(r, "user_done")
            an, gf, us = fn(r, "banner"), fn(r, "graph_fin"), fn(r, "userspace_s")
            pid1 = gf - us if (gf and us) else None
            md.append("| {} {} | {} | {} | {} | {} | {} | {} | {} |".format(
                r["boot"], r["boot_first"][11:19], fmt2(req), fmt2(an), fmt2(pid1), fmt2(ls), fmt2(ud),
                fmt2((ls - req) if (ls and req is not None) else None),
                fmt2((ud - req) if (ud and req is not None) else None)))

    MD.write_text("\n".join(md) + "\n", encoding="utf-8", newline="\n")
    print("wrote", OUT, "and", MD)


if __name__ == "__main__":
    main()
