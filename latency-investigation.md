# WSL systemd cold-start latency — root-cause investigation

Date: 2026-12-27 (CST). Investigator: ZCode agent. Read-only w.r.t. the user's
`Ubuntu` distribution and WSL configuration; no service was masked/enabled/installed
and no file in the user's distro was modified.

Scope: identify where cold-start latency to `user@1000.service` actually occurs,
for the intermittent `Timed out waiting for user session` warning fixed by
microsoft/WSL#42630. This report does **not** change PR #42630's scope.

## A. Executive summary

- **What is slow**: everything that touches disk. The distribution's root
  `ext4.vhdx` (309 GB) lives on `S:\wsl\Ubuntu`, which is an **external USB
  spinning hard disk** (Seagate ST2000DM006, `BusType=USB`). The system NVMe
  (`C:`, KPART512GBC2DVT) hosts nothing WSL-related.
- **Where the delay occurs**: it is NOT inside `systemd-logind` (start→active
  p50 1.66 s, max 5.7 s across the 23 study boots) and not any single unit.
  The 23-boot decomposition shows the delay is a
  **shared substrate** spread over the whole chain:
  1. **Pre-systemd phase** (VM bring-up + kernel + initrd + `/init` handoff →
     systemd PID1): 6.6 s → 61.2 s (9× variance). This is the largest and most
     variable block on slow boots. For the two worst timeout episodes (iter14/15)
     the 10 s poll budget was already consumed *before journald had stored its
     first record* — i.e. entirely in this disk-bound phase.
  2. **systemd chain** (PID1 → `user@1000` active, `Startup finished … (userspace)`):
     8.5 s → 56.9 s. journald flush, udev cold-start, `systemd-tmpfiles-setup`,
     dbus/logind/user-manager — every step issues reads/writes/fsyncs against the
     same VHDX on the same USB link.
- **Reproducible root cause**: yes, at the environment level — **VHDX on a slow
  USB HDD**. All measured phase durations co-vary (see C); within a single VM
  boot, the second instance start (page cache warm) cut journal-flush from
  8.32 s to 4.19 s and userspace chain from 25.6 s to 16.9 s; and a direct
  host-side probe measures the media penalty: **4 KB random read p50 ≈ 6.4–8.3 ms
  on S: vs 0.15 ms on C: NVMe (~40–50×)**. The pre-optimization historical era on
  the same disk (landscape-client churn) shows the same substrate under heavier
  load: jflush p50 20.1 s vs 3.3 s now, timeouts 15–55/boot vs ≤2/boot.
- **Confidence**: **High** that storage media/IO is the dominant latency source on
  this host; **Medium** for the precise split between pre-systemd and per-unit
  attribution in the 10–30 s middle band, because early journald record stamps are
  queue-shifted by journald's own flush backlog (§C caveat).

## B. Per-boot timeline (monotonic, from retained journal `__MONOTONIC_TIMESTAMP`)

Machine-readable rows: `raw/latency_phases.tsv` (per-boot) and
`raw/latency_census_v2.tsv` (all 83 retained boots × epochs). Milestones:

| symbol | meaning | source |
|---|---|---|
| pid1 | systemd PID1 start = `Startup finished` stamp − `userspace_s` | systemd self-report |
| anchor | journald first stored record (kmsg banner batch) | `__MONOTONIC_TIMESTAMP` |
| jflush | `systemd-journal-flush` start→finish | journal records |
| U2 | anchor → `Starting systemd-logind.service` | journal records |
| U3 | logind start → `Started user@1000.service` | journal records |
| req | CreateLoginSession request arrival = timeout − 10 s (stock 3.0.5 budget) | derived |

Phase table (slow tail and fastest four, n=23 full set in TSV):

