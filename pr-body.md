## Summary

`CreateLoginSession()` in `src/linux/init/config.cpp` polls `systemctl is-active user@<uid>.service` with a fixed `BootInitTimeout` budget (default 10s, `WslDistributionConfig.h:74`). On slow cold boots the budget expires **before** `systemd-logind.service` and `user@<uid>.service` become active. The catch block logs `Timed out waiting for user session` and returns `false`; `init.cpp:763` then prints the user-visible warning:

```
wsl: Failed to start the systemd user session for '<user>'. See journalctl for more details.
```

The `/bin/login -f <user>` child spawned by `forkpty` is **not** terminated, so the user manager starts successfully seconds later — the warning is a false negative.

## Changes

### v2 (commits e0ef8d20, e19cae74)

- Add a bounded grace window (`BootInitTimeout + 60s`) so slow boots where `user@UID` legitimately becomes active 6–34 s after the request are **not** reported as failures.
- Fail fast with affirmative evidence: the unit reaches `failed`, or the `login` leader exits with a non-zero status / signal.
- Add the missing `#include <sys/wait.h>` required by `waitpid`/`WIFEXITED` / `WIFSIGNALED`.

### v3 (commits 1824807b, cb615ab9) — fix the fail-fast's waitpid argument and the SIGCHLD race

`forkpty(&LoginLeader, ...)` writes the **pty master fd** into `LoginLeader` and
**returns the child pid**. v2 passed `LoginLeader` (the fd) to `waitpid()`, so
`waitpid()` returned -1/ECHILD and the login-exit fail-fast never fired — only the
full `BootInitTimeout + grace` (70 s) timeout path remained. Capture the child pid
and waitpid() on that:

```cpp
const pid_t LoginPid = Result;
...
if (waitpid(LoginPid, &Status, WNOHANG) == LoginPid)
```

Second, the interop server runs with `SIGCHLD` ignored (`ConfigInitializeCommon` →
`UtilSetSignalHandlers(..., true)`; auto-reap, `config.cpp:558`). The `SIG_DFL` setup
was after `forkpty()`, so a login child exiting between the fork and the disposition
change was auto-reaped and `waitpid()` only saw ECHILD — the early exit status was
lost and a genuinely failed login waited the whole 70 s window. `signal(SIGCHLD, SIG_DFL)`
and its restoration guard now run **before** `forkpty()` (commit cb615ab9; addresses
the Copilot review on this PR).

The same fixes are applied to the matching 3.0.5 / 3.1.0 branches.

### v4 (commit d1ee9b36; synced 16c76f0c / b085a73d) — audit: save/restore the previous SIGCHLD disposition

`signal()` is process-wide. `CreateLoginSession()` switches `SIGCHLD` to `SIG_DFL` before
`forkpty()` so an early-exiting login child keeps its exit status for `waitpid()`, but the
scope-exit guard restored a hard-coded `SIG_IGN`. When the disposition in effect on entry
is not `SIG_IGN` — e.g. the init main loop sets `SIGCHLD` back to `SIG_DFL` to feed its
signalfd watcher (`InitEntryUtilityVm`, `init.cpp:2578`) — that clobbered it for the rest
of the process. Save the value returned by `signal()` and restore it, mirroring
`UtilCreateProcessAndWait()` (`util.cpp:675/765`):

```cpp
const auto PreviousSigchldDisposition = signal(SIGCHLD, SIG_DFL);
auto restoreDisposition =
    wil::scope_exit([PreviousSigchldDisposition]() { signal(SIGCHLD, PreviousSigchldDisposition); });
```

Same-process side effects of the temporary `SIG_DFL` window (audit notes):

- while the window is open, other children of the init process exiting are no longer
  auto-reaped (`SIG_IGN` → `SIG_DFL`). A child that exits under `SIG_DFL` stays a zombie
  after the disposition is switched back to `SIG_IGN` (probed on the WSL2 kernel: state
  `Z` after exit and after `SIG_IGN`; only an explicit `waitpid()` reaps it). This is
  pre-existing in stock 3.0.5 (same toggle, shorter window); this PR moves the switch
  before `forkpty()` and extends the window to `BootInitTimeout + 60 s`. The `popen`'d
  `systemctl` helpers spawned inside the window are waited by `pclose()`;
