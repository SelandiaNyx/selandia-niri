"""Unit tests for Batch 3 Control Center UI panels, auxiliary backends, control.sh, and packages.txt."""
from __future__ import annotations

import os
from pathlib import Path
import pty
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "niri/shell"))

import config_structured
import frontend_state
import i18n
import language_settings
import night_light
import panel_appearance
import panel_backup
import panel_gaming
import panel_packages
import panel_performance
import panel_remote
import panel_security
import panel_storage
import panel_virtualization
import storage_backend
import system_controls


class _DummyPanel:
    def __init__(self):
        self.panel_width = 1280
        self.alive = True
        self.feedback_messages: list[tuple[str, bool]] = []
        self.launched: list = []
        self.selected_tabs: list[tuple[str, str | None]] = []

    def feedback(self, msg: str, error: bool = False):
        self.feedback_messages.append((msg, error))

    def launch_external(self, cmd):
        self.launched.append(cmd)

    def desktop_script(self) -> Path:
        return ROOT / "niri/scripts/desktop"

    def select_control_tab(self, key: str, focus: bool = False, subtab: str | None = None):
        self.selected_tabs.append((key, subtab))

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


def _collect_label_texts(widget: Gtk.Widget) -> list[str]:
    texts: list[str] = []
    if isinstance(widget, Gtk.Label):
        texts.append(widget.get_text())
    if isinstance(widget, Gtk.Button):
        lbl = widget.get_label()
        if lbl:
            texts.append(lbl)
    if isinstance(widget, Gtk.Container):
        for child in widget.get_children():
            texts.extend(_collect_label_texts(child))
    return texts


def _collect_buttons(widget: Gtk.Widget) -> list[Gtk.Button]:
    out: list[Gtk.Button] = []
    if isinstance(widget, Gtk.Button):
        out.append(widget)
    if isinstance(widget, Gtk.Container):
        for child in widget.get_children():
            out.extend(_collect_buttons(child))
    return out


def _combo_ids(combo: Gtk.ComboBoxText) -> list[str]:
    model = combo.get_model()
    return [row[1] for row in model] if model is not None else []


class TestGameModeCompliance(unittest.TestCase):
    def setUp(self):
        i18n.set_language("en_US")
        self.addCleanup(i18n.set_language, None)

    def test_gamemode_parse_and_render_clamp_renice_to_0_20(self):
        parsed_neg = config_structured.gamemode_parse("[general]\nrenice=-15\nioprio=-3\n")
        self.assertEqual(parsed_neg["renice"], 0)
        self.assertEqual(parsed_neg["ioprio"], 0)

        parsed_high = config_structured.gamemode_parse("[general]\nrenice=99\nioprio=99\n")
        self.assertEqual(parsed_high["renice"], 20)
        self.assertEqual(parsed_high["ioprio"], 7)

        rendered_low = config_structured.gamemode_render({"renice": -10, "ioprio": -1})
        self.assertIn("renice=0", rendered_low)
        self.assertIn("ioprio=0", rendered_low)

        rendered_high = config_structured.gamemode_render({"renice": 35, "ioprio": 12})
        self.assertIn("renice=20", rendered_high)
        self.assertIn("ioprio=7", rendered_high)

    def test_available_cpu_governors_reads_sysfs_and_never_guesses_schedutil(self):
        with tempfile.TemporaryDirectory(prefix="selandia-gov-") as tmp:
            gov_file = Path(tmp) / "scaling_available_governors"
            gov_file.write_text("performance powersave\n", encoding="utf-8")
            self.assertEqual(
                config_structured.available_cpu_governors(sysfs_path=gov_file),
                ["performance", "powersave"],
            )
            missing_file = Path(tmp) / "nonexistent"
            fallback = config_structured.available_cpu_governors(sysfs_path=missing_file)
            self.assertEqual(fallback, ["powersave", "performance"])
            self.assertNotIn("schedutil", fallback)

    def test_gaming_page_renice_range_dynamic_governors_group_and_ppd_guidance(self):
        panel = _DummyPanel()
        with tempfile.TemporaryDirectory(prefix="selandia-gm-ui-") as tmp:
            env = {**os.environ, "XDG_STATE_HOME": tmp, "XDG_CONFIG_HOME": tmp}
            with patch.dict(os.environ, env, clear=False), \
                 patch.object(config_structured, "available_cpu_governors", return_value=["performance", "powersave"]), \
                 patch.object(panel_gaming, "probe_gamemode_group", return_value={
                     "group_exists": True, "in_group": False, "active_in_session": False, "user": "tester",
                 }):
                frontend_state.clear_cache()
                page = panel_gaming.GamingPage(panel, installed_pkgs={"gamemode", "mangohud", "steam"})
                self.addCleanup(page.destroy)

                adj = page.gm_renice.get_adjustment()
                self.assertEqual((adj.get_lower(), adj.get_upper()), (0.0, 20.0))

                self.assertEqual(_combo_ids(page.gm_desiredgov), ["performance", "powersave"])
                self.assertEqual(_combo_ids(page.gm_defaultgov), ["performance", "powersave"])
                self.assertNotIn("schedutil", _combo_ids(page.gm_desiredgov))

                all_text = "\n".join(_collect_label_texts(page))
                self.assertIn("nice -N", all_text)
                self.assertIn("Not in gamemode group", all_text)
                self.assertIn("sudo usermod -aG gamemode tester", all_text)
                self.assertIn("power-profiles-daemon", all_text)