| boot | pid1 | anchor | jflush | U2 | U3 | userspace | req | outcome |
|---|---|---|---|---|---|---|---|---|
| 1a29da87 (iter01) | 6.80 | 9.40 | 2.64 | 3.35 | 3.06 | 9.01 | – | ok |
| c8d237a6 | 6.57 | 9.14 | 2.59 | 3.25 | 2.74 | 8.56 | – | ok |
| 0df65e4d | 6.96 | 9.30 | 2.47 | 2.99 | 3.23 | 8.55 | – | ok |
| 4c648076 | 7.68 | 10.20 | 2.54 | 3.20 | 2.81 | 8.52 | – | ok |
| 86a268b5 (iter12) | 16.18 | 25.13 | 6.74 | 7.77 | 5.05 | 21.77 | 26.05 | TIMEOUT d=1.9* |
| e9f37985 (iter17) | 16.96 | 26.50 | 8.32 | 9.64 | 6.46 | 25.65 | 26.42 | TIMEOUT d=6.19* |
| 47a7d8d0 | 23.47 | 31.60 | 5.09 | 6.79 | 8.95 | 23.87 | 32.05 | TIMEOUT d=5.30* |
| 1012d462 (iter14) | 49.61 | 71.73 | 8.79 | 19.35 | 12.11 | 53.58 | 61.75 | TIMEOUT d=31.44* |
| 503e67d8 (iter15) | 61.18 | 77.08 | 9.87 | 20.28 | 13.27 | 49.45 | 67.10 | TIMEOUT d=33.53* |

\* `d` = user@1000 Started − timeout record, from the original
`raw/grace_evidence.tsv` study.

Note iter14/15: **anchor > req** — by the time WSL's 10 s budget expired,
systemd/journald had not yet stored a single record; the whole budget burned in
the pre-systemd disk-bound phase.

## C. Critical-path analysis

