"""System Health Audit, Factory Defaults, Btrfs Snapper & Boot Center."""
from __future__ import annotations

from pathlib import Path
import platform
import subprocess
import sys

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

from control_widgets import (
    card_grid,
    data_row,
    grid_add,
    inline_confirm_bar,
    pack,
    status_badge,
    style,
    wrap_label,
)
import factory_defaults
from i18n import tr
from omni_ui import (
    DependencyStrip,
    SubtabBar,
    bento_card,
    omni_action_grid,
    omni_switch,
    run_terminal_command,
)
import system_audit


class BackupPage(Gtk.Box):
    SUBTABS = (
        ("recovery", "Health Audit & Defaults", "系统检查与默认恢复"),
        ("snapshots", "Btrfs Snapshots", "Btrfs 系统快照"),
        ("home", "Config & Home Backup", "配置导出与备份"),
        ("boot", "Kernels & Boot", "多内核与引导"),
    )

    def __init__(self, panel):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.panel = panel
        self._last_audit: dict | None = None
        wide = getattr(panel, "panel_width", 1200) >= 1020

        # Missing packages are auto-detected inline inside each feature card.
        self.subtabs = SubtabBar(self.SUBTABS, lambda k: self.stack.set_visible_child_name(k))
        pack(self, self.subtabs)

        self.confirm_slot = pack(self, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        self.confirm_slot.set_no_show_all(True)

        self.stack = Gtk.Stack()
        self.stack.set_hhomogeneous(False)
        self.stack.set_vhomogeneous(False)
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(120)

        self.stack.add_named(self._build_recovery(wide), "recovery")
        self.stack.add_named(self._build_snapshots(wide), "snapshots")
        self.stack.add_named(self._build_home(wide), "home")
        self.stack.add_named(self._build_boot(wide), "boot")
        pack(self, self.stack, True)

    def _clear_confirm(self):
        for child in self.confirm_slot.get_children():
            child.destroy()
        self.confirm_slot.hide()

    def _build_recovery(self, wide: bool) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        grid = pack(page, card_grid(wide, 12))

        # 1. One-Click Load Default Config Card (hero safety feature!)
        def_card = bento_card(
            tr("LOAD DEFAULT CONFIGURATION", "恢复默认配置"),
            tr("Snapshots current config first, validates KDL via niri validate, and keeps monitor/GPU guards intact",
               "恢复前自动创建可回滚快照，经 Niri 语法校验后生效，默认保留本机显示器与显卡保护规则"),
            icon_name="edit-undo-symbolic", live=True,
        )
        scope_row = pack(def_card, Gtk.Box(spacing=8))
        pack(scope_row, wrap_label(tr("Reset scope", "恢复范围"), "control-label"), True)
        self.reset_scope = Gtk.ComboBoxText()
        self.reset_scope.append("all", tr("Safe Full Default (Keep Display & GPU Guard)", "安全恢复全部默认（保留屏幕与显卡保护）"))
        self.reset_scope.append("appearance", tr("Appearance & Themes Only", "仅恢复外观与护眼主题"))
        self.reset_scope.append("desktop", tr("Niri Layout, Input & Animations Only", "仅恢复 Niri 窗口布局、输入与动画"))
        self.reset_scope.append("performance", tr("Performance & Auto Policy Only", "仅恢复性能模式默认策略"))
        self.reset_scope.append("frontend", tr("Control Center Toggles & Proxy Only", "仅恢复控制中心开关与代理偏好"))
        self.reset_scope.set_active_id("all")
        pack(scope_row, self.reset_scope)

        act_row = pack(def_card, Gtk.Box(spacing=8))
        reset_btn = style(Gtk.Button(label=tr("↺  Load Default Config", "↺  恢复默认配置")), "accent-button")
        reset_btn.connect("clicked", lambda _: self._ask_load_defaults())
        pack(act_row, reset_btn, True)

        self.undo_btn = style(Gtk.Button(label=tr("Undo last reset", "撤销上次恢复")), "small-button")
        self.undo_btn.connect("clicked", lambda _: self._undo_latest_snapshot())
        pack(act_row, self.undo_btn)

        self.snap_summary = pack(def_card, wrap_label("", "hint"))
        grid_add(grid, def_card, full_width=True)

        # 2. Live 7-Layer System Config Audit Card
        self.audit_score_badge = status_badge(tr("Scanning…", "体检中…"), "info")
        audit_hdr = Gtk.Box(spacing=6)
        pack(audit_hdr, self.audit_score_badge)
        rescan_btn = style(Gtk.Button(label=tr("Re-audit", "重新体检")), "small-button")
        rescan_btn.connect("clicked", lambda _: self._run_audit())
        copy_btn = style(Gtk.Button(label=tr("Copy report", "复制报告")), "flat")
        copy_btn.connect("clicked", lambda _: self._copy_audit_report())
        pack(audit_hdr, rescan_btn)
        pack(audit_hdr, copy_btn)

        audit_card = bento_card(
            tr("SYSTEM CONFIGURATION AUDIT (7 LAYERS)", "底层系统配置检查（7 大维度）"),
            tr("Read-only verification of Niri KDL, GPU guards, CPU/PPD, ZRAM, Btrfs, Snapper and package hygiene",
               "只读检查 Niri 配置、显卡驱动保护、性能档位、ZRAM、Btrfs、快照与软件整洁度"),
            icon_name="object-select-symbolic", live=True, header_extra=audit_hdr,
        )
        self.audit_box = pack(audit_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        grid_add(grid, audit_card, full_width=True)
        return page

    def _build_snapshots(self, wide: bool) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        grid = pack(page, card_grid(wide, 12))

        snap = bento_card(tr("SNAPPER BTRFS PROTECTION", "Snapper 自动系统快照"),
                          tr("Controls snapper-timeline.timer paired with snapper-cleanup.timer, plus grub-btrfsd.service via Polkit",
                             "通过 Polkit 联动控制 snapper-timeline.timer 与 snapper-cleanup.timer（自动清理旧快照）及 GRUB 快照菜单同步"),
                          icon_name="document-save-symbolic", live=True, requires=("snapper",))
        pack(snap, omni_switch(
            self.panel, "backup.snapper_timeline",
            tr("Hourly & daily automatic timeline snapshots", "开启定时时间轴快照（联动清理定时器）"),
            tr("Pairs snapper-timeline.timer with snapper-cleanup.timer so old snapshots are pruned automatically",
               "同时启用 snapper-timeline.timer 与 snapper-cleanup.timer，防止旧快照无限堆积"),
        )[0])
        pack(snap, omni_switch(self.panel, "backup.grub_btrfs_sync", tr("Expose bootable snapshots in GRUB menu (grub-btrfs)", "在 GRUB 开机菜单自动挂载可启动快照"))[0])
        self.snapper_cleanup_box = pack(snap, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4))
        pack(snap, omni_action_grid([
            (tr("List root snapshots (terminal)", "终端查看系统快照"), "document-open-recent-symbolic",
             lambda: self.panel.launch_external(run_terminal_command(["sudo", "snapper", "-c", "root", "list"],
                                                                     title=tr("Snapper Root Snapshots", "Snapper 系统快照"))),
             ("snapper",)),
            (tr("Inspect Backup Timers", "查看备份定时任务"), "preferences-system-time-symbolic",
             lambda: self.panel.select_control_tab("services")),
        ]))
        grid_add(grid, snap, full_width=True)
        return page

    def _build_home(self, wide: bool) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        grid = pack(page, card_grid(wide, 12))

        cfg = bento_card(tr("SELANDIA DESKTOP CONFIG EXPORT", "桌面配置导出与分享"),
                         tr("Export a clean portable archive without machine-specific overrides",
                            "导出不含本机硬件覆盖的可迁移桌面配置包"),
                         icon_name="document-send-symbolic", live=True)
        export_script = str(Path(__file__).resolve().parents[2] / "tools/export_config.py")
        pack(cfg, omni_action_grid([
            (tr("Export Portable Config", "导出分享配置包"), "document-save-as-symbolic",
             lambda: self.panel.launch_external(run_terminal_command([sys.executable, "-B", export_script],
                                                                     title=tr("Export Portable Config", "导出分享配置包")))),
            (tr("Run Full Diagnostics", "运行配置完整自检"), "object-select-symbolic",
             lambda: self.panel.launch_external([self.panel.desktop_script(), "check"])),
        ]))
        grid_add(grid, cfg)

        restic = bento_card(tr("ENCRYPTED HOME BACKUP (RESTIC)", "家目录加密增量备份（Restic）"),
                            tr("Live status of selandia-restic-backup.timer & encrypted vault repository",
                               "实时检测本机 Restic 定时加密备份服务状态"),
                            icon_name="drive-harddisk-symbolic", live=True, requires=("restic",))
        self.restic_box = pack(restic, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        grid_add(grid, restic)
        return page

    def _build_boot(self, wide: bool) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        kern_card = bento_card(tr("INSTALLED LINUX KERNELS", "已安装的 Linux 内核与容灾状态"),
                               tr("Detected /boot kernel images & active runtime kernel (linux-zen + linux-lts)",
                                  "自动识别本机已安装的多内核镜像，确保滚动更新始终具备 LTS 备用内核"),
                               icon_name="computer-symbolic", live=True)
        self.kernel_box = pack(kern_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        pack(page, kern_card)
        return page

    def _ask_load_defaults(self):
        self._clear_confirm()
        scope = self.reset_scope.get_active_id() or "all"
        scope_label = self.reset_scope.get_active_text() or scope
        bar, cancel = inline_confirm_bar(
            tr(f"Load defaults for “{scope_label}”? Current config will be auto-snapshotted first.",
               f"确认执行「{scope_label}」？系统会先自动备份当前全部配置，随时可一键撤销。"),
            tr("Confirm Load Defaults", "确认载入默认配置"),
            lambda: self._do_load_defaults(scope),
            self._clear_confirm,
        )
        self.confirm_slot.add(bar)
        self.confirm_slot.set_no_show_all(False)
        self.confirm_slot.show_all()
        self.confirm_slot.set_no_show_all(True)
        cancel.grab_focus()

    def _do_load_defaults(self, scope: str):
        self._clear_confirm()
        mods = None if scope == "all" else [scope]
        self.panel.feedback(tr("Creating backup snapshot and loading default config…",
                               "正在创建恢复快照并载入默认配置…"))

        def op():
            return factory_defaults.load_defaults(modules=mods, include_displays=False, reload_live=True)

        def done(res):
            self.panel.feedback(res["message"])
            try:
                self.panel.get_application().reload_theme()
            except Exception:
                pass
            if hasattr(self.panel, "_init_header_perf"):
                self.panel._init_header_perf()
            self.refresh()

        self.panel.work(op, done, lambda err: self.panel.feedback(str(err), True), commit=True)

    def _undo_latest_snapshot(self):
        self.panel.feedback(tr("Restoring previous recovery snapshot…", "正在还原上次自动备份快照…"))

        def op():
            return factory_defaults.restore_snapshot(None, reload_live=True)

        def done(res):
            self.panel.feedback(res["message"])
            try:
                self.panel.get_application().reload_theme()
            except Exception:
                pass
            if hasattr(self.panel, "_init_header_perf"):
                self.panel._init_header_perf()
            self.refresh()

        self.panel.work(op, done, lambda err: self.panel.feedback(str(err), True), commit=True)

    def _run_audit(self):
        self.panel.work(system_audit.run_audit, self._render_audit,
                        lambda err: self.panel.feedback(str(err), True))

    def _render_audit(self, audit: dict):
        self._last_audit = audit
        score = audit["score"]
        grade = audit["grade"]
        self.audit_score_badge.set_text(f"{score}/100 · {grade}")
        ctx = self.audit_score_badge.get_style_context()
        for cls in ("ok", "warn", "err", "info"):
            ctx.remove_class(cls)
        ctx.add_class("ok" if score >= 85 else ("warn" if score >= 70 else "err"))

        for child in self.audit_box.get_children():
            child.destroy()
        for item in audit["checks"]:
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            col._row_expand = True
            pack(col, wrap_label(f"[{item['layer']}]  {item['title']}", "control-label"))
            detail_txt = item["detail"] + (f"\n→ {item['fix_hint']}" if item.get("fix_hint") else "")
            pack(col, wrap_label(detail_txt, "hint"))
            st_lbl = {"ok": tr("PASS", "正常"), "warn": tr("NOTE", "建议"), "err": tr("ISSUE", "异常")}.get(item["status"], "INFO")
            pack(self.audit_box, data_row(col, status_badge(st_lbl, item["status"])))
        self.audit_box.show_all()

    def _copy_audit_report(self):
        if not self._last_audit:
            return
        report = system_audit.format_report(self._last_audit)
        self.panel.work(
            lambda: subprocess.run(["wl-copy"], input=report, text=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4, check=True),
            lambda _: self.panel.feedback(tr("System audit report copied to clipboard", "底层系统体检报告已复制到剪贴板")),
            lambda err: self.panel.feedback(str(err), True),
            commit=True,
        )

    def select_subtab(self, key: str | None):
        if key:
            self.subtabs.select(key, notify=True)

    def cycle_subtab(self, delta: int):
        self.subtabs.cycle(delta)

    def refresh(self):
        snaps = factory_defaults.list_snapshots()
        self.undo_btn.set_sensitive(bool(snaps))
        if snaps:
            latest = snaps[0]
            self.snap_summary.set_text(tr(
                f"{len(snaps)} recovery snapshots saved · Latest: {latest['id']} ({latest['created_at']})",
                f"已保存 {len(snaps)} 份恢复快照 · 最新：{latest['id']}（{latest['created_at']}）",
            ))
        else:
            self.snap_summary.set_text(tr(
                "No reset snapshots yet — one is created automatically before every default restore.",
                "暂无恢复快照；每次恢复默认配置前都会自动创建可撤销备份。",
            ))

        self._run_audit()

        for child in self.snapper_cleanup_box.get_children():
            child.destroy()
        cleanup_enabled = system_audit._unit_enabled("snapper-cleanup.timer", user=False)
        timeline_enabled = system_audit._unit_enabled("snapper-timeline.timer", user=False)
        pack(self.snapper_cleanup_box, data_row(
            wrap_label("snapper-cleanup.timer", "control-label"),
            status_badge(
                tr("Paired & enabled", "已联动启用") if cleanup_enabled else (
                    tr("Disabled (enable with timeline)", "未启用（建议与时间轴同开）") if timeline_enabled else tr("Not active", "未启用")
                ),
                "ok" if cleanup_enabled else ("warn" if timeline_enabled else "info"),
            ),
        ))
        self.snapper_cleanup_box.show_all()

        for child in self.restic_box.get_children():
            child.destroy()
        restic_active = system_audit._unit_enabled("selandia-restic-backup.timer", user=False) or system_audit._unit_enabled("selandia-restic-backup.timer", user=True)
        pack(self.restic_box, data_row(
            wrap_label("selandia-restic-backup.timer", "control-label"),
            status_badge(tr("Enabled", "定时运行中") if restic_active else tr("Not active", "未启用"),
                         "ok" if restic_active else "info"),
        ))
        self.restic_box.show_all()

        for child in self.kernel_box.get_children():
            child.destroy()
        running = platform.release()
        pack(self.kernel_box, data_row(
            wrap_label(tr("Running kernel", "当前运行内核"), "control-label"),
            status_badge(running, "ok"),
        ))
        boot = Path("/boot")
        imgs = sorted(p.name for p in boot.glob("vmlinuz-*")) if boot.is_dir() else []
        if not imgs and Path("/usr/lib/modules").is_dir():
            imgs = sorted(p.name for p in Path("/usr/lib/modules").iterdir() if p.is_dir())
        for name in imgs:
            pack(self.kernel_box, data_row(
                wrap_label(name, "control-label"),
                status_badge(tr("Installed", "可用"), "info"),
            ))
        self.kernel_box.show_all()