- on the user-distro init process (read-only `/proc` check of `/init`, pid 2: `SigIgn`
  has SIGCHLD set, `SigBlk=0`, 2 threads) the steady state is `SIG_IGN` and no
  distro-init signalfd watcher is armed (`LX_WSL2_DISTRO_INIT_PID` is only passed to the
  system distro), so save/restore is a no-op there and protects the `SIG_DFL` case at no
  cost;
- `config.cpp` itself still contains no `waitpid(-1)` (asserted). `init.cpp` does run
  `waitpid(-1)` reapers — the `InitEntryUtilityVm` main loop reaps every child when it
  watches a distro init pid through a signalfd, the command relay runs in its own
  process, and a detached thread reaps during teardown. The status-steal race against
  the login child stays fail-safe and is modelled by the `reaper_race_*` cases.

This v4 change is covered by the compiled harness, local WSL red/green and CI only; no
live WSL integration run was repeated for it (the live A/B below was run for the grace
window, whose logic is unchanged).

### Checked-in regression tests (commits 33d0cd4b → 15114dcb → 843d1667 → 2ad196e1 → d1ee9b36, synced 648cfac5 / 801dc5c7 / 16c76f0c / b085a73d)

`test/linux/init/LoginSessionTests.cpp` + `test/linux/init/extract_production.py`
(standalone C++, no framework dependency) + `.github/workflows/login-session-tests.yml`
(ubuntu-latest, g++ `-std=c++20 -O2 -Wall -Wextra`).

The behavior cases compile the **production** `CreateLoginSession()`: the extract
script slices the whole definition (function-try-block `try`/`catch (...)` included)
verbatim out of `src/linux/init/config.cpp` into
`production_CreateLoginSession.inc`, which the test `#include`s against injected
dependencies (virtual-clock `RetryWithTimeout`, `UtilExecCommandLine` stub, modeled
`forkpty` with master fd != child pid, modeled SIGCHLD auto-reap disposition).
Each case runs in a forked process, so the function-local static `LoginSessions`
memoization map starts empty. A one-line `return false;` injected at the top of the
production body fails 19 checks; stock 3.0.5 fails 22 (behavior + structural). The
hand-written legacy baseline and the two historical bug shapes
(the `waitpid(LoginLeader)` fd shape; `SIG_DFL`-after-`forkpty`) remain only as
regression locks proving the harness detects them (~70 s vs <5 s fail-fast).

- activation after `BootInitTimeout` (iter14/15/17/20 anchors), grace exhaustion
  (unit failed / stuck / beyond 70 s), nonzero+signaled login exits, early exit
  before `SIG_DFL`, memoization second call;
- each case checks both bounds and the warning path: timeout cases (`login_exit_0`,
  `stuck`, `late_beyond_grace`) require `waited >= 70 s` (BootInitTimeout 10 s +
  grace 60 s, observed 70.2 s) plus the `Timed out waiting for user session` log;
  affirmative-failure cases pin `exited with status 1` / `was signaled with 9` /
  `returned: failed`. A grace cut to 5 s fails 8 checks (timeout cases report
  15.2 s and are rejected);
- SIGCHLD disposition preservation: the modeled `signal()` returns the previous
  disposition; `disposition_dfl_kept` (steady state `SIG_DFL` must remain `SIG_DFL`;
  fails on the pre-v4 code) and `disposition_ign_kept` (steady state `SIG_IGN` restored
  to `SIG_IGN`);
- the harness waits for the modeled child with `waitid(..., WNOWAIT)` (observes
  termination without consuming the exit status), no timing assumption;
