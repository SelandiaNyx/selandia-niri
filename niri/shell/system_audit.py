#!/usr/bin/env python3
"""Live 7-Layer Arch Linux & Niri Underlying System Configuration Auditor.

Strictly read-only (never requires sudo or mutates system files). Probes the
real running kernel, hardware, systemd timers/services, Niri KDL layout, GPU
driver guards, ZRAM/EarlyOOM tuning, Btrfs/Snapper/Restic backup posture, and
package hygiene to return a structured health report and score (0-100).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from i18n import tr

BASE = Path(__file__).resolve().parent.parent


def _read_text(path: str | Path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def _unit_active(unit: str, *, user: bool = False) -> bool:
    if not shutil.which("systemctl"):
        return False
    cmd = ["systemctl", "--user", "is-active", unit] if user else ["systemctl", "is-active", unit]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
        return r.stdout.strip() == "active"
    except (OSError, subprocess.SubprocessError):
        return False


def _unit_enabled(unit: str, *, user: bool = False) -> bool:
    if not shutil.which("systemctl"):
        return False
    cmd = ["systemctl", "--user", "is-enabled", unit] if user else ["systemctl", "is-enabled", unit]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
        return r.stdout.strip() in ("enabled", "static", "enabled-runtime")
    except (OSError, subprocess.SubprocessError):
        return False


def _check(layer: str, title: str, status: str, detail: str, fix_hint: str = "") -> dict:
    return {
        "layer": layer,
        "title": title,
        "status": status,  # "ok" | "warn" | "err"
        "detail": detail,
        "fix_hint": fix_hint,
    }


def run_audit(*, base: Path | None = None) -> dict:
    """Run all 7 underlying configuration checks and compute overall health score."""
    root = BASE if base is None else Path(base)
    checks: list[dict] = []

    # ------------------------------------------------------------------
    # Layer 1: Niri Compositor & Modular KDL Integrity
    # ------------------------------------------------------------------
    l1 = tr("1. Niri & KDL", "1. Niri 与模块化配置")
    cfg = root / "config.kdl"
    if shutil.which("niri") and cfg.is_file():
        res = subprocess.run(["niri", "validate", "-c", str(cfg)], capture_output=True, text=True, timeout=8)
        if res.returncode == 0:
            checks.append(_check(l1, tr("Niri KDL validation", "Niri 配置语法校验"), "ok",
                                 tr("config.kdl & all conf/*.kdl modules valid", "config.kdl 及所有子模块校验通过")))
        else:
            checks.append(_check(l1, tr("Niri KDL validation", "Niri 配置语法校验"), "err",
                                 (res.stderr or res.stdout).strip()[-180:],
                                 tr("Use Load Default Config to restore valid KDL", "可点击「恢复默认配置」安全修复")))
    else:
        checks.append(_check(l1, tr("Niri KDL validation", "Niri 配置语法校验"), "warn",
                             tr("niri binary or config.kdl not found", "未找到 niri 或 config.kdl")))

    expected_modules = [
        "conf/00-environment.kdl", "conf/01-startup.kdl", "conf/layout.kdl",
        "conf/animations.kdl", "conf/layer-rules.kdl", "conf/workspaces.kdl",
        "conf/windows.kdl", "conf/window-rules-games.kdl", "conf/binds/apps.kdl",
    ]
    missing_mods = [m for m in expected_modules if not (root / m).is_file()]
    if not missing_mods:
        checks.append(_check(l1, tr("Modular KDL layout", "KDL 多文件拆分结构"), "ok",
                             tr(f"All {len(expected_modules)} focused KDL modules present", f"全部 {len(expected_modules)} 份独立 KDL 模块完整")))
    else:
        checks.append(_check(l1, tr("Modular KDL layout", "KDL 多文件拆分结构"), "warn",
                             tr("Missing: ", "缺失模块：") + ", ".join(missing_mods)))

    local_kdl = _read_text(root / "conf/local.kdl")
    if "SELANDIA-RENDER-GUARD" in local_kdl:
        checks.append(_check(l1, tr("GPU render-device guard", "独立显卡渲染守护块"), "ok",
                             tr("SELANDIA-RENDER-GUARD active in conf/local.kdl", "conf/local.kdl 显卡渲染保护区块完整")))
    else:
        checks.append(_check(l1, tr("GPU render-device guard", "独立显卡渲染守护块"), "warn",
                             tr("No render-guard marker in conf/local.kdl", "conf/local.kdl 中未检测到显卡保护区块")))

    # ------------------------------------------------------------------
    # Layer 2: GPU Driver, PCIe Runtime PM & Display Stack
    # ------------------------------------------------------------------
    l2 = tr("2. GPU & Display", "2. 显卡与显示管线")
    import performance_backend
    gpu = performance_backend._probe_gpu_telemetry()
    if gpu.get("gpu_driver"):
        g_detail = f"{gpu['gpu_card']} ({gpu['gpu_driver']})"
        if gpu.get("gpu_temp_c") is not None:
            g_detail += f" · Pkg {gpu['gpu_temp_c']:.0f}°C"
        if gpu.get("gpu_power_cap_w"):
            g_detail += f" · PL {gpu['gpu_power_cap_w']:.0f}W"
        checks.append(_check(l2, tr("Discrete GPU telemetry", "独立显卡驱动与传感器"), "ok", g_detail))
        if gpu["gpu_driver"] == "xe":
            modprobe_txt = "\n".join(
                _read_text(p) for p in sorted(Path("/etc/modprobe.d").glob("*.conf"))
            ) if Path("/etc/modprobe.d").is_dir() else ""
            udev_pm = Path("/etc/udev/rules.d/99-intel-arc-no-runtime-pm.rules").is_file()
            if "enable_psr=0" in modprobe_txt and udev_pm:
                checks.append(_check(l2, tr("Intel Arc xe stability guards", "Arc/xe 显卡稳定性防护"), "ok",
                                     tr("enable_psr=0 & PCIe D0 udev rule active", "已配置 enable_psr=0 与 PCIe 常供电防休眠规则")))
            else:
                checks.append(_check(l2, tr("Intel Arc xe stability guards", "Arc/xe 显卡稳定性防护"), "warn",
                                     tr("Missing xe PSR or PCIe runtime-PM guard", "缺少部分 Arc 显卡稳定性防护规则")))
    else:
        checks.append(_check(l2, tr("Discrete GPU telemetry", "独立显卡驱动与传感器"), "warn",
                             tr("No discrete DRM GPU detected", "未探测到独立 DRM 显卡")))

    ddc_ok = bool(shutil.which("ddcutil"))
    checks.append(_check(
        l2, tr("External monitor DDC/CI", "显示器 DDC/CI 硬件控制"),
        "ok" if ddc_ok else "warn",
        tr("ddcutil ready for hardware brightness & contrast", "ddcutil 已就绪，支持硬件亮度与对比度")
        if ddc_ok else tr("ddcutil not installed", "未安装 ddcutil"),
    ))

    # ------------------------------------------------------------------
    # Layer 3: CPU, Performance Engine & Schedulers
    # ------------------------------------------------------------------
    l3 = tr("3. CPU & Performance", "3. 处理器与性能调度")
    perf_st = performance_backend.read_state(detailed=True)
    ppd_ok = bool(perf_st.get("ppd_available"))
    checks.append(_check(
        l3, tr("Dynamic power-profiles-daemon", "底层电源档案引擎"),
        "ok" if ppd_ok else "warn",
        f"{perf_st['governor']} / EPP {perf_st['epp']} · " + (tr("Auto Dynamic ON", "智能动切开启") if perf_st["auto_dynamic"] else tr("Manual", "手动模式")),
        "" if ppd_ok else tr("Install & enable power-profiles-daemon", "安装并启用 power-profiles-daemon"),
    ))

    gm_ini = _read_text(Path.home() / ".config/gamemode.ini")
    if perf_st.get("gamemode_installed") and "perf-restore-auto" in gm_ini:
        checks.append(_check(l3, tr("GameMode dynamic hook", "GameMode 双向动态联动"), "ok",
                             tr("gamemode.ini synced with Selandia dynamic restore hook", "gamemode.ini 已同步动态切档与退出回落钩子")))
    elif perf_st.get("gamemode_installed"):
        checks.append(_check(l3, tr("GameMode dynamic hook", "GameMode 双向动态联动"), "warn",
                             tr("gamemode installed but custom hook not synced", "GameMode 已安装但未同步动态回落钩子")))
    else:
        checks.append(_check(l3, tr("GameMode dynamic hook", "GameMode 双向动态联动"), "warn",
                             tr("gamemode not installed", "未安装 gamemode")))

    scx_avail = bool(perf_st.get("scx_available"))
    scx_installed = bool(shutil.which("scx_lavd") or shutil.which("scx_bpfland"))
    if scx_avail and scx_installed:
        checks.append(_check(l3, tr("Linux sched_ext BPF scheduler", "内核 sched_ext 低延迟调度"), "ok",
                             f"state={perf_st.get('scx_state')} · scx-scheds installed"))
    elif scx_avail:
        checks.append(_check(l3, tr("Linux sched_ext BPF scheduler", "内核 sched_ext 低延迟调度"), "warn",
                             tr("Kernel supports sched_ext; scx-scheds optional pack not installed yet",
                                "当前内核已原生支持 sched_ext，推荐安装 scx-scheds 进一步降低游戏延迟"),
                             tr("Install Optional Desktop Utilities Pack in Packages", "可在「软件套件」安装常用功能扩展包")))

    # ------------------------------------------------------------------
    # Layer 4: Memory, ZRAM & OOM Protection
    # ------------------------------------------------------------------
    l4 = tr("4. Memory & ZRAM", "4. 内存与防卡死机制")
    zram_ok = bool(perf_st.get("zram_active"))
    swap_val = perf_st.get("swappiness")
    zram_detail = (
        f"zram0 active · vm.swappiness={swap_val}"
        if zram_ok else f"zram0 inactive · vm.swappiness={swap_val}"
    )
    checks.append(_check(
        l4, tr("ZRAM & vm.swappiness tuning", "ZRAM 压缩内存与交换倾向"),
        "ok" if (zram_ok and (swap_val or 0) >= 100) else "warn",
        zram_detail,
        "" if zram_ok else tr("Configure zram-generator for fast compressed swap", "建议启用 zram-generator 压缩交换内存"),
    ))
    earlyoom_ok = bool(perf_st.get("earlyoom_active"))
    checks.append(_check(
        l4, tr("EarlyOOM freeze guard", "EarlyOOM 内存防冻守护"),
        "ok" if earlyoom_ok else "warn",
        tr("earlyoom.service active", "earlyoom.service 运行正常") if earlyoom_ok else tr("earlyoom.service stopped", "earlyoom.service 未运行"),
    ))

    # ------------------------------------------------------------------
    # Layer 5: Storage, Btrfs & I/O Scheduler
    # ------------------------------------------------------------------
    l5 = tr("5. Storage & Btrfs", "5. 存储与文件系统")
    nvme_sched = perf_st.get("nvme_scheduler", "none")
    checks.append(_check(
        l5, tr("NVMe I/O scheduler", "NVMe 队列调度策略"),
        "ok" if nvme_sched in ("none", "kyber") else "warn",
        f"nvme -> [{nvme_sched}]",
    ))
    fstrim_ok = _unit_enabled("fstrim.timer")
    checks.append(_check(
        l5, tr("Periodic SSD TRIM", "固态硬盘定时 TRIM"),
        "ok" if fstrim_ok else "warn",
        tr("fstrim.timer enabled", "fstrim.timer 已开启") if fstrim_ok else tr("fstrim.timer disabled", "fstrim.timer 未启用"),
    ))
    try:
        st_fs = os.statvfs("/")
        free_pct = round(100.0 * st_fs.f_bavail / max(1, st_fs.f_blocks), 1)
        checks.append(_check(
            l5, tr("Root filesystem free space", "根分区剩余可用空间"),
            "ok" if free_pct >= 15.0 else ("warn" if free_pct >= 8.0 else "err"),
            f"{free_pct}% free",
        ))
    except OSError:
        pass

    # ------------------------------------------------------------------
    # Layer 6: Snapshots, Backup, Security & Multi-Kernel
    # ------------------------------------------------------------------
    l6 = tr("6. Backup, Boot & Security", "6. 快照备份、多内核与安全")
    snapper_ok = _unit_enabled("snapper-timeline.timer") or Path("/etc/snapper/configs/root").is_file()
    checks.append(_check(
        l6, tr("Btrfs Snapper snapshots", "Btrfs/Snapper 系统快照"),
        "ok" if snapper_ok else "warn",
        tr("Snapper root config / timeline ready", "Snapper 系统快照已配置就绪") if snapper_ok else tr("Snapper not configured", "未检测到 Snapper 快照配置"),
    ))
    ufw_ok = _unit_active("ufw.service")
    checks.append(_check(
        l6, tr("UFW Firewall protection", "UFW 系统防火墙"),
        "ok" if ufw_ok else "warn",
        tr("ufw.service active", "ufw.service 已启用保护") if ufw_ok else tr("ufw.service inactive", "防火墙未启用"),
    ))
    boot = Path("/boot")
    kernels = sorted(p.name for p in boot.glob("vmlinuz-*")) if boot.is_dir() else []
    if not kernels and Path("/usr/lib/modules").is_dir():
        kernels = sorted(p.name for p in Path("/usr/lib/modules").iterdir() if p.is_dir())
    has_fallback = any("lts" in k.lower() for k in kernels)
    checks.append(_check(
        l6, tr("Fallback LTS kernel", "双内核容灾（LTS 备用内核）"),
        "ok" if (len(kernels) >= 2 and has_fallback) else "warn",
        f"{platform.release()} · installed: {', '.join(kernels) or 'none'}",
    ))

    # ------------------------------------------------------------------
    # Layer 7: Desktop Services, Audio & Package Hygiene
    # ------------------------------------------------------------------
    l7 = tr("7. Session & Package Hygiene", "7. 桌面服务与软件整洁度")
    core_svcs = ("waybar", "notifications", "polkit", "clipboard-text")
    down_svcs = [s for s in core_svcs if not _unit_active(f"selandia-niri@{s}.service", user=True)]
    if not down_svcs:
        checks.append(_check(l7, tr("Selandia native desktop daemons", "Selandia 原生会话守护"), "ok",
                             tr("All core daemons active (bar, notifications, polkit, clipboard)",
                                "状态栏、通知、Polkit 鉴权与剪贴板守护全部正常")))
    else:
        checks.append(_check(l7, tr("Selandia native desktop daemons", "Selandia 原生会话守护"), "warn",
                             tr("Not active: ", "未运行服务：") + ", ".join(down_svcs)))

    import software_deps
    dups = software_deps.find_category_duplicates()
    submenu_count = len(software_deps.SUBMENU_DEPS)
    checks.append(_check(
        l7, tr("Control Center recommendation deduplication", "控制中心推荐软件功能去重"),
        "ok" if not dups else "err",
        tr(f"No functional duplicates across all {submenu_count} submenus",
           f"全部 {submenu_count} 个子菜单推荐软件无功能重复")
        if not dups else str(dups),
    ))

    redundant = software_deps.detect_redundant_packages()
    if not redundant:
        checks.append(_check(l7, tr("Redundant legacy packages", "可替代旧软件清理度"), "ok",
                             tr("Zero redundant packages installed", "已完全清理所有可被原生替代的旧软件包")))
    else:
        names = ", ".join(r["package"] for r in redundant)
        checks.append(_check(
            l7, tr("Redundant legacy packages", "可替代旧软件清理度"), "warn",
            tr(f"{len(redundant)} legacy packages superseded by Niri/Control Center: {names}",
               f"检测到 {len(redundant)} 项已被原生替代的旧软件包：{names}"),
            tr("Run ./tools/system_optimize.sh --cleanup or use Packages -> Pacman cleanup",
               "可在「软件套件」一键卸载或运行项目根目录的清理脚本"),
        ))

    ok_n = sum(1 for c in checks if c["status"] == "ok")
    warn_n = sum(1 for c in checks if c["status"] == "warn")
    err_n = sum(1 for c in checks if c["status"] == "err")
    total = max(1, len(checks))
    score = max(0, min(100, round(100 * (ok_n + 0.55 * warn_n) / total)))
    grade = "S+" if score >= 95 else ("A" if score >= 85 else ("B" if score >= 70 else "C"))

    return {
        "score": score,
        "grade": grade,
        "counts": {"ok": ok_n, "warn": warn_n, "err": err_n, "total": len(checks)},
        "host": platform.node(),
        "kernel": platform.release(),
        "checks": checks,
    }


def format_report(audit: dict) -> str:
    """Format audit dictionary as a concise, copy-ready plain-text report."""
    lines = [
        tr("Selandia System Audit — ", "Selandia 系统体检 — ") + f"{audit['host']} ({audit['kernel']})",
        f"{tr('Health Score', '体检评分')}: {audit['score']}/100 ({audit['grade']}) "
        f"[OK: {audit['counts']['ok']} | Warn: {audit['counts']['warn']} | Error: {audit['counts']['err']}]",
        "-" * 72,
    ]
    for item in audit["checks"]:
        mark = {"ok": "[OK]  ", "warn": "[WARN]", "err": "[ERR] "}.get(item["status"], "[INFO]")
        lines.append(f"{mark} [{item['layer']}] {item['title']}: {item['detail']}")
        if item.get("fix_hint"):
            lines.append(f"       -> {item['fix_hint']}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    audit = run_audit()
    if "--json" in args:
        print(json.dumps(audit, ensure_ascii=False, indent=2))
    else:
        print(format_report(audit), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
