# source-analysis.md — 源码定位（WSL 3.0.5，microsoft/WSL 已开源引擎）

> 2026-12-27。WSL 引擎现已开源：`microsoft/WSL` 仓库 `src/linux/init/` 就是 guest 侧 `/init`。
> 本机 WSL 3.0.5.0 = 仓库 tag `3.0.5`（commit `e7ef9a88db`），下文行号全部核对该 tag。

## 1. 警告的产生点（两处代码，一条链）

### 客户端（发起 shell 的 /init 进程）— `src/linux/init/init.cpp:751-766`

```cpp
if (Config.InitPid.has_value())
{
    wsl::shared::SocketChannel InteropChannel{UtilConnectToInteropServer(Config.InitPid.value()), "InteropClient"};
    ...
    auto result = InteropChannel.Transaction<LX_INIT_CREATE_LOGIN_SESSION>(CreateSession.Span());

    if (!result.Result)
    {
        fprintf(stderr, "wsl: %s\n",
            wsl::shared::Localization::MessageSystemdUserSessionFailed(PasswordEntry->pw_name).c_str());
    }
    ...
}
```

- 字符串来自 `localization/strings/en-US/Resources.resw`：
  `MessageSystemdUserSessionFailed = "Failed to start the systemd user session for '{}'. See journalctl for more details."`
- **拿到 false 后只打警告，照常继续启动 shell；不重试、不取消、也不等正在进行的 login。** 这就是警告与后续成功的错位来源。
- 顺带定案了编码混排的源头：这句警告是 guest `/init` 直接 `fprintf(stderr)` 的 **UTF-8 字节流**，被 wsl.exe 原样透传；而 wsl.exe 自己写的头（localhostForwarding 提示）是 **UTF-16LE**。两种编码拼在同一个 stderr 管道里 → 消费方按单一编码解码必乱码（我们第一轮漏检的根源）。

### 服务端（interop server，长驻 /init）— `src/linux/init/config.cpp:451-470 → 2929-3023`

`LxInitMessageCreateLoginSession` 消息处理器：

```cpp
bool CreateLoginSession(const WslDistributionConfig& Config, const char* Username, uid_t Uid)
{
    static std::mutex LoginSessionsLock;
    static std::map<uid_t, int> LoginSessions;          // ← 进程级 memoization
    ...
    if (LoginSessions.contains(Uid)) { return true; }   // 同一 UID 只真正创建一次（无论成败）

    int LoginLeader;
    forkpty(&LoginLeader, ...);                          // 子进程:
    ...
    _exit(execl("/bin/login", "/bin/login", "-f", Username, nullptr));
    ...
    LoginSessions.emplace(Uid, LoginLeader);             // ← emplace 在轮询之前：失败也占坑

    if (Config.BootInitTimeout > 0)
    {
        auto cmd = std::format("systemctl is-active user@{}.service", Uid);
        try
        {
            return wsl::shared::retry::RetryWithTimeout<bool>(
                [&]() {
                    std::string Output;
                    auto exitCode = UtilExecCommandLine(cmd.c_str(), &Output, {0}, false);
                    if (exitCode == 0) return true;                  // active
                    else if (Output == "failed\n") { LOG_ERROR(...); return false; }
                    THROW_ERRNO(EAGAIN);                             // 其它一律重试
                },
                std::chrono::milliseconds{250},                      // 轮询间隔
                std::chrono::milliseconds{Config.BootInitTimeout});  // 总预算
        }
        catch (...)
        {
            LOG_ERROR("Timed out waiting for user session for uid={}", Uid);   // ← 3.0.5 = 本行(约:3017)
            return false;
        }
    }
    return true;
}
```

- **本机日志的 `CreateLoginSession:3017` 与 tag 3.0.5 的该行逐字吻合**（master 已漂到 3019，差两行注释）。
- 超时预算 = `Config.BootInitTimeout`，默认值在 `WslDistributionConfig.h:74`：**`int BootInitTimeout = 10 * 1000;`（10 秒）**；
  可由 `/etc/wsl.conf` `[boot] initTimeout` 覆盖（`WslDistributionConfig.cpp:80`）。本机 `/etc/wsl.conf` 只有 `systemd=true`，即 10s。

## 2. 源码如何逐条解释实测现象

