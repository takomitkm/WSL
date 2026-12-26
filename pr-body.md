## Summary

`CreateLoginSession()` in `src/linux/init/config.cpp` polls `systemctl is-active user@<uid>.service` with a fixed `BootInitTimeout` budget (default 10s, `WslDistributionConfig.h:74`). On slow cold boots the budget expires **before** `systemd-logind.service` and `user@<uid>.service` become active. The catch block logs `Timed out waiting for user session` and returns `false`; `init.cpp:763` then prints the user-visible warning:

```
wsl: Failed to start the systemd user session for '<user>'. See journalctl for more details.
```

The `/bin/login -f <user>` child spawned by `forkpty` is **not** terminated, so the user manager starts successfully seconds later — the warning is a false negative.

### Fix (v2)

- Add a bounded grace window (`BootInitTimeout + 60s`) so slow boots where `user@UID` legitimately becomes active 6–30 s after the request are **not** reported as failures.
- Fail fast with affirmative evidence: the unit reaches `failed`, or the `login` leader exits with a non-zero status / signal.
- Add the missing `#include <sys/wait.h>` required by `waitpid`/`WIFEXITED` / `WIFSIGNALED`.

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
- Historical slow-boot era in retained journal (`landscape-client.service` active): the same timeout occurred 15–55 times per boot; with the current startup optimization it is ≤2 per boot. Optimization reduced frequency but did not fix the race.

## Offline A/B replay (compiled decision logic over measured timelines)

`harness/harness.cpp` compiles the real `CreateLoginSession` body under ORIGINAL / v1 / v2 with a virtual clock driven by the measured per-boot anchors. Results (`ALL EXPECTATIONS PASSED`, 24/24):

| Case | ORIGINAL | v1 (single re-check) | v2 (grace + fail-fast) |
|---|---|---|---|
| iter14 (act +31.5 s) | WARN | WARN | **ok (waited 31.8 s)** |
| iter17 (act +16.1 s) | WARN | WARN | **ok (waited 12.2 s)** |
| iter12/15/20 | ok / WARN / WARN | ok / WARN / WARN | **ok** |
| genuine failure: `login` exits 1 | WARN (+10 s) | WARN | **WARN (~0.2 s, fail-fast)** |
| genuine failure: unit stuck activating | WARN (+10 s) | WARN | **WARN (+70 s)** |

v1 (a single immediate re-check at the deadline) was rejected because the unit is still `activating` at +10 s on all affected boots.

## Notes

- Not the masked `systemd-logind` root cause of #13186 / #42403 (logind is stock `static`, unmasked, and succeeds here).
- Separately observed: `init.cpp:765` writes the warning as UTF-8 to stderr while `wsl.exe` writes its own messages as UTF-16LE, producing mixed-encoding stderr that garbles the warning for script consumers. Left untouched in this PR.
- Verification status: offline replay + GHA Linux `init` compile matrix (fork-internal workflow); **no build/install of the closed Windows host engine or QEMU test of the interop path** (that path requires the Windows `wslservice` vsock peer).
