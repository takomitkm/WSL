# Second-round code review — findings & fixes (2026-12-27)

PR: [takomitkm/WSL#2](https://github.com/takomitkm/WSL/pull/2) branch
`fix/login-session-timeout-false-negative` (was `e19cae74`, now `1824807b`).
Upstream PR opened: [microsoft/WSL#42630](https://github.com/microsoft/WSL/pull/42630)
(head `1824807b`, 1 file, +40/-1).

## Findings

### 1. [Blocker, fixed in 1824807b] waitpid() got the pty master fd, not the child pid

`CreateLoginSession()` does:

```cpp
int LoginLeader;
const int Result = forkpty(&LoginLeader, nullptr, nullptr, nullptr);
```

Per POSIX/glibc `forkpty(3)`: the **return value** is the child pid in the parent,
and the pty **master fd** is written into `*amaster` (`LoginLeader`). The v2 grace
patch called `waitpid(LoginLeader, &Status, WNOHANG) == LoginLeader`, i.e. passed a
small fd number as a pid. That returns `-1/ECHILD`, so the login-exit fail-fast never
fired and the code fell back to the full `BootInitTimeout + 60 s` (70 s) timeout
on every failure. (Worse, if another child happened to have pid == fd number,
waitpid() could reap an unrelated child.)

Fix: capture the child pid from forkpty()'s return value and waitpid() on it:

```cpp
const pid_t LoginPid = Result;
...
if (waitpid(LoginPid, &Status, WNOHANG) == LoginPid)
```

Applied to all three branches: `fix/login-session-timeout-false-negative` (1824807b),
`fix-3.0.5/login-session-timeout` (b542f40e), `fix-3.1.0/login-session-timeout` (5f421622).

### 2. LoginSessions failure-cache effect (pre-existing, unchanged)

`LoginSessions.emplace(Uid, LoginLeader)` happens before the poll loop, so after a failed
attempt (`Timed out` / login exit) the uid stays in the map and later
`CreateLoginSession` calls return `true` immediately. This is upstream 3.0.5 behaviour
(not introduced here). Changing it (erase on failure / emplace on success) would change
login-session life-cycle semantics (possible repeated forkpty + /bin/login) and is out
of scope for this fix; noted as a limitation.

### 3. RetryWithTimeout timing semantics (verified)

`src/shared/inc/retryshared.h`: `stop = steady_clock::now() + timeout` at entry; after
each catch it throws if `now > stop`, otherwise sleeps the period. So `timeout` is a
total budget from the request time including the routine's exec time. Passing
`BootInitTimeout + LoginSessionGraceTimeout.count()` = 70 000 ms gives a 70 s window
from the request (+ up to one `systemctl` exec duration of overshoot). The harness
mirrors this exactly.

### 4. Edge cases (harness: `forkpty` modeled with fd != pid)

`harness/harness.cpp` now uses `HarnessForkpty(&LoginLeader)` which returns the child
pid and writes a real (different) fd number into `LoginLeader` — the v2 harness had
modeled `LoginLeader` as the pid, which hid finding #1. Result:
`ALL EXPECTATIONS PASSED (failures=0)` — 15 cases x 3 variants = 45 checks
(full output: `harness/harness-results.txt`).

| Case | ORIGINAL | v2 (e19cae74, bug) | v3 (1824807b, fixed) |
|---|---|---|---|
| iter01/iter12 in budget | ok | ok | ok |
| iter14 (act +31.5 s) | WARN +10.2 s | ok 31.8 s | ok 31.8 s |
| iter15 (act +33.6 s) | WARN +10.2 s | ok 33.7 s | ok 33.7 s |
| iter17 (act +16.1 s) | WARN +10.2 s | ok 12.2 s | ok 12.2 s |
| iter20 (act +28.2 s) | WARN +10.2 s | ok 22.8 s | ok 22.8 s |
| login exits 1 at +3 s | WARN +10.2 s | **WARN +70.2 s (fail-fast dead)** | **WARN +3.2 s** (`exited with status 1`) |
| login killed by SIGKILL | WARN +10.2 s | **WARN +70.2 s (fail-fast dead)** | **WARN +3.2 s** (`was signaled with 9`) |
| login exits 0, unit active +13 s | WARN +10.2 s | ok | ok |
| login exits 0, unit never active | WARN +10.2 s | WARN +70.2 s | WARN +70.2 s |
| unit `failed` | WARN +0.2 s | WARN +0.2 s | WARN +0.2 s |
| unit stuck activating | WARN +10.2 s | WARN +70.2 s | WARN +70.2 s |
| activates after grace (>70 s) | WARN | WARN +70.2 s | WARN +70.2 s |
| child reaped externally (ECHILD), never active | WARN | WARN +70.2 s | WARN +70.2 s |
| child reaped externally, unit active +13 s | WARN +10.2 s | ok | ok |

Notes on the edge behaviour:

- login exit **0** is not affirmative failure (continue polling; ok if the unit later
  becomes active, warn at 70 s if not).
- `waitpid() == -1` (ECHILD, e.g. child already reaped) is treated as "no evidence" and
  polling continues (fail-safe, bounded by the grace window).
- `signal(SIGCHLD, SIG_DFL)` is set right after forkpty and restored to `SIG_IGN` by a
  scope guard (upstream pattern). If the child exits before that, waitpid gets ECHILD
  and only the grace timeout applies.

## 60 s grace — measured basis (answer to the review note)

See `raw/grace_basis.md`, `raw/grace_evidence.tsv`, `raw/boot_timings.tsv`
(produced by `scripts/grace_evidence.py` + `scripts/grace_report.py` from
`journalctl -o short-monotonic`, read-only).

Key numbers (controlled 20-round cold-start study window, n=23 boots):

- kernel -> user@1000 Started: p50 8.98 s, p90 16.10 s, max 33.55 s
  (logind Starting->Started p50 1.66 s; user@ Starting->Started p50 2.27 s;
  PAM login opened p50 6.65 s after kernel).
- Required grace per timeout episode (d = user@ Started - timeout record;
  the record fires 10 s after the request): 1.90, 5.30, 6.19, 7.98, 22.44,
  31.44, 33.53 s (n=7 resolved). Worst = 33.5 s.
- 60 s covers 7/7 with 26.5 s (1.79x) headroom; total window 10+60 = 70 s.
  A 30 s grace would still false-warn on iter14/iter15 (31.4 / 33.5 s).
- Historical pre-optimization era (Dec 25-26, 117 episodes) reached d = 221.9 s —
  60 s deliberately does not cover those; they still warn.

## Verification status

- GHA `build-wsl-init-matrix` run 52048452136 (master+fix / 3.0.5+fix / 3.1.0+fix)
  — **3/3 success**. (The first dispatch, run 52047930060, failed at Configure CMake
  because the earlier initrd-workflow commit 75e426ee had overwritten
  build-wsl-init-matrix.yml with the unquoted `-DPACKAGE_VERSION=3.0.5.0`; restored
  by commit d8d0c703 on ci/build-init-matrix.)
- Live A/B of v2 initrd: stock 20/20 warn -> patched(v2) 0/20 warn -> restored 1/3
  (`ab-live-report.md`). v3 differs from v2 only in the fail-fast waitpid argument.
- Harness: `ALL EXPECTATIONS PASSED (failures=0)`, compiled with g++ 15.2 -Wall -Wextra.

## Remaining limitations

- 60 s is a bound derived from this host's cold-boot distribution; slower hardware or the
  old degraded-boot configuration can exceed it (they still get the warning at 70 s).
- LoginSessions failure memoization (pre-existing, see #2).
- Not validated on a real patched Windows host engine (v2 initrd live A/B covered the
  grace logic; v3's change is compile-verified only).
