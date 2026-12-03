"""Regression tests for defects discovered during the full-project combinatorial & fuzz smoke audits.

Covers all Wave 1 (15) and Wave 2 (32) production fixes across Security/Polkit/AST,
System/Network/Bluetooth/Storage/Journal/Steam/AI backends, KDL/INI/Metrics/Playlist parsers,
GTK3 Canvas/Preferences UI, State Corruption Recovery, Concurrency Locking, and Deploy/Transactions.
"""
from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "niri/shell"))
sys.path.insert(0, str(ROOT / "tools"))

import ai_backend
import bluetooth_backend
import bluetooth_policy
import component_preferences
import config_files_backend
import config_structured
import deploy
import desktop_settings
import gpu_routing_backend as grb
import journal_backend
import kdl_resolver
import language_settings
import live_update
import metrics
import navigation_catalog as nav_cat
import network_backend
import package_docker_backend as docker_be
import performance_backend
import polkit_helper
import power_actions
import security_backend
import session_settings
import sleep_guard
import steam_workshop
import storage_backend
import system_tweaks_backend
import systemd_backend as sysd
import transactions
import wallpaper_playlist


def _fake_pkexec_runner():
    calls: list[list[str]] = []

    def _run(argv, **_kwargs):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "ok\n", "")

    return calls, _run


class TestSecurityValidationRegressions(unittest.TestCase):
    def test_run_privileged_rejects_spoofed_binary_paths(self):
        spoofed = (
            ["/tmp/evil/systemctl", "restart", "foo.service"],
            ["/home/user/ufw", "status"],
            ["./systemctl", "daemon-reload"],
            ["../tmp/sysctl", "--system"],
            ["/tmp/install", "-m", "0644", "a", "b"],
            ["bin\\systemctl", "status"],
        )
        for argv in spoofed:
            calls, fake_run = _fake_pkexec_runner()
            with patch.object(polkit_helper.shutil, "which", side_effect=lambda x: f"/usr/bin/{x}"), \
                 patch.object(polkit_helper.subprocess, "run", side_effect=fake_run):
                with self.assertRaises(ValueError, msg=f"Should reject {argv!r}"):
                    polkit_helper.run_privileged(argv)
                self.assertEqual(calls, [])

    def test_run_privileged_allows_bare_allowlisted_binary(self):
        calls, fake_run = _fake_pkexec_runner()
        with patch.object(polkit_helper.shutil, "which", side_effect=lambda x: f"/usr/bin/{x}"), \
             patch.object(polkit_helper.subprocess, "run", side_effect=fake_run):
            out = polkit_helper.run_privileged(["systemctl", "daemon-reload"])
        self.assertEqual(out, "ok")
        self.assertEqual(calls, [["/usr/bin/pkexec", "/usr/bin/systemctl", "daemon-reload"]])

    def test_set_sysctl_rejects_bool_and_float(self):
        for bad_val in (True, False, 10.9, 60.0, "60"):
            calls, fake_run = _fake_pkexec_runner()
            with patch.object(polkit_helper.shutil, "which", side_effect=lambda x: f"/usr/bin/{x}"), \
                 patch.object(polkit_helper.subprocess, "run", side_effect=fake_run):
                with self.assertRaises(ValueError, msg=f"Should reject {bad_val!r}"):
                    polkit_helper.set_sysctl("vm.swappiness", bad_val)  # type: ignore[arg-type]
                self.assertEqual(calls, [])

    def test_ufw_command_port_bounds_reversed_range_and_unicode_delete(self):
        invalid_cmds = (
            ["allow", "99999/tcp"],
            ["allow", "65536/udp"],
            ["allow", "65536"],
            ["allow", "8080:80/tcp"],
            ["deny", "1000:70000/udp"],
            ["delete", "\u0662"],
            ["delete", "0"],
            ["enable", "extra-arg"],
        )
        for args in invalid_cmds:
            calls, fake_run = _fake_pkexec_runner()
            with patch.object(polkit_helper.shutil, "which", side_effect=lambda x: f"/usr/bin/{x}"), \
                 patch.object(polkit_helper.subprocess, "run", side_effect=fake_run):
                with self.assertRaises(ValueError, msg=f"Should reject UFW {args!r}"):
                    polkit_helper.ufw_command(args)
                self.assertEqual(calls, [])

        # Boundary valid cases must remain accepted
        for args in (["allow", "1:65535/tcp"], ["allow", "65535/udp"], ["delete", "12"]):
            calls, fake_run = _fake_pkexec_runner()
            with patch.object(polkit_helper.shutil, "which", side_effect=lambda x: f"/usr/bin/{x}"), \
                 patch.object(polkit_helper.subprocess, "run", side_effect=fake_run):
                polkit_helper.ufw_command(args)
            self.assertEqual(len(calls), 1)

    def test_systemd_control_unit_validates_scope_and_user_unit_name(self):
        for scope, unit, action in (
            ("root", "foo.service", "restart"),
            ("global", "foo.service", "start"),
            ("user", "foo.service; id", "restart"),
            ("user", "../etc/passwd", "stop"),
            ("user", "", "start"),
        ):
            calls = []
            with patch.object(sysd, "_systemctl", side_effect=lambda *a, **kw: (calls.append(a), MagicMock(returncode=0, stdout="", stderr=""))[1]), \
                 patch.object(polkit_helper, "run_privileged", side_effect=lambda *a, **kw: (calls.append(a), "ok")[1]):
                with self.assertRaises(ValueError, msg=f"Should reject ({scope!r}, {unit!r}, {action!r})"):
                    sysd.control_unit(scope, unit, action)
                self.assertEqual(calls, [])

    def test_docker_control_container_rejects_option_injection(self):
        for bad_name in ("--help", "-t", "--signal=KILL", "-a", ".hidden", "_leading"):
            calls = []
            with patch.object(docker_be, "_capture", side_effect=lambda argv, **kw: (calls.append(argv), (0, "ok", ""))[1]):
                with self.assertRaises(ValueError, msg=f"Should reject container name {bad_name!r}"):
                    docker_be.control_container(bad_name, "stop")
                self.assertEqual(calls, [])

        calls = []
        with patch.object(docker_be, "_capture", side_effect=lambda argv, **kw: (calls.append(argv), (0, "ok", ""))[1]):
            docker_be.control_container("my-app_1.0", "restart")
        self.assertEqual(calls, [["docker", "restart", "my-app_1.0"]])