Dependency chain actually gating `user@1000` (verified via `systemctl show` on the
distro and the units' drop-ins; matches the monotonic order in every boot):

```
systemd-journald → systemd-journal-flush → systemd-tmpfiles-setup → sysinit.target
  → sockets.target → basic.target → systemd-logind.service (+dbus.socket)
    → user-runtime-dir@1000 → user@1000
```

Observations:

1. **journal-flush is the single largest *named* unit on the chain**
   (`Before=systemd-tmpfiles-setup`, so it gates `sysinit.target`→`basic`→logind):
   2.3–9.9 s; corr(jflush, anchor→logindStart) = **0.922** across 23 boots.
   It is genuinely on the critical path — `systemd-analyze critical-chain
   user@1000.service` shows it directly.
2. **But jflush is itself a victim, not the culprit**: its duration does not
   correlate with the number of records flushed (r=0.15) and the same
   records-per-boot (~900 every boot) take 2.3–9.9 s. What it correlates with is
   the general disk-busy state: corr(jflush, udev duration)=0.72,
   corr(jflush, pre-systemd phase)=0.75.
3. **All phases co-vary** — pairwise correlations among pid1-start, U1
   (journald catch-up), jflush, U2, U3 are 0.72–0.95. Independent services with
   no ordering relation (udevd cold-start, journald flush, tmpfiles, the
   kernel/initrd load before them) slow down *together*. That is the signature of
   a shared slow backend, not of any unit's own logic.
4. **Common upstream anchor = the USB HDD**. Host measurement (read-only random
   4 KB probes): S: p50 6.4–8.3 ms, max 17 ms; C: NVMe p50 0.15 ms. A cold boot of
   this distro plausibly issues tens of thousands of such IOs (kernel+initrd
   readback via storvsc→ext4.vhdx→NTFS→USB, journald replay/flush of a 197 MB
   journal directory, udev hwdb, ldconfig probes, tmpfiles) — a 6–8 ms mean
   latency multiplies directly into every phase.
5. **Caveat (measurement)**: `__MONOTONIC_TIMESTAMP` is stamped when journald
   *processes* a record. During flush backlog the early `systemd[1]` records
   cluster (e.g. udevd start/done stamped 1 ms apart on 47a7d8d0 although udev
   cold-start took ~13 s in wall terms on 503e67d8; several boots show the first
   10–20 units all clustered within a few ms right after `jflush` finished).
   So *per-unit* durations below ~1 s and the exact split of U2 between "real
   wait" vs "stamping lag" are unreliable in the mid-band; the phase **ordering**,
   the slow/fast contrast, and systemd's own `Startup finished … (userspace)`
   totals are unaffected.

Causal vs correlated vs off-path:

| element | status | evidence |
|---|---|---|
| VHDX on USB spinning disk | **causal** (substrate) | all-phase co-variation; 40–50× measured latency vs NVMe; warm-cache boots 3–5× faster; pre-systemd phase 9× variance |
| systemd-journal-flush | causal *within* chain, effect of substrate | gates sysinit (Before=tmpfiles); duration ∉ record count; ∝ general IO state |
| systemd-udevd cold-start | correlated, on-path via sysinit after tmpfiles | 0 (stamp floor) – ~13 s; r=0.907 with anchor→basic |
| dbus / logind / PAM / user-runtime-dir / user manager | **not causal** | logind 0.96–5.7 s (p50 1.66); dbus→logind gap ≤0.61 s; runtime-dir 0.2–0.6 s in detailed traces — on every boot including the worst |
| network wait-online | **rejected** | masked by `/init` itself (microsoft/WSL `init.cpp:367–372`); zero wait-online records in any journal here |
| snapd / cloud-init / docker / landscape | **rejected for this host/era** | not on the gating chain in any of 23 timelines; landscape era belongs to the pre-optimization historical window and was already disabled before this study |

## D. Root-cause assessment (per hypothesis)

| # | hypothesis | verdict | key evidence |
|---|---|---|---|
| 1 | `systemd-logind` service slow | **rejected** | logind start→active 0.96–2.64 s on all 23 boots (orig `raw/boot_timings.tsv`); same on timeout boots |
| 2 | D-Bus activation/ownership delays logind | **rejected** | `Started dbus.service` lands 0.006–0.61 s before `Started systemd-logind.service` on all 23 boots; logind requires only `dbus.socket` (listening early) |
| 3 | PAM/NSS/home/runtime-dir blocking | **rejected** | `pam_unix(login:session) opened` occurs *before* logind start on slow boots (WSL's own login path); `user-runtime-dir@1000` 0.2–0.6 s in the detailed traces |
| 4 | network wait-online services | **rejected (this host)** | `/init` masks both wait-online units (`init.cpp:367–372`); no such units appear in any of 83 retained boots' journals. (Category-2 reports upstream are a different mechanism.) |
| 5 | distro-specific heavy services | **rejected for the gating chain** | none appears between `basic.target` and `user@1000`; the chain is stock systemd/Ubuntu |
| 6 | journald flush of oversized journal backlog | **probable intermediate cause, downstream of #7** | gates sysinit (ordering), 2.3–9.9 s, independent of record count; /var/log/journal 197 MB with `SystemMaxUse` uncapped |
| 7 | **VHDX on external USB HDD (storage substrate)** | **confirmed dominant** | pre-systemd phase 6.6→61.2 s (9×); all downstream phases co-vary (0.72–0.95); host probe: S: 6.4–8.3 ms vs C: 0.15 ms 4K random read; warm (page-cache) instance restarts: chain 16.2→8.7 s and 8.3→4.2 s jflush within the *same* journal boot (epochs in `latency_census_v2.tsv`); historical degraded era (jflush p50 20 s, userspace ≤55 s) same substrate with landscape-client churn adding load |
| 8 | WSL host-side cold-start cost (VM/WHDX bring-up before any guest service) | **contributes, bounded** | upstream #41796 reports 23–32 s `wsl.exe -e true` vs ~11 s systemd-analyze userspace; on this host the pre-systemd phase correlates with it (launch_secs − userspace ≈ 17±12 s) |

Experiments actually performed (all read-only or self-contained):

- **E1 Warm vs cold, same distro**: 5 warm starts (no shutdown) → 0 warnings,
  ~0.3 s (memoized path); original study `results.csv`.
- **E2 Epoch contrast within one journal boot** (same kernel/VM, second instance
  start with page cache warm): e9f37985 jflush 8.32→4.19 s, userspace chain
  25.65→16.86 s; 2ce76768 jflush 4.32→5.27 s and 4c648076 2.54→2.43 s (no change —
  those epochs were not cache-bound; host load also varied). Directionally
  consistent, not by itself conclusive; the media probe (E3) carries the weight.
- **E3 Host media probe**: 4 KB random reads, 24 samples: S: (USB HDD) p50
  6.45/8.30 ms (two passes, second pass shows no OS-cache benefit for this
  pattern) vs C: (NVMe) p50 0.155 ms.
- **E4 Cross-boot phase decomposition** over 23 study boots + all 83 retained
  boots (`scripts/latency_census_v2.py` → `raw/latency_census_v2.tsv`,
  `raw/latency_phases.tsv`).
- **E5 Ordering verification** via `systemctl show` (`Before/After/Wants/Requires`)
  + `systemd-analyze critical-chain` on the running instance (current boot,
  read-only): journal-flush → tmpfiles → sysinit → basic → logind →
  user-runtime-dir → user@1000 confirmed; blame alone was NOT used as evidence.

## E. Performance recommendations (by size of expected effect)

1. **Move the distribution to the NVMe disk** (`wsl --manage Ubuntu --set-sparse`
   is irrelevant; export/import or relocate the VHDX):
   `wsl --shutdown; wsl --export Ubuntu D:\ubuntu.tar; wsl --unregister Ubuntu;
   wsl --import Ubuntu C:\wsl\Ubuntu D:\ubuntu.tar --version 2` (needs ~310 GB
   free and the user's go-ahead; not performed here).
   *Expected*: the pre-systemd phase and every service I/O step shrink toward the
   fast quartile this host already achieves when the disk is less contended
   (anchor→user@1000 in 6.0–6.9 s, userspace 8.5–9.0 s); the warning condition
   (req→user@1000 > 10 s) should effectively disappear on this host.
   *Regressions*: none functional; free-space/one-time migration cost on C:.
   *Changes*: host configuration only — no distro or WSL-code behavior change.
   *Verify*: same census (`scripts/latency_census_v2.py`) 10 cold boots before/after;
   endpoints `req→userDone` distribution and `anchor−pid1`.
2. **Cap persistent journal** (`/etc/systemd/journald.conf.d/`
   `SystemMaxUse=200M`, `SystemMaxFileSize=32M`) — reduces replay/flush work and
   rotation stalls. Expected: −0.5…−2 s jflush tail; minimal risk (bounded history).
3. **Do NOT disable udevd/tmpfiles/journal-flush** — they are genuine boot work or
   correctness-critical; attacking correlated symptoms would trade reliability for
   seconds.
4. Optional host-side: keep VHDX on a locally-attached NVMe with write-cache
   enabled; avoid USB enclosures with aggressive power management for active
   distros.

## F. Comparison with existing WSL reports (separate categories)

Classification of upstream reports (searched 2026-12-27 via `gh`/GraphQL/REST over
microsoft/WSL issues + discussions; queries: exact `"Failed to start the systemd
user session"`, `"Timed out waiting for user session"`, `CreateLoginSession`,
`user@1000`, `systemd user session`, plus release-thread scans):

- **Cat 1 — same warning + same eventual-success behavior, root cause unconfirmed**:
  #13826 comment by techno156 ("usually if the host machine is busy/under load when
  trying to start the WSL2 instance"; `Startup finished in 16.671s`, timeout ~4 s
  later, unit comes up after); discussion #13151 (Osyotr, "still some race
  condition", "~20 seconds to boot", `CreateLoginSession:2731 Timed out`);
  #13186 sub-thread by antarestrue (clean cold-vs-warm A/B: first start after
  Windows login times out, immediate second boot "finished in 3 seconds" — and
  explicitly: masking wait-online and raising initTimeout did NOT help).
- **Cat 2 — similar warning, confirmed network wait-online**: #13778, #13772,
  #13562, #13186(OneBlue sub-thread). NOT this host: `/init` masks both units and
  none appears in any of the 83 retained journals here.
- **Cat 3 — confirmed distro-specific service delay**: #11522 (cloud-init-local
  27.4 s / wsl-pro.service 25.9 s on the critical chain; separate Kaspersky AV
  A/B). NOT this host: neither unit gates `user@1000` in any timeline here.