| 实测 | 源码解释 |
|---|---|
| iter17 超时时刻 ≈ boot 起点 +10.0s（:04.97 → :14.89） | `RetryWithTimeout` 预算 = 默认 `BootInitTimeout=10s`，deadline 从**收到请求**起算（`steady_clock`，retryshared.h:24），不是从 systemd 就绪起算 |
| 超时后 `user@1000` 仍于 :16.25/:21.07 成功 | 轮询超时不杀 `login -f` 子进程；logind 起来后 PAM 链自然完成。警告是**假阴性**（20/20 最终 success 吻合） |
| 早期 boot 轮询报 `systemctl` 连接失败 | bus 未就绪时 `UtilExecCommandLine` 非零 + Output≠"failed\n" → `THROW_ERRNO(EAGAIN)` 继续重试——与 iter14/15 的 `Failed to connect to system scope bus` 窗口一致；且每次 systemctl 的 fork+exec 本身消耗预算，慢盘冷启动下有效轮询次数进一步缩水 |
| 热启动 5/5 无警告 | memoization：首个成功连接已把 UID 记入 `LoginSessions`，后续连接直接 return true |
| iter12/15/20 有超时但本轮 launch 无警告 | `emplace` 在轮询前占坑 → 每个 boot 只有一次真等待；若该次等待落在别的连接（如后续 exec 连接）上，launch 连接可能早已返回。**该映射尚未逐连接打点证实（遗留项）** |
| 历史 landscape 时代单 boot 超时 15–55 次、现在 ≤2 次 | 静态 map 以 UID 为键、**跨连接共享但进程存活期内失败不缓存成功**；早期时代 user@1000 长时间不可达，每次新的连接到来时若上一次 login 子进程已退出而单元仍未 active，就会再走一次完整 10s 超时 |
| WSL 判败前 logind 还没 Started（iter17 早 1.36s） | 等待目标只是 `user@UID` active；但慢 boot 上 sysinit→dbus→logind→user@ 整链 >10s 时，预算先在 logind 就绪之前耗尽——竞态的本质是**固定 10s 预算 vs 可变 systemd 整链延迟**，与 #13186/#42403 的 masked-logind 根因正交 |

## 3. 问题来源判定（源码级）

1. **直接根因**：`config.cpp` 的 `CreateLoginSession` 用**固定 `BootInitTimeout`（默认 10s）**轮询 `user@UID`，deadline 从请求到达起算；在冷启动慢 VM（本实测：logind 在 boot 后 ~11–14s 才就绪）上必然踩线。
2. **误报放大器**：`init.cpp:763` 收到 false 立即向 stderr 打警告，**既不复查正在进行的 login 结果，也不做最终一致性确认**（几秒后单元 100% active）。警告语义应为"启动失败"，实际只表示"10s 内没等到"。
3. **体验/工具坑**：警告以 UTF-8 从 guest 透传、与 wsl.exe 的 UTF-16LE 输出混排（§1 客户端代码），脚本化解析必踩。
4. 不是 Ubuntu/systemd 侧问题：`user@.service.d/10-login-barrier.conf`（After=systemd-user-sessions）与 `systemd-user-sessions.service` 均为 stock 定义，行为正常；logind static/socket-activated 正常。

## 4. 可报告点（供上游 issue 草稿更新）

- **主诉**：`CreateLoginSession` 超时应区分"还没就绪"与"真的失败"——至少在返回 false 前复查一次 `user@UID`（或等待 login 子进程退出码/给 logind 就绪事件挂短延时），并在最终成功时抑制/降级警告；或让预算从 systemd `is-system-running` 达到 running 后起算。
- **次诉**：guest→stderr 的 UTF-8 警告行与 host UTF-16LE 输出混排，建议统一编码或在文档中声明（影响所有 wsl.exe 输出解析脚本）。
- **本机即时缓解（属配置修改，未做）**：`/etc/wsl.conf` `[boot] initTimeout=30000` 可直接压掉该警告；或提高冷启动并行度让 logind 更早就绪。

## 5. 与存量 issue 的查重（源码分析轮附带，2026-12-27）

查了 microsoft/WSL 全部 34 个含此警告串的条目 + `boot.initTimeout` 的 2 个：

- **#13826**（closed 2026-11-20，30+ 重复报告）：维护者 chemwolf6922 结论 = cgroup 回归，**已由 PR #40519 在 3.0.x 修复**——与本形状无关（本机 3.0.5 仍复现，且根因是预算竞态非 cgroup）。
- **#41349**（closed）：HNS/ICS 防火墙死锁 + cgroupv2 同步超时——特定网络栈死锁，非本形状。
- **#41747**（closed）：只覆盖 `Failed to connect to bus` 噪音（正是我们抓到的 EAGAIN 窗口伴生现象），**没碰** `Failed to start the systemd user session` 误报本身。
- **#13186 / #42403 / #42337 / #40593/592/590 / #13848 / #13778 / #40024**：masked logind（AlmaLinux/Oracle）、或特定发行版/用户配置问题——本机 logind 健康，不适用。
- **NixOS-WSL #888**（open，第三方仓库）："Systemd user session startup fails when WSL2 is already running"——描述相近（时序相关），但那是 NixOS 变体的启动器问题，未触及 `CreateLoginSession` 固定预算 vs 慢 systemd 的核心，且无源码级定位。**未见任何条目把根因说成"10s BootInitTimeout 假阴性"**——主诉仍是新报。

（按工作区规则：完整提单前还需把三种类型/跨仓库查重做完并向用户列出范围；凭据与发送均需用户确认，本报告只到草稿为止。）

## 6. 取证方式声明

- 源码取自 `raw.githubusercontent.com` master 与 tag `3.0.5`（`e7ef9a88db`）；本机文件副本存 `.tmp/wslsrc/`（master 43 文件 + config_305.cpp、retryshared.h、Resources.en-US.resw）。
- 全程只读：未执行/导入任何下载的 WSL 代码，未改动系统配置。
- 行号核对：本机日志 `CreateLoginSession:3017` ↔ 3.0.5 `config.cpp:3017`（`LOG_ERROR("Timed out waiting for user session for uid={}", Uid);`）逐字吻合。
