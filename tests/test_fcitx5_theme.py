"""Unit tests for the Selandia Miku 01 Fcitx5 classicui dynamic theme."""
from __future__ import annotations

import ast
import configparser
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "niri/shell"))

import appearance
import fcitx5_theme as ft
import theme_palettes as tp


def _parse_theme_conf(raw: bytes) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    parser.read_string(raw.decode())
    return parser


class Fcitx5ThemeTokenAndAssetTests(unittest.TestCase):
    def test_miku_blueprint_reference_tokens_match_design_spec(self):
        dark = ft.tokens({**appearance.DEFAULTS, "preset": "miku_blueprint", "color_mode": "dark", "eye_care": "comfort"})
        self.assertEqual(dark["paper"], "#26333c")
        self.assertEqual(dark["hair_strong"], "#5a666d")
        self.assertEqual(dark["ink"], "#edf8f8")
        self.assertEqual(dark["ink2"], "#bcd6da")
        self.assertEqual(dark["teal"], "#39c5bb")
        self.assertEqual(dark["on_teal"], "#061617")
        self.assertEqual(dark["teal_wash"], "#265b5f")
        self.assertEqual(dark["crimson"], "#fd5fa1")

        light = ft.tokens({**appearance.DEFAULTS, "preset": "miku_blueprint", "color_mode": "light", "eye_care": "comfort"})
        self.assertEqual(light["paper"], "#d9e5e6")
        self.assertEqual(light["ink"], "#122026")
        self.assertEqual(light["ink2"], "#2d434d")
        self.assertEqual(light["teal"], "#085f5a")
        self.assertEqual(light["on_teal"], "#ffffff")
        self.assertEqual(light["teal_wash"], "#b7d2d2")
        self.assertEqual(light["crimson"], "#c1186a")

    def test_all_presets_modes_eyecare_and_wallpaper_meet_wcag_and_render(self):
        self.assertGreaterEqual(len(appearance.PRESETS), 18)
        for preset in appearance.PRESETS:
            for mode in ("dark", "light"):
                for eye_care in appearance.EYE_CARE_MODES:
                    settings = {**appearance.DEFAULTS, "preset": preset, "color_mode": mode, "eye_care": eye_care}
                    t = ft.tokens(settings)
                    self.assertGreaterEqual(tp._contrast(t["ink"], t["paper"]), 7.0, (preset, mode, eye_care))
                    self.assertGreaterEqual(tp._contrast(t["ink2"], t["paper"]), 7.0, (preset, mode, eye_care))
                    self.assertGreaterEqual(tp._contrast(t["ink3"], t["paper"]), 4.5, (preset, mode, eye_care))
                    self.assertGreaterEqual(tp._contrast(t["ink"], t["teal_wash"]), 7.0, (preset, mode, eye_care))
                    self.assertGreaterEqual(tp._contrast(t["highlight_label"], t["teal_wash"]), 7.0, (preset, mode, eye_care))
                    self.assertGreaterEqual(tp._contrast(t["highlight_comment"], t["teal_wash"]), 4.5, (preset, mode, eye_care))
                    self.assertGreaterEqual(tp._contrast(t["on_teal"], t["teal"]), 7.0, (preset, mode, eye_care))
                    self.assertGreaterEqual(tp._contrast(t["crimson"], t["paper"]), 3.0, (preset, mode, eye_care))
                    self.assertGreaterEqual(tp._contrast(t["teal_bar"], t["teal_wash"]), 3.0, (preset, mode, eye_care))

        # Wallpaper-seeded dynamic palette works in both modes
        for mode in ("dark", "light"):
            seeded = {**appearance.DEFAULTS, "color_mode": mode,
                      "wallpaper_colors": True, "wallpaper_seed": "#39c5bb"}
            files = ft.render_theme(seeded, scale=1.25)
            self.assertEqual(tuple(files), ft.THEME_FILES)
            conf = _parse_theme_conf(files["theme.conf"])
            self.assertEqual(conf["InputPanel"]["EnableBlur"], "False")

    def test_theme_conf_structure_and_fcitx5_optional_color_sections(self):
        settings = {**appearance.DEFAULTS, "preset": "miku_blueprint", "color_mode": "dark"}
        files = ft.render_theme(settings, scale=1.25)
        conf = _parse_theme_conf(files["theme.conf"])
        t = ft.tokens(settings)

        self.assertEqual(conf["Metadata"]["Name"], "Selandia Miku")
        self.assertEqual(conf["Metadata"]["ScaleWithDPI"], "True")
        self.assertEqual(conf["InputPanel"]["NormalColor"], t["ink"])
        self.assertEqual(conf["InputPanel"]["HighlightCandidateColor"], t["ink"])
        self.assertEqual(conf["InputPanel"]["HighlightColor"], t["on_teal"])
        self.assertEqual(conf["InputPanel"]["HighlightBackgroundColor"], t["teal"])
        self.assertEqual(conf["InputPanel"]["EnableBlur"], "False")
        self.assertEqual(conf["InputPanel"]["FullWidthHighlight"], "False")
        self.assertEqual(conf["InputPanel"]["PageButtonAlignment"], "Last Candidate")
        # Fcitx5 >= 5.1 Option<std::optional<Color>> uses [Section]/Value
        self.assertEqual(conf["InputPanel/CandidateLabelColor"]["Value"], t["ink2"])
        self.assertEqual(conf["InputPanel/HighlightCandidateLabelColor"]["Value"], t["highlight_label"])
        self.assertEqual(conf["InputPanel/CandidateCommentColor"]["Value"], t["ink3"])
        self.assertEqual(conf["InputPanel/HighlightCandidateCommentColor"]["Value"], t["highlight_comment"])

        # All referenced images exist in the rendered file bundle
        for section in ("InputPanel/Background", "InputPanel/Highlight", "InputPanel/PrevPage",
                        "InputPanel/NextPage", "Menu/Background", "Menu/Highlight",
                        "Menu/CheckBox", "Menu/SubMenu"):
            image = conf[section]["Image"]
            self.assertIn(image, files, f"{section} references missing {image}")

        # Margins match drafting spec
        self.assertEqual(conf["InputPanel/TextMargin"]["Left"], "8")
        self.assertEqual(conf["InputPanel/TextMargin"]["Top"], "5")
        self.assertEqual(conf["InputPanel/Highlight/Margin"]["Left"], "5")
        self.assertEqual(conf["InputPanel/ShadowMargin"]["Left"], "8")
        self.assertEqual(conf["InputPanel/ContentMargin"]["Left"], str(ft.SHADOW + 13))
        self.assertEqual(conf["Menu"]["Spacing"], "0")
        self.assertEqual(conf["Menu/Separator"]["Color"], t["hair"])

    def test_svg_assets_are_clean_vector_and_load_in_librsvg(self):
        import gi
        gi.require_version("Rsvg", "2.0")
        from gi.repository import Rsvg

        for scale in (1.0, 1.25, 1.5, 2.0):
            files = ft.render_theme(appearance.DEFAULTS, scale=scale)
            for name, payload in files.items():
                if not name.endswith(".svg"):
                    continue
                text = payload.decode()
                # Strict drafting grammar: no raster filters, gradients, or embedded bitmaps
                for forbidden in ("feGaussianBlur", "feDropShadow", "linearGradient", "radialGradient", "<image"):
                    self.assertNotIn(forbidden, text, f"{name} must not use {forbidden}")
                root = ET.fromstring(payload)
                self.assertTrue(root.tag.endswith("svg"))
                width = int(root.attrib["width"])
                height = int(root.attrib["height"])
                self.assertGreater(width, 0)
                self.assertGreater(height, 0)
                self.assertEqual(root.attrib["viewBox"], f"0 0 {width} {height}")

                handle = Rsvg.Handle.new_from_data(payload)
                ok, rw, rh = handle.get_intrinsic_size_in_pixels()
                self.assertTrue(ok)
                self.assertEqual((round(rw), round(rh)), (width, height))

        # Panel has crimson spine clipped inside paper; highlight has teal bottom bar; menu highlight does not
        files = ft.render_theme(appearance.DEFAULTS, scale=1.25)
        t = ft.tokens(appearance.DEFAULTS)
        panel_svg = files["panel.svg"].decode()
        self.assertIn(f'fill="{t["crimson"]}"', panel_svg)
        self.assertIn('clip-path="url(#paper)"', panel_svg)
        hl_svg = files["highlight.svg"].decode()
        self.assertIn(f'fill="{t["teal_bar"]}"', hl_svg)
        menu_hl_svg = files["menu-highlight.svg"].decode()
        self.assertNotIn(f'fill="{t["teal_bar"]}"', menu_hl_svg)

        for bad_scale in (0, -1.0, float("nan"), 10.0):
            with self.assertRaises(ValueError):
                ft.render_theme(appearance.DEFAULTS, scale=bad_scale)

    def test_font_sync_default_and_custom_families(self):
        with patch.object(ft, "cjk_family_available", return_value=True):
            t_default = ft.tokens({**appearance.DEFAULTS, "font": "Adwaita Sans", "font_size": 14})
            self.assertEqual(t_default["font"], "Noto Sans CJK SC 12")
            self.assertEqual(t_default["menu_font"], "Adwaita Sans 10.5")
            self.assertEqual(t_default["tray_font"], "Adwaita Sans Bold 10")

            t_bigger = ft.tokens({**appearance.DEFAULTS, "font": "Adwaita Sans", "font_size": 18})
            self.assertEqual(t_bigger["font"], "Noto Sans CJK SC 15")
            self.assertEqual(t_bigger["menu_font"], "Adwaita Sans 13.5")

            t_custom = ft.tokens({**appearance.DEFAULTS, "font": "Sarasa UI SC", "font_size": 16})
            self.assertEqual(t_custom["font"], "Sarasa UI SC 14")
            self.assertEqual(t_custom["menu_font"], "Sarasa UI SC 12")
            self.assertEqual(t_custom["tray_font"], "Sarasa UI SC Bold 12")

        with patch.object(ft, "cjk_family_available", return_value=False):
            t_fallback = ft.tokens({**appearance.DEFAULTS, "font": "Adwaita Sans", "font_size": 14})
            self.assertEqual(t_fallback["font"], "Adwaita Sans 12")


