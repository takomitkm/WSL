# summary.md — WSL systemd user session warning 复现实测汇总

日期：2026-12-27（本机本地时间 CST）
执行者：ZCode agent（只读观测，未做任何系统配置修改）

## 1. 环境版本

| 项 | 值 |
|---|---|
| Windows | 10.0.26300.10251 (Windows 11) |
| WSL | 3.0.5.0 |
| 内核 | 6.18.58.1-microsoft-standard-WSL2 |
| 发行版 | Ubuntu 26.04 LTS (Resolute Raccoon) |
| 网络模式 | mirrored（`.wslconfig`: memory=18GB, swap=6GB, autoMemoryReclaim=gradual） |
| 用户 UID | 1000 (takomi) |
| systemd-logind | static（socket 激活，正常，非 masked） |

## 2. 测试方法

- 阶段一：基线采集（host 侧 `wsl --version/--status/-l -v` + 20 项 guest 侧状态，存 `raw/baseline_*.txt`）。
- 阶段二：**20 次独立冷启动**（每轮 `wsl --shutdown` → 等 5s → `wsl -d Ubuntu` 计时捕获 stdout/stderr/rc → 立即采集 guest 状态包 + 启动 journal → 30s 后复查）。每轮文件立即落盘：`raw/rounds/iterNN_*_{launch,bundle,recheck}.txt`。
- 阶段三：逐轮时间线关联 + **全量多编码重扫**（`raw/rescan_report.txt`、`raw/boot_census.txt`、`raw/boot_skeleton.txt`、`raw/boot_exact.txt`）。
- 阶段四：journal 保留历史（Dec 25 起 38 个 boot）的启动耗时与 landscape-client 对照。
- 阶段五：5 次热启动对照（不 shutdown，存 `raw/rounds/warmNN_*.txt`），不计入冷启动统计。

## 3. 核心数字

| 指标 | 结果 |
|---|---|
| 冷启动总次数 | 20（每轮确认 shutdown 生效、每轮新 boot id，见 boot_census） |
| **警告在 wsl.exe stderr 出现** | **2 / 20**（iter14、iter17；经编码修复检出，见 §6） |
| **journal 中 WSL `CreateLoginSession:3017` 超时** | **5 / 20 boot**（iter12、14、15、17、20；其中 iter17 同一 boot 出现 2 次） |
| wsl.exe 退出码 | 20/20 = 0（无一次启动失败） |
| logind 异常（masked/failed） | **0 / 20**；全部 `static/active/running` |
| user@1000 最终失败 | **0 / 20**；全部 `active/running, Result=success` |
| 30s 复查 `systemctl --user is-system-running` | 20/20 = running |
| 热启动 5 次 | 0 警告，全部 ~0.3s 复用实例 |
| 启动耗时 | min 14.28s / median 32.55s / mean 34.03s / max 74.28s |
| userspace Startup finished | 正常轮 ~16-22s；超时轮 21.8 / 25.6 / 53.7 / 56.9 s；（Dec 26 前时代 34.6-76.7s） |

## 4. 警告-正例逐轮时间线（决定性证据）

**iter17（boot -3；stderr 警告 + journal 超时 + user@ 最终成功）——教科书式 case 4/5：**
```
04:08:04.97  kernel: Linux version（VM 起）
04:08:09.29  login[176]: pam_unix(login:session): session opened   ← WSL interop 发起登录
04:08:14.61  systemd[1]: Starting systemd-logind.service...
04:08:14.89  WSL (2 - Interop) ERROR: CreateLoginSession:3017: Timed out waiting for user session for uid=1000
             ↑ WSL 等待 ~5.6s 后放弃；此刻 logind 尚未 Started（早 1.36s）
04:08:16.25  systemd[1]: Started systemd-logind.service
04:08:16.90  systemd[1]: Starting user@1000.service...
04:08:17.11  pam_unix(systemd-user) session opened → c1 (manager)
04:08:21.07  systemd[557]: Startup finished in 3.952s
04:08:21.07  systemd[1]: Started user@1000.service   ← 用户会话实际成功（比 WSL 判败晚 6.2s）
04:08:21.07  systemd[1]: Startup finished in 25.649s
```
wsl.exe 侧：rc=0、launch 37.06s、stderr 带警告（恢复文本：
`wsl: Failed to start the systemd user session for 'takomi'. See journalctl for more details.`）。

