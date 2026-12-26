# Issue 草稿（源码级，待用户确认后再发）

目标仓库：`microsoft/WSL`（发送前需按工作区规则复查一次查重 + 用户确认凭据与对外发布）

---

## Title

`wsl: "Failed to start the systemd user session" false negative from 10s CreateLoginSession timeout on slow cold boots`

## Body

### Windows Version

Microsoft Windows [Version 10.0.26300.10251]

### WSL Version

WSL version: 3.0.5.0
Kernel version: 6.18.58.1-1
WSLg version: 1.0.79
MSRDC version: 1.2.7391
Direct3D version: 1.611.1-81528511
DXCore version: 10.0.26100.1-240331-1435.ge-release

### Are you using WSL 1, WSL 2, or WSLC?

- [x] WSL 2

### Distro Version

Ubuntu 26.04 LTS (Resolute Raccoon), systemd enabled

### Other Software

`/etc/wsl.conf`: `[boot] systemd=true`, `[user] default=takomi`.
`~/.wslconfig`: `networkingMode=mirrored`, `memory=18GB`, `swap=6GB`, `autoMemoryReclaim=gradual`.

### Repro Steps

1. `wsl --shutdown`, wait 5 seconds.
2. `wsl -d Ubuntu` (fresh cold start).
3. On slow cold starts (~10% in 20 trials here; higher when systemd boot is slow), `wsl.exe` prints to stderr while returning exit code 0:

```
wsl: Failed to start the systemd user session for 'takomi'. See journalctl for more details.
```

4. Guest journal shows the corresponding internal error and proves the session subsequently succeeds:

```
04:08:04.972  kernel: Linux version 6.18.58.1-microsoft-standard-WSL2
04:08:09.290  login[176]: pam_unix(login:session): session opened for user takomi(uid=1000)
04:08:14.614  systemd[1]: Starting systemd-logind.service - User Login Management...
04:08:14.889  WSL (2 - Interop) ERROR: CreateLoginSession:3017: Timed out waiting for user session for uid=1000
04:08:16.250  systemd[1]: Started systemd-logind.service - User Login Management.
04:08:16.900  systemd[1]: Starting user@1000.service - User Manager for UID 1000...
04:08:21.075  systemd[1]: Started user@1000.service - User Manager for UID 1000
04:08:21.075  systemd[557]: Startup finished in 3.952s.
```

### Expected Behavior

No warning when the user session starts successfully; or WSL should wait / re-check rather than report failure during an expected slow systemd boot.

### Actual Behavior

Warning printed by `wsl.exe` (~10 seconds after the login request), even though `systemd-logind.service` and `user@1000.service` start successfully seconds later.

### Root cause (from WSL source, tag 3.0.5)

- `src/linux/init/config.cpp:2929-3023` `CreateLoginSession()`: forks `/bin/login -f <user>` via `forkpty`, then polls `systemctl is-active user@<uid>.service` every 250ms with `RetryWithTimeout` bounded by `Config.BootInitTimeout`.
- `src/linux/init/WslDistributionConfig.h:74`: `int BootInitTimeout = 10 * 1000;` (10 seconds, overridable via `/etc/wsl.conf` `[boot] initTimeout`).
- The deadline starts when the request arrives, **not** when systemd is ready. On a slow cold boot the 10s budget expires before `systemd-logind.service` starts (in the trace above: timeout at +9.9s, logind Started at +11.3s, user@1000 Started at +16.1s). Catch block logs `Timed out waiting for user session` and returns `false` without killing the `login` child.
- `src/linux/init/init.cpp:763-766`: on `false`, prints `wsl: Failed to start the systemd user session for '...'. See journalctl for more details.` and continues launching the shell — no re-check, no retry, no cancellation of the in-flight login.

So the warning is a **false negative**: "user@ did not become active within 10s" reported as "failed to start the systemd user session".

### Additional findings

- 20 independent cold starts (`wsl --shutdown` + 5s wait + `wsl -d Ubuntu`): 2 stderr warnings, 5 boots with `WSL (2 - Interop) ERROR: CreateLoginSession:3017`, 20/20 `wsl.exe` exit code 0, 20/20 `systemd-logind` static/active/running, 20/20 `user@1000` `active/running, Result=success`.
- 5 warm starts: 0 warnings (~0.3s) — consistent with the static `LoginSessions` memoization in `config.cpp:2951-2960`.
- Historical slow-boot era in retained journal (`landscape-client.service` active): the same `CreateLoginSession` timeout occurred 15–55 times per boot; with current startup optimization it is ≤2 per boot. Optimization reduced frequency but did not fix the race.
- Separate encoding issue observed: the warning is written by guest `/init` as UTF-8 to stderr, while `wsl.exe` writes its own messages as UTF-16LE. The mixed-encoding stderr garbles the warning for script consumers (in our harness, ASCII regex missed both warnings until byte-level recovery).

### Why this is not a duplicate

- #13186 / #42403 / #42337: masked `systemd-logind.service` on AlmaLinux 9; unmask fixes it. Here logind is stock `static`, unmasked, and always succeeds (`Result=success`).
- #13826: cgroup regression fixed in 3.0.x by PR #40519; still reproduces here on 3.0.5.
- #41349: HNS/ICS firewall deadlock + cgroupv2 sync timeout.
- #41747: only addresses `Failed to connect to bus` polling noise, not the user-session failure warning.
- No existing microsoft/WSL issue or PR identifies the fixed 10s `BootInitTimeout` vs slow systemd-boot race as the root cause.

### Suggested fix

In `CreateLoginSession()` timeout path, before returning `false`: re-check `user@UID` once, and/or inspect the `login` child exit status to distinguish "still initializing" from "actually failed" (avoid the false-negative warning). Consider starting the deadline after `systemctl is-system-running` reaches `running`/`degraded`. Separately, unify stderr encoding so guest warnings are not garbled.

### Fork PR with a proposed patch

https://github.com/takomitkm/WSL/pull/2 (fork-internal PR, not targeting upstream)
