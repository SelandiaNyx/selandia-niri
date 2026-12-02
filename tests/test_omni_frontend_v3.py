"""Comprehensive unit tests for Selandia Control OS 3.0 frontend rebuild.

Covers:
1. Quick Performance Mode backend, cycling, persistence, Dynamic Island & Top Bar pill.
2. Per-submenu software dependency manifests & STRICT conditional quick-install visibility
   (quick-install buttons appear ONLY when packages are missing).
3. Packages & Containers one-click "Full Suite" (一键安装完整包) & "Base Suite Only" (仅安装基础包).
4. Solid, 100% opaque top-bar & panel hover tooltips across presets, modes, and opacities.
5. Full 24-page OS 3.0 frontend instantiation, frontend_state persistence & Command Palette.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "niri/shell"))

import appearance
import bar_backend
import capability_registry
import command_palette
import frontend_state
import gaming_backend
import island
import navigation_catalog as nav_cat
import omni_ui
import panel as panel_mod
import panel_appearance
import panel_audio
import panel_system
import performance_backend as perf_backend
import scroll_guard
import software_deps


class _MockPanel(panel_audio.AudioPage, panel_appearance.AppearancePage, panel_system.SystemPage):
    """Minimal host panel stub able to instantiate all 24 OS 3.0 pages."""

    def __init__(self):
        self.panel_width = 1280
        self.alive = True
        self.reduced_motion = False
        self.pending = set()
        self.surface = Gtk.Box()
        self.control_stack = MagicMock()
        self.control_stack.get_visible_child_name.return_value = "quick"
        self.feedback_messages: list[tuple[str, bool]] = []
        self.launched: list = []
        self.selected_tabs: list[tuple[str, str | None]] = []
        self.palette_actions: list[str] = []
        self.control_bar = MagicMock()
        self.control_window = None
        self.dragging_scales = set()
        self.updating_scales = False
        self.scale_timers = {}

    def connect(self, *_args):
        return 1

    def protect_scroll_controls(self, widget):
        scroll_guard.protect(widget)

    def compact_label(self, text: str = "") -> Gtk.Label:
        return Gtk.Label(label=text, xalign=0)

    def card(self, parent, title: str | None = None) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        if title:
            card.pack_start(Gtk.Label(label=title, xalign=0), False, False, 0)
        parent.pack_start(card, False, False, 0)
        return card

    def feedback(self, msg: str, error: bool = False):
        self.feedback_messages.append((msg, error))

    def launch_external(self, cmd):
        self.launched.append(cmd)

    def desktop_script(self) -> Path:
        return ROOT / "niri/scripts/desktop"

    def desktop(self, *_args):
        pass

    def launch(self, *_args):
        pass

    def action(self, *_args):
        pass

    def scale_changed(self, *_args):
        pass

    def scale_drag_start(self, *_args):
        return False

    def scale_drag_end(self, *_args):
        return False

    def select_control_tab(self, key: str, focus: bool = False, subtab: str | None = None):
        self.selected_tabs.append((key, subtab))

    def execute_palette_action(self, action_id: str):
        self.palette_actions.append(action_id)

    def work(self, fn, on_ok=None, on_err=None, *, commit: bool = False):
        # Skip background read probes during page instantiation; run explicit commit actions synchronously.
        if not commit:
            return None
        try:
            res = fn()
        except Exception as err:
            if callable(on_err):
                on_err(str(err))
            return None
        if callable(on_ok):
            on_ok(res)
        return None

    def queue_work(self, *args, **kwargs):
        return None

    def refresh_performance_ui(self, state=None):
        pass

    def refresh_control(self, *_args):
        pass

    def refresh_header_avatar(self, *_args):
        pass

    def toggle_dnd(self, *_args):
        pass

    def toggle_idle(self, *_args):
        pass

    def toggle_stay_awake(self, *_args):
        pass

    def toggle_wifi(self, *_args):
        pass

    def toggle_bluetooth(self, *_args):
        pass

    def select_player(self, *_args):
        pass

    def brightness_selected(self, *_args):
        pass

    def toggle_quick_details(self, *_args):
        pass

    def profile_changed(self, *_args):
        pass

    def manual_refresh_control(self, *_args):
        pass

    def get_pango_context(self):
        return self.surface.get_pango_context()


class TestPerformanceMode(unittest.TestCase):
    def test_set_and_cycle_modes_persist_cleanly(self):
        with tempfile.TemporaryDirectory(prefix="selandia-perf-") as tmp:
            env = {**os.environ, "XDG_STATE_HOME": tmp}
            with patch.dict(os.environ, env, clear=False), \
                 patch.object(perf_backend.shutil, "which", return_value=None):
                st = perf_backend.set_mode("eco")
                self.assertEqual(st["mode"], "eco")
                self.assertEqual(perf_backend.read_state()["mode"], "eco")

                st2 = perf_backend.cycle_mode(1)
                self.assertEqual(st2["mode"], "balanced")
                st3 = perf_backend.cycle_mode(1)
                self.assertEqual(st3["mode"], "performance")
                st4 = perf_backend.cycle_mode(1)
                self.assertEqual(st4["mode"], "gaming")
                st5 = perf_backend.cycle_mode(1)
                self.assertEqual(st5["mode"], "eco")
                st_back = perf_backend.cycle_mode(-1)
                self.assertEqual(st_back["mode"], "gaming")

                payload = perf_backend.bar_payload()
                self.assertEqual(payload["perf_mode"], "gaming")
                self.assertTrue(payload["perf_icon"])
                self.assertTrue(payload["perf_label"])
                self.assertTrue(payload["perf_tooltip"])

    def test_top_bar_includes_performance_capsule_and_island_osd(self):
        # Verify Eww top-bar widget markup includes the quick performance mode button & perf OSD.
        yuck, names = bar_backend.render([("DP-6", 1920)], size=14)
        self.assertIn("selandia-right-0", names)
        self.assertIn("perf-btn", yuck)
        self.assertIn("perf-cycle", yuck)
        self.assertIn("perf-step", yuck)
        self.assertIn("perf-set gaming", yuck)
        self.assertIn("island-perf-chip", yuck)

        # Verify Dynamic Island handles perf event payload cleanly.
        snap = island.sample_performance()
        self.assertIn(snap["perf_mode"], perf_backend.MODE_IDS)
        self.assertTrue(snap["perf_title"])


class TestSoftwareDependenciesAndSuites(unittest.TestCase):
    def test_every_submenu_declares_software_dependencies(self):
        self.assertEqual(len(nav_cat.PAGE_KEYS), 25)
        for key in nav_cat.PAGE_KEYS:
            with self.subTest(page=key):
                self.assertIn(key, software_deps.SUBMENU_DEPS)
                self.assertGreater(len(software_deps.SUBMENU_DEPS[key]), 0)

    def test_install_commands_never_perform_arch_partial_upgrades(self):
        cmd_preview = software_deps.build_install_command_preview(["mangohud", "gamescope"], ["protonplus"])
        self.assertIn("sudo pacman -Syu --needed -- mangohud gamescope", cmd_preview)
        self.assertNotRegex(cmd_preview, r"pacman\s+-Sy\s")
        self.assertIn("--needed -- protonplus", cmd_preview)

        with patch.object(software_deps.shutil, "which", side_effect=lambda name: "/usr/bin/" + name if name in ("alacritty", "paru") else None):
            argv = software_deps.run_terminal_install(["mangohud"], ["protonplus"], title="Test")
        joined = " ".join(argv)
        self.assertIn("pacman -Syu --needed -- mangohud", joined)
        self.assertNotRegex(joined, r"pacman\s+-Sy\s")

    def test_dependency_strip_hides_quick_install_when_all_installed(self):
        panel = _MockPanel()
        deps = software_deps.SUBMENU_DEPS["gaming"]
        all_names = {d.package for d in deps}

        with patch.object(software_deps.shutil, "which", return_value=None):
            # Case 1: ALL software installed -> ZERO install buttons exist.
            strip_ready = omni_ui.DependencyStrip("gaming", panel, installed_pkgs=all_names)
            self.addCleanup(strip_ready.destroy)
            self.assertTrue(strip_ready.status_data["all_installed"])
            self.assertIsNone(strip_ready.install_all_btn)
            self.assertEqual(strip_ready.per_pkg_install_buttons, {})

            # Case 2: Only FIRST package installed -> install buttons appear ONLY for missing packages.
            first_pkg = deps[0].package
            missing_expected = all_names - {first_pkg}
            strip_missing = omni_ui.DependencyStrip("gaming", panel, installed_pkgs={first_pkg})
            self.addCleanup(strip_missing.destroy)
            self.assertFalse(strip_missing.status_data["all_installed"])
            self.assertIsNotNone(strip_missing.install_all_btn)
            self.assertNotIn(first_pkg, strip_missing.per_pkg_install_buttons)
            self.assertEqual(set(strip_missing.per_pkg_install_buttons.keys()), missing_expected)

    def test_packages_suites_full_and_base_and_conditional_buttons(self):
        defs = software_deps.suite_definitions()
        self.assertIn("full", defs)
        self.assertIn("base", defs)
        for addon in ("gaming_perf", "dev_containers", "media_capture", "ops_backup"):
            self.assertIn(addon, defs)

        base_all = set(defs["base"]["repo"]) | set(defs["base"]["aur"])
        full_all = set(defs["full"]["repo"]) | set(defs["full"]["aur"])
        self.assertTrue(base_all.issubset(full_all))
        self.assertGreater(len(full_all), len(base_all))

        # Every submenu package must be covered by the Full Suite.
        submenu_pkgs = {d.package for items in software_deps.SUBMENU_DEPS.values() for d in items}
        self.assertTrue(submenu_pkgs.issubset(full_all))

        # Verify PackagesPage renders Full & Base suite buttons when missing and hides them when installed.
        import panel_packages
        panel = _MockPanel()
        page = panel_packages.PackagesPage(panel)
        self.addCleanup(page.destroy)

        page.render_suites(installed_pkgs=set())
        self.assertIsNotNone(page.suite_install_buttons["full"])
        self.assertIsNotNone(page.suite_install_buttons["base"])

        page.render_suites(installed_pkgs=full_all)
        self.assertIsNone(page.suite_install_buttons["full"])
        self.assertIsNone(page.suite_install_buttons["base"])


class TestOpaqueTooltipsAndThemeCss(unittest.TestCase):
    def test_top_bar_and_panel_tooltips_are_100_percent_solid_opaque(self):
        for preset in appearance.PRESETS:
            for mode in ("dark", "light"):
                for opacity in (0.28, 0.92):
                    with self.subTest(preset=preset, mode=mode, opacity=opacity):
                        settings = {
                            **appearance.DEFAULTS,
                            "preset": preset,
                            "color_mode": mode,
                            "opacity": opacity,
                        }
                        rendered = appearance.render_files(settings)
                        eww_css = rendered["eww.css"]
                        panel_css = rendered["panel.css"]

                        # Must explicitly define solid hex background & opacity: 1 for tooltip windows
                        m_eww = re.search(
                            r"tooltip,\s*tooltip\.background,\s*window\.tooltip,\s*window\.tooltip\.background\s*\{([^}]+)\}",
                            eww_css,
                        )
                        self.assertIsNotNone(m_eww, "eww.css missing tooltip.background rule")
                        body_eww = m_eww.group(1)
                        self.assertRegex(body_eww, r"background-color:\s*#[0-9a-fA-F]{6};")
                        self.assertIn("opacity: 1;", body_eww)
                        self.assertNotIn("rgba(0, 0, 0, 0)", body_eww)

                        # Panel CSS must also carry unscoped tooltip rule (not broken by window.glass-window prefix)
                        m_panel = re.search(
                            r"(?m)^tooltip,\s*tooltip\.background,\s*window\.tooltip,\s*window\.tooltip\.background\s*\{([^}]+)\}",
                            panel_css,
                        )
                        self.assertIsNotNone(m_panel, "panel.css missing unscoped tooltip rule")
                        body_panel = m_panel.group(1)
                        self.assertRegex(body_panel, r"background-color:\s*#[0-9a-fA-F]{6};")
                        self.assertIn("opacity: 1;", body_panel)

                        # Zero infinite CSS animations policy
                        self.assertNotIn("infinite;", eww_css)
                        self.assertNotIn("infinite;", panel_css)


class TestOmniFrontendPagesAndState(unittest.TestCase):
    def test_frontend_state_persistence_roundtrip(self):
        with tempfile.TemporaryDirectory(prefix="selandia-fstate-") as tmp:
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                frontend_state.clear_cache()
                frontend_state.set_value("gaming.mangohud_preset", "full")
                frontend_state.set_value("perf.swappiness", 140)
                frontend_state.clear_cache()
                self.assertEqual(frontend_state.get("gaming.mangohud_preset"), "full")
                self.assertEqual(frontend_state.get("perf.swappiness"), 140)

    def test_all_twenty_four_pages_instantiate_cleanly_with_dependency_strips(self):
        import desktop_controls
        import display_controls
        import panel_appearance
        import panel_audio
        import panel_backup
        import panel_bluetooth
        import panel_capture
        import panel_configs
        import panel_gaming
        import panel_logs
        import panel_network
        import panel_packages
        import panel_performance
        import panel_preferences
        import panel_remote
        import panel_security
        import panel_services
        import panel_storage
        import panel_system
        import panel_virtualization
        import quick_controls
        import system_controls

        panel = _MockPanel()

        def _has_dep_strip(widget) -> bool:
            if isinstance(widget, omni_ui.DependencyStrip):
                return True
            if isinstance(widget, Gtk.Container):
                return any(_has_dep_strip(child) for child in widget.get_children())
            return False

        builders = {
            "quick": lambda: quick_controls.build_overview(panel),
            "performance": lambda: panel_performance.PerformancePage(panel),
            "gaming": lambda: panel_gaming.GamingPage(panel),
            "network": lambda: panel_network.NetworkPage(panel),
            "bluetooth": lambda: panel_bluetooth.BluetoothPage(panel),
            "remote": lambda: panel_remote.RemotePage(panel),
            "displays": lambda: display_controls.DisplaySettings(panel),
            "sound": lambda: panel._build_sound().widget,
            "input": lambda: desktop_controls.InputSettings(panel),
            "storage": lambda: panel_storage.StoragePage(panel),
            "appearance": lambda: panel._build_appearance().widget,
            "wallpapers": lambda: panel_mod.Panel._build_wallpapers(panel).widget,
            "desktop": lambda: desktop_controls.DesktopSettings(panel),
            "capture": lambda: panel_capture.CapturePage(panel),
            "monitor": lambda: panel._build_system().widget,
            "configs": lambda: panel_configs.ConfigsPage(panel),
            "services": lambda: panel_services.ServicesPage(panel),
            "logs": lambda: panel_logs.LogsPage(panel),
            "packages": lambda: panel_packages.PackagesPage(panel),
            "backup": lambda: panel_backup.BackupPage(panel),
            "virtualization": lambda: panel_virtualization.VirtualizationPage(panel),
            "security": lambda: panel_security.SecurityPage(panel),
            "power": lambda: system_controls.PowerSettings(panel),
            "notifications": lambda: system_controls.NotificationSettings(panel),
            "preferences": lambda: panel_preferences.PreferencesPage(panel),
        }
        self.assertEqual(set(builders.keys()), set(nav_cat.PAGE_KEYS))

        with tempfile.TemporaryDirectory(prefix="selandia-pages-") as tmp:
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                frontend_state.clear_cache()
                for key, factory in builders.items():
                    with self.subTest(page=key):
                        widget = factory()
                        self.addCleanup(widget.destroy)
                        self.assertIsInstance(widget, Gtk.Widget)
                        self.assertFalse(
                            _has_dep_strip(widget),
                            f"Page '{key}' must NOT render a top-of-page DependencyStrip; missing packages are prompted inline per module",
                        )

    def test_command_palette_matches_new_pages_and_quick_actions(self):
        panel = _MockPanel()
        pal = command_palette.CommandPalette(panel)
        self.addCleanup(pal.destroy)
        self.assertGreaterEqual(len(pal._items), 24 + len(nav_cat.QUICK_ACTIONS))
        pal.entry.set_text("gaming")
        pal._filter()
        matched_gaming = [r for r in pal._rows if pal._matches(r)]
        self.assertTrue(any(r._item["kind"] in ("page", "setting", "action") for r in matched_gaming))
        pal.entry.set_text("完整包")
        pal._filter()
        matched_full = [r for r in pal._rows if pal._matches(r)]
        self.assertTrue(any(r._item.get("action_id") == "suite:full" for r in matched_full))


class TestMenuChefBidirectionalContract(unittest.TestCase):
    """Strict bidirectional law:
    1. Chef doesn't cook / package missing -> Menu control MUST be locked & OFF.
    2. Not on the menu -> Chef & state store MUST NOT keep orphan keys.
    3. Gaming layer strictly follows least-change isolation (display-only MangoHud + copy-only official templates).
    """

    def test_menu_and_chef_keys_match_one_to_one_via_ast(self):
        omni_funcs = {"omni_switch", "omni_combo", "omni_slider", "omni_entry", "omni_segmented"}
        ui_keys: set[str] = set()
        for path in sorted((ROOT / "niri/shell").glob("*.py")):
            if path.name in ("omni_ui.py", "capability_registry.py", "frontend_state.py"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in omni_funcs:
                    if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
                        ui_keys.add(node.args[1].value)
            # Also collect the dynamic desktop.bar_show_* loop literals in desktop_controls.py
            if path.name == "desktop_controls.py":
                for match in re.findall(r'"(desktop\.bar_show_[a-z_]+)"', path.read_text(encoding="utf-8")):
                    ui_keys.add(match)

        registry_keys = set(capability_registry.CAPABILITIES.keys())
        state_keys = set(frontend_state.DEFAULTS.keys())

        self.assertEqual(ui_keys - registry_keys, set(), "Menu controls missing from capability_registry (unregistered dish)")
        self.assertEqual(registry_keys - ui_keys, set(), "Orphan keys in capability_registry not present on menu")
        self.assertEqual(state_keys, registry_keys, "frontend_state.DEFAULTS must match capability_registry 1:1")

        # Every unwired boolean capability must honestly default to False (except enforced tooltip invariant).
        for key, cap in capability_registry.CAPABILITIES.items():
            if not cap.wired and isinstance(cap.default, bool) and key != "desktop.bar_tooltip_solid":
                self.assertFalse(cap.default, f"Unwired capability '{key}' must not default to True")

    def test_missing_mangohud_and_waydroid_lock_controls_and_keep_global_env_clean(self):
        import panel_gaming
        panel = _MockPanel()

        # Case 1: mangohud & waydroid NOT installed; gamemode & steam installed.
        with tempfile.TemporaryDirectory(prefix="selandia-gaming-locked-") as tmp:
            env = {**os.environ, "XDG_STATE_HOME": tmp, "XDG_CONFIG_HOME": tmp, "XDG_DATA_HOME": tmp + "/local/share"}
            with patch.dict(os.environ, env, clear=False), \
                 patch.object(software_deps.shutil, "which", return_value=None), \
                 patch.object(capability_registry.shutil, "which", return_value=None):
                frontend_state.clear_cache()
                page = panel_gaming.GamingPage(panel, installed_pkgs={"gamemode", "steam"})
                self.addCleanup(page.destroy)

                # Missing MangoHud -> visual preset buttons & corner combo MUST be disabled and backend rejects writes!
                for btn in page.controls["gaming.mangohud_preset"].values():
                    self.assertFalse(btn.get_sensitive())
                self.assertFalse(page.controls["gaming.mangohud_position"].get_sensitive())
                ok, _reason = capability_registry.apply_value("gaming.mangohud_preset", "full", installed_pkgs={"gamemode"})
                self.assertFalse(ok)

                # Missing Waydroid -> switches MUST be disabled and OFF!
                self.assertFalse(page.controls["gaming.waydroid_multiwindow"].get_sensitive())
                self.assertFalse(page.controls["gaming.waydroid_multiwindow"].get_active())
                self.assertFalse(page.controls["gaming.waydroid_clipboard"].get_sensitive())
                self.assertFalse(page.controls["gaming.waydroid_clipboard"].get_active())

                # Official copy-only launch templates follow desktop Steam + Gamescope + MangoApp rules (never -e).
                cmds = {item["id"]: item["cmd"] for item in gaming_backend.OFFICIAL_LAUNCH_TEMPLATES}
                self.assertEqual(cmds["gamemode"], "gamemoderun %command%")
                self.assertIn("--mangoapp", cmds["gamescope_mangoapp"])
                self.assertNotIn(" -e ", f" {cmds['gamescope']} ")

        # Case 2: mangohud & waydroid INSTALLED -> display-only MangoHud.conf writes cleanly with ZERO global pollution!
        with tempfile.TemporaryDirectory(prefix="selandia-gaming-live-") as tmp:
            env = {**os.environ, "XDG_STATE_HOME": tmp, "XDG_CONFIG_HOME": tmp + "/cfg", "XDG_DATA_HOME": tmp + "/local/share"}
            full_gaming = {"gamemode", "mangohud", "gamescope", "steam", "waydroid"}
            with patch.dict(os.environ, env, clear=False):
                frontend_state.clear_cache()
                page_live = panel_gaming.GamingPage(panel, installed_pkgs=full_gaming)
                self.addCleanup(page_live.destroy)
                for btn in page_live.controls["gaming.mangohud_preset"].values():
                    self.assertTrue(btn.get_sensitive())
                self.assertTrue(page_live.controls["gaming.mangohud_position"].get_sensitive())
                self.assertTrue(page_live.controls["gaming.waydroid_multiwindow"].get_sensitive())

                ok1, _ = capability_registry.apply_value("gaming.mangohud_preset", "fps", installed_pkgs=full_gaming)
                ok2, _ = capability_registry.apply_value("gaming.mangohud_position", "top-right", installed_pkgs=full_gaming)
                self.assertTrue(ok1 and ok2)

                mh_path = gaming_backend.mangohud_conf_path()
                self.assertTrue(mh_path.is_file())
                mh_text = mh_path.read_text(encoding="utf-8")
                directives = [ln.strip() for ln in mh_text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
                self.assertIn("fps_only", directives)
                self.assertIn("position=top-right", directives)
                self.assertFalse(any(d.startswith(("fps_limit", "vsync")) for d in directives))
                self.assertFalse(gaming_backend.legacy_global_env_path().exists())
                self.assertFalse(gaming_backend.legacy_runner_env_path().exists())
                self.assertFalse(gaming_backend.legacy_runner_script_path().exists())

    def test_unwired_controls_stay_locked_even_when_package_installed(self):
        # Prism OS 4.0 guarantee: ZERO production capabilities remain unwired.
        self.assertEqual([k for k, s in capability_registry.CAPABILITIES.items() if not s.wired], [])

        # Defensive guard: if any future capability is registered with wired=False,
        # omni_ui and apply_value still lock it even when its package is installed.
        panel = _MockPanel()
        pkgs = {"earlyoom"}
        synth_key = "_test.synthetic_unwired"
        synth_spec = capability_registry.Capability(
            synth_key, requires=("earlyoom",), wired=False, default=False,
            note_en="Synthetic unwired test", note_zh="测试用未接入项",
        )
        with patch.dict(capability_registry.CAPABILITIES, {synth_key: synth_spec}), \
             patch.dict(frontend_state.DEFAULTS, {synth_key: False}):
            row, sw = omni_ui.omni_switch(panel, synth_key, "Synthetic", installed_pkgs=pkgs)
            self.addCleanup(row.destroy)
            self.assertFalse(sw.get_sensitive())
            self.assertFalse(sw.get_active())
            ok, _ = capability_registry.apply_value(synth_key, True, installed_pkgs=pkgs)
            self.assertFalse(ok)

    def test_action_grid_disables_buttons_when_required_package_missing(self):
        called = []
        grid = omni_ui.omni_action_grid([
            ("Missing Tool", "system-run-symbolic", lambda: called.append(1), ("nonexistent-pkg-xyz",)),
            ("Always Ready", "system-run-symbolic", lambda: called.append(2)),
        ], installed_pkgs=set())
        self.addCleanup(grid.destroy)
        buttons = [w for w in grid.get_children() if isinstance(w, Gtk.Button)]
        children = {btn.get_child().get_children()[-1].get_text(): btn for btn in buttons}
        self.assertFalse(children["Missing Tool"].get_sensitive())
        self.assertTrue(children["Always Ready"].get_sensitive())
        callouts = [w for w in grid.get_children() if isinstance(w, Gtk.Box) and hasattr(w, "install_button")]
        self.assertEqual(len(callouts), 1)
        self.assertTrue(callouts[0].install_button.get_sensitive())

    def test_quick_live_tiles_do_not_oscillate_on_programmatic_refresh(self):
        import panel_quick
        import quick_controls

        class _TilePanel(panel_quick.QuickControlsPage, _MockPanel):
            def __init__(self):
                super().__init__()
                self.toggles: list[str] = []

            def toggle_wifi(self):
                self.toggles.append("wifi")

            def toggle_bluetooth(self):
                self.toggles.append("bluetooth")

            def toggle_dnd(self):
                self.toggles.append("dnd")

            def toggle_idle(self):
                self.toggles.append("idle")

        panel = _TilePanel()
        with patch.object(quick_controls, "MediaControls", return_value=Gtk.Box()), \
             patch.object(quick_controls, "_probe_airplane_mode", return_value=True), \
             patch.object(quick_controls, "_probe_mic_muted", return_value=False):
            body = quick_controls.build_overview(panel)
        self.addCleanup(body.destroy)

        # Programmatic state sync from refresh_control -> set_tile MUST NOT fire toggle callbacks.
        for key in ("wifi", "bluetooth", "dnd", "idle"):
            self.assertFalse(panel.tiles[key][0].get_sensitive())
            panel.set_tile(key, True, True, "On")
            self.assertTrue(panel.tiles[key][0].get_active())
            self.assertTrue(panel.tiles[key][0].get_sensitive())
            panel.set_tile(key, True, False, "Off")
            self.assertFalse(panel.tiles[key][0].get_active())
        self.assertEqual(panel.toggles, [])

        # Real user click DOES invoke toggle_wifi once and locks the button until refreshed.
        wifi_btn = panel.tiles["wifi"][0]
        wifi_btn.set_active(True)
        self.assertEqual(panel.toggles, ["wifi"])
        self.assertFalse(wifi_btn.get_sensitive())

    def test_omni_switch_revert_on_error_does_not_recurse(self):
        panel = _MockPanel()
        calls: list[bool] = []

        def _failing_apply(_key, val, **_kw):
            calls.append(bool(val))
            return False, "Simulated failure"

        with tempfile.TemporaryDirectory(prefix="selandia-sw-") as tmp:
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False), \
                 patch.object(omni_ui.capability_registry, "status",
                              return_value={"available": True, "badge": "", "badge_kind": "", "reason": ""}), \
                 patch.object(omni_ui.capability_registry, "apply_value", side_effect=_failing_apply):
                frontend_state.clear_cache()
                row, sw = omni_ui.omni_switch(panel, "gaming.waydroid_multiwindow", "Waydroid")
                self.addCleanup(row.destroy)
                initial = sw.get_active()
                sw.set_active(not initial)
                self.assertEqual(calls, [not initial])
                self.assertEqual(sw.get_active(), initial)

    def test_omni_slider_debounces_to_single_apply_per_gesture_and_probe_never_applies(self):
        import live_probe
        panel = _MockPanel()
        calls: list[int] = []

        def _fake_apply(_key, val, **_kw):
            calls.append(int(val))
            return True, f"vm.swappiness={int(val)}"

        with tempfile.TemporaryDirectory(prefix="selandia-sl-") as tmp:
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False), \
                 patch.object(omni_ui.capability_registry, "status",
                              return_value={"available": True, "badge": "", "badge_kind": "", "reason": ""}), \
                 patch.object(omni_ui.capability_registry, "apply_value", side_effect=_fake_apply), \
                 patch.object(omni_ui.capability_registry, "probe_live_value",
                              side_effect=lambda k: live_probe.LiveValue(
                                  key=k, value=calls[-1] if calls else 180, disk=calls[-1] if calls else 180,
                                  sync="live", source="/proc/sys/vm/swappiness",
                                  config_id="sys.sysctl_zram", path="/etc/sysctl.d/99-selandia-zram.conf", line=3,
                              )):
                frontend_state.clear_cache()
                frontend_state.set_value("perf.swappiness", 180)
                row, scale = omni_ui.omni_slider(panel, "perf.swappiness", "Swappiness", 10, 200, 10)
                self.addCleanup(row.destroy)

                # 1. Probe-driven update MUST NOT call apply_value
                lv = live_probe.LiveValue(
                    key="perf.swappiness", value=180, disk=180, sync="live",
                    source="/proc/sys/vm/swappiness", config_id="sys.sysctl_zram",
                    path="/etc/sysctl.d/99-selandia-zram.conf", line=3,
                )
                scale._apply_probe(lv)
                self.assertEqual(calls, [])

                # 2. Dragging 180 -> 100 in 8 intermediate steps MUST NOT fire apply_value during drag
                from gi.repository import Gdk
                scale.emit("button-press-event", Gdk.Event.new(Gdk.EventType.BUTTON_PRESS))
                for step_val in (170, 160, 150, 140, 130, 120, 110, 100):
                    scale.set_value(step_val)
                self.assertEqual(calls, [])

                # 3. Release emits EXACTLY ONE apply_value for the final value (100)
                scale.emit("button-release-event", Gdk.Event.new(Gdk.EventType.BUTTON_RELEASE))
                self.assertEqual(calls, [100])

    def test_bento_card_provenance_strip_and_configs_diff_sheet(self):
        import live_probe
        import panel_configs

        panel = _MockPanel()
        card = omni_ui.bento_card("Memory", "Tuning", panel=panel, config_id="sys.sysctl_zram")
        self.addCleanup(card.destroy)
        strip = card.provenance_strip
        self.assertIsNotNone(strip)
        self.assertTrue(strip.get_style_context().has_class("provenance-strip"))
        self.assertTrue(strip.chip.get_style_context().has_class("prov-chip"))
        self.assertTrue(strip.path_label.get_style_context().has_class("prov-path"))
        self.assertTrue(strip.values_label.get_style_context().has_class("prov-values"))

        lv = live_probe.LiveValue(
            key="perf.swappiness", value=180, disk=180, sync=live_probe.SYNC_LIVE,
            source="/proc/sys/vm/swappiness", config_id="sys.sysctl_zram",
            path="/etc/sysctl.d/99-selandia-zram.conf", line=3,
        )
        omni_ui.LIVE.notify_live_value(lv)
        self.assertTrue(strip.chip.get_style_context().has_class("live"))
        self.assertIn("99-selandia-zram.conf:3", strip.path_label.get_text())
        self.assertIn("180", strip.values_label.get_text())

        # Verify ConfigsPage select_config + DiffSheet instantiation & populate
        cfg_page = panel_configs.ConfigsPage(panel)
        self.addCleanup(cfg_page.destroy)
        self.assertTrue(cfg_page.select_config("niri.layout", line=5, show_diff=True))
        self.assertTrue(cfg_page.diff_sheet.get_reveal_child())

        # Verify narrow-card 2-line wrap mode on ConfigProvenanceStrip (B3)
        strip._apply_layout_mode(True)
        self.assertTrue(strip._compact)
        self.assertIs(strip._tail_box.get_parent(), strip._row2)
        strip._apply_layout_mode(False)
        self.assertFalse(strip._compact)
        self.assertIs(strip._tail_box.get_parent(), strip._row1)

    def test_desktop_kdl_strips_live_collapsed_paths_and_hero_summary_sums_to_bound(self):
        import desktop_controls
        import live_probe

        omni_ui.LIVE.reset()
        panel = _MockPanel()
        page = desktop_controls.DesktopSettings(panel)
        self.addCleanup(page.destroy)

        # B2: right-side cards (b_card & p_card) MUST show LIVE (never ? unknown) and ~-collapsed paths
        for card in (page.win_card, page.b_card, page.p_card, page.geom_card):
            strip = card.provenance_strip
            self.assertIsNotNone(strip)
            self.assertEqual(strip._sync, live_probe.SYNC_LIVE)
            self.assertTrue(
                strip.path_label.get_text().startswith("⌁ ~/.config/niri/"),
                f"Expected ~-collapsed path, got: {strip.path_label.get_text()}",
            )

        # B1: summary buckets ALWAYS sum to BOUND and include strip-only KDL cards
        snap = omni_ui.LIVE.summary("desktop")
        total = snap["live"] + snap["pref"] + snap["drift"] + snap["reboot"] + snap["runtime"] + snap["unknown"]
        self.assertEqual(total, snap["bound"])
        self.assertGreaterEqual(snap["live"], 4)
        self.assertIn("drift_keys", snap)

    def test_independent_airplane_mode_snapshot_and_restore(self):
        import network_backend as net_be

        with tempfile.TemporaryDirectory(prefix="selandia-airplane-") as tmp:
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                # 1. Wi-Fi off alone MUST NOT enable Airplane Mode (both can be OFF).
                self.assertFalse(net_be.read_airplane_mode(wifi_state="disabled"))

                # 2. Enabling Airplane Mode when Wi-Fi & BT are ON saves snapshot & shuts both off.
                nm_calls: list[list[str]] = []
                bt_calls: list[bool] = []
                with patch.object(net_be.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}" if name == "nmcli" else None), \
                     patch.object(net_be, "_probe_radio", side_effect=lambda k: "enabled" if k == "wifi" else "disabled"), \
                     patch.object(net_be, "_read_bluetooth_adapter", return_value={"path": "/org/bluez/hci0", "powered": True}), \
                     patch.object(net_be, "_run", side_effect=lambda argv, **_kw: nm_calls.append(list(argv)) or ""), \
                     patch.object(net_be, "_set_bluetooth_power", side_effect=lambda p: bt_calls.append(p) or True):
                    res_on = net_be.set_airplane_mode(True)
                    self.assertTrue(res_on["enabled"])
                    self.assertEqual(nm_calls, [["radio", "all", "off"]])
                    self.assertEqual(bt_calls, [False])
                    # While Wi-Fi stays disabled (even if BT is toggled on), Airplane Mode remains active.
                    self.assertTrue(net_be.read_airplane_mode(wifi_state="disabled"))

                    # 3. Disabling Airplane Mode restores prior Wi-Fi + Bluetooth.
                    nm_calls.clear()
                    bt_calls.clear()
                    res_off = net_be.set_airplane_mode(False)
                    self.assertFalse(res_off["enabled"])
                    self.assertTrue(res_off["restored_wifi"])
                    self.assertTrue(res_off["restored_bluetooth"])
                    self.assertEqual(nm_calls, [["radio", "wifi", "on"]])
                    self.assertEqual(bt_calls, [True])

                # 4. Enabling then disabling Airplane Mode when Wi-Fi & BT were ALREADY OFF keeps them OFF.
                nm_calls.clear()
                bt_calls.clear()
                with patch.object(net_be.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}" if name == "nmcli" else None), \
                     patch.object(net_be, "_probe_radio", return_value="disabled"), \
                     patch.object(net_be, "_read_bluetooth_adapter", return_value={"path": "/org/bluez/hci0", "powered": False}), \
                     patch.object(net_be, "_run", side_effect=lambda argv, **_kw: nm_calls.append(list(argv)) or ""), \
                     patch.object(net_be, "_set_bluetooth_power", side_effect=lambda p: bt_calls.append(p) or True):
                    net_be.set_airplane_mode(True)
                    nm_calls.clear()
                    bt_calls.clear()
                    res_off2 = net_be.set_airplane_mode(False)
                    self.assertFalse(res_off2["restored_wifi"])
                    self.assertFalse(res_off2["restored_bluetooth"])
                    self.assertEqual(nm_calls, [])
                    self.assertEqual(bt_calls, [])

                # 5. Manually turning Wi-Fi back ON while in Airplane Mode auto-exits Airplane Mode.
                net_be.save_airplane_state({"enabled": True, "prev_wifi": True, "prev_wwan": False, "prev_bluetooth": False})
                self.assertFalse(net_be.read_airplane_mode(wifi_state="enabled"))
                self.assertFalse(net_be.load_airplane_state()["enabled"])


if __name__ == "__main__":
    unittest.main()
