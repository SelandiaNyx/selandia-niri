"""Two-layer eye-care night light controller (theme warmth + Wayland gamma)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from i18n import tr

DEFAULTS = {
    "enabled": False,
    "kelvin": 4200,
    "schedule": False,
    "start_hour": 21,
    "end_hour": 7,
}
GAMMA_BACKENDS = ("wlsunset", "gammastep", "hyprsunset")


def state_path() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "selandia-niri/night-light.json"


def detect_backend() -> str | None:
    for binary in GAMMA_BACKENDS:
        if shutil.which(binary):
            return binary
    return None


def validate(data: dict) -> dict:
    out = dict(DEFAULTS)
    if isinstance(data, dict):
        if isinstance(data.get("enabled"), bool):
            out["enabled"] = data["enabled"]
        try:
            out["kelvin"] = max(2700, min(6500, int(round(float(data.get("kelvin", out["kelvin"]))))))
        except (TypeError, ValueError):
            pass
        if isinstance(data.get("schedule"), bool):
            out["schedule"] = data["schedule"]
        for key in ("start_hour", "end_hour"):
            try:
                out[key] = max(0, min(23, int(data.get(key, out[key]))))
            except (TypeError, ValueError):
                pass
    return out


def load_settings(*, path: Path | None = None) -> dict:
    target = Path(path or state_path())
    try:
        return validate(json.loads(target.read_text()))
    except (OSError, ValueError, TypeError):
        return dict(DEFAULTS)


def save_settings(data: dict, *, path: Path | None = None) -> dict:
    values = validate(data)
    target = Path(path or state_path())
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(json.dumps(values, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return values


def _stop_gamma() -> None:
    for name in GAMMA_BACKENDS:
        if shutil.which("pkill"):
            subprocess.run(["pkill", "-x", name], capture_output=True, timeout=3)


def apply_gamma(settings: dict) -> tuple[bool, str]:
    """Start or stop a detected Wayland gamma daemon; returns (hardware_active, message)."""
    values = validate(settings)
    backend = detect_backend()
    _stop_gamma()
    if not values["enabled"]:
        return False, tr("Hardware night light off", "硬件色温夜览已关闭")
    if backend is None:
        cmd = "sudo pacman -Syu --needed wlsunset"
        return False, tr(
            f"Install wlsunset ({cmd}) for screen-wide hardware Kelvin control; theme eye-care warmth is active.",
            f"安装 wlsunset（{cmd}）即可开启全屏硬件色温调节；主题护眼暖光已生效。",
        )
    kelvin_int = values["kelvin"]
    kelvin = str(kelvin_int)
    if backend == "wlsunset":
        if not values["schedule"] and kelvin_int >= 6500:
            # 6500K is neutral daylight; wlsunset rejects -T 6500 -t 6500 (high must exceed low).
            return True, tr(
                "Neutral daylight active (6500K, gamma override cleared)",
                "已恢复中性日光色温（6500K，已停止硬件色温偏移）",
            )
        if values["schedule"]:
            sunrise = f"{values['end_hour']:02d}:00"
            sunset = f"{values['start_hour']:02d}:00"
            # wlsunset requires high temperature (-T) to be strictly higher than low temperature (-t).
            low_k = min(kelvin_int, 6499)
            high_k = 6500
            argv = ["wlsunset", "-T", str(high_k), "-t", str(low_k), "-S", sunrise, "-s", sunset]
        else:
            high_k = min(6500, kelvin_int + 1)
            argv = ["wlsunset", "-T", str(high_k), "-t", kelvin]
    elif backend == "gammastep":
        argv = ["gammastep", "-O", kelvin]
    else:
        argv = ["hyprsunset", "-t", kelvin]
    subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if values["schedule"] and backend == "wlsunset":
        return True, tr(
            f"Scheduled via {backend} ({kelvin}K, {values['start_hour']:02d}:00–{values['end_hour']:02d}:00)",
            f"已通过 {backend} 定时生效（{kelvin}K，{values['start_hour']:02d}:00–{values['end_hour']:02d}:00）",
        )
    return True, tr(f"Active via {backend} ({kelvin}K)", f"已通过 {backend} 生效（{kelvin}K）")


def restore_session() -> tuple[bool, str]:
    """Re-apply saved hardware night light at session startup only when enabled."""
    cfg = load_settings()
    if not cfg.get("enabled"):
        return False, tr("Hardware night light off", "硬件色温夜览已关闭")
    return apply_gamma(cfg)


if __name__ == "__main__":
    import sys
    args = sys.argv[1:]
    if args == ["restore"]:
        _ok, msg = restore_session()
        print(msg)
    elif args == ["apply"]:
        _ok, msg = apply_gamma(load_settings())
        print(msg)
    elif args == ["status"]:
        print(json.dumps(load_settings(), ensure_ascii=False))
    else:
        print("Usage: night_light.py {restore|apply|status}", file=sys.stderr)
        raise SystemExit(2)