- SIGCHLD interactions with other reapers are covered: `config.cpp` itself contains
  no process-wide `waitpid(-1)` (asserted structurally); `init.cpp` does run
  `waitpid(-1)` reapers (the `InitEntryUtilityVm` main loop when it watches a distro
  init pid through a signalfd; the command relay in its own process; a teardown
  thread), and two fail-safe cases model a concurrent `waitpid(-1)` reaper stealing
  the login child's status (ECHILD for the code under test): a unit that never
  activates still warns at grace exhaustion (70.2 s), a unit that activates in the
  window still succeeds;
- real forkpty/PAM behavior is out of scope for the compiled harness (it needs a
  live guest with systemd); it is covered by the live A/B below (warning
  elimination) and the existing `SystemdUser` TAEF tests in
  `test/windows/wsl/UnitTests.cpp` (session startup); the fail-fast/status paths
  are deliberately covered by the harness because login never fails on a healthy
  boot, so live runs cannot exercise them.
- structural assertions parse `src/linux/init/config.cpp` (argv[1]): `waitpid()`
  must use `LoginPid`, `waitpid(LoginLeader, ...)` must not appear, `SIG_DFL`
  must precede `forkpty()`, `<sys/wait.h>` must be included, grace constant and
  combined deadline must exist, the previous SIGCHLD disposition must be saved
  (`const auto PreviousSigchldDisposition = signal(SIGCHLD, SIG_DFL);`) and restored
  in the scope_exit, and a hard-coded `signal(SIGCHLD, SIG_IGN)` restore must not
  appear.

Local red/green (WSL g++, `-Wall -Wextra`): patched head → `ALL CHECKS PASSED
(failures=0)`; pre-v4 head `2ad196e1` → `SOME CHECKS FAILED (failures=4)` (disposition
case + 3 structural); stock 3.0.5 → `SOME CHECKS FAILED (failures=22)`; production-body
`return false;` mutant → `failures=19`; grace-5s mutant → `failures=8`. CI:
`pull_request` builds the PR merge ref; `workflow_dispatch` builds its matrix from
the `branches` input (validated in `prepare`; dispatched with an explicit branch
list) — PR run https://github.com/takomitkm/WSL/actions/runs/52094396780 (success),
dispatch run https://github.com/takomitkm/WSL/actions/runs/52094517400 (3/3 success,
each leg checked out the branch from the input).

`src/linux/init/config.cpp` is byte-identical for this region across tags `3.0.5`, `3.1.0`, and `master`, so the same patch applies to all three.

## Root cause evidence (WSL 3.0.5.0)

20 independent cold starts on Windows 11 10.0.26300.10251 / WSL 3.0.5.0 / Ubuntu 26.04 / kernel 6.18.58.1:

- 2 stderr warnings, 5 boots with `WSL (2 - Interop) ERROR: CreateLoginSession:3017: Timed out waiting for user session for uid=1000` (line 3017 matches tag `3.0.5` exactly).
- `wsl.exe` exit code 0 in 20/20; `systemd-logind` static/active/running in 20/20; `user@1000` `active/running, Result=success` in **20/20**, including the two warning trials.
- Textbook timeline (iter17, single boot):

```
04:08:04.972  kernel: Linux version 6.18.58.1-microsoft-standard-WSL2
04:08:09.290  login[176]: pam_unix(login:session): session opened
04:08:14.614  systemd[1]: Starting systemd-logind.service...
04:08:14.889  WSL CreateLoginSession:3017: Timed out waiting for user session for uid=1000   <-- +9.9s
04:08:16.250  systemd[1]: Started systemd-logind.service
04:08:16.900  systemd[1]: Starting user@1000.service...
04:08:21.075  systemd[1]: Started user@1000.service (Startup finished in 3.952s)            <-- +6.2s after WSL gave up
```

- 5 warm starts: 0 warnings (~0.3 s; consistent with the static `LoginSessions` memoization in `config.cpp:2951-2960`).
- Historical slow-boot era in retained journal (before the startup optimization): the same timeout occurred 15–55 times per boot; with the current optimization it is ≤2 per boot. The optimization reduced frequency but did not fix the race.

