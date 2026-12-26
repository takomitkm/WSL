# final-report.md — 结论与建议

## 一、是否复现

**复现。** 20 次冷启动中：

- **2/20**（iter14、iter17）`wsl.exe` 的 stderr 上出现原警告：
  `wsl: Failed to start the systemd user session for 'takomi'. See journalctl for more details.`
- **5/20**（iter12、14、15、17、20）guest journal 出现 WSL 内部对应错误：
  `WSL (2 - Interop) ERROR: CreateLoginSession:3017: Timed out waiting for user session for uid=1000`

注意：首轮检测漏掉了这两个警告——wsl.exe 把警告行以**单字节编码**追加在 UTF-16LE 输出之后，整段按 UTF-16LE 解码变成 CJK 乱码，ASCII 正则不可见。经字节级恢复重扫（`scripts/phase3b_rescan.py`）才检出。原始证据完整保存在 `raw/rounds/`，此结论可复核。**这不是"20 次未复现"**。

## 二、是否只在冷启动发生

本环境内：**是**。

- 20/20 冷启动均产生新 boot id（`boot_census.txt` 逐 boot 核对），排除复用实例。
- 5/5 热启动（实例已运行）0 警告、~0.3s 返回。热启动根本不重新走 `CreateLoginSession`→logind 初始化路径，**不等价于 user session 重新初始化**，不能证伪冷启动竞态。

## 三、user session 初始化时序竞态 —— 有直接证据

iter17 完整时间线（同一 boot 内，单调可靠）：

| 时刻 | 事件 |
|---|---|
| 04:08:09.29 | WSL interop 发起 login：`pam_unix(login:session): session opened` |
| 04:08:14.61 | systemd 才开始 `Starting systemd-logind.service...` |
| **04:08:14.89** | **WSL `CreateLoginSession:3017` 超时**（login 后 ~5.6s），此刻 logind 还没 Started |
| 04:08:16.25 | `Started systemd-logind.service`（晚于判败 1.36s） |
| 04:08:21.08 | `Started user@1000.service`，`Startup finished in 3.952s`，`Result=success`（晚于判败 6.2s） |

这正是任务书区分的第 4/5 类：**WSL 报告用户会话启动失败，但随后 user manager 成功**——单次 `wsl -d Ubuntu` 调用内部竞态，非"WSL 返回后异步变好"。20/20 轮 30s 复查全部 `active/running/success`、`systemctl --user` 全部 running：**没有任何一次真实的 systemd 层失败**（区别于 #42403：logind 在本机 static/enabled、未 masked、Result=success）。

伴生现象（同窗口）：慢轮立即查询时 `systemd` 私有 bus / journal 尚未就绪（iter14/15 `Failed to connect to system scope bus`；iter17 `systemctl is-system-running=starting`、`user@1000=inactive`）。即 VM 虽"启动完成"（命令可执行），**PID1 整链仍在初始化**，WSL 的登录会话创建落在这个窗口内。

## 四、启动优化与复现概率的关系

- **优化前**（journal 保留的 Dec 25–26 时代）：landscape-client 未禁用，boot userspace 34.6s–1min16.7s；`CreateLoginSession` 超时风暴，**单 boot 最高 55 次**（另有 36/39/27/21/15 次）。当时警告大概率高频可见。
- **优化后（本次）**：userspace ~16–25s（异常轮 53.7/56.9s），超时降为 5/20 boot（≤2 次/boot），stderr 警告 2/20。
- 判断：**启动优化确实大幅降低复现概率，但没有消除竞态**——最慢的几轮（60–74s）依然命中。风险变量是 "WSL login 请求" 与 "logind 可用" 的相对时序，launch 总时长本身不是可靠预测量（iter08 42.8s 无超时、iter12 36.6s 有超时）。
- 历史 "userspace ≈ 2分56秒" 属保留 journal 之前的独立历史记录，未混入本统计；其"landscape-client ≈ 1分25秒"形状与保留 journal 中的 landscape 超时风暴时代一致。

## 五、是否值得向 microsoft/WSL 提交新 Bug Report

**值得，且现有条目覆盖不了本形状。** 依据：