class TestGpuAndKdlRegressions(unittest.TestCase):
    def test_xdg_user_hidden_or_nodisplay_masks_system_desktop_entry(self):
        for mask_line in ("Hidden=true", "NoDisplay=true"):
            with self.subTest(mask=mask_line), tempfile.TemporaryDirectory(prefix="selandia-xdg-mask-") as td:
                root = Path(td)
                sys_d = root / "sys"
                usr_d = root / "usr"
                sys_d.mkdir()
                usr_d.mkdir()
                (sys_d / "masked.desktop").write_text(
                    "[Desktop Entry]\nType=Application\nName=System App\nExec=/usr/bin/sysapp\n",
                    encoding="utf-8",
                )
                (usr_d / "masked.desktop").write_text(
                    f"[Desktop Entry]\nType=Application\nName=System App\nExec=/usr/bin/sysapp\n{mask_line}\n",
                    encoding="utf-8",
                )
                (sys_d / "visible.desktop").write_text(
                    "[Desktop Entry]\nType=Application\nName=Visible App\nExec=/usr/bin/visapp\n",
                    encoding="utf-8",
                )
                ids = [app["desktop_id"] for app in grb.list_installed_apps(user_dir=usr_d, system_dirs=[sys_d], prefer_zh=False)]
                self.assertNotIn("masked.desktop", ids)
                self.assertIn("visible.desktop", ids)

    def test_games_rules_set_vrr_handles_kdl_comments_escapes_and_raw_strings(self):
        cases = (
            (
                "line_comment_unbalanced_quote",
                'window-rule {\n'
                '    // comment with unbalanced " quote and } brace\n'
                '    match app-id="^foo$"\n'
                '    variable-refresh-rate true\n'
                '}\n'
                'window-rule {\n'
                '    match app-id="^bar$"\n'
                '    variable-refresh-rate false\n'
                '}\n',
            ),
            (
                "escaped_backslash_before_closing_quote",
                'window-rule {\n'
                '    match app-id="foo\\\\"\n'
                '    variable-refresh-rate true\n'
                '}\n'
                'window-rule {\n'
                '    match app-id="bar"\n'
                '    variable-refresh-rate false\n'
                '}\n',
            ),
            (
                "raw_string_and_nested_block_comment",
                '/* outer /* nested } */ comment */\n'
                '/- window-rule {\n'
                '    match app-id="disabled"\n'
                '}\n'
                'window-rule {\n'
                '    match app-id=r#"foo } \\"#\n'
                '    variable-refresh-rate true\n'
                '}\n'
                'window-rule {\n'
                '    match app-id="bar"\n'
                '    variable-refresh-rate false\n'
                '}\n',
            ),
        )
        for label, kdl in cases:
            with self.subTest(case=label):
                parsed_before = config_structured.games_rules_parse(kdl)
                self.assertEqual(len(parsed_before), 2)
                updated = config_structured.games_rules_set_vrr(kdl, 1, True)
                parsed_after = config_structured.games_rules_parse(updated)
                self.assertEqual(len(parsed_after), 2)
                self.assertIs(parsed_after[0]["variable_refresh_rate"], True)
                self.assertIs(parsed_after[1]["variable_refresh_rate"], True)


