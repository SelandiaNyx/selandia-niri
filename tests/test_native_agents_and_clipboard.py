"""Unit tests for Tier-1 native replacements: Polkit/BlueZ agent, visual clipboard & autostart cleanup."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "niri/shell"))

import clipboard_menu
import polkit_agent
import session_cleanup
import session_settings


class NativePolkitAndBluezAgentTests(unittest.TestCase):
    def test_dbus_introspection_xml_parses_cleanly(self):
        pk_node = Gio.DBusNodeInfo.new_for_xml(polkit_agent.POLKIT_AGENT_XML)
        self.assertEqual(pk_node.interfaces[0].name, "org.freedesktop.PolicyKit1.AuthenticationAgent")
        pk_methods = {m.name for m in pk_node.interfaces[0].methods}
        self.assertEqual(pk_methods, {"BeginAuthentication", "CancelAuthentication"})

        bz_node = Gio.DBusNodeInfo.new_for_xml(polkit_agent.BLUEZ_AGENT_XML)
        self.assertEqual(bz_node.interfaces[0].name, "org.bluez.Agent1")
        bz_methods = {m.name for m in bz_node.interfaces[0].methods}
        self.assertTrue({"RequestConfirmation", "RequestPinCode", "RequestPasskey", "Cancel"}.issubset(bz_methods))

    def test_parse_identities_prioritizes_current_user_and_resolves_names(self):
        uid = os.getuid()
        items = polkit_agent.parse_identities([
            ("unix-user", {"uid": 0}),
            ("unix-user", {"uid": uid}),
        ])
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["uid"], uid)
        self.assertEqual(items[1]["uid"], 0)
        self.assertIsNotNone(items[0]["identity"])

    def test_format_passkey_zero_pads_and_groups(self):
        self.assertEqual(polkit_agent.format_passkey(42), "000 042")
        self.assertEqual(polkit_agent.format_passkey(482910), "482 910")

    def test_polkit_dialog_multi_step_2fa_and_retry_cap(self):
        from unittest.mock import MagicMock

        dlg = object.__new__(polkit_agent.PolkitAuthDialog)
        dlg.preview = False
        dlg._finished = False
        dlg._authenticating = True
        dlg._attempts = 0
        dlg._last_error = ""
        dlg.session = MagicMock()
        dlg.prompt_label = MagicMock()
        dlg.entry = MagicMock()
        dlg.entry.get_text.return_value = "123456"
        dlg.reveal_btn = MagicMock()
        dlg.reveal_btn.get_active.return_value = False
        dlg.auth_btn = MagicMock()
        dlg.info_label = MagicMock()
        dlg.error_label = MagicMock()
        dlg.window = MagicMock()
        finished_calls = []
        dlg.on_done = lambda *a: finished_calls.append(a)
        dlg._start_session = MagicMock()

        # Second PAM prompt (e.g. TOTP 2FA) MUST unlock _authenticating so submit() works.
        dlg._on_request(dlg.session, "Verification code:", True)
        self.assertFalse(dlg._authenticating)
        dlg.submit()
        dlg.session.response.assert_called_once_with("123456")
        self.assertTrue(dlg._authenticating)

        # PAM show-error detail must be preserved instead of overwritten, and capped at MAX_AUTH_ATTEMPTS.
        for idx in range(polkit_agent.MAX_AUTH_ATTEMPTS):
            sess = MagicMock()
            dlg.session = sess
            dlg._on_show_error(sess, f"Account locked step {idx}")
            dlg._on_completed(sess, False)
        self.assertEqual(len(finished_calls), 1)
        self.assertFalse(finished_calls[0][0])
        self.assertFalse(finished_calls[0][1])
        self.assertIn("Account locked step", finished_calls[0][3])

    def test_native_agent_reregisters_on_daemon_restart(self):
        from gi.repository import GLib
        from unittest.mock import MagicMock

        agent = object.__new__(polkit_agent.NativeSystemAgent)
        agent.polkit_reg_id = 1
        agent.polkit_registered = True
        agent.polkit_subject = ("unix-session", {"session-id": GLib.Variant("s", "1")})
        agent.active_polkit = {}
        agent.bluez_reg_id = 2
        agent.bluez_registered = True
        agent.active_bluez = None
        agent._register_polkit_agent = MagicMock()
        agent._register_bluez_agent = MagicMock()

        # polkitd disappears then reappears
        agent._on_name_owner_changed(None, None, None, None, "NameOwnerChanged",
                                     GLib.Variant("(sss)", ("org.freedesktop.PolicyKit1", ":1.10", "")))
        self.assertFalse(agent.polkit_registered)
        agent._register_polkit_agent.assert_not_called()

        agent._on_name_owner_changed(None, None, None, None, "NameOwnerChanged",
                                     GLib.Variant("(sss)", ("org.freedesktop.PolicyKit1", "", ":1.99")))
        agent._register_polkit_agent.assert_called_once()

        # bluetoothd restarts
        agent._on_name_owner_changed(None, None, None, None, "NameOwnerChanged",
                                     GLib.Variant("(sss)", ("org.bluez", ":1.20", ":1.105")))
        agent._register_bluez_agent.assert_called_once()


class NativeClipboardManagerTests(unittest.TestCase):
    def test_parse_entries_detects_text_and_binary_images(self):
        sample = (
            "101\tHello Selandia Niri\n"
            "102\t[[ binary data 48 KiB png 1920x1080 ]]\n"
            "103\thttps://archlinux.org/\n"
            "104\t[[ binary data 12 KiB jpeg 640x480 ]]\n"
        )
        entries = clipboard_menu.parse_entries(sample)
        self.assertEqual(len(entries), 4)
        self.assertFalse(entries[0]["is_image"])
        self.assertEqual(entries[0]["id"], "101")
        self.assertTrue(entries[1]["is_image"])
        self.assertFalse(entries[2]["is_image"])
        self.assertTrue(entries[3]["is_image"])

    def test_no_shell_module_captures_wl_copy_pipes(self):
        """Regression guard: wl-copy forks a daemon inheriting stdout/stderr FDs,
        so capture_output=True hangs until timeout and breaks clipboard paste."""
        import ast
        shell_dir = Path(__file__).resolve().parents[1] / "niri/shell"
        for py_file in sorted(shell_dir.glob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                has_wl_copy = any(
                    isinstance(sub, ast.Constant) and sub.value == "wl-copy"
                    for sub in ast.walk(node)
                )
                if not has_wl_copy:
                    continue
                for kw in node.keywords:
                    if kw.arg == "capture_output" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        self.fail(f"{py_file.name}:{node.lineno} calls wl-copy with capture_output=True (causes 5s hang!)")

    def test_copy_entry_uses_devnull_and_terminal_detection_works(self):
        calls = []

        def _fake_run(argv, **kwargs):
            calls.append((argv, kwargs))
            class _Res:
                returncode = 0
                stdout = b"hello world"
            return _Res()

        with patch.object(clipboard_menu.subprocess, "run", side_effect=_fake_run):
            clipboard_menu.copy_entry("42\thello world")
        self.assertEqual(calls[0][0], ["cliphist", "decode"])
        self.assertEqual(calls[1][0], ["wl-copy"])
        self.assertFalse(calls[1][1].get("capture_output", False))
        self.assertEqual(calls[1][1].get("stdout"), clipboard_menu.subprocess.DEVNULL)
        self.assertEqual(calls[1][1].get("stderr"), clipboard_menu.subprocess.DEVNULL)

        # Terminal vs normal window detection for Ctrl+Shift+V vs Ctrl+V auto-paste
        for app_id, expected in (
            ("Alacritty", True),
            ("kitty", True),
            ("foot", True),
            ("org.wezfurlong.wezterm", True),
            ("google-chrome", False),
            ("antigravity", False),
        ):
            with patch.dict(os.environ, {"NIRI_SOCKET": "/tmp/fake.sock"}), \
                 patch.object(clipboard_menu.shutil, "which", return_value="/usr/bin/niri"), \
                 patch.object(clipboard_menu.subprocess, "run") as m_run:
                m_run.return_value.returncode = 0
                m_run.return_value.stdout = f'{{"app_id": "{app_id}"}}'
                self.assertEqual(clipboard_menu.detect_target_is_terminal(), expected, app_id)

    def test_cliphist_store_wrapper_filters_sensitive_and_password_manager_hint(self):
        import subprocess
        root = Path(__file__).resolve().parents[1]
        wrapper = root / "niri/scripts/cliphist-store"
        with tempfile.TemporaryDirectory(prefix="selandia-clip-filter-") as tmp:
            tbin = Path(tmp) / "bin"
            tbin.mkdir()
            log = Path(tmp) / "stored.txt"
            fake_cliphist = tbin / "cliphist"
            fake_cliphist.write_text(f"#!/usr/bin/env bash\ncat >> {str(log)!r}\n")
            fake_cliphist.chmod(0o755)
            fake_paste = tbin / "wl-paste"
            fake_paste.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "${FAKE_MIME_TYPES:-text/plain}"\n')
            fake_paste.chmod(0o755)
            base_env = dict(os.environ, PATH=f"{tbin}:{os.environ.get('PATH', '')}")

            # 1. CLIPBOARD_STATE=sensitive must be dropped
            subprocess.run([str(wrapper)], input="secret-state", text=True,
                           env=dict(base_env, CLIPBOARD_STATE="sensitive"), check=True)
            # 2. x-kde-passwordManagerHint MIME type must be dropped
            subprocess.run([str(wrapper)], input="secret-mime", text=True,
                           env=dict(base_env, FAKE_MIME_TYPES="text/plain\nx-kde-passwordManagerHint"), check=True)
            # 3. Normal text must be forwarded to cliphist store
            subprocess.run([str(wrapper)], input="normal-note\n", text=True,
                           env=dict(base_env, CLIPBOARD_STATE="data", FAKE_MIME_TYPES="text/plain"), check=True)
            self.assertEqual(log.read_text(encoding="utf-8"), "normal-note\n")

    def test_thumbnail_cache_uses_private_0700_dir_and_0600_files(self):
        from gi.repository import GdkPixbuf
        pix = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 16, 16)
        ok, png_bytes = pix.save_to_bufferv("png", [], [])
        self.assertTrue(ok)
        with tempfile.TemporaryDirectory(prefix="selandia-thumbs-") as tmp:
            with patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}):
                class _Res:
                    returncode = 0
                    stdout = png_bytes
                with patch.object(clipboard_menu.subprocess, "run", return_value=_Res()):
                    loaded = clipboard_menu.decode_thumbnail("77\t[[ binary data 1 KiB png 16x16 ]]", item_id="77")
                self.assertIsNotNone(loaded)
                thumb_dir = Path(tmp) / "selandia-niri" / "cliphist-thumbs"
                thumb_file = thumb_dir / "77-84x48.png"
                self.assertTrue(thumb_file.is_file())
                self.assertEqual(thumb_dir.stat().st_mode & 0o777, 0o700)
                self.assertEqual(thumb_file.stat().st_mode & 0o777, 0o600)

    def test_screencast_privacy_rules_cover_password_managers_and_sensitive_layers(self):
        root = Path(__file__).resolve().parents[1]
        windows_kdl = (root / "niri/conf/windows.kdl").read_text(encoding="utf-8")
        layers_kdl = (root / "niri/conf/layer-rules.kdl").read_text(encoding="utf-8")
        self.assertIn("(?i)", windows_kdl)
        self.assertIn("bitwarden", windows_kdl.lower())
        self.assertIn('block-out-from "screen-capture"', windows_kdl)
        for ns in ("swaync-notification-window", "swaync-control-center", "selandia-polkit", "selandia-clipboard"):
            self.assertIn(ns, layers_kdl)
        self.assertIn('block-out-from "screencast"', layers_kdl)


class ReversibleSessionCleanupTests(unittest.TestCase):
    def test_niri_autostart_shadows_are_created_and_cleanly_restored(self):
        with tempfile.TemporaryDirectory(prefix="selandia-cleanup-") as tmp:
            root = Path(tmp)
            cfg = root / "config"
            state = root / "state/session-settings-backup.json"
            written = session_cleanup.ensure(home=cfg, state_path=state)
            self.assertEqual(sorted(written), ["blueman.desktop", "nm-applet.desktop"])
            self.assertIn("NotShowIn=niri;", (cfg / "autostart/blueman.desktop").read_text())
            self.assertIn("NotShowIn=KDE;GNOME;niri;", (cfg / "autostart/nm-applet.desktop").read_text())

            # Idempotent second run writes nothing.
            self.assertEqual(session_cleanup.ensure(home=cfg, state_path=state), [])

            # Uninstall restore removes both shadows cleanly.
            restored = session_settings.restore(cfg, state_path=state)
            self.assertEqual(len(restored["restored"]), 2)
            self.assertFalse((cfg / "autostart/blueman.desktop").exists())
            self.assertFalse((cfg / "autostart/nm-applet.desktop").exists())

    def test_preexisting_user_custom_autostart_is_never_overwritten(self):
        with tempfile.TemporaryDirectory(prefix="selandia-cleanup-custom-") as tmp:
            root = Path(tmp)
            cfg = root / "config"
            state = root / "state/session-settings-backup.json"
            custom = cfg / "autostart/nm-applet.desktop"
            custom.parent.mkdir(parents=True)
            custom.write_text("[Desktop Entry]\nName=Custom NM\n")
            written = session_cleanup.ensure(home=cfg, state_path=state)
            self.assertEqual(written, ["blueman.desktop"])
            self.assertEqual(custom.read_text(), "[Desktop Entry]\nName=Custom NM\n")


if __name__ == "__main__":
    unittest.main()
