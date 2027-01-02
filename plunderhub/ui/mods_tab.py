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
"""The game page's Mods tab: drop a mod or a patch - an installer or an
archive - and it's recognised and put in by itself
(core/mod_install.py). Under it the mods in the game, each to switch off or
take out. What's missing (umu or Faugus, 7-Zip) is installed from here."""

import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from plunderhub.core import anticheat, bg3, mod_count, mod_fetch, mod_found, mod_known, mod_needs, mod_install as mi, mod_prefix
from plunderhub.core.utils import detect_linux_distro_family, format_bytes, immutable_system
from plunderhub.constants import CACHE_DIR
from plunderhub.gi_setup import Gdk, GdkPixbuf, GLib, Gtk, Pango
from plunderhub.logging_setup import logger
from plunderhub.ui.progress_card import Stepper, card_dialog

ARCHIVES = (".zip", ".7z", ".rar")      # what's offered to pick; a dropped .tar.gz works too
AMBER = "#e8a33d"
MODS_CACHE = CACHE_DIR / "mods"


# --- small parts, the Windows tab's too ------------------------------------------------------------

def label(text: str, css: Optional[str] = None, wrap: bool = False, centre: bool = False) -> Gtk.Label:
    lab = Gtk.Label(label=text, xalign=0.5 if centre else 0)
    if wrap:
        lab.set_line_wrap(True)
        lab.set_max_width_chars(70)
    if centre:
        lab.set_justify(Gtk.Justification.CENTER)
    if css:
        lab.get_style_context().add_class(css)
    return lab


def card(spacing: int = 0) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)
    box.get_style_context().add_class("gp-card")
    return box


def separator() -> Gtk.Separator:
    sep = Gtk.Separator()
    sep.get_style_context().add_class("gm-sep")
    return sep


def button(text: str, action: Callable) -> Gtk.Button:
    b = Gtk.Button(label=text)
    b.set_valign(Gtk.Align.CENTER)
    b.connect("clicked", lambda *_: action())
    return b


def clear(box: Gtk.Container) -> None:
    for child in box.get_children():
        box.remove(child)
        child.destroy()


def row(title: str, sub: Optional[str], control: Optional[Gtk.Widget]) -> Gtk.Box:
    """A settings row whose long title is cut: it never widens the window."""
    from plunderhub.ui.game_page import LaunchOptionsTab
    line = LaunchOptionsTab._row(None, title, sub, control)
    name = line.get_children()[0].get_children()[0].get_children()[0]
    name.set_ellipsize(Pango.EllipsizeMode.END)
    if len(title) > 50:
        name.set_tooltip_text(title)
    return line


def install_button(app, page: Gtk.Window, tool: str, done: Callable) -> Gtk.Button:
    """The amber one that stands where a missing tool's own button would."""
    from plunderhub.ui.game_page import _icon
    b = Gtk.Button()
    b.get_style_context().add_class("gp-tool-missing")
    b.set_relief(Gtk.ReliefStyle.NONE)
    b.set_valign(Gtk.Align.CENTER)
    inner = Gtk.Box(spacing=6)
    inner.pack_start(_icon("triangle-alert-symbolic", 16, AMBER), False, False, 0)
    inner.pack_start(Gtk.Label(label=app._("install_btn")), False, False, 0)
    b.add(inner)
    b.connect("clicked", lambda *_: put_on(app, page, tool, done))
    return b


def tool_name(tool: str) -> str:
    from plunderhub.core.tools import TOOLS_BY_ID
    return "Faugus Launcher" if tool == "Faugus" else TOOLS_BY_ID[tool].name


def put_on(app, page: Gtk.Window, tool: str, done: Callable) -> None:
    """Installs it in Shipwright's own window; done() once that's closed."""
    from plunderhub.ui import launcher_tasks as lt
    ident = "Faugus" if tool == "Faugus" else tool_name(tool)
    lt.start_batch(app, page, [lt.BatchItem(tool, tool_name(tool), "install", logo=ident)], lambda *_a: done())


def runner_tool() -> str:
    """What brings umu-run: its own package where there's one (Arch), else Faugus."""
    return "umu" if detect_linux_distro_family() == "arch" and not immutable_system() else "Faugus"


def running(app, game, page: Gtk.Window) -> bool:
    """Files in use can't be changed under the game."""
    if not app._is_game_running(game.uid) and game.uid not in app.launching_uids:
        return False
    app._card_dialog(app._("md_running_title"), app._("md_running_text"),
                     [(app._("dialog_ok"), Gtk.ResponseType.CLOSE, "ghost")], icon_name="circle-alert-symbolic",
                     transient_for=page)
    return True


# --- picking a file ----------------------------------------------------------------------------------

def _downloads(ends=ARCHIVES):
    """Installers and archives in Downloads and on the desktop, the newest first."""
    found, home = {}, Path.home()
    special = (GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD),
               GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DESKTOP))
    for root in {Path(p) for p in special if p} | {home / "Downloads"}:
        if root == home or not root.is_dir():
            continue
        for here, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith(".")] if Path(here) == root else []
            for name in files:
                if name.lower().endswith(mi.INSTALLERS + ends):
                    at = Path(here) / name
                    try:
                        found[at] = at.stat()
                    except OSError:
                        pass
    return sorted(found.items(), key=lambda i: -i[1].st_mtime)[:60]


def _day(app, when: float) -> str:
    return time.strftime("%Y. %m. %d." if getattr(app, "lang", "") == "hu" else "%Y-%m-%d", time.localtime(when))


def _system_chooser(app, parent: Gtk.Window, title: str, folder: Optional[str] = None, ends=()) -> Optional[str]:
    """GTK's own file window, at a size that fits over the game's page."""
    _ = app._
    dlg = Gtk.FileChooserDialog(title=title, transient_for=parent, modal=True,
                                action=Gtk.FileChooserAction.SELECT_FOLDER if folder else Gtk.FileChooserAction.OPEN)
    dlg.add_button(_("dialog_cancel"), Gtk.ResponseType.CANCEL)
    dlg.add_button(_("sw_open"), Gtk.ResponseType.ACCEPT)
    if folder:
        dlg.set_current_folder(folder)
    else:
        only = Gtk.FileFilter()
        only.set_name(_("md_filter"))
        for end in mi.INSTALLERS + mi.ARCHIVES + ends:
            only.add_pattern("*" + end)
            only.add_pattern("*" + end.upper())
        dlg.add_filter(only)
        dlg.set_current_folder(GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD) or str(Path.home()))
    dlg.connect("map", lambda d: GLib.idle_add(lambda: d.resize(860, 540) and False))
    got = dlg.get_filename() if dlg.run() == Gtk.ResponseType.ACCEPT else None
    dlg.destroy()
    return got