class TestUiSubtabsIconsAndDeployRegressions(unittest.TestCase):
    def test_required_sources_includes_live_update(self):
        self.assertIn("tools/live_update.py", deploy.REQUIRED_SOURCES)
        self.assertTrue((ROOT / "tools/live_update.py").is_file())

    def test_sound_setting_index_entries_do_not_reference_missing_subtabs(self):
        sound_entries = [entry for entry in nav_cat.SETTING_INDEX if entry[2] == "sound"]
        self.assertGreaterEqual(len(sound_entries), 3)
        for en, _zh, _page, subtab, _kw in sound_entries:
            self.assertIsNone(subtab, f"Sound setting {en!r} must not reference nonexistent subtab {subtab!r}")

    def test_configs_and_services_pages_subtab_contract(self):
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
        import panel_configs
        import panel_services

        class _StubPanel:
            panel_width = 1280
            alive = True

            def work(self, *_a, **_kw):
                pass

            def feedback(self, *_a, **_kw):
                pass

            def select_control_tab(self, *_a, **_kw):
                pass

            def open_unit_logs(self, *_a, **_kw):
                pass

        panel = _StubPanel()
        cfg = panel_configs.ConfigsPage(panel)
        self.addCleanup(cfg.destroy)
        self.assertEqual(cfg.subtabs.current, "niri")
        cfg.cycle_subtab(1)
        self.assertEqual(cfg.subtabs.current, "desktop")
        cfg.cycle_subtab(1)
        self.assertEqual(cfg.subtabs.current, "system")
        cfg.cycle_subtab(-1)
        self.assertEqual(cfg.subtabs.current, "desktop")

        svc = panel_services.ServicesPage(panel)
        self.addCleanup(svc.destroy)
        self.assertEqual(svc.subtabs.current, "desktop")
        # Clicking the already-active tab must not leave 0 active tabs
        svc._tab_buttons["desktop"].set_active(False)
        self.assertTrue(svc._tab_buttons["desktop"].get_active())
        svc.select_subtab("user")
        self.assertEqual(svc.scope, "user")
        self.assertEqual(svc.subtabs.current, "user")
        svc.cycle_subtab(1)
        self.assertEqual(svc.scope, "system")
        svc.cycle_subtab(-1)
        self.assertEqual(svc.scope, "user")
        self.assertIsInstance(svc, Gtk.Widget)

    def test_all_referenced_symbolic_icons_exist_in_active_gtk_theme(self):
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
        import control_widgets

        control_widgets.prepare_icon_theme()
        theme = Gtk.IconTheme.get_default()
        if theme is None:
            self.skipTest("No default GTK IconTheme in headless test environment")

        icons: set[str] = set()
        for _k, _en, _zh, glyph, _g, _kw in nav_cat.PAGES:
            icons.add(glyph)
        for _aid, _en, _zh, glyph, _kw in nav_cat.QUICK_ACTIONS:
            icons.add(glyph)
        for path in sorted((ROOT / "niri/shell").glob("*.py")):
            txt = path.read_text(encoding="utf-8")
            for match in re.findall(r"""['"]([a-z0-9-]+-symbolic)['"]""", txt):
                if match != control_widgets.EXTENSION_NAME:
                    icons.add(match)

        missing = sorted(ic for ic in icons if not theme.has_icon(ic))
        self.assertEqual(missing, [], f"Missing symbolic icons in active GTK icon theme: {missing}")


