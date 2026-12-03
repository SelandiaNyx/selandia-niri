#!/usr/bin/env python3
"""Real-time Dynamic Performance Mode Engine (Eco / Balanced / Performance / Gaming).

Orchestrates multiple live Arch Linux & Niri subsystems together:
1. CPU / Platform EPP via ``power-profiles-daemon`` (``powerprofilesctl``)
2. Niri live Variable Refresh Rate (``niri msg output <name> vrr on-demand|off``)
3. PipeWire dynamic audio buffer quantum (``pw-metadata -n settings``)
4. SwayNC automatic Do Not Disturb during Gaming mode (preserving prior DND)
5. Optional live wallpaper pause/resume during Gaming / Eco modes
6. Real-time Work <-> Gaming automatic detection with hysteresis (``DynamicModeController``)
   fed by Niri's focused window stream and ``gamemoded -s`` + ``~/.config/gamemode.ini``.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from i18n import tr

MODES = (
    {
        "id": "eco",
        "en": "Power Saver",
        "zh": "节能模式",
        "short_en": "Eco",
        "short_zh": "节能",
        "glyph": "󰌪",
        "icon": "power-profile-power-saver-symbolic",
        "ppd": "power-saver",
        "desc_en": "power-saver profile with reduced CPU frequency and lower fan speed",
        "desc_zh": "启用 power-saver 电源档位，降低处理器频率、功耗与风扇转速",
    },
    {
        "id": "balanced",
        "en": "Balanced",
        "zh": "平衡模式",
        "short_en": "Bal",
        "short_zh": "平衡",
        "glyph": "󰾅",
        "icon": "power-profile-balanced-symbolic",
        "ppd": "balanced",
        "desc_en": "balanced profile for general desktop, development, and media workloads",
        "desc_zh": "启用 balanced 电源档位，兼顾日常办公、开发与影音负载",
    },
    {
        "id": "performance",
        "en": "Performance",
        "zh": "高性能",
        "short_en": "Perf",
        "short_zh": "性能",
        "glyph": "󱐋",
        "icon": "power-profile-performance-symbolic",
        "ppd": "performance",
        "desc_en": "performance profile with unrestricted CPU boost clocks and 512-frame PipeWire buffer",
        "desc_zh": "启用 performance 电源档位，解除睿频限制并将 PipeWire 设为 512 帧缓冲",
    },
    {
        "id": "gaming",
        "en": "Gaming",
        "zh": "游戏模式",
        "short_en": "Game",
        "short_zh": "游戏",
        "glyph": "󰊗",
        "icon": "input-gaming-symbolic",
        "ppd": "performance",
        "desc_en": "Maximum-performance EPP + dynamic VRR + 256-frame low-latency audio + gaming DND",
        "desc_zh": "最高性能 EPP + 动态 VRR + 256 帧低延迟音频 + 游戏免打扰",
    },
)
MODE_IDS = tuple(m["id"] for m in MODES)
MODE_MAP = {m["id"]: m for m in MODES}
_PPD_TO_MODE = {"power-saver": "eco", "balanced": "balanced", "performance": "performance"}

DEFAULT_POLICY = {
    "mode": "balanced",
    "work_mode": "balanced",
    "auto_dynamic": True,
    "gaming_vrr": True,
    "gaming_low_latency_audio": True,
    "gaming_auto_dnd": True,
    "gaming_mute_wallpaper": True,
    "gaming_pause_wallpaper": False,
    "source": "manual",
    "reason": "",
    "manual_lock": False,
    "hw_applied": False,
    "auto_vrr_outputs": [],
    "auto_dnd_restorable": False,
    "auto_audio_quantum_override": "",
    "subsystems_applied": [],
}

# Known game clients, Proton/Wine/Gamescope wrappers & popular native/Wine titles.
_GAME_APP_TOKENS = (
    "steam_app_",
    "gamescope",
    "lutris",
    "wine",
    "proton",
    "retroarch",
    "rpcs3",
    "ryujinx",
    "yuzu",
    "suyu",
    "dolphin-emu",
    "pcsx2",
    "ppsspp",
    "cemu",
    "minecraft",
    "hmcl",
    "prismlauncher",
    "azurpromilia",
    "wuthering",
    "client-win64-shipping",
    "starrail",
    "genshin",
    "zenless",
    "eldenring",
    "cyberpunk",
    "cs2",
    "dota2",
    "factorio",
    "terraria",
    "stardew",
    "hollow_knight",
    "waydroid",
)

# Media players, browsers & productivity apps that should NEVER trigger Gaming mode
# even when fullscreen.
_NON_GAME_APP_TOKENS = (
    "firefox",
    "chromium",
    "google-chrome",
    "brave",
    "zen",
    "vivaldi",
    "mpv",
    "vlc",
    "celluloid",
    "totem",
    "alacritty",
    "kitty",
    "foot",
    "wezterm",
    "code",
    "codium",
    "antigravity",
    "jetbrains",
    "neovide",
    "obsidian",
    "libreoffice",
    "gimp",
    "blender",
    "kdenlive",
    "obs",
    "dolphin",
    "nautilus",
    "thunar",
    "selandia",
    "steam",  # Steam launcher UI itself (actual games have steam_app_<id>)
)


def state_path() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "selandia-niri/performance.json"


def audio_overamp_path() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "selandia-niri/audio_overamp.json"


def read_audio_overamp() -> dict:
    """Read persisted audio over-amplification state (100% / 1.0 vs 150% / 1.5)."""
    path = audio_overamp_path()
    enabled = False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            if "enabled" in data:
                enabled = bool(data["enabled"])
            elif isinstance(data.get("max_percent"), (int, float)):
                enabled = float(data["max_percent"]) > 100
    except (OSError, ValueError, TypeError):
        enabled = False
    return {
        "enabled": enabled,
        "max_percent": 150 if enabled else 100,
        "limit": 1.5 if enabled else 1.0,
    }


def write_audio_overamp(enabled: bool) -> dict:
    """Persist audio over-amplification cap atomically under XDG_STATE_HOME."""
    on = bool(enabled)
    payload = {
        "enabled": on,
        "max_percent": 150 if on else 100,
        "limit": 1.5 if on else 1.0,
    }
    path = audio_overamp_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".audio_overamp.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return payload


def audio_volume_max_percent() -> int:
    return int(read_audio_overamp()["max_percent"])


def audio_volume_limit() -> float:
    return float(read_audio_overamp()["limit"])


def _pipewire_conf_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "pipewire/pipewire.conf.d/90-selandia-audio.conf"


def _pipewire_baseline_quantum() -> str:
    """Read non-commented default.clock.quantum from 90-selandia-audio.conf, or '0' if absent."""
    conf = _pipewire_conf_path()
    if not conf.is_file():
        return "0"
    try:
        for raw in conf.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            m = re.search(r"\bdefault\.clock\.quantum\s*=\s*(\d+)\b", line)
            if m:
                val = int(m.group(1))
                if 16 <= val <= 8192:
                    return str(val)
    except OSError:
        pass
    return "0"


def active_pipewire_quantum_override() -> dict | None:
    """Return active temporary gaming/performance PipeWire quantum override metadata, or None."""
    saved = _load_saved()
    mode = saved.get("mode", "balanced")
    enabled = bool(saved.get("gaming_low_latency_audio", True))
    tracked = str(saved.get("auto_audio_quantum_override") or "").strip()
    if mode == "gaming" and enabled:
        return {"mode": "gaming", "quantum": tracked or "256"}
    if mode == "performance" and enabled:
        return {"mode": "performance", "quantum": tracked or "512"}
    if tracked in ("256", "512"):
        return {"mode": mode, "quantum": tracked}
    return None


def _load_saved() -> dict:
    merged = dict(DEFAULT_POLICY)
    path = state_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for key, default_val in DEFAULT_POLICY.items():
                if key in data:
                    merged[key] = data[key]
            if merged.get("mode") not in MODE_MAP:
                merged["mode"] = "balanced"
            if merged.get("work_mode") not in ("eco", "balanced", "performance"):
                merged["work_mode"] = "balanced"
            if not isinstance(merged.get("auto_vrr_outputs"), list):
                merged["auto_vrr_outputs"] = []
            if not isinstance(merged.get("subsystems_applied"), list):
                merged["subsystems_applied"] = []
            for str_key in ("source", "reason", "auto_audio_quantum_override"):
                if not isinstance(merged.get(str_key), str):
                    merged[str_key] = DEFAULT_POLICY[str_key]
    except (OSError, ValueError, TypeError):
        pass
    return merged


def _save_state(data: dict) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".performance.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _read_sysfs(path: str | Path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _probe_ppd() -> tuple[str | None, list[str]]:
    if not shutil.which("powerprofilesctl"):
        return None, []
    try:
        res = subprocess.run(["powerprofilesctl", "list"], capture_output=True, text=True, timeout=3)
        if res.returncode != 0:
            return None, []
        active_m = re.search(r"^\s*\*\s*(power-saver|balanced|performance):", res.stdout, re.MULTILINE)
        available = re.findall(r"^\s*\*?\s*(power-saver|balanced|performance):", res.stdout, re.MULTILINE)
        return (active_m.group(1) if active_m else None), available
    except (OSError, subprocess.SubprocessError):
        return None, []


def _probe_gamemode_dbus() -> bool | None:
    """Query GameMode ClientCount via session D-Bus without spawning a subprocess."""
    try:
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        has_owner = bus.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            GLib.Variant("(s)", ("com.feralinteractive.GameMode",)),
            GLib.VariantType("(b)"),
            Gio.DBusCallFlags.NONE,
            1000,
            None,
        ).unpack()[0]
        if not has_owner:
            return False
        res = bus.call_sync(
            "com.feralinteractive.GameMode",
            "/com/feralinteractive/GameMode",
            "org.freedesktop.DBus.Properties",
            "Get",
            GLib.Variant("(ss)", ("com.feralinteractive.GameMode", "ClientCount")),
            GLib.VariantType("(v)"),
            Gio.DBusCallFlags.NONE,
            1000,
            None,
        )
        return int(res.unpack()[0]) > 0
    except Exception:
        return None


def _probe_gamemode() -> tuple[bool, bool]:
    installed = bool(shutil.which("gamemoded"))
    if not installed:
        return False, False
    dbus_active = _probe_gamemode_dbus()
    if dbus_active is not None:
        return True, dbus_active
    try:
        res = subprocess.run(["gamemoded", "-s"], capture_output=True, text=True, timeout=2)
        active = res.returncode == 0 and "is active" in res.stdout.lower()
        return True, active
    except (OSError, subprocess.SubprocessError):
        return True, False


def _probe_cpu_telemetry() -> dict:
    model = ""
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("model name"):
                model = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    freqs: list[int] = []
    for freq_file in sorted(Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq/scaling_cur_freq")):
        raw = _read_sysfs(freq_file)
        if raw.isdigit():
            freqs.append(int(raw) // 1000)
    hwp = _read_sysfs("/sys/devices/system/cpu/intel_pstate/hwp_dynamic_boost")
    cpu_temp = None
    for hwmon in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
        name = _read_sysfs(hwmon / "name").lower()
        if name in ("coretemp", "k10temp", "zenpower"):
            raw = _read_sysfs(hwmon / "temp1_input")
            if raw.isdigit():
                cpu_temp = round(int(raw) / 1000.0, 1)
                break
    return {
        "cpu_model": model,
        "cpu_threads": os.cpu_count() or 0,
        "cpu_freq_mhz": max(freqs) if freqs else None,
        "cpu_avg_freq_mhz": round(sum(freqs) / len(freqs)) if freqs else None,
        "hwp_dynamic_boost": hwp == "1",
        "cpu_temp_c": cpu_temp,
    }


def _probe_gpu_telemetry() -> dict:
    """Probe primary discrete GPU (Intel Arc xe / i915 / amdgpu) sysfs telemetry."""
    best: dict = {
        "gpu_card": "",
        "gpu_driver": "",
        "gpu_freq_mhz": None,
        "gpu_max_freq_mhz": None,
        "gpu_power_profile": "",
        "gpu_temp_c": None,
        "gpu_power_cap_w": None,
    }
    drm = Path("/sys/class/drm")
    if not drm.is_dir():
        return best
    candidates = sorted(p for p in drm.glob("card[0-9]*") if "-" not in p.name)
    # Prefer discrete xe / amdgpu over integrated i915 when multiple cards exist.
    scored: list[tuple[int, Path, str]] = []
    for card in candidates:
        drv_link = card / "device/driver"
        drv = drv_link.resolve().name if drv_link.exists() else ""
        priority = 3 if drv in ("xe", "amdgpu", "nvidia") else (1 if drv == "i915" else 0)
        scored.append((priority, card, drv))
    scored.sort(key=lambda item: item[0], reverse=True)
    for _prio, card, drv in scored:
        dev = card / "device"
        if drv == "xe":
            act = _read_sysfs(dev / "tile0/gt0/freq0/act_freq")
            mx = _read_sysfs(dev / "tile0/gt0/freq0/max_freq")
            prof_raw = _read_sysfs(dev / "power_profile")
            m = re.search(r"\[([^\]]+)\]", prof_raw)
            prof = m.group(1) if m else prof_raw
            temp = None
            vram_temp = None
            pcap = None
            fan_rpm = None
            for hw in sorted((dev / "hwmon").glob("hwmon*")):
                for t_input in sorted(hw.glob("temp*_input")):
                    raw_t = _read_sysfs(t_input)
                    if not raw_t.isdigit():
                        continue
                    lbl = _read_sysfs(t_input.with_name(t_input.name.replace("_input", "_label"))).lower()
                    val_c = round(int(raw_t) / 1000.0, 1)
                    if lbl == "pkg" or temp is None:
                        temp = val_c
                    if lbl == "vram":
                        vram_temp = val_c
                pw = _read_sysfs(hw / "power1_cap")
                if pw.isdigit():
                    pcap = round(int(pw) / 1_000_000.0, 1)
                for f_in in sorted(hw.glob("fan*_input")):
                    raw_f = _read_sysfs(f_in)
                    if raw_f.isdigit():
                        fan_rpm = max(fan_rpm or 0, int(raw_f))
                break
            return {
                "gpu_card": card.name,
                "gpu_driver": drv,
                "gpu_freq_mhz": int(act) if act.isdigit() else None,
                "gpu_max_freq_mhz": int(mx) if mx.isdigit() else None,
                "gpu_power_profile": prof or "auto",
                "gpu_temp_c": temp,
                "gpu_vram_temp_c": vram_temp,
                "gpu_power_cap_w": pcap,
                "gpu_fan_rpm": fan_rpm,
            }
        if drv == "amdgpu":
            temp = None
            pcap = None
            for hw in sorted((dev / "hwmon").glob("hwmon*")):
                t = _read_sysfs(hw / "temp1_input")
                if t.isdigit():
                    temp = round(int(t) / 1000.0, 1)
                pw = _read_sysfs(hw / "power1_cap")
                if pw.isdigit():
                    pcap = round(int(pw) / 1_000_000.0, 1)
                break
            return {
                "gpu_card": card.name,
                "gpu_driver": drv,
                "gpu_freq_mhz": None,
                "gpu_max_freq_mhz": None,
                "gpu_power_profile": _read_sysfs(dev / "power_dpm_force_performance_level"),
                "gpu_temp_c": temp,
                "gpu_power_cap_w": pcap,
            }
    return best


def _parse_bracketed_token(raw: str) -> str:
    m = re.search(r"\[([^\]]+)\]", raw or "")
    return m.group(1).strip() if m else ""


def _probe_zram(
    *,
    swaps_path: str | Path = "/proc/swaps",
    comp_algo_path: str | Path = "/sys/block/zram0/comp_algorithm",
) -> tuple[bool, str]:
    """Verify /dev/zram0 is an active swap in /proc/swaps and read its active compression algorithm."""
    zram_active = False
    swaps_text = _read_sysfs(swaps_path)
    for idx, line in enumerate(swaps_text.splitlines()):
        if idx == 0 and line.lstrip().startswith("Filename"):
            continue
        parts = line.split()
        if parts and parts[0] == "/dev/zram0":
            zram_active = True
            break
    zram_algorithm = _parse_bracketed_token(_read_sysfs(comp_algo_path)) if zram_active else ""
    return zram_active, zram_algorithm


def _probe_kernel_tuning() -> dict:
    swappiness = _read_sysfs("/proc/sys/vm/swappiness")
    scx_state = _read_sysfs("/sys/kernel/sched_ext/state")
    scx_ops = _read_sysfs("/sys/kernel/sched_ext/root/ops")
    nvme_sched = ""
    for blk in sorted(Path("/sys/block").glob("nvme*n1/queue/scheduler")):
        raw = _read_sysfs(blk)
        m = re.search(r"\[([^\]]+)\]", raw)
        nvme_sched = m.group(1) if m else raw
        break
    zram_active, zram_algorithm = _probe_zram()
    earlyoom_active = False
    if shutil.which("systemctl"):
        try:
            r = subprocess.run(["systemctl", "is-active", "earlyoom.service"],
                               capture_output=True, text=True, timeout=2)
            earlyoom_active = r.stdout.strip() == "active"
        except (OSError, subprocess.SubprocessError):
            pass
    scx_sched = "disabled"
    if scx_state == "enabled" and scx_ops:
        try:
            import live_probe
            scx_sched = live_probe.parse_scx_ops(scx_ops, live_probe.installed_scx_names())
        except Exception:
            scx_sched = scx_ops.split("_", 1)[0]
    return {
        "swappiness": int(swappiness) if swappiness.isdigit() else None,
        "zram_active": zram_active,
        "zram_algorithm": zram_algorithm,
        "earlyoom_active": earlyoom_active,
        "nvme_scheduler": nvme_sched or "none",
        "scx_available": Path("/sys/kernel/sched_ext").is_dir(),
        "scx_state": scx_state or "unsupported",
        "scx_ops": scx_ops,
        "scx_scheduler": scx_sched,
    }


def _apply_niri_vrr(enable_gaming_vrr: bool, saved: dict) -> tuple[bool, list[str]]:
    """Toggle Niri live VRR on-demand only on outputs not already permanently VRR-enabled."""
    if not os.environ.get("NIRI_SOCKET") or not shutil.which("niri"):
        return False, list(saved.get("auto_vrr_outputs") or [])
    prev_outputs = list(saved.get("auto_vrr_outputs") or [])
    if enable_gaming_vrr:
        try:
            from niri_events import request as niri_request
            outputs = niri_request("Outputs", timeout=2)
        except Exception:
            return False, prev_outputs
        toggled: list[str] = list(prev_outputs)
        changed = False
        for name, info in (outputs or {}).items():
            if info.get("vrr_supported") and not info.get("vrr_enabled"):
                try:
                    res = subprocess.run(
                        ["niri", "msg", "output", name, "vrr", "--on-demand", "on"],
                        capture_output=True, text=True, timeout=3,
                    )
                    if res.returncode == 0:
                        if name not in toggled:
                            toggled.append(name)
                        changed = True
                except (OSError, subprocess.SubprocessError):
                    pass
        return changed, toggled
    if not prev_outputs:
        return False, []
    restored = False
    for name in prev_outputs:
        try:
            res = subprocess.run(
                ["niri", "msg", "output", name, "vrr", "off"],
                capture_output=True, text=True, timeout=3,
            )
            if res.returncode == 0:
                restored = True
        except (OSError, subprocess.SubprocessError):
            pass
    return restored, []


def _apply_pipewire_quantum(mode_id: str, *, enabled: bool | None = None) -> bool:
    """Dynamically adjust PipeWire clock.force-quantum without restarting audio streams.

    When low-latency overrides are enabled, applies 256 (gaming) or 512 (performance).
    When exiting or disabled, restores the user's configured baseline from
    ~/.config/pipewire/pipewire.conf.d/90-selandia-audio.conf (or '0' if absent).
    """
    if not shutil.which("pw-metadata"):
        return False
    allow_override = (
        bool(_load_saved().get("gaming_low_latency_audio", True))
        if enabled is None
        else bool(enabled)
    )
    if allow_override and mode_id == "gaming":
        target = "256"
    elif allow_override and mode_id == "performance":
        target = "512"
    else:
        target = _pipewire_baseline_quantum()
    try:
        res = subprocess.run(
            ["pw-metadata", "-n", "settings", "0", "clock.force-quantum", target],
            capture_output=True, text=True, timeout=3,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _apply_gaming_dnd(enter_gaming: bool, saved: dict) -> tuple[bool, bool]:
    """Enable SwayNC Do Not Disturb during gaming and cleanly restore prior state on exit."""
    if not shutil.which("swaync-client"):
        return False, bool(saved.get("auto_dnd_restorable", False))
    restorable = bool(saved.get("auto_dnd_restorable", False))
    if enter_gaming:
        if restorable:
            return True, True
        try:
            cur = subprocess.run(["swaync-client", "-D"], capture_output=True, text=True, timeout=2)
            was_dnd = cur.stdout.strip().lower() == "true"
            if was_dnd:
                return False, False
            res = subprocess.run(["swaync-client", "--skip-wait", "-dn"], capture_output=True, text=True, timeout=2)
            return (res.returncode == 0), (res.returncode == 0)
        except (OSError, subprocess.SubprocessError):
            return False, False
    if restorable:
        try:
            res = subprocess.run(["swaync-client", "--skip-wait", "-df"], capture_output=True, text=True, timeout=2)
            return (res.returncode == 0), False
        except (OSError, subprocess.SubprocessError):
            return False, False
    return False, False


def _apply_wallpaper_pause(pause: bool) -> bool:
    try:
        import wallpaper_remote
        res = wallpaper_remote.request("set_paused", paused=bool(pause))
        return res is not wallpaper_remote.NO_SERVICE
    except Exception:
        return False


def _apply_wallpaper_game_mute(muted: bool) -> bool:
    try:
        import wallpaper_remote
        res = wallpaper_remote.request("set_game_mute", muted=bool(muted))
        return res is not wallpaper_remote.NO_SERVICE
    except Exception:
        return False


def mode_meta(mode_id: str) -> dict:
    spec = MODE_MAP.get(mode_id, MODE_MAP["balanced"])
    return {
        "id": spec["id"],
        "label": tr(spec["en"], spec["zh"]),
        "short": tr(spec["short_en"], spec["short_zh"]),
        "glyph": spec["glyph"],
        "icon": spec["icon"],
        "description": tr(spec["desc_en"], spec["desc_zh"]),
    }


def read_state(*, detailed: bool = False) -> dict:
    """Read current performance mode + live hardware governor, Arc GPU & dynamic auto telemetry."""
    saved = _load_saved()
    ppd_active, ppd_available = _probe_ppd()
    gm_installed, gm_active = _probe_gamemode()
    governor = _read_sysfs("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")
    epp = _read_sysfs("/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference")
    acpi_profile = _read_sysfs("/sys/firmware/acpi/platform_profile")

    mode = saved.get("mode", "balanced")
    if ppd_active:
        mapped = _PPD_TO_MODE.get(ppd_active, "balanced")
        # Preserve explicit gaming selection when hardware is in performance mode.
        if not (mode == "gaming" and mapped == "performance"):
            mode = mapped

    meta = mode_meta(mode)
    backend_name = (
        "power-profiles-daemon" if ppd_available
        else ("acpi-platform" if acpi_profile else "frontend-profile")
    )
    payload = {
        "mode": mode,
        **meta,
        "backend": backend_name,
        "ppd_installed": bool(shutil.which("powerprofilesctl")),
        "ppd_available": ppd_available,
        "ppd_active": ppd_active or "",
        "governor": governor or "powersave",
        "epp": epp or "balance_performance",
        "acpi_profile": acpi_profile,
        "gamemode_installed": gm_installed,
        "gamemode_active": gm_active,
        "auto_dynamic": bool(saved.get("auto_dynamic", True)),
        "work_mode": saved.get("work_mode", "balanced"),
        "source": saved.get("source", "manual"),
        "reason": saved.get("reason", ""),
        "manual_lock": bool(saved.get("manual_lock", False)),
        "gaming_vrr": bool(saved.get("gaming_vrr", True)),
        "gaming_low_latency_audio": bool(saved.get("gaming_low_latency_audio", True)),
        "gaming_auto_dnd": bool(saved.get("gaming_auto_dnd", True)),
        "gaming_mute_wallpaper": bool(saved.get("gaming_mute_wallpaper", True)),
        "gaming_pause_wallpaper": bool(saved.get("gaming_pause_wallpaper", False)),
        "auto_audio_quantum_override": str(saved.get("auto_audio_quantum_override") or ""),
        "subsystems_applied": list(saved.get("subsystems_applied") or []),
    }
    if detailed:
        payload.update(_probe_cpu_telemetry())
        payload.update(_probe_gpu_telemetry())
        payload.update(_probe_kernel_tuning())
    return payload


def set_auto_policy(*, apply_subsystems: bool = True, **kwargs) -> dict:
    """Update persistent dynamic automation flags (auto_dynamic, work_mode, gaming_*)."""
    saved = _load_saved()
    prev_low_lat = bool(saved.get("gaming_low_latency_audio", True))
    prev_override = str(saved.get("auto_audio_quantum_override") or "")
    allowed = {
        "auto_dynamic": bool,
        "gaming_vrr": bool,
        "gaming_low_latency_audio": bool,
        "gaming_auto_dnd": bool,
        "gaming_mute_wallpaper": bool,
        "gaming_pause_wallpaper": bool,
    }
    for key, conv in allowed.items():
        if key in kwargs and kwargs[key] is not None:
            saved[key] = conv(kwargs[key])
    if "work_mode" in kwargs and kwargs["work_mode"] in ("eco", "balanced", "performance"):
        saved["work_mode"] = str(kwargs["work_mode"])

    new_low_lat = bool(saved.get("gaming_low_latency_audio", True))
    cur_mode = saved.get("mode", "balanced")
    dry = os.environ.get("SELANDIA_PERF_DRY_RUN") == "1" or not apply_subsystems
    if "gaming_low_latency_audio" in kwargs and kwargs["gaming_low_latency_audio"] is not None:
        if not new_low_lat:
            if not dry and (cur_mode in ("gaming", "performance") or prev_override):
                _apply_pipewire_quantum("balanced", enabled=False)
            saved["auto_audio_quantum_override"] = ""
            saved["subsystems_applied"] = [
                item for item in (saved.get("subsystems_applied") or [])
                if not str(item).startswith("pipewire:")
            ]
        elif new_low_lat and not prev_low_lat and cur_mode in ("gaming", "performance"):
            if not dry and _apply_pipewire_quantum(cur_mode, enabled=True):
                q_str = "256" if cur_mode == "gaming" else "512"
                saved["auto_audio_quantum_override"] = q_str
                subs = [
                    item for item in (saved.get("subsystems_applied") or [])
                    if not str(item).startswith("pipewire:")
                ]
                subs.append(f"pipewire:{q_str}")
                saved["subsystems_applied"] = subs

    _save_state(saved)
    return read_state()


def toggle_auto() -> dict:
    """Toggle real-time Work <-> Gaming automatic mode switching."""
    saved = _load_saved()
    saved["auto_dynamic"] = not bool(saved.get("auto_dynamic", True))
    if saved["auto_dynamic"]:
        saved["manual_lock"] = False
    _save_state(saved)
    return read_state()


def set_mode(mode_id: str, *, source: str = "manual", reason: str = "", apply_subsystems: bool = True) -> dict:
    """Switch active performance mode across CPU/PPD, live VRR, PipeWire & SwayNC."""
    if mode_id not in MODE_MAP:
        raise ValueError(tr("Unsupported performance mode", "不支持的性能模式"))
    saved = _load_saved()
    spec = MODE_MAP[mode_id]
    hw_applied = False
    note = ""
    applied: list[str] = []
    dry = os.environ.get("SELANDIA_PERF_DRY_RUN") == "1" or not apply_subsystems

    if not dry and shutil.which("powerprofilesctl"):
        target_ppd = spec["ppd"]
        try:
            res = subprocess.run(["powerprofilesctl", "set", target_ppd],
                                 capture_output=True, text=True, timeout=4)
            hw_applied = res.returncode == 0
            if hw_applied:
                applied.append(f"ppd:{target_ppd}")
            else:
                note = (res.stderr or res.stdout).strip()[:160]
        except (OSError, subprocess.SubprocessError) as err:
            note = str(err)

    prev_mode = saved.get("mode", "balanced")
    auto_vrr_outputs = list(saved.get("auto_vrr_outputs") or [])
    auto_dnd_restorable = bool(saved.get("auto_dnd_restorable", False))
    prev_audio_override = str(saved.get("auto_audio_quantum_override") or "")
    audio_override = prev_audio_override
    low_latency_enabled = bool(saved.get("gaming_low_latency_audio", True))
    had_audio_override = bool(prev_audio_override) or (
        low_latency_enabled and prev_mode in ("gaming", "performance")
    )

    if not dry:
        if mode_id == "gaming":
            if saved.get("gaming_vrr", True):
                vrr_ok, auto_vrr_outputs = _apply_niri_vrr(True, saved)
                if vrr_ok or auto_vrr_outputs:
                    applied.append("niri:vrr-on-demand")
            if low_latency_enabled:
                if _apply_pipewire_quantum("gaming", enabled=True):
                    applied.append("pipewire:256")
                    audio_override = "256"
            elif had_audio_override:
                if _apply_pipewire_quantum("balanced", enabled=False):
                    baseline = _pipewire_baseline_quantum()
                    applied.append(f"pipewire:{baseline}" if baseline != "0" else "pipewire:auto")
                audio_override = ""
            if saved.get("gaming_auto_dnd", True):
                dnd_ok, auto_dnd_restorable = _apply_gaming_dnd(True, saved)
                if dnd_ok:
                    applied.append("swaync:dnd-on")
            if saved.get("gaming_pause_wallpaper", False):
                if _apply_wallpaper_pause(True):
                    applied.append("wallpaper:paused")
        else:
            if auto_vrr_outputs:
                _vrr_ok, auto_vrr_outputs = _apply_niri_vrr(False, saved)
                applied.append("niri:vrr-restored")
            if mode_id == "performance":
                if low_latency_enabled:
                    if _apply_pipewire_quantum("performance", enabled=True):
                        applied.append("pipewire:512")
                        audio_override = "512"
                elif had_audio_override:
                    if _apply_pipewire_quantum("balanced", enabled=False):
                        baseline = _pipewire_baseline_quantum()
                        applied.append(f"pipewire:{baseline}" if baseline != "0" else "pipewire:auto")
                    audio_override = ""
            elif had_audio_override:
                if _apply_pipewire_quantum(mode_id, enabled=False):
                    baseline = _pipewire_baseline_quantum()
                    applied.append(f"pipewire:{baseline}" if baseline != "0" else "pipewire:auto")
                audio_override = ""
            if auto_dnd_restorable:
                _dnd_ok, auto_dnd_restorable = _apply_gaming_dnd(False, saved)
                applied.append("swaync:dnd-restored")
            if saved.get("gaming_pause_wallpaper", False):
                _apply_wallpaper_pause(mode_id == "eco")
    else:
        if mode_id not in ("gaming", "performance") or not low_latency_enabled:
            audio_override = ""

    saved["mode"] = mode_id
    saved["hw_applied"] = hw_applied
    saved["source"] = source
    saved["reason"] = reason or (tr("Manual switch", "手动切换") if source == "manual" else tr("Automatic workload switch", "自动负载切换"))
    saved["auto_vrr_outputs"] = auto_vrr_outputs
    saved["auto_dnd_restorable"] = auto_dnd_restorable
    saved["auto_audio_quantum_override"] = audio_override
    saved["subsystems_applied"] = applied
    if source == "manual":
        if mode_id in ("eco", "balanced", "performance"):
            saved["work_mode"] = mode_id
            saved["manual_lock"] = False
        else:
            saved["manual_lock"] = True
    _save_state(saved)
    state = read_state()
    state["hw_applied"] = hw_applied
    state["note"] = note
    return state


def restore_auto_mode(*, reason: str = "") -> dict:
    """Restore preferred non-gaming work mode when a game/GameMode session finishes."""
    saved = _load_saved()
    if not saved.get("auto_dynamic", True):
        return read_state()
    target = saved.get("work_mode", "balanced")
    if target not in ("eco", "balanced", "performance"):
        target = "balanced"
    saved["manual_lock"] = False
    _save_state(saved)
    return set_mode(target, source="auto", reason=reason or tr("Work mode restored", "已恢复常规工作档位"))


def cycle_mode(step: int = 1) -> dict:
    """Cycle forward (+1) or backward (-1) across the 4 performance modes."""
    cur = read_state()["mode"]
    idx = MODE_IDS.index(cur) if cur in MODE_IDS else 1
    nxt = MODE_IDS[(idx + step) % len(MODE_IDS)]
    return set_mode(nxt, source="manual")


def detect_workload(window: dict | None, *, gamemode_active: bool = False) -> tuple[str, str]:
    """Classify current desktop workload as ``('gaming', reason)`` or ``('work', reason)``."""
    if gamemode_active:
        return "gaming", tr("GameMode active", "检测到 GameMode 活跃")
    if not isinstance(window, dict):
        return "work", tr("Desktop / Work", "常规桌面")
    app_id = str(window.get("app_id") or "").strip().lower()
    title = str(window.get("title") or "").strip().lower()
    hay = f"{app_id} {title}"
    # Exact non-game filter first (unless steam_app_* explicitly matches).
    if app_id and not app_id.startswith("steam_app_"):
        for ng in _NON_GAME_APP_TOKENS:
            if app_id == ng or app_id.startswith(ng + ".") or app_id.endswith("." + ng):
                return "work", tr("Desktop / Work", "常规桌面")
    for token in _GAME_APP_TOKENS:
        if token in app_id or (len(token) >= 5 and token in hay):
            label = str(window.get("app_id") or window.get("title") or token)[:36]
            return "gaming", tr(f"Game window detected: {label}", f"检测到游戏窗口：{label}")
    return "work", tr("Desktop / Work", "常规桌面")


class DynamicModeController:
    """Stateful Work <-> Gaming real-time switcher with enter/exit hysteresis."""

    def __init__(self, *, enter_delay: float = 2.0, exit_delay: float = 4.0):
        self.enter_delay = float(enter_delay)
        self.exit_delay = float(exit_delay)
        self._pending_kind: str | None = None
        self._pending_since: float = 0.0
        self._active_auto_gaming: bool = False

    def observe(self, window: dict | None, *, gamemode_active: bool = False,
                now: float | None = None, apply_subsystems: bool = True) -> dict | None:
        ts = time.monotonic() if now is None else float(now)
        saved = _load_saved()
        if not saved.get("auto_dynamic", True):
            self._pending_kind = None
            return None

        kind, reason = detect_workload(window, gamemode_active=gamemode_active)
        cur_mode = saved.get("mode", "balanced")

        if kind == "gaming":
            if cur_mode == "gaming":
                self._pending_kind = None
                if saved.get("source") == "auto":
                    self._active_auto_gaming = True
                return None
            # Respect user's explicit non-gaming override while already inside a session.
            if saved.get("manual_lock"):
                return None
            if self._pending_kind != "gaming":
                self._pending_kind = "gaming"
                self._pending_since = ts
                return None
            if ts - self._pending_since >= self.enter_delay:
                self._pending_kind = None
                self._active_auto_gaming = True
                return set_mode("gaming", source="auto", reason=reason, apply_subsystems=apply_subsystems)
            return None

        # Workload is 'work'
        if not self._active_auto_gaming:
            self._pending_kind = None
            return None
        if cur_mode != "gaming":
            self._active_auto_gaming = False
            self._pending_kind = None
            return None
        if self._pending_kind != "work":
            self._pending_kind = "work"
            self._pending_since = ts
            return None
        if ts - self._pending_since >= self.exit_delay:
            self._pending_kind = None
            self._active_auto_gaming = False
            target = saved.get("work_mode", "balanced")
            if target not in ("eco", "balanced", "performance"):
                target = "balanced"
            return set_mode(target, source="auto", reason=tr("Returned to work mode", "退出游戏后自动恢复常规档位"),
                            apply_subsystems=apply_subsystems)
        return None


def is_foreground_game(window: dict | None) -> bool:
    """Return True strictly when the currently focused foreground window is a game."""
    return detect_workload(window, gamemode_active=False)[0] == "gaming"


class ForegroundGameMuteController:
    """Mute live wallpaper audio strictly while a game window is focused in the foreground.

    Mutes immediately (0s delay) upon focusing a foreground game and unmutes after a brief
    debounce (default 0.5s) upon focusing a non-game window, never pausing wallpaper playback.
    """

    def __init__(self, *, unmute_delay: float = 0.5):
        self.unmute_delay = float(unmute_delay)
        self._muted: bool | None = None
        self._unmute_since: float | None = None

    def observe(self, window: dict | None, *, now: float | None = None) -> bool | None:
        ts = time.monotonic() if now is None else float(now)
        saved = _load_saved()
        want_mute = bool(saved.get("gaming_mute_wallpaper", True)) and is_foreground_game(window)

        # First observation reconciles runtime state once (ensures clean unmute after restart).
        if self._muted is None:
            self._muted = want_mute
            self._unmute_since = None
            return want_mute

        if want_mute:
            self._unmute_since = None
            if not self._muted:
                self._muted = True
                return True
            return None

        if not self._muted:
            self._unmute_since = None
            return None

        if not saved.get("gaming_mute_wallpaper", True):
            self._muted = False
            self._unmute_since = None
            return False

        if self._unmute_since is None:
            self._unmute_since = ts
            if self.unmute_delay <= 0:
                self._muted = False
                self._unmute_since = None
                return False
            return None
        if ts - self._unmute_since >= self.unmute_delay:
            self._muted = False
            self._unmute_since = None
            return False
        return None


def bar_payload() -> dict:
    """Compact JSON fields consumed by Eww top bar and Dynamic Island."""
    st = read_state()
    auto_on = bool(st.get("auto_dynamic", True))
    tip_parts = [
        tr(f"Performance: {st['label']}", f"性能模式：{st['label']}"),
        tr("Auto-switch: ON", "自动切换：开启") if auto_on else tr("Auto-switch: Manual", "自动切换：手动锁定"),
        tr(f"EPP: {st['epp']}", f"能效偏好：{st['epp']}"),
    ]
    if st["gamemode_active"]:
        tip_parts.append(tr("GameMode active", "GameMode 运行中"))
    reason = st.get("reason")
    if isinstance(reason, str) and reason.strip():
        tip_parts.append(reason.strip())
    tip_parts.append(tr("Click Cycle · Scroll Switch · Right-click Performance · Middle-click Gaming",
                        "左键循环切换 · 滚轮切档 · 右键性能页 · 中键游戏页"))
    return {
        "perf_mode": st["mode"],
        "perf_icon": st["glyph"],
        "perf_label": st["short"],
        "perf_title": st["label"],
        "perf_desc": st["description"],
        "perf_auto": auto_on,
        "perf_auto_tag": "AUTO" if auto_on else "",
        "perf_tooltip": " · ".join(str(p) for p in tip_parts if p),
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args or args[0] == "status":
        print(json.dumps(read_state(detailed=True), ensure_ascii=False))
        return 0
    if args[0] == "cycle":
        step = -1 if len(args) > 1 and args[1] in ("prev", "down", "-1") else 1
        st = cycle_mode(step)
        print(json.dumps(st, ensure_ascii=False))
        return 0
    if args[0] == "set" and len(args) in (2, 3):
        source = args[2] if len(args) == 3 and args[2] in ("manual", "auto") else "manual"
        st = set_mode(args[1], source=source)
        print(json.dumps(st, ensure_ascii=False))
        return 0
    if args[0] == "restore-auto":
        st = restore_auto_mode()
        print(json.dumps(st, ensure_ascii=False))
        return 0
    if args[0] == "toggle-auto":
        st = toggle_auto()
        print(json.dumps(st, ensure_ascii=False))
        return 0
    print(
        "Usage: performance_backend.py {status|cycle [next|prev]|set <eco|balanced|performance|gaming> [manual|auto]|restore-auto|toggle-auto}",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