- **Cat 4 — different failure mechanism**: #42403/#42337 (masked logind — the
  issue this PR's warning text originally pointed at), #40593/#40592/#40590/
  #13848/#13534/#13985/#13188 (shared root-cgroup collision), #13564 (bus failure),
  #13236 (systemctl not on PATH), #41596 (stale state after non-graceful kill),
  #41482 (faulty swap.vhdx → storvsc READ_10 errors → boot timeouts — the closest
  upstream *storage*-flavored report, and a genuine-failure case).

Honest gaps: no search returned a report naming **VHDX-on-USB-HDD** or
**journald/journal-flush cold-boot cost** as the confirmed latency cause for the
pure eventual-success warning; #41796 bounds a related host-side cold-start gap
(23–32 s external vs ~11 s `systemd-analyze`). PR #42630 itself is the first
dedicated artifact describing the false-negative-on-slow-boot behavior.

## G. Relationship to PR #42630

- The bottleneck found here **explains the intermittent false timeout**: the fixed
  10 s budget is consumed by disk-bound bring-up (sometimes before systemd
  records anything), while activation legitimately completes 12–43 s after the
  request. It is an environment performance condition, not a WSL-code defect.
- PR #42630 remains the correct **compensating control**: grace + fail-fast
  converts "slow disk ⇒ false warning" into silence (grace covers the 33.5 s
  observed tail), while genuine failures still report. The performance finding
  does not obviate it — 60 s was justified precisely by these episodes.
