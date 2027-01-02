# -*- coding: utf-8 -*-
#
# PlunderHub - a unified game launcher for Linux
# Copyright (C) 2026 Ikraja
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.


import os
import sys
import time
import traceback
from typing import Callable, List, Tuple

from plunderhub.logging_setup import logger

_STEP_INTERVAL_MS = 400

_TIMEOUT_SECONDS = 240

_failures: List[str] = []
_css_errors: List[str] = []


def record_css_error(section, error) -> None:
    try:
        message = error.message if hasattr(error, "message") else str(error)
        start = section.get_start_line() + 1 if section else "?"
        detail = f"CSS parse error at line {start}: {message}"
    except Exception:
        detail = f"CSS parse error: {error}"
    _css_errors.append(detail)
    logger.error(f"[self-test] {detail}")


def _step(name: str, action: Callable[[], None]) -> Tuple[str, Callable[[], None]]:
    return (name, action)


def _build_steps(window) -> List[Tuple[str, Callable[[], None]]]:
    from plunderhub.theme import THEME_ORDER

    steps: List[Tuple[str, Callable[[], None]]] = []

    def show_window():
        window.show_all()
        assert window.get_realized() or window.get_visible(), "window never appeared"

    steps.append(_step("window builds and appears", show_window))

    for theme in THEME_ORDER:
        steps.append(_step(f"apply theme: {theme}",
                           lambda t=theme: window._apply_theme(t)))

    steps.append(_step("restore the configured theme",
                       lambda: window._apply_theme(window.theme)))

    steps.append(_step("retint icons", lambda: window._refresh_icon_tints()))

    class _Toggled:
        @staticmethod
        def get_active():
            return True

    # each toggle saves to the real config: end on the user's own view
    user_mode = window.card_view_mode
    for mode in ("list", "grid", user_mode):
        steps.append(_step(f"card view: {mode}",
                           lambda m=mode: window._on_card_view_mode_toggled(_Toggled, m)))

    steps.append(_step("re-render the library", lambda: window._render_launchers()))

    steps.append(_step("enter Console Mode", lambda: window._enter_console_mode()))
    steps.append(_step("leave Console Mode", lambda: window._exit_console_mode()))

    steps.append(_step("build the shortcuts reference",
                       lambda: window._build_shortcuts_panels()))
    steps.append(_step("measure the cargo hold",
                       lambda: window._compute_storage_results()))

    def build_settings():
        from plunderhub.ui.settings_window import SettingsWindow
        settings = SettingsWindow(window)
        settings._refresh_launcher_rows()
        for page in ("general", "appearance", "library", "covers", "console", "system"):
            settings.goto(page)
        settings.dialog.destroy()
        window._options_dialog = None

    steps.append(_step("build the Settings window", build_settings))

    def cover_steps_all_count():
        """Every step of the cover size is another number of columns, and a size saved by an older version still loads."""
        from plunderhub.constants import GRID_COVER_SIZES
        was, columns = window.cover_size, []
        try:
            for size in GRID_COVER_SIZES:
                window.cover_size = size
                columns.append(window._fit_grid()[1])
        finally:
            window.cover_size = was
        if window.content.get_allocated_width() > 1100 and len(set(columns)) != len(columns):
            raise AssertionError(f"two cover sizes look the same: {columns} columns")
        for old, now in ((200, 200), (250, 250), (300, 300), (350, 400), (400, 400), (450, 400), (500, 400), (10, 200)):
            if window._grid_cover_step(old) != now:
                raise AssertionError(f"a saved cover size of {old} became {window._grid_cover_step(old)}")
        if window._grid_cover_step(None) not in GRID_COVER_SIZES or window._grid_cover_step("x") not in GRID_COVER_SIZES:
            raise AssertionError("no cover size without a saved one")
    steps.append(_step("every cover size counts", cover_steps_all_count))

    def themes_keep_the_window():
        """Going through the themes must not change the Settings window's size (Catppuccin Mocha did, 12-29)."""
        from plunderhub.ui.settings_window import SettingsWindow
        settings = SettingsWindow(window)
        settings.goto("appearance")
        before, sizes = window._settings_theme_choice, {}
        try:
            for child in settings.theme_flow.get_children():
                window._settings_theme_choice = child.theme_name
                window._apply_theme(child.theme_name)
                settings._mark_current_theme()
                sizes[child.theme_name] = settings.theme_flow.get_preferred_width()
        finally:
            window._settings_theme_choice = before
            window._apply_theme(before)
            settings.dialog.destroy()
            window._options_dialog = None
        if len({tuple(size) for size in sizes.values()}) != 1:
            raise AssertionError(f"a theme changes the size of the themes' page: { {k: tuple(v) for k, v in sizes.items()} }")
    steps.append(_step("the themes leave the Settings window's size alone", themes_keep_the_window))

    def launcher_found_after_settings():
        """A launcher installed after Settings was closed: its old switch
        must not save the closed window's emptied controls (language, sizes)."""
        from gi.repository import GLib
        from plunderhub.ui.settings_window import SettingsWindow
        settings = SettingsWindow(window)
        toggles = dict(window.source_toggles)
        settings.dialog.destroy()
        window._options_dialog = None
        for toggle in toggles.values():
            toggle.set_active(not toggle.get_active())
        if settings._apply_id is not None:
            GLib.source_remove(settings._apply_id)
            settings._apply_id = None
            raise AssertionError("a closed Settings window still saves")
        if window.source_toggles:
            raise AssertionError("a closed Settings window's switches are still in use")
    steps.append(_step("a launcher installed after Settings was closed", launcher_found_after_settings))

    def menu_outlives_its_card():
        """The library built again behind an open right-click menu (a launcher's
        games read again): hung on its card the menu stayed there dead (12-29)."""
        from plunderhub.ui.game_page import GameMenu
        from plunderhub.ui.home_mixin import GameCard
        from plunderhub import perf_guard
        mode = window.card_view_mode
        window.card_view_mode = "grid"
        window._render_launchers()
        perf_guard.settle(window, frames=3)
        try:
            card = next((c for c in GameCard.live if c.get_mapped()), None)
            if card is None:
                return
            menu = GameMenu(window, card.game, card)
            menu.popup()
            try:
                perf_guard.settle(window, frames=3)
                window._render_launchers()
                perf_guard.settle(window, frames=3)
                assert menu.get_mapped() and menu.get_toplevel() is window, "the menu went with its card"
            finally:
                menu.popdown()
                menu.destroy()
        finally:
            window.card_view_mode = mode
            window._render_launchers()
    steps.append(_step("a menu outlives the card it was opened on", menu_outlives_its_card))

    def menu_opens_in_its_place():
        """A row stays under the pointer from the menu's first moment: while the
        menu slid into its place a quick click was lost (12-29)."""
        from plunderhub.ui.game_page import GameMenu
        from plunderhub.ui.home_mixin import GameCard
        from plunderhub import perf_guard
        card = next((c for c in GameCard.live if c.get_mapped()), None)
        if card is None:
            return
        menu = GameMenu(window, card.game, card)
        menu.popup()
        try:
            def at():
                _o, x, y = menu.get_window().get_origin()
                return x, y
            perf_guard.settle(window, frames=2)
            first = at()
            perf_guard.settle(window, frames=30)
            assert menu.get_mapped() and at() == first, f"the menu slid from {first} to {at()}"
        finally:
            menu.popdown()
            menu.destroy()
    steps.append(_step("a menu opens where it stays", menu_opens_in_its_place))

    def hero_text_takes_clicks():
        """A right-click on the Continue playing card's words reaches the card."""
        from plunderhub.gi_setup import Gtk
        hero = getattr(window, "_home_hero_area", None)
        if hero is None or not hero.get_mapped():
            return
        overlay = hero.get_ancestor(Gtk.Overlay)
        shut = [c for c in overlay.get_children() if c is not hero and isinstance(c, Gtk.Box)
                and not overlay.get_overlay_pass_through(c)]
        assert not shut, "the words over the picture take its clicks"
    steps.append(_step("the Continue playing card is clicked through its words", hero_text_takes_clicks))

    def the_game_menu_has_all():
        """What the menu could do before it was made shorter (12-29) is still
        there, but for "What changed?": that comes by itself after a crash."""
        from plunderhub.ui.game_page import GameMenu
        if not window.game_index:
            return
        menu = None
        try:
            menu = GameMenu(window, next(iter(window.game_index.values())), window)
            more = [row[1] for row in menu._more_rows() if row]
            web = [row[1] for row in menu._side_rows("web") if row]
            assert window._("wc_menu") not in more, "What changed? is back in the menu"
            for key in ("gm_hide", "gm_select", "reorder_menu"):
                assert window._(key) in more, f"{key} isn't in the menu ({more})"
            assert "ProtonDB" in web and window._("patch_notes_menu") in web, f"the web side: {web}"
        finally:
            if menu is not None:
                menu.destroy()
    steps.append(_step("the game menu has everything", the_game_menu_has_all))

    def start_from_the_map():
        """A game started on the Treasure Map leads to All Plunder's Continue
        playing card - from whichever library page was under the map."""
        from plunderhub.ui import treasure_map
        nav = window.home_nav
        try:
            window._set_home_nav("fav")
            for page in ("map", "dock", "bounty"):
                window._set_home_nav(page)
                window._to_the_continue_card()
                window._render_launchers()
                assert treasure_map.shown(window) is None and window.scroller.get_visible(), f"{page}: still there"
                assert window.home_nav == "all", f"{page}: went to {window.home_nav}"
                assert window.home_nav_main.get_selected_row() is not None, f"{page}: no row selected in the sidebar"
        finally:
            window._set_home_nav(nav)
    steps.append(_step("a game started on the Treasure Map: All Plunder", start_from_the_map))

    def art_is_there():
        """Shipwright's ship and the wreck, as installed (a package that left a
        kind of file out would show no ship)."""
        import json
        from plunderhub.ui import deep_sea, ship_scene
        assert deep_sea.WRECK is not None, "wreck.png"
        with open(ship_scene.ASSETS / "points.json", encoding="utf-8") as f:
            points = json.load(f)
        for i in range(360 // ship_scene.STEP):
            assert (ship_scene.ASSETS / "turn" / f"{i:03d}.webp").is_file(), f"turn/{i:03d}"
            assert (ship_scene.ASSETS / "seaturn" / f"{i:03d}.webp").is_file(), f"seaturn/{i:03d}"
            assert str(-180 + ship_scene.STEP * i) in points, f"points.json: step {i}"
        for stop in ship_scene.STOPS:
            assert ship_scene._read(f"stop/{stop}", (1300, 1326)) is not None, f"stop/{stop}"
            assert ship_scene._read(f"sea/{stop}", (2560, 1440)) is not None, f"sea/{stop}"
            assert (ship_scene.ASSETS / "mask" / f"{stop}.png").is_file(), f"mask/{stop}"
    steps.append(_step("Shipwright's ship and the wreck are there", art_is_there))

    def build_launcher_menus():
        from plunderhub.ui.game_page import LauncherMenu
        for section in window._cached_launchers:
            menu = LauncherMenu(window, section["name"], window)
            for side in ("icon", "open"):
                menu._open_side(side)
                menu._close_side()
            menu.destroy()
    steps.append(_step("build the launcher menus", build_launcher_menus))

    def edit_order_both_views():
        if not window.game_index:
            return              # an empty library has no order to edit (a fresh install, a container)
        mode, nav, sort = window.card_view_mode, window.home_nav, window.sort_mode
        try:
            for view in ("grid", "list"):
                window.card_view_mode = view
                window.reorder_mode = False
                window._enter_reorder_mode()
                for action in ("activate", "down", "right", "back"):
                    window._reorder_grid.handle(action)
                window._exit_reorder_mode()
        finally:
            # Edit order saves the sort and the view it switched to
            from plunderhub.core.persistence import save_settings
            window.card_view_mode, window.home_nav, window.sort_mode = mode, nav, sort
            window.settings["home_nav"], window.settings["sort_mode"] = nav, sort
            save_settings(window.settings)
            window._render_launchers()
    steps.append(_step("Edit order in the grid and list views", edit_order_both_views))

    # --- performance guards (perf_guard.py): hovering must not lay a
    # window out again, a window left alone must not keep repainting
    from plunderhub import perf_guard

    steps.append(_step("performance: hovering the library",
                       lambda: perf_guard.assert_calm(window, "main window", idle=False)))


    def calm_settings():
        from plunderhub.ui.settings_window import SettingsWindow
        settings = SettingsWindow(window)
        settings.dialog.show_all()
        try:
            for page in ("general", "appearance", "library", "covers", "console", "system"):
                settings.goto(page)
                perf_guard.assert_calm(settings.dialog, f"Settings window ({page})")
        finally:
            settings.dialog.destroy()
            window._options_dialog = None
    steps.append(_step("performance: the Settings window", calm_settings))

    # the sea round Shipwright's ship moves on purpose while the window is used, then goes
    # still: at once in these checks, so that anything else that repaints is caught
    from plunderhub.ui.ship_scene import ShipScene
    sea_moves = ShipScene.REST

    def calm_shipwright():
        from plunderhub.ui import shipwright
        sw = shipwright.show(window)
        try:
            perf_guard.settle(sw.dialog, 60, 2500)        # its large picture is read and faded in
            ship = sw.ship
            if ship._animated() and sw.dialog.is_active():
                ship._stir()
                frames = perf_guard.repaints_when_idle(sw.dialog)
                assert 1 < frames <= 26, f"the sea's beat is about 20 pictures a second, not {frames}"
            ship.REST = 0
            perf_guard.assert_calm(sw.dialog, "Shipwright")
            assert not ship._tick and not ship._beat, "the sea doesn't go still"
            ship.REST = sea_moves
            for shelf in ship.shelves:
                sw.goto(shelf)
                perf_guard.settle(sw.dialog, 90, 1800)
                assert ship.stop == shelf and ship._from is None, f"the ship didn't turn to {shelf}"
                assert sw.dialog.get_mapped() and any(k[0] == shelf for k in ship._sharp), f"no large picture of {shelf}"
        finally:
            sw.close()
        assert not ship._tick and not ship._beat, "the sea goes on in a closed window"
    steps.append(_step("performance: Shipwright", calm_shipwright))

    def calm_shipwright_card():
        import time
        from plunderhub.gi_setup import Gtk
        from plunderhub.ui import shipwright
        sw = shipwright.show(window)
        sw.ship.REST = 0
        try:
            sw.show_card(next(iter(sw.items)))
            # past the icon's pop and ring (about 2 s), then calm
            end = time.monotonic() + 2.4
            while time.monotonic() < end:
                if not Gtk.main_iteration_do(False):
                    time.sleep(0.005)
            perf_guard.assert_calm(sw.card.dialog, "Shipwright's tool card")
        finally:
            if sw.card is not None:
                sw.card.close()
            sw.close()
    steps.append(_step("performance: Shipwright's tool card", calm_shipwright_card))

    def calm_proton_page():
        from gi.repository import Gtk
        from plunderhub.ui import shipwright
        sw = shipwright.show(window, focus="protons")
        sw.ship.REST = 0
        try:
            page = sw.proton_page
            perf_guard.assert_calm(sw.dialog, "Shipwright's Proton page")
            page.tab_chips["games"].set_active(True)
            # its games are read on a worker thread
            deadline = time.monotonic() + 10
            while page.data.games(lambda: None) is None and time.monotonic() < deadline:
                Gtk.main_iteration_do(False)
            page._render()
            perf_guard.assert_calm(sw.dialog, "Shipwright's Proton page (games)")
        finally:
            sw.close()
    steps.append(_step("performance: Shipwright's Proton page", calm_proton_page))

    def calm_bilge_page():
        # made-up leftovers (folders in a temporary place, nothing is
        # deleted): the tiles, a row with a pill and its buttons, the BETA note
        import tempfile
        from pathlib import Path
        from gi.repository import Gtk
        from plunderhub.core import bilge
        from plunderhub.ui import bilge_page, shipwright
        tmp = Path(tempfile.mkdtemp(prefix="plunderhub-selftest-bilge-"))
        items = []
        for kind, launcher, name, saves in (("steam_prefix", "Steam", "1091500", 3),
                                            ("shader_cache", "Steam", "1091501", 0),
                                            ("prefix", "Heroic", "Some Game", 2), ("proton", "PlunderHub",
                                                                                   "GE-Proton10-1", 0)):
            (tmp / name).mkdir()
            items.append(bilge.Item(kind, launcher, tmp / name, title=name, appid=name, size=1 << 30,
                                    changed=time.time(), saves=saves, saves_newest=time.time()))
        real_scan = bilge_page.SCAN
        bilge_page.SCAN = lambda app: bilge.Found(items=list(items))
        sw = None
        try:
            sw = shipwright.show(window, focus="bilge")
            sw.ship.REST = 0
            page = sw.bilge_page
            deadline = time.monotonic() + 10
            while page.found is None and time.monotonic() < deadline:
                Gtk.main_iteration_do(False)
            assert page.found is not None and len(page.found.items) == 4, "the Bilge page didn't read its leftovers"
            perf_guard.assert_calm(sw.dialog, "Shipwright's Bilge page")
            page._pick_tab("prefix")
            perf_guard.assert_calm(sw.dialog, "Shipwright's Bilge page (launcher prefixes)")
        finally:
            bilge_page.SCAN = real_scan
            if sw is not None:
                sw.close()
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
    steps.append(_step("performance: Shipwright's Bilge page", calm_bilge_page))

    def calm_fleet_orders():
        # the form starts blank; changing a setting orders just that one, planned
        # per game, and Reset takes it back - nothing is saved
        from plunderhub.ui import shipwright
        sw = shipwright.show(window, focus="fleet")
        sw.ship.REST = 0
        try:
            page = sw.fleet_page
            assert page is not None, "Fleet orders didn't build"
            if page.tab is None:
                return      # no game whose options can be set: the empty note only
            perf_guard.assert_calm(sw.dialog, "Shipwright's Fleet orders page")
            assert page._changed_fields() == [], f"nothing touched, yet ordered: {page._changed_fields()}"
            switch = page.tab.ui["gamemode"]
            switch.set_active(not switch.get_active())
            page._recompute()
            assert page._changed_fields() == ["gamemode"], f"ordered: {page._changed_fields()}"
            now = page._now()
            for g in page.games:
                _new, verdicts = page._plan(g, now, page.opts[g.uid])
                assert [f for f, _v in verdicts] == ["gamemode"], f"{g.title}: {verdicts}"
            page._reset()
            assert page._changed_fields() == [], "Reset left an order"
        finally:
            sw.close()
    steps.append(_step("performance: Shipwright's Fleet orders page", calm_fleet_orders))

    def keyboard_pages():
        # the arrows / d-pad on the Bounty Board, the Loading Dock and the map's tabs:
        # in from the sidebar onto the page, and the map's tiles up onto its tabs
        from gi.repository import Gtk

        def settle(seconds=0.6):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                Gtk.main_iteration_do(False)
        try:
            for page in ("bounty", "dock"):
                window._set_home_nav(page)
                window._home_select_nav_row()
                settle()
                window._home_focus_sidebar()
                window._main_move_focus("right")
                shown = window._button_page_shown()
                focus = window.get_focus()
                assert shown is not None and focus is not None and focus.is_ancestor(shown), \
                    f"{page}: right from the sidebar didn't reach the page ({type(focus).__name__})"
                assert "kb-focus" in focus.get_style_context().list_classes(), f"{page}: no ring on the focus"
            from plunderhub.ui.treasure_map import shown as map_shown
            window._set_home_nav("map")
            settle(1.2)
            view = map_shown(window)
            if view is not None and view.grid.items:
                window._home_focus_sidebar()
                window._main_move_focus("right")
                assert window.get_focus() is view.grid, "map: right from the sidebar didn't reach the tiles"
                for _ in range(len({i.y for i in view.grid.items}) + 1):
                    window._main_move_focus("up")
                focus = window.get_focus()
                assert isinstance(focus, Gtk.ToggleButton) and focus.is_ancestor(view), \
                    f"map: up off the tiles didn't reach the tabs ({type(focus).__name__})"
        finally:
            window._set_home_nav("all")
            window._home_select_nav_row()
    steps.append(_step("keyboard: the Bounty Board, the Loading Dock and the Treasure Map's tabs", keyboard_pages))

    def calm_treasure_map():
        # T opens the map over the library page and closes it back onto it;
        # the arrows / Home / End move the tile cursor; hovering lays nothing out
        from types import SimpleNamespace
        from gi.repository import Gdk, Gtk
        from plunderhub.ui import treasure_map
        deadline = time.monotonic() + 10
        while getattr(window, "_tm_view", None) is None and time.monotonic() < deadline:
            Gtk.main_iteration_do(False)
        view = getattr(window, "_tm_view", None)
        assert view is not None, "the Treasure Map wasn't set up"

        def key(keyval):
            window._on_window_key_press(window, SimpleNamespace(keyval=keyval, state=0, is_modifier=False))
            perf_guard.settle(window, frames=2)

        nav = window.home_nav
        window.set_focus(None)
        try:
            key(Gdk.KEY_t)
            assert treasure_map.shown(window) is view, "T didn't open the Treasure Map"
            assert not window.scroller.get_visible(), "the library still shows under the map"
            assert window.home_nav == nav, "the map changed the page the app starts on"
            assert window.home_nav_main.get_selected_row() is window._tm_row, "the map's sidebar row isn't selected"
            perf_guard.assert_calm(window, "Treasure Map", idle=False)
            if view.grid.items:
                window._main_move_focus("right")
                # the window's own focus, not has_focus(): that is False too while another program is in front
                # (KDE leaves a self-test started in the background behind the user's window)
                assert window.get_focus() is view.grid and view.grid.hover in view.grid.items, \
                    "the arrows don't reach the tiles"
                key(Gdk.KEY_End)
                assert view.grid.hover is view.grid.items[-1], "End doesn't go to the last tile"
                window._main_move_focus("up")
                key(Gdk.KEY_Home)
                assert view.grid.hover is view.grid.items[0], "Home doesn't go to the first tile"
                window._main_move_focus("left")
                assert window.get_focus() is not view.grid, "left from the first tile doesn't go to the sidebar"
            window.set_focus(None)
            key(Gdk.KEY_t)
            assert treasure_map.shown(window) is None and window.scroller.get_visible(), "T didn't close the map"
            assert window.home_nav == nav, "closing the map didn't go back to the library page"
        finally:
            if treasure_map.shown(window) is not None:
                window._set_home_nav(nav)
            window._home_select_nav_row()
    steps.append(_step("performance: the Treasure Map", calm_treasure_map))

    def calm_bounty_board():
        from plunderhub.core import bounty
        from plunderhub.ui import bounty_board
        view = getattr(window, "_bb_view", None)
        assert view is not None, "the Bounty Board wasn't set up"
        now = time.time()
        view.offers = [bounty.Offer("t1", "epic", "Self-test Bounty", "https://example.org/", starts=now - 60,
                                    ends=now + 3 * 86400, price="9.99 EUR", description="A test offer.",
                                    genres=["Indie"]),
                       bounty.Offer("t2", "gog", "Second Bounty", "https://example.org/", starts=now - 60,
                                    ends=now + 3600)]
        view._fill()
        nav = window.home_nav
        try:
            window._set_home_nav("bounty")
            assert bounty_board.shown(window) is view, "the Bounty Board didn't open"
            assert not window.scroller.get_visible(), "the library still shows under the Bounty Board"
            assert window.home_nav == nav, "the Bounty Board changed the page the app starts on"
            perf_guard.assert_calm(window, "Bounty Board", idle=False)
            # a click on a poster: the landscape poster window, never bigger than the screen
            from plunderhub.gi_setup import screen_room
            poster = bounty_board.PosterWindow(window, view.offers[0], None)
            try:
                perf_guard.settle(poster.dialog, frames=2)
                room = screen_room(window)
                alloc = poster.dialog.get_allocation()
                assert room is None or (alloc.width <= room[0] and alloc.height <= room[1]), \
                    f"the poster window ({alloc.width} x {alloc.height}) is bigger than the screen ({room})"
                perf_guard.assert_calm(poster.dialog, "the Bounty Board's poster window")
            finally:
                poster.close()
            window._set_home_nav("map")
            assert bounty_board.shown(window) is None, "the Treasure Map left the Bounty Board open"
        finally:
            window._set_home_nav(nav)
            view.offers = []
            view._fill()
    steps.append(_step("performance: the Bounty Board", calm_bounty_board))

    def calm_release_notes():
        from types import SimpleNamespace as R
        from plunderhub.ui.release_notes_window import SINCE, open_notes
        game = next(iter(window.game_index.values()), None)
        name = game.title if game is not None else "Star Citizen"
        notes = ("# GE-Proton99-2\n\nHotfix Release\n\n## Fixes\n\n- Fixed **%s** crashing at start "
                 "([#865](https://github.com/GloriousEggroll/proton-ge-custom/issues/865)).\n"
                 "  - Nested point with `PROTON_LOG=1` and https://gitlab.winehq.org/wine/wine/-/merge_requests/1\n"
                 "\n```\nPROTON_ENABLE_WAYLAND=1 %%command%%\n```\n\n---\n\n1. Numbered\n" % name)
        releases = [R(tag=f"GE-Proton99-{n}", date="2026-11-0%d" % n, size=500 << 20, notes=notes)
                    for n in (3, 2, 1)]
        builds = [R(family="ge", tag="GE-Proton99-1", latest=True)]
        notes_window = open_notes(window, window, "ge", None, releases, builds)
        try:
            assert notes_window.current == SINCE, "doesn't open on 'Since your version'"
            from plunderhub.core.release_notes import _forms
            if game is not None and _forms(name):
                assert notes_window.mention_box.get_visible(), f"no chip for {name!r} the notes mention"
            perf_guard.assert_calm(notes_window.dialog, "the release notes window")
            notes_window.listbox.select_row(notes_window.rows["GE-Proton99-2"])
            perf_guard.assert_calm(notes_window.dialog, "the release notes window (one release)")
        finally:
            notes_window.dialog.destroy()
    steps.append(_step("performance: the release notes window", calm_release_notes))

    def calm_whats_changed():
        if not window.game_index:
            return
        from plunderhub.ui.whats_changed import WhatsChanged
        good = {"proton": {"name": "Proton-GE Latest", "tag": "GE-Proton99-1", "choice": "Proton-GE Latest"},
                "options": "gamemoderun %command%", "game": "Build 1", "driver": "Mesa 1.0", "kernel": "1.0"}
        bad = dict(good, proton=dict(good["proton"], tag="GE-Proton99-2"), options="gamemoderun mangohud %command%")
        now = time.time()
        wc = WhatsChanged(window, next(iter(window.game_index.values())),
                          session={"at": now, "snap": bad, "ran": 3, "result": "failed"}, error="Steam said no",
                          by_itself=True, good={"at": now - 86400, "snap": good, "ran": 3600, "result": "ok"})
        try:
            perf_guard.assert_calm(wc.dialog, "the What changed? window")
        finally:
            wc._close()
    steps.append(_step("performance: the What changed? window", calm_whats_changed))

    def calm_game_menus():
        from plunderhub.ui.game_page import GameMenu, LauncherMenu
        menus = []
        if window.game_index:
            menus.append(("a game's menu", GameMenu(window, next(iter(window.game_index.values())), window)))
        for section in window._cached_launchers[:1]:
            menus.append(("a launcher's menu", LauncherMenu(window, section["name"], window)))
        for what, menu in menus:
            menu.popup()
            try:
                perf_guard.assert_calm(window, f"main window ({what})", root=menu, idle=False)
            finally:
                menu.popdown()
                menu.destroy()
    steps.append(_step("performance: the game and launcher menus", calm_game_menus))

    def calm_game_page():
        if not window.game_index:
            return
        from gi.repository import GLib, Gtk
        from plunderhub.ui.game_page import GamePage
        outcome = {}
        # the page's art plays on purpose: still for the check of a
        # window left alone
        animated, window.animated_covers = window.animated_covers, False

        def check() -> bool:
            page = window._game_page
            if page is None:
                return True
            try:
                perf_guard.assert_calm(page, "game page")
                if page.launch is not None:
                    page._show_tab("launch")
                    perf_guard.assert_calm(page, "game page (launch options)")
                    for key, control in page.launch.ui.items():
                        # every option has a place on one of its pages (they were sorted into groups)
                        if isinstance(control, Gtk.Widget) and key not in ("args", "fleet_card"):
                            assert control.is_ancestor(page), f"the option {key} is on no page"
                    if page.header.stays:
                        page._place_header(1.0)
                        perf_guard.assert_calm(page, "game page (header folded)")
                        page._place_header(0.0)
                        page._show_tab("overview")
                for name in ("mods", "windows"):
                    if getattr(page, name) is not None:
                        page._show_tab(name)
                        perf_guard.assert_calm(page, f"game page ({name})")
                if getattr(page, "perf", None) is not None:
                    page._show_tab("perf")
                    perf_guard.assert_calm(page, "game page (performance)")
            except AssertionError as e:
                outcome["error"] = e
            finally:
                page.response(Gtk.ResponseType.CLOSE)
            return False
        GLib.timeout_add(800, check)
        try:
            GamePage(window, next(iter(window.game_index.values())))
        finally:
            window.animated_covers = animated
        if "error" in outcome:
            raise outcome["error"]
    steps.append(_step("performance: the game page", calm_game_page))

    def launch_options_faithful():
        """The Launch options dialog shows what's saved: filled in and read
        straight back, nothing differs (11-15: the gamescope HDR switch turned
        the game's HDR on by itself while the form was filled). Reads only."""
        import copy
        from gi.repository import GLib, Gtk
        from plunderhub.core import perf_log
        from plunderhub.core.launch_options import backend_for
        from plunderhub.ui.game_page import GamePage
        games = [g for g in window.game_index.values() if backend_for(g) is not None][:6]
        problems = []
        animated, window.animated_covers = window.animated_covers, False
        try:
            for game in games:
                def check(game=game) -> bool:
                    page = window._game_page
                    if page is None:
                        return True
                    try:
                        tab = getattr(page, "launch", None)
                        if tab is not None:
                            want = copy.deepcopy(tab.loaded)
                            perf_log.bring_up_to_date(want)     # what reading the form adds by design
                            got = tab._read()                    # what Save would store
                            if got != want:
                                fields = [f for f, spec in want.__dataclass_fields__.items()
                                          if spec.compare and getattr(got, f) != getattr(want, f)]
                                problems.append(f"{game.title}: " + ", ".join(
                                    f"{f} {getattr(want, f)!r} -> {getattr(got, f)!r}" for f in fields))
                    except Exception as e:
                        problems.append(f"{game.title}: {e}")
                    finally:
                        page.response(Gtk.ResponseType.CLOSE)
                    return False
                GLib.timeout_add(300, check)
                GamePage(window, game)
        finally:
            window.animated_covers = animated
        if problems:
            raise AssertionError("the Launch options dialog shows other than what's saved: " + "; ".join(problems))
    steps.append(_step("launch options: the dialog shows what's saved", launch_options_faithful))

    def calm_card_dialog(what: str, run_dialog, wait_ms: int = 800):
        """Checks a card dialog that blocks in run(): the check is
        scheduled first (after its opening animation, if it has one),
        finds the dialog and closes it."""
        from gi.repository import GLib, Gtk
        outcome = {}
        animated, window.animated_covers = window.animated_covers, False

        def check() -> bool:
            for top in Gtk.Window.list_toplevels():
                if (isinstance(top, Gtk.Dialog) and top.get_visible()
                        and "home-launch-dialog" in top.get_style_context().list_classes()):
                    try:
                        perf_guard.assert_calm(top, what)
                    except AssertionError as e:
                        outcome["error"] = e
                    finally:
                        top.response(Gtk.ResponseType.CANCEL)
                    return False
            return True
        GLib.timeout_add(wait_ms, check)
        try:
            run_dialog()
        finally:
            window.animated_covers = animated
        if "error" in outcome:
            raise outcome["error"]

    def calm_set_sail():
        if not window.game_index:
            return
        game = next(iter(window.game_index.values()))
        calm_card_dialog("Set sail dialog", lambda: window._confirm_launch(game.title, game.uid))
    steps.append(_step("performance: the Set sail dialog", calm_set_sail))

    def calm_welcome():
        """Once she has come out of the fog and the boards hang; REST 0: as when nobody is there."""
        from plunderhub.ui import welcome_tour as wt
        rest, wt.Tour.REST = wt.Tour.REST, 0
        try:
            calm_card_dialog("welcome window", window._show_welcome, wait_ms=6000)
        finally:
            wt.Tour.REST = rest
    steps.append(_step("performance: the welcome window", calm_welcome))

    def welcome_fits_in_every_language():
        """Its pictures are there, and every card has its place over the buttons, whatever the language."""
        from gi.repository import Gtk
        from plunderhub.i18n import LANGUAGE_ORDER, STRINGS
        from plunderhub.ui import welcome_tour as wt
        for i in range(len(wt.STOPS)):
            assert (wt.ASSETS / f"stop{i}.webp").is_file(), f"the welcome window's stop {i} has no picture"
            for name in wt.STOPS[i][2] or ():
                assert (wt.ASSETS / f"{name}.webp").is_file(), f"the welcome window's picture {name} is missing"
        for leg in range(wt.LEAVING + 1):
            assert len(list(wt.ASSETS.glob(f"leg{leg}-*.webp"))) > 20, f"the welcome window's leg {leg} has no pictures"
        # a desktop without a settings service tells no DPI (-1)
        screen = Gtk.Settings.get_default()
        dpi = screen.get_property("gtk-xft-dpi")
        screen.set_property("gtk-xft-dpi", -1)
        try:
            tour = wt.Tour(window, True)
            tour._css()
            tour.let_go()
        finally:
            screen.set_property("gtk-xft-dpi", dpi)
        lang = window.lang
        try:
            for code in LANGUAGE_ORDER:
                window.lang, window.strings = code, STRINGS[code]
                tour = wt.Tour(window, True)
                tour.no_launcher = True         # the longer last page
                tour._words()
                tour._fit()
                sizes = []
                for i in range(len(wt.STOPS)):
                    card = tour._card(i)
                    tour.overlay.add_overlay(card)
                    card.show_all()
                    sizes.append(tour._card_size(card, i))
                    card.destroy()
                room = tour._card_room()
                w = tour.w
                tour.let_go()
                assert all(high <= room and wide <= w for wide, high in sizes), f"{code}: a welcome card is cut off: {sizes}, room {w} x {room}"
        finally:
            window.lang = lang
            window._init_strings()
    steps.append(_step("the welcome window fits in every language", welcome_fits_in_every_language))
    steps.append(_step("performance: the shortcuts dialog",
                       lambda: calm_card_dialog("shortcuts dialog", window._show_shortcuts_dialog)))
    steps.append(_step("performance: the Report bug card",
                       lambda: calm_card_dialog("Report bug card", window._show_bug_report)))

    def calm_captains_log():
        from plunderhub.ui import captains_log
        info = {"tag": "v9.9.9", "date": "2026-11-03",
                "notes": "## PlunderHub 9.9.9\n\nA test.\n\n- One **fix**\n  - and `a detail`\n"
                         "- [#1](https://github.com/IkrajaDev/PlunderHub/issues/1)\n"}
        calm_card_dialog("Captain's Log", lambda: captains_log.show(window, window, info, "9.9.9"),
                         wait_ms=1500)
    steps.append(_step("performance: the Captain's Log", calm_captains_log))

    def captains_log_only_after_an_update():
        """A first install marks the version seen (no log); a start after
        an update fetches it; the same version again doesn't."""
        from plunderhub.constants import APP_VERSION
        from plunderhub.ui import captains_log
        saved = dict(window.settings)
        calls = []
        real = captains_log.fetch_release_notes
        captains_log.fetch_release_notes = lambda version: calls.append(version)
        try:
            for welcome_shown, seen, expect in ((False, None, False), (True, "0.0.1", True),
                                                (True, APP_VERSION, False)):
                calls.clear()
                window.settings.pop("tip_hide", None)
                window.settings["welcome_shown"] = welcome_shown
                window.settings.pop(captains_log.SEEN_KEY, None)
                if seen:
                    window.settings[captains_log.SEEN_KEY] = seen
                if not welcome_shown:
                    window._show_welcome, real_welcome = (lambda **_k: None), window._show_welcome
                try:
                    window._maybe_show_first_run_tip()
                finally:
                    if not welcome_shown:
                        del window._show_welcome
                deadline = time.monotonic() + 3
                while not calls and time.monotonic() < deadline:
                    from gi.repository import Gtk
                    Gtk.main_iteration_do(False)
                assert bool(calls) == expect, \
                    f"welcome_shown={welcome_shown}, seen={seen}: log {'not ' if expect else ''}asked for"
                if not welcome_shown:
                    assert window.settings.get(captains_log.SEEN_KEY) == APP_VERSION, \
                        "a first install didn't mark its version seen"
        finally:
            captains_log.fetch_release_notes = real
            window.settings.clear()
            window.settings.update(saved)
            from plunderhub.core.persistence import save_settings
            save_settings(window.settings)
    steps.append(_step("the Captain's Log comes after an update, never after a first install",
                       captains_log_only_after_an_update))

    def log_keeps_personal_details_out():
        from pathlib import Path
        from plunderhub.constants import LOG_FILE
        from plunderhub.core import bug_report
        home = str(Path.home())
        marker = "self-test privacy probe"
        logger.info(f"{marker}: {home}/x userdata/123456789/c ?key=abc123 Bearer abcdef123456 a@b.org")
        with open(LOG_FILE, encoding="utf-8", errors="replace") as f:
            written = [line for line in f if marker in line][-1]
        for leak in (home + "/", "123456789", "abc123", "abcdef123456", "a@b.org"):
            assert leak not in written, f"the log kept {leak!r}: {written.strip()}"
        system = bug_report.system_text(bug_report.system_lines())
        assert home not in system, "the system info shows the home folder"
    steps.append(_step("the log and the bug report keep personal details out",
                       log_keeps_personal_details_out))

    def hero_keeps_its_colours():
        # an animated hero plays its 2nd round on from JPEGs it kept: a
        # gdk-pixbuf (glycin) update turned them grey once
        import cairo
        from plunderhub.ui import animated_hero
        frame = cairo.ImageSurface(cairo.FORMAT_ARGB32, 64, 32)
        cr = cairo.Context(frame)
        cr.set_source_rgb(0.9, 0.2, 0.1)
        cr.paint()
        pb = animated_hero._rgb_pixbuf(frame)
        ok, data = pb.save_to_bufferv("jpeg", ["quality"], ["90"])
        back = animated_hero._from_jpeg(data)
        back.flush()
        b, g, r = bytes(back.get_data())[4 * (16 * 64 + 32):4 * (16 * 64 + 32) + 3]
        assert ok and r - b > 100, f"a kept frame came back without its colours (r={r} g={g} b={b})"
    steps.append(_step("animated heroes keep their colours", hero_keeps_its_colours))

    def check_no_css_errors():
        assert not _css_errors, "; ".join(_css_errors)

    steps.append(_step("no CSS was rejected", check_no_css_errors))
    return steps


def _part(steps):
    """PLUNDERHUB_SELF_TEST_PART=2/3: that third of the steps, in their order,
    with the first (the window) and the last (the CSS) in every part - the
    parts can run side by side, each with its own config."""
    part, _slash, of = os.environ.get("PLUNDERHUB_SELF_TEST_PART", "").partition("/")
    if not of:
        return steps
    middle = steps[1:-1]
    # the performance steps take the time
    weights = [8 if name.startswith("performance") else 1 for name, _action in middle]
    total, done, mine = sum(weights), 0, []
    for step, weight in zip(middle, weights):
        if done * int(of) // total == int(part) - 1:
            mine.append(step)
        done += weight
    return [steps[0], *mine, steps[-1]]


def run(window) -> None:
    from gi.repository import GLib

    steps = _part(_build_steps(window))
    state = {"index": 0}
    logger.info(f"[self-test] {len(steps)} steps")

    def finish() -> bool:
        if _failures:
            logger.error(f"[self-test] FAILED - {len(_failures)} step(s):")
            for failure in _failures:
                logger.error(f"[self-test]   {failure}")
        else:
            logger.info("[self-test] PASSED")
        window.get_application().quit()
        return False

    def next_step() -> bool:
        if state["index"] >= len(steps):
            return finish()
        name, action = steps[state["index"]]
        state["index"] += 1
        try:
            action()
            logger.info(f"[self-test] ok   {name}")
        except Exception as e:
            _failures.append(f"{name}: {e}")
            logger.error(f"[self-test] FAIL {name}: {e}\n"
                         f"{traceback.format_exc()}")
        GLib.timeout_add(_STEP_INTERVAL_MS, next_step)
        return False

    def give_up() -> bool:
        if state["index"] < len(steps):
            _failures.append(f"timed out at step {state['index'] + 1}/{len(steps)}")
            finish()
        return False

    GLib.timeout_add_seconds(_TIMEOUT_SECONDS, give_up)
    GLib.timeout_add(_STEP_INTERVAL_MS, next_step)


def exit_code() -> int:
    return 1 if (_failures or _css_errors) else 0


def finish_process() -> None:
    sys.exit(exit_code())
