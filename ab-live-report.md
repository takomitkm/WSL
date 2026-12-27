# AB-live-report.md — 本机真机 A/B（原版 initrd vs 补丁 initrd）

日期：2026-12-27

## 做法

- 用户授权「走 1」：临时替换本机全局 `C:\Program Files\WSL\tools\initrd.img` 做真机 A/B，事后还原。
- 备份：原版 initrd sha256 `90fab4eb2984965e29f99a752879b297afd16720cd3849ae9153e9afec3731e8`，备份在 `.tmp/initrd-swap/initrd-ORIGINAL-backup.img`（与源文件 hash 一致）。
- 补丁版：GHA `build-patched-initrd` run 52026780767 产物 `wsl-initrd-v3.0.5-fix`（tag 3.0.5 + PR#2 v2 patch），sha256 `ad741de68d1f8ec8de1eb443ffe4b909a76def25b9f017e87ce660c86fbabc14`。
- 换装：`gsudo` 提权（UAC 确认）→ `Stop-Service wslservice` → `Copy-Item` 覆盖 → `Start-Service wslservice`，脚本 `swap-initrd2.ps1`（含哈希校验 + try/finally 保证服务恢复）。`RESULT=SWAP-IN OK`。
- 还原：同脚本 `-Mode out`，`RESULT=RESTORE OK`，sha256 回到 `90fab4eb…`，wslservice Running。
- 测试对象：S 盘全新 Ubuntu 26.04 `WslReproS`（默认用户 repro uid 1000，systemd=true）——与原 `Ubuntu` 发行版无关，原 Ubuntu 未参与测试。

## 结果

| 配置 | 轮次 | 警告 | launch 时间 |
|---|---|---|---|
| 原版 initrd（stock 3.0.5） | 20 | **20/20 复现** | 30.87–53.12s，中位 40.71s |
| 补丁 initrd（3.0.5+fix v2） | 20 | **0/20** | 23.41–30.79s，中位 26.6s |
| 还原原版 initrd（红绿对照） | 3 | **1/3 复现** | 24.6–31.0s |

补丁版日志佐证（首次 patched boot `68c1e4ff…`，root 读 system journal）：
```
09:24:56.35 kernel Linux version
09:25:01.92 Started systemd-logind.service
09:25:08.52 login[208] pam_unix(login:session): session opened for user repro
09:25:08.60 Starting user@1000.service
09:25:09.95 Started user@1000.service
→ 无 "CreateLoginSession:3017: Timed out waiting for user session" 行
```
原版同场景的对照（A 批末轮 boot）：
```
08:04:33.69 kernel Linux version
08:04:40.98 WSL (2 - Interop) ERROR: CreateLoginSession:3017: Timed out waiting for user session for uid=1000   ← 有
08:04:52.39 Started systemd-logind.service
08:05:11.08 login[145] pam_unix(login:session): session opened for user repro
08:05:18.38 Started user@1000.service
```

**结论：原版 20/20 报警、补丁版 0/20 不报警（且 journal 不再有超时）、还原后警告回来 —— 补丁的真实活体 A/B 通过。**

## 原始日志

- 原版 20 轮：`raw/sdistro-cold/c01..c20_*.txt` + `run.log` + `final_boot_timeline.txt`
- 补丁版 20 轮：`raw/sdistro-fixed/c01..c20_*.txt` + `run.log`
- 还原对照 3 轮：`raw/sdistro-restored/c01..c03_*.txt` + `run.log`
- 换装脚本与哈希：`.tmp/initrd-swap/`（swap-initrd2.ps1、hashes.txt、两个 img）

## 遗留

- 本机 `C:\Program Files\WSL\tools\initrd.img` 已是原版（已校验）。`%USERPROFILE%\.wslconfig` 未改动。
- 原 `Ubuntu` 发行版在整个 A/B 期间未启动，仅测试用 `WslReproS`。
- 校机 QEMU 路线（B-②）已被 WHPX 缺失/无 Windows ISO/非提权阻塞，未完成。