**iter14（boot -6；最慢轮，71.29s launch）：** 同一形状——`CreateLoginSession` 超时落在 kernel 起始与 logind `Starting`（晚 19.3s）之前；`Started user@1000` 再晚 7.1s 成功（boot 总 userspace 56.893s）。立即 bundle 时连 system bus 都未出现（`Failed to connect to system scope bus via local transport`），30s 复查 `active/running/success`。
注意：boot 内部顺序可靠；WSL 早期消息随 journal 落盘批量打戳 + rtc_cmos 校时（20:01:49 UTC），绝对时间戳与 bundle 墙钟可差 ~1 分钟。

**超时但未弹警告的轮（iter12、15、20）：** 同样有 1 次 `CreateLoginSession` 超时、user@1000 随后成功，但 wsl.exe stderr 干净。→ 「journal 超时」比「stderr 警告」更频繁（5 vs 2），警告只在特定连接路径上弹出（未完全查明，见 §7）。

## 5. 对启动慢历史的关联（阶段四）

- 保留 journal（自 Dec 25 16:08）内可见 landscape-client 时代：boot 34.6–36.8s、一次 **1min16.7s**；`landscape-client.service` 以 ~100s 周期反复 `Failed with result 'signal'/'timeout'`；**超时风暴**：单 boot `CreateLoginSession` 最多 **55 次**（Dec 25 16:32 boot）、另有 36、39、27、21、15 次等。
- 当前（优化后）：landscape-client **disabled**，本次 20 轮里最多单 boot 出现 2 次超时；警告 2/20。
- 结论方向：**慢启动（尤其 interop 前 systemd 整链延迟）与该警告强相关**；启动优化显著降低了复现频率（从"几乎每次连接都超时"到"20 次冷启动 2 次弹警告"）。但本次 20 轮中最慢轮（71s/74s launch）仍命中超时（其中 71s 轮弹出警告），且 37s 的 iter17 也弹警告——**优化降低概率，不消除竞态**。Windows 侧 launch 时长本身不是可靠预测量（iter08 42.8s 无超时，iter12 36.6s 有超时），真正的判据是 guest 内 "WSL login 请求 → logind 可用" 的相对时序。
- 历史"userspace ≈ 2分56秒"记录早于保留 journal（Dec 25 之前），**独立历史档案，未混入本次统计**。

## 6. 重要方法论发现：混合编码导致首轮漏检

wsl.exe 的 stderr 是**混合编码**：UTF-16LE 头（localhostForwarding 提示）之后追加**单字节**（UTF-8/CP1252）警告行。按整段 UTF-16LE 解码后警告变成 CJK 乱码（`獷㩬...`），ASCII 正则第一轮全部漏掉（20/20 报"无警告"）。经 `text.encode('utf-16-le').decode('utf-8')` 恢复才检出 iter14/iter17（`scripts/phase3b_rescan.py`，报告 `raw/rescan_report.txt`）。
→ 这正对应本机 AGENTS.md「控制台输出不可作为内容判据」条款：**检测 wsl.exe 输出必须按字节层扫描原始 stderr，不能信任整段单一解码**。本轮所有轮次的原始字节已存盘，重扫结论以此为准。

## 7. 尚不能确定的事项

1. **5 次 journal 超时 vs 2 次 stderr 警告的映射条件**：警告是否只在交互 launch 路径弹出、而 interop/bundle 连接的超时静默——需要更高 N、逐连接打点的实验。
2. WSL `CreateLoginSession` 等待上限的**精确值**（观测 ~5.6s，样本太少）。
3. iter14/15 立即 bundle 的 system bus 不可用发生在 launch 之后 ~12s，与超时先后关系受上述打戳/校时噪声限制，未做 monotonic 精确重排。
4. 是否与 mirrored 网络模式、autoMemoryReclaim=gradual、或 /srv 盘上 VHDX（dev-sdb/sdd 探测 3.6s）有因果——本次只观测未操控变量。

## 8. 安全约束遵守声明

未执行任何 disable/enable/mask/unmask/安装/删除；`wsl --shutdown` 仅在确认 Ubuntu/podman 均 Stopped、无用户 WSL 任务后执行；测试目录独立（`wsl-systemd-repro/`），未覆盖既有文件。

## 9. 产物索引

- `results.csv` — 20 轮 × 14 字段（修正检测版）
- `raw/rounds/iter{01..20}_*_{launch,bundle,recheck,shutdown}.txt`、`warm0{1..5}_*.txt`
- `raw/baseline_*.txt`、`raw/boot_history.txt`、`raw/boot_census.txt`、`raw/boot_skeleton.txt`、`raw/boot_exact.txt`、`raw/rescan_report.txt`、`raw/timeline_iter14.txt`、`raw/timeline_iter17.txt`
- `scripts/` — 全部采集/分析脚本（已过 py_precheck + ruff）
- `final-report.md` — 结论与是否提单的建议
