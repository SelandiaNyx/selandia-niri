"""Performance & hardware tuning page: power profiles, CPU/sched_ext, GPU sensors, ZRAM, and EarlyOOM.

Live controls and telemetry for CPU frequency/EPP, GPU DRM/hwmon sensors, ZRAM,
EarlyOOM, sched_ext, Intel Arc xe driver guards, and structured config editors
routing edits through DiffSheet -> config_files_backend.save_config().
"""
from __future__ import annotations

from pathlib import Path

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

import config_files_backend as cfg_backend
import config_structured
from control_widgets import card_grid, data_row, grid_add, pack, setting_row, status_badge, style, wrap_label
from i18n import tr
import live_probe
from omni_ui import (
    DependencyStrip,
    PerformanceQuickStrip,
    SubtabBar,
    bento_card,
    omni_action_grid,
    omni_combo,
    omni_slider,
    omni_switch,
    run_terminal_command,
)
import panel_configs
import performance_backend as perf_backend
import polkit_helper
import system_tweaks_backend as tweaks


def _read_live_zram_algorithm(st: dict, *, comp_path: Path | None = None) -> str:
    """Resolve active ZRAM compression algorithm from state dict or sysfs ``comp_algorithm``."""
    algo = str(st.get("zram_algorithm") or "").strip()
    if algo:
        return algo
    target = Path(comp_path) if comp_path is not None else Path("/sys/block/zram0/comp_algorithm")
    try:
        raw = target.read_text(encoding="utf-8").strip()
        for tok in raw.split():
            if tok.startswith("[") and tok.endswith("]"):
                return tok[1:-1]
        if raw:
            return raw.split()[0]
    except OSError:
        pass
    return ""


