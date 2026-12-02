"""Compliance & regression tests for Batch 2 Audio, PipeWire, ZRAM, Over-Amp & Factory Defaults.

Covers audit items:
- [P1-A1 / P1-A2] PipeWire baseline quantum restoration, gaming/performance policy governance,
  runtime persist guard, and PipeWire user stack reload UX.
- [P1-C6] Real ZRAM active detection via /proc/swaps + dynamic comp_algorithm parsing.
- [P2-A8] Persisted audio over-amplification cap (100% / 1.0 vs 150% / 1.5) in XDG state
  respected across panel_audio, quick_controls, panel_quick, and island.
- [P1-A4] WirePlumber 0.5 stream-properties compatibility (application.id:mpv + application.name:mpv).
- [P1-A5 / P3] Factory defaults PipeWire drop-in cleanup, live pw-metadata reset,
  gaming_mute_wallpaper=True, system_settings.DEFAULT_POWER alignment, and corner-radius comment.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "niri/shell"))

import factory_defaults
import island
import panel_audio
import panel_quick
import performance_backend as perf_backend
import quick_controls
import system_settings
import wallpaper_audio


class _FakePanel(panel_audio.AudioPage, panel_quick.QuickControlsPage):
    """Minimal GTK panel host for testing AudioPage & QuickControlsPage without live daemons."""

    def __init__(self):
        self.panel_width = 1280
        self.alive = True
        self.mode = "control"
        self.refreshing = False
        self.manual_control_refresh = False
        self.brightness_busy = False
        self.brightness_devices = {}
        self.pending = set()
        self.dragging_scales = set()
        self.updating_scales = False
        self.scale_timers = {}
        self.feedback_messages: list[tuple[str, bool]] = []
        self.actions: list = []
        self.audio_actions: list = []
        self.refreshed_audio = 0

    def compact_label(self, text: str = "") -> Gtk.Label:
        return Gtk.Label(label=text, xalign=0)

    def card(self, parent, title: str | None = None) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        if title:
            card.pack_start(Gtk.Label(label=title, xalign=0), False, False, 0)
        parent.pack_start(card, False, False, 0)
        return card

    def feedback(self, msg: str, error: bool = False):
        self.feedback_messages.append((msg, bool(error)))

    def action(self, cmd):
        self.actions.append(cmd)

    def audio_action(self, task):
        self.audio_actions.append(task)
        return True

    def refresh_audio(self):
        self.refreshed_audio += 1

    def launch_external(self, *_args):
        pass

    def desktop_script(self) -> Path:
        return ROOT / "niri/scripts/desktop"

    def desktop(self, *_args):
        pass

    def launch(self, *_args):
        pass

    def select_control_tab(self, *_args, **_kwargs):
        pass

    def toggle_wifi(self, *_args):
        pass

    def toggle_bluetooth(self, *_args):
        pass

    def toggle_dnd(self, *_args):
        pass

    def toggle_idle(self, *_args):
        pass

    def work(self, fn, on_ok=None, on_err=None, *, commit: bool = False):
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


class TestPipeWireQuantumAndZramCompliance(unittest.TestCase):
    def test_exit_gaming_or_performance_restores_baseline_quantum_from_dropin(self):
        with tempfile.TemporaryDirectory(prefix="selandia-pw-base-") as tmp:
            cfg = Path(tmp) / "config"
            state = Path(tmp) / "state"
            pw_conf = cfg / "pipewire/pipewire.conf.d/90-selandia-audio.conf"
            pw_conf.parent.mkdir(parents=True)
            pw_conf.write_text(
                "# Managed by Selandia Control Center\n"
                "context.properties = {\n"
                "    # default.clock.quantum = 64\n"
                "    default.clock.rate = 48000\n"
                "    default.clock.quantum = 1024\n"
                "}\n",
                encoding="utf-8",
            )
            cmds: list[list[str]] = []

            def fake_run(argv, **_kw):
                cmds.append(list(argv))
                return subprocess.CompletedProcess(argv, 0, "", "")

            env = {**os.environ, "XDG_CONFIG_HOME": str(cfg), "XDG_STATE_HOME": str(state)}
            with patch.dict(os.environ, env, clear=False), \
                 patch.object(perf_backend.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}" if name == "pw-metadata" else None), \
                 patch.object(perf_backend.subprocess, "run", side_effect=fake_run):
                # Enter gaming -> applies 256
                st_g = perf_backend.set_mode("gaming", source="manual")
                self.assertEqual(cmds[-1], ["pw-metadata", "-n", "settings", "0", "clock.force-quantum", "256"])
                self.assertEqual(st_g["auto_audio_quantum_override"], "256")
                self.assertEqual(perf_backend.active_pipewire_quantum_override(), {"mode": "gaming", "quantum": "256"})

                # Exit gaming -> restores baseline 1024 from 90-selandia-audio.conf (NOT 0, NOT commented 64!)
                cmds.clear()
                st_b = perf_backend.set_mode("balanced", source="manual")
                self.assertEqual(cmds, [["pw-metadata", "-n", "settings", "0", "clock.force-quantum", "1024"]])
                self.assertEqual(st_b["auto_audio_quantum_override"], "")
                self.assertIsNone(perf_backend.active_pipewire_quantum_override())

                # Switching balanced -> eco with no active override does NOT touch pw-metadata
                cmds.clear()
                perf_backend.set_mode("eco", source="manual")
                self.assertEqual(cmds, [])

    def test_exit_gaming_resets_quantum_to_zero_when_dropin_absent(self):
        with tempfile.TemporaryDirectory(prefix="selandia-pw-nodropin-") as tmp:
            cfg = Path(tmp) / "config"
            state = Path(tmp) / "state"
            cmds: list[list[str]] = []

            def fake_run(argv, **_kw):
                cmds.append(list(argv))
                return subprocess.CompletedProcess(argv, 0, "", "")

            env = {**os.environ, "XDG_CONFIG_HOME": str(cfg), "XDG_STATE_HOME": str(state)}
            with patch.dict(os.environ, env, clear=False), \
                 patch.object(perf_backend.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}" if name == "pw-metadata" else None), \
                 patch.object(perf_backend.subprocess, "run", side_effect=fake_run):
                perf_backend.set_mode("gaming", source="manual")
                cmds.clear()
                perf_backend.set_mode("balanced", source="manual")
                self.assertEqual(cmds, [["pw-metadata", "-n", "settings", "0", "clock.force-quantum", "0"]])

    def test_disabling_low_latency_audio_in_performance_mode_clears_512_immediately(self):
        with tempfile.TemporaryDirectory(prefix="selandia-pw-perf512-") as tmp:
            cfg = Path(tmp) / "config"
            state = Path(tmp) / "state"
            pw_conf = cfg / "pipewire/pipewire.conf.d/90-selandia-audio.conf"
            pw_conf.parent.mkdir(parents=True)
            pw_conf.write_text("context.properties = {\n    default.clock.quantum = 512\n}\n", encoding="utf-8")
            # Use a distinct baseline 1024 so we can distinguish baseline restore from performance 512!
            pw_conf.write_text("context.properties = {\n    default.clock.quantum = 1024\n}\n", encoding="utf-8")
            cmds: list[list[str]] = []

            def fake_run(argv, **_kw):
                cmds.append(list(argv))
                return subprocess.CompletedProcess(argv, 0, "", "")

            env = {**os.environ, "XDG_CONFIG_HOME": str(cfg), "XDG_STATE_HOME": str(state)}
            with patch.dict(os.environ, env, clear=False), \
                 patch.object(perf_backend.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}" if name == "pw-metadata" else None), \
                 patch.object(perf_backend.subprocess, "run", side_effect=fake_run):
                # Enter performance with low-latency enabled -> applies 512
                perf_backend.set_mode("performance", source="manual")
                self.assertEqual(cmds[-1], ["pw-metadata", "-n", "settings", "0", "clock.force-quantum", "512"])
                self.assertEqual(perf_backend.active_pipewire_quantum_override(), {"mode": "performance", "quantum": "512"})

                # Disable gaming_low_latency_audio while in performance mode -> restores 1024 immediately!
                cmds.clear()
                st_off = perf_backend.set_auto_policy(gaming_low_latency_audio=False)
                self.assertEqual(cmds, [["pw-metadata", "-n", "settings", "0", "clock.force-quantum", "1024"]])
                self.assertEqual(st_off["auto_audio_quantum_override"], "")
                self.assertNotIn("pipewire:512", st_off["subsystems_applied"])
                self.assertIsNone(perf_backend.active_pipewire_quantum_override())

                # Switching into gaming while disabled does NOT force 256
                cmds.clear()
                perf_backend.set_mode("gaming", source="manual")
                self.assertEqual(cmds, [])
                self.assertIsNone(perf_backend.active_pipewire_quantum_override())

                # Re-enabling while in gaming re-applies 256
                cmds.clear()
                st_on = perf_backend.set_auto_policy(gaming_low_latency_audio=True)
                self.assertEqual(cmds, [["pw-metadata", "-n", "settings", "0", "clock.force-quantum", "256"]])
                self.assertEqual(st_on["auto_audio_quantum_override"], "256")

    def test_zram_probe_verifies_proc_swaps_and_reads_active_algorithm(self):
        with tempfile.TemporaryDirectory(prefix="selandia-zram-") as tmp:
            root = Path(tmp)
            swaps = root / "swaps"
            comp = root / "comp_algorithm"
            comp.write_text("lzo-rle lzo [lz4] lz4hc zstd deflate 842\n", encoding="utf-8")

            # Case 1: /proc/swaps lacks /dev/zram0 -> inactive even if comp_algorithm file exists
            swaps.write_text(
                "Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n"
                "/dev/nvme0n1p2\t\t\t\tpartition\t33554428\t0\t\t10\n",
                encoding="utf-8",
            )
            active, algo = perf_backend._probe_zram(swaps_path=swaps, comp_algo_path=comp)
            self.assertFalse(active)
            self.assertEqual(algo, "")

            # Case 2: /proc/swaps contains /dev/zram0 -> active with bracketed algorithm token
            swaps.write_text(
                "Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n"
                "/dev/zram0\t\t\t\tpartition\t16777212\t1351932\t\t100\n",
                encoding="utf-8",
            )
            active, algo = perf_backend._probe_zram(swaps_path=swaps, comp_algo_path=comp)
            self.assertTrue(active)
            self.assertEqual(algo, "lz4")

            # Case 3: switching active bracketed token to zstd or lzo-rle reflects immediately
            comp.write_text("[lzo-rle] lzo lz4 zstd\n", encoding="utf-8")
            active2, algo2 = perf_backend._probe_zram(swaps_path=swaps, comp_algo_path=comp)
            self.assertTrue(active2)
            self.assertEqual(algo2, "lzo-rle")

            # _probe_kernel_tuning surfaces zram_active and zram_algorithm
            with patch.object(perf_backend, "_probe_zram", return_value=(True, "lz4")), \
                 patch.object(perf_backend.shutil, "which", return_value=None):
                tuning = perf_backend._probe_kernel_tuning()
            self.assertTrue(tuning["zram_active"])
            self.assertEqual(tuning["zram_algorithm"], "lz4")


class TestOverAmplificationPersistenceAndPropagation(unittest.TestCase):
    def test_overamp_state_roundtrip_and_corrupt_fallback(self):
        with tempfile.TemporaryDirectory(prefix="selandia-overamp-") as tmp:
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                path = perf_backend.audio_overamp_path()
                self.assertEqual(path, Path(tmp) / "selandia-niri/audio_overamp.json")
                self.assertEqual(perf_backend.read_audio_overamp(), {"enabled": False, "max_percent": 100, "limit": 1.0})

                written = perf_backend.write_audio_overamp(True)
                self.assertEqual(written, {"enabled": True, "max_percent": 150, "limit": 1.5})
                disk = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(disk, {"enabled": True, "max_percent": 150, "limit": 1.5})
                self.assertEqual(perf_backend.audio_volume_max_percent(), 150)
                self.assertEqual(perf_backend.audio_volume_limit(), 1.5)

                # Corrupt JSON safely falls back to 100% / 1.0
                path.write_text("{not-valid-json", encoding="utf-8")
                self.assertEqual(perf_backend.read_audio_overamp(), {"enabled": False, "max_percent": 100, "limit": 1.0})

    def test_panel_audio_quick_controls_and_panel_quick_respect_persisted_cap(self):
        with tempfile.TemporaryDirectory(prefix="selandia-overamp-ui-") as tmp:
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                # Start with persisted overamp enabled (150%)
                perf_backend.write_audio_overamp(True)
                panel = _FakePanel()
                sound_entry = panel._build_sound()
                self.addCleanup(sound_entry.widget.destroy)
                with patch.object(quick_controls, "MediaControls", return_value=Gtk.Box()), \
                     patch.object(quick_controls, "_probe_airplane_mode", return_value=False), \
                     patch.object(quick_controls, "_probe_mic_muted", return_value=False):
                    overview = quick_controls.build_overview(panel)
                self.addCleanup(overview.destroy)

                # Both Sound sink slider and Overview volume slider initialize with 0..150 range
                self.assertTrue(panel.audio_overamp.get_active())
                self.assertEqual(panel.audio_volumes["sink"].get_adjustment().get_upper(), 150.0)
                self.assertEqual(panel.scales["volume"].get_adjustment().get_upper(), 150.0)
                self.assertEqual(panel.scales["microphone"].get_adjustment().get_upper(), 100.0)

                # panel_quick.apply_control preserves 135% volume without clamping back to 100
                panel.apply_control({
                    "wifi": "enabled",
                    "bluetooth": {},
                    "dnd": "false",
                    "notifications": "0",
                    "power_runtime": {},
                    "volume": "Volume: 1.35",
                    "microphone": "Volume: 0.70",
                    "brightness": {},
                    "profiles": "* balanced:",
                    "profile": "balanced",
                })
                self.assertEqual(round(panel.scales["volume"].get_value()), 135)
                self.assertEqual(panel.scale_values["volume"].get_text(), "135%")

                # panel_quick.scale_changed dispatches wpctl with -l 1.5 when enabled
                scheduled = []
                with patch.object(panel_quick.GLib, "timeout_add", side_effect=lambda _ms, fn: scheduled.append(fn) or 1), \
                     patch.object(panel_quick.GLib, "source_remove"):
                    panel.scales["volume"].set_value(130)
                self.assertEqual(len(scheduled), 1)
                scheduled[-1]()
                self.assertEqual(panel.actions[-1], ["wpctl", "set-volume", "-l", "1.5", "@DEFAULT_AUDIO_SINK@", "130%"])

                # Toggling overamp OFF in Sound page persists False, shrinks both sliders, notifies island
                with patch("island.send") as send_mock:
                    panel.audio_overamp.set_active(False)
                self.assertFalse(perf_backend.read_audio_overamp()["enabled"])
                self.assertEqual(panel.audio_volumes["sink"].get_adjustment().get_upper(), 100.0)
                self.assertEqual(panel.scales["volume"].get_adjustment().get_upper(), 100.0)
                send_mock.assert_called_once_with("reload-prefs")

                # panel_quick.scale_changed now uses -l 1.0 cap
                scheduled.clear()
                with patch.object(panel_quick.GLib, "timeout_add", side_effect=lambda _ms, fn: scheduled.append(fn) or 2), \
                     patch.object(panel_quick.GLib, "source_remove"):
                    panel.scales["volume"].set_value(80)
                self.assertEqual(len(scheduled), 1)
                scheduled[-1]()
                self.assertEqual(panel.actions[-1], ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "80%"])

    def test_island_respects_persisted_overamp_cap_and_preserves_percent_default(self):
        # Default island.percent(101) remains ValueError for existing callers/tests
        with self.assertRaises(ValueError):
            island.percent(101)
        self.assertEqual(island.percent(135, max_value=150), 135.0)

        with tempfile.TemporaryDirectory(prefix="selandia-island-overamp-") as tmp:
            sock = Path(tmp) / "island.sock"
            sock.with_suffix(".json").write_text('{"volume": 80, "has_audio": true}', encoding="utf-8")
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False), \
                 patch.object(island, "endpoint", return_value=sock):
                # Disabled -> -l 1.0 and volume 125 rejected
                self.assertEqual(island._read_bar_prefs()["volume_max"], 100)
                with patch.object(sys, "argv", ["island.py", "volume-step", "up"]), \
                     patch.object(island, "call") as call_mock, \
                     patch.object(island, "send"):
                    island.main()
                call_mock.assert_called_once_with(["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%+"])
                with patch.object(sys, "argv", ["island.py", "volume", "125"]), \
                     patch.object(island, "call"), \
                     self.assertRaises(ValueError):
                    island.main()

                # Enabled -> -l 1.5, volume_max=150, and volume 125 accepted
                perf_backend.write_audio_overamp(True)
                self.assertEqual(island._read_bar_prefs()["volume_max"], 150)
                with patch.object(sys, "argv", ["island.py", "volume-step", "up"]), \
                     patch.object(island, "call") as call_mock, \
                     patch.object(island, "send"):
                    island.main()
                call_mock.assert_called_once_with(["wpctl", "set-volume", "-l", "1.5", "@DEFAULT_AUDIO_SINK@", "5%+"])
                with patch.object(sys, "argv", ["island.py", "volume", "125"]), \
                     patch.object(island, "call") as call_mock, \
                     patch.object(island, "send"):
                    island.main()
                call_mock.assert_called_once_with(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "125.0%"])


class TestPanelAudioPipeWireGuardAndReload(unittest.TestCase):
    def test_persist_pipewire_runtime_blocked_during_transient_gaming_or_performance_override(self):
        with tempfile.TemporaryDirectory(prefix="selandia-pw-guard-") as tmp:
            env = {**os.environ, "XDG_STATE_HOME": tmp, "SELANDIA_PERF_DRY_RUN": "1"}
            with patch.dict(os.environ, env, clear=False), \
                 patch.object(perf_backend.shutil, "which", return_value=None):
                panel = _FakePanel()
                entry = panel._build_sound()
                self.addCleanup(entry.widget.destroy)

                # 1. Gaming mode with low-latency audio enabled -> blocked with warning!
                perf_backend.set_auto_policy(gaming_low_latency_audio=True, apply_subsystems=False)
                perf_backend.set_mode("gaming", source="manual", apply_subsystems=False)
                with patch("system_tweaks_backend.persist_pipewire_runtime") as persist_mock:
                    panel._persist_pipewire_runtime()
                persist_mock.assert_not_called()
                self.assertTrue(panel.feedback_messages)
                self.assertTrue(panel.feedback_messages[-1][1])

                # 2. Performance mode with low-latency audio enabled -> also blocked!
                panel.feedback_messages.clear()
                perf_backend.set_mode("performance", source="manual", apply_subsystems=False)
                with patch("system_tweaks_backend.persist_pipewire_runtime") as persist_mock:
                    panel._persist_pipewire_runtime()
                persist_mock.assert_not_called()
                self.assertTrue(panel.feedback_messages[-1][1])

                # 3. Balanced mode -> allowed and delegates cleanly
                panel.feedback_messages.clear()
                perf_backend.set_mode("balanced", source="manual", apply_subsystems=False)
                with patch("system_tweaks_backend.persist_pipewire_runtime", return_value=(True, "48 kHz · 1024 samples")) as persist_mock, \
                     patch("omni_ui.LIVE.refresh") as refresh_mock:
                    panel._persist_pipewire_runtime()
                persist_mock.assert_called_once()
                refresh_mock.assert_called_once_with(("sound.pw_samplerate", "sound.pw_quantum"))
                self.assertEqual(panel.feedback_messages[-1], ("48 kHz · 1024 samples", False))

    def test_reload_pipewire_stack_restarts_user_audio_units(self):
        panel = _FakePanel()
        entry = panel._build_sound()
        self.addCleanup(entry.widget.destroy)
        with patch("shutil.which", return_value="/usr/bin/systemctl"), \
             patch("subprocess.run", return_value=subprocess.CompletedProcess(["systemctl"], 0, "", "")) as run_mock, \
             patch("omni_ui.LIVE.refresh") as refresh_mock:
            panel._reload_pipewire_stack()
        run_mock.assert_called_once()
        self.assertEqual(
            run_mock.call_args.args[0],
            ["systemctl", "--user", "restart",
             "pipewire.service", "pipewire-pulse.service", "wireplumber.service"],
        )
        refresh_mock.assert_called_once_with(("sound.pw_samplerate", "sound.pw_quantum"))
        self.assertEqual(panel.refreshed_audio, 1)
        self.assertFalse(panel.feedback_messages[-1][1])


class TestWallpaperAudioWirePlumberCompat(unittest.TestCase):
    def test_saved_stream_target_supports_application_id_and_application_name_mpv(self):
        self.assertEqual(
            wallpaper_audio._STREAM_STATE_KEYS["video"],
            ("Output/Audio:application.id:mpv", "Output/Audio:application.name:mpv"),
        )
        with tempfile.TemporaryDirectory(prefix="selandia-wp-stream-") as tmp:
            wp_dir = Path(tmp) / "wireplumber"
            wp_dir.mkdir(parents=True)
            props = wp_dir / "stream-properties"
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                # 1. Native PipeWire WirePlumber 0.5 key (application.id:mpv)
                props.write_text(
                    '[stream-properties]\n'
                    'Output/Audio:application.id:mpv={"target":"alsa_output.usb-dac.analog-stereo"}\n',
                    encoding="utf-8",
                )
                self.assertEqual(wallpaper_audio.saved_stream_target("video"), "alsa_output.usb-dac.analog-stereo")

                # 2. Legacy Pulse key (application.name:mpv)
                props.write_text(
                    '[stream-properties]\n'
                    'Output/Audio:application.name:mpv={"target":"alsa_output.pci-speakers.analog-stereo"}\n',
                    encoding="utf-8",
                )
                self.assertEqual(wallpaper_audio.saved_stream_target("video"), "alsa_output.pci-speakers.analog-stereo")

                # 3. Both present -> prefers application.id:mpv, or falls back if id lacks target
                props.write_text(
                    '[stream-properties]\n'
                    'Output/Audio:application.id:mpv={"mute":false}\n'
                    'Output/Audio:application.name:mpv={"target":"alsa_output.fallback.stereo"}\n',
                    encoding="utf-8",
                )
                self.assertEqual(wallpaper_audio.saved_stream_target("video"), "alsa_output.fallback.stereo")


class TestFactoryDefaultsCompliance(unittest.TestCase):
    def test_load_defaults_resets_pipewire_overamp_mute_wallpaper_power_and_live_metadata(self):
        # Static comment alignment check for DEFAULT_CORNER_RADIUS = 12
        src = (ROOT / "niri/shell/factory_defaults.py").read_text(encoding="utf-8")
        self.assertIn("DEFAULT_CORNER_RADIUS = 12", src)
        self.assertIn("geometry-corner-radius 12", src)
        self.assertNotIn("geometry-corner-radius 18", src)

        with tempfile.TemporaryDirectory(prefix="selandia-fdef-audio-") as tmp:
            root = Path(tmp)
            niri_dir = root / "niri"
            cfg_dir = root / "config"
            state_dir = root / "state"
            shutil.copytree(ROOT / "niri", niri_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "assets"))
            cfg_dir.mkdir()
            state_dir.mkdir()

            pw_conf = cfg_dir / "pipewire/pipewire.conf.d/90-selandia-audio.conf"
            pw_pulse = cfg_dir / "pipewire/pipewire-pulse.conf.d/90-selandia-pulse.conf"
            pw_conf.parent.mkdir(parents=True)
            pw_pulse.parent.mkdir(parents=True)
            pw_conf.write_text("context.properties = {\n    default.clock.quantum = 128\n}\n", encoding="utf-8")
            pw_pulse.write_text("pulse.properties = {\n    pulse.min.quantum = 128/48000\n}\n", encoding="utf-8")

            env = {
                **os.environ,
                "XDG_CONFIG_HOME": str(cfg_dir),
                "XDG_STATE_HOME": str(state_dir),
                "SELANDIA_PERF_DRY_RUN": "1",
            }
            with patch.dict(os.environ, env, clear=False):
                perf_backend.write_audio_overamp(True)
                perf_backend.set_auto_policy(gaming_mute_wallpaper=False, apply_subsystems=False)
                self.assertFalse(perf_backend.read_state()["gaming_mute_wallpaper"])

                # 1. Reset without live reload -> unlinks PipeWire drop-ins + overamp, restores policy & DEFAULT_POWER
                res = factory_defaults.load_defaults(
                    modules=("frontend", "performance", "power"),
                    base=niri_dir,
                    reload_live=False,
                )
                self.assertTrue(res["ok"])
                self.assertFalse(pw_conf.exists())
                self.assertFalse(pw_pulse.exists())
                self.assertFalse(perf_backend.audio_overamp_path().exists())
                self.assertTrue(perf_backend.read_state()["gaming_mute_wallpaper"])

                power_json = state_dir / "selandia-niri/power.json"
                self.assertTrue(power_json.is_file())
                self.assertEqual(json.loads(power_json.read_text(encoding="utf-8")), system_settings.DEFAULT_POWER)
                self.assertEqual(json.loads(power_json.read_text(encoding="utf-8"))["suspend_minutes"], 0)

                # 2. Undo restores PipeWire drop-ins & overamp cleanly from pre-reset snapshot
                undo = factory_defaults.restore_snapshot(res["snapshot_id"], base=niri_dir, reload_live=False)
                self.assertTrue(undo["ok"])
                self.assertTrue(pw_conf.is_file())
                self.assertTrue(pw_pulse.is_file())
                self.assertTrue(perf_backend.read_audio_overamp()["enabled"])

                # 3. Live reload path resets clock.force-rate 0 and clock.force-quantum 0 when drop-in is unlinked
                pw_cmds: list[list[str]] = []

                def fake_run(argv, **_kw):
                    pw_cmds.append(list(argv))
                    return subprocess.CompletedProcess(argv, 0, "", "")

                with patch.dict(os.environ, {"SELANDIA_SKIP_LIVE_RELOAD": "", "NIRI_SOCKET": ""}, clear=False), \
                     patch.object(factory_defaults.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}" if name == "pw-metadata" else None), \
                     patch.object(factory_defaults.subprocess, "run", side_effect=fake_run), \
                     patch("reload_components.reload_components"), \
                     patch("config_files_backend.reload_config"), \
                     patch("island.send"):
                    factory_defaults.load_defaults(modules=("frontend",), base=niri_dir, reload_live=True)

                self.assertIn(["pw-metadata", "-n", "settings", "0", "clock.force-rate", "0"], pw_cmds)
                self.assertIn(["pw-metadata", "-n", "settings", "0", "clock.force-quantum", "0"], pw_cmds)


if __name__ == "__main__":
    unittest.main()
