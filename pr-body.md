## Summary

`CreateLoginSession()` in `src/linux/init/config.cpp` polls `systemctl is-active user@<uid>.service` with a fixed `BootInitTimeout` budget (default 10s, `WslDistributionConfig.h:74`). On slow cold boots, the budget expires **before** `systemd-logind.service` and `user@<uid>.service` become active. The catch block currently logs `Timed out waiting for user session` and returns `false`; `init.cpp:763` then prints the user-visible warning:

```
wsl: Failed to start the systemd user session for '<user>'. See journalctl for more details.
```

The `/bin/login -f <user>` child spawned by `forkpty` is **not** terminated, so the user manager starts successfully seconds later. The warning is a false negative.

This change re-checks `user@<uid>.service` once in the timeout path and checks whether the login leader exited with a non-zero status:
- If the unit became active right after the deadline, return `true` (no false warning).
- If `login` actually exited with an error, return `false` (real failure).
- Otherwise log a `LOG_WARNING` (still initializing) and return `false`, preserving existing behavior for genuinely stuck sessions.

## Root cause evidence (WSL 3.0.5.0)

Cold-start test on Windows 11 10.0.26300.10251 / WSL 3.0.5.0 / Ubuntu 26.04 / kernel 6.18.58.1:

- 20 independent cold starts (`wsl --shutdown` + 5s wait + `wsl -d Ubuntu`): **2 warnings**, **5 boots** with `WSL (2 - Interop) ERROR: CreateLoginSession:3017: Timed out waiting for user session for uid=1000` (line 3017 matches tag `3.0.5` exactly).
- `wsl.exe` exit code 0 in all 20 trials; `systemd-logind` static/active/running in all 20; `user@1000` `active/running, Result=success` in **20/20** including the two warning trials.
- Textbook timeline (iter17, single boot):

```
04:08:04.972  kernel: Linux version
04:08:09.290  login[176]: pam_unix(login:session): session opened
04:08:14.614  systemd[1]: Starting systemd-logind.service...
04:08:14.889  WSL CreateLoginSession:3017: Timed out waiting for user session for uid=1000   <-- +9.9s
04:08:16.250  systemd[1]: Started systemd-logind.service
04:08:16.900  systemd[1]: Starting user@1000.service...
04:08:21.075  systemd[1]: Started user@1000.service (Startup finished in 3.952s)            <-- +6.2s after WSL gave up
```

- 5 warm starts: 0 warnings (~0.3s, cached `LoginSessions` map returns true).
- Historical slow-boot era (retained journal): same timeout 15–55 times per boot; current optimized boot ≤2 times per boot.

## Notes

- This is **not** the masked `systemd-logind` root cause of #13186 / #42403 (logind is stock `static`, unmasked, and succeeds here).
- Also observed: `init.cpp:765` writes the warning as UTF-8 directly to stderr while `wsl.exe` writes its own messages as UTF-16LE, producing mixed-encoding stderr that garbles the warning for script consumers. Left untouched in this PR; worth addressing separately.
- Verification: code inspection against upstream sources; **no build/run of WSL engine performed** (this is a fork PR for review/discussion only).