class TestWave2SecurityAndFuzzRegressions(unittest.TestCase):
    def test_ast_forbids_eval_and_exec_across_shell_and_tools(self):
        forbidden = []
        for directory in (ROOT / "niri/shell", ROOT / "tools"):
            for path in sorted(directory.glob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("eval", "exec"):
                        forbidden.append(f"{path.relative_to(ROOT)}:{node.lineno}:{node.func.id}")
        self.assertEqual(forbidden, [])

    def test_zram_eval_size_mib_ast_evaluator_blocks_exponentiation_dos(self):
        self.assertEqual(config_structured.zram_eval_size_mib("ram / 2", 32768), 16384)
        self.assertEqual(config_structured.zram_eval_size_mib("min(ram / 2, 8192)", 32768), 8192)
        for bad in ("2**10000", "9**9**9", "1e999", "0/0", "-100", "__import__('os')"):
            self.assertIsNone(config_structured.zram_eval_size_mib(bad, 16384), msg=f"Should reject {bad!r}")

    def test_polkit_and_systemd_hardened_against_null_dash_dot_and_type_confusion(self):
        calls, fake_run = _fake_pkexec_runner()
        with patch.object(polkit_helper.shutil, "which", side_effect=lambda x: f"/usr/bin/{x}"), \
             patch.object(polkit_helper.subprocess, "run", side_effect=fake_run):
            for argv in (["ufw", "status\x00evil"], ["ufw", 123], ["ufw", None], "ufw"):
                with self.assertRaises(ValueError):
                    polkit_helper.run_privileged(argv)  # type: ignore[arg-type]
            for bad_unit in ("-f", "--help", ".", "..", "a..b.service", None, True, 1.5):
                with self.assertRaises(ValueError):
                    polkit_helper.systemctl_system("restart", bad_unit)  # type: ignore[arg-type]
            for bad_en in ("on", None, 1):
                with self.assertRaises(ValueError):
                    polkit_helper.tailscale_toggle(bad_en)  # type: ignore[arg-type]
            for bad_host in (None, True, 1.5):
                with self.assertRaises(ValueError):
                    polkit_helper.set_hostname(bad_host)  # type: ignore[arg-type]
            for bad_ufw in (["allow", None], ["allow", 22], 123):
                with self.assertRaises(ValueError):
                    polkit_helper.ufw_command(bad_ufw)  # type: ignore[arg-type]
            for bad_content in (None, 123):
                with self.assertRaises(ValueError):
                    polkit_helper.write_system_config("/etc/sysctl.d/99-selandia-tuning.conf", bad_content)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                security_backend.delete_ufw_rule(True)  # type: ignore[arg-type]
        self.assertEqual(calls, [])

        with patch.object(sysd, "_systemctl", return_value=MagicMock(returncode=0, stdout="[]", stderr="")):
            self.assertEqual(sysd.list_units("user", query=None), [])  # type: ignore[arg-type]
            for bad_unit in ("-flag", "--system", ".."):
                with self.assertRaises(ValueError):
                    sysd.control_unit("user", bad_unit, "restart")

    def test_network_bluetooth_storage_and_journal_input_validation(self):
        net_calls = []
        with patch.object(network_backend, "_run", side_effect=lambda argv, **k: (net_calls.append(argv), "")[1]):
            for bad_uuid in ("", "--help", "-h", "../etc/shadow", "uuid;id", "1234\x00", "a" * 16384, None, True):
                with self.assertRaises(ValueError):
                    network_backend.activate_profile(bad_uuid, True)  # type: ignore[arg-type]
                with self.assertRaises(ValueError):
                    network_backend.forget_profile(bad_uuid)  # type: ignore[arg-type]
            for bad_ssid, bad_pw in (("--rescan", ""), ("A" * 16384, ""), (None, ""), ("Valid", "p" * 16384), ("Valid", 12345678)):
                with self.assertRaises(ValueError):
                    network_backend.connect_wifi(bad_ssid, bad_pw)  # type: ignore[arg-type]
            for bad_ssid, bad_pw in (("--flag", ""), ("A" * 16384, ""), (None, ""), ("MyAP", "p" * 16384)):
                with self.assertRaises(ValueError):
                    network_backend.toggle_hotspot(True, ssid=bad_ssid, password=bad_pw)  # type: ignore[arg-type]
        self.assertEqual(net_calls, [])

        fake_bus = MagicMock()
        with patch.object(bluetooth_backend, "_bus", return_value=fake_bus):
            for bad_path in ("", "/", "/org/freedesktop/DBus", "/org/bluez/../etc/shadow", "/org/bluez/hci0\x00", "--help", None, True):
                with self.assertRaises(ValueError):
                    bluetooth_backend.set_power(bad_path, True)  # type: ignore[arg-type]
                with self.assertRaises(ValueError):
                    bluetooth_backend.pair_device(bad_path)  # type: ignore[arg-type]
                with self.assertRaises(ValueError):
                    bluetooth_backend.remove_device(bad_path, "/org/bluez/hci0/dev_AA_BB")  # type: ignore[arg-type]
        self.assertEqual(fake_bus.call_sync.call_count, 0)

        st_calls = []
        with patch.object(storage_backend.shutil, "which", return_value="/usr/bin/udisksctl"), \
             patch.object(storage_backend.subprocess, "run", side_effect=lambda *a, **k: (st_calls.append(a[0]), MagicMock(returncode=0, stdout="ok", stderr=""))[1]):
            for bad_dev in ("", "/etc/shadow", "/dev/../etc/passwd", "--help", "/dev/sda1;id", "/dev/sda1\x00", None, True):
                with self.assertRaises(ValueError):
                    storage_backend.mount_partition(bad_dev)  # type: ignore[arg-type]
                with self.assertRaises(ValueError):
                    storage_backend.unmount_partition(bad_dev)  # type: ignore[arg-type]
        self.assertEqual(st_calls, [])

        j_calls = []
        with patch.object(journal_backend.shutil, "which", return_value="/usr/bin/journalctl"), \
             patch.object(journal_backend.subprocess, "run", side_effect=lambda argv, **k: (j_calls.append(argv), MagicMock(returncode=0, stdout="", stderr=""))[1]):
            for bad_kw in ({"scope": "root"}, {"scope": None}, {"limit": -5}, {"limit": 1.5}, {"limit": True}):
                with self.assertRaises(ValueError):
                    journal_backend.read_logs(**bad_kw)  # type: ignore[arg-type]
            self.assertEqual(j_calls, [])
            self.assertEqual(journal_backend.read_logs(unit="--system", query=None), [])  # type: ignore[arg-type]
            self.assertTrue(all("-u" not in argv for argv in j_calls))

    def test_config_files_power_ai_and_steam_workshop_hardening(self):
        for bad_spec in ("../../tmp", "/etc", "niri.main\x00", "unknown.spec"):
            with self.assertRaises(ValueError):
                config_files_backend.list_backups(bad_spec)
        for bad_content in (None, 123, True):
            ok, msg = config_files_backend.validate_content("desk.swaylock", bad_content)  # type: ignore[arg-type]
            self.assertFalse(ok)
            self.assertIsInstance(msg, str)

        for bad_status in (lambda: None, lambda: "awake", lambda: 1):
            reason = power_actions.blocked_reason(status=bad_status)
            self.assertTrue(isinstance(reason, str) and len(reason) > 0)

        for bad_cfg in (
            None,
            ["ollama"],
            {"provider": "ollama", "endpoint": "http://127.0.0.1:11434/v1\r\nX-Evil: 1"},
            {"provider": "ollama", "endpoint": "http://127.0.0.1:11434/v1\x00"},
            {"provider": "ollama", "endpoint": "http://127.0.0.1:11434/a b"},
            {"provider": "ollama", "endpoint": "http://127.0.0.1:11434/" + "a" * 4096},
        ):
            with self.assertRaises(ValueError):
                ai_backend.validate_settings(bad_cfg)  # type: ignore[arg-type]

        fake_client = MagicMock()
        with patch.object(steam_workshop, "_http_session", return_value=(fake_client, {"authenticated": True, "cookies": {"sessionid": "x"}})):
            for bad_creator in ("../../sharedfiles/delete", "76561198#x", "76561198\r\nX: 1", "\u0661\u0662\u0663", "\u00b2\u00b3"):
                res = steam_workshop.fetch_comments("123456", bad_creator)
                self.assertEqual(res["comments"], [])
                with self.assertRaises(ValueError):
                    steam_workshop.post_comment("123456", bad_creator, "hi")
            for bad_wid in ("\u0661\u0662\u0663", "\u00b2\u00b3", "\uff11\uff12\uff13", None, True):
                with self.assertRaises(ValueError):
                    steam_workshop.subscribe_item(bad_wid)  # type: ignore[arg-type]
        self.assertEqual(fake_client.get.call_count, 0)
        self.assertEqual(fake_client.post.call_count, 0)

        rows = steam_workshop._parse_comments_html(
            '<div class="commentthread_comment"><span class="commentthread_comment_timestamp" data-timestamp="\u00b2"></span></div>'
        )
        self.assertEqual(len(rows), 1)
        item = steam_workshop._normalize_item(
            {"publishedfileid": "123", "file_size": "\u00b2"},
            {"installed": {}, "subscribed": set(), "downloading": set()},
        )
        self.assertEqual(item["file_size"], 0)
        with patch.object(steam_workshop.requests, "get") as mock_get:
            for bad_url in (
                "https://user:pass@images.steamusercontent.com/a.jpg",
                "https://images.steamusercontent.com/a.jpg\r\nX-Evil: 1",
                "https://images.steamusercontent.com/a.jpg\x00",
            ):
                self.assertIsNone(steam_workshop.download_preview_image(bad_url))
            mock_get.assert_not_called()

    def test_kdl_locale_metrics_and_playlist_parser_robustness(self):
        deep = "a { " * 1500 + "} " * 1500
        self.assertIsInstance(desktop_settings.parse_nodes(deep, include_lines=True), list)
        bom_nodes = desktop_settings.parse_nodes("\ufeffinput {\n    gaps 8\n}\n", include_lines=True)
        self.assertEqual(bom_nodes[0]["name"], "input")

        with tempfile.TemporaryDirectory(prefix="selandia-kdl-inc-") as td:
            p = Path(td)
            for bad_inc in ('include "unclosed\n', 'include "foo\\u0000bar"\n'):
                (p / "config.kdl").write_text(bad_inc, encoding="utf-8")
                with self.assertRaises(RuntimeError):
                    desktop_settings._configuration_nodes(p)

        for tok in ("NaN", "Infinity", "-Infinity"):
            val = kdl_resolver.decode_kdl_atom(tok)
            self.assertFalse(isinstance(val, float))
        layout = config_structured.layout_parse("layout {\n shadow {\n softness NaN\n spread Infinity\n }\n}\n")
        self.assertIsInstance(layout["shadow"]["softness"], int)
        inp = config_structured.input_parse("cursor {\n xcursor-size NaN\n}\n")
        self.assertIsInstance(inp["xcursor_size"], int)

        with tempfile.TemporaryDirectory(prefix="selandia-loc-") as td:
            loc = Path(td) / "locale.conf"
            loc.write_text('\ufeffBAD="unclosed\nLANG=zh_CN.UTF-8\n', encoding="utf-8")
            self.assertEqual(language_settings.read_locale_conf(loc).get("LANG"), "zh_CN.UTF-8")

        for nonfin in (float("nan"), float("inf"), float("-inf")):
            self.assertEqual(metrics.format_uptime(nonfin), metrics.UNAVAILABLE)
            self.assertEqual(metrics.format_bytes(nonfin), metrics.UNAVAILABLE)
            self.assertEqual(metrics.format_rate(nonfin), metrics.UNAVAILABLE)
            self.assertEqual(metrics.format_percent(nonfin), metrics.UNAVAILABLE)

        pl = {
            "order": "random",
            "items": [
                {"path": "/tmp/a.png", "mode": "static", "enabled": True, "weight": 0},
                {"path": "/tmp/b.png", "mode": "static", "enabled": True, "weight": -5},
            ],
        }
        self.assertEqual(len(wallpaper_playlist.candidates(pl, None)), 2)


class TestWave2UiCorruptionAndConcurrencyRegressions(unittest.TestCase):
    def test_display_canvas_clamps_positive_scale_for_tiny_allocations(self):
        import display_canvas

        canvas = display_canvas.DisplayArrangeCanvas()
        self.addCleanup(canvas.destroy)
        canvas.set_outputs([{"name": "DP-1", "x": 0, "y": 0, "width": 1920, "height": 1080, "mode": "1920x1080", "scale": 1.0}])
        for w, h in ((1, 1), (48, 48), (100, 30)):
            scale, _ox, _oy = canvas._compute_transform(w, h)
            self.assertGreater(scale, 0.0, msg=f"scale must stay positive for {w}x{h}")

    def test_preferences_cycle_subtab_pre_show_and_localized_clock(self):
        import frontend_state
        import i18n
        import panel_preferences
        import panel_support

        class _StubPanel:
            panel_width = 1280
            alive = True

            def compact_label(self, text: str = "", css: str = "hint"):
                return panel_support.label(text, css, wrap=True)

            def card(self, parent, title: str | None = None):
                box = panel_support.pack(parent, panel_support.box(spacing=10, css="card"))
                if title:
                    panel_support.pack(box, panel_support.label(title, "section-title"))
                return box

            def protect_scroll_controls(self, _widget):
                pass

            def work(self, *_a, **_kw):
                pass

            def feedback(self, *_a, **_kw):
                pass

        prev_lang = i18n.get_language()
        self.addCleanup(i18n.set_language, prev_lang)
        i18n.set_language("en_US")
        with tempfile.TemporaryDirectory(prefix="selandia-pref-") as td, \
             patch.dict(os.environ, {"XDG_STATE_HOME": td}):
            frontend_state.set_value("prefs.clock_24h", False)
            page = panel_preferences.PreferencesPage(_StubPanel())
            self.addCleanup(page.destroy)
            seen = [page.subtabs.current]
            for _ in range(4):
                page.cycle_subtab(1)
                seen.append(page.subtabs.current)
            self.assertEqual(seen, ["applications", "language", "time", "startup", "applications"])
            page._tick_clock()
            self.assertNotRegex(page._live_time.get_text(), r"[\u4e00-\u9fff]")
            self.assertNotRegex(page._live_date.get_text(), r"[\u4e00-\u9fff]")
            i18n.set_language("zh_CN")
            page._tick_clock()
            self.assertRegex(page._live_date.get_text(), r"星期[一二三四五六日]")

    def test_state_corruption_recovery_across_backends_and_journals(self):
        with tempfile.TemporaryDirectory(prefix="selandia-corrupt-") as td:
            root = Path(td)
            # component_preferences invalid UTF-8 + choose_many + terminal_command
            health_log = root / "selandia-niri/component-health.jsonl"
            health_log.parent.mkdir(parents=True)
            health_log.write_bytes(b"\xff\xfeinvalid\n")
            with patch.dict(os.environ, {"XDG_STATE_HOME": str(root)}):
                self.assertIsInstance(component_preferences.stability(), dict)
            with self.assertRaises(ValueError):
                component_preferences.choose_many("bad", restart=False)  # type: ignore[arg-type]
            for bad_args in (["--config"], ["--title", "a\x00b"]):
                with self.assertRaises(ValueError):
                    component_preferences.terminal_command(bad_args, which=lambda b: f"/usr/bin/{b}")

            # session_settings.load corrupt JSON / non-dict / bad base64
            cfg = root / "cfg"
            cfg.mkdir()
            for payload in (b"", b"\xff\xfe", b"[]", b"null", b"42"):
                sp = root / "session.json"
                sp.write_bytes(payload)
                with self.assertRaises(RuntimeError):
                    session_settings.load(cfg, state_path=sp)
            sp = root / "session.json"
            sp.write_text(json.dumps({"version": 1, "config_home": str(cfg), "files": {"autostart/nm-applet.desktop": {"before": ["link"], "applied": None}}}), encoding="utf-8")
            with self.assertRaises(RuntimeError):
                session_settings.load(cfg, state_path=sp)

            # system_tweaks_backend non-dict JSON & invalid UTF-8 INI
            sw_dir = root / "swaync"
            sw_dir.mkdir()
            (sw_dir / "config.json").write_text("[]", encoding="utf-8")
            with patch.object(system_tweaks_backend, "BASE", root):
                ok, _msg = system_tweaks_backend.set_swaync_timeout(6)
                self.assertFalse(ok)
            ini = root / "settings.ini"
            ini.write_bytes(b"\xff[Settings]\nkey=old\n")
            system_tweaks_backend._set_ini_section_key(ini, "Settings", "key", "new")
            self.assertIn("key=new", ini.read_text(encoding="utf-8"))

            # performance_backend non-str reason
            perf_state = root / "selandia-niri/performance.json"
            perf_state.write_text(json.dumps({"mode": "balanced", "reason": 12345}), encoding="utf-8")
            with patch.dict(os.environ, {"XDG_STATE_HOME": str(root)}):
                self.assertEqual(performance_backend._load_saved()["reason"], "")

            # bluetooth_policy & sleep_guard invalid UTF-8 / missing files
            bt_conf = root / "main.conf"
            bt_conf.write_bytes(b"\xff[Policy]\nAutoEnable=true\n")
            self.assertTrue(bluetooth_policy.read_state(path=bt_conf)["auto_enable"])
            self.assertFalse(sleep_guard.timers_enabled(base=root / "empty-niri"))
            sg_dir = root / "niri/swayidle"
            sg_dir.mkdir(parents=True)
            (sg_dir / "config").write_bytes(b"\xff\xfe\ntimeout 300 'true'\n")
            self.assertTrue(sleep_guard.timers_enabled(base=root / "niri"))

            # transactions & live_update corrupt journals
            tx_j = root / "tx.json"
            for payload in (b"", b"\xff", b"[]", b"null", b"42"):
                tx_j.write_bytes(payload)
                with self.assertRaises(RuntimeError):
                    transactions.Transaction(tx_j, {"source": "x"}, allowed=lambda _: True)
            lu_dir = root / "lu"
            lu_dir.mkdir()
            upd = live_update.Update(root, lu_dir)
            for payload in ("[]", "null", "42"):
                upd.journal.write_text(payload, encoding="utf-8")
                with self.assertRaises(ValueError):
                    upd.read()

    def test_gpu_routing_validation_bom_and_8thread_concurrency(self):
        for bad_did in ("app\nevil.desktop", "app\revil.desktop", "a" * 300 + ".desktop", None, True):
            with self.assertRaises(ValueError):
                grb._validate_desktop_id(bad_did)  # type: ignore[arg-type]
        for bad_node in ("/dev/dri/renderD\u0661\u0662\u0668", "/dev/dri/renderD\uff11\uff12\uff18"):
            with self.assertRaises(ValueError):
                grb._validate_waydroid_target({"pci_slot": "0000:03:00.0", "render_node": bad_node, "vendor_id": "8086"})

        with tempfile.TemporaryDirectory(prefix="selandia-gpu-conc-") as td:
            root = Path(td)
            sys_d = root / "sys"
            usr_d = root / "usr"
            sys_d.mkdir()
            usr_d.mkdir()
            manifest = root / "gpu_app_prefs.json"
            runner = root / "gpu-run"
            runner.write_text("#!/bin/sh\n", encoding="utf-8")

            bom_file = sys_d / "bom.desktop"
            bom_file.write_text("\ufeff[Desktop Entry]\r\nType=Application\r\nName=BomApp\r\nExec=/usr/bin/bom\r\n", encoding="utf-8")
            parsed = grb.parse_desktop_entry(bom_file, prefer_zh=False)
            self.assertIsNotNone(parsed)
            self.assertEqual(parsed["name"], "BomApp")

            for i in range(8):
                (sys_d / f"app{i}.desktop").write_text(
                    f"[Desktop Entry]\nType=Application\nName=App{i}\nExec=/usr/bin/app{i}\n",
                    encoding="utf-8",
                )
            with ThreadPoolExecutor(max_workers=8) as pool:
                futs = [
                    pool.submit(
                        grb.set_app_gpu_preference,
                        f"app{i}.desktop",
                        "dgpu",
                        user_dir=usr_d,
                        system_dirs=[sys_d],
                        gpu_run_path=runner,
                        manifest_path=manifest,
                        refresh_db=False,
                    )
                    for i in range(8)
                ]
                for f in futs:
                    ok, _ = f.result()
                    self.assertTrue(ok)
            saved = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(set(saved.keys()), {f"app{i}.desktop" for i in range(8)})

            # Same-app toggle contention across 8 concurrent threads must never raise FileNotFoundError
            (sys_d / "shared.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Shared\nExec=/usr/bin/shared\n",
                encoding="utf-8",
            )
            with ThreadPoolExecutor(max_workers=8) as pool:
                futs = [
                    pool.submit(
                        grb.set_app_gpu_preference,
                        "shared.desktop",
                        "dgpu" if i % 2 == 0 else "default",
                        user_dir=usr_d,
                        system_dirs=[sys_d],
                        gpu_run_path=runner,
                        manifest_path=manifest,
                        refresh_db=False,
                    )
                    for i in range(16)
                ]
                for f in futs:
                    ok, _ = f.result()
                    self.assertTrue(ok)


if __name__ == "__main__":
    unittest.main()