class TestPerformanceAndXeCompliance(unittest.TestCase):
    def setUp(self):
        i18n.set_language("en_US")
        self.addCleanup(i18n.set_language, None)

    def test_restart_zram_calls_daemon_reload_when_present_and_falls_back_cleanly(self):
        panel = _DummyPanel()
        with tempfile.TemporaryDirectory(prefix="selandia-perf-ui-") as tmp:
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                frontend_state.clear_cache()
                page = panel_performance.PerformancePage(panel)
                self.addCleanup(page.destroy)

                calls: list[tuple] = []
                with patch.object(panel_performance.polkit_helper, "daemon_reload",
                                  side_effect=lambda: calls.append(("daemon_reload",)), create=True), \
                     patch.object(panel_performance.polkit_helper, "systemctl_system",
                                  side_effect=lambda a, u: calls.append(("systemctl", a, u)) or ""), \
                     patch.object(page, "refresh"):
                    page._restart_zram_now()
                self.assertEqual(calls, [("daemon_reload",), ("systemctl", "restart", "dev-zram0.swap")])

                # Graceful fallback when polkit_helper has no daemon_reload yet
                calls.clear()
                fake_polkit = MagicMock(spec=["systemctl_system"])
                fake_polkit.systemctl_system.side_effect = lambda a, u: calls.append(("systemctl", a, u)) or ""
                with patch.object(panel_performance, "polkit_helper", fake_polkit), \
                     patch.object(page, "refresh"):
                    page._restart_zram_now()
                self.assertEqual(calls, [("systemctl", "restart", "dev-zram0.swap")])

    def test_zram_algorithm_read_dynamically_and_low_latency_subtitle_accurate(self):
        with tempfile.TemporaryDirectory(prefix="selandia-zram-algo-") as tmp:
            comp = Path(tmp) / "comp_algorithm"
            comp.write_text("lzo lzo-rle [lz4] zstd\n", encoding="utf-8")
            self.assertEqual(panel_performance._read_live_zram_algorithm({}, comp_path=comp), "lz4")
            self.assertEqual(panel_performance._read_live_zram_algorithm({"zram_algorithm": "lzo-rle"}, comp_path=comp), "lzo-rle")

        panel = _DummyPanel()
        with tempfile.TemporaryDirectory(prefix="selandia-perf-render-") as tmp:
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                frontend_state.clear_cache()
                page = panel_performance.PerformancePage(panel)
                self.addCleanup(page.destroy)

                all_text = "\n".join(_collect_label_texts(page))
                self.assertIn("256", all_text)
                self.assertIn("512", all_text)

                st = {
                    "glyph": "G", "label": "Balanced", "auto_dynamic": True, "work_mode": "balanced",
                    "reason": "", "subsystems_applied": [], "gamemode_active": False, "gamemode_installed": True,
                    "cpu_model": "Test CPU", "cpu_threads": 8, "cpu_freq_mhz": 3000, "cpu_avg_freq_mhz": 2800,
                    "cpu_temp_c": 45.0, "governor": "powersave", "epp": "balance_performance",
                    "scx_state": "disabled", "scx_available": True,
                    "gpu_card": "card0", "gpu_driver": "xe",
                    "zram_active": True, "zram_algorithm": "lz4",
                    "swappiness": 180, "earlyoom_active": True, "nvme_scheduler": "none",
                }
                page._render_hw(st)
                mem_texts = "\n".join(_collect_label_texts(page.mem_rows))
                self.assertIn("Active (lz4)", mem_texts)
                self.assertNotIn("Active (zstd)", mem_texts)

    def test_intel_arc_xe_mkinitcpio_reminder_and_cmdline_psr_respect(self):
        with tempfile.TemporaryDirectory(prefix="selandia-xe-") as tmp:
            root = Path(tmp)
            modprobe = root / "xe-display-stability.conf"
            cmdline = root / "cmdline"
            mkinit = root / "mkinitcpio.conf"

            mkinit.write_text("HOOKS=(base systemd autodetect microcode modconf kms block filesystems)\n", encoding="utf-8")
            modprobe.write_text("options xe enable_psr=0\n", encoding="utf-8")
            cmdline.write_text("root=UUID=123 rw quiet\n", encoding="utf-8")

            # Modified after boot under kms/modconf -> reboot + explicit sudo mkinitcpio -P reminder
            with patch.object(config_structured, "_boot_time_epoch", return_value=100.0):
                st_reboot = config_structured.intel_arc_guard_state(
                    modprobe_path=modprobe, cmdline_path=cmdline, mkinitcpio_path=mkinit,
                )
            self.assertEqual(st_reboot["psr_sync"], "reboot")
            self.assertTrue(st_reboot["needs_mkinitcpio"])
            self.assertIn("sudo mkinitcpio -P", st_reboot["psr_detail"])

            # Absent modprobe file but /proc/cmdline has xe.enable_psr=0 -> live!
            missing_modprobe = root / "missing.conf"
            cmdline.write_text("root=UUID=123 xe.enable_psr=0 quiet\n", encoding="utf-8")
            st_cmdline = config_structured.intel_arc_guard_state(
                modprobe_path=missing_modprobe, cmdline_path=cmdline, mkinitcpio_path=mkinit,
            )
            self.assertEqual(st_cmdline["psr_sync"], "live")
            self.assertTrue(st_cmdline["psr_cmdline"])
            self.assertIn("xe.enable_psr=0", st_cmdline["psr_detail"])

            # Panel surfaces mkinitcpio reminder row clearly
            panel = _DummyPanel()
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                frontend_state.clear_cache()
                page = panel_performance.PerformancePage(panel)
                self.addCleanup(page.destroy)
                page._render_arc_guard(st_reboot)
                xe_texts = "\n".join(_collect_label_texts(page.xe_rows))
                self.assertIn("sudo mkinitcpio -P", xe_texts)