1. **#13186**（closed 2026-08）与 **#42403**（closed 2026-12-07，即上一轮对话）的根因是 **AlmaLinux 9 上 `systemd-logind.service` 被 masked**——unmask 即愈。本机 Ubuntu 26.04 logind 是 stock static、从未 masked、每次都成功启动，**根因不同**。
2. 本形状是 **WSL interop 侧固定超时（观测 ~5.6s）vs 慢 VM 上 logind 启动完成时刻（可晚 1.4–24s）的竞态**；WSL 判败后 user session 实际成功，警告是假阴性，且 WSL 不重试。
3. 附赠一条独立可报观察：**wsl.exe 输出编码不一致**——stderr 混排 UTF-16LE 与单字节 UTF-8/CP1252（本测试的漏检根源），对脚本化消费 wsl.exe 输出的所有工具都是坑。

提单前必须按工作区规则补做的功课（**尚未完成，故暂不发送**）：

- [ ] 按"发 issue 前必须查重"规则跑 `gh search issues 'Failed to start the systemd user session' --repo microsoft/WSL --state all`、GitHub 全局搜索 + `web_search`（含 "CreateLoginSession timed out"、"WSL login session race"），三种类型分开查；
- [ ] 与用户确认凭据使用与对外发布；
- [ ] 落盘 issue id + 发布前快照后再 POST。

### 可直接用于 GitHub Issue 的草案

**Title:** `wsl: "Failed to start the systemd user session" — interop CreateLoginSession timeout races slow logind start (not a masked-logind case)`

**Environment:** Windows 11 10.0.26300.10251; WSL 3.0.5.0; kernel 6.18.58.1-microsoft-standard-WSL2; Ubuntu 26.04 LTS; networkingMode=mirrored; memory=18GB swap=6GB autoMemoryReclaim=gradual.

**Symptom:** Intermittently on cold start (~10% in 20 trials here; higher on slower boots), `wsl.exe` prints
`wsl: Failed to start the systemd user session for 'takomi'. See journalctl for more details.`
yet `systemd-logind.service` is stock static/unmasked and `user@1000.service` starts successfully seconds later (`Result=active/running/success` in 20/20 follow-up checks). Related guest-journal line: `WSL (2 - Interop) ERROR: CreateLoginSession:3017: Timed out waiting for user session for uid=1000`.

**Repro steps:**
1. `wsl --shutdown`; wait 5 s.
2. `wsl -d Ubuntu` (fresh cold start).
3. On slow cold starts, stderr shows the warning with rc=0. Guest journal shows `CreateLoginSession:3017` timestamped **before** `Started systemd-logind.service`, while `Started user@1000.service` follows **after** — e.g. login request T+4.3 s, WSL timeout T+9.9 s, logind Started T+11.3 s, user@1000 Started T+16.1 s (journal timestamps, single boot).
4. 30 s later everything is `running`/`success`; a repeat (warm) launch never warns.

**Evidence (attach):** iter17 boot journal (`boot -3`), iter14 boot excerpt, per-boot census table, results.csv — archived in this issue's attachment.

**Expected:** WSL should wait/retry for the login session up to its documented timeout rather than report failure for a session that systemd starts successfully moments later; the message should also not be emitted when the session ultimately succeeds (or should be downgraded/retried).

**Notes for triage:** distinct from #13186 / #42403 (masked `systemd-logind` on AlmaLinux); no PAM/logind failure in journal (`pam_unix(systemd-user:session): session opened` clean); frequency correlates with VM cold-start duration (historically ~15–55 timeouts/boot during a slow-boot era, 0–2 now).

## 六、遗留不确定项

1. stderr 警告(2) vs journal 超时(5) 的触发差异——疑与连接路径（交互 launch vs interop/exec 连接）有关，未做逐连接打点实验。
2. `CreateLoginSession` 超时精确阈值（观测 ~5.6s；样本少）。
3. 慢轮绝对时间戳受 WSL 早期消息批量打戳 + rtc 校时影响；boot 内相对时序可靠，boot 边界绝对时刻仅供参考。
4. mirrored 网络 / autoMemoryReclaim / VHDX 落盘位置是否影响 systemd 整链速度——未操控变量，无法归因。

## 七、产物

- `results.csv`（20 行，修正检测）
- `summary.md`（方法与数字）
- `raw/rounds/iter01..20_*`、`warm01..05_*`、`baseline_*`、`boot_{history,census,skeleton,exact}.txt`、`rescan_report.txt`、`timeline_iter{14,17}.txt`
- `scripts/`（py_precheck + ruff 全绿后运行）