## Measured cold-boot timeline — basis for the 60 s grace

Data: `journalctl -o short-monotonic` on the guest (monotonic seconds; wall-clock
kmsg ordering is not used because of RTC-sync artifacts). 23 boots in the
20-round cold-start study window (20 rounds + warm-up boots).

### Stage timings (seconds)

| stage | n | min | p50 | p90 | max |
|---|---|---|---|---|---|
| kernel -> logind Starting | 23 | 2.97 | 4.57 | 9.64 | 20.28 |
| kernel -> logind Started | 23 | 4.18 | 6.36 | 11.28 | 25.98 |
| kernel -> login PAM session opened | 21 | 4.09 | 6.65 | 7.35 | 8.35 |
| kernel -> user@1000 Starting | 23 | 4.26 | 6.68 | 11.93 | 26.20 |
| kernel -> user@1000 Started | 23 | 5.99 | 8.98 | 16.10 | 33.55 |
| PAM session opened -> user@1000 Started | 21 | -1.50 | 1.64 | 6.15 | 11.79 |
| logind Started -> user@1000 Started | 23 | 1.77 | 2.51 | 6.58 | 7.57 |
| logind Starting -> Started | 23 | 0.96 | 1.66 | 2.88 | 5.70 |
| user@1000 Starting -> Started | 23 | 1.33 | 2.27 | 6.32 | 7.35 |

### Required grace (each timeout episode)

`d` = monotonic time of `Started user@1000.service` minus monotonic time of the
`CreateLoginSession ... Timed out` record (emitted after the `BootInitTimeout`=10 s
budget expires). A grace window must be >= d.

| d (s) | boot |
|---|---|
| 1.90 | 12-27 03:59:30 `86a268b5` |
| 5.30 | 12-27 03:33:19 `47a7d8d0` |
| 6.19 | 12-27 04:08:04 `e9f37985` #1 |
| 7.98 | 12-27 04:08:04 `e9f37985` #2 |
| 22.44 | 12-27 04:12:42 `2ce76768` |
| 31.44 | 12-27 04:03:01 `1012d462` |
| 33.53 | 12-27 04:05:12 `503e67d8` |

- Worst observed required grace in the study: **33.5 s**.
- 60 s grace covers 7/7 resolved episodes with 26.5 s (1.79x) headroom; total window from the request is 10 + 60 = 70 s.
- Why not smaller: a single re-check at the deadline (v1) misses every episode (the unit is still `activating`); even a 30 s grace fails `iter14` (31.4 s) and `iter15` (33.5 s) and the user-visible warning would return on those two boots.
- Why bounded: fail-fast returns promptly on affirmative evidence (unit `failed`; login leader exit non-zero / signal); otherwise the warning is still reported after 70 s, so a genuinely stuck boot is not hidden forever.

Historical caveat: in the pre-optimization slow-boot era retained in the journal
(Dec 25–26) `d` reached 221.9 s (n=117 episodes) — 60 s deliberately does not cover
those pathological boots; they still warn as before.

## Offline A/B replay (compiled decision logic over measured timelines)

`harness/harness.cpp` compiles the real `CreateLoginSession` body under
ORIGINAL / v2 (PR head e19cae74) / v3 (1824807b + cb615ab9). `forkpty` is modeled with
**fd != pid** (POSIX semantics) and the `SIG_IGN` auto-reap disposition, so both the
waitpid bug and the SIGCHLD race are observable. Result:
`ALL EXPECTATIONS PASSED (failures=0)` — 17 cases x 3 variants = 51 checks:

