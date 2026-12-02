"""Zero-reuse Hatsune Miku artwork allocation, drafting widgets & visual rule regression tests."""
from __future__ import annotations

from pathlib import Path
import re
import sys
import tempfile
import unittest

import cairo
import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gtk

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "niri/shell"))
sys.path.insert(0, str(ROOT / "tools"))

import appearance
import control_widgets
import deploy
import domain_art
import drafting_widgets
from navigation_catalog import PAGE_KEYS


class DomainArtAllocationTests(unittest.TestCase):
    def test_zero_reuse_invariant_across_all_skins_and_groups(self):
        self.assertEqual(len(domain_art.GROUP_DOMAIN), 8)
        self.assertEqual(len(domain_art.HERO), 8)
        self.assertEqual(len(domain_art.CARD), 8)
        self.assertIsNone(domain_art.CARD["cockpit"])
        self.assertEqual(domain_art.SURFACE["swaync"], "miku-blueprint-peek.png")
        self.assertEqual(domain_art.SURFACE["bar"], "miku-bar-emblem-64.png")

        for skin in appearance.MASCOT_SKINS:
            alloc = domain_art.allocation(skin)
            with self.subTest(skin=skin):
                self.assertEqual(len(set(alloc.values())), len(alloc),
                                 f"Duplicate artwork detected in allocation({skin!r}): {alloc}")
                for slot, filename in alloc.items():
                    self.assertFalse(filename.startswith("miku-blueprint-avatar"),
                                     f"Slot {slot} must never mount {filename}")

        # Within every single page, hero artwork != sidebar plate card artwork
        for page_key in PAGE_KEYS:
            with self.subTest(page=page_key):
                self.assertNotEqual(domain_art.hero_for(page_key).name,
                                    domain_art.card_for(page_key, "miku_blueprint").name)

    def test_all_allocated_assets_exist_pixbuf_load_meet_hero_width_and_are_registered(self):
        required = set(deploy.REQUIRED_SOURCES)
        miku_dir = ROOT / "niri/assets/miku"
        alloc = domain_art.allocation("miku_blueprint")
        for slot, filename in alloc.items():
            path = miku_dir / filename
            with self.subTest(slot=slot, file=filename):
                self.assertTrue(path.is_file(), f"Missing curated asset: {path}")
                self.assertIn(f"niri/assets/miku/{filename}", required)
                pb = GdkPixbuf.Pixbuf.new_from_file(str(path))
                self.assertGreater(pb.get_width(), 0)
                self.assertGreater(pb.get_height(), 0)
                if slot.startswith("hero."):
                    self.assertGreaterEqual(pb.get_width(), 1200,
                                            f"Hero {filename} width {pb.get_width()} < 1200")

    def test_missing_asset_never_borrows_another_slot(self):
        with tempfile.TemporaryDirectory(prefix="selandia-empty-art-") as tmp:
            fake_base = Path(tmp)
            hero = domain_art.hero_for("performance", base=fake_base)
            card = domain_art.card_for("performance", base=fake_base)
            surf = domain_art.surface("clipboard", base=fake_base)
            self.assertEqual(hero.name, "miku-hero-perf.png")
            self.assertEqual(card.name, "miku-card-perf.png")
            self.assertEqual(surf.name, "miku-surface-clipboard.png")
            self.assertFalse(hero.exists())
            self.assertFalse(card.exists())
            self.assertFalse(surf.exists())

    def test_zero_non_swatch_mounts_of_miku_blueprint_avatar(self):
        disallowed_files = (
            ROOT / "niri/shell/panel.py",
            ROOT / "niri/shell/clipboard_menu.py",
            ROOT / "niri/shell/polkit_agent.py",
            ROOT / "niri/shell/control_widgets.py",
            ROOT / "niri/shell/bar_backend.py",
            ROOT / "niri/shell/settings_navigation.py",
            ROOT / "niri/shell/power_menu.py",
            ROOT / "niri/shell/css/shell.css",
            ROOT / "niri/shell/css/navigation.css",
            ROOT / "niri/shell/css/overlays.css",
            ROOT / "niri/shell/css/components.css",
        )
        for path in disallowed_files:
            with self.subTest(file=path.name):
                self.assertNotIn("miku-blueprint-avatar", path.read_text(encoding="utf-8"))

    def test_visual_rules_no_cyan_card_borders_and_drafting_tokens_emitted(self):
        comp_css = (ROOT / "niri/shell/css/components.css").read_text(encoding="utf-8")
        # Rule R1: never put alpha(@md3_primary, ...) borders on .card / .bento-card
        self.assertIsNone(re.search(r"border[^;]*alpha\(@md3_primary", comp_css))

        for mode in ("dark", "light"):
            files = appearance.render_files({"preset": "miku_blueprint", "color_mode": mode})
            for target in ("panel.css", "eww.css", "swaync.css", "anyrun.css"):
                with self.subTest(mode=mode, target=target):
                    css = files[target]
                    for token in ("draft_line", "draft_line_strong", "ruler_tick",
                                  "plate_scrim", "miku_teal", "miku_crimson"):
                        self.assertIn(f"@define-color {token} ", css)
                    self.assertNotIn("infinite;", css)


