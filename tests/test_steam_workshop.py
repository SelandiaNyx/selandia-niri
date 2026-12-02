"""Unit tests for Wallpaper Engine Pro Studio: Steam Workshop client, scene properties & GTK UI."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "niri/shell"))

import steam_workshop as sw
import wallpaper
import wallpaper_options


class SteamWorkshopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="selandia-ws-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = patch.dict(os.environ, {
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
        })
        env.start()
        self.addCleanup(env.stop)
        sw.clear_browse_cache()

    def test_session_store_uses_0600_and_extracts_steamid(self):
        self.assertFalse(sw.load_session()["authenticated"])
        saved = sw.save_session({
            "steamLoginSecure": "76561199239791796%7C%7CeyAidG9rZW4iOiAiZmFrZSIgfQ==",
            "sessionid": "abcdef1234567890",
        }, persona="SelandiaNyx")
        self.assertTrue(saved["authenticated"])
        self.assertEqual(saved["steamid"], "76561199239791796")
        self.assertEqual(saved["persona"], "SelandiaNyx")
        self.assertEqual(sw.session_path().stat().st_mode & 0o777, 0o600)
        sw.clear_session()
        self.assertFalse(sw.load_session()["authenticated"])

    def test_mutating_actions_require_auth_when_signed_out(self):
        with self.assertRaises(sw.SteamAuthRequiredError):
            sw.subscribe_item("2462829726")
        with self.assertRaises(sw.SteamAuthRequiredError):
            sw.unsubscribe_item("2462829726")
        with self.assertRaises(sw.SteamAuthRequiredError):
            sw.post_comment("2462829726", "76561198165768782", "hello")

    def test_acf_manifest_tracks_installed_subscribed_and_downloading(self):
        lib = self.root / "SteamLibrary"
        ws = lib / "steamapps/workshop"
        (ws / "content/431960/111111").mkdir(parents=True)
        (ws / "downloads/431960/222222").mkdir(parents=True)
        (ws / "appworkshop_431960.acf").write_text(
            '"AppWorkshop"\n{\n'
            '  "WorkshopItemsInstalled"\n  {\n'
            '    "111111" { "size" "1048576" "timeupdated" "1700000000" }\n'
            '  }\n'
            '  "WorkshopItemDetails"\n  {\n'
            '    "111111" { "needsupdate" "0" }\n'
            '    "222222" { "needsupdate" "1" }\n'
            '  }\n'
            '}\n',
            encoding="utf-8",
        )
        state = sw.local_workshop_state(libraries=[lib])
        self.assertIn("111111", state["installed"])
        self.assertEqual(state["installed"]["111111"]["size"], 1048576)
        self.assertEqual(state["subscribed"], {"111111", "222222"})
        self.assertIn("222222", state["downloading"])

    def test_parse_comments_and_subscribe_request_payload(self):
        html = (
            '<div class="commentthread_comment" id="comment_99">'
            '<a class="commentthread_author_link" href="https://steamcommunity.com/id/a">MikuFan</a>'
            '<span class="commentthread_comment_timestamp" data-timestamp="1700000000"></span>'
            '<div class="commentthread_comment_text">Awesome 4K scene!</div>'
            '</div>'
        )
        parsed = sw._parse_comments_html(html)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["author"], "MikuFan")
        self.assertEqual(parsed[0]["text"], "Awesome 4K scene!")
        self.assertTrue(parsed[0]["timestamp"].startswith("2023-"))

        sw.save_session({"steamLoginSecure": "76561199239791796||tok", "sessionid": "sid123"})
        fake_resp = Mock(status_code=200, url=sw.SUBSCRIBE_URL)
        fake_resp.json.return_value = {"success": 1}
        fake_resp.raise_for_status = Mock()
        with patch.object(sw.requests.Session, "post", return_value=fake_resp) as post:
            res = sw.subscribe_item("2462829726")
        self.assertTrue(res["ok"])
        self.assertEqual(post.call_args.kwargs["data"]["id"], "2462829726")
        self.assertEqual(post.call_args.kwargs["data"]["appid"], "431960")
        self.assertEqual(post.call_args.kwargs["data"]["sessionid"], "sid123")

    def test_preview_image_downloader_rejects_non_steam_hosts(self):
        self.assertIsNone(sw.download_preview_image("http://example.com/a.png"))
        self.assertIsNone(sw.download_preview_image("https://evil.example.org/a.png"))


class SceneEngineProTests(unittest.TestCase):
    def test_parse_scene_properties_handles_boolean_slider_color_and_combo(self):
        sample = (
            "schemecolor - color\n"
            "\tText: ui_browse_properties_scheme_color\n"
            "\tValue: 0.500000, 0.750000, 1.000000, 1.000000\n\n"
            "breathe - boolean\n"
            "\tText: Breathe\n"
            "\tValue: 1\n\n"
            "breathespeed - slider\n"
            "\tText: Breathe Speed\n"
            "\tMin: 0\n"
            "\tMax: 10\n"
            "\tStep: 0.01\n"
            "\tValue: 1.500000\n\n"
            "mode - combo\n"
            "\tText: Quality\n"
            "\tValue: high\n"
            "\tValues:\n"
            "\t\tlow = Low\n"
            "\t\thigh = High\n"
        )
        props = wallpaper.parse_scene_properties(sample)
        by_key = {p["key"]: p for p in props}
        self.assertEqual(set(by_key), {"schemecolor", "breathe", "breathespeed", "mode"})
        self.assertEqual(by_key["breathespeed"]["max"], 10.0)
        self.assertEqual(by_key["mode"]["options"], [("low", "Low"), ("high", "High")])

    def test_playback_command_applies_engine_flags_and_scene_properties(self):
        with tempfile.TemporaryDirectory(prefix="selandia-eng-") as tmp:
            assets = Path(tmp) / "assets"
            assets.mkdir()
            item = {"type": "scene", "path": str(Path(tmp) / "scene1"), "file": ""}
            engine_cfg = {"fps": 120, "mouse": False, "parallax": False, "particles": False, "pause_fullscreen": False}
            with patch.object(wallpaper.shutil, "which", return_value="/usr/bin/linux-wallpaperengine"):
                cmd = wallpaper.playback_command(
                    item, "live", assets=str(assets), outputs=["DP-6"], audio_available=False,
                    engine=engine_cfg, scene_props={"breathe": "0", "breathespeed": "2.5"},
                )
            self.assertEqual(cmd[cmd.index("--fps") + 1], "120")
            self.assertEqual(cmd[cmd.index("--layer") + 1], "bottom")
            for flag in ("--disable-mouse", "--disable-parallax", "--disable-particles", "--no-fullscreen-pause"):
                self.assertIn(flag, cmd)
            self.assertIn("breathe=0", cmd)
            self.assertIn("breathespeed=2.5", cmd)
            self.assertEqual(wallpaper_options.engine({"fps": 999, "mouse": "bad"}), wallpaper_options.ENGINE)

    def test_engine_speed_hwdec_automute_and_span_cli_flags(self):
        with tempfile.TemporaryDirectory(prefix="selandia-eng2-") as tmp:
            root = Path(tmp)
            assets = root / "assets"
            assets.mkdir()
            vid = root / "clip.mp4"
            vid.write_bytes(b"00")
            eng = wallpaper_options.engine({"fps": 60, "speed": 1.5, "hwdec": "vaapi", "auto_mute": True})
            self.assertEqual(eng["speed"], 1.5)
            self.assertEqual(eng["hwdec"], "vaapi")
            self.assertTrue(eng["auto_mute"])
            with patch.object(wallpaper.shutil, "which", return_value="/usr/bin/mpvpaper"):
                vcmd = wallpaper.playback_command(
                    {"type": "video", "path": str(vid), "file": str(vid)}, "live",
                    outputs=["DP-6"], audio_available=False, engine=eng,
                )
            joined = " ".join(vcmd)
            self.assertIn("speed=1.5", joined)
            self.assertIn("hwdec=vaapi", joined)

            scene = {"type": "scene", "path": str(root / "scene2"), "file": ""}
            with patch.object(wallpaper.shutil, "which", return_value="/usr/bin/linux-wallpaperengine"):
                scmd = wallpaper.playback_command(
                    scene, "live", assets=str(assets), outputs=["DP-6", "HDMI-A-1"],
                    audio_available=False, engine=eng, monitors={"layout": "span"},
                )
            self.assertIn("--screen-span", scmd)
            self.assertNotIn("--noautomute", scmd)

            eng_nomute = wallpaper_options.engine({"auto_mute": False})
            with patch.object(wallpaper.shutil, "which", return_value="/usr/bin/linux-wallpaperengine"):
                scmd2 = wallpaper.playback_command(
                    scene, "live", assets=str(assets), outputs=["DP-6"],
                    audio_available=False, engine=eng_nomute,
                )
            self.assertIn("--noautomute", scmd2)

    def test_favorites_pause_monitors_and_describe_metadata(self):
        with tempfile.TemporaryDirectory(prefix="selandia-meta-") as tmp:
            root = Path(tmp)
            with patch.dict(os.environ, {"XDG_STATE_HOME": str(root / "state"), "XDG_CACHE_HOME": str(root / "cache")}):
                ws_dir = root / "workshop/content/431960/3415297400"
                ws_dir.mkdir(parents=True)
                (ws_dir / "scene.pkg").write_bytes(b"pkg")
                (ws_dir / "project.json").write_text(json.dumps({
                    "title": "Miku 4K Live",
                    "type": "scene",
                    "file": "scene.json",
                    "tags": ["Anime", "Music", "3840 x 2160"],
                    "contentrating": "Everyone",
                }), encoding="utf-8")
                info = wallpaper.describe(ws_dir)
                self.assertEqual(info["type"], "scene")
                self.assertEqual(info["workshop_id"], "3415297400")
                self.assertEqual(info["source"], "workshop")
                self.assertEqual(info["resolution"], "4k")
                self.assertIn("Anime", info["tags"])
                self.assertGreater(info["size"], 0)

                r1 = wallpaper.toggle_favorite(str(ws_dir), handoff=lambda _s: None)
                self.assertTrue(r1["favorite"])
                self.assertIn(str(ws_dir), wallpaper.load_settings()["favorites"])
                r2 = wallpaper.toggle_favorite(str(ws_dir), handoff=lambda _s: None)
                self.assertFalse(r2["favorite"])
                self.assertNotIn(str(ws_dir), wallpaper.load_settings()["favorites"])

                self.assertTrue(wallpaper.set_paused(True, handoff=lambda _s: None))
                self.assertTrue(wallpaper.load_settings()["paused"])
                self.assertFalse(wallpaper.set_paused(False, handoff=lambda _s: None))
                self.assertFalse(wallpaper.load_settings()["paused"])

                saved_mon = wallpaper.configure_monitors({
                    "layout": "per-monitor",
                    "assignments": {"DP-6": {"path": str(ws_dir), "mode": "live"}},
                }, handoff=lambda _s: None)
                self.assertEqual(saved_mon["layout"], "per-monitor")
                self.assertIn("DP-6", saved_mon["assignments"])

    def test_studio_ui_stages_filters_and_fixed_filmstrip(self):
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
        import wallpaper_controls as wc

        class FakeHost(Gtk.Window):
            def __init__(self):
                super().__init__()
                self.pending = set()
                self.last_tab = None
            def work(self, fn, done, fail, commit=False):
                pass
            def select_control_tab(self, tab):
                self.last_tab = tab

        host = FakeHost()
        ctrl = wc.WallpaperControls(host)
        try:
            for stage in ("installed", "discover", "workshop", "settings", "displays", "installed"):
                ctrl.set_stage(stage)
                self.assertEqual(ctrl.stage_mode, stage)
                self.assertEqual(ctrl.inspector_root.get_visible(), stage in ("installed", "discover", "workshop"))
                self.assertEqual(ctrl.film_wrap.get_visible(), stage in ("installed", "discover", "workshop"))

            # Bottom filmstrip must never propagate natural width/height to resize Control Center
            self.assertFalse(ctrl.film_scroll.get_propagate_natural_width())
            self.assertFalse(ctrl.film_scroll.get_propagate_natural_height())

            sample = {"path": "/tmp/s1", "title": "Miku", "type": "scene", "tags": ["Anime"], "source": "workshop", "resolution": "4k"}
            ctrl.filter_sidebar.type_checks["video"].set_active(True)
            self.assertFalse(ctrl.filter_sidebar.matches(sample, set()))
            ctrl.filter_sidebar.reset_filters()
            ctrl.filter_sidebar.res_checks["4k"].set_active(True)
            self.assertTrue(ctrl.filter_sidebar.matches(sample, set()))
            ctrl.filter_sidebar.only_favorites.set_active(True)
            self.assertFalse(ctrl.filter_sidebar.matches(sample, set()))
            self.assertTrue(ctrl.filter_sidebar.matches(sample, {"/tmp/s1"}))

            ctrl._exit_to_control()
            self.assertEqual(host.last_tab, "quick")
        finally:
            ctrl.cleanup()
            host.destroy()

    def test_condition_evaluator_and_project_json_property_merging(self):
        from wallpaper_inspector_ui import eval_property_condition

        vals = {"mode_combo": "dual", "style_left": "cycle", "clock": "1", "size": "2.5"}
        self.assertTrue(eval_property_condition('mode_combo.value == "dual"', vals))
        self.assertFalse(eval_property_condition('mode_combo.value == "single"', vals))
        self.assertTrue(eval_property_condition('style_left.value == "cycle" && mode_combo.value == "dual"', vals))
        self.assertTrue(eval_property_condition('clock.value == true && size.value > 1', vals))
        self.assertFalse(eval_property_condition('!clock.value', vals))
        self.assertTrue(eval_property_condition('mode_combo.value == "single" || style_left.value == "cycle"', vals))
        # Malformed expression degrades safely to visible
        self.assertTrue(eval_property_condition('@@@ broken', vals))

        with tempfile.TemporaryDirectory(prefix="selandia-pj-") as tmp:
            p = Path(tmp) / "scene_pj"
            p.mkdir()
            (p / "project.json").write_text(json.dumps({
                "title": "Ordered Scene",
                "type": "scene",
                "general": {
                    "properties": {
                        "z_input": {"order": 102, "type": "textinput", "text": "<font color='#fff'>Countdown</font>", "value": "1"},
                        "schemecolor": {"order": 100, "type": "color", "text": "ui_browse_properties_scheme_color", "value": "0.1 0.2 0.3"},
                        "mode_combo": {"order": 101, "type": "combo", "text": "Mode", "value": "dual",
                                       "options": [{"label": "Dual", "value": "dual"}, {"label": "Single", "value": "single"}]},
                        "spam_img": {"order": 105, "type": "scenetexture", "text": '<img src="https://example.com/ad.png" />', "value": ""},
                    }
                }
            }), encoding="utf-8")
            with patch.object(wallpaper.shutil, "which", return_value=None):
                props = wallpaper.list_scene_properties(p)
            keys = [pr["key"] for pr in props]
            self.assertEqual(keys, ["schemecolor", "mode_combo", "z_input"])
            self.assertEqual(props[2]["kind"], "textinput")
            self.assertEqual(props[2]["label"], "Countdown")
            self.assertNotIn("spam_img", keys)

    def test_video_color_props_presets_and_windows_config_import(self):
        with tempfile.TemporaryDirectory(prefix="selandia-preset-") as tmp:
            root = Path(tmp)
            with patch.dict(os.environ, {"XDG_STATE_HOME": str(root / "state"), "XDG_CACHE_HOME": str(root / "cache")}):
                vid = root / "demo.mp4"
                vid.write_bytes(b"mp4")
                wp_cfg = wallpaper.set_wallpaper_properties(
                    str(vid),
                    {"alignment": "fit", "speed": 1.25, "brightness": 15, "contrast": -10, "saturation": 25, "hue": -5},
                    handoff=lambda _s: None,
                )
                self.assertEqual(wp_cfg["alignment"], "fit")
                self.assertEqual(wp_cfg["brightness"], 15)
                with patch.object(wallpaper.shutil, "which", return_value="/usr/bin/mpvpaper"):
                    cmd = wallpaper.playback_command(
                        {"type": "video", "path": str(vid), "file": str(vid)}, "live",
                        audio_available=False, wp_props=wp_cfg,
                    )
                opts = cmd[2]
                for flag in ("speed=1.25", "brightness=15", "contrast=-10", "saturation=25", "hue=-5", "panscan=0 keepaspect=yes"):
                    self.assertIn(flag, opts)

                # Presets save / apply / delete roundtrip
                saved_presets = wallpaper.save_preset(
                    str(vid), "Night Mode",
                    {"scene_properties": {}, "wallpaper_properties": wp_cfg, "audio": {"muted": True, "volume": 20}},
                    handoff=lambda _s: None,
                )
                self.assertIn("Night Mode", saved_presets)
                applied = wallpaper.apply_preset(str(vid), "Night Mode", handoff=lambda _s: None)
                self.assertEqual(applied["wallpaper_properties"]["brightness"], 15)
                self.assertEqual(applied["audio"], {"muted": True, "volume": 20})
                after_del = wallpaper.delete_preset(str(vid), "Night Mode", handoff=lambda _s: None)
                self.assertNotIn("Night Mode", after_del)

                # Windows config.json import
                steam_lib = root / "SteamLibrary"
                ws_item = steam_lib / "steamapps/workshop/content/431960/3543354218"
                ws_item.mkdir(parents=True)
                win_cfg = steam_lib / "steamapps/common/wallpaper_engine/config.json"
                win_cfg.parent.mkdir(parents=True)
                win_cfg.write_text(json.dumps({
                    "selan": {
                        "wproperties": {
                            "D:/SteamLibrary/steamapps/workshop/content/431960/3543354218/scene.pkg": {
                                "Monitor0": {"alignment": 2, "newproperty": "4", "brightness": 60}
                            }
                        }
                    }
                }), encoding="utf-8")
                with patch.object(wallpaper, "steam_libraries", return_value=[steam_lib]):
                    res = wallpaper.import_windows_presets(config_path=win_cfg, handoff=lambda _s: None)
                self.assertEqual(res["imported"], 1)
                imported_presets = wallpaper.load_settings()["presets"].get(str(ws_item.resolve()), {})
                self.assertEqual(len(imported_presets), 1)
                p_entry = next(iter(imported_presets.values()))
                self.assertEqual(p_entry["scene_properties"]["newproperty"], "4")
                self.assertEqual(p_entry["wallpaper_properties"]["alignment"], "fit")
                self.assertEqual(p_entry["wallpaper_properties"]["brightness"], 20)

    def test_inspector_panel_dynamic_conditions_and_video_controls(self):
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
        import wallpaper_controls as wc

        class FakeHost(Gtk.Window):
            def __init__(self):
                super().__init__()
                self.pending = set()
            def work(self, fn, done, fail, commit=False):
                pass
            def select_control_tab(self, tab):
                pass

        host = FakeHost()
        ctrl = wc.WallpaperControls(host)
        try:
            insp = ctrl.inspector_panel
            # Build conditional properties and verify dynamic visibility toggles on combo change
            props = [
                {"key": "mode_combo", "kind": "combo", "label": "Mode", "value": "single",
                 "min": None, "max": None, "step": None,
                 "options": [("single", "Single"), ("dual", "Dual")], "condition": "", "order": 1},
                {"key": "dual_only", "kind": "boolean", "label": "Dual Extra", "value": "1",
                 "min": None, "max": None, "step": None, "options": [],
                 "condition": 'mode_combo.value == "dual"', "order": 2},
            ]
            insp._build_scene_widgets(props, {})
            combo = insp._scene_widgets["mode_combo"][1]
            dual_row = insp._scene_rows[1][1]
            self.assertFalse(dual_row.get_visible())
            combo.set_active_id("dual")
            self.assertTrue(dual_row.get_visible())

            # Video item reveals video & color options card
            insp.load_for_item({"path": "/tmp/v.mp4", "title": "Vid", "type": "video", "tags": ["Anime"]})
            self.assertTrue(insp.video_card.get_visible())
            insp.load_for_item({"path": "/tmp/img.png", "title": "Img", "type": "image", "tags": []})
            self.assertFalse(insp.video_card.get_visible())
        finally:
            ctrl.cleanup()
            host.destroy()

    def test_immersive_wallpapers_startup_restores_all_sidebar_rows_on_exit(self):
        """Regression test: opening directly on 'wallpapers' (Mod+Ctrl+T) then returning must show all sidebar rows."""
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
        from settings_navigation import SettingsNavigation
        import panel as panel_mod

        win = Gtk.Window()
        win.alive = True
        win.mode = "control"
        win.control_pages = ("quick", "wallpapers")
        win.reduced_motion = True
        win.available_height = 900
        win._nav_history = []
        win._nav_index = -1
        win._update_nav_buttons = lambda: None
        win._page_shown = lambda _t: None
        win._page_hidden = lambda _t: None
        win.focus_control_tab = lambda: None
        win.page_host = None
        win.drafting_hero = None
        win.page_heading = Gtk.Label()
        win.page_subtitle = Gtk.Label()
        win.live_badge = Gtk.Label()
        win.live_badge.set_no_show_all(True)

        box = Gtk.Box(spacing=8)
        win.navigation = SettingsNavigation(win)
        win.page_hero_bar = Gtk.Box()
        win.page_hero_bar.add(Gtk.Label(label="Hero"))
        win.control_stack = Gtk.Stack()
        win.control_stack.add_named(Gtk.Box(), "quick")
        win.control_stack.add_named(Gtk.Box(), "wallpapers")
        box.pack_start(win.navigation, False, False, 0)
        box.pack_start(win.page_hero_bar, False, False, 0)
        box.pack_start(win.control_stack, True, True, 0)
        win.add(box)

        try:
            # 1. Mimic Mod+Ctrl+T: select 'wallpapers' BEFORE win.show_all()!
            panel_mod.Panel.select_control_tab(win, "wallpapers", focus=False)
            win.show_all()
            self.assertFalse(win.navigation.get_visible())
            self.assertFalse(win.page_hero_bar.get_visible())

            # 2. Click '← Control Center' (select 'quick'): every sidebar row must become visible!
            panel_mod.Panel.select_control_tab(win, "quick", focus=False)
            self.assertTrue(win.navigation.get_visible())
            self.assertTrue(win.navigation.list.get_visible())
            self.assertTrue(all(row.get_visible() for row in win.navigation.rows.values()))
            self.assertFalse(win.navigation.empty.get_visible())
            self.assertTrue(win.page_hero_bar.get_visible())
        finally:
            win.destroy()

    def test_playlist_configure_popover_shows_scrolled_wrapper_and_controls(self):
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import GLib, Gtk
        import wallpaper_controls

        fake_panel = type("P", (), {
            "alive": True,
            "pending": set(),
            "work": lambda *a, **k: None,
            "feedback": lambda *a, **k: None,
            "select_control_tab": lambda *a, **k: None,
        })()
        win = Gtk.Window()
        try:
            view = wallpaper_controls.WallpaperControls(fake_panel)
            win.add(view)
            win.show_all()

            # 1. Popover shows cleanly with both structured tabs and always-visible Save footer
            view._open_playlist_popover("settings")
            child = view.playlist_popover.get_child()
            self.assertIsNotNone(child)
            self.assertTrue(child.get_visible())
            self.assertTrue(view.playlist_page.get_visible())
            self.assertTrue(view.playlist_save.get_visible())
            self.assertTrue(view.playlist_enabled.get_visible())
            self.assertEqual(view.playlist_stack.get_visible_child_name(), "settings")

            view._open_playlist_popover("items")
            self.assertEqual(view.playlist_stack.get_visible_child_name(), "items")
            self.assertTrue(view.preferences.entries.get_visible())

            # 2. One-click Add All & Clear All with auto_save + bounded popover height for 100 items
            saved_notices = []
            view.save_playlist = lambda *, notice=None: saved_notices.append(notice)
            fake_items = {}
            for i in range(100):
                p = f"/tmp/fake_wp_{i}.mp4"
                row = Gtk.ListBoxRow()
                fake_items[p] = {"item": {"path": p, "title": f"WP {i}", "type": "video"}, "list": row}
            view.items = fake_items
            view.matches = lambda _row: True

            view.playlist_clear(auto_save=False)
            self.assertFalse(view.film_clear_btn.get_sensitive())
            view.playlist_add_all(auto_save=True)
            self.assertEqual(len(view.playlist_items), 100)
            self.assertEqual(len(saved_notices), 1)
            self.assertTrue(view.film_clear_btn.get_sensitive())
            # Bounded inner scroll keeps popover height compact even with 100 items
            _, nat = view.playlist_page.get_preferred_size()
            self.assertLess(nat.height, 600)

            view.playlist_clear(auto_save=True)
            self.assertEqual(len(view.playlist_items), 0)
            self.assertEqual(len(saved_notices), 2)
            self.assertFalse(view.film_clear_btn.get_sensitive())
        finally:
            for src in tuple(fake_panel.pending):
                GLib.source_remove(src)
            fake_panel.pending.clear()
            win.destroy()


if __name__ == "__main__":
    unittest.main()