def pick_file(app, parent: Gtk.Window, ends=()) -> Optional[str]:
    """A card with the newest downloads (ends: this game's own files too); "Somewhere else" is the system's chooser."""
    from plunderhub.ui.game_page import _icon
    _ = app._
    dlg, column = card_dialog(parent, _("md_pick_btn"))
    column.set_size_request(600, -1)
    chosen: List[Optional[str]] = [None]
    column.pack_start(label(_("md_pick_title"), "home-launch-title"), False, False, 0)
    column.pack_start(label(_("md_pick_sub"), "gp-note"), False, False, 0)
    box = Gtk.ListBox()
    box.get_style_context().add_class("pfx-pick-list")
    box.set_activate_on_single_click(True)
    box.set_selection_mode(Gtk.SelectionMode.NONE)
    nothing = label(_("md_pick_none"), "gp-note", centre=True)
    nothing.set_margin_top(40)
    nothing.show()
    box.set_placeholder(nothing)
    for path, st in _downloads(ARCHIVES + ends):
        item = Gtk.ListBoxRow()
        item.path = str(path)
        line = Gtk.Box(spacing=12)
        line.get_style_context().add_class("pfx-pick-row")
        line.pack_start(_icon("app-window-symbolic" if path.suffix.lower() in mi.INSTALLERS else "package-symbolic", 20,
                              app._home_accent_hex()), False, False, 0)
        name = label(path.name, "pfx-pick-name")
        # the whole name, on two lines if need be: a version or a translator's name is what tells them apart
        name.set_line_wrap(True)
        name.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        name.set_lines(2)
        name.set_ellipsize(Pango.EllipsizeMode.END)
        name.set_max_width_chars(40)            # never widens the card
        name.set_tooltip_text(path.name)
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        texts.pack_start(name, False, False, 0)
        texts.pack_start(label(f"{_day(app, st.st_mtime)}  ·  {format_bytes(st.st_size)}", "gp-note"), False, False, 0)
        line.pack_start(texts, True, True, 0)
        item.add(line)
        box.add(item)
    scroller = Gtk.ScrolledWindow()
    scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroller.set_overlay_scrolling(False)
    for css in ("pfx-pick-scroll", "settings-scroll"):
        scroller.get_style_context().add_class(css)
    scroller.set_size_request(-1, 320)
    scroller.set_margin_top(10)
    scroller.add(box)
    column.pack_start(scroller, True, True, 0)
    buttons = Gtk.Box(spacing=10)
    buttons.set_margin_top(14)
    other, no = app._dialog_button(_("md_elsewhere"), "ghost"), app._dialog_button(_("dialog_cancel"), "ghost")
    buttons.pack_start(other, False, False, 0)
    buttons.pack_end(no, False, False, 0)
    column.pack_start(buttons, False, False, 0)

    def finish(path: Optional[str]):
        chosen[0] = path
        dlg.response(Gtk.ResponseType.OK if path else Gtk.ResponseType.CANCEL)

    def elsewhere(*_a):
        path = _system_chooser(app, dlg, _("md_pick_title"), ends=ends)
        if path:
            finish(path)
    box.connect("row-activated", lambda _l, r: finish(r.path))
    other.connect("clicked", elsewhere)
    no.connect("clicked", lambda *_a: finish(None))
    column.show_all()
    app._enter_dimmed_dialog()
    try:
        dlg.run()
    finally:
        app._exit_dimmed_dialog()
        dlg.destroy()
    return chosen[0]


# --- the tab -----------------------------------------------------------------------------------------