class Fcitx5ThemeLifecycleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="selandia-fcitx5-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config = self.root / "config"
        self.data = self.root / "data"
        self.state = self.root / "state/selandia-niri/fcitx5-theme.json"
        self.opts = dict(config_home=self.config, data_home=self.data, state_path=self.state, reload=False)
        self.classicui = self.config / ft.CLASSICUI_RELATIVE
        self.theme_dir = self.data / ft.THEMES_RELATIVE / ft.THEME_NAME

    def test_fresh_apply_and_clean_restore_roundtrip(self):
        # Seed a mock Rime user dictionary that must NEVER be touched
        rime_file = self.data / "fcitx5/rime/luna_pinyin.userdb.txt"
        rime_file.parent.mkdir(parents=True)
        rime_payload = b"# Rime user dict\nchuyin\t\xe5\x88\x9d\xe9\x9f\xb3\t99\n"
        rime_file.write_bytes(rime_payload)

        result = ft.apply(appearance.DEFAULTS, scale=1.25, **self.opts)
        self.assertEqual(result["theme"], ft.THEME_NAME)
        self.assertEqual(result["reload"], "skipped")
        self.assertEqual(set(result["files"]), set(ft.THEME_FILES))
        self.assertEqual(set(result["changed_files"]), set(ft.THEME_FILES))

        # State journal permissions are strictly 0600
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.state.with_suffix(".lock").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.classicui.stat().st_mode), 0o600)

        # classicui.conf has all expected managed keys
        conf_text = self.classicui.read_text()
        self.assertEqual(ft.read_value(conf_text, "Theme"), ft.THEME_NAME)
        self.assertEqual(ft.read_value(conf_text, "DarkTheme"), ft.THEME_NAME)
        self.assertEqual(ft.read_value(conf_text, "UseDarkTheme"), "False")
        self.assertEqual(ft.read_value(conf_text, "UseAccentColor"), "False")
        self.assertEqual(ft.read_value(conf_text, "PerScreenDPI"), "True")
        self.assertEqual(ft.read_value(conf_text, "EnableFractionalScale"), "True")
        self.assertEqual(ft.read_value(conf_text, "UseInputMethodLanguageToDisplayText"), "True")
        self.assertEqual(ft.read_value(conf_text, "Vertical Candidate List"), "False")

        # Idempotent re-apply produces zero changed files/keys
        again = ft.apply(appearance.DEFAULTS, scale=1.25, **self.opts)
        self.assertEqual(again["changed_files"], [])
        self.assertEqual(again["changed_keys"], [])

        # Rime data untouched
        self.assertEqual(rime_file.read_bytes(), rime_payload)

        # Restore cleanly removes created classicui.conf, generated theme dir, and journal
        restored = ft.restore(**self.opts)
        self.assertTrue(restored["restored"])
        self.assertEqual(restored["skipped"], [])
        self.assertFalse(self.classicui.exists())
        self.assertFalse(self.theme_dir.exists())
        self.assertFalse(self.state.exists())
        self.assertEqual(rime_file.read_bytes(), rime_payload)

        # Second restore is a no-op
        noop = ft.restore(**self.opts)
        self.assertFalse(noop["restored"])
        self.assertEqual(noop["reason"], "not-applied")

    def test_preserves_existing_user_config_vertical_list_and_restores_original(self):
        original = (
            "# User classicui preferences\n"
            "Vertical Candidate List=True\n"
            "WheelForPaging=False\n"
            "Theme=default-dark\n"
            "Font=\"Sans 11\"\n"
            "\n"
            "[ExtraSection]\n"
            "Theme=nested-must-stay\n"
        )
        self.classicui.parent.mkdir(parents=True)
        self.classicui.write_text(original)
        os.chmod(self.classicui, 0o640)

        # Apply dark then light — original "before" values must survive across re-applies
        ft.apply({**appearance.DEFAULTS, "preset": "miku_blueprint", "color_mode": "dark"}, scale=1.25, **self.opts)
        ft.apply({**appearance.DEFAULTS, "preset": "miku_sakura", "color_mode": "light"}, scale=1.25, **self.opts)

        after_apply = self.classicui.read_text()
        self.assertEqual(stat.S_IMODE(self.classicui.stat().st_mode), 0o640)
        self.assertIn("# User classicui preferences\n", after_apply)
        self.assertEqual(ft.read_value(after_apply, "Vertical Candidate List"), "True")
        self.assertEqual(ft.read_value(after_apply, "WheelForPaging"), "False")
        self.assertEqual(ft.read_value(after_apply, "Theme"), ft.THEME_NAME)
        self.assertIn("[ExtraSection]\nTheme=nested-must-stay\n", after_apply)

        restored = ft.restore(**self.opts)
        self.assertTrue(restored["restored"])
        self.assertEqual(restored["skipped"], [])
        self.assertEqual(self.classicui.read_text(), original)
        self.assertEqual(stat.S_IMODE(self.classicui.stat().st_mode), 0o640)

    def test_restore_keeps_later_user_edits(self):
        ft.apply(appearance.DEFAULTS, scale=1.25, **self.opts)
        edited = ft.set_value(self.classicui.read_text(), "Theme", "custom-user-theme")
        self.classicui.write_text(edited)
        custom_svg = b"<svg/>"
        (self.theme_dir / "prev.svg").write_bytes(custom_svg)

        restored = ft.restore(**self.opts)
        self.assertTrue(restored["restored"])
        self.assertIn("classicui.conf/Theme", restored["skipped"])
        self.assertIn(f"themes/{ft.THEME_NAME}/prev.svg", restored["skipped"])
        self.assertEqual(ft.read_value(self.classicui.read_text(), "Theme"), "custom-user-theme")
        self.assertEqual((self.theme_dir / "prev.svg").read_bytes(), custom_svg)
        # Unmodified generated files were still removed
        self.assertFalse((self.theme_dir / "panel.svg").exists())

    def test_symlink_and_corrupt_journal_safety(self):
        outside = self.root / "outside.txt"
        outside.write_text("do not touch")

        # Symlinked classicui.conf
        self.classicui.parent.mkdir(parents=True)
        self.classicui.symlink_to(outside)
        with self.assertRaises(OSError):
            ft.apply(appearance.DEFAULTS, scale=1.25, **self.opts)
        self.assertEqual(outside.read_text(), "do not touch")
        self.classicui.unlink()

        # Symlinked theme directory
        self.theme_dir.parent.mkdir(parents=True)
        target_dir = self.root / "escape-dir"
        target_dir.mkdir()
        self.theme_dir.symlink_to(target_dir)
        with self.assertRaises(OSError):
            ft.apply(appearance.DEFAULTS, scale=1.25, **self.opts)
        self.assertEqual(list(target_dir.iterdir()), [])
        self.theme_dir.unlink()

        # Symlinked lock file
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.with_suffix(".lock").symlink_to(outside)
        with self.assertRaises(OSError):
            ft.apply(appearance.DEFAULTS, scale=1.25, **self.opts)
        self.state.with_suffix(".lock").unlink()

        # Corrupt journal
        self.state.write_text("{not valid json")
        with self.assertRaises(OSError):
            ft.restore(**self.opts)
        self.state.unlink()

        # Cross-path journal rejection
        ft.apply(appearance.DEFAULTS, scale=1.25, **self.opts)
        other_config = self.root / "other-config"
        with self.assertRaises(OSError):
            ft.apply(appearance.DEFAULTS, config_home=other_config, data_home=self.data,
                     state_path=self.state, reload=False, scale=1.25)


