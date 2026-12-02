"""Gaming page: GameMode, MangoHud, Gamescope upscaling, Proton/Wine environment,
Waydroid, and structured editors for gamemode.ini and Niri window-rules-games.kdl.
"""
from __future__ import annotations

import subprocess

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

import capability_registry
import config_files_backend as cfg_backend
import config_structured
from control_widgets import card_grid, data_row, grid_add, pack, setting_row, status_badge, style, wrap_label
import frontend_state
import gaming_backend
from i18n import tr
from omni_ui import (
    DependencyStrip,
    SubtabBar,
    bento_card,
    omni_action_grid,
    omni_combo,
    omni_segmented,
    omni_slider,
    omni_switch,
)
import panel_configs


class GamingPage(Gtk.Box):
    SUBTABS = (
        ("overlay", "Overlay & Scaling", "叠层与缩放"),
        ("proton", "Proton & Rules", "兼容层与窗口规则"),
        ("waydroid", "Waydroid", "Waydroid 安卓容器"),
    )

    def __init__(self, panel, *, installed_pkgs: set[str] | None = None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.panel = panel
        self._installed_pkgs = installed_pkgs
        self.controls: dict[str, object] = {}
        self._gm_orig_text = ""
        self._games_kdl_text = ""
        wide = getattr(panel, "panel_width", 1200) >= 1020

        self.dep_strip = None
        self.subtabs = SubtabBar(self.SUBTABS, lambda k: self.stack.set_visible_child_name(k))
        pack(self, self.subtabs)

        self.stack = Gtk.Stack()
        self.stack.set_hhomogeneous(False)
        self.stack.set_vhomogeneous(False)
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(120)
        pack(self, self.stack, True)

        self._wide = wide
        self._populate_tabs()

    def _populate_tabs(self):
        for child in self.stack.get_children():
            child.destroy()
        self.controls.clear()
        self.stack.add_named(self._build_overlay(self._wide), "overlay")
        self.stack.add_named(self._build_proton(self._wide), "proton")
        self.stack.add_named(self._build_waydroid(self._wide), "waydroid")
        self.stack.show_all()
        self.stack.set_visible_child_name(self.subtabs.current or "overlay")

    def rebuild_tabs(self):
        self._installed_pkgs = None
        self._populate_tabs()

    def _update_launch_preview(self, *_args):
        lbl = getattr(self, "launch_preview_lbl", None)
        if lbl is not None:
            lbl.set_text(gaming_backend.launch_command_preview(frontend_state.export_all(), installed_pkgs=self._installed_pkgs))

    def _build_overlay(self, wide: bool) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        grid = pack(page, card_grid(wide, 12))
        pkgs = self._installed_pkgs

        hud = bento_card(
            tr("GAMEMODE & MANGOHUD", "GameMode 与 MangoHud 叠层"),
            tr("Configures gamemoderun wrapper, MangoHud.conf metrics, FPS cap, and VSync",
               "配置 gamemoderun 启动包装、MangoHud.conf 监控指标、帧率上限与垂直同步"),
            icon_name="input-gaming-symbolic",
            live=True,
            requires=("gamemode", "mangohud"),
            any_of=True,
            installed_pkgs=pkgs,
            panel=self.panel,
            config_id="desk.gamemode",
        )
        r_gm, sw_gm = omni_switch(
            self.panel, "gaming.gamemode_auto",
            tr("Wrap games with gamemoderun", "启用 gamemoderun 启动包装"),
            tr("Adds gamemoderun to ~/.local/bin/selandia-game-run to raise CPU and I/O priority",
               "在 ~/.local/bin/selandia-game-run 中加入 gamemoderun 以提升调度与 I/O 优先级"),
            on_change=self._update_launch_preview, installed_pkgs=pkgs,
        )
        pack(hud, r_gm)
        self.controls["gaming.gamemode_auto"] = sw_gm

        r_mh, sw_mh = omni_switch(
            self.panel, "gaming.mangohud_enabled",
            tr("Enable MangoHud overlay", "启用 MangoHud 性能叠层"),
            tr("Writes MangoHud.conf and per-game runner flags without global Vulkan injection",
               "写入 MangoHud.conf 与单游戏运行环境，不注入全局桌面 Vulkan 进程"),
            on_change=self._update_launch_preview, installed_pkgs=pkgs,
        )
        pack(hud, r_mh)
        self.controls["gaming.mangohud_enabled"] = sw_mh

        r_pre, pre_btns = omni_segmented(
            self.panel, "gaming.mangohud_preset",
            tr("Overlay layout preset", "叠层显示预设"),
            [
                ("fps", tr("FPS Only", "仅帧率")),
                ("compact", tr("Compact", "精简横条")),
                ("full", tr("Full Metrics", "完整指标")),
            ],
            on_change=self._update_launch_preview, installed_pkgs=pkgs,
        )
        pack(hud, r_pre)
        self.controls["gaming.mangohud_preset"] = pre_btns

        r_pos, pos_cb = omni_combo(
            self.panel, "gaming.mangohud_position",
            tr("Overlay corner", "叠层显示位置"),
            [
                ("top-left", tr("Top Left", "左上角")),
                ("top-right", tr("Top Right", "右上角")),
                ("bottom-left", tr("Bottom Left", "左下角")),
                ("bottom-right", tr("Bottom Right", "右下角")),
            ],
            on_change=self._update_launch_preview, installed_pkgs=pkgs,
        )
        pack(hud, r_pos)
        self.controls["gaming.mangohud_position"] = pos_cb

        r_fps, fps_sl = omni_slider(
            self.panel, "gaming.fps_limit",
            tr("FPS limit (0 = unlimited)", "帧率上限（0 为不限）"),
            0, 240, 10, unit=" FPS", on_change=self._update_launch_preview, installed_pkgs=pkgs,
        )
        pack(hud, r_fps)
        self.controls["gaming.fps_limit"] = fps_sl

        r_vs, vs_cb = omni_combo(
            self.panel, "gaming.vsync_mode",
            tr("VSync mode", "垂直同步模式"),
            [
                ("adaptive", tr("Adaptive / VRR", "自适应（VRR）")),
                ("off", tr("Off / Mailbox (Lowest Latency)", "关闭 / Mailbox（最低延迟）")),
                ("on", tr("Strict VSync", "强制垂直同步")),
            ],
            on_change=self._update_launch_preview, installed_pkgs=pkgs,
        )
        pack(hud, r_vs)
        self.controls["gaming.vsync_mode"] = vs_cb
        grid_add(grid, hud)

        gs = bento_card(
            tr("GAMESCOPE & UPSCALING", "Gamescope 容器与分辨率缩放"),
            tr("Configures Gamescope wrapper flags (-F upscaler, sharpness, HDR) in selandia-game-run",
               "在 selandia-game-run 中配置 Gamescope 缩放算法、锐化强度与 HDR 输出参数"),
            icon_name="video-display-symbolic",
            live=True,
            requires=("gamescope",),
            installed_pkgs=pkgs,
            panel=self.panel,
        )
        r_gs, sw_gs = omni_switch(
            self.panel, "gaming.gamescope_enabled",
            tr("Launch games inside Gamescope", "通过 Gamescope 启动游戏"),
            on_change=self._update_launch_preview, installed_pkgs=pkgs,
        )
        pack(gs, r_gs)
        self.controls["gaming.gamescope_enabled"] = sw_gs

        r_up, up_btns = omni_segmented(
            self.panel, "gaming.gamescope_upscaler",
            tr("Upscaling filter", "分辨率缩放算法"),
            [
                ("xess", "Intel XeSS"),
                ("fsr", "AMD FSR"),
                ("nis", "NVIDIA NIS"),
                ("integer", tr("Integer", "整数点对点")),
                ("linear", tr("Linear", "线性")),
            ],
            tr("Sets SELANDIA_UPSCALER=xess for XeSS titles; passes -F fsr/nis/integer/linear to Gamescope",
               "选择 XeSS 时导出 SELANDIA_UPSCALER=xess；其余选项对应 Gamescope 的 -F 缩放滤镜"),
            on_change=self._update_launch_preview, installed_pkgs=pkgs,
        )
        pack(gs, r_up)
        self.controls["gaming.gamescope_upscaler"] = up_btns

        r_sh, sh_sl = omni_slider(
            self.panel, "gaming.gamescope_sharpness",
            tr("FSR / NIS sharpness", "FSR / NIS 锐化强度"),
            0, 20, 1, on_change=self._update_launch_preview, installed_pkgs=pkgs,
        )
        pack(gs, r_sh)
        self.controls["gaming.gamescope_sharpness"] = sh_sl

        r_hdr, sw_hdr = omni_switch(
            self.panel, "gaming.gamescope_hdr",
            tr("Enable HDR output (--hdr-enabled)", "启用 HDR 输出（--hdr-enabled）"),
            on_change=self._update_launch_preview, installed_pkgs=pkgs,
        )
        pack(gs, r_hdr)
        self.controls["gaming.gamescope_hdr"] = sw_hdr

        # Live Steam / Lutris launch wrapper preview strip
        wrap_box = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4), "dep-row")
        pack(wrap_box, wrap_label(tr("Steam / Lutris launch option: selandia-game-run %command%",
                                     "Steam / Lutris 启动参数：selandia-game-run %command%"), "hint"))
        self.launch_preview_lbl = pack(wrap_box, wrap_label(
            gaming_backend.launch_command_preview(frontend_state.export_all(), installed_pkgs=pkgs), "dep-pkg-name",
        ))
        self.launch_preview_lbl.set_selectable(True)
        copy_btn = style(Gtk.Button(label=tr("Copy Steam launch option", "复制 Steam 启动参数")), "small-button")
        copy_btn.connect("clicked", self._copy_launch_opt)
        pack(wrap_box, copy_btn)
        pack(gs, wrap_box)
        grid_add(grid, gs)

        # Structured GameMode Editor (§3.4 item 9)
        gm_card = bento_card(
            tr("GAMEMODE CONFIG (~/.config/gamemode.ini)", "GameMode 配置（~/.config/gamemode.ini）"),
            tr("Edits renice, I/O priority, softrealtime, and governors while preserving Selandia [custom] hooks",
               "编辑进程优先级、I/O 优先级、软实时与调频器，保留受管的 [custom] 启停钩子"),
            icon_name="preferences-system-symbolic",
            live=True,
            requires=("gamemode",),
            installed_pkgs=pkgs,
            panel=self.panel,
            config_id="desk.gamemode",
        )
        self.gm_renice = Gtk.SpinButton.new_with_range(-20, 19, 1)
        self.gm_renice.set_value(10)
        pack(gm_card, setting_row(tr("CPU renice priority", "CPU 调度优先级（renice）"), self.gm_renice))

        self.gm_ioprio = Gtk.SpinButton.new_with_range(0, 7, 1)
        self.gm_ioprio.set_value(0)
        pack(gm_card, setting_row(tr("I/O priority (0 = highest)", "I/O 优先级（0 最高）"), self.gm_ioprio))

        self.gm_softrealtime = Gtk.ComboBoxText()
        for opt in ("off", "auto", "on"):
            self.gm_softrealtime.append(opt, opt)
        self.gm_softrealtime.set_active_id("off")
        pack(gm_card, setting_row(tr("Soft realtime (softrealtime)", "软实时调度策略"), self.gm_softrealtime))

        self.gm_desiredgov = Gtk.ComboBoxText()
        self.gm_defaultgov = Gtk.ComboBoxText()
        for gov in ("powersave", "performance", "schedutil"):
            self.gm_desiredgov.append(gov, gov)
            self.gm_defaultgov.append(gov, gov)
        self.gm_desiredgov.set_active_id("powersave")
        self.gm_defaultgov.set_active_id("powersave")
        pack(gm_card, setting_row(tr("Game governor (desiredgov)", "游戏调频器（desiredgov）"), self.gm_desiredgov))
        pack(gm_card, setting_row(tr("Default governor (defaultgov)", "默认调频器（defaultgov）"), self.gm_defaultgov))

        self.gm_hooks_box = pack(gm_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4))
        gm_save_btn = style(Gtk.Button(label=tr("Review Diff & Save gamemode.ini", "对比差异并保存配置")), "accent-button")
        gm_save_btn.get_style_context().add_class("small-button")
        gm_save_btn.connect("clicked", lambda _: self._save_gamemode_structured())
        pack(gm_card, gm_save_btn)
        grid_add(grid, gm_card, full_width=True)
        self._load_gamemode_structured()
        return page

    def _load_gamemode_structured(self):
        raw = cfg_backend.read_config("desk.gamemode").get("content", "")
        self._gm_orig_text = raw
        parsed = config_structured.gamemode_parse(raw)
        self.gm_renice.set_value(int(parsed["renice"]))
        self.gm_ioprio.set_value(int(parsed["ioprio"]))
        self.gm_softrealtime.set_active_id(parsed["softrealtime"])
        self.gm_desiredgov.set_active_id(parsed["desiredgov"])
        self.gm_defaultgov.set_active_id(parsed["defaultgov"])
        for ch in self.gm_hooks_box.get_children():
            ch.destroy()
        managed = parsed.get("custom_managed_by_selandia", False)
        badge = status_badge(
            tr("Managed by Selandia", "由 Selandia 托管") if managed else tr("Custom hooks", "自定义钩子"),
            "ok" if managed else "info",
        )
        pack(self.gm_hooks_box, data_row(
            wrap_label(tr("[custom] start / end hooks (read-only)", "[custom] 启停联动钩子（只读）"), "control-label"),
            badge,
        ))
        if parsed.get("custom_start"):
            pack(self.gm_hooks_box, wrap_label(f"start={parsed['custom_start']}", "hint"))
        if parsed.get("custom_end"):
            pack(self.gm_hooks_box, wrap_label(f"end={parsed['custom_end']}", "hint"))
        self.gm_hooks_box.show_all()

    def _save_gamemode_structured(self):
        data = {
            "renice": self.gm_renice.get_value_as_int(),
            "ioprio": self.gm_ioprio.get_value_as_int(),
            "softrealtime": self.gm_softrealtime.get_active_id() or "off",
            "desiredgov": self.gm_desiredgov.get_active_id() or "powersave",
            "defaultgov": self.gm_defaultgov.get_active_id() or "powersave",
        }
        rendered = config_structured.gamemode_render(data, orig_text=self._gm_orig_text)
        panel_configs.open_config(self.panel, "desk.gamemode", show_diff=True, proposed_text=rendered)

    def _copy_launch_opt(self, *_args):
        cmd = "selandia-game-run %command%"
        self.panel.work(
            lambda: subprocess.run(["wl-copy"], input=cmd, text=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=True),
            lambda _: self.panel.feedback(tr("Copied: selandia-game-run %command%", "已复制：selandia-game-run %command%")),
            lambda err: self.panel.feedback(str(err), True),
            commit=True,
        )

    def _build_proton(self, wide: bool) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        grid = pack(page, card_grid(wide, 12))
        pkgs = self._installed_pkgs

        launchers = bento_card(
            tr("GAME LAUNCHERS & TOOLS", "已检测到的游戏平台与工具"),
            tr("Checks installation status and launches Steam, Lutris, or ProtonPlus",
               "检测本机 Steam、Lutris 与 ProtonPlus 安装状态并提供快捷启动"),
            icon_name="applications-games-symbolic", live=True, panel=self.panel,
        )
        for name, pkg, cmd in (("Steam", "steam", "steam"), ("Lutris", "lutris", "lutris"), ("ProtonPlus", "protonplus", "protonplus")):
            found = capability_registry.is_pkg_installed(pkg, installed_pkgs=pkgs)
            act = style(Gtk.Button(label=tr("Launch", "启动")), "small-button")
            act.set_sensitive(found)
            act.connect("clicked", lambda _b, c=cmd, ok=found: self.panel.launch_external([c]) if ok else None)
            pack(launchers, data_row(
                wrap_label(name, "control-label"),
                status_badge(tr("Installed", "已安装") if found else tr("Missing", "未安装"), "ok" if found else "warn"),
                act,
            ))
        grid_add(grid, launchers)

        wine = bento_card(
            tr("PROTON / WINE ENVIRONMENT FLAGS", "Proton / Wine 环境变量"),
            tr("Writes session flags to ~/.config/environment.d/92-selandia-gaming.conf and per-game flags to gaming-runner.env",
               "写入会话级 92-selandia-gaming.conf 与单游戏 gaming-runner.env 环境变量"),
            icon_name="preferences-system-symbolic",
            live=True,
            requires=("steam", "lutris", "wine"),
            any_of=True,
            installed_pkgs=pkgs,
            panel=self.panel,
        )
        pack(wine, omni_switch(self.panel, "gaming.wayland_driver", tr("Native Wayland Wine driver", "启用 Wine / Proton 原生 Wayland 驱动"),
                               tr("Sets PROTON_ENABLE_WAYLAND=1 in gaming-runner.env to bypass XWayland", "在 gaming-runner.env 中写入 PROTON_ENABLE_WAYLAND=1，跳过 XWayland"),
                               on_change=self._update_launch_preview, installed_pkgs=pkgs)[0])
        pack(wine, omni_switch(self.panel, "gaming.ntsync", tr("Kernel NTSync support (PROTON_USE_NTSYNC=1)", "启用内核 NTSync 同步（PROTON_USE_NTSYNC=1）"),
                               on_change=self._update_launch_preview, installed_pkgs=pkgs)[0])
        pack(wine, omni_switch(self.panel, "gaming.dxvk_async", tr("DXVK async shader compilation (DXVK_ASYNC=1)", "启用 DXVK 异步着色器编译（DXVK_ASYNC=1）"),
                               on_change=self._update_launch_preview, installed_pkgs=pkgs)[0])
        pack(wine, omni_switch(self.panel, "gaming.shader_precache", tr("Mesa Vulkan shader cache", "启用 Vulkan 着色器磁盘缓存"),
                               on_change=self._update_launch_preview, installed_pkgs=pkgs)[0])
        grid_add(grid, wine)

        # Structured Niri window-rules-games.kdl editor (§3.4 item 7)
        rules_card = bento_card(
            tr("NIRI GAME WINDOW RULES (conf/window-rules-games.kdl)", "Niri 游戏窗口规则（window-rules-games.kdl）"),
            tr("Manages per-rule fullscreen, floating, and VRR flags with diff review and niri validate",
               "管理游戏窗口的全屏、浮动与 VRR 规则，保存前经差异对比与配置校验"),
            icon_name="preferences-system-windows-symbolic",
            live=True,
            requires=("niri",),
            installed_pkgs=pkgs,
            panel=self.panel,
            config_id="niri.games",
        )
        self.game_rules_list = pack(rules_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))

        add_box = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6), "dep-row")
        pack(add_box, wrap_label(tr("Add game window rule", "新增游戏窗口规则"), "control-label"))
        form_row = pack(add_box, Gtk.Box(spacing=6))
        self.rule_app_entry = pack(form_row, Gtk.Entry(), True)
        self.rule_app_entry.set_placeholder_text(tr("app-id regex (e.g. ^steam_app_123$)", "app-id 正则（如 ^steam_app_123$）"))
        self.rule_title_entry = pack(form_row, Gtk.Entry(), True)
        self.rule_title_entry.set_placeholder_text(tr("title regex (optional)", "窗口标题正则（可选）"))

        opts_row = pack(add_box, Gtk.Box(spacing=10))
        self.rule_fs_chk = Gtk.CheckButton.new_with_label(tr("Fullscreen", "自动全屏"))
        self.rule_fs_chk.set_active(True)
        pack(opts_row, self.rule_fs_chk)
        self.rule_vrr_chk = Gtk.CheckButton.new_with_label(tr("Enable VRR", "启用 VRR"))
        self.rule_vrr_chk.set_active(True)
        pack(opts_row, self.rule_vrr_chk)
        add_btn = style(Gtk.Button(label=tr("Review Diff & Add Rule", "对比差异并添加")), "accent-button")
        add_btn.get_style_context().add_class("small-button")
        add_btn.connect("clicked", lambda _: self._add_game_rule())
        pack(opts_row, add_btn)
        pack(rules_card, add_box)
        grid_add(grid, rules_card, full_width=True)
        self._load_game_rules()
        return page

    def _load_game_rules(self):
        raw = cfg_backend.read_config("niri.games").get("content", "")
        self._games_kdl_text = raw
        rules = config_structured.games_rules_parse(raw)
        for ch in self.game_rules_list.get_children():
            ch.destroy()
        for rule in rules:
            idx = rule["index"]
            match_desc = " | ".join(
                " ".join(f"{k}={v}" for k, v in m.items()) for m in rule["matches"]
            ) or tr("Unconditional rule", "通用规则")
            title_txt = rule["comment"] or f"Rule #{idx + 1}"
            left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            pack(left, wrap_label(f"#{idx + 1} · {title_txt}", "control-label"))
            pack(left, wrap_label(match_desc, "hint"))

            chips = Gtk.Box(spacing=4)
            if rule["open_fullscreen"]:
                pack(chips, status_badge(tr("FS", "全屏"), "info"))
            if rule["open_floating"]:
                pack(chips, status_badge(tr("FLOAT", "浮动"), "warn"))
            vrr_sw = Gtk.Switch()
            vrr_sw.set_active(bool(rule["variable_refresh_rate"]))
            vrr_sw.set_valign(Gtk.Align.CENTER)
            vrr_sw.set_tooltip_text(tr("Toggle variable-refresh-rate for this rule", "切换该规则的 VRR 开关"))
            vrr_sw.connect("state-set", lambda _w, flag, i=idx: (self._toggle_rule_vrr(i, bool(flag)), False)[1])
            pack(chips, wrap_label("VRR", "hint"))
            pack(chips, vrr_sw)
            pack(self.game_rules_list, data_row(left, chips))
        self.game_rules_list.show_all()

    def _toggle_rule_vrr(self, rule_index: int, enabled: bool):
        try:
            rendered = config_structured.games_rules_set_vrr(self._games_kdl_text, rule_index, enabled)
            panel_configs.open_config(self.panel, "niri.games", show_diff=True, proposed_text=rendered)
        except Exception as err:
            self.panel.feedback(str(err), True)

    def _add_game_rule(self):
        app_id = self.rule_app_entry.get_text().strip()
        title = self.rule_title_entry.get_text().strip()
        if not app_id and not title:
            self.panel.feedback(tr("Enter an app-id or title regex first", "请先填写 app-id 或窗口标题正则"), True)
            return
        try:
            rendered = config_structured.games_rules_add_rule(
                self._games_kdl_text,
                app_id=app_id,
                title=title,
                open_fullscreen=self.rule_fs_chk.get_active(),
                variable_refresh_rate=self.rule_vrr_chk.get_active(),
            )
            panel_configs.open_config(self.panel, "niri.games", show_diff=True, proposed_text=rendered)
        except Exception as err:
            self.panel.feedback(str(err), True)

    def _build_waydroid(self, wide: bool) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        grid = pack(page, card_grid(wide, 12))
        pkgs = self._installed_pkgs

        wd = bento_card(
            tr("WAYDROID CONTAINER", "Waydroid 安卓容器"),
            tr("Configures Waydroid multi-window property, clipboard sync check, and session controls",
               "配置 Waydroid 多窗口属性、剪贴板同步状态与容器会话启停"),
            icon_name="phone-symbolic",
            live=True,
            requires=("waydroid",),
            installed_pkgs=pkgs,
            panel=self.panel,
        )
        r_mw, sw_mw = omni_switch(self.panel, "gaming.waydroid_multiwindow",
                                  tr("Multi-window mode (persist.waydroid.multi_windows)", "多窗口模式（persist.waydroid.multi_windows）"),
                                  installed_pkgs=pkgs)
        pack(wd, r_mw)
        self.controls["gaming.waydroid_multiwindow"] = sw_mw
        pack(wd, omni_switch(self.panel, "gaming.waydroid_clipboard",
                             tr("Clipboard sync (python-pyclip + wl-clipboard)", "与容器共享剪贴板（需 python-pyclip）"),
                             installed_pkgs=pkgs)[0])
        pack(wd, omni_action_grid([
            (tr("Start Waydroid UI", "启动 Waydroid 界面"), "media-playback-start-symbolic",
             lambda: self.panel.launch_external(["waydroid", "show-full-ui"]), ("waydroid",)),
            (tr("Stop Waydroid session", "停止 Waydroid 会话"), "media-playback-stop-symbolic",
             lambda: self.panel.launch_external(["waydroid", "session", "stop"]), ("waydroid",)),
        ], installed_pkgs=pkgs))
        grid_add(grid, wd, full_width=True)
        return page

    def select_subtab(self, key: str | None):
        if key:
            self.subtabs.select(key, notify=True)

    def cycle_subtab(self, delta: int):
        self.subtabs.cycle(delta)

    def refresh(self):
        self._update_launch_preview()
        self._load_gamemode_structured()
        self._load_game_rules()