class PerformancePage(Gtk.Box):
    SUBTABS = (
        ("profiles", "Power Profiles", "性能档位与切换"),
        ("cpu", "CPU & sched_ext", "CPU 与调度器"),
        ("gpu", "GPU & Thermal", "显卡与散热"),
        ("memory", "Memory & Kernel", "ZRAM 与内存保护"),
    )

    def __init__(self, panel):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.panel = panel
        wide = getattr(panel, "panel_width", 1200) >= 1020
        self._zram_orig_text = ""
        self._zram_extra: dict = {}
        self._earlyoom_orig_text = ""
        self._earlyoom_avoid: list[str] = []
        self._earlyoom_prefer: list[str] = []
        self._earlyoom_extra_args: list[str] = []
        self._earlyoom_avoid_anchored = True
        self._earlyoom_prefer_anchored = True

        self.perf_strip = pack(self, PerformanceQuickStrip(panel))

        self.subtabs = SubtabBar(self.SUBTABS, self._on_subtab)
        pack(self, self.subtabs)

        self.stack = Gtk.Stack()
        self.stack.set_hhomogeneous(False)
        self.stack.set_vhomogeneous(False)
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(120)

        self.stack.add_named(self._build_profiles(wide), "profiles")
        self.stack.add_named(self._build_cpu(wide), "cpu")
        self.stack.add_named(self._build_gpu(wide), "gpu")
        self.stack.add_named(self._build_memory(wide), "memory")
        pack(self, self.stack, True)

    def _build_profiles(self, wide: bool) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        grid = pack(page, card_grid(wide, 12))

        hw_card = bento_card(tr("POWER & SUBSYSTEM STATUS", "当前性能与子系统状态"),
                             tr("Live state of power-profiles-daemon, GameMode, VRR, PipeWire quantum, and SwayNC DND",
                                "读取 power-profiles-daemon、GameMode、VRR、PipeWire 缓冲与 SwayNC 勿扰状态"),
                             icon_name="speedometer-symbolic", live=True, panel=self.panel)
        self.hw_rows = pack(hw_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        ref_btn = style(Gtk.Button(label=tr("Refresh status", "刷新状态")), "small-button")
        ref_btn.connect("clicked", lambda _: self.refresh())
        pack(hw_card, ref_btn)
        grid_add(grid, hw_card)

        auto_card = bento_card(tr("AUTOMATIC GAME MODE SWITCHING", "游戏与日常模式自动切换"),
                               tr("Switches to Gaming mode when a game window is focused and restores your baseline mode on exit",
                                  "检测到游戏窗口时自动切换高性能档位，退出后恢复原档位"),
                               icon_name="preferences-system-time-symbolic", live=True,
                               panel=self.panel, config_id="niri.games", page_key="performance")
        pack(auto_card, omni_switch(
            self.panel, "perf.auto_dynamic",
            tr("Auto-switch on game window focus", "检测到游戏窗口时自动切换模式"),
            tr("Monitors Niri focused windows and GameMode with 2s enter / 4s exit hysteresis",
               "监听 Niri 焦点窗口与 GameMode 状态（2 秒进入 / 4 秒退回防抖）"),
            on_change=lambda _v: self.refresh(),
        )[0])
        pack(auto_card, omni_combo(self.panel, "perf.work_mode", tr("Baseline mode after exiting games", "退出游戏后恢复的基础档位"), [
            ("eco", tr("Power Saver", "节能模式")),
            ("balanced", tr("Balanced (Recommended)", "平衡模式（推荐）")),
            ("performance", tr("Performance", "高性能")),
        ], on_change=lambda _v: self.refresh())[0])
        pack(auto_card, omni_switch(
            self.panel, "perf.gaming_vrr",
            tr("Enable on-demand VRR in Gaming mode", "游戏模式启用 Niri 按需 VRR"),
            tr("Matches rule #1 in conf/window-rules-games.kdl and toggles output VRR on demand",
               "同步 conf/window-rules-games.kdl 首条规则并按需启用显示器 VRR"),
        )[0])
        pack(auto_card, omni_switch(
            self.panel, "perf.gaming_low_latency_audio",
            tr("Low-latency PipeWire quantum in Gaming / Performance", "游戏与高性能模式启用低延迟音频缓冲"),
            tr("Sets PipeWire quantum to 256 (Gaming) or 512 (Performance) and restores your baseline on exit",
               "游戏模式设为 256 帧、高性能模式设为 512 帧，退出后恢复原基线配置"),
        )[0])
        pack(auto_card, omni_switch(
            self.panel, "perf.gaming_auto_dnd",
            tr("Enable Do Not Disturb in Gaming mode", "游戏模式自动开启通知勿扰"),
            tr("Restores your previous SwayNC DND state when exiting a game",
               "退出游戏后自动还原先前的 SwayNC 勿扰状态"),
        )[0])
        pack(auto_card, omni_switch(
            self.panel, "perf.gaming_pause_wallpaper",
            tr("Pause video wallpaper in Gaming or Power Saver mode", "游戏或节能模式下暂停动态视频壁纸"),
            tr("Foreground games automatically mute wallpaper audio without pausing playback",
               "前台运行游戏时已默认自动静音壁纸，仅在勾选此项时才暂停壁纸画面"),
        )[0])
        grid_add(grid, auto_card)
        return page

    def _build_cpu(self, wide: bool) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        grid = pack(page, card_grid(wide, 12))

        cpu_card = bento_card(tr("CPU FREQUENCY & POWER (INTEL_PSTATE / HWP)", "处理器频率与能效（HWP）"),
                              tr("Reads sysfs clock, package temperature, governor, and EPP managed by power-profiles-daemon",
                                 "从 sysfs 读取实时频率、封装温度、调频器及 power-profiles-daemon 管理的 EPP 策略"),
                              icon_name="cpu-symbolic", live=True, panel=self.panel)
        self.cpu_rows = pack(cpu_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        grid_add(grid, cpu_card)

        sched_card = bento_card(tr("SCHED_EXT (BPF) KERNEL SCHEDULER", "内核 sched_ext 调度器"),
                                tr("Writes SCX_SCHEDULER in /etc/default/scx and restarts scx.service",
                                   "写入 /etc/default/scx 中的 SCX_SCHEDULER 并重启 scx.service"),
                                icon_name="utilities-system-monitor-symbolic", live=True,
                                requires=("scx-scheds",), panel=self.panel, config_id="sys.scx")
        self.scx_rows = pack(sched_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        scx_choices = list(live_probe.installed_scx_schedulers())
        if len(scx_choices) <= 1:
            scx_choices = [
                ("disabled", tr("Default Linux EEVDF", "内核默认 EEVDF 调度器")),
                ("scx_cosmos", tr("scx_cosmos (Balanced Desktop / Gaming)", "scx_cosmos（桌面与游戏均衡）")),
                ("scx_lavd", tr("scx_lavd (Low-Latency / Gaming)", "scx_lavd（低延迟与游戏优先）")),
                ("scx_bpfland", tr("scx_bpfland (Interactive Responsiveness)", "scx_bpfland（交互响应优先）")),
                ("scx_rusty", tr("scx_rusty (Multi-Core Throughput)", "scx_rusty（多核吞吐优先）")),
            ]
        pack(sched_card, omni_combo(
            self.panel, "perf.scx_scheduler",
            tr("Active sched_ext scheduler", "当前 sched_ext 调度器"),
            scx_choices,
            on_change=lambda _v: self.refresh(),
        )[0])
        grid_add(grid, sched_card)
        return page

    def _build_gpu(self, wide: bool) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        grid = pack(page, card_grid(wide, 12))

        gpu_card = bento_card(tr("DISCRETE GPU SENSORS (DRM / XE)", "独立显卡传感器（DRM / xe）"),
                              tr("Reads sysfs GT clock, package/VRAM temperature, power limit, and fan RPM",
                                 "从 sysfs 读取核心频率、核心与显存温度、功耗上限与风扇转速"),
                              icon_name="video-display-symbolic", live=True, panel=self.panel)
        self.gpu_rows = pack(gpu_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        pack(gpu_card, omni_action_grid([
            (tr("Open nvtop", "打开 nvtop 显卡监控"), "utilities-system-monitor-symbolic",
             lambda: self.panel.launch_external(run_terminal_command(["nvtop"], title=tr("GPU Monitor (nvtop)", "显卡监控（nvtop）"))),
             ("nvtop",)),
            (tr("Open System Monitor", "打开系统监控页"), "speedometer-symbolic",
             lambda: self.panel.select_control_tab("monitor")),
        ]))
        grid_add(grid, gpu_card)

        # Read-only Intel Arc xe Guard visibility card (§3.4 item 6)
        self.xe_card = bento_card(
            tr("INTEL ARC XE DRIVER GUARDS (READ-ONLY)", "英特尔锐炫 xe 驱动稳定性配置（只读）"),
            tr("Inspects modprobe PSR disable, PCIe runtime PM udev rule, and Niri render-drm-device; edit via Configs",
               "查看 modprobe 禁用 PSR 参数、PCIe 电源管理 udev 规则与 Niri 渲染节点，修改请前往配置文件页"),
            icon_name="security-high-symbolic", live=True,
            panel=self.panel, config_id=("sys.xe", "sys.udev_arc", "niri.local"),
        )
        self.xe_rows = pack(self.xe_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        grid_add(grid, self.xe_card)
        return page

    def _build_memory(self, wide: bool) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        grid = pack(page, card_grid(wide, 12))

        mem_card = bento_card(tr("ZRAM, EARLYOOM & VM.SWAPPINESS", "ZRAM 压缩内存与 EarlyOOM"),
                              tr("Applies sysctl vm.swappiness and earlyoom.service; persists to /etc/sysctl.d/99-selandia-zram.conf",
                                 "控制内核 vm.swappiness 与 earlyoom.service，持久化写入 /etc/sysctl.d/99-selandia-zram.conf"),
                              icon_name="drive-harddisk-symbolic", live=True,
                              panel=self.panel, config_id=("sys.sysctl_zram", "sys.earlyoom"))
        self.mem_rows = pack(mem_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        pack(mem_card, omni_switch(
            self.panel, "perf.earlyoom_enabled",
            tr("EarlyOOM memory protection daemon", "启用 EarlyOOM 内存溢出保护"),
            tr("Starts or stops earlyoom.service via Polkit", "通过 Polkit 控制 earlyoom.service 启停"),
            on_change=lambda _v: self.refresh(),
        )[0])
        pack(mem_card, omni_slider(
            self.panel, "perf.swappiness",
            tr("vm.swappiness (180 recommended for zstd ZRAM)", "实时 vm.swappiness（ZRAM 推荐值 180）"),
            10, 200, 10,
            on_change=lambda _v: self.refresh(),
        )[0])
        self.persist_swap_chk = Gtk.CheckButton.new_with_label(
            tr("Persist vm.swappiness across reboot (/etc/sysctl.d/99-selandia-zram.conf)",
               "重启后保留 vm.swappiness（写入 /etc/sysctl.d/99-selandia-zram.conf）")
        )
        self.persist_swap_chk.set_active(tweaks.get_swappiness_persist())
        self.persist_swap_chk.connect("toggled", lambda c: tweaks.set_swappiness_persist(c.get_active()))
        pack(mem_card, self.persist_swap_chk)
        grid_add(grid, mem_card, full_width=True)

        # Structured ZRAM Generator Editor (§3.4 item 4)
        self.zram_card = bento_card(
            tr("ZRAM GENERATOR (/etc/systemd/zram-generator.conf)", "ZRAM 交换盘配置（zram-generator.conf）"),
            tr("Edits swap size, compression algorithm, and priority with diff review before Polkit save",
               "编辑压缩交换盘容量、算法与优先级，保存前预览差异并通过 Polkit 写入"),
            icon_name="drive-harddisk-symbolic", live=True,
            panel=self.panel, config_id="sys.zram",
        )
        self.zram_live_rows = pack(self.zram_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4))
        self.zram_size_entry = Gtk.Entry()
        self.zram_size_entry.set_placeholder_text("16384 / ram / 2")
        self.zram_size_entry.set_width_chars(14)
        pack(self.zram_card, setting_row(
            tr("ZRAM size (MiB or expression)", "ZRAM 容量（MiB 或表达式）"),
            self.zram_size_entry,
            tr("e.g. 16384 or ram / 2", "例如 16384 或 ram / 2"),
        ))

        self.zram_algo_combo = Gtk.ComboBoxText()
        for algo in ("zstd", "lz4", "lzo-rle"):
            self.zram_algo_combo.append(algo, algo)
        self.zram_algo_combo.set_active_id("zstd")
        pack(self.zram_card, setting_row(
            tr("Compression algorithm", "压缩算法"),
            self.zram_algo_combo,
        ))

        self.zram_prio_spin = Gtk.SpinButton.new_with_range(1, 32767, 10)
        self.zram_prio_spin.set_value(100)
        pack(self.zram_card, setting_row(tr("Swap priority", "交换区优先级"), self.zram_prio_spin))

        self.zram_fs_combo = Gtk.ComboBoxText()
        self.zram_fs_combo.append("swap", "swap")
        self.zram_fs_combo.set_active_id("swap")
        pack(self.zram_card, setting_row(tr("Filesystem type", "文件系统类型"), self.zram_fs_combo))

        zram_btns = pack(self.zram_card, Gtk.Box(spacing=8))
        zram_save = style(Gtk.Button(label=tr("Review Diff & Save", "对比差异并保存")), "accent-button")
        zram_save.get_style_context().add_class("small-button")
        zram_save.connect("clicked", lambda _: self._save_zram_structured())
        pack(zram_btns, zram_save)

        self.zram_apply_now_btn = style(Gtk.Button(label=tr("Apply now (restart zram0)", "立即重载 zram0")), "small-button")
        self.zram_apply_now_btn.set_sensitive(False)
        self.zram_apply_now_btn.connect("clicked", lambda _: self._restart_zram_now())
        pack(zram_btns, self.zram_apply_now_btn)
        grid_add(grid, self.zram_card)

        # Structured EarlyOOM Editor (§3.4 item 5)
        self.earlyoom_card = bento_card(
            tr("EARLYOOM POLICY (/etc/default/earlyoom)", "EarlyOOM 策略配置（/etc/default/earlyoom）"),
            tr("Edits memory/swap thresholds and --avoid / --prefer process match patterns",
               "编辑内存与交换空间触发阈值，以及 --avoid 免杀与 --prefer 优先清理进程规则"),
            icon_name="security-high-symbolic", live=True,
            requires=("earlyoom",), panel=self.panel, config_id="sys.earlyoom",
        )
        self.earlyoom_status_rows = pack(self.earlyoom_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4))

        m_box = Gtk.Box(spacing=6)
        self.eo_mem_warn = Gtk.Entry()
        self.eo_mem_warn.set_width_chars(5)
        self.eo_mem_kill = Gtk.Entry()
        self.eo_mem_kill.set_width_chars(5)
        pack(m_box, self.eo_mem_warn)
        pack(m_box, Gtk.Label(label=","))
        pack(m_box, self.eo_mem_kill)
        pack(self.earlyoom_card, setting_row(tr("Memory warn,kill (%)", "物理内存预警/强杀（%）"), m_box))

        s_box = Gtk.Box(spacing=6)
        self.eo_swap_warn = Gtk.Entry()
        self.eo_swap_warn.set_width_chars(5)
        self.eo_swap_kill = Gtk.Entry()
        self.eo_swap_kill.set_width_chars(5)
        pack(s_box, self.eo_swap_warn)
        pack(s_box, Gtk.Label(label=","))
        pack(s_box, self.eo_swap_kill)
        pack(self.earlyoom_card, setting_row(tr("Swap warn,kill (%)", "交换空间预警/强杀（%）"), s_box))

        self.eo_interval_spin = Gtk.SpinButton.new_with_range(0, 86400, 60)
        self.eo_interval_spin.set_value(3600)
        pack(self.earlyoom_card, setting_row(tr("Report interval (-r, sec)", "状态报告周期（秒）"), self.eo_interval_spin))

        # Avoid chips
        pack(self.earlyoom_card, wrap_label(tr("Protected processes (--avoid)", "受保护免杀进程（--avoid）"), "control-label"))
        self.avoid_flow = Gtk.FlowBox()
        self.avoid_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.avoid_flow.set_column_spacing(4)
        self.avoid_flow.set_row_spacing(4)
        pack(self.earlyoom_card, self.avoid_flow)
        avoid_add_row = pack(self.earlyoom_card, Gtk.Box(spacing=6))
        self.avoid_add_entry = pack(avoid_add_row, Gtk.Entry(), True)
        self.avoid_add_entry.set_placeholder_text(tr("Add process name…", "添加免杀进程名…"))
        avoid_add_btn = style(Gtk.Button(label=tr("Add", "添加")), "small-button")
        avoid_add_btn.connect("clicked", lambda _: self._add_earlyoom_chip("avoid"))
        pack(avoid_add_row, avoid_add_btn)

        # Prefer chips
        pack(self.earlyoom_card, wrap_label(tr("Preferred targets (--prefer)", "优先回收进程（--prefer）"), "control-label"))
        self.prefer_flow = Gtk.FlowBox()
        self.prefer_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.prefer_flow.set_column_spacing(4)
        self.prefer_flow.set_row_spacing(4)
        pack(self.earlyoom_card, self.prefer_flow)
        prefer_add_row = pack(self.earlyoom_card, Gtk.Box(spacing=6))
        self.prefer_add_entry = pack(prefer_add_row, Gtk.Entry(), True)
        self.prefer_add_entry.set_placeholder_text(tr("Add target process…", "添加优先回收进程名…"))
        prefer_add_btn = style(Gtk.Button(label=tr("Add", "添加")), "small-button")
        prefer_add_btn.connect("clicked", lambda _: self._add_earlyoom_chip("prefer"))
        pack(prefer_add_row, prefer_add_btn)

        eo_btns = pack(self.earlyoom_card, Gtk.Box(spacing=8))
        eo_save = style(Gtk.Button(label=tr("Review Diff & Save", "对比差异并保存")), "accent-button")
        eo_save.get_style_context().add_class("small-button")
        eo_save.connect("clicked", lambda _: self._save_earlyoom_structured())
        pack(eo_btns, eo_save)

        self.eo_restart_btn = style(Gtk.Button(label=tr("Restart earlyoom", "重启 earlyoom")), "small-button")
        self.eo_restart_btn.connect("clicked", lambda _: self._restart_earlyoom())
        pack(eo_btns, self.eo_restart_btn)
        grid_add(grid, self.earlyoom_card)

        return page

    def _rebuild_earlyoom_chips(self):
        for flow, items, kind in (
            (self.avoid_flow, self._earlyoom_avoid, "avoid"),
            (self.prefer_flow, self._earlyoom_prefer, "prefer"),
        ):
            for ch in flow.get_children():
                ch.destroy()
            for name in items:
                btn = style(Gtk.Button(label=f"{name} ×"), "prov-action")
                btn.set_tooltip_text(tr(f"Remove {name}", f"移除 {name}"))
                btn.connect("clicked", lambda _b, n=name, k=kind: self._remove_earlyoom_chip(k, n))
                flow.add(btn)
            flow.show_all()

    def _add_earlyoom_chip(self, kind: str):
        entry = self.avoid_add_entry if kind == "avoid" else self.prefer_add_entry
        target = self._earlyoom_avoid if kind == "avoid" else self._earlyoom_prefer
        val = entry.get_text().strip()
        if val and val not in target:
            target.append(val)
            entry.set_text("")
            self._rebuild_earlyoom_chips()

    def _remove_earlyoom_chip(self, kind: str, name: str):
        target = self._earlyoom_avoid if kind == "avoid" else self._earlyoom_prefer
        if name in target:
            target.remove(name)
            self._rebuild_earlyoom_chips()

    def _save_zram_structured(self):
        data = {
            "zram_size": self.zram_size_entry.get_text().strip() or "16384",
            "compression_algorithm": self.zram_algo_combo.get_active_id() or "zstd",
            "swap_priority": self.zram_prio_spin.get_value_as_int(),
            "fs_type": self.zram_fs_combo.get_active_id() or "swap",
            "extra": self._zram_extra,
        }
        rendered = config_structured.zram_render(data, orig_text=self._zram_orig_text)
        panel_configs.open_config(self.panel, "sys.zram", show_diff=True, proposed_text=rendered)

    def _restart_zram_now(self):
        def op():
            reload_fn = getattr(polkit_helper, "daemon_reload", None)
            if callable(reload_fn):
                reload_fn()
            fs_type = self.zram_fs_combo.get_active_id() or "swap"
            unit = "dev-zram0.swap" if fs_type == "swap" else "systemd-zram-setup@zram0.service"
            return polkit_helper.systemctl_system("restart", unit)

        self.panel.work(
            op,
            lambda _: (self.panel.feedback(tr("ZRAM device restarted", "ZRAM 压缩交换盘已重启生效")), self.refresh()),
            lambda err: self.panel.feedback(str(err), True),
            commit=True,
        )

    def _save_earlyoom_structured(self):
        data = {
            "mem_warn": self.eo_mem_warn.get_text().strip(),
            "mem_kill": self.eo_mem_kill.get_text().strip(),
            "swap_warn": self.eo_swap_warn.get_text().strip(),
            "swap_kill": self.eo_swap_kill.get_text().strip(),
            "report_interval": self.eo_interval_spin.get_value_as_int(),
            "avoid": list(self._earlyoom_avoid),
            "avoid_anchored": self._earlyoom_avoid_anchored,
            "prefer": list(self._earlyoom_prefer),
            "prefer_anchored": self._earlyoom_prefer_anchored,
            "extra_args": list(self._earlyoom_extra_args),
        }
        rendered = config_structured.earlyoom_render(data, orig_text=self._earlyoom_orig_text)
        panel_configs.open_config(self.panel, "sys.earlyoom", show_diff=True, proposed_text=rendered)

    def _restart_earlyoom(self):
        def op():
            return polkit_helper.systemctl_system("restart", "earlyoom.service")

        self.panel.work(
            op,
            lambda _: (self.panel.feedback(tr("earlyoom.service restarted", "earlyoom.service 已重启")), self.refresh()),
            lambda err: self.panel.feedback(str(err), True),
            commit=True,
        )

    def _on_subtab(self, key: str):
        self.stack.set_visible_child_name(key)

    def select_subtab(self, key: str | None):
        if key:
            self.subtabs.select(key, notify=True)

    def cycle_subtab(self, delta: int):
        self.subtabs.cycle(delta)

    def refresh(self):
        self.perf_strip.refresh()

        def _collect():
            hw = perf_backend.read_state(detailed=True)
            arc = config_structured.intel_arc_guard_state()
            zram_raw = cfg_backend.read_config("sys.zram").get("content", "")
            zram = config_structured.zram_live_state(zram_raw)
            eo_raw = cfg_backend.read_config("sys.earlyoom").get("content", "")
            eo = config_structured.earlyoom_live_state(eo_raw)
            return {"hw": hw, "arc": arc, "zram": zram, "zram_raw": zram_raw, "eo": eo, "eo_raw": eo_raw}

        self.panel.work(_collect, self._render_all)

    def _fill_rows(self, container: Gtk.Box, rows: tuple[tuple[str, str, str], ...]):
        for child in container.get_children():
            child.destroy()
        for k, v, kind in rows:
            pack(container, data_row(wrap_label(k, "control-label"), status_badge(v, kind)))
        container.show_all()

    def _render_all(self, bundle: dict):
        self._render_hw(bundle["hw"])
        self._render_arc_guard(bundle["arc"])
        self._render_zram(bundle["zram"], bundle["zram_raw"])
        self._render_earlyoom(bundle["eo"], bundle["eo_raw"])

    def _render_arc_guard(self, arc: dict):
        needs_mk = bool(arc.get("needs_mkinitcpio"))
        if arc["psr_sync"] == "live":
            psr_lbl = (
                tr("Active (kernel cmdline)", "生效（内核启动参数）")
                if arc.get("psr_cmdline") and not arc.get("psr_configured")
                else tr("Active (module load)", "生效（模块加载）")
            )
        elif arc["psr_sync"] == "reboot":
            psr_lbl = (
                tr("Run mkinitcpio & reboot", "需先重建 initramfs 再重启")
                if needs_mk
                else tr("Reboot required", "需重启生效")
            )
        else:
            psr_lbl = tr("Check config", "请检查配置")
        pcie_lbl = f"power={arc['power_control'] or '?'} · d3cold={arc['d3cold_allowed'] or '?'}"
        render_lbl = (arc["render_drm_device"].rsplit("/", 1)[-1] if arc["render_drm_device"] else "—")
        cmd_lbl = " ".join(arc["xe_cmdline"]) if arc["xe_cmdline"] else tr("None (modprobe)", "无（由 modprobe 管理）")
        slot_suffix = f" ({arc['pci_slot']})" if arc.get("pci_slot") else ""
        rows: list[tuple[str, str, str]] = [
            (tr("Xe PSR disable (enable_psr=0)", "xe/PSR 禁用参数（enable_psr=0）"), psr_lbl,
             "ok" if arc["psr_sync"] == "live" else "warn"),
            (tr(f"PCIe runtime PM{slot_suffix}", f"PCIe 电源管理状态{slot_suffix}"), pcie_lbl,
             "ok" if arc["pcie_sync"] == "live" else "warn"),
            (tr("Kernel cmdline xe.*", "内核命令行 xe 参数"), cmd_lbl, "info"),
            (tr("Niri render-drm-device", "Niri 渲染节点配置"), render_lbl,
             "ok" if arc["render_sync"] == "live" else "warn"),
        ]
        if needs_mk:
            rows.append((
                tr("Early KMS initramfs (kms/modconf)", "早期 KMS 镜像（kms/modconf）"),
                tr("Run {cmd} before reboot", "修改后请先运行 {cmd} 再重启").format(cmd="sudo mkinitcpio -P"),
                "warn" if arc["psr_sync"] == "reboot" else "info",
            ))
        self._fill_rows(self.xe_rows, tuple(rows))
        strips = getattr(self.xe_card, "provenance_strips", ())
        if len(strips) >= 3:
            strips[0].update_manual(arc["psr_sync"], arc["modprobe_path"],
                                    values_text="enable_psr=0" if (arc["psr_configured"] or arc.get("psr_cmdline")) else "—",
                                    detail=arc["psr_detail"])
            strips[1].update_manual(arc["pcie_sync"], arc["udev_path"],
                                    values_text=pcie_lbl)
            strips[2].update_manual(arc["render_sync"], "conf/local.kdl", line=arc["render_line"],
                                    values_text=render_lbl)

    def _render_zram(self, zram: dict, raw_text: str):
        self._zram_orig_text = raw_text
        disk = zram["disk"]
        self._zram_extra = dict(disk.get("extra") or {})

        live_gib = zram["live_disksize_mib"] / 1024.0
        data_mib = zram["data_bytes"] / (1024 * 1024)
        compr_mib = zram["compr_bytes"] / (1024 * 1024)
        avail_gib = zram["mem_available_bytes"] / (1024 ** 3)
        self._fill_rows(self.zram_live_rows, (
            (tr("Live ZRAM block", "实时 ZRAM 容量与算法"),
             f"{live_gib:.1f} GiB · {zram['live_algo'] or '—'}",
             "ok" if zram["sync"] == "live" else "warn"),
            (tr("Compression usage", "压缩占用 / 原始数据"),
             f"{compr_mib:.0f} MiB / {data_mib:.0f} MiB", "info"),
            (tr("MemAvailable headroom", "可用内存余量"),
             f"{avail_gib:.1f} GiB", "ok" if zram["can_apply_now"] else "warn"),
        ))

        self.zram_size_entry.set_text(str(disk.get("zram_size", "16384")))
        self.zram_algo_combo.remove_all()
        algos = zram.get("available_algos") or ["zstd", "lz4", "lzo-rle"]
        for a in algos:
            self.zram_algo_combo.append(a, a)
        self.zram_algo_combo.set_active_id(disk.get("compression_algorithm", "zstd"))
        self.zram_prio_spin.set_value(int(disk.get("swap_priority", 100)))
        self.zram_apply_now_btn.set_sensitive(bool(zram["can_apply_now"]))

        strip = getattr(self.zram_card, "provenance_strip", None)
        if strip is not None:
            disk_mib = zram.get("disk_mib")
            disk_txt = f"{disk_mib / 1024.0:.1f} GiB" if disk_mib else disk.get("zram_size", "—")
            strip.update_manual(
                zram["sync"], "/etc/systemd/zram-generator.conf", line=2,
                values_text=tr(f"Live {live_gib:.1f} GiB · Disk {disk_txt}", f"实时 {live_gib:.1f} GiB · 磁盘 {disk_txt}"),
            )

    def _render_earlyoom(self, eo: dict, raw_text: str):
        self._earlyoom_orig_text = raw_text
        disk = eo["disk"]
        self._earlyoom_avoid = list(disk.get("avoid") or [])
        self._earlyoom_prefer = list(disk.get("prefer") or [])
        self._earlyoom_extra_args = list(disk.get("extra_args") or [])
        self._earlyoom_avoid_anchored = bool(disk.get("avoid_anchored", True))
        self._earlyoom_prefer_anchored = bool(disk.get("prefer_anchored", True))

        self.eo_mem_warn.set_text(str(disk.get("mem_warn", "")))
        self.eo_mem_kill.set_text(str(disk.get("mem_kill", "")))
        self.eo_swap_warn.set_text(str(disk.get("swap_warn", "")))
        self.eo_swap_kill.set_text(str(disk.get("swap_kill", "")))
        self.eo_interval_spin.set_value(int(disk.get("report_interval", 3600)))
        self._rebuild_earlyoom_chips()

        sync = eo["sync"]
        state_lbl = tr("Synced with /proc cmdline", "与运行参数完全一致") if sync == "live" else (
            tr("Drift (restart to apply)", "配置已变（需重启生效）") if sync == "drift" else tr("Not running", "未运行")
        )
        self._fill_rows(self.earlyoom_status_rows, (
            (tr("Running daemon cmdline", "守护进程实参校验"), state_lbl, "ok" if sync == "live" else "warn"),
        ))
        strip = getattr(self.earlyoom_card, "provenance_strip", None)
        if strip is not None:
            strip.update_manual(sync, "/etc/default/earlyoom", values_text=state_lbl, detail=eo.get("detail", ""))

    def _render_hw(self, st: dict):
        auto_lbl = tr("Active (Auto)", "自动切换运行中") if st.get("auto_dynamic") else tr("Manual Lock", "手动锁定")
        subs = ", ".join(st.get("subsystems_applied") or []) or tr("None / Baseline", "基线就绪")
        self._fill_rows(self.hw_rows, (
            (tr("Active mode", "当前性能模式"), f"{st['glyph']} {st['label']}", "ok"),
            (tr("Auto switching", "自动模式切换"), auto_lbl, "ok" if st.get("auto_dynamic") else "info"),
            (tr("Work baseline", "退出游戏恢复档位"), perf_backend.mode_meta(st.get("work_mode", "balanced"))["label"], "info"),
            (tr("Last switch reason", "最近切换原因"), st.get("reason") or tr("Manual / Startup", "初始基线"), "info"),
            (tr("Active subsystems", "联动子系统"), subs, "info"),
            (tr("GameMode daemon", "GameMode 守护"),
             tr("Active", "运行中") if st["gamemode_active"] else (tr("Standby", "待命") if st["gamemode_installed"] else tr("Not installed", "未安装")),
             "ok" if st["gamemode_active"] else ("info" if st["gamemode_installed"] else "warn")),
        ))

        freq_txt = f"{st['cpu_freq_mhz']} MHz (avg {st['cpu_avg_freq_mhz']} MHz)" if st.get("cpu_freq_mhz") else "—"
        temp_txt = f"{st['cpu_temp_c']:.1f}°C" if st.get("cpu_temp_c") is not None else "—"
        self._fill_rows(self.cpu_rows, (
            (tr("Processor", "处理器型号"), st.get("cpu_model") or "—", "info"),
            (tr("Logical threads", "逻辑线程"), str(st.get("cpu_threads") or "—"), "info"),
            (tr("Live clock", "实时频率"), freq_txt, "ok"),
            (tr("Package temperature", "封装温度"), temp_txt, "ok" if (st.get("cpu_temp_c") or 0) < 75 else "warn"),
            (tr("Scaling governor", "CPU 调频器"), st.get("governor", "—"), "info"),
            (tr("Energy preference (EPP)", "能效偏好（EPP）"), st.get("epp", "—"), "info"),
        ))

        scx_st = st.get("scx_state", "unsupported")
        scx_ops = st.get("scx_scheduler") or st.get("scx_ops") or tr("Kernel EEVDF", "内核默认 EEVDF")
        self._fill_rows(self.scx_rows, (
            (tr("Kernel sched_ext support", "内核 sched_ext 支持"),
             tr("Built-in", "内核已支持") if st.get("scx_available") else tr("Unsupported", "不支持"),
             "ok" if st.get("scx_available") else "warn"),
            (tr("Current BPF scheduler", "当前活动调度器"), f"{scx_st} · {scx_ops}", "ok" if scx_st == "enabled" else "info"),
        ))

        g_clk = (f"{st['gpu_freq_mhz']} / {st['gpu_max_freq_mhz']} MHz"
                 if st.get("gpu_freq_mhz") is not None and st.get("gpu_max_freq_mhz") else "—")
        g_temp = (f"Pkg {st['gpu_temp_c']:.0f}°C" + (f" · VRAM {st['gpu_vram_temp_c']:.0f}°C" if st.get("gpu_vram_temp_c") is not None else "")
                  if st.get("gpu_temp_c") is not None else "—")
        g_fan = (tr("0 RPM (Idle)", "0 RPM（停转）") if st.get("gpu_fan_rpm") == 0
                 else (f"{st['gpu_fan_rpm']} RPM" if st.get("gpu_fan_rpm") is not None else "—"))
        self._fill_rows(self.gpu_rows, (
            (tr("DRM device & driver", "显卡设备与驱动"), f"{st.get('gpu_card') or '—'} ({st.get('gpu_driver') or '—'})", "ok"),
            (tr("GT frequency", "核心实时频率"), g_clk, "info"),
            (tr("GPU temperature", "核心与显存温度"), g_temp, "ok"),
            (tr("Power limit (PL)", "功耗上限"), f"{st['gpu_power_cap_w']:.0f} W" if st.get("gpu_power_cap_w") else "—", "info"),
            (tr("Cooling fans", "显卡风扇转速"), g_fan, "info"),
        ))

        zram_algo = _read_live_zram_algorithm(st)
        if st.get("zram_active"):
            zram_lbl = (
                tr("Active ({algo})", "运行中（{algo}）").format(algo=zram_algo)
                if zram_algo
                else tr("Active", "运行中")
            )
        else:
            zram_lbl = tr("Inactive", "未启用")
        self._fill_rows(self.mem_rows, (
            (tr("ZRAM compressed swap", "ZRAM 压缩内存"),
             zram_lbl,
             "ok" if st.get("zram_active") else "warn"),
            (tr("Live vm.swappiness", "当前 vm.swappiness"), str(st.get("swappiness") if st.get("swappiness") is not None else "—"), "info"),
            (tr("EarlyOOM service", "EarlyOOM 服务"),
             tr("Active", "运行中") if st.get("earlyoom_active") else tr("Stopped", "未运行"),
             "ok" if st.get("earlyoom_active") else "warn"),
            (tr("NVMe I/O scheduler", "NVMe 磁盘 I/O 调度"), st.get("nvme_scheduler", "none"), "ok"),
        ))
