"""Linux-native Wallpaper Engine browser and playback controller embedded in Selandia Control Center.

Layout mirrors Wallpaper Engine directly (with Windows-only features stripped):
- Top bar: ← Control Center | Installed / Discover / Workshop / Settings | Displays / Open / Pause / Steam Auth
- Installed view: Collapsible Left FilterSidebar | Center Cover Wall (overlay titles, ★ favorites,
  card size S/M/L, right-click menu) | Right Inspector (animated GIF preview, alignment, audio/speed,
  dynamic Scene custom properties, clickable tags, Steam Workshop comments)
- Bottom collapsible Playlist Filmstrip: fixed-height horizontal real-thumbnail strip + settings popover
"""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango

from control_widgets import pack, style
from i18n import tr
import steam_auth_dialog
import steam_workshop as sw
from system_controls import button, text
import wallpaper as backend
import wallpaper_options
from wallpaper_filters_ui import FilterSidebar
from wallpaper_inspector_ui import WallpaperInspectorPanel
from wallpaper_preferences import Preferences
from wallpaper_settings_ui import WallpaperDisplaysView, WallpaperSettingsView
from wallpaper_workshop_ui import CommentsPanel, WorkshopBrowser, _kind_badge

CARD_SIZES = {"small": (160, 90), "medium": (208, 117), "large": (264, 148)}
PREVIEW_W, PREVIEW_H = 296, 166
FILM_W, FILM_H = 96, 54


def _load_preview_visual(path, width: int, height: int):
    """Return ('anim', PixbufAnimation) scaled to fit (width, height) for animated GIFs, else ('pixbuf', Pixbuf)."""
    p = Path(path)
    if p.suffix.lower() == ".gif":
        try:
            loader = GdkPixbuf.PixbufLoader()
            def _on_size(ldr, orig_w, orig_h):
                if orig_w > 0 and orig_h > 0 and (orig_w > width or orig_h > height):
                    scale = min(width / orig_w, height / orig_h)
                    ldr.set_size(max(1, round(orig_w * scale)), max(1, round(orig_h * scale)))
            loader.connect("size-prepared", _on_size)
            loader.write(p.read_bytes())
            loader.close()
            anim = loader.get_animation()
            if anim and not anim.is_static_image():
                return "anim", anim
        except Exception:
            pass
    return "pixbuf", backend.pixbuf(p, width, height)