class DraftingWidgetsAndGridTests(unittest.TestCase):
    def _render_to_surface(self, widget: Gtk.Widget, width: int, height: int):
        win = Gtk.OffscreenWindow()
        win.set_default_size(width, height)
        parent = widget.get_parent()
        if parent is None:
            win.add(widget)
            win.show_all()
        else:
            win.destroy()
            win = None
        rect = Gdk.Rectangle()
        rect.x = 0
        rect.y = 0
        rect.width = width
        rect.height = height
        widget.size_allocate(rect)
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
        cr = cairo.Context(surf)
        widget.emit("draw", cr)
        if win is not None:
            win.remove(widget)
            win.destroy()
        return surf

    def test_drafting_hero_plate_waveform_and_gauge_instantiate_and_draw(self):
        hero = drafting_widgets.DraftingHero("performance")
        self.addCleanup(hero.destroy)
        hero.set_summary({"bound": 6, "live": 4, "pref": 1, "drift": 1, "reboot": 0, "runtime": 0, "unknown": 0, "drift_keys": ["perf.swappiness"]})
        self.assertTrue(hero.title_label.get_text())
        self.assertEqual(hero._numeral, "02")
        self._render_to_surface(hero._canvas, 960, 176)

        # F2: copy box must leave clear space before thin display numeral
        alloc = Gdk.Rectangle()
        alloc.x, alloc.y, alloc.width, alloc.height = 0, 0, 1280, 176
        hero.size_allocate(alloc)
        child_alloc = Gdk.Rectangle()
        hero._on_child_position(hero, hero._copy_box, child_alloc)
        split_x = round(1280 * drafting_widgets.PHI_COMP)
        self.assertLessEqual(child_alloc.x + child_alloc.width, split_x - 80)

        # Missing-art fallback draws drafting geometry without raising
        hero._art_path = Path("/nonexistent/miku-hero-missing.png")
        self._render_to_surface(hero._canvas, 960, 176)

        # F1: PlateWidget and its canvas must NOT hexpand (prevents GTK3 sidebar horizontal drift)
        plate = drafting_widgets.PlateWidget()
        self.addCleanup(plate.destroy)
        self.assertFalse(plate.get_hexpand())
        self.assertFalse(plate._canvas.get_hexpand())
        plate.set_image(domain_art.card_for("performance"), "PLATE 02 · PERFORMANCE", "02")
        self._render_to_surface(plate._canvas, 216, 248)

        wave = drafting_widgets.TelemetryWaveform(max_points=60, height=64, limit=90.0)
        self.addCleanup(wave.destroy)
        for sample in (12.0, 28.5, 44.0, 61.8, 39.0):
            wave.push(sample)
        self.assertEqual(len(wave._points), 5)
        self._render_to_surface(wave, 360, 64)

        gauge = drafting_widgets.PhiGauge("CPU", "%")
        self.addCleanup(gauge.destroy)
        gauge.set_value(92.0)
        self._render_to_surface(gauge, 96, 96)

    def test_fibonacci_eight_column_grid_alternation_and_back_compat(self):
        grid = control_widgets.card_grid(wide=True, spacing=13)
        self.addCleanup(grid.destroy)
        w1, w2, w3, w4, w5 = (Gtk.Box() for _ in range(5))
        control_widgets.grid_add(grid, w1)
        control_widgets.grid_add(grid, w2)
        control_widgets.grid_add(grid, w3)
        control_widgets.grid_add(grid, w4)
        control_widgets.grid_add(grid, w5, full_width=True)

        self.assertEqual((grid.child_get_property(w1, "left-attach"), grid.child_get_property(w1, "width")), (0, 5))
        self.assertEqual((grid.child_get_property(w2, "left-attach"), grid.child_get_property(w2, "width")), (5, 3))
        self.assertEqual((grid.child_get_property(w3, "left-attach"), grid.child_get_property(w3, "width")), (0, 3))
        self.assertEqual((grid.child_get_property(w4, "left-attach"), grid.child_get_property(w4, "width")), (3, 5))
        self.assertEqual((grid.child_get_property(w5, "left-attach"), grid.child_get_property(w5, "width")), (0, 8))

        narrow = control_widgets.card_grid(wide=False, spacing=13)
        self.addCleanup(narrow.destroy)
        n1, n2 = Gtk.Box(), Gtk.Box()
        control_widgets.grid_add(narrow, n1, span=5)
        control_widgets.grid_add(narrow, n2, span=3)
        self.assertEqual(narrow.child_get_property(n1, "top-attach"), 0)
        self.assertEqual(narrow.child_get_property(n2, "top-attach"), 1)


if __name__ == "__main__":
    unittest.main()
