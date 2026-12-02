"""Unit tests for include-order-aware Niri KDL resolver."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "niri/shell"))

import kdl_resolver


class KdlResolverTests(unittest.TestCase):
    def test_shadowing_across_nested_includes(self):
        with tempfile.TemporaryDirectory(prefix="selandia-kdl-") as tmp:
            base = Path(tmp)
            conf = base / "conf"
            conf.mkdir()
            (base / "config.kdl").write_text(
                'include "conf/appearance.kdl"\n'
                'include "conf/optional-missing.kdl" optional=true\n'
                'include "conf/desktop-settings.kdl"\n',
                encoding="utf-8",
            )
            (conf / "appearance.kdl").write_text(
                'include "layout.kdl"\n'
                'include "animations.kdl"\n',
                encoding="utf-8",
            )
            (conf / "layout.kdl").write_text(
                "// base layout\n"
                "layout {\n"
                "    gaps 12\n"
                "}\n",
                encoding="utf-8",
            )
            (conf / "animations.kdl").write_text(
                "animations {\n"
                "    slowdown 0.8\n"
                "}\n"
                "overview {\n"
                "    zoom 0.45\n"
                "}\n",
                encoding="utf-8",
            )
            (conf / "desktop-settings.kdl").write_text(
                "// managed\n"
                "layout {\n"
                "    gaps 20\n"
                "}\n",
                encoding="utf-8",
            )

            res = kdl_resolver.effective(("layout", "gaps"), base=base)
            self.assertIsNotNone(res.effective)
            self.assertEqual(res.value, 20)
            self.assertEqual(res.rel_path, "conf/desktop-settings.kdl")
            self.assertEqual(res.line, 3)
            self.assertEqual(len(res.shadowed), 1)
            self.assertEqual(res.shadowed[0].rel_path, "conf/layout.kdl")
            self.assertEqual(res.shadowed[0].line, 3)
            self.assertIn("desktop-settings.kdl:3", res.summary_text())
            self.assertIn("shadows layout.kdl:3", res.summary_text())

            zoom = kdl_resolver.effective("overview.zoom", base=base)
            self.assertEqual(zoom.value, 0.45)
            self.assertEqual(zoom.config_id, "niri.animations")

    def test_unconditional_window_rule_ignores_matched_rules(self):
        with tempfile.TemporaryDirectory(prefix="selandia-kdl-win-") as tmp:
            base = Path(tmp)
            (base / "config.kdl").write_text(
                "window-rule {\n"
                "    geometry-corner-radius 18\n"
                "}\n"
                "window-rule {\n"
                '    match app-id="^org\\.selandia\\.Glass$"\n'
                "    geometry-corner-radius 28\n"
                "}\n",
                encoding="utf-8",
            )
            res = kdl_resolver.effective(("window-rule:global", "geometry-corner-radius"), base=base)
            self.assertEqual(res.value, 18)
            self.assertEqual(res.line, 2)

    def test_circular_include_does_not_hang(self):
        with tempfile.TemporaryDirectory(prefix="selandia-kdl-cycle-") as tmp:
            base = Path(tmp)
            (base / "config.kdl").write_text('include "a.kdl"\n', encoding="utf-8")
            (base / "a.kdl").write_text('include "config.kdl"\nlayout { gaps 9; }\n', encoding="utf-8")
            res = kdl_resolver.effective(("layout", "gaps"), base=base)
            self.assertEqual(res.value, 9)

    def test_repo_niri_config_detects_desktop_settings_shadowing_layout(self):
        res = kdl_resolver.effective(("layout", "gaps"), base=ROOT / "niri")
        self.assertIsNotNone(res.effective)
        desk_text = (ROOT / "niri/conf/desktop-settings.kdl").read_text(encoding="utf-8")
        if "gaps" in desk_text:
            self.assertEqual(res.rel_path, "conf/desktop-settings.kdl")
            self.assertTrue(any(h.rel_path == "conf/layout.kdl" for h in res.shadowed))
        else:
            self.assertEqual(res.rel_path, "conf/layout.kdl")

        game_vrr = kdl_resolver.effective_game_rule("variable-refresh-rate", rule_index=0, base=ROOT / "niri")
        self.assertIsNotNone(game_vrr.effective)
        self.assertIsInstance(game_vrr.value, bool)
        self.assertEqual(game_vrr.config_id, "niri.games")

    def test_optional_true_prefix_include_is_followed(self):
        with tempfile.TemporaryDirectory(prefix="selandia-kdl-opt-") as tmp:
            base = Path(tmp)
            (base / "config.kdl").write_text(
                'include optional=true "missing.kdl"\n'
                'include optional=true "present.kdl"\n',
                encoding="utf-8",
            )
            (base / "present.kdl").write_text("layout {\n    gaps 14\n}\n", encoding="utf-8")
            res = kdl_resolver.effective(("layout", "gaps"), base=base)
            self.assertEqual(res.value, 14)
            self.assertEqual(res.rel_path, "present.kdl")


if __name__ == "__main__":
    unittest.main()
