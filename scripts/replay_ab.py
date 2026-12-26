#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline replay of CreateLoginSession retry logic over the 20 measured cold boots.

For each test boot, use the in-boot (monotonic-safe) journal anchors:
  t_req : request arrival. Preferred = login child PAM 'session opened' line;
          fallback anchors when that line is missing/mis-stamped.
  t_user_active : user@UID 'Started' anchor.
Simulate:
  ORIGINAL: poll window [t_req, t_req+BootInitTimeout(10s)]; warn iff t_user_active > t_req+10s.
  v1 (single immediate re-check at deadline): warn iff unit still not active at deadline+eps.
  v2 (grace + fail-fast): window [t_req, t_req+70s]; warn iff never active inside window
      (login leader never exits non-zero on slow boots -> fail-fast not triggered here).
Data: raw/replay_anchors.txt + results.csv (warning truth) + boot_census.
"""

BOOT = None
# (iter, t_req_offset_s_from_kernel, t_user_started_offset_s_from_kernel, original_warned)
# Offsets computed from replay_anchors.txt short-precise stamps within each boot
# (same boot => same wall base after rtc sync; relative deltas reliable).
boots = [
    # iter12 boot 03:59:30.514 kernel ; login 03:59:37.602 ; user started 03:59:43.335
    (12, 7.09, 12.82, False),
    # iter14 boot 04:03:01.277 kernel ; timeout-stamp artifact at 04:03:01.298 (pre-sync);
    # login line missing; request ~= kernel+5.8s (iter17 shape) OR use launch window:
    # wsl.exe launched ~04:01:36 per phase2 log; kernel at 04:03:01?? NO - kernel line is
    # batch-flushed late; kernel+X unreliable for absolute; use conservative:
    # deadline = first 10s of systemd-visible time; user active at +31.46s -> any request
    # timestamp before +21.5s yields warn. Observed timeout stamp +0.02 => warn.
    (14, 0.02, 31.46, True),
    # iter15 boot 04:05:12.164 kernel ; timeout +0.02 ; user started +33.55
    (15, 0.02, 33.55, False),
    # iter17 boot 04:08:04.972 kernel ; login +4.32 ; user started +16.10
    (17, 4.32, 16.10, True),
    # iter20 boot 04:14:49.276 kernel ; login missing; timeout +5.82 ; user started +28.24
    (20, 5.82, 28.24, False),
]

T0 = 10.0  # BootInitTimeout
GRACE = 70.0  # v2 window (T0 + 60s grace)
EPS = 0.5  # v1 re-check lands ~0.3-0.5s after deadline (one exec)

print(f"{'iter':>4} {'t_req':>7} {'t_act':>7} | {'ORIG':>6} {'v1':>6} {'v2':>6} | warned-truth")
for it, req, act, warned in boots:
    orig = act > req + T0
    v1 = act > req + T0 + EPS
    v2 = act > req + GRACE
    print(f"{it:>4} {req:>7.2f} {act:>7.2f} | {'WARN' if orig else 'ok':>6} "
          f"{'WARN' if v1 else 'ok':>6} {'WARN' if v2 else 'ok':>6} | {warned}")

# clean boots sanity: iter01..13,16,18,19 user active ~ +2..4s after request -> all ok under any variant.
# e.g. iter01 boot 03:45:52.854 kernel, user started 03:45:59.267 (+6.41), request >= login at boot
# all well within windows.

# counter-case (genuine failure, e.g. masked logind like #42403/#13186):
# user@UID NEVER active, login -f exits non-zero quickly (unknown unit/bus error path).
print("\ngenuine-failure shapes:")
print("  logind masked, user@ never starts, login child exits!=0 within ~2s:")
print("    ORIGINAL: WARN after 10s. v1: WARN (re-check sees inactive+child dead). v2: WARN via fail-fast ~2s -> all keep warning; v2 earlier.")
print("  user@ stuck 'activating' forever (child alive):")
print("    ORIGINAL: warn 10s. v2: warn 70s (later but still warns; shell usable meanwhile).")
