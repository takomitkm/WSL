# A/B run log — 2026-12-27

## A：S 盘全新 Ubuntu（WslReproS）真冷 VM 复现（原版 3.0.5 引擎）

- 环境：`wsl --install Ubuntu-26.04 --name WslReproS --location S:\wsl-repro-s --no-launch`（用户级新 distro，未触碰原 Ubuntu 的 rootfs）；`/etc/wsl.conf`: systemd=true + 默认用户 `repro`(uid 1000)。
- 方法：每轮 `wsl --shutdown`（用户授权 A，全局停 VM）→ 5s → 计时 `wsl -d WslReproS` → 原始字节编码鲁棒检测（自检过：plain/mixed 阳性 True，干净 False）→ 采 guest 锚点。
- **结果：20/20 全部复现警告**；launch 30.87–53.12s（中位 40.71s），退出码全 0。
- 末轮 boot 时间线（root 读 system journal）：
  ```
  08:04:33.69 kernel Linux version
  08:04:40.98 WSL CreateLoginSession:3017 Timed out waiting for user session for uid=1000
  08:04:52.39 Started systemd-logind.service
  08:05:11.08 login[145] pam_unix(login:session): session opened for user repro(uid=1000)
  08:05:18.38 Started user@1000.service (Startup finished in 7.047s)
  08:05:22.51 systemd[1]: Startup finished in 1min 2.178s
  ```
  与主 Ubuntu 同一条竞态：WSL 10s 预算在 logind 就绪前耗尽、login 子进程存活、user@1000 最终成功。
- 原始日志：`raw/sdistro-cold/c01..c20_*.txt`、`run.log`、`final_boot_timeline.txt`。

## 对照：热 VM 下 `--terminate -d` 无效（早前 20 轮）

`raw/sdistro/`：主 Ubuntu 保持 Running 时只 terminate WslReproS → launch 0.17–0.19s、0/20 警告。原因是 WSL2 各发行版共用 utility VM，VM 热着时新 distro 秒就绪，进不了 10s 竞态窗口——是无效阴性，不是"没问题"。

## B-②：GHA 产物（已就绪）

- `build-patched-initrd` run 52026780767 三路全绿：`wsl-initrd-master-fix` / `-v3.0.5-fix` / `-v3.1.0-fix`。
- 产物验证：CPIO newc 单文件，name=`init`，mode `0100755`，内含 3,523,520 B ELF（与 `wsl-init-*-fix` 的 init 一致）。
- 下载：`artifacts/initrd_*.zip`。
- 说明：WSL 无 per-distro initrd 覆盖（`InitRdPath` 只是 HCS LinuxKernelDirect 结构字段，`HcsVirtualMachineBackend.cpp:276`），initrd 固定来自全局 `C:\Program Files\WSL\tools\initrd.img` → 本机换它必动原 Ubuntu，故未做。

## B-②：校机 QEMU 阻塞（实探）

- QEMU 11.1.2 在（`D:\yzd\MSYS2\ucrt64\bin`），嵌套虚拟化暴露 `VirtualizationFirmwareEnabled=True`。
- 但 `qemu-system-x86_64 -accel whpx` → **`WHPX: No accelerator found`**（Hypervisor Platform 功能未启用；ssh 非提权，无法启用/重启）。
- 校机无 Windows 安装 ISO（仅 `pe-com.iso` 等 PE 碎片），D 盘 140GB 空闲。
- 结论：在校机当前权限/配置下，QEMU 跑带 Hyper-V 的嵌套 Windows 不可行（无 WHPX、无 ISO、非提权）。