class Fcitx5ThemeReloadCliAndSafetyTests(unittest.TestCase):
    def test_reload_fcitx_handles_all_states_without_spawning_daemon(self):
        with patch.object(ft.shutil, "which", return_value=None):
            self.assertEqual(ft.reload_fcitx(), "unavailable")

        with patch.object(ft.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}" if name == "busctl" else None), \
                patch.object(ft, "_run", return_value=subprocess.CompletedProcess(["pgrep"], 1)) as mocked:
            self.assertEqual(ft.reload_fcitx(), "not-running")
            self.assertEqual(mocked.call_count, 1)

        with patch.object(ft.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}" if name == "busctl" else None), \
                patch.object(ft, "_run", side_effect=[
                    subprocess.CompletedProcess(["pgrep"], 0),
                    subprocess.CompletedProcess(["busctl"], 0),
                ]) as mocked:
            self.assertEqual(ft.reload_fcitx(), "reloaded")
            self.assertIn("ReloadAddonConfig", mocked.call_args_list[1].args[0])
            self.assertIn("classicui", mocked.call_args_list[1].args[0])

        with patch.object(ft.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}" if name == "fcitx5-remote" else None), \
                patch.object(ft, "_run", side_effect=[
                    subprocess.CompletedProcess(["pgrep"], 0),
                    subprocess.CompletedProcess(["fcitx5-remote", "-r"], 0),
                ]) as mocked:
            self.assertEqual(ft.reload_fcitx(), "reloaded")
            self.assertEqual(mocked.call_args_list[1].args[0], ["fcitx5-remote", "-r"])

        with patch.object(ft.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}" if name == "busctl" else None), \
                patch.object(ft, "_run", side_effect=[
                    subprocess.CompletedProcess(["pgrep"], 0),
                    None,
                ]):
            self.assertEqual(ft.reload_fcitx(), "failed")

    def test_cli_apply_saved_restore_and_preview(self):
        with tempfile.TemporaryDirectory(prefix="selandia-fcitx5-cli-") as tmp:
            root = Path(tmp)
            env = {
                "XDG_CONFIG_HOME": str(root / "config"),
                "XDG_DATA_HOME": str(root / "data"),
                "XDG_STATE_HOME": str(root / "state"),
            }
            out, err = io.StringIO(), io.StringIO()
            with patch.dict(os.environ, env, clear=False), \
                    patch.object(ft, "reload_fcitx", return_value="not-running"), \
                    redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(ft.main(["apply-saved"]), 0)
                self.assertTrue((root / "data/fcitx5/themes/selandia-miku/theme.conf").is_file())
                self.assertTrue((root / "config/fcitx5/conf/classicui.conf").is_file())
                self.assertEqual(ft.main(["restore"]), 0)
                self.assertFalse((root / "data/fcitx5/themes/selandia-miku").exists())
                self.assertFalse((root / "config/fcitx5/conf/classicui.conf").exists())

            preview_png = root / "preview.png"
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(ft.main(["preview", str(preview_png), "1.25"]), 0)
                self.assertEqual(ft.main(["unknown-cmd"]), 2)
            data = preview_png.read_bytes()
            self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertGreater(len(data), 2048)
            self.assertIn("Usage:", err.getvalue())

    def test_static_safety_no_shell_true_and_bounded_subprocess(self):
        source = (ROOT / "niri/shell/fcitx5_theme.py").read_text()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for keyword in node.keywords:
                    if keyword.arg == "shell":
                        self.assertFalse(ast.literal_eval(keyword.value), "shell=True is forbidden")
                if isinstance(node.func, ast.Attribute) and node.func.attr == "run":
                    kw_names = {kw.arg for kw in node.keywords}
                    self.assertIn("timeout", kw_names, "subprocess.run must specify timeout")


if __name__ == "__main__":
    unittest.main()
