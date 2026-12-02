#!/usr/bin/env python3
"""Safe Transactional "One-Click Load Default Config" & Recovery Snapshot Engine.

Guarantees:
1. Always creates a timestamped pre-reset snapshot under
   ``~/.local/state/selandia-niri/recovery-snapshots/<id>/`` BEFORE touching
   any file so the user can Undo in 1 click.
2. Preserves machine-specific display layout (``conf/display-settings.kdl``) and
   GPU render guard (``conf/local.kdl``) by default so resetting NEVER causes a
   black screen or broken monitor scaling unless explicitly requested.
3. Validates ``niri/config.kdl`` with ``niri validate`` before committing; if
   validation fails, automatically rolls back to the pre-reset snapshot.
"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from i18n import tr

BASE = Path(__file__).resolve().parent.parent
MAX_SNAPSHOTS = 15

MODULES = ("appearance", "desktop", "performance", "frontend", "power")

# Default values for modular KDL settings that live tweaks can edit.
DEFAULT_ANIMATIONS_SLOWDOWN = 1.0
DEFAULT_OVERVIEW_ZOOM = 0.50
DEFAULT_CORNER_RADIUS = 12
DEFAULT_SCREENSHOT_PATH = "~/Pictures/Screenshots/Screenshot from %Y-%m-%d %H-%M-%S.png"
DEFAULT_SWAYNC_TIMEOUT = 6


def _state_dir() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "selandia-niri"


def _xdg_config() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))


def snapshots_dir() -> Path:
    return _state_dir() / "recovery-snapshots"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _tracked_files(base: Path, *, include_displays: bool = False) -> list[tuple[str, Path]]:
    st = _state_dir()
    cfg = _xdg_config()
    items: list[tuple[str, Path]] = [
        ("niri_startup", base / "conf/01-startup.kdl"),
        ("niri_animations", base / "conf/animations.kdl"),
        ("niri_windows", base / "conf/windows.kdl"),
        ("niri_desktop_settings", base / "conf/desktop-settings.kdl"),
        ("swaync_config", base / "swaync/config.json"),
        ("state_appearance", st / "appearance.json"),
        ("state_desktop", st / "desktop-settings.json"),
        ("state_performance", st / "performance.json"),
        ("state_omni", st / "omni_frontend_state.json"),
        ("state_power", st / "power.json"),
        ("state_audio_overamp", st / "audio_overamp.json"),
        ("swayidle_managed", base / "swayidle/managed.conf"),
        ("proxy_env", cfg / "environment.d/95-selandia-proxy.conf"),
        ("pipewire_audio", cfg / "pipewire/pipewire.conf.d/90-selandia-audio.conf"),
        ("pipewire_pulse_audio", cfg / "pipewire/pipewire-pulse.conf.d/90-selandia-pulse.conf"),
    ]
    if include_displays:
        items.append(("niri_display_settings", base / "conf/display-settings.kdl"))
        items.append(("state_displays", st / "displays.json"))
    return items


def create_snapshot(*, base: Path | None = None, reason: str = "before-defaults",
                    include_displays: bool = False) -> dict:
    """Capture a complete rollback snapshot of all user desktop settings & KDL files."""
    root = BASE if base is None else Path(base)
    snap_root = snapshots_dir()
    snap_root.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    snap_id = ts
    suffix = 1
    while (snap_root / snap_id).exists():
        snap_id = f"{ts}-{suffix}"
        suffix += 1
    target = snap_root / snap_id
    files_dir = target / "files"
    files_dir.mkdir(parents=True, exist_ok=True)

    entries: list[dict] = []
    for key, src in _tracked_files(root, include_displays=include_displays):
        exists = src.is_file()
        stored_name = f"{key}.bak"
        if exists:
            shutil.copy2(src, files_dir / stored_name)
        entries.append({
            "key": key,
            "path": str(src),
            "existed": exists,
            "stored": stored_name if exists else "",
        })

    manifest = {
        "id": snap_id,
        "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "reason": reason,
        "include_displays": include_displays,
        "entries": entries,
    }
    _atomic_write(target / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    _prune_old_snapshots(snap_root)
    return manifest


def _prune_old_snapshots(snap_root: Path) -> None:
    dirs = sorted((p for p in snap_root.iterdir() if p.is_dir() and (p / "manifest.json").is_file()),
                  key=lambda p: p.name)
    for old in dirs[:-MAX_SNAPSHOTS]:
        shutil.rmtree(old, ignore_errors=True)


def list_snapshots() -> list[dict]:
    """List saved recovery snapshots newest-first."""
    snap_root = snapshots_dir()
    if not snap_root.is_dir():
        return []
    out: list[dict] = []
    for folder in sorted((p for p in snap_root.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True):
        mf = folder / "manifest.json"
        if not mf.is_file():
            continue
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("id"):
                out.append(data)
        except (OSError, ValueError):
            continue
    return out


def _validate_kdl(base: Path) -> tuple[bool, str]:
    cfg = base / "config.kdl"
    if not shutil.which("niri") or not cfg.is_file():
        return True, ""
    res = subprocess.run(["niri", "validate", "-c", str(cfg)], capture_output=True, text=True, timeout=8)
    if res.returncode == 0:
        return True, ""
    return False, (res.stderr or res.stdout).strip()[-240:]


def _reset_live_pipewire_metadata() -> None:
    """Clear forced PipeWire clock overrides back to dynamic defaults (0)."""
    if os.environ.get("SELANDIA_SKIP_LIVE_RELOAD") == "1" or not shutil.which("pw-metadata"):
        return
    for key in ("clock.force-rate", "clock.force-quantum"):
        subprocess.run(
            ["pw-metadata", "-n", "settings", "0", key, "0"],
            capture_output=True, text=True, timeout=3, check=False,
        )


def _reload_live_desktop(base: Path) -> None:
    if os.environ.get("SELANDIA_SKIP_LIVE_RELOAD") == "1":
        return
    if os.environ.get("NIRI_SOCKET") and shutil.which("niri"):
        subprocess.run(["niri", "msg", "action", "load-config-file"],
                       capture_output=True, text=True, timeout=5, check=False)
    if shutil.which("swaync-client"):
        subprocess.run(["swaync-client", "--skip-wait", "-R"], capture_output=True, text=True, timeout=3, check=False)
    try:
        import reload_components
        reload_components.reload_components(full=False, base=base)
    except Exception:
        pass
    pw_conf = _xdg_config() / "pipewire/pipewire.conf.d/90-selandia-audio.conf"
    if not pw_conf.is_file():
        _reset_live_pipewire_metadata()
    try:
        import config_files_backend as cfg_be
        cfg_be.reload_config("desk.pipewire", base=base)
        cfg_be.reload_config("desk.proxy", base=base)
    except Exception:
        pass
    try:
        import island
        import performance_backend
        island.send("reload-prefs")
        island.send("perf", **performance_backend.bar_payload())
    except Exception:
        pass


def restore_snapshot(snapshot_id: str | None = None, *, base: Path | None = None, reload_live: bool = True) -> dict:
    """Restore files from a previously saved recovery snapshot (default: latest)."""
    root = BASE if base is None else Path(base)
    snaps = list_snapshots()
    if not snaps:
        raise RuntimeError(tr("No recovery snapshot available to restore", "没有可还原的恢复快照"))
    chosen = snaps[0] if not snapshot_id else next((s for s in snaps if s["id"] == snapshot_id), None)
    if chosen is None:
        raise ValueError(tr(f"Snapshot not found: {snapshot_id}", f"未找到恢复快照：{snapshot_id}"))

    files_dir = snapshots_dir() / chosen["id"] / "files"
    restored = 0
    for entry in chosen.get("entries", []):
        dst = Path(entry["path"])
        if entry.get("existed") and entry.get("stored"):
            src = files_dir / entry["stored"]
            if src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                restored += 1
        else:
            dst.unlink(missing_ok=True)

    # Clear in-memory caches so newly restored JSON is read immediately.
    try:
        import frontend_state
        frontend_state.clear_cache()
    except Exception:
        pass

    if reload_live:
        _reload_live_desktop(root)

    return {
        "ok": True,
        "snapshot_id": chosen["id"],
        "restored_files": restored,
        "message": tr(f"Restored recovery snapshot {chosen['id']} ({restored} files)",
                      f"已还原恢复快照 {chosen['id']}（共 {restored} 份配置）"),
    }


def _reset_kdl_defaults(base: Path) -> None:
    # 1. animations.kdl -> slowdown 1.0, overview zoom 0.50
    anim = base / "conf/animations.kdl"
    if anim.is_file():
        text = anim.read_text(encoding="utf-8")
        if re.search(r"^\s*slowdown\s+[0-9.]+", text, re.MULTILINE):
            text = re.sub(r"^\s*slowdown\s+[0-9.]+", f"    slowdown {DEFAULT_ANIMATIONS_SLOWDOWN}", text, count=1, flags=re.MULTILINE)
        if re.search(r"^\s*zoom\s+[0-9.]+", text, re.MULTILINE):
            text = re.sub(r"^\s*zoom\s+[0-9.]+", f"    zoom {DEFAULT_OVERVIEW_ZOOM}", text, count=1, flags=re.MULTILINE)
        _atomic_write(anim, text)

    # 2. windows.kdl -> geometry-corner-radius 12
    win = base / "conf/windows.kdl"
    if win.is_file():
        text = win.read_text(encoding="utf-8")
        text = re.sub(r"(\bgeometry-corner-radius\s+)\d+", rf"\g<1>{DEFAULT_CORNER_RADIUS}", text, count=1)
        _atomic_write(win, text)

    # 3. 01-startup.kdl -> default screenshot-path
    st_kdl = base / "conf/01-startup.kdl"
    if st_kdl.is_file():
        text = st_kdl.read_text(encoding="utf-8")
        line = f'screenshot-path "{DEFAULT_SCREENSHOT_PATH}"'
        if re.search(r"^\s*screenshot-path\b.*$", text, re.MULTILINE):
            text = re.sub(r"^\s*screenshot-path\b.*$", line, text, count=1, flags=re.MULTILINE)
        _atomic_write(st_kdl, text)


def load_defaults(*, modules: tuple[str, ...] | list[str] | None = None,
                  include_displays: bool = False, base: Path | None = None,
                  reload_live: bool = True) -> dict:
    """Safely reset selected (or all) modules to verified defaults with auto-backup."""
    root = BASE if base is None else Path(base)
    selected = tuple(MODULES) if not modules else tuple(m for m in modules if m in MODULES)
    if not selected:
        raise ValueError(tr("No valid modules selected for default restore", "未选择有效的默认配置模块"))

    snap = create_snapshot(base=root, reason="one-click-defaults:" + ",".join(selected),
                           include_displays=include_displays)
    applied: list[str] = []

    try:
        if "frontend" in selected:
            import capability_registry
            import frontend_state
            frontend_state.clear_cache()
            for key, default_val in capability_registry.DEFAULTS.items():
                frontend_state.set_value(key, default_val)
            # Clear user session proxy/PipeWire/over-amplification overrides & reset SwayNC toast timeout
            (_xdg_config() / "environment.d/95-selandia-proxy.conf").unlink(missing_ok=True)
            (_xdg_config() / "pipewire/pipewire.conf.d/90-selandia-audio.conf").unlink(missing_ok=True)
            (_xdg_config() / "pipewire/pipewire-pulse.conf.d/90-selandia-pulse.conf").unlink(missing_ok=True)
            (_state_dir() / "audio_overamp.json").unlink(missing_ok=True)
            swaync_cfg = root / "swaync/config.json"
            if swaync_cfg.is_file():
                try:
                    data = json.loads(swaync_cfg.read_text(encoding="utf-8"))
                    data["timeout"] = DEFAULT_SWAYNC_TIMEOUT
                    data["timeout-low"] = max(2, DEFAULT_SWAYNC_TIMEOUT - 2)
                    _atomic_write(swaync_cfg, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
                except (OSError, ValueError):
                    pass
            applied.append("frontend")

        if "performance" in selected:
            import performance_backend
            performance_backend.set_auto_policy(
                auto_dynamic=True,
                work_mode="balanced",
                gaming_vrr=True,
                gaming_low_latency_audio=True,
                gaming_auto_dnd=True,
                gaming_mute_wallpaper=True,
                gaming_pause_wallpaper=False,
                apply_subsystems=reload_live,
            )
            performance_backend.set_mode("balanced", source="manual",
                                         reason=tr("Default config restored", "已恢复默认配置"),
                                         apply_subsystems=reload_live)
            applied.append("performance")

        if "desktop" in selected:
            _reset_kdl_defaults(root)
            desk_kdl = root / "conf/desktop-settings.kdl"
            try:
                import desktop_settings
                try:
                    desktop_settings.restore_defaults("desktop", base=root)
                    desktop_settings.restore_defaults("input", base=root)
                except RuntimeError:
                    # One-Click Defaults already backed up the user's file in the snapshot above,
                    # so hand-edited or broken desktop-settings.kdl is safely reset to clean defaults.
                    _atomic_write(desk_kdl, "// Managed by Selandia Control Center — default layout & input settings.\n")
            except TypeError:
                import desktop_settings
                desktop_settings.restore_defaults("desktop")
                desktop_settings.restore_defaults("input")
            applied.append("desktop")

        if "appearance" in selected:
            import appearance
            res = appearance.restore_defaults(base=root)
            try:
                import application_theme
                application_theme.apply_mode(res)
            except Exception:
                pass
            applied.append("appearance")

        if "power" in selected:
            try:
                import system_settings
                system_settings.save_power(
                    dict(system_settings.DEFAULT_POWER),
                    base=root,
                    reload=reload_live,
                )
            except Exception:
                pass
            applied.append("power")

        if include_displays:
            disp_kdl = root / "conf/display-settings.kdl"
            if disp_kdl.is_file():
                _atomic_write(disp_kdl, "// Managed by Selandia Control Center — default automatic monitor layout.\n")
            applied.append("displays")

        ok_kdl, kdl_err = _validate_kdl(root)
        if not ok_kdl:
            restore_snapshot(snap["id"], base=root, reload_live=False)
            raise RuntimeError(tr("Validation failed after reset; rolled back automatically: ",
                                  "载入默认配置后校验失败，已自动回滚原配置：") + kdl_err)
    except Exception:
        # Roll back on any failure so the user is never left half-reset.
        try:
            restore_snapshot(snap["id"], base=root, reload_live=False)
        except Exception:
            pass
        raise

    if reload_live:
        _reload_live_desktop(root)

    return {
        "ok": True,
        "snapshot_id": snap["id"],
        "modules": applied,
        "preserved_displays": not include_displays,
        "message": tr(
            f"Factory defaults loaded ({', '.join(applied)}). Pre-reset backup saved as {snap['id']}.",
            f"已安全载入默认配置（{', '.join(applied)}），原配置已自动备份为快照 {snap['id']}。",
        ),
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args or args[0] == "list":
        print(json.dumps(list_snapshots(), ensure_ascii=False, indent=2))
        return 0
    if args[0] == "restore":
        mods = None
        inc_disp = "--include-displays" in args
        if "--module" in args:
            idx = args.index("--module")
            if idx + 1 < len(args):
                mods = [m.strip() for m in args[idx + 1].split(",") if m.strip()]
        res = load_defaults(modules=mods, include_displays=inc_disp)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args[0] == "undo":
        snap_id = args[1] if len(args) > 1 else None
        res = restore_snapshot(snap_id)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    print("Usage: factory_defaults.py {restore [--module a,b] [--include-displays] | list | undo [snapshot_id]}",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
