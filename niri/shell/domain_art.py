"""Per-category artwork allocation map for Control Center banners, sidebar cards, and overlays.

Each category banner, sidebar card, and peripheral surface resolves its own
dedicated artwork filename through this module. Missing files fall back to
geometric lines rather than reusing another slot's artwork.
"""
from __future__ import annotations

from pathlib import Path

from appearance import BASE, MASCOT_SKINS, load_settings
from navigation_catalog import GROUP_LABELS, PAGES, resolve_route

GROUP_DOMAIN: dict[str, str] = {
    "概览": "cockpit",
    "性能": "perf",
    "连接": "net",
    "设备": "hardware",
    "外观与桌面": "style",
    "系统运维": "system",
    "安全与电源": "guard",
    "通知与偏好": "focus",
}

DOMAIN_ORDER: tuple[str, ...] = tuple(GROUP_DOMAIN.values())

HERO: dict[str, str] = {d: f"miku-hero-{d}.png" for d in DOMAIN_ORDER}  # 1216x320

CARD: dict[str, str | None] = {
    "cockpit": None,  # Overview sidebar card mounts the active skin full artwork (miku-*-full.png)
    **{d: f"miku-card-{d}.png" for d in DOMAIN_ORDER if d != "cockpit"},  # 360x440
}

SURFACE: dict[str, str] = {
    "bar": "miku-bar-emblem-64.png",
    "ai": "miku-surface-ai.png",
    "calendar": "miku-surface-calendar.png",
    "clipboard": "miku-surface-clipboard.png",
    "power": "miku-surface-power.png",
    "polkit": "miku-surface-polkit.png",
    "anyrun": "miku-surface-anyrun.png",
    "swaync": "miku-blueprint-peek.png",
    "lock_dark": "miku-lock-dark.png",
    "lock_light": "miku-lock-light.png",
}

# Precomputed page lookup maps derived from navigation_catalog.PAGES
_PAGE_GROUP: dict[str, str] = {row[0]: row[4] for row in PAGES}
_PAGE_INDEX: dict[str, int] = {row[0]: idx for idx, row in enumerate(PAGES, start=1)}
_GROUP_INDEX: dict[str, int] = {group: idx for idx, group in enumerate(GROUP_DOMAIN, start=1)}


def _art_root(base: Path | None = None) -> Path:
    return Path(base or BASE) / "assets" / "miku"


def domain_for(page_key: str) -> str:
    """Return the canonical domain slug for a page key or alias."""
    canonical, _ = resolve_route(page_key)
    group = _PAGE_GROUP.get(canonical, "概览")
    return GROUP_DOMAIN.get(group, "cockpit")


def group_meta(page_key: str) -> tuple[int, str, str, str]:
    """Return ``(group_index_1based, domain, group_en, group_zh)`` for ``page_key``."""
    canonical, _ = resolve_route(page_key)
    group = _PAGE_GROUP.get(canonical, "概览")
    domain = GROUP_DOMAIN.get(group, "cockpit")
    g_idx = _GROUP_INDEX.get(group, 1)
    g_en, g_zh = GROUP_LABELS.get(group, (domain.upper(), group))
    return g_idx, domain, g_en, g_zh


def page_index(page_key: str) -> int:
    """Return the 1-based catalog index (in group order) for the thin hero numeral."""
    canonical, _ = resolve_route(page_key)
    return _PAGE_INDEX.get(canonical, 1)


def _skin_full_filename(skin: str | None = None) -> str:
    chosen = skin if skin in MASCOT_SKINS else load_settings().get("mascot", "miku_blueprint")
    if chosen not in MASCOT_SKINS:
        chosen = "miku_blueprint"
    return f"{chosen.replace('_', '-')}-full.png"


def hero_for(page_key: str, *, base: Path | None = None) -> Path:
    """Return the dedicated 1216x320 hero banner path for ``page_key``'s domain.

    Never borrows another slot's artwork if the file is absent.
    """
    domain = domain_for(page_key)
    return _art_root(base) / HERO[domain]


def card_for(page_key: str, skin: str | None = None, *, base: Path | None = None) -> Path:
    """Return the dedicated sidebar plate artwork path for ``page_key``'s domain.

    Cockpit uses the active skin full artwork; the other 7 domains each mount
    their own dedicated ``miku-card-<domain>.png``.
    """
    domain = domain_for(page_key)
    filename = CARD[domain]
    root = _art_root(base)
    if filename is None:
        candidate = root / _skin_full_filename(skin)
        return candidate if candidate.is_file() else root / "miku-blueprint-full.png"
    return root / filename


def surface(name: str, *, base: Path | None = None) -> Path:
    """Return the dedicated artwork path for a peripheral surface slot."""
    if name not in SURFACE:
        raise KeyError(f"Unknown Miku surface slot: {name!r}")
    return _art_root(base) / SURFACE[name]


def vector(name: str, *, base: Path | None = None) -> Path:
    """Return a vector mark path under ``assets/miku/``."""
    return _art_root(base) / name


def allocation(skin: str = "miku_blueprint") -> dict[str, str]:
    """Return the complete ``slot -> filename`` matrix for uniqueness validation."""
    result: dict[str, str] = {}
    for d in DOMAIN_ORDER:
        result[f"hero.{d}"] = HERO[d]
    for d in DOMAIN_ORDER:
        result[f"card.{d}"] = _skin_full_filename(skin) if CARD[d] is None else str(CARD[d])
    for name, filename in SURFACE.items():
        result[name] = filename
    return result
