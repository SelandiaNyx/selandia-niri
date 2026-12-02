"""Selandia Prism OS 4.0 bottom-up architecture & feature regression tests."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "niri/shell"))

import capability_registry
import factory_defaults
import frontend_state
import performance_backend
import shortcuts
import software_deps
import system_audit


class PrismArchitectureV4Tests(unittest.TestCase):
    def test_modular_kdl_structure_and_recursive_shortcut_parsing(self):
        required_kdl = (
            "niri/config.kdl",
            "niri/preview.kdl",
            "niri/conf/00-environment.kdl",
            "niri/conf/01-startup.kdl",
            "niri/conf/layout.kdl",
            "niri/conf/animations.kdl",
            "niri/conf/layer-rules.kdl",
            "niri/conf/appearance.kdl",
            "niri/conf/workspaces.kdl",
            "niri/conf/windows.kdl",
            "niri/conf/window-rules-games.kdl",
            "niri/conf/binds.kdl",
            "niri/conf/binds/apps.kdl",
            "niri/conf/binds/windows.kdl",
            "niri/conf/binds/workspaces.kdl",
            "niri/conf/binds/media-system.kdl",
        )
        for rel in required_kdl:
            with self.subTest(file=rel):
                path = ROOT / rel
                self.assertTrue(path.is_file())
                # Keep every modular KDL file focused and well below bloat limits
                self.assertLessEqual(len(path.read_text().splitlines()), 220)

        rows = shortcuts.load_shortcuts()
        keys = {row["keys"] for row in rows}
        self.assertGreater(len(rows), 100)
        self.assertIn("Super+Shift+C", keys)
        self.assertIn("Super+Ctrl+Shift+P", keys)

        if shutil.which("niri"):
            for cfg in ("niri/config.kdl", "niri/preview.kdl"):
                res = subprocess.run(["niri", "validate", "-c", str(ROOT / cfg)],
                                     capture_output=True, text=True, timeout=5)
                self.assertEqual(res.returncode, 0, res.stderr)

    def test_modular_css_imports_parse_cleanly_with_no_infinite_animations(self):
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk

        css_dir = ROOT / "niri/shell/css"
        modules = ("shell.css", "navigation.css", "cockpit.css", "components.css", "overlays.css", "motion.css")
        for mod in modules:
            p = css_dir / mod
            self.assertTrue(p.is_file(), f"Missing CSS module: {mod}")
            text = p.read_text()
            self.assertNotIn("infinite;", text, f"Infinite animation forbidden in {mod}")
            self.assertLessEqual(len(text.splitlines()), 380)

        entry = ROOT / "niri/shell/control_center.css"
        self.assertIn("animation: none;", entry.read_text())
        provider = Gtk.CssProvider()
        provider.load_from_path(str(entry))

    def test_zero_functional_duplication_and_redundant_package_catalog(self):
        self.assertEqual(software_deps.find_category_duplicates(), {})
        suites = software_deps.suite_definitions()
        self.assertIn("experience_boost", suites)
        exp_repo = set(software_deps.EXPERIENCE_BOOST_REPO)
        self.assertTrue({"scx-scheds", "satty", "btop", "tesseract-data-chi_sim", "lsp-plugins-lv2"} <= exp_repo)

        # Simulated installed set with redundant legacy packages -> detected accurately
        fake_installed = {"fuzzel", "pavucontrol", "blueman", "niri"}
        found = software_deps.detect_redundant_packages(installed_pkgs=fake_installed)
        self.assertEqual({item["package"] for item in found}, {"fuzzel", "pavucontrol", "blueman"})

    def test_hundred_percent_wired_capabilities(self):
        unwired = [k for k, s in capability_registry.CAPABILITIES.items() if not s.wired]
        self.assertEqual(unwired, [])
        self.assertEqual(set(capability_registry.CAPABILITIES), set(frontend_state.DEFAULTS))
        self.assertGreaterEqual(len(capability_registry.CAPABILITIES), 60)

    def test_dynamic_workload_detection_and_hysteresis_controller(self):
        self.assertEqual(
            performance_backend.detect_workload({"app_id": "steam_app_1245620", "title": "ELDEN RING"})[0],
            "gaming",
        )
        self.assertEqual(
            performance_backend.detect_workload({"app_id": "gamescope", "title": "Game"})[0],
            "gaming",
        )
        self.assertEqual(
            performance_backend.detect_workload({"app_id": "firefox", "title": "Arch Wiki"})[0],
            "work",
        )
        self.assertEqual(
            performance_backend.detect_workload({"app_id": "steam", "title": "Steam"})[0],
            "work",
        )
        self.assertEqual(
            performance_backend.detect_workload({"app_id": "mpv", "title": "movie.mkv"})[0],
            "work",
        )

        with tempfile.TemporaryDirectory(prefix="selandia-dyn-perf-") as tmp:
            env = {**os.environ, "XDG_STATE_HOME": tmp, "SELANDIA_PERF_DRY_RUN": "1"}
            with patch.dict(os.environ, env, clear=False), \
                 patch.object(performance_backend.shutil, "which", return_value=None):
                performance_backend.set_auto_policy(auto_dynamic=True, work_mode="balanced")
                performance_backend.set_mode("balanced", source="auto")
                ctrl = performance_backend.DynamicModeController(enter_delay=2.0, exit_delay=4.0)

                game_win = {"app_id": "steam_app_1091500", "title": "Cyberpunk 2077"}
                work_win = {"app_id": "code", "title": "editor"}

                # Below 2s enter delay -> stays balanced
                self.assertIsNone(ctrl.observe(game_win, now=10.0, apply_subsystems=False))
                self.assertIsNone(ctrl.observe(game_win, now=11.5, apply_subsystems=False))
                # At >= 2s -> switches into gaming!
                switched = ctrl.observe(game_win, now=12.1, apply_subsystems=False)
                self.assertIsNotNone(switched)
                self.assertEqual(switched["mode"], "gaming")

                # Below 4s exit delay -> stays gaming (no flicker during alt-tab)
                self.assertIsNone(ctrl.observe(work_win, now=15.0, apply_subsystems=False))
                self.assertIsNone(ctrl.observe(work_win, now=18.5, apply_subsystems=False))
                # At >= 4s -> cleanly restores balanced work mode!
                restored = ctrl.observe(work_win, now=19.2, apply_subsystems=False)
                self.assertIsNotNone(restored)
                self.assertEqual(restored["mode"], "balanced")

                # Manual gaming lock prevents auto drop-back to work until restored
                performance_backend.set_mode("gaming", source="manual")
                self.assertTrue(performance_backend.read_state()["manual_lock"])
                self.assertIsNone(ctrl.observe(work_win, now=30.0, apply_subsystems=False))
                self.assertIsNone(ctrl.observe(work_win, now=36.0, apply_subsystems=False))
                self.assertEqual(performance_backend.read_state()["mode"], "gaming")

                # Explicit restore_auto_mode unlocks and returns to baseline
                st = performance_backend.restore_auto_mode()
                self.assertEqual(st["mode"], "balanced")
                self.assertFalse(st["manual_lock"])

    def test_system_audit_returns_valid_seven_layer_schema(self):
        data = system_audit.run_audit()
        self.assertIn("score", data)
        self.assertGreaterEqual(data["score"], 0)
        self.assertLessEqual(data["score"], 100)
        self.assertIn(data["grade"], ("S+", "A", "B", "C"))
        self.assertGreaterEqual(len(data["checks"]), 10)
        report = system_audit.format_report(data)
        self.assertTrue("Selandia System Audit — " in report or "Selandia 系统体检 — " in report, report)

    def test_factory_defaults_transactional_snapshot_reset_undo_and_rollback(self):
        with tempfile.TemporaryDirectory(prefix="selandia-defaults-test-") as tmp:
            root = Path(tmp)
            niri_dir = root / "niri"
            cfg_dir = root / "config"
            state_dir = root / "state"
            shutil.copytree(ROOT / "niri", niri_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            cfg_dir.mkdir()
            state_dir.mkdir()

            # Add custom user edits to desktop-settings.kdl and protected display-settings.kdl
            desk = niri_dir / "conf/desktop-settings.kdl"
            disp = niri_dir / "conf/display-settings.kdl"
            orig_desk = desk.read_text()
            desk.write_text("// custom edited\nlayout {\n    gaps 24\n}\n")
            disp.write_text("// user-display-sentinel\n")

            env = {
                **os.environ,
                "XDG_CONFIG_HOME": str(cfg_dir),
                "XDG_STATE_HOME": str(state_dir),
                "SELANDIA_PERF_DRY_RUN": "1",
            }
            with patch.dict(os.environ, env, clear=False):
                # 1. Safe default load rescues hand-edited desktop-settings, keeps display-settings, creates snapshot!
                res = factory_defaults.load_defaults(
                    modules=("desktop", "appearance", "performance", "frontend"),
                    include_displays=False,
                    base=niri_dir,
                    reload_live=False,
                )
                self.assertTrue(res["ok"], res)
                snap_id = res["snapshot_id"]
                self.assertTrue(snap_id)
                self.assertIn("// user-display-sentinel", disp.read_text())
                self.assertNotIn("gaps 24", desk.read_text())
                self.assertGreaterEqual(len(factory_defaults.list_snapshots()), 1)

                # 2. Undo restores pre-reset custom desktop-settings.kdl cleanly!
                undo = factory_defaults.restore_snapshot(snap_id, base=niri_dir, reload_live=False)
                self.assertTrue(undo["ok"], undo)
                self.assertIn("gaps 24", desk.read_text())

                # 3. Simulated validation failure raises and triggers automatic rollback!
                with patch.object(factory_defaults, "_validate_kdl", return_value=(False, "forced KDL error")):
                    with self.assertRaises(RuntimeError):
                        factory_defaults.load_defaults(
                            modules=("desktop",), include_displays=False, base=niri_dir, reload_live=False,
                        )
                self.assertIn("gaps 24", desk.read_text())
            _ = orig_desk

    def test_system_optimize_script_dry_run_exits_cleanly(self):
        script = ROOT / "tools/system_optimize.sh"
        self.assertTrue(script.is_file())
        self.assertTrue(os.access(script, os.X_OK))
        script_text = script.read_text(encoding="utf-8")
        # Never cascade-remove --asdeps daemons like networkmanager / bluez via -Rns
        self.assertIn("pacman -Rn --", script_text)
        self.assertNotIn("pacman -Rns", script_text)
        preview = software_deps.build_cleanup_command_preview(["blueman", "network-manager-applet"])
        self.assertIn("sudo pacman -Rn --", preview)
        self.assertNotIn("-Rns", preview)
        res = subprocess.run(["/usr/bin/bash", str(script), "--dry-run"],
                             capture_output=True, text=True, timeout=10)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("[dry-run] Complete", res.stdout)

    def test_miku_blueprint_assets_and_sequential_workspace_config(self):
        import gi
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf
        import appearance
        sys.path.insert(0, str(ROOT / "tools"))
        import deploy

        # workspaces.kdl must NOT declare static named workspaces that invert idx into 2,1,11,12,13
        ws_lines = [
            line.strip()
            for line in (ROOT / "niri/conf/workspaces.kdl").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("//")
        ]
        self.assertEqual(ws_lines, [], f"Unexpected static workspace lines in workspaces.kdl: {ws_lines}")

        # Verify all 39 Miku 01 Blueprint artwork & SVG assets (17 base + 22 curated domain/surface) render and are registered in deploy
        miku_dir = ROOT / "niri/assets/miku"
        expected_miku = (
            "miku-blueprint-full.png", "miku-blueprint-avatar.png", "miku-blueprint-avatar-64.png",
            "miku-blueprint-peek.png", "miku-lock-light.png", "miku-lock-dark.png",
            "miku-cyber-full.png", "miku-cyber-avatar.png", "miku-orbit-dark.png",
            "miku-snow-full.png", "miku-snow-avatar.png", "miku-sakura-full.png",
            "miku-sakura-avatar.png",
            "miku-hero-cockpit.png", "miku-hero-perf.png", "miku-hero-net.png",
            "miku-hero-hardware.png", "miku-hero-style.png", "miku-hero-system.png",
            "miku-hero-guard.png", "miku-hero-focus.png",
            "miku-card-perf.png", "miku-card-net.png", "miku-card-hardware.png",
            "miku-card-style.png", "miku-card-system.png", "miku-card-guard.png",
            "miku-card-focus.png",
            "miku-bar-emblem-64.png", "miku-surface-ai.png", "miku-surface-calendar.png",
            "miku-surface-clipboard.png", "miku-surface-power.png", "miku-surface-polkit.png",
            "miku-surface-anyrun.png",
            "golden-spiral.svg", "miku-01-mark.svg", "waveform-cyan.svg", "crosshair-tick.svg",
        )
        required = set(deploy.REQUIRED_SOURCES)
        for name in expected_miku:
            path = miku_dir / name
            with self.subTest(asset=name):
                self.assertTrue(path.is_file())
                self.assertIn(f"niri/assets/miku/{name}", required)
                pb = GdkPixbuf.Pixbuf.new_from_file(str(path))
                self.assertGreater(pb.get_width(), 0)
                self.assertGreater(pb.get_height(), 0)

        # Verify legacy mascot ids auto-upgrade to Miku 01 Blueprint cleanly
        self.assertEqual(appearance.validate_settings({"mascot": "gemini"})["mascot"], "miku_blueprint")
        self.assertEqual(appearance.validate_settings({"mascot": "obsidian"})["mascot"], "miku_cyber")

    def test_contextual_inline_install_callout_in_cards_and_controls(self):
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
        import omni_ui

        # Card with installed package -> ZERO install callout
        card_ok = omni_ui.bento_card("Installed Feature", requires=("niri",), installed_pkgs={"niri"})
        self.addCleanup(card_ok.destroy)
        self.assertFalse(hasattr(card_ok, "install_callout"))

        # Card with missing package -> inline missing-software callout + clickable Install button
        card_miss = omni_ui.bento_card("Optional Feature", requires=("mangohud",), installed_pkgs=set())
        self.addCleanup(card_miss.destroy)
        self.assertTrue(hasattr(card_miss, "install_callout"))
        self.assertIsInstance(card_miss.install_callout.install_button, Gtk.Button)
        self.assertIn("mangohud", card_miss.install_callout.install_button.get_label())

        # Control with missing package embeds a clickable inline Install button instead of a static badge
        class _MiniPanel:
            def feedback(self, *_a, **_kw):
                pass
            def launch_external(self, *_a, **_kw):
                pass

        with patch.object(capability_registry.shutil, "which", return_value=None):
            row, sw = omni_ui.omni_switch(_MiniPanel(), "gaming.waydroid_multiwindow", "Waydroid", installed_pkgs=set())
            self.addCleanup(row.destroy)
            self.assertFalse(sw.get_sensitive())
            # Walk children to verify an inline Gtk.Button for installing waydroid is present
            def _find_buttons(w):
                out = [w] if isinstance(w, Gtk.Button) else []
                if isinstance(w, Gtk.Container):
                    for c in w.get_children():
                        out.extend(_find_buttons(c))
                return out
            install_btns = [b for b in _find_buttons(row) if "waydroid" in (b.get_label() or "")]
            self.assertEqual(len(install_btns), 1)
            self.assertTrue(install_btns[0].get_sensitive())

    def test_config_files_backend_validate_save_backup_undo_and_allowlist(self):
        import config_files_backend as cfg_be
        import polkit_helper

        # All 3 scopes populated and categorized cleanly
        niri_items = cfg_be.list_configs(scope="niri")
        desk_items = cfg_be.list_configs(scope="desktop")
        sys_items = cfg_be.list_configs(scope="system")
        self.assertGreaterEqual(len(niri_items), 15)
        self.assertGreaterEqual(len(desk_items), 6)
        self.assertGreaterEqual(len(sys_items), 8)

        # Read-only critical files strictly reject saving or restoring
        with self.assertRaises(PermissionError):
            cfg_be.save_config("sys.fstab", "# tampered\n", auto_reload=False)
        with self.assertRaises(PermissionError):
            cfg_be.restore_latest_backup("sys.fstab", auto_reload=False)

        # Polkit helper strictly rejects non-allow-listed system paths
        with self.assertRaises(ValueError):
            polkit_helper.write_system_config("/etc/passwd", "root::0:0:::\n")
        with self.assertRaises(ValueError):
            polkit_helper.write_system_config("/etc/default/earlyoom", "bad\x00byte")

        # Isolated transactional test for KDL & JSON validation, save, backup, and undo
        with tempfile.TemporaryDirectory(prefix="selandia-cfg-mgr-") as tmp:
            root = Path(tmp)
            niri_dir = root / "niri"
            state_dir = root / "state"
            shutil.copytree(ROOT / "niri", niri_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "assets"))
            state_dir.mkdir()

            with patch.dict(os.environ, {"XDG_STATE_HOME": str(state_dir)}, clear=False):
                # 1. Invalid JSON rejected cleanly
                ok_json, _ = cfg_be.validate_content("desk.swaync", "{ broken json", base=niri_dir)
                self.assertFalse(ok_json)
                with self.assertRaises(ValueError):
                    cfg_be.save_config("desk.swaync", "{ broken json", base=niri_dir, auto_reload=False)

                # 2. Invalid KDL rejected via real `niri validate`
                if shutil.which("niri"):
                    ok_kdl, _ = cfg_be.validate_content("niri.workspaces", "unknown-invalid-block { !!!", base=niri_dir)
                    self.assertFalse(ok_kdl)
                    with self.assertRaises(ValueError):
                        cfg_be.save_config("niri.workspaces", "unknown-invalid-block { !!!", base=niri_dir, auto_reload=False)

                # 3. Valid KDL saves atomically, creates backup, and undo restores byte-identically
                ws_path = niri_dir / "conf/workspaces.kdl"
                orig = ws_path.read_text(encoding="utf-8")
                updated = orig + "\n// miku-01-verified-comment\n"
                saved = cfg_be.save_config("niri.workspaces", updated, base=niri_dir, auto_reload=False)
                self.assertTrue(saved["ok"])
                self.assertEqual(saved["backups"], 1)
                self.assertIn("miku-01-verified-comment", ws_path.read_text(encoding="utf-8"))

                undone = cfg_be.restore_latest_backup("niri.workspaces", base=niri_dir, auto_reload=False)
                self.assertTrue(undone["ok"])
                self.assertEqual(undone["backups"], 0)
                self.assertEqual(ws_path.read_text(encoding="utf-8"), orig)


if __name__ == "__main__":
    unittest.main()