class WallpaperControls(Gtk.Box):
    def __init__(self, panel):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.panel = panel
        self.busy = self.loaded = False
        self._page_visible = False
        self._current_refresh_pending = False
        self._selected_preview_pending = False
        self._folder_refresh_pending = False
        self.selected = None
        self.selected_remote = None
        self.active_path = ""
        self.serial = 0
        self.current_serial = 0
        self.props_serial = 0
        self.film_serial = 0
        self.catalog = {}
        self.items = {}
        self.thumbnail_queue = []
        self.thumbnail_lru = []
        self.max_thumbnails = 72
        self.thumbnail_running = 0
        self.thumbnail_source = None
        self._download_watch_source = None
        self._pending_downloads: set[str] = set()
        self._audio_timer = None
        self._scene_prop_widgets: dict[str, tuple[str, Gtk.Widget]] = {}
        self.generation = 0
        self.selecting = False
        self._programmatic_select = False
        self.stage_mode = "installed"
        self.sort_mode = "title"
        self.sort_desc = False
        self.card_size_key = "medium"
        self.single_click_apply = False
        initial_settings = backend.load_settings()
        self.favorites: set[str] = set(initial_settings.get("favorites") or [])
        self.paused: bool = bool(initial_settings.get("paused", False))
        self.current_preview_size = (56, 32)

        # ---- 1. Top Wallpaper Engine 1:1 Navigation Bar ----
        header = pack(self, Gtk.Box(spacing=8))
        header.set_vexpand(False)
        style(header, "wp-studio-header")

        back_btn = pack(header, button(tr("← Control", "← 控制中心"), self._exit_to_control))
        style(back_btn, "small-button")

        nav_seg = pack(header, Gtk.Box(spacing=2))
        style(nav_seg, "omni-segmented")
        self.stage_buttons: dict[str, Gtk.ToggleButton] = {}
        for key, label_txt in (
            ("installed", tr("Installed", "已安装")),
            ("discover", tr("Discover", "发现")),
            ("workshop", tr("Workshop", "创意工坊")),
            ("settings", tr("Settings", "设置")),
        ):
            tb = pack(nav_seg, Gtk.ToggleButton(label=label_txt))
            tb.connect("clicked", lambda _b, k=key: self.set_stage(k))
            self.stage_buttons[key] = tb

        # Compact "Now Playing" pill
        now_box = pack(header, Gtk.Box(spacing=6), True)
        style(now_box, "wp-now-pill")
        self.current_thumbnail = pack(now_box, Gtk.Image())
        self.current_thumbnail.set_size_request(*self.current_preview_size)
        self.current_description = pack(now_box, Gtk.Label(label=tr("Reading…", "读取中…"), xalign=0), True)
        self.current_description.set_line_wrap(False)
        self.current_description.set_ellipsize(Pango.EllipsizeMode.END)
        self.current_description.set_max_width_chars(24)

        # Right-side Wallpaper Engine classic tools: Displays | Open | Pause/Resume | Steam Auth
        tools_box = pack(header, Gtk.Box(spacing=4))
        self.displays_btn = pack(tools_box, Gtk.ToggleButton(label=tr("Displays", "显示器")))
        style(self.displays_btn, "small-button")
        self.displays_btn.connect("clicked", lambda b: self.set_stage("displays" if b.get_active() else "installed"))
        open_btn = pack(tools_box, button(tr("Open", "打开壁纸"), lambda: self.choose(False)))
        style(open_btn, "small-button")
        self.pause_btn = pack(tools_box, button(self._pause_label(), self.toggle_pause))
        style(self.pause_btn, "small-button")
        self.steam_auth_btn = pack(tools_box, button(tr("Sign in Steam", "登录 Steam"), self.on_steam_auth_clicked))
        style(self.steam_auth_btn, "wp-steam-btn")
        self.steam_logout_btn = pack(tools_box, button(tr("Out", "退出"), self.on_steam_signout))
        style(self.steam_logout_btn, "small-button")
        self.steam_logout_btn.set_no_show_all(True)
        self.steam_logout_btn.hide()

        # ---- 2. Main Area: Stage Stack + Right Inspector (hidden on Settings/Displays) ----
        self.installed_shell = Gtk.Box(spacing=8)
        self.filter_sidebar = FilterSidebar(self)
        pack(self.installed_shell, self.filter_sidebar)
        self.library = pack(self.installed_shell, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6), True)

        self.workshop_browser = WorkshopBrowser(self)
        self.settings_view = WallpaperSettingsView(self)
        self.displays_view = WallpaperDisplaysView(self)

        self.stage_stack = Gtk.Stack()
        self.stage_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stage_stack.set_transition_duration(100)
        self.stage_stack.add_named(self.installed_shell, "installed")
        self.stage_stack.add_named(self.workshop_browser.discover_view, "discover")
        self.stage_stack.add_named(self.workshop_browser.workshop_view, "workshop")
        self.stage_stack.add_named(self.settings_view, "settings")
        self.stage_stack.add_named(self.displays_view, "displays")

        # Right-hand 1:1 Inspector
        self.inspector_root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.inspector_root.set_size_request(336, -1)
        style(self.inspector_root, "wp-inspector")
        self.playback = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.playlist_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.playlist_page.set_border_width(12)
        self.comments_panel = CommentsPanel(self)

        preview_frame = pack(self.inspector_root, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4))
        style(preview_frame, "wp-preview-frame")
        self.image = pack(preview_frame, Gtk.Image())
        self.image.set_size_request(PREVIEW_W, PREVIEW_H)

        title_row = pack(preview_frame, Gtk.Box(spacing=6))
        self.description = pack(title_row, Gtk.Label(label=tr("Select a wallpaper", "点击壁纸查看预览与属性"), xalign=0), True)
        self.description.set_line_wrap(True)
        self.description.set_max_width_chars(28)
        style(self.description, "wp-card-title")
        self.insp_fav_btn = pack(title_row, button("☆", self.on_inspector_favorite))
        self.insp_fav_btn.set_valign(Gtk.Align.START)
        style(self.insp_fav_btn, "wp-fav-btn")

        self.inspector_meta = pack(preview_frame, Gtk.Label(label="", xalign=0))
        self.inspector_meta.set_line_wrap(True)
        self.inspector_meta.set_max_width_chars(34)
        style(self.inspector_meta, "wp-card-meta")

        # Primary & secondary context action rows
        act_row1 = pack(self.inspector_root, Gtk.Box(spacing=6))
        self.live_button = pack(act_row1, button(tr("Apply wallpaper", "立即应用"), self.on_primary_action), True)
        style(self.live_button, "accent-button")
        self.preview_button = pack(act_row1, button(tr("Static", "静态"), lambda: self.apply("preview")))
        style(self.preview_button, "small-button")

        act_row2 = pack(self.inspector_root, Gtk.Box(spacing=4))
        self.open_folder_btn = pack(act_row2, button(tr("Open folder", "打开目录"), self.on_open_folder), True)
        style(self.open_folder_btn, "small-button")
        self.open_ws_page_btn = pack(act_row2, button(tr("Workshop ↗", "工坊页 ↗"), self.on_open_workshop_page), True)
        style(self.open_ws_page_btn, "small-button")
        self.unsub_btn = pack(act_row2, button(tr("Unsub", "退订"), self.on_unsubscribe_clicked))
        style(self.unsub_btn, "small-button")
        style(self.unsub_btn, "power-button")
        self.unsub_btn.set_no_show_all(True)
        self.unsub_btn.hide()

        # Inspector Tabs: Properties | Comments
        insp_tabs = pack(self.inspector_root, Gtk.Box(spacing=2))
        style(insp_tabs, "omni-segmented")
        self.inspector_tab_btns: dict[str, Gtk.ToggleButton] = {}
        for key, title_txt in (
            ("properties", tr("Properties & Details", "属性与详情")),
            ("comments", tr("Comments", "社区评论")),
        ):
            tb = pack(insp_tabs, Gtk.ToggleButton(label=title_txt), True)
            tb.connect("clicked", lambda _b, k=key: self.set_inspector_tab(k))
            self.inspector_tab_btns[key] = tb

        prop_scroll = Gtk.ScrolledWindow()
        prop_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        prop_scroll.set_shadow_type(Gtk.ShadowType.NONE)
        prop_scroll.set_propagate_natural_width(False)
        prop_scroll.add(self.playback)

        self.inspector_stack = Gtk.Stack()
        self.inspector_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.inspector_stack.set_transition_duration(80)
        self.inspector_stack.add_named(prop_scroll, "properties")
        self.inspector_stack.add_named(self.comments_panel, "comments")
        pack(self.inspector_root, self.inspector_stack, True)

        self.details = self.inspector_root
        self.details_scroll = prop_scroll

        body_row = pack(self, Gtk.Box(spacing=8), True)
        pack(body_row, self.stage_stack, True)
        pack(body_row, self.inspector_root)

        # ---- 3. Installed Library Top Toolbar & Cover Wall ----
        toolbar = pack(self.library, Gtk.Box(spacing=6))
        self.filter_toggle_btn = pack(toolbar, Gtk.ToggleButton(label=tr("☰ Filters", "☰ 筛选")))
        self.filter_toggle_btn.set_active(True)
        style(self.filter_toggle_btn, "small-button")
        self.filter_toggle_btn.connect("toggled", self._on_filter_sidebar_toggled)

        self.search = pack(toolbar, Gtk.SearchEntry(), True)
        self.search.set_placeholder_text(tr("Search installed wallpapers…", "搜索已安装壁纸、标签或 ID…"))
        self.search.connect("search-changed", self.filter_changed)

        self.sort_combo = pack(toolbar, Gtk.ComboBoxText())
        for k, label_txt in (
            ("title", tr("Name", "名称")),
            ("newest", tr("Recently Added", "最新添加")),
            ("size", tr("File Size", "文件大小")),
            ("type", tr("Type", "类型")),
        ):
            self.sort_combo.append(k, label_txt)
        self.sort_combo.set_active_id("title")
        self.sort_combo.connect("changed", self._on_sort_changed)

        self.sort_dir_btn = pack(toolbar, button("↑", self._toggle_sort_dir))
        style(self.sort_dir_btn, "small-button")
        self.sort_dir_btn.set_tooltip_text(tr("Ascending / Descending", "切换升序 / 降序"))

        self.size_combo = pack(toolbar, Gtk.ComboBoxText())
        for k, label_txt in (("small", tr("Small", "小封面")), ("medium", tr("Medium", "中封面")), ("large", tr("Large", "大封面"))):
            self.size_combo.append(k, label_txt)
        self.size_combo.set_active_id("medium")
        self.size_combo.connect("changed", self._on_card_size_changed)

        views = pack(toolbar, Gtk.Box(spacing=2))
        style(views, "omni-segmented")
        self.view_buttons = {}
        self.view_mode = "grid"
        for mode, title_txt in (("grid", tr("Grid", "网格")), ("list", tr("List", "列表"))):
            toggle = pack(views, Gtk.ToggleButton(label=title_txt))
            self.view_buttons[mode] = toggle
            toggle.connect("clicked", lambda _button, value=mode: self.set_view(value))

        sub_bar = pack(self.library, Gtk.Box(spacing=8))
        self.single_click_check = pack(sub_bar, Gtk.CheckButton(label=tr("Single-click applies", "单击即应用")))
        self.single_click_check.connect("toggled", lambda w: setattr(self, "single_click_apply", w.get_active()))
        self.lib_count_lbl = pack(sub_bar, Gtk.Label(label="", xalign=0), True)
        self.lib_count_lbl.set_line_wrap(False)
        style(self.lib_count_lbl, "hint")
        for title_txt, cb in ((tr("+ Folder", "+ 目录"), lambda: self.choose(True)), (tr("Rescan", "重新扫描"), self.refresh)):
            b = pack(sub_bar, button(title_txt, cb))
            style(b, "small-button")

        self.list = Gtk.ListBox()
        style(self.list, "wallpaper-list")
        self.list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.list.set_activate_on_single_click(False)
        self.list.set_filter_func(lambda row: self.matches(row))
        self.list.connect("row-selected", self.select)
        self.list.connect("row-activated", lambda _lb, row: self._activate_item(row))

        self.grid = Gtk.FlowBox()
        style(self.grid, "wallpaper-grid")
        self.grid.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.grid.set_activate_on_single_click(False)
        self.grid.set_min_children_per_line(2)
        self.grid.set_max_children_per_line(7)
        self.grid.set_column_spacing(8)
        self.grid.set_row_spacing(8)
        self.grid.set_homogeneous(True)
        self.grid.set_filter_func(lambda child: self.matches(child))
        self.grid.connect("selected-children-changed", lambda grid: self.select(grid, next(iter(grid.get_selected_children()), None)))
        self.grid.connect("child-activated", lambda _grid, child: self._activate_item(child))

        self.views = Gtk.Stack()
        self.views.set_hhomogeneous(False)
        self.views.set_vhomogeneous(False)
        self.views.add_named(self.list, "list")
        self.views.add_named(self.grid, "grid")
        scroll = pack(self.library, Gtk.ScrolledWindow(), True)
        self.scroll = scroll
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_overlay_scrolling(False)
        scroll.set_shadow_type(Gtk.ShadowType.NONE)
        scroll.set_min_content_height(180)
        scroll.set_vexpand(True)
        scroll.set_propagate_natural_height(False)
        scroll.add(self.views)
        scroll.get_vadjustment().connect("value-changed", lambda *_: self.request_thumbnails())
        self.grid.connect("size-allocate", lambda *_: self.request_thumbnails())
        self.list.connect("size-allocate", lambda *_: self.request_thumbnails())
        self.grid.connect("map", lambda *_: self.request_thumbnails())
        self.list.connect("map", lambda *_: self.request_thumbnails())
        self.set_view("grid")

        # ---- 4. Right Inspector Properties & Presets (1:1 Windows Wallpaper Engine, zero duplication) ----
        self.inspector_panel = pack(self.playback, WallpaperInspectorPanel(self, initial_settings), True)
        self.audio_mute = self.inspector_panel.audio_mute
        self.audio_volume = self.inspector_panel.audio_volume
        self.scene_props_box = self.inspector_panel.scene_props_box
        self.audio_notice = text("", "hint")

        # Compatibility assets entry (also editable in Settings -> General)
        self.assets = Gtk.Entry()
        self.assets.set_no_show_all(True)
        self.assets.hide()
        pack(self.playback, self.assets)
        self.installation_help = pack(self.playback, text("", "hint"))
        self.installation_help.set_selectable(True)
        self.installation_help.set_no_show_all(True)

        # ---- 5. Playlist Manager Popover + Bottom Real-Thumbnail Filmstrip ----
        self.build_playlist(initial_settings["playlist"])
        self.preferences = Preferences(self)
        self.settings_view.attach_transition_controls(self.preferences)

        self.playlist_popover = Gtk.Popover()
        style(self.playlist_popover, "control-popover")
        self.playlist_popover.add(self.playlist_page)

        # Fixed-height bottom Playlist Filmstrip (1:1 Wallpaper Engine bottom bar, NEVER changes window size!)
        self.film_wrap = pack(self, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4))
        self.film_wrap.set_vexpand(False)
        style(self.film_wrap, "wp-filmstrip")

        film_top = pack(self.film_wrap, Gtk.Box(spacing=6))
        film_top.set_size_request(-1, 30)
        self.film_collapse_btn = pack(film_top, Gtk.ToggleButton(label=tr("▾ Playlist", "▾ 播放集")))
        self.film_collapse_btn.set_active(True)
        style(self.film_collapse_btn, "small-button")
        self.film_collapse_btn.connect("toggled", self._on_film_toggled)

        self.film_rotate_check = pack(film_top, Gtk.CheckButton(label=tr("Rotate", "自动轮播")))
        self.film_rotate_check.set_active(bool(initial_settings["playlist"].get("enabled", False)))
        self.film_rotate_check.connect("toggled", self._on_quick_rotate_toggled)

        for lbl_txt, tip, cb in (
            ("◀", tr("Previous wallpaper in playlist", "切换至播放集上一张壁纸"), lambda: self.playlist_step(-1)),
            ("▶", tr("Next wallpaper in playlist", "切换至播放集下一张壁纸"), lambda: self.playlist_step(1)),
            (tr("+ Add", "+ 加入"), tr("Add selected wallpaper to playlist and save", "将当前选中壁纸加入播放集并保存"), lambda: self.playlist_add(auto_save=True)),
        ):
            b = pack(film_top, button(lbl_txt, cb))
            b.set_tooltip_text(tip)
            style(b, "small-button")
            self.playlist_buttons.append(b)

        self.film_add_all_btn = pack(film_top, button(tr("+ Add All", "+ 全选加入"), lambda: self.playlist_add_all(auto_save=True)))
        self.film_add_all_btn.set_tooltip_text(tr("Add all currently listed wallpapers to playlist and save", "将当前列表中的全部壁纸一键加入播放集并保存"))
        style(self.film_add_all_btn, "small-button")
        self.playlist_buttons.append(self.film_add_all_btn)

        self.film_clear_btn = pack(film_top, button(tr("Clear All", "清空全部"), lambda: self.playlist_clear(auto_save=True)))
        self.film_clear_btn.set_tooltip_text(tr("Remove all wallpapers from this playlist and save", "一键移除当前播放集中的全部壁纸并保存"))
        style(self.film_clear_btn, "small-button")
        self.playlist_buttons.append(self.film_clear_btn)

        self.film_cfg_btn = pack(film_top, button(tr("⚙ Settings", "⚙ 播放集设置"), self._open_playlist_popover))
        self.film_cfg_btn.set_tooltip_text(tr("Configure rotation schedule, playlist profiles and entry order", "配置轮播间隔、管理多个播放集及调整条目顺序"))
        style(self.film_cfg_btn, "small-button")
        self.playlist_popover.set_relative_to(self.film_cfg_btn)

        self.notice = pack(film_top, Gtk.Label(label="", xalign=1), True)
        self.notice.set_line_wrap(False)
        self.notice.set_ellipsize(Pango.EllipsizeMode.END)
        self.notice.set_max_width_chars(44)
        style(self.notice, "hint")

        self.film_items_box = Gtk.Box(spacing=6)
        self.film_items_box.set_valign(Gtk.Align.CENTER)
        self.film_scroll = pack(self.film_wrap, Gtk.ScrolledWindow())
        self.film_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        self.film_scroll.set_shadow_type(Gtk.ShadowType.NONE)
        self.film_scroll.set_propagate_natural_width(False)
        self.film_scroll.set_propagate_natural_height(False)
        self.film_scroll.set_size_request(-1, FILM_H + 28)
        self.film_scroll.set_min_content_height(FILM_H + 26)
        self.film_scroll.add(self.film_items_box)

        self.set_stage("installed")
        self.set_inspector_tab("properties")
        self.render_playlist()
        self._refresh_steam_auth_ui()
        self.availability()
        self.connect("map", lambda *_: self.refresh() if not self.loaded else None)
        self.connect("destroy", self.cleanup)
        self.refresh_current()

    # ------------------------------------------------------------------
    # Navigation, Pause, Filter Sidebar & Card Size
    # ------------------------------------------------------------------
    def _exit_to_control(self) -> None:
        if hasattr(self.panel, "select_control_tab"):
            self.panel.select_control_tab("quick")

    def _pause_label(self) -> str:
        return tr("▶ Resume", "▶ 恢复壁纸") if self.paused else tr("⏸ Pause", "⏸ 暂停壁纸")

    def toggle_pause(self) -> None:
        if self.busy:
            return
        target = not self.paused
        self.busy = True
        self.availability()
        def done(val):
            self.paused = bool(val)
            self.busy = False
            self.pause_btn.set_label(self._pause_label())
            self.availability()
            self.notice.set_text(tr("Wallpaper paused.", "壁纸已暂停。") if self.paused else tr("Wallpaper resumed.", "壁纸已恢复播放。"))
        self.panel.work(lambda: backend.set_paused(target), done, self.failed, commit=True)

    def _on_filter_sidebar_toggled(self, btn: Gtk.ToggleButton) -> None:
        show = btn.get_active()
        self.filter_sidebar.set_no_show_all(not show)
        self.filter_sidebar.set_visible(show)

    def _on_film_toggled(self, btn: Gtk.ToggleButton) -> None:
        show = btn.get_active()
        self.film_scroll.set_no_show_all(not show)
        self.film_scroll.set_visible(show)
        n = len(getattr(self, "playlist_items", ()))
        btn.set_label(tr(f"▾ Playlist ({n})", f"▾ 播放集 ({n})") if show else tr(f"▸ Playlist ({n})", f"▸ 播放集 ({n})"))

    def _open_playlist_popover(self, tab: str = "settings") -> None:
        if getattr(self, "playlist_stack", None) is not None and tab in ("settings", "items"):
            self.playlist_stack.set_visible_child_name(tab)
        self.playlist_popover.show_all()
        self.playlist_popover.popup()

    def _on_quick_rotate_toggled(self, check: Gtk.CheckButton) -> None:
        if getattr(self, "_pl_sync_guard", False):
            return
        self.playlist_enabled.set_active(check.get_active())
        self.save_playlist()

    def set_stage(self, key: str) -> None:
        if getattr(self, "_stage_guard", False):
            return
        self._stage_guard = True
        try:
            self.stage_mode = key
            for k, btn in self.stage_buttons.items():
                btn.set_active(k == key)
                ctx = btn.get_style_context()
                (ctx.add_class if k == key else ctx.remove_class)("active")
            self.displays_btn.set_active(key == "displays")
            self.stage_stack.set_visible_child_name(key)
            show_inspector = key in ("installed", "discover", "workshop")
            self.inspector_root.set_no_show_all(not show_inspector)
            self.inspector_root.set_visible(show_inspector)
            self.film_wrap.set_no_show_all(not show_inspector)
            self.film_wrap.set_visible(show_inspector)
        finally:
            self._stage_guard = False
        if key == "discover":
            self.workshop_browser.load_discover()
        elif key == "workshop" and not self.workshop_browser.workshop_loaded:
            self.workshop_browser.load_workshop(page=1)
        elif key == "displays":
            self.displays_view.refresh_outputs()

    def set_inspector_tab(self, key: str) -> None:
        if getattr(self, "_insp_guard", False):
            return
        self._insp_guard = True
        try:
            for k, btn in self.inspector_tab_btns.items():
                btn.set_active(k == key)
                ctx = btn.get_style_context()
                (ctx.add_class if k == key else ctx.remove_class)("active")
            self.inspector_stack.set_visible_child_name(key)
        finally:
            self._insp_guard = False
        if key == "comments":
            wid, creator = self._current_workshop_identity()
            if wid and self.comments_panel.wid != wid:
                self.comments_panel.load(wid, creator, reset=True)

    def _refresh_steam_auth_ui(self) -> None:
        sess = sw.load_session()
        if sess["authenticated"]:
            who = sess["persona"] or sess["steamid"][-6:]
            self.steam_auth_btn.set_label(f"● {who}")
            style(self.steam_auth_btn, "connected")
            self.steam_logout_btn.set_no_show_all(False)
            self.steam_logout_btn.show()
        else:
            local = sw.read_local_steam_account()
            hint = f" ({local['persona']})" if local.get("persona") else ""
            self.steam_auth_btn.set_label(tr(f"Sign in Steam{hint}", f"登录 Steam{hint}"))
            self.steam_auth_btn.get_style_context().remove_class("connected")
            self.steam_logout_btn.hide()

    def prompt_steam_login(self, after=None) -> None:
        def on_ok(session):
            self._refresh_steam_auth_ui()
            self.notice.set_text(tr(f"Signed in as {session.get('persona') or session.get('steamid')}.",
                                    f"已登录 Steam：{session.get('persona') or session.get('steamid')}"))
            if self.workshop_browser.discover_loaded:
                self.workshop_browser.load_discover(force=True)
            if self.workshop_browser.workshop_loaded:
                self.workshop_browser.load_workshop(page=self.workshop_browser.page, force=True)
            if after:
                after()
        steam_auth_dialog.open_steam_login_dialog(self.panel, on_ok)

    def on_steam_auth_clicked(self) -> None:
        self.prompt_steam_login()

    def on_steam_signout(self) -> None:
        sw.clear_session()
        self._refresh_steam_auth_ui()
        self.notice.set_text(tr("Signed out of Steam Community.", "已退出 Steam 社区会话。"))

    # ------------------------------------------------------------------
    # Engine Config, Favorites & Scene Properties
    # ------------------------------------------------------------------
    def apply_engine_config(self, cfg: dict) -> None:
        if self.busy:
            return
        self.busy = True
        self.availability()
        def done(_res):
            self.busy = False
            self.availability()
            self.notice.set_text(tr("Performance settings applied!", "性能与引擎设置已实时生效！"))
        self.panel.work(lambda: backend.configure_engine(cfg), done, self.failed, commit=True)

    def _toggle_favorite_path(self, path: str) -> None:
        def done(res):
            self.favorites = set(res["favorites"])
            entry = self.items.get(path)
            if entry and entry.get("fav_btn") is not None:
                self._style_fav_button(entry["fav_btn"], path in self.favorites)
            if self.selected and self.selected["path"] == path:
                self._style_fav_button(self.insp_fav_btn, path in self.favorites)
            if self.filter_sidebar.only_favorites.get_active():
                self.filter_changed()
            self.notice.set_text(tr("Added to favorites ★", "已加入收藏 ★") if res["favorite"] else tr("Removed from favorites.", "已取消收藏。"))
        self.panel.work(lambda: backend.toggle_favorite(path), done, self.failed, commit=True)

    @staticmethod
    def _style_fav_button(btn: Gtk.Button, active: bool) -> None:
        btn.set_label("★" if active else "☆")
        ctx = btn.get_style_context()
        (ctx.add_class if active else ctx.remove_class)("favorited")

    def on_inspector_favorite(self) -> None:
        if self.selected is not None:
            self._toggle_favorite_path(self.selected["path"])
        elif self.selected_remote and self.selected_remote.get("local_path"):
            self._toggle_favorite_path(self.selected_remote["local_path"])

    def _filter_by_tag(self, tag: str) -> None:
        if self.stage_mode == "installed":
            self.filter_sidebar.select_genre_tag(tag)
        else:
            self.set_stage("workshop")
            self.workshop_browser.ws_search.set_text(tag)
            self.workshop_browser.load_workshop(page=1)

    # ------------------------------------------------------------------
    # Playlist Manager & Real-Thumbnail Filmstrip
    # ------------------------------------------------------------------
    def build_playlist(self, playlist=None):
        playlist = backend.load_settings()["playlist"] if playlist is None else playlist
        self.playlist_items = list(playlist["items"])
        self.playlist_buttons = []
        self.playlist_page.set_size_request(468, -1)

        # Clean header: active playlist selector slot + 2-tab switcher
        self.playlist_header_row = pack(self.playlist_page, Gtk.Box(spacing=8))
        pack(self.playlist_header_row, text(tr("Playlist", "播放集"), "section-title"))
        self.playlist_selector_slot = pack(self.playlist_header_row, Gtk.Box(spacing=6), True)

        self.playlist_stack = Gtk.Stack()
        self.playlist_stack.set_vhomogeneous(False)
        self.playlist_stack.set_transition_type(Gtk.StackTransitionType.NONE)
        switcher = Gtk.StackSwitcher()
        switcher.set_stack(self.playlist_stack)
        switcher.set_halign(Gtk.Align.FILL)
        pack(self.playlist_page, switcher)
        pack(self.playlist_page, self.playlist_stack, True)

        # ---- Tab 1: Rotation schedule + Playlist profiles + Batch actions ----
        self.playlist_settings_tab = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.playlist_stack.add_titled(self.playlist_settings_tab, "settings", tr("Rotation & Profiles", "轮播与配置"))

        rot_card = pack(self.playlist_settings_tab, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        style(rot_card, "wp-prop-card")
        pack(rot_card, text(tr("ROTATION", "轮播规则"), "section-title"))
        self.playlist_enabled = pack(rot_card, Gtk.CheckButton(label=tr("Automatic wallpaper rotation", "自动轮播壁纸")))
        self.playlist_enabled.set_active(playlist["enabled"])

        order_row = pack(rot_card, Gtk.Box(spacing=8))
        pack(order_row, Gtk.Label(label=tr("Order", "播放顺序"), xalign=0), True)
        self.playlist_order = pack(order_row, Gtk.ComboBoxText())
        for key, title in (("sequential", tr("Sequential", "顺序")), ("random", tr("Random (weighted)", "随机（按权重）")), ("shuffle", tr("Shuffle without repeats", "洗牌不重复"))):
            self.playlist_order.append(key, title)
        self.playlist_order.set_active_id(playlist["order"])

        trig_row = pack(rot_card, Gtk.Box(spacing=8))
        pack(trig_row, Gtk.Label(label=tr("Switch when", "切换时机"), xalign=0), True)
        self.playlist_trigger = pack(trig_row, Gtk.ComboBoxText())
        for key, title in (("timer", tr("Timed switching", "定时切换")), ("finished", tr("After playback ends", "播完切换"))):
            self.playlist_trigger.append(key, title)
        self.playlist_trigger.set_active_id(playlist["trigger"])

        timer = pack(rot_card, Gtk.Box(spacing=6))
        pack(timer, Gtk.Label(label=tr("Interval", "切换间隔"), xalign=0), True)
        self.playlist_minutes = pack(timer, Gtk.SpinButton.new_with_range(1, 180, 1))
        self.playlist_minutes.set_value(playlist["minutes"])
        self.playlist_unit = pack(timer, Gtk.ComboBoxText())
        self.playlist_unit.append("seconds", tr("Seconds", "秒"))
        self.playlist_unit.append("minutes", tr("Minutes", "分钟"))
        self.playlist_unit.set_active_id("minutes")
        self.playlist_unit.connect("changed", lambda combo: self.playlist_minutes.set_range(1, 180 if combo.get_active_id() == "minutes" else 10800))
        self.playlist_minutes.set_sensitive(playlist["trigger"] == "timer")
        self.playlist_trigger.connect("changed", lambda combo: self.playlist_minutes.set_sensitive(combo.get_active_id() == "timer"))

        # Profiles card slot (populated by Preferences.build_names)
        self.playlist_profiles_box = pack(self.playlist_settings_tab, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        style(self.playlist_profiles_box, "wp-prop-card")

        # Quick batch actions card
        batch_card = pack(self.playlist_settings_tab, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        style(batch_card, "wp-prop-card")
        pack(batch_card, text(tr("BATCH ACTIONS", "批量操作"), "section-title"))
        batch_row = pack(batch_card, Gtk.Box(spacing=6))
        for title, action in (
            (tr("Add All Listed", "全选加入壁纸"), lambda: self.playlist_add_all(auto_save=True)),
            (tr("Remove Selected", "移出选中"), lambda: self.playlist_remove(auto_save=True)),
            (tr("Clear All", "一键清空"), lambda: self.playlist_clear(auto_save=True)),
        ):
            b = pack(batch_row, button(title, action), True)
            style(b, "small-button")
            self.playlist_buttons.append(b)

        # ---- Tab 2: Queue & Entry Order (populated by Preferences.build_editor) ----
        self.playlist_entries_tab = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.playlist_stack.add_titled(self.playlist_entries_tab, "items", tr("Queue & Order", "管理条目"))

        # ---- Sticky Footer: Status + Save Button (always visible!) ----
        footer = pack(self.playlist_page, Gtk.Box(spacing=8))
        self.playlist_summary = pack(footer, text("", "hint"), True)
        self.playlist_summary.set_line_wrap(False)
        self.playlist_summary.set_ellipsize(Pango.EllipsizeMode.END)
        self.playlist_summary.set_max_width_chars(30)
        self.playlist_save = pack(footer, button(tr("Save & Apply", "保存并应用"), self.save_playlist))
        style(self.playlist_save, "accent-button")
        self.playlist_buttons.append(self.playlist_save)

    def render_playlist(self):
        titles = [self.items[item["path"]]["item"]["title"] if item["path"] in self.items else
                  backend.Path(item["path"]).name for item in self.playlist_items]
        if titles:
            rot_lbl = tr("rotation on", "轮播已开启") if self.playlist_enabled.get_active() else tr("rotation off", "未开启轮播")
            self.playlist_summary.set_text(tr(f"{len(titles)} items · {rot_lbl}", f"共 {len(titles)} 项 · {rot_lbl}"))
        else:
            self.playlist_summary.set_text(tr("Playlist empty", "播放集为空"))
        if getattr(self, "preferences", None):
            self.preferences.render()
        if getattr(self, "film_clear_btn", None) is not None:
            self.film_clear_btn.set_sensitive(bool(self.playlist_items) and not self.busy)
        if getattr(self, "film_items_box", None) is None:
            return
        self._pl_sync_guard = True
        try:
            self.film_rotate_check.set_active(self.playlist_enabled.get_active())
        finally:
            self._pl_sync_guard = False
        self.film_collapse_btn.set_label(
            (tr(f"▾ Playlist ({len(titles)})", f"▾ 播放集 ({len(titles)})")
             if self.film_collapse_btn.get_active() else
             tr(f"▸ Playlist ({len(titles)})", f"▸ 播放集 ({len(titles)})"))
        )
        self.film_serial += 1
        fserial = self.film_serial
        for child in self.film_items_box.get_children():
            child.destroy()
        if not self.playlist_items:
            empty = pack(self.film_items_box, Gtk.Label(label=tr("Playlist empty — click '+ Add', '+ Add All', or right-click any wallpaper.", "播放集为空 — 点击「+ 加入」、「+ 全选加入」或右键任意壁纸即可添加"), xalign=0))
            empty.set_line_wrap(False)
            style(empty, "hint")
            self.film_items_box.show_all()
            return
        film_targets = []
        for idx, entry in enumerate(self.playlist_items[:24]):
            path = entry["path"]
            name = titles[idx]
            tile = Gtk.Overlay()
            tile.set_size_request(FILM_W + 4, FILM_H + 18)
            tile.set_valign(Gtk.Align.CENTER)
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            img = pack(inner, Gtk.Image())
            img.set_size_request(FILM_W, FILM_H)
            img.set_from_icon_name("image-x-generic-symbolic", Gtk.IconSize.LARGE_TOOLBAR)
            lbl = pack(inner, Gtk.Label(label=name, xalign=0.5))
            lbl.set_line_wrap(False)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            lbl.set_max_width_chars(12)
            style(lbl, "wp-film-label")

            main_btn = Gtk.Button()
            style(main_btn, "wp-film-tile")
            main_btn.add(inner)
            main_btn.set_tooltip_text(name)
            main_btn.connect("clicked", lambda _b, p=path: self._quick_apply_path(p))
            tile.add(main_btn)

            rm_btn = button("×", lambda p=path: self._remove_from_playlist(p, auto_save=True))
            style(rm_btn, "wp-film-rm")
            rm_btn.set_halign(Gtk.Align.END)
            rm_btn.set_valign(Gtk.Align.START)
            tile.add_overlay(rm_btn)
            pack(self.film_items_box, tile)
            film_targets.append((path, self.items[path]["item"] if path in self.items else None, img))
        overflow = len(self.playlist_items) - 24
        if overflow > 0:
            more_btn = pack(
                self.film_items_box,
                button(tr(f"+{overflow} more\nManage", f"其余 +{overflow} 项\n查看管理"), lambda: self._open_playlist_popover("items")),
            )
            more_btn.set_valign(Gtk.Align.CENTER)
            more_btn.set_size_request(96, FILM_H + 12)
            style(more_btn, "small-button")
        self.film_items_box.show_all()

        # Batch-load all filmstrip thumbnails in a single worker thread (no thread storm!)
        if film_targets:
            def load_batch(targets=[(p, it) for p, it, _ in film_targets]):
                out = []
                for p, it in targets:
                    try:
                        desc = it if it is not None else backend.describe(p)
                        pb = backend.pixbuf(backend.preview_image(desc), FILM_W, FILM_H)
                    except Exception:
                        pb = None
                    out.append(pb)
                return out
            def done_batch(pixbufs, widgets=[w for _, _, w in film_targets], s=fserial):
                if s != self.film_serial:
                    return
                for pb, w_img in zip(pixbufs, widgets):
                    if pb is not None and w_img.get_parent() is not None:
                        w_img.set_from_pixbuf(pb)
            self.panel.work(load_batch, done_batch, lambda _e: None)

    def _remove_from_playlist(self, path: str, *, auto_save: bool = False) -> None:
        if self.busy:
            return
        self.playlist_items = [it for it in self.playlist_items if it["path"] != path]
        self.render_playlist()
        if auto_save:
            self.save_playlist(notice=tr("Removed from playlist and saved.", "已从播放集移出并保存。"))

    def _quick_apply_path(self, path: str) -> None:
        if path in self.items:
            self.select(None, self.items[path]["list"])
            self.apply("live")
        else:
            self._apply_local_path(path)

    def playlist_entry(self, item):
        capabilities = self.catalog.get("backends", {})
        live = item["type"] == "image" or (item["type"] == "video" and capabilities.get("mpvpaper")) or (
            item["type"] in ("scene", "web") and capabilities.get("linux-wallpaperengine"))
        return {"path": item["path"], "mode": "live" if live else "preview", "enabled": True, "weight": 1}

    def playlist_add(self, item=None, *, auto_save: bool = False):
        target = item or self.selected
        if target is None and self.selected_remote and self.selected_remote.get("local_path"):
            lp = self.selected_remote["local_path"]
            if lp in self.items:
                target = self.items[lp]["item"]
        if target and not self.busy:
            entry = self.playlist_entry(target)
            already = any(i["path"] == entry["path"] for i in self.playlist_items)
            if not already:
                self.playlist_items.append(entry)
            self.render_playlist()
            if auto_save:
                if already:
                    self.notice.set_text(tr("Already in playlist.", "该壁纸已在播放集中。"))
                else:
                    self.save_playlist(notice=tr("Added to playlist and saved.", "已加入播放集并保存。"))
            else:
                self.notice.set_text(tr("Added to playlist.", "已加入播放集。"))

    def playlist_add_all(self, *, auto_save: bool = False):
        if self.busy:
            return
        matching = [entry["item"] for entry in self.items.values() if self.matches(entry["list"])]
        if not matching:
            self.notice.set_text(tr("No matching wallpapers to add.", "当前列表没有可加入的壁纸。"))
            return
        existing = {it["path"] for it in self.playlist_items}
        added = 0
        capped = False
        for item in matching:
            if item["path"] not in existing:
                if len(self.playlist_items) >= 1000:
                    capped = True
                    break
                self.playlist_items.append(self.playlist_entry(item))
                existing.add(item["path"])
                added += 1
        self.render_playlist()
        if added == 0:
            self.notice.set_text(
                tr("Playlist reached the 1000-item limit.", "播放集已达 1000 项上限。")
                if capped else
                tr("All listed wallpapers are already in the playlist.", "当前列表中的全部壁纸均已在播放集中。")
            )
            return
        msg = tr(f"Added {added} wallpapers to playlist (total {len(self.playlist_items)}).",
                 f"已全选加入 {added} 张壁纸（播放集共 {len(self.playlist_items)} 项）。")
        if capped:
            msg += tr(" Reached 1000-item limit.", " 已达 1000 项上限。")
        if auto_save:
            self.save_playlist(notice=msg)
        else:
            self.notice.set_text(msg)

    def playlist_remove(self, *, auto_save: bool = False):
        if self.selected and not self.busy:
            before = len(self.playlist_items)
            self.playlist_items = [item for item in self.playlist_items if item["path"] != self.selected["path"]]
            self.render_playlist()
            if auto_save and len(self.playlist_items) != before:
                self.save_playlist(notice=tr("Removed selected wallpaper and saved.", "已移出所选壁纸并保存。"))

    def playlist_filtered(self, *, auto_save: bool = False):
        if not self.busy:
            self.playlist_items = [self.playlist_entry(entry["item"]) for entry in self.items.values()
                                   if self.matches(entry["list"])]
            self.render_playlist()
            if auto_save:
                self.save_playlist(notice=tr(f"Playlist updated with {len(self.playlist_items)} wallpapers.",
                                             f"已将 {len(self.playlist_items)} 张壁纸保存至播放集。"))

    def playlist_clear(self, *, auto_save: bool = False):
        if not self.busy:
            was_empty = not self.playlist_items
            self.playlist_items = []
            self.render_playlist()
            if auto_save and not was_empty:
                self.save_playlist(notice=tr("Cleared all wallpapers from playlist.", "已一键清空播放集中的全部壁纸并保存。"))
            elif was_empty:
                self.notice.set_text(tr("Playlist is already empty.", "播放集已经是空的。"))

    def save_playlist(self, *, notice: str | None = None):
        if self.busy:
            return
        self.preferences.store()
        value = self.preferences.snapshot()
        registry = backend.wallpaper_playlist.with_current(self.preferences.registry, value)
        expected_registry = self.preferences.saved_registry
        self.busy = True
        self.availability()
        def done(_playlist):
            self.preferences.registry = registry
            self.preferences.saved_registry = registry
            self.busy = False
            self.availability()
            self.notice.set_text(notice or tr("Playlist saved!", "播放集已保存生效！"))
            self.refresh_current()
        self.panel.work(lambda: backend.configure_playlist(value, registry=registry, expected_registry=expected_registry), done, self.failed, commit=True)

    def playlist_step(self, direction):
        if self.busy:
            return
        self.busy = True
        self.availability()
        def done(result):
            self.busy = False
            self.availability()
            self.notice.set_text(tr("Wallpaper switched.", "壁纸已切换。") if result else tr("Playlist is empty.", "播放集为空。"))
            if result:
                self.panel.get_application().reload_theme()
            self.refresh_current()
        self.panel.work(lambda: backend.playlist_step(direction), done, self.failed, commit=True)

    # ------------------------------------------------------------------
    # Current Active Wallpaper Header & Lifecycle
    # ------------------------------------------------------------------
    def refresh_current(self, *, force=False):
        if not force and not getattr(self, "_page_visible", False):
            self._current_refresh_pending = True
            return
        self._current_refresh_pending = False
        self.current_serial += 1
        serial = self.current_serial
        def read():
            st = backend.load_settings()
            selection = st["selection"]
            if not selection:
                return None, backend.pixbuf(backend.current_image(), *self.current_preview_size), st
            try:
                item = backend.describe(selection["path"])
                image = backend.pixbuf(backend.preview_image(item), *self.current_preview_size)
            except (OSError, ValueError, backend.subprocess.SubprocessError):
                item = {"title": backend.Path(selection["path"]).name, "type": "unavailable", "path": selection["path"]}
                image = backend.pixbuf(backend.current_image(), *self.current_preview_size)
            return (item, selection["mode"]), image, st
        def done(result):
            if serial != self.current_serial:
                return
            info, image, st = result
            self.paused = bool(st.get("paused", False))
            self.pause_btn.set_label(self._pause_label())
            self.favorites = set(st.get("favorites") or [])
            self.current_thumbnail.set_from_pixbuf(image)
            if not info:
                self.active_path = ""
                self.current_description.set_text(tr("Default wallpaper", "默认壁纸"))
            else:
                item, _mode = info
                self.active_path = item.get("path", "")
                kinds = {"image": tr("Image", "图片"), "video": tr("Video", "视频"),
                         "scene": tr("Scene", "场景"), "web": tr("Web", "网页")}
                self.current_description.set_text(f"{item['title']} · {kinds.get(item['type'], '')}")
            self.current_description.set_tooltip_text(self.current_description.get_text())
            self._update_active_badges()
        self.panel.work(read, done, lambda error: self.current_description.set_text(str(error)))

    def _update_active_badges(self) -> None:
        for path, entry in self.items.items():
            badge = entry.get("active_badge")
            if badge is not None:
                is_active = bool(self.active_path and path == self.active_path)
                badge.set_no_show_all(not is_active)
                (badge.show if is_active else badge.hide)()

    def _activate_item(self, row):
        if row is not None:
            self.select(None, row)
            if self.live_button.get_sensitive():
                self.apply("live")
            elif self.preview_button.get_sensitive():
                self.apply("preview")

    def _evict_thumbnails(self, *, keep: int = 0):
        while len(self.thumbnail_lru) > keep:
            path = self.thumbnail_lru.pop(0)
            entry = self.items.get(path)
            if entry is None:
                continue
            entry["loaded"] = False
            entry["grid_image"].clear()
            entry["list_image"].clear()

    def suspend(self):
        self._page_visible = False
        self._thumbnail_suspended = True
        if self.thumbnail_source is not None:
            if self.thumbnail_source in self.panel.pending:
                GLib.source_remove(self.thumbnail_source)
            self.panel.pending.discard(self.thumbnail_source)
            self.thumbnail_source = None
        if self._download_watch_source is not None:
            GLib.source_remove(self._download_watch_source)
            self._download_watch_source = None
        if self._audio_timer is not None:
            GLib.source_remove(self._audio_timer)
            self._audio_timer = None
        for entry in self.thumbnail_queue:
            if not entry["loaded"]:
                entry["queued"] = False
        self.generation += 1
        self.thumbnail_queue.clear()
        self._evict_thumbnails(keep=0)

    def resume(self):
        self._page_visible = True
        self._thumbnail_suspended = False
        self._refresh_steam_auth_ui()
        if self._current_refresh_pending:
            self.refresh_current(force=True)
        if self._selected_preview_pending and self.selected is not None:
            self._selected_preview_pending = False
            self._load_selected_preview(self.selected, self.serial)
        if self._folder_refresh_pending or not self.loaded:
            self._folder_refresh_pending = False
            self.refresh()
        if self.loaded:
            self.request_thumbnails()
        if self._pending_downloads:
            self._ensure_download_watcher()

    def cleanup(self, *_):
        self.suspend()
        self.current_serial += 1
        self.film_serial += 1

    # ------------------------------------------------------------------
    # View Mode, Sorting, Filtering & Right-Click Context Menu
    # ------------------------------------------------------------------
    def set_view(self, mode):
        if getattr(self, "changing_view", False):
            return
        self.changing_view = True
        self.view_mode = mode
        try:
            for value, toggle in self.view_buttons.items():
                toggle.set_active(value == mode)
                ctx = toggle.get_style_context()
                (ctx.add_class if value == mode else ctx.remove_class)("active")
            self.views.set_visible_child_name(mode)
        finally:
            self.changing_view = False
        self.request_thumbnails()

    def _on_sort_changed(self, combo):
        self.sort_mode = combo.get_active_id() or "title"
        if self.loaded and self.catalog.get("items"):
            self._repopulate_items(self.catalog["items"])

    def _toggle_sort_dir(self):
        self.sort_desc = not self.sort_desc
        self.sort_dir_btn.set_label("↓" if self.sort_desc else "↑")
        if self.loaded and self.catalog.get("items"):
            self._repopulate_items(self.catalog["items"])

    def _on_card_size_changed(self, combo):
        key = combo.get_active_id() or "medium"
        if key == self.card_size_key:
            return
        self.card_size_key = key
        if self.loaded and self.catalog.get("items"):
            self._repopulate_items(self.catalog["items"])

    def matches(self, widget):
        preferences = getattr(self, "preferences", None)
        settings = {"ratings": preferences.ratings, "rating_filter": preferences.filters} if preferences else {}
        item = widget.item
        if not self.filter_sidebar.matches(item, self.favorites):
            return False
        return (self.search.get_text().casefold() in widget.search_text and
                wallpaper_options.allowed(settings, item["path"], item=item))

    def filter_changed(self, *_):
        self.list.invalidate_filter()
        self.grid.invalidate_filter()
        if self.selected and self.selected["path"] in self.items and not self.matches(self.items[self.selected["path"]]["list"]):
            self.select(self.list, None)
        visible_n = sum(1 for e in self.items.values() if self.matches(e["list"]))
        self.lib_count_lbl.set_text(tr(f"{visible_n} / {len(self.items)} wallpapers", f"显示 {visible_n} / {len(self.items)} 张壁纸"))
        self.request_thumbnails()

    def request_thumbnails(self):
        if getattr(self, "_thumbnail_suspended", False) or self.thumbnail_source is not None:
            return
        def queue_visible():
            self.panel.pending.discard(self.thumbnail_source)
            self.thumbnail_source = None
            adjustment = self.scroll.get_vadjustment()
            top = adjustment.get_value()
            bottom = top + max(adjustment.get_page_size(), 200) + 180
            for entry in self.items.values():
                widget = entry[self.view_mode]
                allocation = widget.get_allocation()
                if (not entry["loaded"] and not entry["queued"] and widget.get_mapped() and
                        allocation.height > 8 and allocation.y + allocation.height >= top - 180 and allocation.y <= bottom):
                    entry["queued"] = True
                    self.thumbnail_queue.append(entry)
            self.load_thumbnails()
            return GLib.SOURCE_REMOVE
        self.thumbnail_source = GLib.idle_add(queue_visible)
        self.panel.pending.add(self.thumbnail_source)

    def load_thumbnails(self):
        cw, ch = CARD_SIZES.get(self.card_size_key, CARD_SIZES["medium"])
        while self.thumbnail_queue and self.thumbnail_running < 3:
            entry = self.thumbnail_queue.pop(0)
            entry["generating"] = True
            self.thumbnail_running += 1
            generation = self.generation
            def finish(image, entry=entry, generation=generation, item=entry["item"]):
                self.thumbnail_running -= 1
                entry["generating"] = False
                valid = (self.generation == generation and entry["item"] is item and
                         self.items.get(item["path"]) is entry)
                entry["queued"] = False
                if valid:
                    entry["loaded"] = True
                    path = item["path"]
                    if path in self.thumbnail_lru:
                        self.thumbnail_lru.remove(path)
                    self.thumbnail_lru.append(path)
                    if image is None:
                        entry["grid_image"].set_from_icon_name("image-missing-symbolic", Gtk.IconSize.DIALOG)
                        entry["list_image"].set_from_icon_name("image-missing-symbolic", Gtk.IconSize.DIALOG)
                    else:
                        entry["grid_image"].set_from_pixbuf(image)
                        scale = min(96 / image.get_width(), 54 / image.get_height())
                        entry["list_image"].set_from_pixbuf(image.scale_simple(
                            max(1, round(image.get_width() * scale)),
                            max(1, round(image.get_height() * scale)),
                            GdkPixbuf.InterpType.BILINEAR,
                        ))
                    self._evict_thumbnails(keep=self.max_thumbnails)
                elif not getattr(self, "_thumbnail_suspended", False):
                    self.request_thumbnails()
                self.load_thumbnails()
            self.panel.work(lambda entry=entry, w=cw, h=ch: backend.pixbuf(backend.preview_image(entry["item"]), w, h),
                            finish, lambda _error, finish=finish: finish(None))

    def _open_item_context_menu(self, item: dict, event) -> bool:
        menu = Gtk.Menu()
        is_fav = item["path"] in self.favorites
        wid = item.get("workshop_id") or sw.workshop_id_from_path(item["path"])
        entries = [
            (tr("Apply wallpaper", "立即应用壁纸"), lambda: (self.select(None, self.items[item["path"]]["list"]), self.apply("live"))),
            (tr("Use static wallpaper", "设为静态壁纸"), lambda: (self.select(None, self.items[item["path"]]["list"]), self.apply("preview"))),
            (tr("Remove from favorites", "取消收藏 ☆") if is_fav else tr("Add to favorites ★", "加入收藏 ★"), lambda: self._toggle_favorite_path(item["path"])),
            (tr("Add to playlist", "加入当前播放集"), lambda: self.playlist_add(item, auto_save=True)),
            (tr("Open folder in file manager", "在文件管理器中打开目录"), lambda: self._open_path_folder(item["path"])),
        ]
        if wid:
            entries.extend([
                (tr("Open Steam Workshop page ↗", "在 Steam 创意工坊中查看 ↗"), lambda: sw.open_in_steam(wid)),
                (tr("Copy Workshop link", "复制创意工坊链接"), lambda: self._copy_text(f"https://steamcommunity.com/sharedfiles/filedetails/?id={wid}")),
                (tr("Unsubscribe from Steam", "取消订阅 (Steam)"), lambda: (self.select(None, self.items[item["path"]]["list"]), self.on_unsubscribe_clicked())),
            ])
        for label_txt, cb in entries:
            mi = Gtk.MenuItem(label=label_txt)
            mi.connect("activate", lambda _m, fn=cb: fn())
            menu.append(mi)
        menu.show_all()
        menu.popup_at_pointer(event)
        return True

    def _copy_text(self, value: str) -> None:
        clip = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clip.set_text(value, -1)
        self.notice.set_text(tr("Copied link to clipboard.", "已复制创意工坊链接到剪贴板。"))

    def _open_path_folder(self, path: str) -> None:
        p = Path(path)
        target = p if p.is_dir() else p.parent
        if target.exists() and shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", str(target)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    # ------------------------------------------------------------------
    # Availability, Population & Selection
    # ------------------------------------------------------------------
    def _current_workshop_identity(self) -> tuple[str, str]:
        if self.selected_remote is not None:
            return str(self.selected_remote.get("id") or ""), str(self.selected_remote.get("creator") or "")
        if self.selected is not None:
            wid = self.selected.get("workshop_id") or sw.workshop_id_from_path(self.selected["path"])
            return str(wid or ""), ""
        return "", ""

    def availability(self):
        remote = self.selected_remote
        item = self.selected
        capabilities = self.catalog.get("backends", {})

        if remote is not None:
            wid = remote["id"]
            installed = bool(remote.get("installed") and remote.get("local_path"))
            downloading = bool(remote.get("downloading")) or (wid in self._pending_downloads and not installed)
            subscribed = bool(remote.get("subscribed")) or (wid in self._pending_downloads)
            if installed:
                self.live_button.set_label(tr("Apply wallpaper", "立即应用"))
                self.live_button.set_sensitive(not self.busy)
            elif downloading:
                self.live_button.set_label(tr("Downloading…", "Steam 下载中…"))
                self.live_button.set_sensitive(False)
            else:
                self.live_button.set_label(tr("Subscribe", "订阅并下载"))
                self.live_button.set_sensitive(not self.busy)
            self.preview_button.set_sensitive(False)
            self.open_folder_btn.set_sensitive(installed)
            self.open_ws_page_btn.set_sensitive(True)
            self.insp_fav_btn.set_sensitive(installed)
            self._style_fav_button(self.insp_fav_btn, bool(installed and remote["local_path"] in self.favorites))
            self.unsub_btn.set_no_show_all(not subscribed)
            (self.unsub_btn.show if subscribed else self.unsub_btn.hide)()
            self.unsub_btn.set_sensitive(subscribed and not self.busy)
        else:
            kind = item["type"] if item else ""
            can_live = kind == "image" or (kind == "video" and capabilities.get("mpvpaper")) or (
                kind in ("scene", "web") and capabilities.get("linux-wallpaperengine"))
            self.live_button.set_label(tr("Play Web wallpaper", "播放网页壁纸") if kind == "web"
                                       else tr("Apply wallpaper", "立即应用"))
            self.live_button.set_sensitive(bool(can_live) and not self.busy)
            self.preview_button.set_sensitive(bool(item and (item["preview"] or kind in ("image", "video"))) and not self.busy)
            self.insp_fav_btn.set_sensitive(bool(item))
            self._style_fav_button(self.insp_fav_btn, bool(item and item["path"] in self.favorites))
            wid, _ = self._current_workshop_identity()
            self.open_folder_btn.set_sensitive(bool(item))
            self.open_ws_page_btn.set_sensitive(bool(wid))
            self.unsub_btn.set_no_show_all(not wid)
            (self.unsub_btn.show if wid else self.unsub_btn.hide)()
            self.unsub_btn.set_sensitive(bool(wid) and not self.busy)
            program = "mpvpaper" if kind == "video" else "linux-wallpaperengine" if kind in ("scene", "web") else None
            hint = backend.installation_hint(program) if program and not capabilities.get(program) else ""
            self.installation_help.set_text(hint)
            self.installation_help.set_visible(bool(hint))

        for widget in self.playlist_buttons:
            widget.set_sensitive(not self.busy)
        if getattr(self, "film_clear_btn", None) is not None:
            self.film_clear_btn.set_sensitive(bool(self.playlist_items) and not self.busy)
        if getattr(self, "preferences", None):
            self.preferences.names.set_sensitive(not self.busy)
            self.preferences.entries.set_sensitive(not self.busy)
            self.preferences.update_notice()

    def _sorted_items(self, items: list[dict]) -> list[dict]:
        if self.sort_mode == "newest":
            key = lambda x: (int(x.get("mtime") or 0), x["title"].casefold())
            return sorted(items, key=key, reverse=not self.sort_desc)
        if self.sort_mode == "size":
            key = lambda x: (int(x.get("size") or 0), x["title"].casefold())
            return sorted(items, key=key, reverse=not self.sort_desc)
        if self.sort_mode == "type":
            key = lambda x: (x.get("type", ""), x["title"].casefold())
            return sorted(items, key=key, reverse=self.sort_desc)
        return sorted(items, key=lambda x: x["title"].casefold(), reverse=self.sort_desc)

    def _repopulate_items(self, raw_items: list[dict]) -> None:
        selected = self.selected["path"] if self.selected else None
        self.generation += 1
        self.thumbnail_queue.clear()
        for child in self.list.get_children():
            self.list.remove(child)
            child.destroy()
        for child in self.grid.get_children():
            self.grid.remove(child)
            child.destroy()
        self.items.clear()
        for item in self._sorted_items(raw_items):
            self.add_item(item)
        self.list.show_all()
        self.grid.show_all()
        self._update_active_badges()
        self.set_view(self.view_mode)
        self._programmatic_select = True
        try:
            if selected in self.items:
                self.list.select_row(self.items[selected]["list"])
            elif self.selected:
                self.select(self.list, None)
        finally:
            self._programmatic_select = False
        self.filter_changed()
        self.request_thumbnails()

    def refresh(self):
        if not getattr(self, "_page_visible", False):
            self._folder_refresh_pending = True
            return
        if self.busy:
            return
        self.busy = True
        self.availability()
        self.notice.set_text(tr("Scanning library…", "正在扫描壁纸库…"))
        def done(catalog):
            self.loaded, self.busy = True, False
            self.catalog = catalog
            self.assets.set_text(catalog["assets"])
            self.stage_buttons["installed"].set_label(tr(f"Installed ({len(catalog['items'])})", f"已安装 ({len(catalog['items'])})"))
            self._repopulate_items(catalog["items"])
            self.notice.set_text(tr(f"Ready · {len(catalog['items'])} wallpapers", f"就绪 · 共 {len(catalog['items'])} 张壁纸"))
            self.availability()
            self.render_playlist()
            self.refresh_current()
        self.panel.work(backend.discover, done, self.failed)
        if not self.loaded:
            def preview(res):
                if self.selected is None and self.selected_remote is None:
                    kind, obj = res
                    (self.image.set_from_animation if kind == "anim" else self.image.set_from_pixbuf)(obj)
            self.panel.work(lambda: _load_preview_visual(backend.current_image(), PREVIEW_W, PREVIEW_H), preview, lambda _: None)

    def add_item(self, item):
        if item["path"] in self.items:
            entry = self.items[item["path"]]
            if entry["item"] == item:
                return entry["list"]
            del self.items[item["path"]]
            self.thumbnail_queue = [queued for queued in self.thumbnail_queue if queued is not entry]
            for mode in ("list", "grid"):
                getattr(self, mode).remove(entry[mode])
                entry[mode].destroy()
        cw, ch = CARD_SIZES.get(self.card_size_key, CARD_SIZES["medium"])
        tags_str = " ".join(item.get("tags") or [])
        search_str = f"{item['title']} {item['type']} {tags_str} {item.get('workshop_id', '')}".casefold()

        # List view row
        row = Gtk.ListBoxRow()
        row.item = item
        row.search_text = search_str
        lbl = Gtk.Label(label=item["title"], xalign=0)
        lbl.set_ellipsize(Pango.EllipsizeMode.END)
        lbl.set_max_width_chars(38)
        content = Gtk.Box(spacing=10)
        list_image = pack(content, Gtk.Image())
        list_image.set_size_request(96, 54)
        pack(content, lbl, True)
        k_txt, k_cls = _kind_badge(item["type"])
        list_badge = pack(content, Gtk.Label(label=k_txt))
        style(list_badge, "wp-badge")
        style(list_badge, k_cls)
        list_badge.set_valign(Gtk.Align.CENTER)
        row.add(content)
        row.set_tooltip_text(item["title"])
        row.connect("button-press-event", lambda _w, ev, it=item: self._open_item_context_menu(it, ev) if ev.button == 3 else False)
        self.list.add(row)

        # 1:1 Wallpaper Engine Full-Bleed Cover Tile with bottom overlay title & ★ favorite button
        child = Gtk.FlowBoxChild()
        child.item, child.search_text = item, search_str
        style(child, "wallpaper-tile")
        style(child, "wp-cover-tile")

        ev_box = Gtk.EventBox()
        ev_box.set_visible_window(False)
        ev_box.connect("button-press-event", lambda _w, ev, it=item: self._open_item_context_menu(it, ev) if ev.button == 3 else False)

        overlay = Gtk.Overlay()
        overlay.set_size_request(cw, ch)
        grid_image = Gtk.Image()
        grid_image.set_size_request(cw, ch)
        overlay.add(grid_image)

        # Top-left ★ favorite button
        fav_btn = button("★" if item["path"] in self.favorites else "☆", lambda p=item["path"]: self._toggle_favorite_path(p))
        style(fav_btn, "wp-fav-overlay")
        if item["path"] in self.favorites:
            style(fav_btn, "favorited")
        fav_btn.set_halign(Gtk.Align.START)
        fav_btn.set_valign(Gtk.Align.START)
        fav_btn.set_margin_top(4)
        fav_btn.set_margin_start(4)
        overlay.add_overlay(fav_btn)

        # Top-right type badge
        badge = Gtk.Label(label=k_txt)
        style(badge, "wp-badge")
        style(badge, k_cls)
        badge.set_halign(Gtk.Align.END)
        badge.set_valign(Gtk.Align.START)
        badge.set_margin_top(4)
        badge.set_margin_end(4)
        overlay.add_overlay(badge)

        # Bottom gradient title bar overlaid cleanly over the cover (1:1 Wallpaper Engine!)
        title_strip = Gtk.Box(spacing=4)
        style(title_strip, "wp-cover-titlebar")
        title_strip.set_halign(Gtk.Align.FILL)
        title_strip.set_valign(Gtk.Align.END)
        active_badge = Gtk.Label(label="●")
        style(active_badge, "wp-active-dot")
        is_active = bool(self.active_path and item["path"] == self.active_path)
        active_badge.set_no_show_all(not is_active)
        if not is_active:
            active_badge.hide()
        pack(title_strip, active_badge)
        title = pack(title_strip, Gtk.Label(label=item["title"], xalign=0), True)
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_max_width_chars(20)
        style(title, "wp-cover-title")
        overlay.add_overlay(title_strip)

        ev_box.add(overlay)
        child.add(ev_box)
        child.set_tooltip_text(item["title"])
        self.grid.add(child)

        self.items[item["path"]] = dict(
            item=item, list=row, grid=child, list_image=list_image,
            grid_image=grid_image, list_label=lbl, grid_label=title,
            active_badge=active_badge, fav_btn=fav_btn, loaded=False, queued=False, generating=False,
        )
        self.request_thumbnails()
        return row

    def select(self, _, row):
        if self.selecting:
            return
        self.selecting = True
        try:
            self.selected_remote = None
            entry = self.items.get(row.item["path"]) if row else None
            self.list.select_row(entry["list"] if entry else None)
            if entry:
                self.grid.select_child(entry["grid"])
            else:
                self.grid.unselect_all()
        finally:
            self.selecting = False
        self.serial += 1
        serial = self.serial
        self.selected = row.item if row else None
        self.image.clear()
        self.availability()
        if not row:
            self._selected_preview_pending = False
            self.inspector_panel.clear()
            self.comments_panel.clear_for_local()
            if getattr(self, "preferences", None):
                self.preferences.update_rating(None)
            return
        item = row.item
        if getattr(self, "preferences", None):
            self.preferences.update_rating(item)
        kinds = {"image": tr("Image", "图片"), "video": tr("Video", "视频"),
                 "scene": tr("Scene", "场景"), "web": tr("Web", "网页")}
        self.description.set_text(item["title"])
        wid = item.get("workshop_id") or sw.workshop_id_from_path(item["path"])
        meta = [kinds.get(item["type"], tr("Static", "静态"))]
        if item.get("size"):
            meta.append(sw.format_size(item["size"]))
        if getattr(self, "preferences", None):
            r_info = wallpaper_options.rating_info({"ratings": self.preferences.ratings, "rating_filter": self.preferences.filters}, item["path"], item=item)
            r_map = {"everyone": "Everyone", "questionable": "PG-13", "mature": "Mature", "unrated": tr("Unrated", "未分级")}
            meta.append(r_map.get(r_info.get("rating"), ""))
        if wid:
            meta.append(f"#{wid}")
        self.inspector_meta.set_text(" · ".join(m for m in meta if m))
        self.inspector_panel.load_for_item(item)

        if wid:
            if self.inspector_stack.get_visible_child_name() == "comments":
                self.comments_panel.load(wid, "", reset=True)
            else:
                self.comments_panel.wid = ""
        else:
            self.comments_panel.clear_for_local()

        if not getattr(self, "_page_visible", False):
            self._selected_preview_pending = True
            return
        self._load_selected_preview(item, serial)
        if (self.single_click_apply and not self._programmatic_select and _ is not None
                and not self.busy and self.live_button.get_sensitive()):
            self.apply("live")

    def select_remote_item(self, item: dict) -> None:
        self.serial += 1
        serial = self.serial
        self.selected = None
        self.selected_remote = item
        self.image.clear()
        self.description.set_text(item.get("title") or item["id"])
        meta_parts = [item.get("type", "").upper()]
        if item.get("subscriptions"):
            meta_parts.append(f"★ {item['subscriptions']:,}")
        if item.get("file_size"):
            meta_parts.append(sw.format_size(item["file_size"]))
        meta_parts.append(f"#{item['id']}")
        self.inspector_meta.set_text(" · ".join(p for p in meta_parts if p))
        local_path = item.get("local_path") or ""
        if item.get("installed") and local_path and local_path in self.items:
            self.inspector_panel.load_for_item(self.items[local_path]["item"])
            self.inspector_panel.render_tags(item.get("tags") or [], item.get("description") or "")
        else:
            self.inspector_panel.clear()
            self.inspector_panel.render_tags(item.get("tags") or [], item.get("description") or "")
        self.availability()

        if self.inspector_stack.get_visible_child_name() == "comments":
            self.comments_panel.load(item["id"], item.get("creator", ""), reset=True)
        else:
            self.comments_panel.wid = ""

        url = item.get("preview_url") or ""
        if url:
            def fetch():
                cached = sw.download_preview_image(url)
                return _load_preview_visual(cached, PREVIEW_W, PREVIEW_H) if cached else None
            def done(res):
                if serial == self.serial and res is not None:
                    kind, obj = res
                    (self.image.set_from_animation if kind == "anim" else self.image.set_from_pixbuf)(obj)
            self.panel.work(fetch, done, lambda _e: None)

    def activate_remote_item(self, item: dict) -> None:
        self.select_remote_item(item)
        if item.get("installed") and item.get("local_path"):
            self.on_primary_action()

    def _load_selected_preview(self, item, serial):
        def done(res):
            if self.serial == serial:
                kind, obj = res
                (self.image.set_from_animation if kind == "anim" else self.image.set_from_pixbuf)(obj)
        def failed(_):
            if self.serial == serial:
                self.image.set_from_icon_name("image-missing-symbolic", Gtk.IconSize.DIALOG)
        self.panel.work(lambda: _load_preview_visual(backend.preview_image(item), PREVIEW_W, PREVIEW_H), done, failed)

    # ------------------------------------------------------------------
    # Actions: Apply, Subscribe, Unsubscribe, Download Monitor & Audio
    # ------------------------------------------------------------------
    def on_primary_action(self) -> None:
        if self.selected_remote is not None:
            remote = self.selected_remote
            if remote.get("installed") and remote.get("local_path"):
                self._apply_local_path(remote["local_path"])
            else:
                self._subscribe_remote(remote)
            return
        self.apply("live")

    def _apply_local_path(self, path: str) -> None:
        if self.busy:
            return
        assets = self.assets.get_text().strip()
        self.busy = True
        self.availability()
        self.notice.set_text(tr("Applying wallpaper…", "正在应用壁纸…"))
        def done(result):
            self.busy = False
            self.availability()
            self.notice.set_text("\n".join(result["warnings"]) or tr("Wallpaper applied!", "壁纸已切换生效！"))
            self.panel.get_application().reload_theme()
            self.refresh_current()
        self.panel.work(lambda: backend.activate(path, "live", assets=assets), done, self.failed, commit=True)

    def _subscribe_remote(self, remote: dict) -> None:
        if not sw.load_session()["authenticated"]:
            self.prompt_steam_login(after=lambda: self._subscribe_remote(remote))
            return
        wid = remote["id"]
        self.busy = True
        self.availability()
        self.notice.set_text(tr(f"Subscribing #{wid}…", f"正在订阅 #{wid}…"))
        def done(_res):
            self.busy = False
            remote["subscribed"] = True
            remote["downloading"] = True
            self._pending_downloads.add(wid)
            self.workshop_browser.sync_local_statuses(sw.local_workshop_state())
            self.availability()
            self._ensure_download_watcher()
            self.notice.set_text(tr("Subscribed! Steam is downloading…", "已订阅！Steam 后台下载中，完成后自动入库…"))
        def failed(err):
            self.busy = False
            self.availability()
            if isinstance(err, sw.SteamAuthRequiredError):
                self.prompt_steam_login(after=lambda: self._subscribe_remote(remote))
                return
            self.notice.set_text(tr("Subscribe failed: ", "订阅失败：") + str(err))
        self.panel.work(lambda: sw.subscribe_item(wid), done, failed)

    def on_unsubscribe_clicked(self) -> None:
        wid, _ = self._current_workshop_identity()
        if not wid or self.busy:
            return
        if not sw.load_session()["authenticated"]:
            self.prompt_steam_login(after=self.on_unsubscribe_clicked)
            return
        if not self.preferences.confirm(tr(f"Unsubscribe Steam Workshop item #{wid}?", f"确定取消订阅创意工坊壁纸 #{wid}？")):
            return
        self.busy = True
        self.availability()
        def done(_res):
            self.busy = False
            self._pending_downloads.discard(wid)
            if self.selected_remote and self.selected_remote["id"] == wid:
                self.selected_remote["subscribed"] = False
                self.selected_remote["downloading"] = False
            self.workshop_browser.sync_local_statuses(sw.local_workshop_state())
            self.availability()
            self.notice.set_text(tr("Unsubscribed!", "已取消订阅，Steam 将自动同步清理。"))
            if self.stage_mode == "installed":
                def _delayed_refresh():
                    if self.get_parent() is not None and getattr(self, "_page_visible", False):
                        self.refresh()
                    return False
                GLib.timeout_add(2000, _delayed_refresh)
        def failed(err):
            self.busy = False
            self.availability()
            if isinstance(err, sw.SteamAuthRequiredError):
                self.prompt_steam_login(after=self.on_unsubscribe_clicked)
                return
            self.notice.set_text(tr("Unsubscribe failed: ", "取消订阅失败：") + str(err))
        self.panel.work(lambda: sw.unsubscribe_item(wid), done, failed)

    def _ensure_download_watcher(self) -> None:
        if self._download_watch_source is not None:
            return
        def tick():
            if not self._pending_downloads or not self._page_visible:
                self._download_watch_source = None
                return False
            def done(state):
                self.workshop_browser.sync_local_statuses(state)
                finished = [wid for wid in list(self._pending_downloads)
                            if state["installed"].get(wid, {}).get("path")]
                for wid in finished:
                    self._pending_downloads.discard(wid)
                    if self.selected_remote and self.selected_remote["id"] == wid:
                        self.selected_remote["installed"] = True
                        self.selected_remote["downloading"] = False
                        self.selected_remote["local_path"] = state["installed"][wid]["path"]
                if finished:
                    self.availability()
                    self.notice.set_text(tr(f"{len(finished)} new wallpaper(s) ready!", f"已有 {len(finished)} 张新壁纸下载完成！"))
                    self.refresh()
            self.panel.work(sw.local_workshop_state, done, lambda _e: None)
            return True
        self._download_watch_source = GLib.timeout_add(2500, tick)

    def on_open_folder(self) -> None:
        if self.selected is not None:
            self._open_path_folder(self.selected["path"])
        elif self.selected_remote and self.selected_remote.get("local_path"):
            self._open_path_folder(self.selected_remote["local_path"])

    def on_open_workshop_page(self) -> None:
        wid, _ = self._current_workshop_identity()
        sw.open_in_steam(wid or None)

    def failed(self, error):
        self.busy = False
        self.availability()
        self.notice.set_text(str(error))

    def _schedule_audio_save(self) -> None:
        if self._audio_timer is not None:
            GLib.source_remove(self._audio_timer)
        self._audio_timer = GLib.timeout_add(220, self._flush_audio_save)

    def _flush_audio_save(self) -> bool:
        self._audio_timer = None
        if not self.busy:
            self.save_audio()
        return False

    def save_audio(self):
        if self.busy:
            return
        audio = {"muted": self.audio_mute.get_active(), "volume": round(self.audio_volume.get_value())}
        self.busy = True
        self.availability()
        def done(result):
            self.busy = False
            self.availability()
            msg = tr("Volume synced live.", "音量已实时同步。") if result["available"] else tr("Audio unavailable.", "音频不可用。")
            self.audio_notice.set_text(msg)
            self.notice.set_text(msg)
        self.panel.work(lambda: backend.set_audio(audio), done, self.failed, commit=True)

    def choose(self, folder):
        if self.busy:
            return
        dialog = Gtk.FileChooserDialog(
            title=tr("Choose wallpaper folder" if folder else "Open wallpaper", "选择壁纸目录" if folder else "打开本地壁纸"),
            transient_for=self.panel,
            action=Gtk.FileChooserAction.SELECT_FOLDER if folder else Gtk.FileChooserAction.OPEN,
        )
        dialog.add_buttons(tr("Cancel", "取消"), Gtk.ResponseType.CANCEL, tr("Select", "选择"), Gtk.ResponseType.OK)
        dialog.set_local_only(True)
        if not folder:
            file_filter = Gtk.FileFilter()
            file_filter.set_name(tr("Images, videos or project.json", "图片、视频或 project.json"))
            for suffix in sorted(backend.IMAGES | backend.VIDEOS):
                file_filter.add_pattern("*" + suffix)
                file_filter.add_pattern("*" + suffix.upper())
            file_filter.add_pattern("project.json")
            dialog.add_filter(file_filter)
        response = dialog.run()
        path = dialog.get_filename()
        dialog.destroy()
        if response != Gtk.ResponseType.OK or not path:
            return
        if folder:
            self.busy = True
            self.panel.work(lambda: backend.add_root(path), lambda _: self.folder_added(), self.failed, commit=True)
        else:
            def done(item):
                row = self.add_item(item)
                self.set_stage("installed")
                self.search.set_text("")
                self.list.show_all()
                self.grid.show_all()
                self.list.select_row(row)
            self.panel.work(lambda: backend.describe(path), done, self.failed)

    def folder_added(self):
        self.busy = False
        self.settings_view.refresh_folders()
        self.refresh()

    def apply(self, mode="live"):
        if not self.selected or self.busy:
            return
        path, assets = self.selected["path"], self.assets.get_text().strip()
        self.busy = True
        self.availability()
        self.notice.set_text(tr("Applying wallpaper…", "正在应用壁纸…"))
        def done(result):
            self.busy = False
            self.availability()
            self.notice.set_text("\n".join(result["warnings"]) or tr("Wallpaper applied!", "壁纸已切换生效！"))
            self.panel.get_application().reload_theme()
            self.refresh_current()
        self.panel.work(lambda: backend.activate(path, mode, assets=assets), done, self.failed, commit=True)