class TestNightLightCompliance(unittest.TestCase):
    def setUp(self):
        i18n.set_language("en_US")
        self.addCleanup(i18n.set_language, None)

    def test_wlsunset_6500k_non_scheduled_stops_cleanly_without_crash(self):
        with patch.object(night_light, "detect_backend", return_value="wlsunset"), \
             patch.object(night_light, "_stop_gamma") as stop_fn, \
             patch.object(night_light.subprocess, "Popen") as popen:
            ok, msg = night_light.apply_gamma({"enabled": True, "kelvin": 6500, "schedule": False})
        self.assertTrue(ok)
        stop_fn.assert_called_once()
        popen.assert_not_called()
        self.assertIn("6500K", msg)

    def test_wlsunset_scheduled_always_enforces_high_strictly_greater_than_low(self):
        with patch.object(night_light, "detect_backend", return_value="wlsunset"), \
             patch.object(night_light, "_stop_gamma"), \
             patch.object(night_light.subprocess, "Popen") as popen:
            ok, _msg = night_light.apply_gamma({
                "enabled": True, "kelvin": 6500, "schedule": True, "start_hour": 21, "end_hour": 7,
            })
        self.assertTrue(ok)
        argv = popen.call_args.args[0]
        t_high = int(argv[argv.index("-T") + 1])
        t_low = int(argv[argv.index("-t") + 1])
        self.assertGreater(t_high, t_low)

    def test_missing_wlsunset_hint_uses_arch_safe_syu_needed(self):
        with patch.object(night_light, "detect_backend", return_value=None), \
             patch.object(night_light, "_stop_gamma"):
            ok, msg = night_light.apply_gamma({"enabled": True, "kelvin": 4200, "schedule": False})
        self.assertFalse(ok)
        self.assertIn("sudo pacman -Syu --needed wlsunset", msg)