class ModsTab(Gtk.Box):
    STEPS = ("look", "install", "place")
    AT = {"look": "look", "unpack": "look", "prepare": "look", "mirror": "look", "place": "place"}

    def __init__(self, app, game, page, prefix: Optional[str]):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self.app, self.game, self.page, self.prefix = app, game, page, prefix
        self._ = app._
        self.accent = app._home_accent_hex()
        self.folder = mi.game_folder(game)
        self.version = mi.game_version(game)
        self.store = mi.ModStore(Path(self.folder), self.version)
        self.job: Optional[mi.Job] = None
        self.stepper: Optional[Stepper] = None
        self.queue: List[str] = []
        self.found = mod_found.Found()
        self.fetching: Optional[Tuple[str, Optional[str]]] = None       # a need being got: its name and page
        self.fetch_dir: Optional[Path] = None
        self.lacks: Dict[str, List[mod_needs.Need]] = {}        # mod -> what it needs and isn't there
        self.hints: List[str] = []       # what's to be known about modding this game: "loader", "online", "cheat", "inside"
        self.under: Dict[str, Dict[str, int]] = {}              # mod -> those whose files lie over its own
        self.gone = False
        self.set_border_width(22)
        self.top = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.need = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for part in (self.need, self.top, self.list):
            self.pack_start(part, False, False, 0)
        self.drop()
        self._accept_drops()
        self.fill_list()
        self.fill_need()
        self.connect("destroy", self._closed)
        if self.store.load():
            self._in_back(self._fit)        # a prefix made since is told now
        self._in_back(self._seek)

    def _closed(self, *_a):
        self.gone = True
        if self.job is not None:
            self.job.cancel()
        self._fetched_out()

    def _in_back(self, work: Callable) -> None:
        threading.Thread(target=work, name="plunderhub-mods", daemon=True).start()

    def _seek(self) -> None:
        """The mods that were here before this tab, or came in another way."""
        found, (lacks, under, hints) = self._found_now(), self._told_now()

        def back():
            if not self.gone and (found, lacks, under, hints) != (self.found, self.lacks, self.under, self.hints):
                self.found, self.lacks, self.under, self.hints = found, lacks, under, hints
                self.fill_list()
            return False
        GLib.idle_add(back)

    def _found_now(self) -> mod_found.Found:
        try:
            found = mod_found.find(self.game, Path(self.folder), self.store.taken())
            away, found.off = mod_prefix.strangers(self.store, self._prefix_now()[0])
            mod_count.remember(self.game, len(found.mods))      # those away are counted there
            found.mods.update(away)
            GLib.idle_add(self.app.refresh_card_marks)
            return found
        except Exception:
            logger.exception("Mods: the game's folder couldn't be looked through")
            return mod_found.Found()

    def _told_now(self):
        """What each mod lacks, which lie over which, and what this game asks of the player."""
        try:
            return mod_needs.missing(self.store), self.store.conflicts(), self._hints_now()
        except Exception:
            logger.exception("Mods: what they need couldn't be told")
            return {}, {}, []

    def _hints_now(self) -> List[str]:
        on = [m for m in self.store.load() if m.on]
        folder, out = Path(self.folder), []
        if any(rel.lower().endswith("start_protected_game.exe") for m in on for rel in m.files):
            out.append("online")
        elif anticheat.of(self.game.uid, self.game.title) is not None:
            out.append("cheat")             # said before the first mod goes in
        if not on:
            return out
        line = mod_known.loader_line(folder)
        if line is not None:
            from plunderhub.core.launch_options import backend_for
            backend = backend_for(self.game)
            if backend is not None and self.game.launcher == "Steam":
                opts = backend.load(self.game)
                # Proton-GE starts Starfield's by itself (protonfixes), nothing does Dark Souls III's
                own = line[0].startswith("sfse") and "GE" in (opts.proton or backend.default_tool())
                if not own and line[0] not in " ".join([*opts.wrappers, opts.raw or ""]):
                    out.append("loader")
        if self._past_loader() is not None:
            out.append("loader")
        if mod_known.turned_on_inside(folder):
            out.append("inside")
        if bg3.is_it(folder) and any(not bg3.paks_of([rel]) for m in on for rel in m.files) and not self._launcher_skipped():
            out.append("mismatch")          # the Script Extender has to lie beside the game's own files
        return out

    def _launcher_skipped(self) -> bool:
        from plunderhub.core.launch_options import LARIAN_SKIP_ARG, backend_for
        backend = backend_for(self.game)
        if backend is None or bg3.native_users(Path(self.folder)) is not None:
            return True             # nothing to set there
        opts = backend.load(self.game)
        return LARIAN_SKIP_ARG in opts.args.split()

    def _skip_launcher(self) -> None:
        """Larian's launcher is gone past: the game starts at once."""
        from plunderhub.core.launch_options import LARIAN_SKIP_ARG, with_arg

        def change(opts):
            opts.args = with_arg(opts.args, LARIAN_SKIP_ARG, True)
        self._set_option(change)

    def _set_option(self, change: Callable) -> None:
        """Changes the game's launch options, and the tab beside this one that shows them."""
        from plunderhub.core.launch_options import backend_for
        backend = backend_for(self.game)
        if backend is None:
            return
        try:
            opts = backend.load(self.game)
        except Exception:
            logger.exception("Mods: the launch options couldn't be read")
            return
        change(opts)
        if self.app._lo_save(self.game, backend, opts, self.page):
            launch = getattr(self.page, "launch", None)
            if launch is not None:
                launch.changed_elsewhere(change)
            self._in_back(self._seek)

    def _past_loader(self) -> Optional[Path]:
        """The script extender the launcher goes past: it starts the game itself, not the game's
        small launcher that the extender stands in for. (Steam starts the small one.)"""
        from plunderhub.core import running_detector as rd
        from plunderhub.core.launch_options import backend_for
        game = self.game
        backend = backend_for(game)
        if backend is None or game.launcher not in ("Heroic", "Lutris", "Faugus") or "target_exe" in backend.unsupported(game):
            return None
        started = backend.load(game).target_exe
        if not started and game.launcher == "Heroic":
            from plunderhub.core.gog_direct import _play_task
            ident = game.uid.rsplit(":", 1)[-1]
            started = rd._heroic_executables().get(ident) or (_play_task(Path(self.folder), ident) or ("",))[0]
        return mod_known.skipped_loader(Path(self.folder), started or "")

    def _start_loader(self) -> None:
        """Its loader in the game's place, in Steam's launch options."""
        line, past = mod_known.loader_line(Path(self.folder)), self._past_loader()

        def change(opts):
            if past is not None:
                opts.target_exe = str(past)
            else:
                opts.wrappers = [*opts.wrappers, *line[1]]
        if line is not None or past is not None:
            self._set_option(change)

    def _hint(self, hint: str) -> Gtk.Widget:
        from plunderhub.ui.game_page import _icon
        note = Gtk.Box(spacing=12)
        note.get_style_context().add_class("gp-notice")
        note.pack_start(_icon("dialog-information-symbolic", 18), False, False, 0)
        note.pack_start(label(self._(f"md_hint_{hint}"), None, True), True, True, 0)
        if hint == "loader":
            note.pack_end(button(self._("md_hint_go"), self._start_loader), False, False, 0)
        elif hint == "mismatch":
            note.pack_end(button(self._("md_hint_skip"), self._skip_launcher), False, False, 0)
        return note

    def _prefix_now(self) -> Tuple[Optional[str], bool]:
        """(the game's prefix, it's a Linux version that has none)."""
        from plunderhub.core.launch_options import backend_for
        try:
            backend = backend_for(self.game)
            info = backend.prefix(self.game) if backend is not None else None
        except Exception as e:  # noqa: BLE001 - a launcher's file not readable now
            logger.info(f"Mods: the prefix of {self.game.title} not read: {e}")
            return self.prefix, False
        return (info.prefix, info.problem == "pfx_native") if info is not None else (None, True)

    def played(self) -> None:
        """The game quit: its first start may have made its prefix."""
        def work():
            self._fit()
            GLib.idle_add(lambda: not self.gone and self.job is None and self.fill_list() and False)
        self._in_back(work)

    def _first_start(self) -> Optional[Gtk.Widget]:
        """The line that says a mod here waits for the game's first start."""
        self.prefix, native = self._prefix_now()
        if native or not mod_prefix.waits_for_prefix(self.store, self.prefix):
            return None
        from plunderhub.ui.game_page import _icon
        app, game = self.app, self.game
        note = Gtk.Box(spacing=12)
        note.get_style_context().add_class("gp-notice")
        note.pack_start(_icon("dialog-information-symbolic", 18), False, False, 0)
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        texts.pack_start(label(self._("md_first_title"), None, True), False, False, 0)
        texts.pack_start(label(self._("md_first_text"), "gp-note", True), False, False, 0)
        note.pack_start(texts, True, True, 0)
        note.pack_end(button(self._("md_first_go"), lambda: app.request_launch(
            game.launch_cmd, game.title, game.env, game.uid, game.install_dir)), False, False, 0)
        return note

    def _fit(self) -> None:
        self.prefix = self._prefix_now()[0]
        still = not self.app._is_game_running(self.game.uid) and self.game.uid not in self.app.launching_uids
        try:
            if still:
                mod_needs.settle(self.store)
            mod_prefix.fit(self.store, self.prefix)
            if still and mod_needs.settle(self.store):      # the game's own list had it
                mod_prefix.fit(self.store, self.prefix)
        except Exception:
            logger.exception("Mods: the game's prefix couldn't be fitted")

    # what's missing ------------------------------------------------------------------------------

    def fill_need(self):
        clear(self.need)
        missing = mi.find_umu() is None
        if missing:
            box = card()
            tool = runner_tool()
            box.pack_start(row(tool_name(tool), self._("md_need_runner"),
                               install_button(self.app, self.page, tool, self.installed)), False, False, 0)
            self.need.pack_start(box, False, False, 0)
        self.need.show_all()
        self.need.set_visible(missing)

    def installed(self, then: Optional[Callable] = None):
        """Faugus fetches umu-run on its first start only: done for it here."""
        def work():
            if mi.find_umu() is None:
                from plunderhub.core.faugus_add import faugus_status, fetch_runner
                site = faugus_status()[1]
                if site is not None:
                    fetch_runner(site)

            def back():
                if not self.gone:
                    self.fill_need()
                    if then:
                        then()
                return False
            GLib.idle_add(back)
        self._in_back(work)

    # the top part: where a file is dropped, then how it gets on ---------------------------------------

    def put(self, widget: Gtk.Widget):
        self.stepper = None
        self.idle = False
        clear(self.top)
        self.top.pack_start(widget, False, False, 0)
        self.top.show_all()

    def drop(self):
        """Large while the game has no mods, one low strip above the list after that."""
        from plunderhub.ui.game_page import _icon
        _ = self._
        small = self.small = bool(self.store.load() or self.found.mods)
        b = self.app._dialog_button(_("md_pick_btn"), "accent")
        b.connect("clicked", lambda *_a: self.browse())
        title = label(_("md_drop_title"), "md-title", centre=not small)
        about = label(_("md_drop_sub"), "gp-note", centre=not small)
        zone = self.zone = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL if small else Gtk.Orientation.VERTICAL,
                                   spacing=14 if small else 6)
        zone.get_style_context().add_class("md-drop")
        zone.pack_start(_icon("system-software-install-symbolic", 26 if small else 38, self.accent), False, False, 0)
        for line in (title, about):
            line.set_ellipsize(Pango.EllipsizeMode.END)
        if small:
            zone.get_style_context().add_class("md-small")
            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            texts.set_valign(Gtk.Align.CENTER)
            texts.pack_start(title, False, False, 0)
            texts.pack_start(about, False, False, 0)
            zone.pack_start(texts, True, True, 0)
            b.set_valign(Gtk.Align.CENTER)
            zone.pack_end(b, False, False, 0)
        else:
            zone.pack_start(title, False, False, 0)
            zone.pack_start(about, False, False, 0)
            b.set_halign(Gtk.Align.CENTER)
            b.set_margin_top(8)
            zone.pack_start(b, False, False, 0)
        self.put(zone)
        self.idle = True

    def _accept_drops(self):
        """Anywhere on the tab, not only on the strip - while nothing is being installed."""
        # without HIGHLIGHT: GTK's own thin box round the whole tab; the dashed strip lights up instead
        self.drag_dest_set(Gtk.DestDefaults.MOTION | Gtk.DestDefaults.DROP, [], Gdk.DragAction.COPY)
        self.drag_dest_add_uri_targets()
        self.connect("drag-motion", lambda *_a: self.idle and self.zone.get_style_context().add_class("md-over") and False)
        self.connect("drag-leave", lambda *_a: self.idle and self.zone.get_style_context().remove_class("md-over"))

        def got(_w, _c, _x, _y, data, _i, _t):
            paths = []
            for uri in data.get_uris() or ():
                try:
                    paths.append(GLib.filename_from_uri(uri)[0])
                except GLib.Error:
                    pass
            if paths and self.idle:
                GLib.idle_add(lambda: self.take_all(paths) and False)
        self.connect("drag-data-received", got)

    def browse(self):
        path = pick_file(self.app, self.page, mod_known.ends(Path(self.folder)))
        if path:
            self.take_all([path])

    def take_all(self, paths: List[str]):
        self.queue = paths[1:]
        self.take(paths[0])

    # everything by itself from here on
    def take(self, path: str, password: Optional[str] = None):
        if running(self.app, self.game, self.page):
            return
        self.path = path
        self.working(Path(path).name)
        mine: List[mi.Job] = []

        def tell(step, **more):
            GLib.idle_add(lambda: not self.gone and self.job is mine[0] and self.told(step, **more) and False)
        mine.append(mi.Job(self.folder, path, tell, password, self.version))
        self.job = mine[0]
        self.job.start()

    def working(self, name: str):
        _ = self._
        box = card(8)
        title = label(name, "md-title", centre=True)
        title.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        box.pack_start(title, False, False, 0)
        stepper = Stepper([(k, _(f"md_step_{k}")) for k in self.STEPS])
        box.pack_start(stepper, False, False, 0)
        self.said = label("", "gp-note", True, True)
        box.pack_start(self.said, False, False, 0)
        self.row = Gtk.Box(spacing=10)
        self.row.set_halign(Gtk.Align.CENTER)
        box.pack_start(self.row, False, False, 0)
        self.put(box)
        self.stepper = stepper
        self.buttons((_("dialog_cancel"), "ghost", self.stop))

        def beat():
            if self.gone or self.stepper is not stepper:
                return False
            stepper.tick()
            return True
        GLib.timeout_add(33, beat)

    def buttons(self, *specs):
        clear(self.row)
        for text, kind, action in specs:
            b = self.app._dialog_button(text, kind)
            b.connect("clicked", lambda _b, a=action: a())
            self.row.pack_start(b, False, False, 0)
        self.row.show_all()

    def stop(self):
        self._fetched_out()
        job, self.job, self.queue = self.job, None, []
        if job is not None:
            job.cancel()
        self.drop()

    def told(self, step: str, **more):
        if step == "done":
            self.job = None
            self.app.refresh_card_marks()
            return self.done(more["mod"])
        if step == "error":
            self.job = None
            return self.trouble(more["error"])
        if step == "ask":
            return self.ask(more["folders"])
        if step == "program":
            return self.ask_program(more["names"])
        if step == "choose":
            return self.choose(more["fomod"], [], {})
        if self.stepper is None:
            return
        at = self.AT.get(step, "install")
        for i, key in enumerate(self.STEPS):
            n = self.STEPS.index(at)
            self.stepper.set_state(key, "done" if i < n else "active" if i == n else "pending")
        text = self._(f"md_doing_{step}")
        if step == "part":
            from plunderhub.ui.windows_tab import part_name
            text = text.format(part=part_name(self.app, more["verb"]))
        self.said.set_text(text)

    def message(self, icon_name: str, colour: str, title: str, text: str, *specs):
        from plunderhub.ui.game_page import _icon
        box = card(8)
        box.pack_start(_icon(icon_name, 38, colour), False, False, 0)
        box.pack_start(label(title, "md-title", True, True), False, False, 0)
        if text:
            box.pack_start(label(text, "gp-note", True, True), False, False, 0)
        self.extra = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.extra.set_halign(Gtk.Align.CENTER)
        box.pack_start(self.extra, False, False, 0)
        self.row = Gtk.Box(spacing=10)
        self.row.set_halign(Gtk.Align.CENTER)
        self.row.set_margin_top(6)
        box.pack_start(self.row, False, False, 0)
        self.put(box)
        self.buttons(*specs)

    def done(self, mod: mi.Mod):
        """Said once the game has been told of it and it's known what it still needs."""
        self.fill_list()
        if self.queue:
            self._in_back(lambda: (self._fit(), self._seek()))
            return self.take(self.queue.pop(0))

        asked = self.fetching is not None       # one a mod needed: on with the next, if there's more

        def work():
            try:
                self._fit()
                told = self._told_now()[0]
                lacks = told.get(mod.id) or (next((n for n in told.values() if self._to_get(n)), None) if asked else None)
            except Exception:
                logger.exception("Mods: the game couldn't be told of it")
                lacks = None

            def back():
                if not self.gone and self.job is None:
                    self._done(mod, lacks)
                return False
            GLib.idle_add(back)
            self._seek()
        self._in_back(work)

    def _done(self, mod: mi.Mod, lacks) -> None:
        _ = self._
        self._fetched_out()
        if lacks:
            need = self._to_get(lacks)
            return self.message("triangle-alert-symbolic", AMBER, _("md_done_lacks_title"),
                                _("md_lacks") + " " + ", ".join(name for name, _page in lacks) + "\n" + _("md_lacks_then"),
                                *([(_("update_later_btn"), "ghost", self.drop),
                                   (_("md_get").format(name=need[0]), "accent", lambda: self.get(*need))] if need else
                                  [(_("dialog_ok"), "accent", self.drop)]))
        ok = (_("dialog_ok"), "accent", self.drop)
        had = sum(f["had"] for f in mod.files.values())
        text = _("md_done_text").format(n=len(mod.files)) + (" " + _("md_done_replaced").format(n=had) if had else "")
        self.message("emblem-ok-symbolic", self.accent, _("md_done_title"), text, ok)

    # what a mod still needs, put in with one button -----------------------------------------------

    def _fetched_out(self) -> None:
        """Whatever was being fetched or waited for is over, and its file gone."""
        self.fetching = None
        folder, self.fetch_dir = self.fetch_dir, None
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)

    @staticmethod
    def _to_get(lacks):
        """The first that isn't here at all; one that's here waits for another."""
        return next((n for n in lacks if n[1] != ""), None)

    def get(self, name: str, page: Optional[str]) -> None:
        """Fetched from its maker's releases; else the player is led to its page."""
        if self.job is not None or running(self.app, self.game, self.page):
            return
        self._fetched_out()
        self.queue = []
        need = self.fetching = (name, page)
        if not mod_fetch.can(name, Path(self.folder)):
            return self.guide(name, page)
        MODS_CACHE.mkdir(parents=True, exist_ok=True)
        folder = self.fetch_dir = Path(tempfile.mkdtemp(prefix="fetch-", dir=MODS_CACHE))
        self.path = name
        self.working(name)
        self.stepper.set_state("look", "active")
        self.said.set_text(self._("md_doing_fetch").format(n=0))
        over = lambda: self.gone or self.fetch_dir != folder

        def said(n: int):
            def show():
                if not over() and self.stepper is not None:
                    self.said.set_text(self._("md_doing_fetch").format(n=n))
                return False
            GLib.idle_add(show)

        def work():
            file, error = None, None
            try:
                file = mod_fetch.fetch(name, Path(self.folder), folder, said, over)
            except Exception as e:
                logger.warning(f"Mods: {name} couldn't be fetched: {e}")
                error = e

            def back():
                if over():
                    shutil.rmtree(folder, ignore_errors=True)
                elif file is not None:
                    self.take(str(file))
                elif isinstance(error, mi.ModError):
                    self.trouble(error)
                elif isinstance(error, mod_fetch.FetchError) and error.kind == "version":
                    self.guide(*need)
                else:
                    self.message("triangle-alert-symbolic", AMBER, self._("md_get_failed_title").format(name=name),
                                 self._("md_get_failed_text"), (self._("dialog_cancel"), "ghost", self.stop),
                                 (self._("md_guide_open"), "ghost", lambda: self.guide(*need, True)),
                                 (self._("md_again"), "accent", lambda: self.get(*need)))
                return False
            GLib.idle_add(back)
        self._in_back(work)

    def guide(self, name: str, page: Optional[str], go: bool = False) -> None:
        """What only its own page gives out: opened in the browser, and the file
        taken from Downloads once it's there."""
        _ = self._
        self._fetched_out()
        need = self.fetching = (name, page)
        address = mod_fetch.page_of(name, page, Path(self.folder), self.game.title)

        def open_it():
            from plunderhub.core.treasure import open_uri
            self.message("system-software-install-symbolic", self.accent, _("md_guide_title").format(name=name), _("md_guide_wait"),
                         (_("dialog_cancel"), "ghost", self.stop), (_("md_guide_open"), "ghost", lambda: open_uri(address)),
                         (_("md_pick_btn"), "accent", self.browse))
            self._allow_drop()
            open_uri(address)
            self._watch(need)
        if go:
            return open_it()
        self.message("system-software-install-symbolic", self.accent, _("md_guide_title").format(name=name), _("md_guide_text"),
                     (_("dialog_cancel"), "ghost", self.stop), (_("md_guide_open"), "accent", open_it))
        self._allow_drop()

    def _allow_drop(self) -> None:
        self.idle, self.small = True, bool(self.store.load() or self.found.mods)

    def _watch(self, need, seen: Optional[Dict] = None) -> None:
        """Looks at Downloads every other second until the file has come."""
        ends = mod_known.ends(Path(self.folder))
        card_, began = self.row, time.monotonic()
        before = {p: st.st_mtime_ns for p, st in _downloads(ends)} if seen is None else seen
        sizes: Dict[Path, int] = {}
        waiting = lambda: not self.gone and self.fetching is need and self.row is card_ and self.job is None

        def look():
            if not waiting() or time.monotonic() - began > 3600:
                return False
            for path, st in _downloads(ends):
                if before.get(path) == st.st_mtime_ns:
                    continue
                busy = any(path.with_name(path.name + end).exists() for end in (".part", ".crdownload", ".download"))
                if busy or not st.st_size or sizes.get(path) != st.st_size:
                    sizes[path] = st.st_size        # still coming
                    continue
                before[path] = st.st_mtime_ns
                if mod_fetch.looks_like(path.name, need[0]):
                    self.take_all([str(path)])
                else:
                    self._is_it(need, path, before)
                return False
            return True
        GLib.timeout_add(2000, look)

    def _is_it(self, need, path: Path, before: Dict) -> None:
        _ = self._

        def no():
            self.message("system-software-install-symbolic", self.accent, _("md_guide_title").format(name=need[0]), _("md_guide_wait"),
                         (_("dialog_cancel"), "ghost", self.stop), (_("md_pick_btn"), "accent", self.browse))
            self._allow_drop()
            self._watch(need, before)
        self.message("dialog-question-symbolic", self.accent, _("md_guide_this").format(name=need[0]), path.name,
                     (_("md_guide_no"), "ghost", no), (_("md_guide_yes"), "accent", lambda: self.take_all([str(path)])))

    def ask(self, folders: List[str]):
        """Neither the game nor the archive tells where the files go."""
        _ = self._
        self.message("dialog-question-symbolic", self.accent, _("md_ask_title"), _("md_ask_text"),
                     (_("dialog_cancel"), "ghost", self.stop))

        def go(folder: str):
            job = self.job
            self.working(Path(self.path).name)
            job.answer(folder)

        def other():
            picked = _system_chooser(self.app, self.page, _("md_ask_title"), folder=self.folder)
            try:
                rel = Path(picked).resolve().relative_to(Path(self.folder)) if picked else None
            except ValueError:
                return
            if rel is not None:
                go("" if str(rel) == "." else rel.as_posix())
        for folder in folders:
            self.extra.pack_start(button(folder or _("md_ask_root"), lambda f=folder: go(f)), False, False, 0)
        self.extra.pack_start(button(_("md_ask_other"), other), False, False, 0)
        self.extra.show_all()

    def ask_program(self, names: List[str]):
        """A program among the files that may be there to be run."""
        _ = self._
        self.message("dialog-question-symbolic", self.accent, _("md_program_title"), _("md_program_text"),
                     (_("dialog_cancel"), "ghost", self.stop))

        def go(name: Optional[str]):
            job = self.job
            self.working(Path(self.path).name)
            job.run_it(name)
        for name in names:
            self.extra.pack_start(button(_("md_program_run").format(name=Path(name).name), lambda n=name: go(n)),
                                  False, False, 0)
        self.extra.pack_start(button(_("md_program_files"), lambda: go(None)), False, False, 0)
        self.extra.show_all()

    def choose(self, fomod, before: List[int], picked):
        """The mod comes in versions: one page of its questions at a time."""
        _ = self._
        now = fomod.next(before[-1] if before else -1, picked)
        fomod.usual(now, picked)
        step = fomod.steps[now]
        box = card(8)
        title = label(fomod.name or Path(self.path).stem, "md-title")
        title.set_ellipsize(Pango.EllipsizeMode.END)
        box.pack_start(title, False, False, 0)
        if step.name:
            box.pack_start(label(step.name, "gp-note", True), False, False, 0)
        next_btn = self.app._dialog_button("", "accent")

        def on_toggle(_b=None):
            last = fomod.next(now, picked) is None
            child = next_btn.get_child()
            for w in ([child] if isinstance(child, Gtk.Label) else child.get_children() if child else []):
                if isinstance(w, Gtk.Label):
                    w.set_text(_("install_btn") if last else _("md_next"))
            next_btn.set_sensitive(all(picked[(now, g)] for g, group in enumerate(step.groups)
                                       if group.kind == "SelectAtLeastOne" and group.options))
        for g, group in enumerate(step.groups):
            if group.name:
                name = label(group.name, "gp-card-label")
                name.set_margin_top(6)
                box.pack_start(name, False, False, 0)
            kinds = fomod.kinds(now, g, picked)
            one = group.kind in ("SelectExactlyOne", "SelectAtMostOne")
            first = None
            if group.kind == "SelectAtMostOne":
                first = Gtk.RadioButton.new_with_label_from_widget(None, _("md_none_of_these"))
                first.set_active(not picked[(now, g)])
                first.connect("toggled", lambda b, k=(now, g): (b.get_active() and picked.__setitem__(k, set()), on_toggle()))
                box.pack_start(first, False, False, 0)
            for o, option in enumerate(group.options):
                check = Gtk.RadioButton.new_from_widget(first) if one else Gtk.CheckButton()
                first = first or (check if one else None)
                texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
                texts.set_margin_start(6)
                texts.pack_start(label(option.name, None, True), False, False, 0)
                if option.about:
                    short = option.about if len(option.about) < 260 else option.about[:250].rsplit(" ", 1)[0] + "…"
                    texts.pack_start(label(short, "gp-note", True), False, False, 0)
                    if short != option.about:
                        check.set_tooltip_text(option.about[:1500])
                line = Gtk.Box(spacing=12)
                line.pack_start(texts, True, True, 0)
                shot = self._picture(fomod.picture(option))
                if shot is not None:
                    line.pack_end(shot, False, False, 0)
                check.add(line)
                check.set_active(o in picked[(now, g)])
                check.set_sensitive(kinds[o] not in ("Required", "NotUsable") and group.kind != "SelectAll")

                def toggled(b, k=(now, g), o=o, one=one):
                    if b.get_active():
                        picked[k] = {o} if one else picked[k] | {o}
                    else:
                        picked[k] = picked[k] - {o}
                    on_toggle()
                check.connect("toggled", toggled)
                box.pack_start(check, False, False, 0)
        buttons = Gtk.Box(spacing=10)
        buttons.set_halign(Gtk.Align.CENTER)
        buttons.set_margin_top(6)
        cancel = self.app._dialog_button(_("dialog_cancel"), "ghost")
        cancel.connect("clicked", lambda *_a: self.stop())
        buttons.pack_start(cancel, False, False, 0)
        if before:
            back = self.app._dialog_button(_("md_back"), "ghost")
            back.connect("clicked", lambda *_a: self.choose(fomod, before[:-1], picked))
            buttons.pack_start(back, False, False, 0)

        def forward(*_a):
            if fomod.next(now, picked) is not None:
                return self.choose(fomod, before + [now], picked)
            job = self.job
            self.working(Path(self.path).name)
            job.choose(picked)
        next_btn.connect("clicked", forward)
        buttons.pack_start(next_btn, False, False, 0)
        box.pack_start(buttons, False, False, 0)
        self.put(box)
        on_toggle()

    @staticmethod
    def _picture(path: Optional[Path]) -> Optional[Gtk.Widget]:
        """Small, as the archive has it (.dds ones GTK can't read)."""
        if path is None:
            return None
        try:
            return Gtk.Image.new_from_pixbuf(GdkPixbuf.Pixbuf.new_from_file_at_size(str(path), 200, 112))
        except GLib.Error:
            return None

    def trouble(self, e: mi.ModError):
        _ = self._
        if e.kind == "cancelled":
            return self.drop()
        self.queue = []
        close = (_("close_btn"), "ghost", self.drop)
        again = lambda: self.take(self.path)
        if e.kind == "password":
            entry = Gtk.Entry()
            entry.set_visibility(False)
            go = lambda *_a: entry.get_text() and self.take(self.path, entry.get_text())
            entry.connect("activate", go)
            self.message("key-round-symbolic", self.accent, _("md_password_title"), _("md_password_text"), close,
                         (_("md_next"), "accent", go))
            self.extra.pack_start(entry, False, False, 0)
            self.extra.show_all()
            entry.grab_focus()
            return
        if self.fetch_dir is not None:
            again = lambda need=self.fetching: self.get(*need)
        tool = {"no_runner": runner_tool(), "no_unpacker": "7zip"}.get(e.kind)
        if tool:
            self.need.hide()
            self.message("package-symbolic", self.accent, _("md_needs_title").format(tool=tool_name(tool)),
                         _("md_needs_text"), close, (_("md_install_go_on"), "accent", lambda: put_on(
                             self.app, self.page, tool, lambda: self.installed(
                                 lambda: again() if (mi.find_umu() if e.kind == "no_runner" else mi._unpackers()) else None))))
            return
        if e.kind == "tool":
            return self.message("triangle-alert-symbolic", AMBER, _("md_tool_title").format(tool=e.detail), _("md_tool_text"), close)
        kind = e.kind if e.kind in ("broken", "nothing", "no_room") else "failed"
        self.message("triangle-alert-symbolic", AMBER, _(f"md_{kind}_title"), _(f"md_{kind}_text"), close,
                     (_("md_again"), "accent", again))

    # the mods in the game --------------------------------------------------------------------------------

    def fill_list(self):
        from plunderhub.ui.game_page import ToggleSwitch, _icon
        _ = self._
        clear(self.list)
        mods = self.store.load()
        found = self.found
        if self.idle and bool(mods or found.mods) != self.small:
            self.drop()             # the first mod came or the last one went
        if not mods and not found.mods and not found.changed:
            for hint in self.hints:
                self.list.pack_start(self._hint(hint), False, False, 0)
            return
        self.list.pack_start(label(_("md_list").upper(), "gp-card-label"), False, False, 2)
        first = self._first_start()
        if first is not None:
            self.list.pack_start(first, False, False, 0)
        for hint in self.hints:
            self.list.pack_start(self._hint(hint), False, False, 0)
        if self.store.stale_merge():
            note = Gtk.Box(spacing=12)
            note.get_style_context().add_class("gp-notice")
            note.pack_start(_icon("dialog-information-symbolic", 18), False, False, 0)
            note.pack_start(label(_("md_merge"), None, True), True, True, 0)
            self.list.pack_start(note, False, False, 0)
        box = card()
        self.list.pack_start(box, False, False, 0)
        states = self.store.states(mods) if mods else {}

        def add(line):
            if box.get_children():
                box.pack_start(separator(), False, False, 0)
            box.pack_start(line, False, False, 0)
        names = {m.id: m.name for m in mods}
        for mod in sorted(mods, key=lambda m: -m.added):
            switch = ToggleSwitch()
            switch.set_active(mod.on)
            switch.set_valign(Gtk.Align.CENTER)
            switch.connect("notify::active", lambda s, _p, m=mod: self.change(
                self.store.switch, m.id, s.get_active(), out=not s.get_active()))
            out = Gtk.Button()
            out.add(_icon("user-trash-symbolic", 16))
            out.set_valign(Gtk.Align.CENTER)
            out.set_tooltip_text(_("md_remove_tip"))
            out.connect("clicked", lambda _b, m=mod: self.change(self.store.remove, m.id, out=m.on))
            ends = Gtk.Box(spacing=12)
            lost = states[mod.id] == "overwritten"
            if lost:
                ends.pack_start(button(_("md_put_back"), lambda m=mod: self.change(self.store.again, m.id)), False, False, 0)
            over = [names[i] for i in self.under.get(mod.id, {}) if i in names] if mod.on and not lost else []
            if over:
                ends.pack_start(button(_("md_win"), lambda m=mod: self.change(self.store.win, m.id)), False, False, 0)
            lacks = self.lacks.get(mod.id)
            if lacks:
                switch.set_sensitive(mod.on)        # it wouldn't work: on by itself once all is there
                switch.set_tooltip_text(_("md_lacks_then"))
                need = self._to_get(lacks)
                if need:
                    ends.pack_start(button(_("install_btn"), lambda need=need: self.get(*need)), False, False, 0)
            ends.pack_start(switch, False, False, 0)
            ends.pack_start(out, False, False, 0)
            line = row(mod.name, _("md_overwritten") if lost else
                       _("md_files").format(n=len(mod.files)) + f"  ·  {_day(self.app, mod.added)}", ends)
            texts = line.get_children()[0]
            if lacks:
                say = GLib.markup_escape_text
                texts.pack_start(self._more(f'<span foreground="{AMBER}">{say(_("md_lacks"))}</span> ' +
                                            say(", ".join(name for name, _page in lacks))), False, False, 0)
            if over:
                texts.pack_start(self._more(GLib.markup_escape_text(_("md_under").format(name=", ".join(over)))), False, False, 0)
            if not mod.on and not lacks:
                line.get_children()[0].set_opacity(0.5)         # still here, not in the game
            add(line)
        for name, files in sorted(found.mods.items(), key=lambda x: x[0].lower()):
            switch = ToggleSwitch()
            on = name not in found.off
            switch.set_active(on)
            switch.set_valign(Gtk.Align.CENTER)
            switch.connect("notify::active", lambda _s, _p, n=name, f=files, was=on: self.change(
                self._off_found if was else self._adopt, n, f, out=was))
            out = Gtk.Button()
            out.add(_icon("user-trash-symbolic", 16))
            out.set_valign(Gtk.Align.CENTER)
            out.set_tooltip_text(_("md_found_delete"))
            out.connect("clicked", lambda _b, n=name, f=files: self._delete_found(n, f))
            ends = Gtk.Box(spacing=12)
            ends.pack_start(switch, False, False, 0)
            ends.pack_start(out, False, False, 0)
            add(row(name, _("md_files").format(n=len(files)) + "  ·  " + _("md_found"), ends))
        if found.changed:
            line = row(_("md_changed_title"), _("md_changed_text"), label(_("md_files").format(n=len(found.changed)), "gp-note"))
            line.set_tooltip_text("\n".join(found.changed[:12] + ["…"] * (len(found.changed) > 12)))
            add(line)
        self.list.show_all()

    @staticmethod
    def _more(markup: str) -> Gtk.Label:
        """One more line under a mod's name."""
        lab = label("", "gp-note", True)
        lab.set_markup(markup)
        lab.set_track_visited_links(False)
        return lab

    # one that was here before: ours from the moment it's touched
    def _adopt(self, name: str, files: List[str]):
        return bg3.adopt(self.store, name, files) if files[0].startswith("/") else self.store.adopt(name, files)

    def _off_found(self, name: str, files: List[str]):
        self.store.switch(self._adopt(name, files).id, False)

    def _delete_found(self, name: str, files: List[str]):
        _ = self._
        if self.app._card_dialog(
                _("md_found_ask").format(name=name), _("md_found_ask_text"),
                [(_("dialog_cancel"), Gtk.ResponseType.CANCEL, "ghost"), (_("md_found_delete"), Gtk.ResponseType.OK, "danger")],
                icon_name="user-trash-symbolic", transient_for=self.page) == Gtk.ResponseType.OK:
            self.change(lambda: self.store.remove(self._adopt(name, files).id), out=True)

    def _saves_ok(self) -> bool:
        """Before a mod goes out of a game whose saves hold its scripts."""
        _ = self._
        return self.app._card_dialog(
            _("md_saves_title"), _("md_saves_text"),
            [(_("dialog_cancel"), Gtk.ResponseType.CANCEL, "ghost"), (_("md_saves_go"), Gtk.ResponseType.OK, "accent")],
            icon_name="triangle-alert-symbolic", transient_for=self.page) == Gtk.ResponseType.OK

    def change(self, what: Callable, *args, out: bool = False):
        # (rebuilt once the signal is over: the row that asked is in the list)
        later = lambda: GLib.idle_add(lambda: not self.gone and self.fill_list() and False)
        if self.job is not None or running(self.app, self.game, self.page):
            return later()
        saves = out and mi.saves_need_mods(Path(self.folder))
        if saves and not self._saves_ok():
            return later()
        self.list.set_sensitive(False)

        def work():
            failed = None
            try:
                if saves:
                    self._back_up_saves()
                what(*args)
                self._fit()
            except Exception as e:
                logger.exception("Mods: the change failed")
                failed = e
            found, (lacks, under, hints) = self._found_now(), self._told_now()

            def back():
                if self.gone:
                    return False
                self.found, self.lacks, self.under, self.hints = found, lacks, under, hints
                self.fill_list()
                self.list.set_sensitive(True)
                if failed is not None:
                    room = getattr(failed, "errno", 0) == 28
                    self.app._card_dialog(self._("md_no_room_title" if room else "md_change_failed"),
                                          self._("md_no_room_text") if room else str(failed),
                                          [(self._("dialog_ok"), Gtk.ResponseType.CLOSE, "ghost")],
                                          icon_name="triangle-alert-symbolic", transient_for=self.page)
                return False
            GLib.idle_add(back)
        self._in_back(work)

    def _back_up_saves(self):
        from plunderhub.core.save_backup import back_up
        try:
            for choice in self.app.save_location_choices(self.game):
                back_up(self.game.uid, self.game.title, choice.locations, variant=choice.variant)
        except Exception as e:
            logger.warning(f"Mods: {self.game.title}'s saves weren't backed up: {e}")
