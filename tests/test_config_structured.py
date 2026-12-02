"""Unit tests for config_structured round-trip parsers/renderers & config_files_backend diff/backlinks."""
from __future__ import annotations

import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "niri/shell"))

import config_files_backend as cfg_be
import config_structured


class ConfigStructuredRoundTripTests(unittest.TestCase):
    def test_zram_round_trip_and_size_eval(self):
        sample = (
            "# ZRAM comment\n"
            "[zram0]\n"
            "zram-size = 16384\n"
            "compression-algorithm = zstd\n"
            "swap-priority = 100\n"
            "fs-type = swap\n"
        )
        parsed = config_structured.zram_parse(sample)
        self.assertEqual(parsed["zram_size"], "16384")
        self.assertEqual(parsed["compression_algorithm"], "zstd")
        self.assertEqual(parsed["swap_priority"], 100)
        self.assertEqual(parsed["fs_type"], "swap")

        parsed["zram_size"] = "ram / 2"
        parsed["compression_algorithm"] = "lz4"
        rendered = config_structured.zram_render(parsed, orig_text=sample)
        self.assertIn("# ZRAM comment", rendered)
        reparsed = config_structured.zram_parse(rendered)
        self.assertEqual(reparsed["zram_size"], "ram / 2")
        self.assertEqual(reparsed["compression_algorithm"], "lz4")

        self.assertEqual(config_structured.zram_eval_size_mib("16384", 32768), 16384)
        self.assertEqual(config_structured.zram_eval_size_mib("ram / 2", 32768), 16384)
        self.assertEqual(config_structured.zram_eval_size_mib("min(ram / 2, 8192)", 32768), 8192)
        self.assertIsNone(config_structured.zram_eval_size_mib("__import__('os').system('id')", 32768))

    def test_earlyoom_args_round_trip_with_avoid_prefer_regex_quoting(self):
        sample = (
            "# Header comment\n"
            "EARLYOOM_ARGS=\"-m 5,2.5 -s 70,66 -r 3600 "
            "--avoid '^(niri|systemd|steam|cs2)$' "
            "--prefer '^(chrome|firefox|rustc)$'\"\n"
        )
        parsed = config_structured.earlyoom_parse(sample)
        self.assertEqual(parsed["mem_warn"], "5")
        self.assertEqual(parsed["mem_kill"], "2.5")
        self.assertEqual(parsed["swap_warn"], "70")
        self.assertEqual(parsed["swap_kill"], "66")
        self.assertEqual(parsed["report_interval"], 3600)
        self.assertEqual(parsed["avoid"], ["niri", "systemd", "steam", "cs2"])
        self.assertEqual(parsed["prefer"], ["chrome", "firefox", "rustc"])

        parsed["avoid"].append("antigravity")
        rendered = config_structured.earlyoom_render(parsed, orig_text=sample)
        self.assertIn("# Header comment", rendered)
        self.assertIn("--avoid '^(niri|systemd|steam|cs2|antigravity)$'", rendered)

        reparsed = config_structured.earlyoom_parse(rendered)
        self.assertEqual(reparsed["avoid"], ["niri", "systemd", "steam", "cs2", "antigravity"])
        self.assertEqual(reparsed["prefer"], ["chrome", "firefox", "rustc"])
        # Verify shlex produces exact argv without broken quotes
        argv = shlex.split(reparsed["raw_args"])
        self.assertIn("^(niri|systemd|steam|cs2|antigravity)$", argv)

    def test_scx_default_round_trip_preserves_flags_and_comments(self):
        sample = (
            "# Configuration for scx.service\n"
            "SCX_SCHEDULER=scx_cosmos\n"
            "SCX_FLAGS='-s 700 -S'\n"
        )
        parsed = config_structured.scx_parse(sample)
        self.assertEqual(parsed["scheduler"], "scx_cosmos")
        self.assertEqual(parsed["scheduler_line"], 2)
        self.assertEqual(parsed["flags"], "-s 700 -S")

        rendered = config_structured.scx_render("scx_lavd", orig_text=sample)
        self.assertIn("# Configuration for scx.service", rendered)
        self.assertIn("SCX_SCHEDULER=scx_lavd", rendered)
        self.assertIn("SCX_FLAGS='-s 700 -S'", rendered)

    def test_gamemode_round_trip_preserves_custom_hooks(self):
        sample = (
            "[general]\n"
            "; comment\n"
            "renice=10\n"
            "ioprio=0\n"
            "softrealtime=off\n"
            "desiredgov=powersave\n"
            "defaultgov=powersave\n"
            "\n"
            "[custom]\n"
            "start=/home/user/.config/niri/scripts/desktop perf-set gaming auto\n"
            "end=/home/user/.config/niri/scripts/desktop perf-restore-auto\n"
        )
        parsed = config_structured.gamemode_parse(sample)
        self.assertTrue(parsed["custom_managed_by_selandia"])
        parsed["renice"] = 12
        parsed["softrealtime"] = "auto"
        rendered = config_structured.gamemode_render(parsed, orig_text=sample)
        self.assertIn("renice=12", rendered)
        self.assertIn("softrealtime=auto", rendered)
        self.assertIn("start=/home/user/.config/niri/scripts/desktop perf-set gaming auto", rendered)

    def test_niri_games_layout_and_input_structured_editors_validate_with_niri(self):
        games_text = (ROOT / "niri/conf/window-rules-games.kdl").read_text(encoding="utf-8")
        rules = config_structured.games_rules_parse(games_text)
        self.assertGreaterEqual(len(rules), 1)
        self.assertIsNotNone(rules[0]["variable_refresh_rate"])

        toggled = config_structured.games_rules_set_vrr(games_text, 0, not rules[0]["variable_refresh_rate"])
        rules2 = config_structured.games_rules_parse(toggled)
        self.assertEqual(rules2[0]["variable_refresh_rate"], not rules[0]["variable_refresh_rate"])

        added = config_structured.games_rules_add_rule(
            games_text, app_id=r"^steam_app_99999$", title="^DemoGame$",
            open_fullscreen=True, variable_refresh_rate=True, comment="Test Game",
        )
        rules3 = config_structured.games_rules_parse(added)
        self.assertEqual(len(rules3), len(rules) + 1)

        layout_text = (ROOT / "niri/conf/layout.kdl").read_text(encoding="utf-8")
        lp = config_structured.layout_parse(layout_text)
        lp["preset_column_widths"] = [0.33333, 0.5, 0.75, 1.0]
        lp["shadow"]["softness"] = 32
        lp["tab_indicator"]["position"] = "bottom"
        layout_rendered = config_structured.layout_render(lp, orig_text=layout_text)
        self.assertNotIn("#9da8ff", layout_rendered)
        self.assertIn('position "bottom"', layout_rendered)

        input_text = (ROOT / "niri/conf/input.kdl").read_text(encoding="utf-8")
        input_rendered = config_structured.input_set_cursor_theme(input_text, "Adwaita")
        self.assertIn('xcursor-theme "Adwaita"', input_rendered)

        if shutil.which("niri"):
            with tempfile.TemporaryDirectory(prefix="selandia-kdl-struct-") as tmp:
                stage = Path(tmp) / "niri"
                shutil.copytree(ROOT / "niri", stage, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "assets"))
                (stage / "conf/window-rules-games.kdl").write_text(added, encoding="utf-8")
                (stage / "conf/layout.kdl").write_text(layout_rendered, encoding="utf-8")
                (stage / "conf/input.kdl").write_text(input_rendered, encoding="utf-8")
                res = subprocess.run(
                    ["niri", "validate", "-c", str(stage / "config.kdl")],
                    capture_output=True, text=True, timeout=6,
                )
                self.assertEqual(res.returncode, 0, res.stderr)

    def test_diff_against_disk_concurrent_change_and_backlinks(self):
        with tempfile.TemporaryDirectory(prefix="selandia-diff-") as tmp:
            niri_dir = Path(tmp) / "niri"
            shutil.copytree(ROOT / "niri", niri_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "assets"))
            orig = cfg_be.read_config("niri.workspaces", base=niri_dir)
            proposed = orig["content"] + "// line added\n"
            diff = cfg_be.diff_against_disk(
                "niri.workspaces", proposed, base=niri_dir,
                loaded_hash=orig["sha256"], loaded_mtime_ns=orig["mtime_ns"],
            )
            self.assertFalse(diff["changed_on_disk"])
            self.assertEqual(diff["stats"], (1, 0))
            self.assertEqual(len(diff["hunks"]), 1)

            # Simulate concurrent external modification on disk
            (niri_dir / "conf/workspaces.kdl").write_text(orig["content"] + "// external edit\n", encoding="utf-8")
            diff2 = cfg_be.diff_against_disk(
                "niri.workspaces", proposed, base=niri_dir,
                loaded_hash=orig["sha256"], loaded_mtime_ns=orig["mtime_ns"],
            )
            self.assertTrue(diff2["changed_on_disk"])

        # Verify locate_key and bidirectional backlinks
        self.assertIsNotNone(cfg_be.locate_key("niri.games", "perf.gaming_vrr"))
        links_zram = cfg_be.bindings_for("sys.sysctl_zram")
        self.assertTrue(any(lk["page"] == "performance" and lk["subtab"] == "memory" for lk in links_zram))
        links_pw = cfg_be.bindings_for("desk.pipewire")
        self.assertTrue(any(lk["page"] == "sound" for lk in links_pw))


if __name__ == "__main__":
    unittest.main()