class TestStorageAndCupsCompliance(unittest.TestCase):
    def setUp(self):
        i18n.set_language("en_US")
        self.addCleanup(i18n.set_language, None)

    def test_lsblk_mountpoints_recursive_btrfs_luks_lvm_and_protected_mount_guard(self):
        lsblk_json = """{
            "blockdevices": [
                {
                    "name": "nvme0n1",
                    "path": "/dev/nvme0n1",
                    "size": 1000000000000,
                    "type": "disk",
                    "fstype": null,
                    "mountpoints": [],
                    "label": null,
                    "model": "Test NVMe",
                    "rm": false,
                    "tran": "nvme",
                    "hotplug": false,
                    "children": [
                        {
                            "name": "nvme0n1p1",
                            "path": "/dev/nvme0n1p1",
                            "size": 536870912,
                            "type": "part",
                            "fstype": "vfat",
                            "mountpoints": ["/efi"],
                            "label": "EFI"
                        },
                        {
                            "name": "nvme0n1p2",
                            "path": "/dev/nvme0n1p2",
                            "size": 999000000000,
                            "type": "part",
                            "fstype": "crypto_LUKS",
                            "mountpoints": [],
                            "children": [
                                {
                                    "name": "cryptlvm",
                                    "path": "/dev/mapper/cryptlvm",
                                    "size": 998000000000,
                                    "type": "crypt",
                                    "fstype": "LVM2_member",
                                    "mountpoints": [],
                                    "children": [
                                        {
                                            "name": "vg0-root",
                                            "path": "/dev/mapper/vg0-root",
                                            "size": 500000000000,
                                            "type": "lvm",
                                            "fstype": "btrfs",
                                            "mountpoints": ["/", "/.snapshots", "/home", "/var/log", "/var/cache/pacman/pkg"]
                                        },
                                        {
                                            "name": "vg0-data",
                                            "path": "/dev/mapper/vg0-data",
                                            "size": 498000000000,
                                            "type": "lvm",
                                            "fstype": "ext4",
                                            "mountpoints": ["/mnt/data"]
                                        }
                                    ]
                                }
                            ]
                        }
                    ]
                }
            ]
        }"""
        with patch.object(storage_backend, "_capture", return_value=lsblk_json) as cap:
            disks = storage_backend.read_disks()
        self.assertIn("MOUNTPOINTS", " ".join(cap.call_args.args[0]))
        self.assertEqual(len(disks), 1)
        parts = {p["name"]: p for p in disks[0]["partitions"]}
        self.assertEqual(set(parts.keys()), {"nvme0n1p1", "vg0-root", "vg0-data"})
        self.assertIn("/var/cache/pacman/pkg", parts["vg0-root"]["mountpoints"])

        # Protected mountpoint guard covers all critical system paths
        for protected in (
            "/", "/boot", "/boot/efi", "/efi", "/home", "/var", "/usr",
            "/.snapshots", "/var/log", "/var/cache", "/var/cache/pacman/pkg",
        ):
            self.assertTrue(panel_storage.is_protected_mountpoint(protected), protected)
        self.assertTrue(panel_storage.is_protected_mountpoint(["/mnt/other", "/var/log"]))
        self.assertFalse(panel_storage.is_protected_mountpoint(["/mnt/data", "/run/media/user/USB"]))

    def test_trim_async_detection_fwupd_refresh_and_cups_stopped_status(self):
        with tempfile.TemporaryDirectory(prefix="selandia-storage-") as tmp:
            mounts = Path(tmp) / "mounts"
            mounts.write_text(
                "/dev/nvme0n1p3 / btrfs rw,noatime,compress=zstd:3,ssd,discard=async,subvol=/@ 0 0\n"
                "/dev/nvme0n1p3 /home btrfs rw,noatime,ssd,discard=async,subvol=/@home 0 0\n",
                encoding="utf-8",
            )
            with patch.object(storage_backend, "_systemctl_state", return_value="inactive"):
                trim = storage_backend.read_trim_state(mounts_path=mounts)
            self.assertTrue(trim["btrfs_discard_async"])
            self.assertEqual(trim["btrfs_async_mounts"], ["/", "/home"])

            # Stopped CUPS must report running=False instead of falsely saying no printers configured
            with patch.object(storage_backend.shutil, "which", side_effect=lambda c: f"/usr/bin/{c}" if c in ("lpstat", "systemctl") else None), \
                 patch.object(storage_backend, "_systemctl_state", return_value="inactive"):
                pr = storage_backend.read_printers()
            self.assertTrue(pr["available"])
            self.assertFalse(pr["running"])

            # Verify fwupdmgr terminal command runs refresh before get-updates & handles exit code 2
            fw_str = " ".join(panel_storage.FWUPD_CHECK_CMD)
            self.assertIn("fwupdmgr refresh", fw_str)
            self.assertIn("fwupdmgr get-updates", fw_str)
            self.assertIn("-eq 2", fw_str)

            # Render StoragePage with stopped CUPS + async TRIM + protected /efi
            panel = _DummyPanel()
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                frontend_state.clear_cache()
                page = panel_storage.StoragePage(panel)
                self.addCleanup(page.destroy)
                page._done({
                    "disks": [{
                        "name": "nvme0n1", "path": "/dev/nvme0n1", "model": "NVMe",
                        "size": 10**9, "tran": "NVME", "removable": False,
                        "partitions": [
                            {"name": "p1", "path": "/dev/nvme0n1p1", "size": 500, "fstype": "vfat",
                             "mountpoint": "/efi", "mountpoints": ["/efi"], "label": "EFI",
                             "used": None, "total": None, "percent": None, "removable": False},
                            {"name": "p2", "path": "/dev/nvme0n1p2", "size": 500, "fstype": "ext4",
                             "mountpoint": "/mnt/data", "mountpoints": ["/mnt/data"], "label": "Data",
                             "used": None, "total": None, "percent": None, "removable": False},
                        ],
                    }],
                    "usb": [], "pci": [], "printers": pr, "trim": trim, "udisks_available": True,
                })
                trim_txt = "\n".join(_collect_label_texts(page.trim_status_box))
                self.assertIn("discard=async", trim_txt)
                printer_txt = "\n".join(_collect_label_texts(page.printer_box))
                self.assertIn("Stopped", printer_txt)
                self.assertNotIn("no printers configured", printer_txt)
                disk_buttons = [b.get_label() for b in _collect_buttons(page.disks_box)]
                self.assertEqual(disk_buttons, ["Unmount"])  # /efi blocked, /mnt/data allowed