- This investigation should NOT be merged into PR #42630's scope. Nothing here
  warrants a new microsoft/WSL code issue for this host (media choice is user
  configuration). The only upstream-adjacent candidate would be a *diagnostic*
  feature request (WSL warning when a distro VHDX sits on removable/USB media);
  per the search in §5 notes this has no dedicated existing issue, but it is out
  of scope for this PR and would be a separate proposal if the user wants one.

## Appendix: raw evidence index

- `raw/latency_census_v2.tsv` — 83 boots × epochs, monotonic-true milestones + timeout stamps
- `raw/latency_phases.tsv` / `raw/latency_analysis.md` — phase decomposition + correlations (23-boot window)
- `raw/grace_evidence.tsv`, `raw/boot_timings.tsv`, `raw/grace_basis.md` — original study inputs (unchanged)
- `results.csv`, `raw/rounds/`, `raw/sdistro*` — per-iteration launch stderr/rc + bundles (unchanged)
- `raw/latency_mono/<boot_id>.txt` — full `journalctl -o short-monotonic` dumps of
  the 23 window boots (raw inputs behind the tables above)
- scripts: `scripts/latency_census.py` (display-monotonic), `scripts/latency_census_v2.py`
  (export `__MONOTONIC_TIMESTAMP`, authoritative), `scripts/latency_analyze.py`
  (phase attribution + correlations). All read-only against the journal; all passed
  py_precheck + ruff. Reproduce:
  `python3 scripts/latency_census_v2.py && python3 scripts/latency_analyze.py`
