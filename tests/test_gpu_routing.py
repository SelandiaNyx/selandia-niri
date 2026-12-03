"""Tests for Windows-style per-application GPU routing backend, gpu-run CLI, and UI."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHELL = ROOT / "niri/shell"
if str(SHELL) not in sys.path:
    sys.path.insert(0, str(SHELL))

import gpu_routing_backend as grb


def _make_fake_drm_tree(
    base: Path,
    cards: list[dict],
) -> Path:
    """Create a realistic synthetic ``/sys/class/drm`` + PCI device tree."""
    drm = base / "sys/class/drm"
    pci_root = base / "sys/bus/pci/devices"
    drivers_root = base / "sys/bus/pci/drivers"
    drm.mkdir(parents=True)
    pci_root.mkdir(parents=True)
    drivers_root.mkdir(parents=True)

    for item in cards:
        slot = item["slot"]
        dev = pci_root / slot
        dev.mkdir(parents=True)
        (dev / "vendor").write_text(item["vendor"] + "\n", encoding="utf-8")
        (dev / "device").write_text(item["device"] + "\n", encoding="utf-8")
        (dev / "class").write_text(item.get("pci_class", "0x030000") + "\n", encoding="utf-8")
        if "boot_vga" in item:
            (dev / "boot_vga").write_text(("1" if item["boot_vga"] else "0") + "\n", encoding="utf-8")
        if "vram_bytes" in item:
            (dev / "mem_info_vram_total").write_text(str(item["vram_bytes"]) + "\n", encoding="utf-8")
        drv = drivers_root / item["driver"]
        drv.mkdir(exist_ok=True)
        (dev / "driver").symlink_to(drv)
        if item.get("render"):
            (dev / "drm" / item["render"]).mkdir(parents=True)

        card_dir = drm / item["card"]
        card_dir.mkdir()
        (card_dir / "device").symlink_to(dev)
        for conn, status in item.get("connectors", []):
            cdir = drm / f"{item['card']}-{conn}"
            cdir.mkdir()
            (cdir / "status").write_text(status + "\n", encoding="utf-8")

    return drm


class GpuDiscoveryAndEnvTests(unittest.TestCase):
    def test_dual_intel_xe_and_i915_discovery_and_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            drm = _make_fake_drm_tree(Path(tmp), [
                {
                    "card": "card0",
                    "slot": "0000:03:00.0",
                    "vendor": "0x8086",
                    "device": "0xe20b",
                    "driver": "xe",
                    "render": "renderD129",
                    "boot_vga": True,
                    "connectors": [("DP-6", "connected"), ("HDMI-A-1", "disconnected")],
                },
                {
                    "card": "card1",
                    "slot": "0000:00:02.0",
                    "vendor": "0x8086",
                    "device": "0x7d67",
                    "driver": "i915",
                    "render": "renderD128",
                    "boot_vga": False,
                    "connectors": [("HDMI-A-2", "disconnected")],
                },
            ])
            names = {
                "0000:03:00.0": "Intel Arc B580 (Battlemage G21)",
                "0000:00:02.0": "Intel Graphics (Arrow Lake-S)",
            }
            gpus = grb.discover_gpus(drm_root=drm, lspci_names=names)
            self.assertEqual(len(gpus), 2)

            dgpu = grb.resolve_gpu("dgpu", gpus)
            igpu = grb.resolve_gpu("igpu", gpus)
            self.assertIsNotNone(dgpu)
            self.assertIsNotNone(igpu)
            assert dgpu is not None and igpu is not None

            self.assertEqual(dgpu["pci_slot"], "0000:03:00.0")
            self.assertEqual(dgpu["driver"], "xe")
            self.assertEqual(dgpu["render_node"], "/dev/dri/renderD129")
            self.assertEqual(dgpu["connected_outputs"], ["DP-6"])
            self.assertTrue(dgpu["is_primary_display"])

            self.assertEqual(igpu["pci_slot"], "0000:00:02.0")
            self.assertEqual(igpu["driver"], "i915")
            self.assertEqual(igpu["render_node"], "/dev/dri/renderD128")
            self.assertEqual(igpu["connected_outputs"], [])
            self.assertFalse(igpu["is_primary_display"])

            # Mesa GLX/EGL requires DRI_PRIME without trailing '!', whereas Vulkan layer needs '!'.
            igpu_env = grb.build_gpu_env(igpu)
            self.assertEqual(igpu_env["DRI_PRIME"], "pci-0000_00_02_0")
            self.assertEqual(igpu_env["MESA_VK_DEVICE_SELECT"], "8086:7d67!")
            self.assertEqual(igpu_env["MESA_VK_DEVICE_SELECT_FORCE_DEFAULT_DEVICE"], "1")
            self.assertNotIn("__NV_PRIME_RENDER_OFFLOAD", igpu_env)

            # Explicit PCI slot mode resolves properly.
            self.assertEqual(grb.resolve_gpu("pci-0000:00:02.0", gpus)["card"], "card1")

    def test_hybrid_intel_nvidia_offload_and_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            drm = _make_fake_drm_tree(Path(tmp), [
                {
                    "card": "card0",
                    "slot": "0000:00:02.0",
                    "vendor": "0x8086",
                    "device": "0x9a49",
                    "driver": "i915",
                    "render": "renderD128",
                    "connectors": [("eDP-1", "connected")],
                },
                {
                    "card": "card1",
                    "slot": "0000:01:00.0",
                    "vendor": "0x10de",
                    "device": "0x2704",
                    "pci_class": "0x030200",
                    "driver": "nvidia",
                    "render": "renderD129",
                },
            ])
            gpus = grb.discover_gpus(drm_root=drm, lspci_names={})
            dgpu = grb.resolve_gpu("dgpu", gpus)
            igpu = grb.resolve_gpu("igpu", gpus)
            assert dgpu is not None and igpu is not None

            self.assertEqual(dgpu["driver"], "nvidia")
            nv_env = grb.build_gpu_env(dgpu)
            self.assertEqual(nv_env["__NV_PRIME_RENDER_OFFLOAD"], "1")
            self.assertEqual(nv_env["__GLX_VENDOR_LIBRARY_NAME"], "nvidia")
            self.assertEqual(nv_env["__VK_LAYER_NV_optimus"], "NVIDIA_only")
            self.assertEqual(nv_env["MESA_VK_DEVICE_SELECT"], "10de:2704!")

            # Applying iGPU env must clear inherited NVIDIA offload variables.
            live_env = dict(nv_env)
            grb.apply_gpu_env_to_environ(igpu, live_env)
            for key in grb.NVIDIA_OFFLOAD_VARS:
                self.assertNotIn(key, live_env)
            self.assertEqual(live_env["DRI_PRIME"], "pci-0000_00_02_0")

    def test_pci_gpu_name_formatter(self):
        self.assertEqual(
            grb._format_pci_gpu_name("Intel Corporation", "Battlemage G21 [Arc B580]", "8086"),
            "Intel Arc B580 (Battlemage G21)",
        )
        self.assertEqual(
            grb._format_pci_gpu_name("Intel Corporation", "Arrow Lake-S [Intel Graphics]", "8086"),
            "Intel Graphics (Arrow Lake-S)",
        )


class DesktopOverrideLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.user_dir = root / "user_apps"
        self.sys_dir = root / "sys_apps"
        self.user_dir.mkdir()
        self.sys_dir.mkdir()
        self.manifest = root / "state/gpu_app_prefs.json"
        self.runner = root / "Selandia's Niri/niri/scripts/gpu-run"

    def test_system_desktop_override_wrap_switch_and_clean_unlink(self):
        sys_desktop = self.sys_dir / "firefox.desktop"
        original_text = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Firefox\n"
            "Name[zh_CN]=火狐浏览器\n"
            "Icon=firefox\n"
            "Exec=/usr/lib/firefox/firefox %u\n"
            "DBusActivatable=true\n"
            "Categories=Network;WebBrowser;\n"
            "\n"
            "[Desktop Action new-window]\n"
            "Name=New Window\n"
            "Exec=/usr/lib/firefox/firefox --new-window %u\n"
        )
        sys_desktop.write_text(original_text, encoding="utf-8")

        # Assign to iGPU -> creates managed user override, leaves system file untouched.
        ok, _ = grb.set_app_gpu_preference(
            "firefox.desktop", "igpu",
            user_dir=self.user_dir, system_dirs=[self.sys_dir],
            gpu_run_path=self.runner, manifest_path=self.manifest, refresh_db=False,
        )
        self.assertTrue(ok)
        self.assertEqual(sys_desktop.read_text(encoding="utf-8"), original_text)

        override = self.user_dir / "firefox.desktop"
        self.assertTrue(override.is_file())
        content = override.read_text(encoding="utf-8")
        self.assertIn(grb.MANAGED_HEADER, content)
        self.assertIn("DBusActivatable=false", content)
        self.assertIn(f"{grb.PREF_KEY}=igpu", content)
        # Path with spaces & apostrophe must be quoted per Desktop Entry Spec.
        quoted_runner = grb.format_desktop_exec_arg(str(self.runner))
        self.assertIn(f"Exec={quoted_runner} igpu -- /usr/lib/firefox/firefox %u", content)
        self.assertIn(f"Exec={quoted_runner} igpu -- /usr/lib/firefox/firefox --new-window %u", content)

        # Listing sees Chinese name and active igpu mode.
        apps = grb.list_installed_apps(user_dir=self.user_dir, system_dirs=[self.sys_dir], prefer_zh=True)
        self.assertEqual(len(apps), 1)
        self.assertEqual(apps[0]["name"], "火狐浏览器")
        self.assertEqual(apps[0]["gpu_mode"], "igpu")
        self.assertEqual(apps[0]["orig_exec"], "/usr/lib/firefox/firefox %u")

        # Switching igpu -> dgpu must NOT double-wrap Exec=.
        ok, _ = grb.set_app_gpu_preference(
            "firefox.desktop", "dgpu",
            user_dir=self.user_dir, system_dirs=[self.sys_dir],
            gpu_run_path=self.runner, manifest_path=self.manifest, refresh_db=False,
        )
        self.assertTrue(ok)
        content_dgpu = override.read_text(encoding="utf-8")
        self.assertEqual(content_dgpu.count("gpu-run"), 2)  # once in [Desktop Entry], once in [Desktop Action]
        self.assertIn(f"Exec={quoted_runner} dgpu -- /usr/lib/firefox/firefox %u", content_dgpu)

        # Resetting back to default must cleanly unlink managed user copy.
        ok, _ = grb.set_app_gpu_preference(
            "firefox.desktop", "default",
            user_dir=self.user_dir, system_dirs=[self.sys_dir],
            gpu_run_path=self.runner, manifest_path=self.manifest, refresh_db=False,
        )
        self.assertTrue(ok)
        self.assertFalse(override.exists())
        self.assertEqual(json.loads(self.manifest.read_text(encoding="utf-8")), {})

    def test_user_only_desktop_edited_in_place_and_never_deleted(self):
        steam_game = self.user_dir / "Counter-Strike 2.desktop"
        orig = (
            "[Desktop Entry]\n"
            "Name=Counter-Strike 2\n"
            "Exec=steam steam://rungameid/730\n"
            "Icon=steam_icon_730\n"
            "Type=Application\n"
            "DBusActivatable=true\n"
        )
        steam_game.write_text(orig, encoding="utf-8")
        os.chmod(steam_game, 0o755)

        ok, _ = grb.set_app_gpu_preference(
            "Counter-Strike 2.desktop", "dgpu",
            user_dir=self.user_dir, system_dirs=[self.sys_dir],
            gpu_run_path=Path("/home/user/.config/niri/scripts/gpu-run"),
            manifest_path=self.manifest, refresh_db=False,
        )
        self.assertTrue(ok)
        wrapped = steam_game.read_text(encoding="utf-8")
        self.assertIn(grb.IN_PLACE_HEADER, wrapped)
        self.assertIn(grb.ORIG_DBUS_HEADER, wrapped)
        self.assertIn("DBusActivatable=false", wrapped)
        self.assertIn("Exec=/home/user/.config/niri/scripts/gpu-run dgpu -- steam steam://rungameid/730", wrapped)
        self.assertEqual(steam_game.stat().st_mode & 0o777, 0o755)

        # Resetting must preserve the user's .desktop file and restore Exec & DBusActivatable!
        ok, count = grb.reset_all_app_preferences(
            user_dir=self.user_dir, system_dirs=[self.sys_dir],
            gpu_run_path=Path("/home/user/.config/niri/scripts/gpu-run"),
            manifest_path=self.manifest,
        )
        self.assertTrue(ok)
        self.assertEqual(count, 1)
        self.assertTrue(steam_game.is_file())
        restored = steam_game.read_text(encoding="utf-8")
        self.assertNotIn("gpu-run", restored)
        self.assertNotIn(grb.IN_PLACE_HEADER, restored)
        self.assertIn("DBusActivatable=true", restored)
        self.assertIn("Exec=steam steam://rungameid/730", restored)

    def test_invalid_desktop_id_rejected(self):
        with self.assertRaises(ValueError):
            grb.set_app_gpu_preference("../evil.desktop", "igpu", user_dir=self.user_dir, system_dirs=[self.sys_dir])

    def test_waydroid_desktop_entries_rejected_and_stale_overrides_cleaned(self):
        sys_wd = self.sys_dir / "Waydroid.desktop"
        sys_wd.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Waydroid\n"
            "Exec=waydroid\n"
            "Icon=waydroid\n"
            "Categories=X-WayDroid-App;Utility;\n",
            encoding="utf-8",
        )
        user_sub = self.user_dir / "waydroid.com.example.game.desktop"
        user_sub.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Example Android Game\n"
            "Exec=waydroid app launch com.example.game\n"
            "Icon=waydroid\n"
            "Categories=X-WayDroid-App;\n",
            encoding="utf-8",
        )
        custom_wd = self.sys_dir / "android-ui.desktop"
        custom_wd.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Android Full UI\n"
            "Exec=env FOO=1 /usr/bin/waydroid show-full-ui\n"
            "Icon=waydroid\n",
            encoding="utf-8",
        )
        sys_ff = self.sys_dir / "firefox.desktop"
        sys_ff.write_text(
            "[Desktop Entry]\nType=Application\nName=Firefox\nExec=firefox %u\nIcon=firefox\n",
            encoding="utf-8",
        )

        apps = {a["desktop_id"]: a for a in grb.list_installed_apps(user_dir=self.user_dir, system_dirs=[self.sys_dir])}
        self.assertTrue(apps["Waydroid.desktop"]["is_waydroid"])
        self.assertTrue(apps["waydroid.com.example.game.desktop"]["is_waydroid"])
        self.assertTrue(apps["android-ui.desktop"]["is_waydroid"])
        self.assertFalse(apps["firefox.desktop"]["is_waydroid"])

        # Per-app gpu-run preference MUST be refused for all Waydroid entries.
        for did in ("Waydroid.desktop", "waydroid.com.example.game.desktop", "android-ui.desktop"):
            ok, msg = grb.set_app_gpu_preference(
                did, "igpu",
                user_dir=self.user_dir, system_dirs=[self.sys_dir],
                gpu_run_path=self.runner, manifest_path=self.manifest, refresh_db=False,
            )
            self.assertFalse(ok, f"Expected refusal for {did}")
            self.assertIn("Waydroid", msg)
        self.assertFalse((self.user_dir / "Waydroid.desktop").exists())

        # Normal app still works normally.
        ok, _ = grb.set_app_gpu_preference(
            "firefox.desktop", "igpu",
            user_dir=self.user_dir, system_dirs=[self.sys_dir],
            gpu_run_path=self.runner, manifest_path=self.manifest, refresh_db=False,
        )
        self.assertTrue(ok)

        # Simulate pre-existing stale Waydroid overrides (managed copy + in-place user file).
        stale_managed = self.user_dir / "Waydroid.desktop"
        stale_managed.write_text(
            f"{grb.MANAGED_HEADER}\n"
            f"{grb.MANAGED_SOURCE_PREFIX}{sys_wd}\n"
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Waydroid\n"
            "Exec=/home/user/.config/niri/scripts/gpu-run igpu -- waydroid\n"
            "Categories=X-WayDroid-App;Utility;\n"
            f"{grb.PREF_KEY}=igpu\n",
            encoding="utf-8",
        )
        user_sub.write_text(
            f"{grb.IN_PLACE_HEADER}\n"
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Example Android Game\n"
            "Exec=/home/user/.config/niri/scripts/gpu-run dgpu -- waydroid app launch com.example.game\n"
            "Categories=X-WayDroid-App;\n"
            f"{grb.PREF_KEY}=dgpu\n",
            encoding="utf-8",
        )

        ok, cleaned = grb.cleanup_stale_waydroid_overrides(
            user_dir=self.user_dir, system_dirs=[self.sys_dir],
            gpu_run_path=self.runner, manifest_path=self.manifest, refresh_db=False,
        )
        self.assertTrue(ok)
        self.assertEqual(set(cleaned), {"Waydroid.desktop", "waydroid.com.example.game.desktop"})
        # Managed copy unlinked cleanly; user-only sub-app unwrapped in place and preserved!
        self.assertFalse(stale_managed.exists())
        self.assertTrue(user_sub.is_file())
        unwrapped = user_sub.read_text(encoding="utf-8")
        self.assertNotIn("gpu-run", unwrapped)
        self.assertIn("Exec=waydroid app launch com.example.game", unwrapped)
        # Regular Firefox override must remain intact.
        self.assertTrue((self.user_dir / "firefox.desktop").is_file())


class WaydroidGpuHelperTests(unittest.TestCase):
    GPUS = [
        {
            "role": "dgpu",
            "pci_slot": "0000:03:00.0",
            "render_node": "/dev/dri/renderD129",
            "vendor_id": "8086",
            "name": "Intel Arc B580 (Battlemage G21)",
        },
        {
            "role": "igpu",
            "pci_slot": "0000:00:02.0",
            "render_node": "/dev/dri/renderD128",
            "vendor_id": "8086",
            "name": "Intel Graphics (Arrow Lake-S)",
        },
    ]

    @staticmethod
    def _populate_waydroid_tree(wd_dir: Path, node: str, *, pin_path: Path | None = None, pin_slot: str = "0000:03:00.0"):
        (wd_dir / "lxc/waydroid").mkdir(parents=True, exist_ok=True)
        rel = node.lstrip("/")
        (wd_dir / "waydroid.cfg").write_text(
            f"[waydroid]\ndrm_device = {node}\narch = x86_64\n\n[properties]\n",
            encoding="utf-8",
        )
        (wd_dir / "waydroid_base.prop").write_text(
            f"sys.use_memfd=true\ngralloc.gbm.device={node}\nro.hardware.vulkan=intel\n",
            encoding="utf-8",
        )
        (wd_dir / "waydroid.prop").write_text(
            f"sys.use_memfd=true\ngralloc.gbm.device={node}\nro.hardware.vulkan=intel\n",
            encoding="utf-8",
        )
        (wd_dir / "lxc/waydroid/config_nodes").write_text(
            "lxc.mount.entry = tmpfs dev tmpfs nosuid 0 0\n"
            f"lxc.mount.entry = {node} {rel} none bind,create=file,optional 0 0\n"
            "lxc.mount.entry = /dev/fb0 dev/fb0 none bind,create=file,optional 0 0\n",
            encoding="utf-8",
        )
        if pin_path is not None:
            pin_path.write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                "python3 - <<'PY'\n"
                "from pathlib import Path\n"
                f'preferred = Path("/dev/dri/by-path/pci-{pin_slot}-render")\n'
                f'marker = Path({str(wd_dir / "pin_ran.txt")!r})\n'
                'marker.write_text(str(preferred), encoding="utf-8")\n'
                "PY\n",
                encoding="utf-8",
            )
            os.chmod(pin_path, 0o755)

    def test_waydroid_status_and_switch_command(self):
        gpus = self.GPUS
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "waydroid.cfg"
            cfg.write_text("[waydroid]\ndrm_device = /dev/dri/renderD129\n", encoding="utf-8")
            pin = Path(tmp) / "pin.sh"
            pin.write_text("#!/usr/bin/env bash\n", encoding="utf-8")

            st = grb.read_waydroid_gpu_status(gpus, cfg_path=cfg, pin_script=pin)
            self.assertTrue(st["installed"])
            self.assertEqual(st["drm_device"], "/dev/dri/renderD129")
            self.assertEqual(st["gpu"]["role"], "dgpu")
            self.assertTrue(st["has_pin_hook"])
            self.assertFalse(st["config_mismatch"])

            cmd_with_pin = grb.build_waydroid_gpu_switch_command(gpus[1], pin_script=pin)
            self.assertIn("pci-0000:00:02.0-render", cmd_with_pin)
            self.assertIn("/dev/dri/renderD128", cmd_with_pin)
            self.assertIn("waydroid-container.service", cmd_with_pin)
            self.assertIn("sudo python3 -c '", cmd_with_pin)
            self.assertEqual(cmd_with_pin.split(" '", 1)[0].count("sudo "), 1)
            self.assertIn(grb.WAYDROID_VERIFY_DEVICE_CMD, cmd_with_pin)

            cmd_no_pin = grb.build_waydroid_gpu_switch_command(gpus[1], pin_script=Path(tmp) / "missing.sh")
            self.assertIn("/dev/dri/renderD128", cmd_no_pin)
            self.assertIn("waydroid-container.service", cmd_no_pin)
            self.assertIn("sudo python3 -c '", cmd_no_pin)
            self.assertEqual(cmd_no_pin.split(" '", 1)[0].count("sudo "), 1)
            self.assertIn(grb.WAYDROID_VERIFY_DEVICE_CMD, cmd_no_pin)

    def test_waydroid_status_multi_file_precedence_and_mismatch_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wd = root / "waydroid"
            pin = root / "waydroid-pin-arc-gpu.sh"
            self._populate_waydroid_tree(wd, "/dev/dri/renderD129", pin_path=pin, pin_slot="0000:03:00.0")

            st = grb.read_waydroid_gpu_status(self.GPUS, cfg_path=wd / "waydroid.cfg", pin_script=pin)
            self.assertEqual(st["drm_device"], "/dev/dri/renderD129")
            self.assertEqual(st["config_nodes_device"], "/dev/dri/renderD129")
            self.assertEqual(st["base_prop_device"], "/dev/dri/renderD129")
            self.assertEqual(st["pin_slot"], "0000:03:00.0")
            self.assertFalse(st["config_mismatch"])

            # Manually changing only waydroid.cfg must NOT mask config_nodes and MUST flag mismatch.
            (wd / "waydroid.cfg").write_text("[waydroid]\ndrm_device = /dev/dri/renderD128\n", encoding="utf-8")
            st_drift = grb.read_waydroid_gpu_status(self.GPUS, cfg_path=wd / "waydroid.cfg", pin_script=pin)
            self.assertEqual(st_drift["drm_device"], "/dev/dri/renderD129")
            self.assertTrue(st_drift["config_mismatch"])

            # Updating all 4 Waydroid files while leaving pin_script on dGPU MUST flag mismatch.
            self._populate_waydroid_tree(wd, "/dev/dri/renderD128", pin_path=pin, pin_slot="0000:03:00.0")
            st_pin_drift = grb.read_waydroid_gpu_status(self.GPUS, cfg_path=wd / "waydroid.cfg", pin_script=pin)
            self.assertEqual(st_pin_drift["drm_device"], "/dev/dri/renderD128")
            self.assertEqual(st_pin_drift["pin_slot"], "0000:03:00.0")
            self.assertTrue(st_pin_drift["config_mismatch"])

    def test_patch_waydroid_gpu_files_roundtrip_and_missing_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wd = root / "waydroid"
            pin = root / "waydroid-pin-arc-gpu.sh"
            self._populate_waydroid_tree(wd, "/dev/dri/renderD129", pin_path=pin, pin_slot="0000:03:00.0")

            # Round-trip dGPU -> iGPU -> dGPU via pure helper.
            res_igpu = grb.patch_waydroid_gpu_files(self.GPUS[1], waydroid_dir=wd, pin_script=pin, run_pin_script=True)
            self.assertEqual(res_igpu["node"], "/dev/dri/renderD128")
            self.assertIn("pci-0000:00:02.0-render", (wd / "pin_ran.txt").read_text(encoding="utf-8"))
            st_i = grb.read_waydroid_gpu_status(self.GPUS, cfg_path=wd / "waydroid.cfg", pin_script=pin)
            self.assertEqual(st_i["drm_device"], "/dev/dri/renderD128")
            self.assertEqual(st_i["pin_slot"], "0000:00:02.0")
            self.assertFalse(st_i["config_mismatch"])

            grb.patch_waydroid_gpu_files(self.GPUS[0], waydroid_dir=wd, pin_script=pin, run_pin_script=True)
            st_d = grb.read_waydroid_gpu_status(self.GPUS, cfg_path=wd / "waydroid.cfg", pin_script=pin)
            self.assertEqual(st_d["drm_device"], "/dev/dri/renderD129")
            self.assertEqual(st_d["pin_slot"], "0000:03:00.0")
            self.assertFalse(st_d["config_mismatch"])

            # Fresh waydroid init layout missing drm_device / gralloc.gbm.device / ro.hardware.vulkan / renderD mount.
            wd_fresh = root / "fresh"
            (wd_fresh / "lxc/waydroid").mkdir(parents=True)
            (wd_fresh / "waydroid.cfg").write_text("[waydroid]\narch = x86_64\n", encoding="utf-8")
            (wd_fresh / "waydroid_base.prop").write_text("sys.use_memfd=true\n", encoding="utf-8")
            (wd_fresh / "lxc/waydroid/config_nodes").write_text("lxc.mount.entry = tmpfs dev tmpfs nosuid 0 0\n", encoding="utf-8")
            grb.patch_waydroid_gpu_files(self.GPUS[1], waydroid_dir=wd_fresh, pin_script=root / "absent.sh")
            self.assertIn("drm_device = /dev/dri/renderD128", (wd_fresh / "waydroid.cfg").read_text(encoding="utf-8"))
            base_txt = (wd_fresh / "waydroid_base.prop").read_text(encoding="utf-8")
            self.assertIn("gralloc.gbm.device=/dev/dri/renderD128", base_txt)
            self.assertIn("ro.hardware.vulkan=intel", base_txt)
            self.assertIn(
                "lxc.mount.entry = /dev/dri/renderD128 dev/dri/renderD128 none bind,create=file,optional 0 0",
                (wd_fresh / "lxc/waydroid/config_nodes").read_text(encoding="utf-8"),
            )

            # Broken pin script without pci-*-render must fail loudly.
            bad_pin = root / "bad_pin.sh"
            bad_pin.write_text("#!/usr/bin/env bash\necho noop\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                grb.patch_waydroid_gpu_files(self.GPUS[1], waydroid_dir=wd_fresh, pin_script=bad_pin)

    def test_waydroid_switch_command_bash_and_fish_dry_run_roundtrip(self):
        import shutil as _shutil

        shells = ["bash"]
        if _shutil.which("fish"):
            shells.append("fish")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wd = root / "waydroid"
            pin = root / "waydroid-pin-arc-gpu.sh"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            log_file = root / "calls.log"

            # Stub sudo / systemctl / waydroid to dry-run the REAL single-sudo command without root.
            for tool_name, body in (
                ("sudo", f'#!/usr/bin/env bash\necho "SUDO:$*" >> "{log_file}"\nexec "$@"\n'),
                ("systemctl", f'#!/usr/bin/env bash\necho "SYSTEMCTL:$*" >> "{log_file}"\nexit 0\n'),
                ("waydroid", f'#!/usr/bin/env bash\necho "WAYDROID:$*" >> "{log_file}"\nexit 1\n'),
            ):
                p = bin_dir / tool_name
                p.write_text(body, encoding="utf-8")
                os.chmod(p, 0o755)

            env = dict(os.environ, PATH=f"{bin_dir}:{os.environ.get('PATH', '')}")
            self._populate_waydroid_tree(wd, "/dev/dri/renderD129", pin_path=pin, pin_slot="0000:03:00.0")

            for sh in shells:
                # 1) Switch dGPU -> iGPU
                log_file.write_text("", encoding="utf-8")
                cmd_igpu = grb.build_waydroid_gpu_switch_command(
                    self.GPUS[1], pin_script=pin, waydroid_dir=wd, use_sudo=True, manage_service=True, run_pin_script=True,
                )
                syn = subprocess.run([sh, "-n"], input=cmd_igpu, text=True, capture_output=True, timeout=10)
                self.assertEqual(syn.returncode, 0, f"{sh} -n failed: {syn.stderr}")

                res = subprocess.run([sh, "-c", cmd_igpu], env=env, text=True, capture_output=True, timeout=15)
                self.assertEqual(res.returncode, 0, f"{sh} iGPU dry-run failed: {res.stdout}\n{res.stderr}")
                self.assertIn("[OK] Waydroid GPU -> /dev/dri/renderD128", res.stdout)
                self.assertIn(grb.WAYDROID_VERIFY_DEVICE_CMD, res.stdout)
                self.assertIn(grb.WAYDROID_VERIFY_RENDERER_CMD, res.stdout)
                self.assertIn("RC6", res.stdout)
                self.assertIn("gt_act_freq_mhz", res.stdout)
                # Ensure verify command itself parses cleanly in both bash and fish.
                vsyn = subprocess.run([sh, "-n"], input=grb.WAYDROID_VERIFY_COMMAND, text=True, capture_output=True, timeout=10)
                self.assertEqual(vsyn.returncode, 0, f"{sh} -n verify command failed: {vsyn.stderr}")

                calls = log_file.read_text(encoding="utf-8").splitlines()
                self.assertEqual(sum(1 for c in calls if c.startswith("SUDO:")), 1, f"{sh}: expected single sudo")
                self.assertIn("WAYDROID:session stop", calls)
                self.assertIn("SYSTEMCTL:stop waydroid-container.service", calls)
                self.assertIn("SYSTEMCTL:restart waydroid-container.service", calls)
                self.assertIn("pci-0000:00:02.0-render", pin.read_text(encoding="utf-8"))
                self.assertIn("pci-0000:00:02.0-render", (wd / "pin_ran.txt").read_text(encoding="utf-8"))
                st_i = grb.read_waydroid_gpu_status(self.GPUS, cfg_path=wd / "waydroid.cfg", pin_script=pin)
                self.assertEqual(st_i["drm_device"], "/dev/dri/renderD128")
                self.assertEqual(st_i["config_nodes_device"], "/dev/dri/renderD128")
                self.assertEqual(st_i["base_prop_device"], "/dev/dri/renderD128")
                self.assertEqual(st_i["prop_device"], "/dev/dri/renderD128")
                self.assertEqual(st_i["cfg_device"], "/dev/dri/renderD128")
                self.assertEqual(st_i["pin_slot"], "0000:00:02.0")
                self.assertFalse(st_i["config_mismatch"])

                # 2) Round-trip back iGPU -> dGPU
                log_file.write_text("", encoding="utf-8")
                cmd_dgpu = grb.build_waydroid_gpu_switch_command(
                    self.GPUS[0], pin_script=pin, waydroid_dir=wd, use_sudo=True, manage_service=True, run_pin_script=True,
                )
                syn_d = subprocess.run([sh, "-n"], input=cmd_dgpu, text=True, capture_output=True, timeout=10)
                self.assertEqual(syn_d.returncode, 0, f"{sh} -n dGPU failed: {syn_d.stderr}")

                res_d = subprocess.run([sh, "-c", cmd_dgpu], env=env, text=True, capture_output=True, timeout=15)
                self.assertEqual(res_d.returncode, 0, f"{sh} dGPU dry-run failed: {res_d.stdout}\n{res_d.stderr}")
                self.assertIn("[OK] Waydroid GPU -> /dev/dri/renderD129", res_d.stdout)
                self.assertIn("pci-0000:03:00.0-render", pin.read_text(encoding="utf-8"))
                st_d = grb.read_waydroid_gpu_status(self.GPUS, cfg_path=wd / "waydroid.cfg", pin_script=pin)
                self.assertEqual(st_d["drm_device"], "/dev/dri/renderD129")
                self.assertEqual(st_d["pin_slot"], "0000:03:00.0")
                self.assertFalse(st_d["config_mismatch"])

            # 3) Non-pin-script fresh waydroid init layout in both bash and fish.
            wd_fresh = root / "fresh_wd"
            (wd_fresh / "lxc/waydroid").mkdir(parents=True)
            (wd_fresh / "waydroid.cfg").write_text("[waydroid]\narch = x86_64\n", encoding="utf-8")
            (wd_fresh / "waydroid_base.prop").write_text("sys.use_memfd=true\n", encoding="utf-8")
            (wd_fresh / "lxc/waydroid/config_nodes").write_text("lxc.mount.entry = tmpfs dev tmpfs nosuid 0 0\n", encoding="utf-8")
            for sh in shells:
                cmd_fresh = grb.build_waydroid_gpu_switch_command(
                    self.GPUS[1], pin_script=root / "no_pin.sh", waydroid_dir=wd_fresh, use_sudo=False, manage_service=False,
                )
                res_f = subprocess.run([sh, "-c", cmd_fresh], env=env, text=True, capture_output=True, timeout=15)
                self.assertEqual(res_f.returncode, 0, f"{sh} fresh dry-run failed: {res_f.stdout}\n{res_f.stderr}")
                st_f = grb.read_waydroid_gpu_status(self.GPUS, cfg_path=wd_fresh / "waydroid.cfg", pin_script=root / "no_pin.sh")
                self.assertEqual(st_f["drm_device"], "/dev/dri/renderD128")
                self.assertEqual(st_f["cfg_device"], "/dev/dri/renderD128")
                self.assertEqual(st_f["base_prop_device"], "/dev/dri/renderD128")
                self.assertEqual(st_f["config_nodes_device"], "/dev/dri/renderD128")
                self.assertFalse(st_f["config_mismatch"])


class TerminalCommandInvocationTests(unittest.TestCase):
    def test_run_terminal_command_inserts_separator_and_preserves_quotes(self):
        import component_preferences
        import omni_ui

        switch_cmd = grb.build_waydroid_gpu_switch_command(WaydroidGpuHelperTests.GPUS[1])
        wrapper_argv = omni_ui.run_terminal_command(["bash", "-lc", switch_cmd], title="Waydroid GPU Switch")
        term_idx = wrapper_argv.index("terminal")
        term_args = wrapper_argv[term_idx + 1:]
        self.assertIn("--", term_args)
        sep_idx = term_args.index("--")
        self.assertEqual(term_args[sep_idx + 1:], ["bash", "-lc", switch_cmd])

        alacritty_argv = component_preferences.terminal_command(
            term_args, settings=component_preferences.DEFAULTS, which=lambda v: v,
        )
        cmd_idx = alacritty_argv.index("--command")
        self.assertIn("--hold", alacritty_argv[:cmd_idx])
        self.assertIn("--title", alacritty_argv[:cmd_idx])
        self.assertEqual(alacritty_argv[cmd_idx + 1:], ["bash", "-lc", switch_cmd])

        # Inner command beginning with a flag like --hold or --title must NOT be swallowed.
        flag_argv = omni_ui.run_terminal_command(["--hold", "--title", "inner"], title="Outer")
        alacritty_flag = component_preferences.terminal_command(
            flag_argv[flag_argv.index("terminal") + 1:],
            settings=component_preferences.DEFAULTS,
            which=lambda v: v,
        )
        f_idx = alacritty_flag.index("--command")
        self.assertEqual(alacritty_flag[f_idx + 1:], ["--hold", "--title", "inner"])


class GpuRunScriptIntegrationTests(unittest.TestCase):
    def test_gpu_run_exec_passes_env_and_preserves_spaced_args(self):
        runner = ROOT / "niri/scripts/gpu-run"
        self.assertTrue(os.access(runner, os.X_OK), "niri/scripts/gpu-run must be executable")

        gpus = grb.discover_gpus(include_names=False)
        probe_code = (
            "import json, os, sys; "
            "print(json.dumps({"
            "'DRI_PRIME': os.environ.get('DRI_PRIME'), "
            "'MESA_VK_DEVICE_SELECT': os.environ.get('MESA_VK_DEVICE_SELECT'), "
            "'FORCE': os.environ.get('MESA_VK_DEVICE_SELECT_FORCE_DEFAULT_DEVICE'), "
            "'argv': sys.argv[1:]"
            "}))"
        )

        # Auto mode passes through untouched with spaced args intact.
        proc_auto = subprocess.run(
            [str(runner), "auto", "--", sys.executable, "-c", probe_code, "hello world", "it's ok"],
            capture_output=True, text=True, check=True, timeout=10,
        )
        data_auto = json.loads(proc_auto.stdout)
        self.assertEqual(data_auto["argv"], ["hello world", "it's ok"])

        # If this host has an iGPU and/or dGPU, verify exact env injection end-to-end.
        for mode in ("igpu", "dgpu"):
            target = grb.resolve_gpu(mode, gpus)
            if target is None:
                continue
            proc = subprocess.run(
                [str(runner), mode, "--", sys.executable, "-c", probe_code, "arg one", "arg 'two'"],
                capture_output=True, text=True, check=True, timeout=10,
            )
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["DRI_PRIME"], target["dri_prime_id"])
            self.assertEqual(payload["MESA_VK_DEVICE_SELECT"], f"{target['vulkan_id']}!")
            self.assertEqual(payload["FORCE"], "1")
            self.assertEqual(payload["argv"], ["arg one", "arg 'two'"])


class PerformancePageGpuUiTests(unittest.TestCase):
    def test_gpu_preference_card_renders_and_filters(self):
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk

        if not Gtk.init_check([])[0]:
            self.skipTest("No display available for GTK3 widget test")

        import panel_performance

        class FakePanel:
            panel_width = 1280
            def work(self, fn, done=None, err=None, commit=False):
                try:
                    res = fn()
                except Exception as exc:
                    if err:
                        err(exc)
                    return
                if done:
                    done(res)
            def feedback(self, msg, error=False):
                self.last_feedback = (msg, error)
            def launch_external(self, cmd):
                self.last_cmd = cmd
            def select_control_tab(self, key):
                self.last_tab = key
            def state_value(self, key, default=None):
                return default
            def register_live_control(self, *args, **kwargs):
                pass
            def apply_setting(self, *args, **kwargs):
                pass

        page = panel_performance.PerformancePage(FakePanel())
        sample = {
            "gpus": [
                {
                    "role": "dgpu",
                    "pci_slot": "0000:03:00.0",
                    "card": "card0",
                    "render_node": "/dev/dri/renderD129",
                    "driver": "xe",
                    "vendor_id": "8086",
                    "device_id": "e20b",
                    "vulkan_id": "8086:e20b",
                    "dri_prime_id": "pci-0000_03_00_0",
                    "name": "Intel Arc B580 (Battlemage G21)",
                    "connected_outputs": ["DP-6"],
                    "is_primary_display": True,
                },
                {
                    "role": "igpu",
                    "pci_slot": "0000:00:02.0",
                    "card": "card1",
                    "render_node": "/dev/dri/renderD128",
                    "driver": "i915",
                    "vendor_id": "8086",
                    "device_id": "7d67",
                    "vulkan_id": "8086:7d67",
                    "dri_prime_id": "pci-0000_00_02_0",
                    "name": "Intel Graphics (Arrow Lake-S)",
                    "connected_outputs": [],
                    "is_primary_display": False,
                },
            ],
            "has_multi_gpu": True,
            "igpu": {
                "role": "igpu",
                "pci_slot": "0000:00:02.0",
                "render_node": "/dev/dri/renderD128",
                "vendor_id": "8086",
                "name": "Intel Graphics (Arrow Lake-S)",
            },
            "dgpu": {
                "role": "dgpu",
                "pci_slot": "0000:03:00.0",
                "render_node": "/dev/dri/renderD129",
                "vendor_id": "8086",
                "name": "Intel Arc B580 (Battlemage G21)",
            },
            "apps": [
                {
                    "desktop_id": "obs.desktop",
                    "name": "OBS Studio",
                    "name_en": "OBS Studio",
                    "icon": "com.obsproject.Studio",
                    "orig_exec": "obs",
                    "gpu_mode": "igpu",
                    "categories": ["AudioVideo"],
                },
                {
                    "desktop_id": "firefox.desktop",
                    "name": "Firefox",
                    "name_en": "Firefox",
                    "icon": "firefox",
                    "orig_exec": "firefox %u",
                    "gpu_mode": "default",
                    "categories": ["Network"],
                },
            ],
            "custom_count": 1,
            "waydroid": {
                "installed": True,
                "drm_device": "/dev/dri/renderD129",
                "gpu": {
                    "role": "dgpu",
                    "pci_slot": "0000:03:00.0",
                    "render_node": "/dev/dri/renderD129",
                    "vendor_id": "8086",
                    "name": "Intel Arc B580 (Battlemage G21)",
                },
                "has_pin_hook": True,
            },
            "gpu_run_path": "/home/SelandiaNyx/.config/niri/scripts/gpu-run",
        }

        page._render_gpu_routing(sample)
        self.assertEqual(len(page.gpu_topology_rows.get_children()), 2)
        self.assertEqual(len(page.gpu_app_rows.get_children()), 2)
        self.assertTrue(page.gpu_reset_all_btn.get_sensitive())
        self.assertTrue(page.waydroid_gpu_box.get_visible())

        # Custom filter shows only OBS Studio.
        page.gpu_filter_custom_btn.set_active(True)
        self.assertEqual(len(page.gpu_app_rows.get_children()), 1)

        # Back to All + search "firefox" shows only Firefox (Gtk.SearchEntry debounces search-changed).
        page.gpu_filter_all_btn.set_active(True)
        page.gpu_app_search.set_text("firefox")
        page.gpu_app_search.emit("search-changed")
        self.assertEqual(len(page.gpu_app_rows.get_children()), 1)

        # Clearing search restores all 2 apps.
        page.gpu_app_search.set_text("")
        page.gpu_app_search.emit("search-changed")
        self.assertEqual(len(page.gpu_app_rows.get_children()), 2)

    def test_combo_change_writes_override_and_reset_cleans_up(self):
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
        from unittest.mock import patch

        if not Gtk.init_check([])[0]:
            self.skipTest("No display available for GTK3 widget test")

        import panel_performance

        class FakePanel:
            panel_width = 1280
            last_feedback = None
            def work(self, fn, done=None, err=None, commit=False):
                try:
                    res = fn()
                except Exception as exc:
                    if err:
                        err(exc)
                    return
                if done:
                    done(res)
            def feedback(self, msg, error=False):
                self.last_feedback = (msg, error)
            def launch_external(self, cmd):
                pass
            def select_control_tab(self, key):
                pass
            def state_value(self, key, default=None):
                return default
            def register_live_control(self, *args, **kwargs):
                pass
            def apply_setting(self, *args, **kwargs):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            user_dir = root / "user_apps"
            sys_dir = root / "sys_apps"
            user_dir.mkdir()
            sys_dir.mkdir()
            manifest = root / "state/gpu_app_prefs.json"
            (sys_dir / "mpv.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=mpv\nExec=mpv --player-operation-mode=pseudo-gui -- %U\nIcon=mpv\n",
                encoding="utf-8",
            )
            fake_panel = FakePanel()
            with (
                patch.object(grb, "default_user_applications_dir", return_value=user_dir),
                patch.object(grb, "default_system_applications_dirs", return_value=[sys_dir]),
                patch.object(grb, "_prefs_manifest_path", return_value=manifest),
                patch.object(grb, "_refresh_desktop_database", lambda _d: None),
            ):
                page = panel_performance.PerformancePage(fake_panel)
                page.refresh_gpu_routing()
                rows = page.gpu_app_rows.get_children()
                self.assertEqual(len(rows), 1)
                combos = [w for w in rows[0].get_children() if isinstance(w, Gtk.ComboBoxText)]
                self.assertEqual(len(combos), 1)

                # Pick iGPU from the dropdown.
                combos[0].set_active_id("igpu")
                override = user_dir / "mpv.desktop"
                self.assertTrue(override.is_file())
                parsed_override = grb.parse_desktop_entry(override)
                self.assertIsNotNone(parsed_override)
                assert parsed_override is not None
                self.assertEqual(parsed_override["gpu_mode"], "igpu")
                self.assertEqual(parsed_override["orig_exec"], "mpv --player-operation-mode=pseudo-gui -- %U")
                self.assertTrue(page.gpu_reset_all_btn.get_sensitive())
                self.assertIsNotNone(fake_panel.last_feedback)
                self.assertFalse(fake_panel.last_feedback[1])

                # Click Reset all -> removes managed override cleanly.
                page.gpu_reset_all_btn.clicked()
                self.assertFalse(override.exists())
                self.assertFalse(page.gpu_reset_all_btn.get_sensitive())
                page.destroy()

    def test_waydroid_ui_explicit_buttons_stale_cleanup_and_tracked_refresh(self):
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
        from unittest.mock import patch

        if not Gtk.init_check([])[0]:
            self.skipTest("No display available for GTK3 widget test")

        import panel_performance

        class FakePanel:
            panel_width = 1280
            last_feedback = None
            launch_external_called = False
            def work(self, fn, done=None, err=None, commit=False):
                try:
                    res = fn()
                except Exception as exc:
                    if err:
                        err(exc)
                    return
                if done:
                    done(res)
            def feedback(self, msg, error=False):
                self.last_feedback = (msg, error)
            def launch_external(self, cmd):
                self.launch_external_called = True
            def select_control_tab(self, key):
                pass
            def state_value(self, key, default=None):
                return default
            def register_live_control(self, *args, **kwargs):
                pass
            def apply_setting(self, *args, **kwargs):
                pass

        dgpu = dict(WaydroidGpuHelperTests.GPUS[0], card="card0", driver="xe", device_id="e20b",
                    vulkan_id="8086:e20b", dri_prime_id="pci-0000_03_00_0", connected_outputs=["DP-6"], is_primary_display=True)
        igpu = dict(WaydroidGpuHelperTests.GPUS[1], card="card1", driver="i915", device_id="7d67",
                    vulkan_id="8086:7d67", dri_prime_id="pci-0000_00_02_0", connected_outputs=[], is_primary_display=False)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            user_dir = root / "user_apps"
            sys_dir = root / "sys_apps"
            user_dir.mkdir()
            sys_dir.mkdir()
            manifest = root / "state/gpu_app_prefs.json"

            (sys_dir / "Waydroid.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Waydroid\nExec=waydroid\nIcon=waydroid\nCategories=X-WayDroid-App;Utility;\n",
                encoding="utf-8",
            )
            # Pre-existing stale override on Waydroid.desktop
            (user_dir / "Waydroid.desktop").write_text(
                f"{grb.MANAGED_HEADER}\n"
                f"{grb.MANAGED_SOURCE_PREFIX}{sys_dir / 'Waydroid.desktop'}\n"
                "[Desktop Entry]\nType=Application\nName=Waydroid\n"
                "Exec=/home/user/.config/niri/scripts/gpu-run igpu -- waydroid\n"
                "Icon=waydroid\nCategories=X-WayDroid-App;Utility;\n"
                f"{grb.PREF_KEY}=igpu\n",
                encoding="utf-8",
            )
            (user_dir / "waydroid.com.example.app.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Example Android\n"
                "Exec=waydroid app launch com.example.app\nIcon=waydroid\nCategories=X-WayDroid-App;\n",
                encoding="utf-8",
            )
            (sys_dir / "firefox.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Firefox\nExec=firefox %u\nIcon=firefox\n",
                encoding="utf-8",
            )

            wd_state = {
                "installed": True,
                "drm_device": "/dev/dri/renderD129",
                "cfg_device": "/dev/dri/renderD129",
                "base_prop_device": "/dev/dri/renderD129",
                "prop_device": "/dev/dri/renderD129",
                "config_nodes_device": "/dev/dri/renderD129",
                "pin_slot": "0000:03:00.0",
                "config_mismatch": False,
                "gpu": dgpu,
                "has_pin_hook": True,
            }

            def _fake_summary():
                apps = grb.list_installed_apps(user_dir=user_dir, system_dirs=[sys_dir])
                return {
                    "gpus": [dgpu, igpu],
                    "has_multi_gpu": True,
                    "igpu": igpu,
                    "dgpu": dgpu,
                    "apps": apps,
                    "custom_count": sum(1 for a in apps if a["gpu_mode"] != "default"),
                    "stale_waydroid_overrides": [a["desktop_id"] for a in apps if a.get("is_waydroid") and a["gpu_mode"] != "default"],
                    "waydroid": dict(wd_state),
                    "gpu_run_path": "/home/user/.config/niri/scripts/gpu-run",
                }

            fake_panel = FakePanel()
            with (
                patch.object(grb, "default_user_applications_dir", return_value=user_dir),
                patch.object(grb, "default_system_applications_dirs", return_value=[sys_dir]),
                patch.object(grb, "_prefs_manifest_path", return_value=manifest),
                patch.object(grb, "_refresh_desktop_database", lambda _d: None),
                patch.object(grb, "read_routing_summary", side_effect=_fake_summary),
                patch.object(grb, "WAYDROID_WATCH_PATHS", (root / "wd.cfg",)),
            ):
                page = panel_performance.PerformancePage(fake_panel)
                page.refresh_gpu_routing()

                # Uncustomized waydroid.*.desktop sub-app is hidden from unfiltered view:
                # only Waydroid.desktop (stale) and Firefox are shown (2 rows).
                rows = page.gpu_app_rows.get_children()
                self.assertEqual(len(rows), 2)
                # Waydroid.desktop row is sorted first (stale) and MUST NOT contain a ComboBoxText!
                wd_row_combos = [w for w in rows[0].get_children() if isinstance(w, Gtk.ComboBoxText)]
                self.assertEqual(wd_row_combos, [])
                wd_row_buttons = [w for w in rows[0].get_children() if isinstance(w, Gtk.Button)]
                self.assertEqual(len(wd_row_buttons), 1)
                # Firefox row DOES have a ComboBoxText.
                ff_row_combos = [w for w in rows[1].get_children() if isinstance(w, Gtk.ComboBoxText)]
                self.assertEqual(len(ff_row_combos), 1)

                # Searching reveals waydroid.*.desktop sub-app, also without a ComboBoxText.
                page.gpu_app_search.set_text("example")
                page.gpu_app_search.emit("search-changed")
                sub_rows = page.gpu_app_rows.get_children()
                self.assertEqual(len(sub_rows), 1)
                self.assertEqual([w for w in sub_rows[0].get_children() if isinstance(w, Gtk.ComboBoxText)], [])

                # Clear search and click Clean override button -> unlinks stale Waydroid.desktop override!
                page.gpu_app_search.set_text("")
                page.gpu_app_search.emit("search-changed")
                rows = page.gpu_app_rows.get_children()
                clean_btn = next(w for w in rows[0].get_children() if isinstance(w, Gtk.Button))
                clean_btn.clicked()
                self.assertFalse((user_dir / "Waydroid.desktop").exists())

                # Explicit iGPU and dGPU buttons: dGPU active & synced -> dGPU disabled, iGPU enabled.
                self.assertIsNotNone(page._waydroid_igpu_btn)
                self.assertIsNotNone(page._waydroid_dgpu_btn)
                self.assertIsNotNone(page._waydroid_verify_btn)
                assert page._waydroid_igpu_btn is not None and page._waydroid_dgpu_btn is not None
                assert page._waydroid_verify_btn is not None
                self.assertTrue(page._waydroid_igpu_btn.get_sensitive())
                self.assertFalse(page._waydroid_dgpu_btn.get_sensitive())

                # Verify Waydroid card hint displays sudo waydroid shell commands and RC6 guidance.
                def _collect_labels(widget):
                    out = []
                    if isinstance(widget, Gtk.Label):
                        out.append(widget.get_text() or "")
                    if hasattr(widget, "get_children"):
                        for ch in widget.get_children():
                            out.extend(_collect_labels(ch))
                    return out

                wd_texts = "\n".join(_collect_labels(page.waydroid_gpu_box))
                self.assertIn(grb.WAYDROID_VERIFY_DEVICE_CMD, wd_texts)
                self.assertIn(grb.WAYDROID_VERIFY_RENDERER_CMD, wd_texts)
                self.assertIn("gt_act_freq_mhz", wd_texts)
                self.assertIn("RC6", wd_texts)
                self.assertNotIn("`waydroid shell", wd_texts)
                self.assertNotIn("「waydroid shell", wd_texts)

                copied_calls = []
                with patch.object(page, "_copy_text", side_effect=lambda txt, lbl: copied_calls.append((txt, lbl))):
                    page._waydroid_verify_btn.clicked()
                self.assertEqual(len(copied_calls), 1)
                self.assertEqual(copied_calls[0][0], grb.WAYDROID_VERIFY_COMMAND)

                # When config_mismatch=True, BOTH explicit GPU buttons are sensitive for re-sync!
                wd_state["config_mismatch"] = True
                page.refresh_gpu_routing()
                self.assertTrue(page._waydroid_igpu_btn.get_sensitive())
                self.assertTrue(page._waydroid_dgpu_btn.get_sensitive())

                # Clicking Switch to iGPU runs tracked Popen + wait (not fire-and-forget launch_external)
                # and refreshes live Waydroid state!
                launched_cmds = []

                class FakeProc:
                    def wait(self):
                        wd_state.update({
                            "drm_device": "/dev/dri/renderD128",
                            "cfg_device": "/dev/dri/renderD128",
                            "base_prop_device": "/dev/dri/renderD128",
                            "prop_device": "/dev/dri/renderD128",
                            "config_nodes_device": "/dev/dri/renderD128",
                            "pin_slot": "0000:00:02.0",
                            "config_mismatch": False,
                            "gpu": igpu,
                        })
                        return 0

                def _fake_popen(argv, **kwargs):
                    launched_cmds.append(argv)
                    return FakeProc()

                with patch.object(panel_performance.subprocess, "Popen", side_effect=_fake_popen):
                    page._waydroid_igpu_btn.clicked()

                self.assertFalse(fake_panel.launch_external_called)
                self.assertEqual(len(launched_cmds), 1)
                self.assertIn("--", launched_cmds[0])
                # After switch, UI refreshed live: iGPU now insensitive (active), dGPU sensitive!
                self.assertFalse(page._waydroid_igpu_btn.get_sensitive())
                self.assertTrue(page._waydroid_dgpu_btn.get_sensitive())
                self.assertIsNotNone(fake_panel.last_feedback)
                self.assertFalse(fake_panel.last_feedback[1])

                # Destroying page cleanly tears down Gio.FileMonitors.
                self.assertGreaterEqual(len(page._waydroid_monitors), 1)
                page.destroy()
                self.assertEqual(page._waydroid_monitors, [])


if __name__ == "__main__":
    unittest.main()