class TestPackagesControlAndManifestCompliance(unittest.TestCase):
    def setUp(self):
        i18n.set_language("en_US")
        self.addCleanup(i18n.set_language, None)

    def test_packages_txt_uses_mesa_and_includes_pipewire_alsa(self):
        text = (ROOT / "packages.txt").read_text(encoding="utf-8")
        lines = [ln.strip() for ln in text.splitlines()]
        self.assertNotIn("# hardware-optional repo libva-mesa-driver", text)
        self.assertIn("# hardware-optional repo mesa |", text)
        self.assertIn("pipewire-alsa", lines)

    def test_panel_packages_warns_on_pacman_qu_fallback_without_checkupdates(self):
        panel = _DummyPanel()
        with tempfile.TemporaryDirectory(prefix="selandia-pkgs-") as tmp:
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                frontend_state.clear_cache()
                page = panel_packages.PackagesPage(panel)
                self.addCleanup(page.destroy)
                pkg_state = {
                    "pacman_available": True, "aur_helper": "paru", "installed_count": 100,
                    "orphans": [], "cache_bytes": 1024, "cache_files": 2,
                    "updates": [], "aur_updates": [], "updates_checked": True,
                }
                dk_state = {"installed": False, "running": False, "containers": [], "error": ""}
                with patch.object(panel_packages.shutil, "which", return_value=None), \
                     patch.object(panel_packages.software_deps, "detect_redundant_packages", return_value=[]):
                    page._render((pkg_state, dk_state))
                up_txt = "\n".join(_collect_label_texts(page.updates_box))
                self.assertIn("pacman-contrib", up_txt)
                self.assertIn("pacman -Qu", up_txt)

    def test_control_sh_update_plans_and_runs_paru_sua_in_tty(self):
        with tempfile.TemporaryDirectory(prefix="selandia-ctrl-aur-") as tmp:
            root = Path(tmp)
            fake_bin = root / "bin"
            fake_bin.mkdir()
            calls = root / "calls"
            shutil.copy2(ROOT / "control.sh", root / "control.sh")
            shutil.copy2(ROOT / "install.sh", root / "install.sh")
            (root / "packages.txt").write_text("alpha\n", encoding="utf-8")
            (root / "tools").mkdir()
            (root / "tools/deploy.py").write_text("import sys\n", encoding="utf-8")
            (root / "tools/lifecycle.py").write_text("import sys\n", encoding="utf-8")
            check_sh = root / "check.sh"
            check_sh.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            check_sh.chmod(0o755)

            for name, body in (
                ("pacman", '#!/usr/bin/env bash\nprintf "pacman:%s\\n" "$*" >> "$TEST_CALLS"\nexit 0\n'),
                ("sudo", '#!/usr/bin/env bash\nprintf "sudo:%s\\n" "$*" >> "$TEST_CALLS"\nexec "$@"\n'),
                ("paru", '#!/usr/bin/env bash\nprintf "paru:%s\\n" "$*" >> "$TEST_CALLS"\nexit 0\n'),
            ):
                p = fake_bin / name
                p.write_text(body, encoding="utf-8")
                p.chmod(0o755)

            env = {
                **os.environ,
                "PATH": f"{fake_bin}:{os.environ['PATH']}",
                "TEST_CALLS": str(calls),
                "XDG_CONFIG_HOME": str(root / "cfg"),
                "XDG_STATE_HOME": str(root / "state"),
                "LC_ALL": "C.UTF-8",
                "LANG": "en_US.UTF-8",
            }
            # 1. Dry-run preview shows paru -Sua
            dry = subprocess.run(
                ["bash", str(root / "control.sh"), "update", "--dry-run"],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
            self.assertIn("paru -Sua", dry.stdout)

            # 2. Interactive TTY executes paru -Sua right after sudo pacman -Syu
            master, slave = pty.openpty()
            self.addCleanup(os.close, master)
            try:
                proc = subprocess.Popen(
                    ["bash", str(root / "control.sh"), "update"],
                    env=env, stdin=slave, stdout=slave, stderr=slave,
                )
            finally:
                os.close(slave)
            self.addCleanup(lambda: proc.kill() if proc.poll() is None else None)
            deadline = time.monotonic() + 10.0
            while proc.poll() is None and time.monotonic() < deadline:
                rlist, _, _ = select.select([master], [], [], 0.1)
                if rlist:
                    try:
                        os.read(master, 4096)
                    except OSError:
                        break
            self.assertEqual(proc.wait(timeout=5), 0)
            recorded = calls.read_text(encoding="utf-8").splitlines()
            sudo_idx = recorded.index("sudo:pacman -Syu --needed -- alpha")
            paru_idx = recorded.index("paru:-Sua")
            self.assertLess(sudo_idx, paru_idx)


class TestRemainingPanelsAndLocaleCompliance(unittest.TestCase):
    def setUp(self):
        i18n.set_language("en_US")
        self.addCleanup(i18n.set_language, None)

    def test_system_controls_removed_invalid_firewall_config(self):
        sec_tools = system_controls.TOOLS["security"]
        for _titles, _desc, candidates, pkg in sec_tools:
            self.assertNotEqual(pkg, "firewall-config")
            for cmd in candidates:
                self.assertNotIn("firewall-config", cmd)

    def test_appearance_discovers_icon_and_cursor_themes_and_always_includes_bibata(self):
        with tempfile.TemporaryDirectory(prefix="selandia-icons-") as tmp:
            sys_icons = Path(tmp) / "sys_icons"
            usr_icons = Path(tmp) / "usr_icons"
            # System icon theme (has Directories=)
            (sys_icons / "Papirus-Dark").mkdir(parents=True)
            (sys_icons / "Papirus-Dark/index.theme").write_text("[Icon Theme]\nName=Papirus\nDirectories=48x48\n", encoding="utf-8")
            # User icon theme
            (usr_icons / "MyCustomIcons").mkdir(parents=True)
            (usr_icons / "MyCustomIcons/index.theme").write_text("[Icon Theme]\nName=Custom\nDirectories=scalable\n", encoding="utf-8")
            # Cursor-only theme (should NOT appear as icon theme, SHOULD appear as cursor theme)
            (sys_icons / "breeze_cursors/cursors").mkdir(parents=True)
            (sys_icons / "breeze_cursors/index.theme").write_text("[Icon Theme]\nName=Breeze\n", encoding="utf-8")

            icons = dict(panel_appearance.discover_icon_themes(search_dirs=[sys_icons, usr_icons]))
            self.assertIn("Papirus-Dark", icons)
            self.assertIn("MyCustomIcons", icons)
            self.assertNotIn("breeze_cursors", icons)

            cursors = dict(panel_appearance.discover_cursor_themes(search_dirs=[sys_icons, usr_icons]))
            self.assertIn("Bibata-Modern-Classic", cursors)
            self.assertIn("breeze_cursors", cursors)

            # Even with empty directories, Bibata-Modern-Classic is always included
            empty_cursors = dict(panel_appearance.discover_cursor_themes(search_dirs=[Path(tmp) / "empty"]))
            self.assertIn("Bibata-Modern-Classic", empty_cursors)

    def test_backup_page_snapper_cleanup_pairing_and_sudo_snapper_viewer(self):
        panel = _DummyPanel()
        with tempfile.TemporaryDirectory(prefix="selandia-backup-") as tmp:
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                frontend_state.clear_cache()
                page = panel_backup.BackupPage(panel)
                self.addCleanup(page.destroy)
                all_text = "\n".join(_collect_label_texts(page))
                self.assertIn("snapper-cleanup.timer", all_text)

                list_btn = next(
                    b for b in _collect_buttons(page)
                    if any("List root snapshots" in t for t in _collect_label_texts(b))
                )
                list_btn.clicked()
                self.assertTrue(panel.launched)
                argv = panel.launched[-1]
                self.assertEqual(argv[-5:], ["sudo", "snapper", "-c", "root", "list"])

    def test_remote_page_probes_and_renders_canonical_sunshine_service(self):
        fake_res = MagicMock(returncode=0, stdout="loaded\nactive\nenabled\n")
        with patch.object(panel_remote.shutil, "which", return_value="/usr/bin/systemctl"), \
             patch.object(panel_remote.subprocess, "run", return_value=fake_res) as run_mock:
            st = panel_remote.probe_sunshine_service()
        self.assertEqual(st["unit"], "app-dev.lizardbyte.app.Sunshine.service")
        self.assertTrue(st["active"])
        self.assertTrue(st["enabled"])
        self.assertIn("app-dev.lizardbyte.app.Sunshine.service", run_mock.call_args.args[0])

        panel = _DummyPanel()
        with tempfile.TemporaryDirectory(prefix="selandia-remote-") as tmp:
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                frontend_state.clear_cache()
                page = panel_remote.RemotePage(panel)
                self.addCleanup(page.destroy)
                page._render_sunshine(st)
                sun_txt = "\n".join(_collect_label_texts(page.sunshine_status_box))
                self.assertIn("app-dev.lizardbyte.app.Sunshine.service", sun_txt)
                self.assertIn("Active", sun_txt)

    def test_virtualization_checks_userns_clone_and_notes_virtqemud_group_nat(self):
        with tempfile.TemporaryDirectory(prefix="selandia-virt-") as tmp:
            userns = Path(tmp) / "unprivileged_userns_clone"
            userns.write_text("0\n", encoding="utf-8")
            with patch.object(panel_virtualization.shutil, "which", return_value="/usr/bin/bwrap"):
                blocked = panel_virtualization.probe_bubblewrap_state(userns_path=userns)
            self.assertTrue(blocked["bwrap_installed"])
            self.assertFalse(blocked["userns_enabled"])
            self.assertFalse(blocked["ready"])

            userns.write_text("1\n", encoding="utf-8")
            with patch.object(panel_virtualization.shutil, "which", return_value="/usr/bin/bwrap"):
                ready = panel_virtualization.probe_bubblewrap_state(userns_path=userns)
            self.assertTrue(ready["ready"])

            panel = _DummyPanel()
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                frontend_state.clear_cache()
                page = panel_virtualization.VirtualizationPage(panel)
                self.addCleanup(page.destroy)
                page._render_sandbox(blocked)
                page._render_kvm({
                    "user": "tester", "in_libvirt_group": False,
                    "virtqemud_active": True, "virtqemud_enabled": True,
                    "libvirtd_active": False, "libvirtd_enabled": False,
                    "socket_conflict": False, "dnsmasq_installed": True, "nat_firewall_installed": True,
                })
                all_txt = "\n".join(_collect_label_texts(page))
                self.assertIn("virtqemud.socket", all_txt)
                self.assertIn("libvirt", all_txt)
                self.assertIn("dnsmasq", all_txt)
                self.assertIn("kernel.unprivileged_userns_clone", all_txt)
                self.assertIn("Disabled (0)", all_txt)

    def test_security_page_shows_docker_ufw_caveat_when_both_present(self):
        ufw = {
            "installed": True, "active": True, "needs_auth": False,
            "default_in": "deny", "default_out": "allow", "rules": [], "service_enabled": True,
        }
        acc = {
            "user": "tester", "full_name": "Tester", "uid": 1000, "hostname": "arch",
            "groups": ["wheel"], "is_admin": True, "polkit_running": True, "keyring_running": True,
        }
        panel = _DummyPanel()
        with tempfile.TemporaryDirectory(prefix="selandia-sec-") as tmp:
            with patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                frontend_state.clear_cache()
                page = panel_security.SecurityPage(panel)
                self.addCleanup(page.destroy)

                # Both Docker and UFW present -> caveat shown with DOCKER-USER note
                with patch.object(panel_security.shutil, "which", return_value="/usr/bin/docker"), \
                     patch.object(panel_security.subprocess, "run", return_value=MagicMock(stdout="active\n")):
                    caveat = panel_security.probe_docker_ufw_caveat(ufw)
                self.assertTrue(caveat["show"])
                page._render((ufw, acc, caveat))
                self.assertTrue(page.docker_caveat_box.get_visible())
                txt = "\n".join(_collect_label_texts(page.docker_caveat_box))
                self.assertIn("DOCKER-USER", txt)

                # Docker absent -> caveat hidden
                with patch.object(panel_security.shutil, "which", return_value=None):
                    caveat_off = panel_security.probe_docker_ufw_caveat(ufw)
                self.assertFalse(caveat_off["show"])
                page._render((ufw, acc, caveat_off))
                self.assertFalse(page.docker_caveat_box.get_visible())

    def test_language_settings_reads_user_locale_conf_and_lc_overrides(self):
        with tempfile.TemporaryDirectory(prefix="selandia-lang-conf-") as tmp:
            root = Path(tmp)
            state_file = root / "state/language.json"
            sys_conf = root / "etc_locale.conf"
            user_conf = root / "user_locale.conf"

            sys_conf.write_text('LANG="en_US.UTF-8"\nLC_TIME="de_DE.UTF-8"\n', encoding="utf-8")
            user_conf.write_text('LANG="zh_CN.UTF-8"\nLC_NUMERIC="en_US.UTF-8"\nLC_MONETARY="zh_CN.UTF-8"\n', encoding="utf-8")

            with patch.object(language_settings, "available_locales", return_value=["C.utf8", "en_US.utf8", "zh_CN.utf8", "de_DE.utf8"]), \
                 patch.dict(os.environ, {"LC_MESSAGES": "en_US.UTF-8"}, clear=True):
                st = language_settings.read_state(
                    state_path=state_file, system_path=sys_conf, user_locale_path=user_conf,
                )
            self.assertEqual(st["system_locale"], "en_US.UTF-8")
            self.assertEqual(st["user_locale"], "zh_CN.UTF-8")
            self.assertEqual(st["session_locale"], "zh_CN.UTF-8")
            self.assertEqual(st["overrides"], {"LC_MESSAGES": "en_US.UTF-8"})
            self.assertEqual(st["system_locale_overrides"], {"LC_TIME": "de_DE.UTF-8"})
            self.assertEqual(
                st["user_locale_overrides"],
                {"LC_NUMERIC": "en_US.UTF-8", "LC_MONETARY": "zh_CN.UTF-8"},
            )
            self.assertEqual(
                st["effective_overrides"],
                {
                    "LC_TIME": "de_DE.UTF-8",
                    "LC_NUMERIC": "en_US.UTF-8",
                    "LC_MONETARY": "zh_CN.UTF-8",
                    "LC_MESSAGES": "en_US.UTF-8",
                },
            )

            # resolve_ui_language falls back to ~/.config/locale.conf when env is empty
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(
                    language_settings.resolve_ui_language(state_path=state_file, user_locale_path=user_conf),
                    "zh_CN",
                )


if __name__ == "__main__":
    unittest.main()
