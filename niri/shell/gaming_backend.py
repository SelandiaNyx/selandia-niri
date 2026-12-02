#!/usr/bin/env python3
"""User-space gaming configuration backend: MangoHud, Gamescope wrapper, Proton env, and Waydroid.

Strictly user-scoped (no sudo, no /etc mutations):
- MangoHud: writes ``~/.config/MangoHud/MangoHud.conf`` and ``MANGOHUD`` env (only when mangohud is installed).
- Gamescope & GameMode: writes ``~/.local/bin/selandia-game-run`` supporting Intel XeSS, AMD FSR,
  NVIDIA NIS, Integer, Linear, sharpness, HDR, and gamemoderun (only when respective packages exist).
- Proton / Wine flags: writes ``~/.config/environment.d/92-selandia-gaming.conf`` for Steam/Lutris/Wine.
- Waydroid: reads/writes ``persist.waydroid.multi_windows`` via ``waydroid prop`` when installed.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import software_deps

UPSCALER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("xess", "Intel XeSS"),
    ("fsr", "AMD FSR"),
    ("nis", "NVIDIA NIS"),
    ("integer", "Integer"),
    ("linear", "Linear"),
)


def _xdg_config() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))


def _xdg_data() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share")))


def _local_bin() -> Path:
    return _xdg_data().parent / "bin"


def lutris_system_yml_path() -> Path:
    return _xdg_data() / "lutris/system.yml"


def mangohud_conf_path() -> Path:
    return _xdg_config() / "MangoHud/MangoHud.conf"


def env_conf_path() -> Path:
    return _xdg_config() / "environment.d/92-selandia-gaming.conf"


def game_env_conf_path() -> Path:
    """Per-game runner flags (kept out of global environment.d to avoid polluting desktop Vulkan apps)."""
    return _xdg_config() / "selandia-niri/gaming-runner.env"


def game_runner_path() -> Path:
    return _local_bin() / "selandia-game-run"


def _atomic_write(path: Path, text: str, *, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            os.fchmod(fh.fileno(), mode)
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _has(pkg: str, binary: str = "", *, installed_pkgs: set[str] | None = None) -> bool:
    pkgs = software_deps.installed_pacman_packages() if installed_pkgs is None else installed_pkgs
    if pkg in pkgs:
        return True
    return bool(binary and shutil.which(binary))


def sync_mangohud_config(state: dict, *, installed_pkgs: set[str] | None = None) -> bool:
    """Write ``~/.config/MangoHud/MangoHud.conf`` ONLY when mangohud is installed."""
    if not _has("mangohud", "mangohud", installed_pkgs=installed_pkgs):
        return False
    preset = str(state.get("gaming.mangohud_preset", "compact"))
    position = str(state.get("gaming.mangohud_position", "top-left"))
    fps_limit = int(state.get("gaming.fps_limit", 0) or 0)
    vsync = str(state.get("gaming.vsync_mode", "adaptive"))

    lines = ["# Managed by Selandia Control Center (Gaming)"]
    if preset == "fps":
        lines.append("fps_only")
    elif preset == "full":
        lines.extend(["full", "gpu_stats", "gpu_temp", "cpu_stats", "cpu_temp", "vram", "ram", "frame_timing=1"])
    else:
        lines.extend(["horizontal", "horizontal_stretch=0", "fps", "frametime=1", "gpu_stats", "cpu_stats", "vram", "ram"])
    lines.extend(["background_alpha=0", "text_outline", f"position={position}"])
    if fps_limit > 0:
        lines.append(f"fps_limit={fps_limit}")
    vsync_map = {"off": "1", "adaptive": "2", "on": "3"}
    if vsync in vsync_map:
        lines.append(f"vsync={vsync_map[vsync]}")
    _atomic_write(mangohud_conf_path(), "\n".join(lines) + "\n")
    return True


def sync_gaming_environment(state: dict, *, installed_pkgs: set[str] | None = None) -> Path:
    """Write ``~/.config/environment.d/92-selandia-gaming.conf`` for safe session flags
    and ``~/.config/selandia-niri/gaming-runner.env`` for per-game Vulkan/MangoHud flags."""
    lines = ["# Managed by Selandia Control Center — session flags for installed gaming packages"]
    runner_lines = ["# Managed by Selandia Control Center — per-game wrapper flags (sourced by selandia-game-run)"]
    if _has("mangohud", "mangohud", installed_pkgs=installed_pkgs):
        runner_lines.append(f"MANGOHUD={'1' if state.get('gaming.mangohud_enabled') else '0'}")

    has_runner = any(
        _has(pkg, cmd, installed_pkgs=installed_pkgs)
        for pkg, cmd in (("steam", "steam"), ("lutris", "lutris"), ("wine", "wine"))
    )
    if has_runner:
        lines.append(f"PROTON_USE_NTSYNC={'1' if state.get('gaming.ntsync') else '0'}")
        lines.append(f"MESA_SHADER_CACHE_DISABLE={'0' if state.get('gaming.shader_precache') else '1'}")
        upscaler = str(state.get("gaming.gamescope_upscaler", "xess"))
        lines.append(f"SELANDIA_UPSCALER={upscaler}")
        # Keep PROTON_ENABLE_WAYLAND scoped to per-game wrappers instead of global session env.
        runner_lines.append(f"PROTON_ENABLE_WAYLAND={'1' if state.get('gaming.wayland_driver') else '0'}")
        runner_lines.append(f"DXVK_ASYNC={'1' if state.get('gaming.dxvk_async') else '0'}")
    # Persist Gamescope & FPS sub-options inside per-game runner env (never global systemd env)
    # so probe read-after-write remains authoritative even when Gamescope is off or upscaler is XeSS.
    runner_lines.append(f"SELANDIA_UPSCALER={str(state.get('gaming.gamescope_upscaler', 'xess'))}")
    runner_lines.append(f"SELANDIA_GAMESCOPE_SHARPNESS={max(0, min(20, int(state.get('gaming.gamescope_sharpness', 5) or 0)))}")
    runner_lines.append(f"SELANDIA_GAMESCOPE_HDR={'1' if state.get('gaming.gamescope_hdr') else '0'}")
    runner_lines.append(f"SELANDIA_FPS_LIMIT={max(0, int(state.get('gaming.fps_limit', 0) or 0))}")
    path = env_conf_path()
    _atomic_write(path, "\n".join(lines) + "\n")
    _atomic_write(game_env_conf_path(), "\n".join(runner_lines) + "\n")
    _sync_systemd_user_env([line for line in lines if "=" in line and not line.startswith("#")])
    _unset_systemd_user_env(["MANGOHUD", "DXVK_ASYNC", "PROTON_ENABLE_NVAPI", "PROTON_ENABLE_WAYLAND"])
    _sync_lutris_mangohud(state, installed_pkgs=installed_pkgs)
    return path


def _sync_systemd_user_env(assignments: list[str]) -> None:
    """Push active gaming flags to systemd --user so newly activated services see them live."""
    if not assignments or not shutil.which("systemctl"):
        return
    try:
        subprocess.run(
            ["systemctl", "--user", "set-environment", *assignments],
            capture_output=True, text=True, timeout=4, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _unset_systemd_user_env(names: list[str]) -> None:
    """Remove per-game-only or obsolete flags from systemd --user session environment."""
    if not names or not shutil.which("systemctl"):
        return
    try:
        subprocess.run(
            ["systemctl", "--user", "unset-environment", *names],
            capture_output=True, text=True, timeout=4, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _sync_lutris_mangohud(state: dict, *, installed_pkgs: set[str] | None = None) -> bool:
    """Sync MANGOHUD into Lutris global system.yml so Lutris games pick up live toggles."""
    if not _has("mangohud", "mangohud", installed_pkgs=installed_pkgs):
        return False
    sys_yml = lutris_system_yml_path()
    if not sys_yml.parent.is_dir():
        return False
    try:
        import yaml
    except ImportError:
        return False
    data: dict = {}
    if sys_yml.is_file():
        try:
            loaded = yaml.safe_load(sys_yml.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, yaml.YAMLError):
            return False
    sys_sec = data.get("system")
    if not isinstance(sys_sec, dict):
        sys_sec = {}
        data["system"] = sys_sec
    env_sec = sys_sec.get("env")
    if not isinstance(env_sec, dict):
        env_sec = {}
        sys_sec["env"] = env_sec
    if state.get("gaming.mangohud_enabled"):
        env_sec["MANGOHUD"] = "1"
    else:
        env_sec.pop("MANGOHUD", None)
        if not env_sec:
            sys_sec.pop("env", None)
    _atomic_write(sys_yml, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    return True


def sync_game_runner_script(state: dict, *, installed_pkgs: set[str] | None = None) -> Path:
    """Generate executable ``~/.local/bin/selandia-game-run`` wrapper for Steam / Lutris launch options."""
    has_gm = _has("gamemode", "gamemoderun", installed_pkgs=installed_pkgs)
    has_mh = _has("mangohud", "mangohud", installed_pkgs=installed_pkgs)
    has_gs = _has("gamescope", "gamescope", installed_pkgs=installed_pkgs)

    prefix: list[str] = []
    if has_gs and state.get("gaming.gamescope_enabled"):
        gs_args = ["gamescope"]
        upscaler = str(state.get("gaming.gamescope_upscaler", "xess"))
        # Gamescope native filter flags: fsr, nis, integer, linear;
        # Intel XeSS is an in-game Vulkan/XMX/DP4a upscaler paired with sharp/linear compositor scaling.
        gs_filter = {"fsr": "fsr", "nis": "nis", "integer": "integer", "linear": "linear", "xess": "linear"}.get(upscaler, "linear")
        gs_args.extend(["-F", gs_filter])
        sharp = int(state.get("gaming.gamescope_sharpness", 5) or 0)
        if gs_filter in ("fsr", "nis"):
            gs_args.extend(["--sharpness", str(max(0, min(20, sharp)))])
        if state.get("gaming.gamescope_hdr"):
            gs_args.append("--hdr-enabled")
        fps_limit = int(state.get("gaming.fps_limit", 0) or 0)
        if fps_limit > 0:
            gs_args.extend(["-r", str(fps_limit)])
        gs_args.append("--")
        prefix.extend(gs_args)

    if has_gm and state.get("gaming.gamemode_auto"):
        prefix.append("gamemoderun")
    if has_mh and state.get("gaming.mangohud_enabled"):
        prefix.append("mangohud")

    env_exports = []
    if state.get("gaming.wayland_driver"):
        env_exports.append("export PROTON_ENABLE_WAYLAND=1")
    if state.get("gaming.ntsync"):
        env_exports.append("export PROTON_USE_NTSYNC=1")
    if state.get("gaming.dxvk_async"):
        env_exports.append("export DXVK_ASYNC=1")
    if state.get("gaming.gamescope_upscaler") == "xess":
        env_exports.append("export SELANDIA_UPSCALER=xess")

    body = [
        "#!/usr/bin/env bash",
        "# Managed by Selandia Control Center — Steam launch option: selandia-game-run %command%",
        "set -euo pipefail",
        *env_exports,
        f'exec {" ".join(prefix)} "$@"' if prefix else 'exec "$@"',
    ]
    path = game_runner_path()
    _atomic_write(path, "\n".join(body) + "\n", mode=0o755)
    return path


def launch_command_preview(state: dict, *, installed_pkgs: set[str] | None = None) -> str:
    """Human-readable preview of the active wrapper command."""
    has_gm = _has("gamemode", "gamemoderun", installed_pkgs=installed_pkgs)
    has_mh = _has("mangohud", "mangohud", installed_pkgs=installed_pkgs)
    has_gs = _has("gamescope", "gamescope", installed_pkgs=installed_pkgs)
    parts: list[str] = []
    if state.get("gaming.wayland_driver"):
        parts.append("PROTON_ENABLE_WAYLAND=1")
    if state.get("gaming.ntsync"):
        parts.append("PROTON_USE_NTSYNC=1")
    if has_gs and state.get("gaming.gamescope_enabled"):
        up = str(state.get("gaming.gamescope_upscaler", "xess"))
        parts.append(f"gamescope[{up}] --")
    if has_gm and state.get("gaming.gamemode_auto"):
        parts.append("gamemoderun")
    if has_mh and state.get("gaming.mangohud_enabled"):
        parts.append("mangohud")
    parts.append("%command%")
    return " ".join(parts)


def apply_gaming_state(state: dict, *, installed_pkgs: set[str] | None = None) -> dict:
    """Apply all currently installed gaming backend configs atomically."""
    mh_ok = sync_mangohud_config(state, installed_pkgs=installed_pkgs)
    env_path = sync_gaming_environment(state, installed_pkgs=installed_pkgs)
    run_path = sync_game_runner_script(state, installed_pkgs=installed_pkgs)
    return {
        "mangohud_written": mh_ok,
        "env_path": str(env_path),
        "runner_path": str(run_path),
        "preview": launch_command_preview(state, installed_pkgs=installed_pkgs),
    }


def set_waydroid_multiwindow(enabled: bool) -> tuple[bool, str]:
    """Apply Waydroid multi-window property when waydroid is installed."""
    if not shutil.which("waydroid"):
        return False, "waydroid is not installed"
    val = "true" if enabled else "false"
    try:
        res = subprocess.run(
            ["waydroid", "prop", "set", "persist.waydroid.multi_windows", val],
            capture_output=True, text=True, timeout=6,
        )
        if res.returncode == 0:
            return True, f"persist.waydroid.multi_windows={val}"
        return False, (res.stderr or res.stdout).strip()[:160] or "waydroid prop failed"
    except (OSError, subprocess.SubprocessError) as err:
        return False, str(err)


def set_waydroid_clipboard(enabled: bool) -> tuple[bool, str]:
    """Verify real Waydroid host clipboard stack (python-pyclip + wl-clipboard)."""
    import importlib.util
    from i18n import tr
    if not shutil.which("waydroid"):
        return False, tr("waydroid is not installed", "未安装 Waydroid")
    has_pyclip = importlib.util.find_spec("pyclip") is not None
    has_wl = bool(shutil.which("wl-copy") and shutil.which("wl-paste"))
    if enabled:
        if not has_pyclip or not has_wl:
            missing = [pkg for pkg, ok in (("python-pyclip", has_pyclip), ("wl-clipboard", has_wl)) if not ok]
            return False, f"Missing {', '.join(missing)} (sudo pacman -S --needed {' '.join(missing)})"
        return True, tr(
            "pyclip + wl-clipboard ready (active automatically in Waydroid session)",
            "pyclip + wl-clipboard 已就绪（Waydroid 会话已自动启用剪贴板同步）",
        )
    if has_pyclip and has_wl:
        return False, tr(
            "Waydroid clipboard sync is automatic while python-pyclip is installed (remove python-pyclip to disable)",
            "已安装 python-pyclip 时 Waydroid 自动同步剪贴板（如需关闭请卸载 python-pyclip）",
        )
    return True, tr("Waydroid clipboard sync inactive (python-pyclip not installed)", "Waydroid 剪贴板同步未启用（未安装 python-pyclip）")


def read_waydroid_multiwindow() -> bool:
    if not shutil.which("waydroid"):
        return False
    try:
        res = subprocess.run(
            ["waydroid", "prop", "get", "persist.waydroid.multi_windows"],
            capture_output=True, text=True, timeout=4,
        )
        return res.returncode == 0 and res.stdout.strip().lower() == "true"
    except (OSError, subprocess.SubprocessError):
        return False


def _parse_kv_file(path: Path) -> tuple[dict[str, str], dict[str, int]]:
    vals: dict[str, str] = {}
    lines_map: dict[str, int] = {}
    if not path.is_file():
        return vals, lines_map
    try:
        for lineno, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
            s = raw.strip()
            if not s or s.startswith("#"):
                continue
            if "=" in s:
                k, v = s.split("=", 1)
                vals[k.strip()] = v.strip()
                lines_map[k.strip()] = lineno
            else:
                vals[s] = "1"
                lines_map[s] = lineno
    except OSError:
        pass
    return vals, lines_map


def read_applied_state() -> dict[str, dict]:
    """Read real on-disk gaming files written by ``apply_gaming_state`` & ``gamemode.ini``."""
    import re
    import config_structured

    out: dict[str, dict] = {}
    gm_path = _xdg_config() / "gamemode.ini"
    mh_path = mangohud_conf_path()
    env_path = env_conf_path()
    runner_env_path = game_env_conf_path()
    script_path = game_runner_path()

    # 1. GameMode wrapper status (~/.local/bin/selandia-game-run)
    # Matches sync_game_runner_script(), which adds/removes `gamemoderun` on toggle.
    script_exists = script_path.is_file()
    exec_line = ""
    exec_lineno = None
    if script_exists:
        for i, ln in enumerate(script_path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
            if ln.strip().startswith("exec "):
                exec_line = ln.strip()
                exec_lineno = i
                break
    gm_in_runner = bool(re.search(r"\bgamemoderun\b", exec_line))
    gm_detail = ""
    if gm_path.is_file():
        gm_parsed = config_structured.gamemode_parse(gm_path.read_text(encoding="utf-8", errors="replace"))
        gm_detail = gm_parsed.get("custom_start", "")
    out["gaming.gamemode_auto"] = {
        "value": gm_in_runner,
        "disk": gm_in_runner if script_exists else None,
        "sync": "live" if script_exists else "absent",
        "source": "selandia-game-run",
        "config_id": "desk.gamemode" if gm_path.is_file() else None,
        "path": str(script_path),
        "line": exec_lineno,
        "detail": gm_detail,
    }

    # 2. MangoHud.conf
    mh_vals, mh_lines = _parse_kv_file(mh_path)
    mh_exists = mh_path.is_file()
    if mh_exists:
        if "fps_only" in mh_vals:
            preset, p_line = "fps", mh_lines.get("fps_only")
        elif "full" in mh_vals:
            preset, p_line = "full", mh_lines.get("full")
        else:
            preset, p_line = "compact", mh_lines.get("horizontal", 1)
        pos = mh_vals.get("position", "top-left")
        fps_raw = mh_vals.get("fps_limit", "0")
        fps_val = int(fps_raw) if fps_raw.isdigit() else 0
        vsync_inv = {"1": "off", "2": "adaptive", "3": "on"}
        vsync = vsync_inv.get(mh_vals.get("vsync", "2"), "adaptive")
        out["gaming.mangohud_preset"] = {
            "value": preset, "disk": preset, "sync": "live",
            "source": "MangoHud.conf", "config_id": None, "path": str(mh_path), "line": p_line,
        }
        out["gaming.mangohud_position"] = {
            "value": pos, "disk": pos, "sync": "live",
            "source": "MangoHud.conf", "config_id": None, "path": str(mh_path), "line": mh_lines.get("position"),
        }
        out["gaming.fps_limit"] = {
            "value": fps_val, "disk": fps_val, "sync": "live",
            "source": "MangoHud.conf", "config_id": None, "path": str(mh_path), "line": mh_lines.get("fps_limit"),
        }
        out["gaming.vsync_mode"] = {
            "value": vsync, "disk": vsync, "sync": "live",
            "source": "MangoHud.conf", "config_id": None, "path": str(mh_path), "line": mh_lines.get("vsync"),
        }
    else:
        for k, dflt in (
            ("gaming.mangohud_preset", "compact"),
            ("gaming.mangohud_position", "top-left"),
            ("gaming.fps_limit", 0),
            ("gaming.vsync_mode", "adaptive"),
        ):
            out[k] = {
                "value": dflt, "disk": None, "sync": "absent",
                "source": "MangoHud.conf", "config_id": None, "path": str(mh_path), "line": None,
            }

    # 3. Per-game runner env (~/.config/selandia-niri/gaming-runner.env)
    renv_vals, renv_lines = _parse_kv_file(runner_env_path)
    renv_exists = runner_env_path.is_file()
    out["gaming.mangohud_enabled"] = {
        "value": renv_vals.get("MANGOHUD") == "1",
        "disk": renv_vals.get("MANGOHUD") == "1" if renv_exists else None,
        "sync": "live" if renv_exists and "MANGOHUD" in renv_vals else "absent",
        "source": "gaming-runner.env",
        "config_id": None,
        "path": str(runner_env_path),
        "line": renv_lines.get("MANGOHUD"),
    }
    out["gaming.dxvk_async"] = {
        "value": renv_vals.get("DXVK_ASYNC") == "1",
        "disk": renv_vals.get("DXVK_ASYNC") == "1" if renv_exists else None,
        "sync": "live" if renv_exists and "DXVK_ASYNC" in renv_vals else "absent",
        "source": "gaming-runner.env",
        "config_id": None,
        "path": str(runner_env_path),
        "line": renv_lines.get("DXVK_ASYNC"),
    }

    out["gaming.wayland_driver"] = {
        "value": renv_vals.get("PROTON_ENABLE_WAYLAND") == "1",
        "disk": renv_vals.get("PROTON_ENABLE_WAYLAND") == "1" if renv_exists else None,
        "sync": "live" if renv_exists and "PROTON_ENABLE_WAYLAND" in renv_vals else "absent",
        "source": "gaming-runner.env",
        "config_id": None,
        "path": str(runner_env_path),
        "line": renv_lines.get("PROTON_ENABLE_WAYLAND"),
    }

    # 4. Session gaming env (~/.config/environment.d/92-selandia-gaming.conf)
    env_vals, env_lines = _parse_kv_file(env_path)
    env_exists = env_path.is_file()
    out["gaming.ntsync"] = {
        "value": env_vals.get("PROTON_USE_NTSYNC") == "1",
        "disk": env_vals.get("PROTON_USE_NTSYNC") == "1" if env_exists else None,
        "sync": "live" if env_exists and "PROTON_USE_NTSYNC" in env_vals else "absent",
        "source": "92-selandia-gaming.conf",
        "config_id": None,
        "path": str(env_path),
        "line": env_lines.get("PROTON_USE_NTSYNC"),
    }
    out["gaming.shader_precache"] = {
        "value": env_vals.get("MESA_SHADER_CACHE_DISABLE") == "0",
        "disk": env_vals.get("MESA_SHADER_CACHE_DISABLE") == "0" if env_exists else None,
        "sync": "live" if env_exists and "MESA_SHADER_CACHE_DISABLE" in env_vals else "absent",
        "source": "92-selandia-gaming.conf",
        "config_id": None,
        "path": str(env_path),
        "line": env_lines.get("MESA_SHADER_CACHE_DISABLE"),
    }

    # 5. Wrapper script (~/.local/bin/selandia-game-run) + per-game runner env fallbacks
    gs_enabled = "gamescope " in exec_line
    up_val = env_vals.get("SELANDIA_UPSCALER") or renv_vals.get("SELANDIA_UPSCALER")
    m_filter = re.search(r"-F\s+(\S+)", exec_line)
    if m_filter and up_val != "xess":
        up_val = m_filter.group(1)
    if not up_val:
        up_val = "xess"

    m_sharp = re.search(r"--sharpness\s+(\d+)", exec_line)
    if m_sharp:
        sharp_val = int(m_sharp.group(1))
        sharp_src, sharp_path, sharp_line = "selandia-game-run", str(script_path), exec_lineno
        sharp_sync = "live"
    elif "SELANDIA_GAMESCOPE_SHARPNESS" in renv_vals and renv_vals["SELANDIA_GAMESCOPE_SHARPNESS"].isdigit():
        sharp_val = int(renv_vals["SELANDIA_GAMESCOPE_SHARPNESS"])
        sharp_src, sharp_path, sharp_line = "gaming-runner.env", str(runner_env_path), renv_lines.get("SELANDIA_GAMESCOPE_SHARPNESS")
        sharp_sync = "live"
    else:
        sharp_val = 5
        sharp_src, sharp_path, sharp_line = "selandia-game-run", str(script_path), exec_lineno
        sharp_sync = "live" if script_exists else "absent"

    if gs_enabled:
        hdr_val = "--hdr-enabled" in exec_line
        hdr_src, hdr_path, hdr_line = "selandia-game-run", str(script_path), exec_lineno
        hdr_sync = "live"
    elif "SELANDIA_GAMESCOPE_HDR" in renv_vals:
        hdr_val = renv_vals["SELANDIA_GAMESCOPE_HDR"] == "1"
        hdr_src, hdr_path, hdr_line = "gaming-runner.env", str(runner_env_path), renv_lines.get("SELANDIA_GAMESCOPE_HDR")
        hdr_sync = "live"
    else:
        hdr_val = False
        hdr_src, hdr_path, hdr_line = "selandia-game-run", str(script_path), exec_lineno
        hdr_sync = "live" if script_exists else "absent"

    m_fps = re.search(r"\s-r\s+(\d+)", exec_line)
    if out["gaming.fps_limit"]["sync"] == "absent":
        if m_fps:
            out["gaming.fps_limit"] = {
                "value": int(m_fps.group(1)), "disk": int(m_fps.group(1)), "sync": "live",
                "source": "selandia-game-run", "config_id": None, "path": str(script_path), "line": exec_lineno,
            }
        elif "SELANDIA_FPS_LIMIT" in renv_vals and renv_vals["SELANDIA_FPS_LIMIT"].isdigit():
            fps_v = int(renv_vals["SELANDIA_FPS_LIMIT"])
            out["gaming.fps_limit"] = {
                "value": fps_v, "disk": fps_v, "sync": "live",
                "source": "gaming-runner.env", "config_id": None,
                "path": str(runner_env_path), "line": renv_lines.get("SELANDIA_FPS_LIMIT"),
            }

    out["gaming.gamescope_enabled"] = {
        "value": gs_enabled,
        "disk": gs_enabled if script_exists else None,
        "sync": "live" if script_exists else "absent",
        "source": "selandia-game-run",
        "config_id": None,
        "path": str(script_path),
        "line": exec_lineno,
    }
    has_up = ("SELANDIA_UPSCALER" in env_vals) or ("SELANDIA_UPSCALER" in renv_vals) or script_exists
    up_src = (
        "92-selandia-gaming.conf" if "SELANDIA_UPSCALER" in env_vals
        else "gaming-runner.env" if "SELANDIA_UPSCALER" in renv_vals
        else "selandia-game-run"
    )
    up_path = (
        env_path if "SELANDIA_UPSCALER" in env_vals
        else runner_env_path if "SELANDIA_UPSCALER" in renv_vals
        else script_path
    )
    up_line = (
        env_lines.get("SELANDIA_UPSCALER") if "SELANDIA_UPSCALER" in env_vals
        else renv_lines.get("SELANDIA_UPSCALER") if "SELANDIA_UPSCALER" in renv_vals
        else exec_lineno
    )
    out["gaming.gamescope_upscaler"] = {
        "value": up_val,
        "disk": up_val if has_up else None,
        "sync": "live" if has_up else "absent",
        "source": up_src,
        "config_id": None,
        "path": str(up_path),
        "line": up_line,
    }
    out["gaming.gamescope_sharpness"] = {
        "value": sharp_val,
        "disk": sharp_val if sharp_sync == "live" else None,
        "sync": sharp_sync,
        "source": sharp_src,
        "config_id": None,
        "path": sharp_path,
        "line": sharp_line,
    }
    out["gaming.gamescope_hdr"] = {
        "value": hdr_val,
        "disk": hdr_val if hdr_sync == "live" else None,
        "sync": hdr_sync,
        "source": hdr_src,
        "config_id": None,
        "path": hdr_path,
        "line": hdr_line,
    }
    return out
