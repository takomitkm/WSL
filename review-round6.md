# Round-6 audit — SIGCHLD process-wide side effects of CreateLoginSession() (2026-12-27)

PR: [takomitkm/WSL#2](https://github.com/takomitkm/WSL/pull/2) branch
`fix/login-session-timeout-false-negative` (2ad196e1 → **d1ee9b36**).
Upstream: [microsoft/WSL#42630](https://github.com/microsoft/WSL/pull/42630) (head d1ee9b36).
Backports synced: `fix-3.0.5/login-session-timeout` 648cfac5 → **16c76f0c**,
`fix-3.1.0/login-session-timeout` 801dc5c7 → **b085a73d**.

Audit question: `CreateLoginSession()` temporarily sets `signal(SIGCHLD, SIG_DFL)`
(every ~250 ms for the `waitpid(LoginPid, ..., WNOHANG)` fail-fast). `signal()` is
process-wide — can this affect other child reaping or signal handling in the same
process?

## Findings

### 1. [fixed in d1ee9b36] hard-coded SIG_IGN restore clobbers the previous disposition

The scope-exit guard restored a hard-coded `SIG_IGN`:

```cpp
signal(SIGCHLD, SIG_DFL);
auto restoreDisposition = wil::scope_exit([]() { signal(SIGCHLD, SIG_IGN); });
```

`signal()` is process-wide. The disposition in effect on entry is not guaranteed to be
`SIG_IGN`: `InitEntryUtilityVm` (init.cpp:2578) sets `SIGCHLD` back to `SIG_DFL` so its
signalfd branch (init.cpp:2688-2728, `waitpid(-1, ..., WNOHANG)` reaper that watches
`distroInitPid`) receives child exits. After a `CreateLoginSession()` call, the
hard-coded `SIG_IGN` would silently turn that watcher off for the rest of the process.
A blocked, ignored signal is discarded, so signalfd yields nothing.

Fix (mirrors `UtilCreateProcessAndWait()`, util.cpp:675/765):

```cpp
const auto PreviousSigchldDisposition = signal(SIGCHLD, SIG_DFL);
auto restoreDisposition =
    wil::scope_exit([PreviousSigchldDisposition]() { signal(SIGCHLD, PreviousSigchldDisposition); });
```

Same change in the two backport branches. Tests:
- modeled `signal()` returns the previous disposition;
- `disposition_dfl_kept` (steady state SIG_DFL stays SIG_DFL — **fails on the pre-v4
  code**, red/green proof) and `disposition_ign_kept` (SIG_IGN restored to SIG_IGN);
- structural assertions: previous disposition saved + restored, no hard-coded
  `signal(SIGCHLD, SIG_IGN)` restore; stale waitpid(-1) comments corrected.

### 2. [pre-existing, unchanged, documented] during the window other children are not auto-reaped

While the window is open, `SIGCHLD` is `SIG_DFL` instead of `SIG_IGN`, so other children
of the init process that exit are no longer auto-reaped. Probe on the WSL2 kernel
(`sigchld_zombie_probe.py`, two children of the probing process): a child that exits
under `SIG_DFL` becomes a zombie, and `signal(SIGCHLD, SIG_IGN)` afterwards does **not**
retroactively reap it (`state=Z` after exit and after SIG_IGN; only an explicit
`waitpid()` reaps it). Stock 3.0.5 had the same toggle around its wait loop; this PR
moves the switch before `forkpty()` and extends the worst-case window to
`BootInitTimeout + 60 s` (70 s). Children spawned inside the window via `popen()`
(`systemctl is-active`) are waited by `pclose()` (specific pid), not leaked.
Not fixable without a different mechanism (status retention for `waitpid(LoginPid)`
requires the toggle); recorded as a known bounded side effect.

### 3. [clarified] same-process `waitpid(-1)` reapers

- `config.cpp` still contains no `waitpid(-1)` (structural assertion kept).
- `init.cpp` reapers: `InitEntryUtilityVm` main loop reaps every child **when**
  `distroInitPid` is present (signalfd branch); the command relay is its own process;
  the shutdown thread reaps during teardown. Status steal vs `waitpid(LoginPid)` stays
  fail-safe and is modelled by the `reaper_race_*` harness cases.
- Live read-only check of the running user-distro init (`/init`, pid 2):
  `SigIgn = fffffffc7ff9fefe` → SIGCHLD bit set (SIG_IGN steady state), `SigBlk=0`
  (no signalfd watcher armed), 2 threads. `LX_WSL2_DISTRO_INIT_PID` is only passed to
  the system distro (`LaunchSystemDistro`), the user distro gets `std::nullopt`
  (fork_main.cpp:2433) — so save/restore is a no-op on the common path and protects
  the SIG_DFL case at no cost.

## Verification (compiled harness + CI only — not a live WSL integration run)

Local WSL Ubuntu g++ `-std=c++20 -O2 -Wall -Wextra`:

| config | result |
|---|---|
| patched head d1ee9b36 | `ALL CHECKS PASSED (failures=0)` |
| pre-v4 head 2ad196e1 | `SOME CHECKS FAILED (failures=4)` (disposition_dfl_kept + 3 structural) |
| stock 3.0.5 | `SOME CHECKS FAILED (failures=22)` |
| `return false;` mutant | `failures=19` |
| grace-5s mutant | `failures=8` |
| patched 3.0.5 backport config | `ALL CHECKS PASSED (failures=0)` |

CI (fork repo):
- `login-session-tests-pr` (pull_request, merge ref, head d1ee9b36): **success**
  (run 52094396780, job 161080443444);
- `login-session-tests` dispatch matrix, 3 branches: **3/3 success** (run 52094517400;
  checkout refs verified from job logs: fix/login-session-timeout-false-negative,
  fix-3.0.5/login-session-timeout, fix-3.1.0/login-session-timeout);
- `build-wsl-init-matrix` (Windows CMake build of the init on all 3 fixed branches):
  **3/3 success** (run 52095178919).
- Upstream PR microsoft/WSL#42630 checks visible: `license/cla` pass (the fork's
  `login-session-tests` workflow runs in the fork repo; upstream does not run it for
  fork PRs without approval).

Not claimed: a live WSL integration run for this v4 change. The live A/B test
(stock 20/20 warnings vs patched 0/20) was performed for the grace window, whose logic
is unchanged by v4.
