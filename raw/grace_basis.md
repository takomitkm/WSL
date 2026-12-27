# Grace-window evidence basis (LoginSessionGraceTimeout = 60 s)

Source: `journalctl -o short-monotonic` on the test distro (read-only).
Timestamps are monotonic seconds since the boot; wall-clock kmsg line ordering is not used (RTC-sync artifact).

## Boots in window `phase2-cold20` (n=23)

| stage (seconds) | n | min | p50 | p90 | max |
|---|---|---|---|---|---|
| kernel -> logind Starting | 23 | 2.97 | 4.57 | 9.64 | 20.28 |
| kernel -> logind Started | 23 | 4.18 | 6.36 | 11.28 | 25.98 |
| kernel -> login PAM session opened | 21 | 4.09 | 6.65 | 7.35 | 8.35 |
| kernel -> user@1000 Starting | 23 | 4.26 | 6.68 | 11.93 | 26.20 |
| kernel -> user@1000 Started | 23 | 5.99 | 8.98 | 16.10 | 33.55 |
| PAM session opened -> user@1000 Started | 21 | -1.50 | 1.64 | 6.15 | 11.79 |
| logind Started -> user@1000 Started | 23 | 1.77 | 2.51 | 6.58 | 7.57 |
| logind Starting -> Started (service duration) | 23 | 0.96 | 1.66 | 2.88 | 5.70 |
| user@1000 Starting -> Started (unit duration) | 23 | 1.33 | 2.27 | 6.32 | 7.35 |

## Boots in window `live-ab-stock-cold20` (n=21)

| stage (seconds) | n | min | p50 | p90 | max |
|---|---|---|---|---|---|
| kernel -> logind Starting | 20 | 3.89 | 5.75 | 6.92 | 9.70 |
| kernel -> logind Started | 20 | 5.29 | 7.74 | 9.65 | 16.33 |
| kernel -> login PAM session opened | 20 | -0.20 | 6.70 | 7.67 | 7.91 |
| kernel -> user@1000 Starting | 20 | 5.54 | 7.83 | 9.85 | 16.67 |
| kernel -> user@1000 Started | 17 | 8.23 | 10.02 | 11.52 | 11.79 |
| PAM session opened -> user@1000 Started | 17 | 1.74 | 3.31 | 4.13 | 6.52 |
| logind Started -> user@1000 Started | 17 | 1.97 | 2.65 | 3.43 | 3.88 |
| logind Starting -> Started (service duration) | 20 | 1.32 | 1.93 | 2.80 | 6.63 |
| user@1000 Starting -> Started (unit duration) | 17 | 1.88 | 2.57 | 3.15 | 3.56 |

## Boots in window `live-ab-patched` (n=25)

| stage (seconds) | n | min | p50 | p90 | max |
|---|---|---|---|---|---|
| kernel -> logind Starting | 25 | 2.54 | 4.25 | 4.91 | 6.21 |
| kernel -> logind Started | 25 | 3.62 | 5.67 | 6.93 | 7.62 |
| kernel -> login PAM session opened | 25 | 5.58 | 6.50 | 7.66 | 7.82 |
| kernel -> user@1000 Starting | 25 | 3.69 | 5.84 | 7.01 | 7.78 |
| kernel -> user@1000 Started | 25 | 5.21 | 8.49 | 10.73 | 11.65 |
| PAM session opened -> user@1000 Started | 25 | -2.05 | 1.87 | 3.50 | 4.17 |
| logind Started -> user@1000 Started | 25 | 1.59 | 2.68 | 3.91 | 4.93 |
| logind Starting -> Started (service duration) | 25 | 1.01 | 1.43 | 1.78 | 2.81 |
| user@1000 Starting -> Started (unit duration) | 25 | 1.51 | 2.23 | 3.65 | 4.65 |

## Boots in window `historical-dec25-26` (n=13)

| stage (seconds) | n | min | p50 | p90 | max |
|---|---|---|---|---|---|
| kernel -> logind Starting | 11 | 3.48 | 23.57 | 83.81 | 86.10 |
| kernel -> logind Started | 11 | 4.78 | 27.69 | 87.70 | 95.49 |
| kernel -> login PAM session opened | 13 | 4.64 | 21.70 | 72.49 | 85.10 |
| kernel -> user@1000 Starting | 9 | 4.86 | 27.98 | 232.03 | 239.29 |
| kernel -> user@1000 Started | 7 | 7.05 | 35.50 | 87.93 | 242.83 |
| PAM session opened -> user@1000 Started | 7 | -4.95 | 15.44 | 30.85 | 214.08 |
| logind Started -> user@1000 Started | 7 | 2.27 | 4.05 | 8.08 | 215.09 |
| logind Starting -> Started (service duration) | 11 | 1.30 | 3.45 | 4.11 | 9.39 |
| user@1000 Starting -> Started (unit duration) | 7 | 2.11 | 3.55 | 6.71 | 7.79 |

## Timeout episodes: required extra wait (grace) beyond the 10 s budget

For each boot where `CreateLoginSession:3017: Timed out waiting for user session` appears, d = (monotonic time of `Started user@1000.service`) - (monotonic time of the timeout record). A grace window must be >= d.

| window | episodes | resolved | min d | p50 d | max d |
|---|---|---|---|---|---|
| phase2-cold20 | 7 | 7 | 1.90 | 7.97 | 33.53 |
| live-ab-stock-cold20 | 24 | 0 | - | - | - |
| live-ab-patched | 1 | 0 | - | - | - |
| historical-dec25-26 | 160 | 117 | 6.67 | 21.82 | 221.88 |

### Resolved episodes in phase2 (the 20-round cold-start study)

| boot_first | boot_id | seq | timeout_mono | required grace d (s) |
|---|---|---|---|---|
| 12-27 03:59:30 | `86a268b5` | 1 | 36.052 | 1.902 |
| 12-27 03:33:19 | `47a7d8d0` | 1 | 42.048 | 5.296 |
| 12-27 04:08:04 | `e9f37985` | 1 | 36.420 | 6.186 |
| 12-27 04:08:04 | `e9f37985` | 2 | 83.619 | 7.975 |
| 12-27 04:12:42 | `2ce76768` | 1 | 180.872 | 22.435 |
| 12-27 04:03:01 | `1012d462` | 1 | 71.748 | 31.437 |
| 12-27 04:05:12 | `503e67d8` | 1 | 77.099 | 33.528 |

## Why 60 s

- Across all retained boots with a parsed timeout episode, d ranges 1.9–221.9 s (n=124).
- In the controlled 20-round cold-start study, the worst observed required grace is 33.5 s (>60 s needed would false-warn).
- 60 s grace covers all 7/7 resolved phase2 episodes; headroom over the worst = 26.5 s (1.79x).
- Fail-fast paths bound the other direction: unit `failed`, or the `login` leader exiting non-zero / by signal, returns immediately.
- The windows sum to `BootInitTimeout` (10 s) + 60 s = 70 s from the request; past that a genuine failure is reported as before.

