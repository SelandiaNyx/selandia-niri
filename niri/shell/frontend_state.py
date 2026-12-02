"""Persistent Omni-Control OS 3.0 state store, strictly synced 1:1 with capability_registry.

Only keys registered in ``capability_registry.CAPABILITIES`` exist here ("Not on
the menu -> Chef does not cook"). Unwired controls default to honest False/idle
values and are prevented from being toggled by ``capability_registry.apply_value``.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
import time

import capability_registry

_LOCK = threading.Lock()
_CACHE: dict | None = None
_CACHE_PATH: Path | None = None
_CACHE_SIG: tuple[int, int, int, int] | None = None
_LAST_MIRROR_SAVE: float = 0.0
_MIRROR_DIRTY: bool = False
_MIRROR_TIMER: threading.Timer | None = None
_MIRROR_INTERVAL_SEC: float = 2.0

DEFAULTS: dict[str, object] = capability_registry.DEFAULTS


def state_path() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "selandia-niri/omni_frontend_state.json"


def _stat_sig(path: Path) -> tuple[int, int, int, int] | None:
    try:
        info = path.stat()
        return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
    except OSError:
        return None


def _load_unlocked() -> dict:
    global _CACHE, _CACHE_PATH, _CACHE_SIG
    path = state_path()
    sig = _stat_sig(path)
    if _CACHE is not None and _CACHE_PATH == path and (_MIRROR_DIRTY or _CACHE_SIG == sig):
        return _CACHE
    merged = dict(DEFAULTS)
    if sig is not None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                # Ignore any legacy/orphan keys not present in the canonical registry.
                for k, v in raw.items():
                    if k in DEFAULTS:
                        merged[k] = v
        except (OSError, ValueError, TypeError):
            pass
    _CACHE = merged
    _CACHE_PATH = path
    _CACHE_SIG = sig
    return _CACHE


def _save_unlocked(data: dict) -> None:
    global _CACHE_SIG
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    filtered = {k: v for k, v in data.items() if k in DEFAULTS}
    fd, tmp = tempfile.mkstemp(prefix=".omni_state.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(filtered, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, path)
        _CACHE_SIG = _stat_sig(path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def get(key: str, default=None):
    with _LOCK:
        data = _load_unlocked()
        if key in data:
            return data[key]
        return DEFAULTS.get(key, default)


def set_value(key: str, value) -> None:
    if key not in DEFAULTS:
        raise KeyError(f"Unregistered capability key: {key}")
    with _LOCK:
        data = _load_unlocked()
        data[key] = value
        try:
            _save_unlocked(data)
        except OSError:
            pass


def reset_prefix(prefix: str) -> None:
    with _LOCK:
        data = _load_unlocked()
        for key, default_val in DEFAULTS.items():
            if key.startswith(prefix):
                data[key] = default_val
        try:
            _save_unlocked(data)
        except OSError:
            pass


def export_all() -> dict:
    with _LOCK:
        return dict(_load_unlocked())


def _flush_mirror_timer() -> None:
    global _MIRROR_TIMER, _MIRROR_DIRTY, _LAST_MIRROR_SAVE
    with _LOCK:
        _MIRROR_TIMER = None
        if not _MIRROR_DIRTY or _CACHE is None:
            return
        try:
            _save_unlocked(_CACHE)
            _LAST_MIRROR_SAVE = time.monotonic()
            _MIRROR_DIRTY = False
        except OSError:
            pass


def mirror(key: str, value) -> None:
    """Mirror a live-probed value into the cache and throttle disk writes (<= 1 per 2 s).

    The JSON file is strictly a cache/mirror, never an authority over live system state.
    """
    global _LAST_MIRROR_SAVE, _MIRROR_DIRTY, _MIRROR_TIMER
    if key not in DEFAULTS:
        return
    with _LOCK:
        data = _load_unlocked()
        if data.get(key) == value:
            return
        data[key] = value
        now = time.monotonic()
        if _LAST_MIRROR_SAVE == 0.0 or (now - _LAST_MIRROR_SAVE) >= _MIRROR_INTERVAL_SEC:
            try:
                _save_unlocked(data)
                _LAST_MIRROR_SAVE = now
                _MIRROR_DIRTY = False
            except OSError:
                _MIRROR_DIRTY = True
        else:
            _MIRROR_DIRTY = True
            if _MIRROR_TIMER is None:
                delay = max(0.05, _MIRROR_INTERVAL_SEC - (now - _LAST_MIRROR_SAVE))
                timer = threading.Timer(delay, _flush_mirror_timer)
                timer.daemon = True
                _MIRROR_TIMER = timer
                timer.start()


def flush_mirror() -> None:
    """Force-flush any pending throttled mirror writes to disk."""
    global _MIRROR_TIMER, _MIRROR_DIRTY, _LAST_MIRROR_SAVE
    with _LOCK:
        if _MIRROR_TIMER is not None:
            _MIRROR_TIMER.cancel()
            _MIRROR_TIMER = None
        if _MIRROR_DIRTY and _CACHE is not None:
            try:
                _save_unlocked(_CACHE)
                _LAST_MIRROR_SAVE = time.monotonic()
                _MIRROR_DIRTY = False
            except OSError:
                pass


def clear_cache() -> None:
    global _CACHE, _CACHE_PATH, _CACHE_SIG, _LAST_MIRROR_SAVE, _MIRROR_DIRTY, _MIRROR_TIMER
    with _LOCK:
        if _MIRROR_TIMER is not None:
            _MIRROR_TIMER.cancel()
            _MIRROR_TIMER = None
        _CACHE = None
        _CACHE_PATH = None
        _CACHE_SIG = None
        _LAST_MIRROR_SAVE = 0.0
        _MIRROR_DIRTY = False