| Case | ORIGINAL | v2 (e19cae74) | v3 (cb615ab9) |
|---|---|---|---|
| iter01/iter12 (act in budget) | ok | ok | ok |
| iter14 (act +31.5 s) | WARN (+10.2 s) | ok (31.8 s) | ok (31.8 s) |
| iter15 (act +33.6 s) | WARN (+10.2 s) | ok (33.7 s) | ok (33.7 s) |
| iter17 (act +16.1 s) | WARN (+10.2 s) | ok (12.2 s) | ok (12.2 s) |
| iter20 (act +28.2 s) | WARN (+10.2 s) | ok (22.8 s) | ok (22.8 s) |
| login exits 1 at +3 s | WARN (+10.2 s) | WARN (+70.2 s, fail-fast dead) | WARN (+3.2 s, fail-fast) |
| login killed by SIGKILL | WARN (+10.2 s) | WARN (+70.2 s, fail-fast dead) | WARN (+3.2 s, fail-fast) |
| login exits 0, unit activates at +13 s | WARN (+10.2 s) | ok | ok |
| login exits 0, unit never active | WARN (+10.2 s) | WARN (+70.2 s) | WARN (+70.2 s) |
| child exits before SIG_DFL, never active | WARN (+10.2 s) | WARN (+70.2 s, status auto-reaped) | WARN (+0.2 s, fail-fast) |
| child exits before SIG_DFL, unit active at +13 s | WARN (+10.2 s) | ok | WARN (+0.2 s, fail-fast) |
| unit `failed` | WARN (+0.2 s) | WARN (+0.2 s) | WARN (+0.2 s) |
| unit stuck activating | WARN (+10.2 s) | WARN (+70.2 s) | WARN (+70.2 s) |
| activates after grace (>70 s) | WARN | WARN (+70.2 s) | WARN (+70.2 s) |
| child reaped externally (waitpid -> ECHILD), never active | WARN | WARN (+70.2 s) | WARN (+70.2 s) |
| child reaped externally, unit active at +13 s | WARN (+10.2 s) | ok | ok |

v1 (single immediate re-check at the deadline) was rejected because the unit is still
`activating` at +10 s on all affected boots.

## Verification status

- **Live A/B (initrd swap)**: with the global `initrd.img` temporarily swapped on the
  test host, stock 3.0.5 gave 20/20 warnings; the patched initrd gave **0/20**;
  restoring stock brought the warning back (1/3). Original initrd restored and
  sha256-verified. The live A/B exercises the **grace window** (the false-negative the
  warning represents), and that window's logic is byte-identical from v2 through v3+;
  v3/v3+ changed only the *fail-fast* path (the `waitpid()` argument and the SIGCHLD
  ordering), which governs how fast a genuine failure is reported — a path that does
  not occur on a healthy boot, so live runs cannot exercise it. It is covered instead
  by the compiled harness rows above (login exit ≠ 0 / signaled / status auto-reaped)
  and the structural `LoginPid`/`SIG_DFL`-before-`forkpty` assertions.
- **GHA Linux init compile matrix**: master+fix / 3.0.5+fix / 3.1.0+fix —
  run https://github.com/takomitkm/WSL/actions/runs/52095178919 (3/3 success, current
  heads d1ee9b36 / 16c76f0c / b085a73d); earlier run 52051263824 (after the cb615ab9 push).
- **Checked-in regression test CI** (`login-session-tests.yml`): PR run
  https://github.com/takomitkm/WSL/actions/runs/52094396780 (merge ref, success, head d1ee9b36);
  dispatch run https://github.com/takomitkm/WSL/actions/runs/52094517400 (3/3 success,
  matrix built from the `branches` input).
- **QEMU**: not applicable — the path needs the Windows `wslservice` vsock peer.

## Notes

- Not the masked `systemd-logind` root cause of #13186 / #42403 (logind is stock `static`, unmasked, and succeeds here).
- Separately observed: `init.cpp:765` writes the warning as UTF-8 to stderr while `wsl.exe` writes its own messages as UTF-16LE, producing mixed-encoding stderr that garbles the warning for script consumers. Left untouched in this PR.
- Pre-existing (unchanged): `LoginSessions.emplace(Uid, ...)` happens before the poll, so a failed first attempt remains cached as "created". `waitpid()` returning -1 (ECHILD) is treated as no evidence and polling continues (fail-safe).
