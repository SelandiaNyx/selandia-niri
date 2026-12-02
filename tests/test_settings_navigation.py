"""Unit tests for SettingsNavigation search filtering, category completeness, and keyboard navigation."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "niri/shell"))
from navigation_catalog import PAGE_ALIASES, PAGE_KEYS, PAGES, resolve_route
from settings_navigation import SettingsNavigation


class DummyPanel:
    def __init__(self):
        self.control_stack = MagicMock()
        self.control_stack.get_visible_child_name.return_value = "quick"
        self.selected_tab = None

    def select_control_tab(self, key, focus=False):
        self.selected_tab = key


class TestSettingsNavigation(unittest.TestCase):
    def setUp(self):
        self.panel = DummyPanel()
        self.nav = SettingsNavigation(self.panel)
        self.addCleanup(self.nav.destroy)

    def test_twenty_four_categories_registered(self):
        self.assertEqual(len(PAGE_KEYS), 25)
        self.assertEqual(len(self.nav.rows), 25)
        for key in (
            "quick", "performance", "gaming", "network", "bluetooth", "remote",
            "displays", "sound", "input", "storage", "appearance", "wallpapers",
            "desktop", "capture", "monitor", "configs", "services", "logs", "packages",
            "backup", "virtualization", "security", "power", "notifications", "preferences",
        ):
            self.assertIn(key, self.nav.rows)
        # Legacy aliases resolve cleanly to canonical pages and subtabs.
        self.assertEqual(resolve_route("system"), ("monitor", None))
        self.assertEqual(resolve_route("config"), ("configs", None))
        self.assertEqual(resolve_route("hardware"), ("storage", None))
        self.assertEqual(resolve_route("language"), ("preferences", "language"))
        self.assertEqual(resolve_route("perf"), ("performance", None))
        self.assertEqual(resolve_route("game"), ("gaming", None))
        self.assertEqual(resolve_route("vm"), ("virtualization", "kvm"))
        for alias in PAGE_ALIASES:
            target, _sub = resolve_route(alias)
            self.assertIn(target, self.nav.rows)

    def test_search_filtering(self):
        self.nav.search.set_text("bluetooth")
        self.nav.filter()
        matched_keys = [k for k, r in self.nav.rows.items() if self.nav.matches(r)]
        self.assertIn("bluetooth", matched_keys)
        self.assertNotIn("appearance", matched_keys)
        self.assertFalse(self.nav.empty.get_visible())

        # Non-matching search
        self.nav.search.set_text("xyznonexistentterm123")
        self.nav.filter()
        matched_keys = [k for k, r in self.nav.rows.items() if self.nav.matches(r)]
        self.assertEqual(len(matched_keys), 0)
        self.assertTrue(self.nav.empty.get_visible())

    def test_stop_search_clears_text(self):
        self.nav.search.set_text("wifi")
        self.assertEqual(self.nav.search.get_text(), "wifi")
        self.nav.search.emit("stop-search")
        self.assertEqual(self.nav.search.get_text(), "")

    def test_search_down_key_transfers_focus(self):
        self.nav.search.set_text("ethernet")
        event = Gdk.EventKey()
        event.type = Gdk.EventType.KEY_PRESS
        event.state = 0
        event.keyval = Gdk.KEY_Down
        handled = self.nav._on_search_key(self.nav.search, event)
        self.assertTrue(handled)
        self.assertEqual(self.panel.selected_tab, "network")
        self.assertEqual(self.nav.search.get_text(), "ethernet")

    def test_size_allocate_does_not_snap_scroll_back_after_selection_revealed(self):
        window = Gtk.OffscreenWindow()
        window.set_default_size(260, 420)
        window.add(self.nav)
        self.addCleanup(window.destroy)
        window.show_all()

        def pump():
            while Gtk.events_pending():
                Gtk.main_iteration_do(False)

        self.nav.select("quick")
        pump()
        adj = self.nav.scroll.get_vadjustment()
        self.assertGreater(adj.get_upper(), adj.get_page_size())
        self.assertFalse(self.nav._reveal_pending)

        # User scrolls down past the selected "quick" row; subsequent row hover
        # / layout size-allocate events must never snap the scrollbar back.
        target = min(200.0, adj.get_upper() - adj.get_page_size())
        adj.set_value(target)
        pump()
        self.nav.rows["appearance"].set_state_flags(Gtk.StateFlags.PRELIGHT, False)
        self.nav.list.emit("size-allocate", self.nav.list.get_allocation())
        pump()
        self.assertAlmostEqual(adj.get_value(), target, delta=1.0)

        # Selecting a distant row explicitly still reveals it into view.
        self.nav.select("security")
        pump()
        row_alloc = self.nav.rows["security"].get_allocation()
        self.assertGreaterEqual(adj.get_value() + adj.get_page_size(), row_alloc.y + row_alloc.height - 1)
        self.assertFalse(self.nav._reveal_pending)


if __name__ == "__main__":
    unittest.main()
