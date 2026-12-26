# build-and-test-report.md — GHA 构建 + 校机 QEMU 可行性 + 原版/修复版 A/B 结论

日期：2026-12-27

## 0. 一句话结论

- **原版有没有问题**：有。已在真实 WSL 3.0.5 引擎上实测 20 次冷启动，2 次弹警告、5 次 journal 超时（user@1000 100% 最终成功）。
- **3.0.5 与 3.1.0**：`src/linux/init/config.cpp` 在这两 tag 之间**逐字节相同**（`cmp` 验证，85264 bytes；`CreateLoginSession` 超时行均为 3017），所以是同一个 bug、同一份补丁。两版修复版 `init` 二进制 GHA 编出后 SHA256 也逐字节相同（`8528de5afc7e7ab2`）。
- **GHA 构建**：三路矩阵全绿，`master+fix` / `3.0.5+fix` / `3.1.0+fix` 均产出真 ELF `init` 二进制（[run 52016428018](https://github.com/takomitkm/WSL/actions/runs/52016428018)）。
- **校机 QEMU 测试：无法执行——目标路径在 QEMU 下不可达。** 详见 §2。改用「编译真实函数体 + 实测时间线重放」做 A/B，结果见 §3。
- **补丁 v2 已推 [takomitkm/WSL#2](https://github.com/takomitkm/WSL/pull/2)**（fork 内 PR，1 文件 +34/−1）。此前 v1 有编译隐患且救不回实测案例，已由 v2 取代。

---

## 1. 3.0.5 vs 3.1.0 源码核对

| 项 | 3.0.5 (`e7ef9a88db`) | 3.1.0 (`abb47e97b4`) |
|---|---|---|
| `config.cpp` 字节数 | 85264 | 85264 |
| `cmp` 结果 | **逐字节相同** | **逐字节相同** |
| `CreateLoginSession` 默认超时 | `BootInitTimeout = 10*1000` (10s) | 同 |
| 超时日志行 | `:3017 LOG_ERROR("Timed out waiting for user session...")` | 同 |
| 修复版 `init` ELF SHA256 | `8528de5afc7e7ab2` | `8528de5afc7e7ab2` |

`master` 与 3.0.5 的唯一 `config.cpp` 差异在 2564 行 virtiofs 挂载判断，与 `CreateLoginSession` 无关。因此 3.0.5+fix 与 3.1.0+fix 分支指向**同一棵 patch 树**（`c48f46a1a6497bb212ec7a4e7931db6ec0a13293`）。

---

## 2. 为什么校机 QEMU 测不了这条警告（源码级证据）

这条警告**不是 guest 内部自发事件**，而是依赖 Windows 主机通过私有协议驱动的一整条链：

```
wsl.exe (Windows) -> wslservice.exe (Windows) --vsock(CID2, port LX_INIT_UTILITY_VM_INIT_PORT)--> mini_init (guest PID1)
   -> per-session /init (通过 WSL_INTEROP / WSLPID 环境变量与 min_init 通信)
   -> /init:756 发送 LxInitMessageCreateLoginSession
   -> mini_init 的 interop server 调用 config.cpp::CreateLoginSession()
   -> 返回 false -> /init:765 fprintf(stderr, "wsl: Failed to start the systemd user session...")
```

关键源码锚点：

- `src/linux/init/main.cpp:4078`：`if (getpid() != 1 || !getenv(WSL_ROOT_INIT_ENV)) return WslEntryPoint(...)` — 进入 boot 角色需 `WSL_ROOT_INIT=1`（内核命令行，Hyper-V 启动路径设置）。
- `main.cpp:4223, 2706, 3096`：`UtilConnectVsock(LX_INIT_UTILITY_VM_INIT_PORT, ...)` — 启动期必须连到 Windows 侧的 vsock 服务端。
- `main.cpp:1852`：`dprintf(g_LogFd, "<3>WSL (%d) ERROR: ...")` — 实测日志里 `WSL (2 - Interop) ERROR: CreateLoginSession:3017` 正由此输出（`g_LogFd` 是连往 Windows 的 socket 日志通道）。
- `init.cpp:753-766`：session-leader 的 `/init` 仅当 `Config.InitPid.has_value()`（由 mini_init 经 `LX_WSL2_DISTRO_INIT_PID` 传递）时才进入这条路径。

**QEMU 没有 Hyper-V vmbus / CID-2 `wslservice` 对端**，所以 `mini_init` 无法完成 `CreateInstance` 握手，per-session `/init` 不会收到 `LxInitMessageCreateLoginSession`，这条警告在纯 QEMU 下不可能产生。微软自己的测试也不用 QEMU：`test/README.md` = TAEF 在已部署 WSL 的 Windows 主机上跑；`.pipelines/test-job.yml` = 内部 cloudtest Hyper-V 机池。

校机还查到：是 Hyper-V 虚拟机（`systeminfo` 显示 `Hyper-V UEFI Release v4.1`），未安装 `qemu-system-x86_64`；即使装了，在没有 Windows wslservice 的情况下也触发不了这条路径。

因此**没有伪造 QEMU 的"有/无问题"结果**。改为用编译真实函数体 + 实测时间线重放完成等价的决策逻辑 A/B（§3），并由 GHA 完成真实工具链编译验证（§4）。

---

## 3. 原版 vs 修复版：编译真实逻辑的离线 A/B

`harness/harness.cpp`：把 `CreateLoginSession` 的**真实判定逻辑**按三版（ORIGINAL / v1 / v2）原样编译（`g++ -std=c++20 -Wall -Wextra`，0 warning），把 `forkpty`、`UtilExecCommandLine`、`signal`、`waitpid` 用虚拟时钟 stub 掉；时钟由 20 次冷启动实测 journal 锚点驱动，模拟 250ms 轮询 + 10s 预算。运行 `ALL EXPECTATIONS PASSED (failures=0)`，24/24：

| Case（真实 boot 锚点） | ORIGINAL（3.0.5=3.1.0） | v1（单次 re-check） | v2（grace + fail-fast） |
|---|---|---|---|
| iter01（正常快启动） | ok | ok | **ok** |
| iter12（act +5.7s） | ok | ok | **ok** |
| iter14（act +31.5s，真实弹警告） | **WARN (+10.2s)** | WARN | **ok（等 31.8s）** |
| iter15（act +33.6s） | **WARN** | WARN | **ok（等 33.7s）** |
| iter17（act +16.1s，真实弹警告） | **WARN (+10.2s)** | WARN | **ok（等 12.2s）** |
| iter20（act +28.2s） | **WARN** | WARN | **ok（等 22.8s）** |
| 真失败 A（masked logind：login 以 1 退出） | WARN | WARN | **WARN（~0.2s fail-fast）** |
| 真失败 B（user@ 永久 activating） | WARN | WARN | **WARN（+70s）** |

**关键结论：**
1. ORIGINAL 精确复现了实测的 20/20 行为（iter14/17 弹警告，iter01/12 不弹）。
2. **v1 被否决**：在 +10s 截止瞬间 `user@1000` 尚在 `activating`（iter17 差 6.2s、iter20 差 22.4s），单次 re-check 救不回；且 v1 用了 `waitpid`/`WIFEXITED` 却漏 `#include <sys/wait.h>`（真实编译错误）。
3. **v2 通过**：所有实测慢启动不弹警告，同时真失败（logind masked、login 退出非零 / 单元卡死）仍会报警。

注：iter12/15/20 的 journal 超时发生在 bundle/exec 连接上，故 wsl.exe stderr 没出现警告；上表给出的是代码层面对该次连接的判定。

---

## 4. GHA 构建验证

workflow：`.github/workflows/build-wsl-init-matrix.yml`（本工作区 `precheck_workflows.py` 预检 PASS，0 warning），矩阵三路：

| 分支 / 变体 | 结果 | 产物 |
|---|---|---|
| `fix/login-session-timeout-false-negative`（master + v2） | ✅ success | `wsl-init-master-fix`，`init` 3,523,664 B，ELF |
| `fix-3.0.5/login-session-timeout`（3.0.5 + v2） | ✅ success | `wsl-init-v3.0.5-fix`，`init` 3,523,520 B，ELF |
| `fix-3.1.0/login-session-timeout`（3.1.0 + v2） | ✅ success | `wsl-init-v3.1.0-fix`，`init` 3,523,520 B，ELF |

Run: https://github.com/takomitkm/WSL/actions/runs/52016428018
日志确认 `config.cpp.o` 由 Microsoft WSL LinuxSDK 1.23.0 + VS clang++ 真实编译，无 `config.cpp` 编译错误。产物已下载留存在 `wsl-systemd-repro/artifacts/*.zip`（3 个压缩包，每个含 `init` 与 `init.debug`）。

期间修过两处 workflow 自身问题（`$vs where` 漏换行 → pwsh ParserError；`-DPACKAGE_VERSION=3.0.5.0` 未加引号被 pwsh 按点拆开 → `got '3'`），均按"预检 → 推 → 重跑"闭环，最终全绿。fork 默认分支已恢复为 `master`。

---

## 5. PR 与 Issue 状态

- [takomitkm/WSL#2](https://github.com/takomitkm/WSL/pull/2)：OPEN，fork 内 PR，v2 补丁 + 源码级根因说明 + 离线 A/B 表。
- [issue-draft.md](issue-draft.md)：源码级上游 Issue 草稿，**未发送**（需用户确认凭据与对外发布；发送前按规则再查重一次）。
- 分支：`fix/login-session-timeout-false-negative`、`fix-3.0.5/login-session-timeout`、`fix-3.1.0/login-session-timeout`、`ci/build-init-matrix`。

## 6. 还差什么（如实说明）

- **没有在真实打补丁的 WSL 引擎上跑冷启动验证**：本机 WSL 3.0.5 是预装发行版，按安全约束不能给本机/校机装替换引擎。要验证补丁的最终效果，需在允许安装测试版 WSL 的 Windows 主机上装 `wsl-init-*-fix` 对应的完整 MSIX 包（或由微软内部 cloudtest 机池跑），再重复 20 次冷启动。
- **没有 QEMU 运行结果**：目标代码路径在纯 QEMU 下不可达（§2），这不是没试，而是架构上不可行。
