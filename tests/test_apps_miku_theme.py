"""Unit tests for Hatsune Miku 01 desktop app theming (GTK3/4, Qt6, mpv, editors & pipeline)."""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "niri/shell"))
sys.path.insert(0, str(ROOT / "tests"))

import appearance
import application_theme as theme
import mpv_theme
from test_application_theme import FakeDesktop


def _setup_fake_data(data_dir: Path) -> None:
    for mode in ("Breeze-Dark", "Breeze"):
        path = data_dir / "themes" / mode / "gtk-3.0/gtk.css"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("/* theme */")
    for icon in ("breeze-dark", "breeze"):
        path = data_dir / "icons" / icon / "index.theme"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[Icon Theme]\n")
    for scheme, rgb in (("BreezeDark", "32,35,38"), ("BreezeLight", "239,240,241")):
        path = data_dir / "color-schemes" / (scheme + ".colors")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"[Colors:Window]\nBackgroundNormal={rgb}\n"
            f"[Colors:View]\nBackgroundNormal={rgb}\n"
            f"[Colors:Button]\nBackgroundNormal={rgb}\n"
            f"[Colors:Tooltip]\nBackgroundNormal={rgb}\n"
            f"[Colors:Header]\nBackgroundNormal={rgb}\n"
            f"[Colors:Header][Inactive]\nBackgroundNormal={rgb}\n"
        )


class StudioTokenAndCssTests(unittest.TestCase):
    def test_all_presets_satisfy_contrast_and_derive_dynamically(self):
        seen_backgrounds = set()
        seen_accents = set()
        for preset in appearance.PRESETS:
            for mode in ("dark", "light"):
                with self.subTest(preset=preset, mode=mode):
                    tokens = theme.studio_tokens({"preset": preset, "color_mode": mode})
                    seen_backgrounds.add((mode, tokens["bg"]))
                    seen_accents.add((mode, tokens["teal"]))
                    c = appearance._contrast
                    self.assertGreaterEqual(c(tokens["ink"], tokens["bg"]), 7.0)
                    self.assertGreaterEqual(c(tokens["ink"], tokens["view"]), 7.0)
                    self.assertGreaterEqual(c(tokens["ink"], tokens["l3"]), 7.0)
                    self.assertGreaterEqual(c(tokens["wash_fg"], tokens["teal_wash"]), 7.0)
                    self.assertGreaterEqual(c(tokens["visited"], tokens["bg"]), 7.0)
                    self.assertGreaterEqual(c(tokens["visited"], tokens["view"]), 7.0)
                    self.assertGreaterEqual(c(tokens["ink2"], tokens["bg"]), 4.5)
                    self.assertGreaterEqual(c(tokens["ink3"], tokens["view"]), 4.5)
                    self.assertGreaterEqual(c(tokens["on_teal"], tokens["teal"]), 4.5)
                    self.assertGreaterEqual(c(tokens["link"], tokens["view"]), 4.5)
                    self.assertGreaterEqual(c(tokens["link"], tokens["bg"]), 4.5)
        self.assertGreater(len(seen_backgrounds), 10)
        self.assertGreater(len(seen_accents), 10)

    def test_gtk3_and_gtk4_css_parse_with_zero_errors_and_no_animations(self):
        probe = r'''
import sys, gi
version = sys.argv[1]
gi.require_version("Gtk", version)
from gi.repository import Gtk
sys.path.insert(0, sys.argv[2])
import appearance, application_theme as theme

errors = []
presets = ("miku_blueprint", "miku_cyber", "miku_snow", "miku_sakura", "glacier", "graphite")
for preset in presets:
    for mode in ("dark", "light"):
        tokens = theme.studio_tokens({"preset": preset, "color_mode": mode})
        css = theme._gtk_css(int(version[0]), tokens)
        assert "infinite" not in css and "animation" not in css, f"Animation found in {preset}/{mode}"
        provider = Gtk.CssProvider()
        provider.connect("parsing-error", lambda _p, _s, err, k=(preset, mode): errors.append((k, err.message)))
        if version == "3.0":
            provider.load_from_data(css.encode())
        else:
            provider.load_from_string(css)
if errors:
    print(errors, file=sys.stderr)
    sys.exit(1)
'''
        for version in ("3.0", "4.0"):
            with self.subTest(gtk=version):
                result = subprocess.run(
                    [sys.executable, "-B", "-c", probe, version, str(ROOT / "niri/shell")],
                    capture_output=True, text=True, timeout=20,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_gtk_sheets_contain_breeze_and_libadwaita_tokens(self):
        tokens = theme.studio_tokens({"preset": "miku_blueprint", "color_mode": "dark"})
        css3 = theme._gtk_css(3, tokens)
        css4 = theme._gtk_css(4, tokens)
        for name in ("@define-color theme_bg_color_breeze", "@define-color theme_selected_bg_color_breeze",
                     "@define-color link_color_breeze", "@define-color tooltip_background_breeze"):
            self.assertIn(name, css3)
            self.assertIn(name, css4)
        self.assertIn("border-left: 2px solid @selandia_crimson;", css3)
        self.assertIn(":root {", css4)
        for var in ("--window-bg-color:", "--view-bg-color:", "--headerbar-bg-color:",
                    "--sidebar-bg-color:", "--popover-bg-color:", "--accent-bg-color:", "--border-color:"):
            self.assertIn(var, css4)
        self.assertIn(".navigation-sidebar > row:selected", css4)


class ApplicationThemeStudioIntegrationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="selandia-apps-miku-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.home = self.root / "config"
        self.state = self.root / "state/application-theme.json"
        self.data = self.root / "data"
        self.desktop = FakeDesktop()
        _setup_fake_data(self.data)
        self.options = dict(config_home=self.home, state_path=self.state, data_dir=self.data,
                            desktop=self.desktop, notify=False)
        self.restore_options = dict(config_home=self.home, state_path=self.state,
                                    desktop=self.desktop, notify=False)

    def files(self):
        return {str(p.relative_to(self.home)): p.read_bytes() for p in self.home.rglob("*") if p.is_file()}

    def test_studio_apply_switches_presets_and_restores_cleanly(self):
        orig_kde = "[General]\nBrowserApplication=firefox.desktop\n"
        (self.home / "kdeglobals").parent.mkdir(parents=True, exist_ok=True)
        (self.home / "kdeglobals").write_text(orig_kde)
        before = self.files()
        before_gs = dict(self.desktop.values)

        res1 = theme.apply_mode({"preset": "miku_blueprint", "color_mode": "dark"}, app_css=True, **self.options)
        self.assertEqual(res1["miku_css"], list(theme.CSS_FILES))
        self.assertFalse(res1["warnings"])
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)
        for relative in theme.CSS_FILES:
            self.assertIn(theme.MIKU_IMPORT, (self.home / relative).read_text())
        for relative in theme.MIKU_CSS_FILES:
            self.assertIn("#39c5bb", (self.home / relative).read_text().lower())

        # Qt6 palette uses Miku blueprint bg (#0e1418), NOT stock Breeze carbon (#202326)
        palette = (self.home / theme.QT6CT_PALETTE).read_text()
        active = theme._values(palette, "ColorScheme", "active_colors")[0].split(", ")
        self.assertEqual(len(active), 22)
        self.assertEqual(active[10], "#ff0e1418")
        self.assertEqual(active[12], "#ff39c5bb")
        self.assertEqual(active[21], "#ff39c5bb")
        kde = (self.home / "kdeglobals").read_text()
        self.assertIn("BrowserApplication=firefox.desktop", kde)
        self.assertEqual(theme._values(kde, "Colors:Window", "BackgroundNormal"), ["14,20,24"])

        # Subsequent apply with app_css=None keeps studio styling active and tracks new preset
        res2 = theme.apply_mode({"preset": "miku_sakura", "color_mode": "dark"}, **self.options)
        self.assertEqual(res2["miku_css"], list(theme.CSS_FILES))
        self.assertIn("#ff8cb8", (self.home / theme.MIKU_CSS_FILES[1]).read_text().lower())
        palette2 = (self.home / theme.QT6CT_PALETTE).read_text()
        active2 = theme._values(palette2, "ColorScheme", "active_colors")[0].split(", ")
        self.assertEqual(active2[10], "#ff1d141a")
        self.assertEqual(active2[12], "#ffff8cb8")

        # Restore removes sheets & gtk.css imports and returns exact original tree
        restored = theme.restore(**self.restore_options)
        self.assertFalse(restored["preserved"])
        self.assertEqual(self.files(), before)
        self.assertEqual(self.desktop.values, before_gs)
        self.assertFalse(self.state.exists())

    def test_custom_user_gtk_css_is_never_clobbered_and_later_edits_survive_restore(self):
        gtk3 = self.home / "gtk-3.0/gtk.css"
        gtk3.parent.mkdir(parents=True, exist_ok=True)
        gtk3.write_text("button { padding: 9px; }\n")

        res = theme.apply_mode({"preset": "miku_blueprint", "color_mode": "dark"}, app_css=True, **self.options)
        # gtk-3.0 has custom rules -> untouched; gtk-4.0 was absent -> linked cleanly
        self.assertEqual(gtk3.read_text(), "button { padding: 9px; }\n")
        self.assertNotIn("gtk-3.0/gtk.css", res["miku_css"])
        self.assertIn("gtk-4.0/gtk.css", res["miku_css"])
        self.assertTrue(any("gtk-3.0/gtk.css" in w for w in res["warnings"]))

        # User appends a rule to gtk-4.0/gtk.css while keeping our @import
        gtk4 = self.home / "gtk-4.0/gtk.css"
        gtk4.write_text(gtk4.read_text() + "label.my-tag { font-weight: 700; }\n")
        theme.apply_mode({"preset": "miku_snow", "color_mode": "light"}, **self.options)
        self.assertIn("label.my-tag", gtk4.read_text())

        # Restore removes selandia-miku.css and strips our @import, keeping user's custom rule
        restored = theme.restore(**self.restore_options)
        self.assertIn("gtk-4.0/gtk.css", restored["preserved"])
        self.assertFalse((self.home / "gtk-4.0" / theme.MIKU_CSS_NAME).exists())
        self.assertNotIn(theme.MIKU_IMPORT, gtk4.read_text())
        self.assertIn("label.my-tag { font-weight: 700; }", gtk4.read_text())
        self.assertEqual(gtk3.read_text(), "button { padding: 9px; }\n")

    def test_companion_hooks_run_gracefully_and_isolate_failures(self):
        calls = []

        def make_mod(name, fail=False):
            mod = types.ModuleType(name)
            def apply(settings=None):
                calls.append((name, "apply", settings["preset"] if settings else None))
                if fail:
                    raise RuntimeError("boom")
                return {"warnings": [f"{name}-warn"]}
            def restore():
                calls.append((name, "restore"))
                if fail:
                    raise RuntimeError("restore-boom")
                return {"restored": [name]}
            mod.apply = apply
            mod.restore = restore
            return mod

        fake_modules = {
            "fcitx5_theme": make_mod("fcitx5_theme"),
            "terminal_theme": make_mod("terminal_theme", fail=True),
        }

        def fake_import(name):
            if name in fake_modules:
                return fake_modules[name]
            raise ImportError(name)

        with patch.object(theme.importlib, "import_module", side_effect=fake_import):
            report = theme.apply_mode(
                {"preset": "miku_cyber", "color_mode": "dark"},
                app_css=True, companions=True, **self.options,
            )
            self.assertEqual(report["companions"]["fcitx5_theme"]["status"], "ok")
            self.assertEqual(report["companions"]["terminal_theme"]["status"], "failed")
            self.assertEqual(report["companions"]["mpv_theme"]["status"], "unavailable")
            self.assertTrue(any("fcitx5_theme-warn" in w for w in report["warnings"]))
            self.assertTrue(any("terminal_theme apply failed" in w for w in report["warnings"]))

            rest = theme.restore(companions=True, **self.restore_options)
            self.assertEqual(rest["companions"]["fcitx5_theme"]["status"], "ok")
            self.assertEqual(rest["companions"]["terminal_theme"]["status"], "failed")
            self.assertEqual(rest["companions"]["mpv_theme"]["status"], "unavailable")

        self.assertIn(("fcitx5_theme", "apply", "miku_cyber"), calls)
        self.assertIn(("fcitx5_theme", "restore"), calls)

    def test_deploy_required_sources_and_companion_apis_registered(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import deploy
        for relative in ("niri/shell/fcitx5_theme.py", "niri/shell/terminal_theme.py", "niri/shell/mpv_theme.py"):
            self.assertIn(relative, deploy.REQUIRED_SOURCES)
            self.assertTrue((ROOT / relative).is_file(), relative)
        for name in theme.COMPANION_MODULES:
            mod = theme.importlib.import_module(name)
            self.assertTrue(callable(getattr(mod, "apply", None)), f"{name}.apply missing")
            self.assertTrue(callable(getattr(mod, "restore", None)), f"{name}.restore missing")


class MpvAndEditorThemeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="selandia-mpv-theme-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.home = self.root / "config"
        self.state = self.root / "state/mpv-theme.json"
        self.opts = dict(config_home=self.home, state_path=self.state)

    def files(self):
        if not self.home.exists():
            return {}
        return {str(p.relative_to(self.home)): p.read_bytes() for p in self.home.rglob("*") if p.is_file()}

    def test_mpv_config_is_valid_preserves_hwdec_and_restores_exact_original(self):
        mpv_conf = self.home / mpv_theme.MPV_CONF
        mpv_conf.parent.mkdir(parents=True, exist_ok=True)
        original_mpv = (
            "hwdec=vaapi\n"
            "vo=gpu-next\n"
            "osd-border-size=2.2\n"
            "sub-font=\"Noto Sans CJK SC\"\n"
            "\n"
            "[high-quality]\n"
            "scale=ewa_lanczos\n"
        )
        mpv_conf.write_text(original_mpv)
        before = self.files()

        report = mpv_theme.apply({"preset": "miku_blueprint", "color_mode": "dark"}, **self.opts)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)
        self.assertEqual(report["kept_user_keys"][mpv_theme.MPV_CONF], ["osd-outline-size"])

        text = mpv_conf.read_text()
        self.assertIn("hwdec=vaapi", text)
        self.assertIn("vo=gpu-next", text)
        self.assertIn("[high-quality]\nscale=ewa_lanczos", text)
        self.assertIn('osd-color="#FFEDF8F8"', text)
        self.assertIn('osd-selected-color="#FF39C5BB"', text)
        # User's osd-border-size alias prevented emitting osd-outline-size
        self.assertNotIn("osd-outline-size=", text)
        # Never touch subtitle colors
        self.assertNotIn("sub-color=", text)

        osc_text = (self.home / mpv_theme.OSC_CONF).read_text()
        self.assertIn("background_color=#0E1418", osc_text)
        self.assertIn("timecode_color=#39C5BB", osc_text)
        self.assertIn("held_element_color=#FD5FA1", osc_text)

        if shutil.which("mpv"):
            proc = subprocess.run(
                ["mpv", f"--config-dir={self.home / 'mpv'}", "--vo=null", "--ao=null", "--frames=1",
                 "--msg-level=all=warn,osc=v", "av://lavfi:color=c=black:s=64x64:d=0.1"],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(proc.stderr.strip(), "")
            self.assertNotIn("error", proc.stdout.lower())
            self.assertNotIn("unknown key", proc.stdout.lower())

        # Reapply light mode then restore
        mpv_theme.apply({"preset": "miku_blueprint", "color_mode": "light"}, **self.opts)
        self.assertIn("background_color=#F3F7F8", (self.home / mpv_theme.OSC_CONF).read_text())

        rest = mpv_theme.restore(**self.opts)
        self.assertFalse(rest["preserved"])
        self.assertEqual(self.files(), before)
        self.assertFalse(self.state.exists())

    def test_mpv_later_user_edits_survive_restore(self):
        mpv_theme.apply({"preset": "miku_blueprint", "color_mode": "dark"}, **self.opts)
        mpv_conf = self.home / mpv_theme.MPV_CONF
        mpv_conf.write_text(mpv_conf.read_text() + "hwdec=auto-safe\n")

        rest = mpv_theme.restore(**self.opts)
        self.assertIn(mpv_theme.MPV_CONF, rest["restored"])
        self.assertEqual(mpv_conf.read_text(), "hwdec=auto-safe\n")
        self.assertFalse((self.home / mpv_theme.OSC_CONF).exists())

    def test_vscode_create_merge_jsonc_refusal_and_restore(self):
        vs_dir = self.home / "Code - OSS/User"
        vs_dir.mkdir(parents=True, exist_ok=True)
        vs_file = vs_dir / "settings.json"

        # 1. Absent settings.json -> created with defaults + scoped colors, deleted on restore
        mpv_theme.apply({"preset": "miku_blueprint", "color_mode": "dark"}, **self.opts)
        data = json.loads(vs_file.read_text())
        self.assertTrue(data["window.autoDetectColorScheme"])
        self.assertEqual(data["editor.fontSize"], 15)
        colors = data["workbench.colorCustomizations"][mpv_theme.VSCODE_DARK_SCOPE]
        self.assertEqual(colors["editor.background"], "#0e1418")
        self.assertEqual(colors["focusBorder"], "#39c5bb")
        self.assertEqual(colors["statusBarItem.remoteBackground"], "#fd5fa1")
        self.assertIn("terminal.ansiCyan", colors)
        self.assertIn("terminal.ansiBrightBlack", colors)
        mpv_theme.restore(**self.opts)
        self.assertFalse(vs_file.exists())

        # 2. Existing strict JSON -> preserves user settings, merges only scoped colors, unmerges cleanly on later edits
        vs_file.write_text(json.dumps({"workbench.colorTheme": "Tokyo Night", "editor.tabSize": 2}, indent=4) + "\n")
        mpv_theme.apply({"preset": "miku_sakura", "color_mode": "light"}, **self.opts)
        merged = json.loads(vs_file.read_text())
        self.assertEqual(merged["workbench.colorTheme"], "Tokyo Night")
        self.assertEqual(merged["editor.tabSize"], 2)
        self.assertNotIn("editor.fontSize", merged)
        self.assertIn(mpv_theme.VSCODE_LIGHT_SCOPE, merged["workbench.colorCustomizations"])
        # User adds another setting after apply
        merged["files.autoSave"] = "afterDelay"
        vs_file.write_text(json.dumps(merged, indent=4) + "\n")
        mpv_theme.restore(**self.opts)
        after = json.loads(vs_file.read_text())
        self.assertEqual(after["files.autoSave"], "afterDelay")
        self.assertEqual(after["workbench.colorTheme"], "Tokyo Night")
        self.assertNotIn("workbench.colorCustomizations", after)

        # 3. JSONC with comments -> untouched with warning
        jsonc = '// user comment\n{\n    "editor.tabSize": 4,\n}\n'
        vs_file.write_text(jsonc)
        report = mpv_theme.apply({"preset": "miku_blueprint", "color_mode": "dark"}, **self.opts)
        self.assertEqual(vs_file.read_text(), jsonc)
        self.assertTrue(any("VS Code" in w for w in report["warnings"]))

    def test_nvim_colorscheme_optional_valid_lua_and_reversible(self):
        # Absent nvim dir -> skipped completely
        mpv_theme.apply({"preset": "miku_blueprint", "color_mode": "dark"}, **self.opts)
        self.assertFalse((self.home / "nvim").exists())
        mpv_theme.restore(**self.opts)

        # Present nvim dir -> generates standalone colorscheme, never touches init.lua
        (self.home / "nvim").mkdir(parents=True, exist_ok=True)
        mpv_theme.apply({"preset": "miku_blueprint", "color_mode": "dark"}, **self.opts)
        lua_file = self.home / mpv_theme.NVIM_COLORS
        self.assertTrue(lua_file.is_file())
        self.assertFalse((self.home / "nvim/init.lua").exists())
        if shutil.which("nvim"):
            proc = subprocess.run(
                ["nvim", "--headless", "-u", "NONE", "-c", f"luafile {lua_file}", "-c", "qa!"],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(proc.stderr.strip(), "")
        mpv_theme.restore(**self.opts)
        self.assertFalse(lua_file.exists())

    def test_symlink_refusal_and_rollback(self):
        external = self.root / "external.conf"
        external.write_text("do-not-touch\n")
        (self.home / "mpv").mkdir(parents=True, exist_ok=True)
        (self.home / mpv_theme.MPV_CONF).symlink_to(external)
        with self.assertRaises(OSError):
            mpv_theme.apply({"preset": "miku_blueprint", "color_mode": "dark"}, **self.opts)
        self.assertEqual(external.read_text(), "do-not-touch\n")
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
