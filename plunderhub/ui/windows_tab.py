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
"""The game page's Windows tab, in place of the old Wine prefix page: a part
a game misses, found by its name or by the .dll the game names, and put in;
the two settings of Winecfg that are ever needed; and Winecfg, Winetricks,
any program and the C: folder under Tools."""

import os
import time
from pathlib import Path
from typing import Callable, Dict, Optional

from plunderhub.core import part_job, prefix_tools as pt, win_parts
from plunderhub.core.utils import format_bytes
from plunderhub.gi_setup import GLib, Gtk, Pango
from plunderhub.logging_setup import logger
from plunderhub.ui.mods_tab import button, card, clear, install_button, label, row, running, separator, tool_name

NICE = ("vcrun2022", "dotnet48", "d3dx9", "d3dcompiler_47", "corefonts", "xact")
VERSIONS = (("win11", "Windows 11"), ("win10", "Windows 10"), ("win81", "Windows 8.1"), ("win7", "Windows 7"),
            ("winxp", "Windows XP"))


def part_name(app, verb: str) -> str:
    return app._(f"wn_part_{verb}") if verb in NICE else verb


class Pick(Gtk.MenuButton):
    """A drop-down that looks as the app's own menus: a rounded card under
    the button, the current one ticked."""

    def __init__(self, options, current: str, picked: Callable, accent: str):
        super().__init__()
        self.options, self.picked, self.accent = dict(options), picked, accent
        from plunderhub.ui.game_page import _icon
        line = Gtk.Box(spacing=10)
        self.word = Gtk.Label()
        line.pack_start(self.word, True, True, 0)
        line.pack_start(_icon("pan-down-symbolic", 14, accent), False, False, 0)
        self.add(line)
        pop = Gtk.Popover()
        pop.get_style_context().add_class("game-menu")
        pop.set_transitions_enabled(False)
        pop.set_position(Gtk.PositionType.BOTTOM)
        self.col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        pop.add(self.col)
        self.set_popover(pop)
        self.show_choice(current)

    def show_choice(self, current: str):
        from plunderhub.ui.game_page import _icon
        self.current = current
        self.word.set_text(self.options.get(current, "–"))
        clear(self.col)
        for key, text in self.options.items():
            item = Gtk.Button()
            item.set_relief(Gtk.ReliefStyle.NONE)
            item.get_style_context().add_class("gm-row")
            line = Gtk.Box(spacing=18)
            line.pack_start(Gtk.Label(label=text, xalign=0), True, True, 0)
            if key == current:
                line.pack_end(_icon("object-select-symbolic", 16, self.accent), False, False, 0)
            item.add(line)
            item.connect("clicked", lambda _b, k=key: self.choose(k))
            self.col.pack_start(item, False, False, 0)
        self.col.show_all()

    def choose(self, key: str):
        self.get_popover().popdown()
        if key != self.current:
            # after the click is through: its own button is rebuilt
            GLib.idle_add(lambda: (self.show_choice(key), self.picked(key)) and False)


class WindowsTab(Gtk.Box):
    def __init__(self, app, game, page):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self.app, self.game, self.page, self.lo = app, game, page, page.launch
        self._ = app._
        self.info: pt.PrefixInfo = page.launch.prefix
        self.accent = app._home_accent_hex()
        self.job: Optional[part_job.PartJob] = None
        self.failed: Dict[str, str] = {}        # part -> why, said on its row
        self.gone = False
        self.set_border_width(22)
        self.connect("destroy", lambda *_a: setattr(self, "gone", True))
        self.ready = not self.info.problem and bool(self.info.prefix)
        if not self.ready:
            self.pack_start(self.lo._notice(self._(self.info.problem or "pfx_missing"), "dialog-information-symbolic"),
                            False, False, 0)
        self._parts_card()
        self._settings()
        self.tools = Gtk.Box()
        self.pack_start(self.tools, False, False, 0)
        self.refresh()

    def _parts_card(self):
        find = self.find = card(8)
        find.pack_start(label(self._("wn_missing"), "md-title"), False, False, 0)
        self.entry = Gtk.SearchEntry()
        self.entry.set_placeholder_text(self._("wn_search"))
        self.entry.connect("search-changed", lambda *_a: self.fill())
        find.pack_start(self.entry, False, False, 0)
        self.rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        find.pack_start(self.rows, False, False, 0)
        if self.ready:
            self.pack_start(find, False, False, 0)
            going = part_job.job_of(self.info.prefix)
            if going is not None:       # the page was closed meanwhile
                self._follow(going)

    @property
    def busy(self) -> Optional[str]:
        return self.job.verb if self.job is not None else None

    def _settings(self):
        from plunderhub.ui.game_page import ToggleSwitch
        _ = self._
        self.controls = []
        if not self.ready:
            return
        prefix = Path(self.info.prefix)
        self.version = Pick(VERSIONS, win_parts.windows_now(prefix), self.put_in, self.accent)
        window = self.window = ToggleSwitch()
        window.set_active(win_parts.own_window(prefix))
        window.connect("notify::active", lambda s, _p: self.filling or self.put_in(
            "vd=1280x720" if s.get_active() else "vd=off"))
        self.filling = False
        self.controls = [self.version, window]
        self.pack_start(self.lo._section("preferences-system-symbolic", _("wn_settings"), [
            row(_("wn_version"), _("wn_version_sub"), self.version),
            row(_("wn_window"), _("wn_window_sub"), window)]), False, False, 0)

    def refresh(self):
        """What's installed by now: the tools' buttons and the parts' list."""
        _ = self._
        from plunderhub.core.faugus_add import GE_LATEST, proton_path
        own = self.info.env.get("PROTONPATH") if self.info.mode == "umu" else None
        builds = [Path(proton_path(own))] if own else [pt.proton_of(self.info.wine)]
        self.proton = next((b for b in builds if b), None)
        src = self.script = next((s for b in builds + [Path(proton_path(GE_LATEST))] for s in [win_parts.script(b)] if s), None) \
            or pt.own_tricks_script(self.info)
        try:
            self.parts = win_parts.parts(src) if src else []
        except OSError:
            self.parts = []
        self.lacks = pt.missing_tool(self.info, ["winetricks", "-q"]) if self.ready else None
        if self.ready and not self.lacks and not self.parts:
            self.lacks = "winetricks"
        clear(self.tools)

        def control(action: str, text: str) -> Gtk.Widget:
            missing = pt.needed_tool(self.info, action) if self.ready else None
            b = install_button(self.app, self.page, missing, self.refreshed) if missing else \
                button(text, lambda: self.run(action))
            b.set_sensitive(self.ready)
            return b
        folder = button(_("sw_open"), lambda: self.lo._open_folder(os.path.join(self.info.prefix, "drive_c")))
        folder.set_sensitive(bool(self.info.prefix))
        runner = _("pfx_runner_steam") if self.info.mode == "steam" else self.info.runner
        where = row(_("wn_folder"), _("wn_folder_sub") + (f" {_('pfx_runner')}: {runner}." if runner else ""), folder)
        if self.info.prefix:
            where.set_tooltip_text(self.info.prefix)
        self.status = label("", "gp-note", True)
        self.status.set_no_show_all(True)
        self.tools.pack_start(self.lo._section("hammer-symbolic", _("pfx_tools"), [
            row("Winecfg", _("wn_winecfg_sub"), control(pt.WINECFG, _("sw_open"))),
            row("Winetricks", _("wn_tricks_sub"), control(pt.TRICKS, _("sw_open"))),
            row(_("wn_program"), _("wn_program_sub"), control(pt.RUN_EXE, _("pfx_browse"))), where, self.status]),
            True, True, 0)
        self.tools.show_all()
        self.fill()

    def refreshed(self):
        if not self.gone:
            self.refresh()

    def fill(self):
        if not self.ready:
            return
        _ = self._
        clear(self.rows)
        self.entry.set_no_show_all(bool(self.lacks))
        self.entry.set_visible(not self.lacks)
        for c in self.controls:
            c.set_sensitive(self.busy is None and not self.lacks)
        if self.lacks:
            self.rows.pack_start(row(tool_name(self.lacks), _("wn_needs"),
                                     install_button(self.app, self.page, self.lacks, self.refreshed)), False, False, 0)
            self.rows.show_all()
            return
        prefix = Path(self.info.prefix)
        have, ours = win_parts.installed(prefix), part_job.removable(prefix)
        found = win_parts.search(self.parts, self.entry.get_text(), 8)
        if not self.entry.get_text().strip():       # with them the rarer ones that were put in
            found += [p for p in self.parts if p not in found and (p.verb in ours or p.verb == self.busy)]
        self.bar, note = None, False
        for i, p in enumerate(found):
            if i:
                self.rows.pack_start(separator(), False, False, 0)
            title, sub = (part_name(self.app, p.verb), _(f"wn_part_{p.verb}_sub")) if p.verb in NICE else (p.title, None)
            if self.busy == p.verb:
                self._busy_row(title, sub)
                continue
            state = "real" if p.verb in have or p.verb in ours else win_parts.there(prefix, p, self.script, self.proton)
            control = Gtk.Box(spacing=10)
            control.set_valign(Gtk.Align.CENTER)
            if state:
                pill = Gtk.Label(label=_("wn_installed") if state == "real" else _("wn_own"))
                pill.set_valign(Gtk.Align.CENTER)
                for css in ("bg-pill", "bg-pill-ok" if state == "real" else "bg-pill-quiet"):
                    pill.get_style_context().add_class(css)
                control.pack_start(pill, False, False, 0)
                note = note or state == "own"
            if state == "real" and p.verb not in ours:
                pill.set_tooltip_text(_("wn_not_ours"))
            if p.verb in ours:
                b = button(_("uninstall_btn"), lambda v=p.verb, t=title: self.take_out(v, t))
            elif state != "real":
                b = button(_("install_btn"), lambda v=p.verb: self.put_in(v))
            else:
                b = None
            if b is not None:
                b.set_sensitive(self.busy is None)
                control.pack_start(b, False, False, 0)
            self.rows.pack_start(row(title, self.failed.get(p.verb) or sub, control), False, False, 0)
        if note:
            self.rows.pack_start(label(_("wn_own_sub"), "gp-note", True), False, False, 0)
            self.rows.reorder_child(self.rows.get_children()[-1], 0)
        if not found:
            self.rows.pack_start(label(_("wn_none"), "gp-note", True), False, False, 8)
        self.rows.show_all()

    def _as_it_is(self):
        """The settings show what the prefix says, whatever was asked for."""
        prefix = Path(self.info.prefix)
        self.version.show_choice(win_parts.windows_now(prefix))
        self.filling = True
        self.window.set_active(win_parts.own_window(prefix))
        self.filling = False

    def _busy_row(self, title: str, sub: Optional[str]):
        """The part under way: what happens now, a bar, and the way out."""
        stop = button(self._("dialog_cancel"), lambda: (self.job.cancel(), self._beat()))
        stop.set_no_show_all(self.job.home is not None)
        self.stop = stop
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.pack_start(row(title, sub, stop), False, False, 0)
        self.bar = Gtk.ProgressBar()
        self.bar.get_style_context().add_class("wc-bar")
        box.pack_start(self.bar, False, False, 0)
        line = Gtk.Box(spacing=12)
        self.now = label("", "gp-note")
        self.now.set_ellipsize(Pango.EllipsizeMode.END)
        self.clock = label("", "gp-note")
        line.pack_start(self.now, True, True, 0)
        line.pack_end(self.clock, False, False, 0)
        box.pack_start(line, False, False, 0)
        box.set_margin_bottom(10)
        self.rows.pack_start(box, False, False, 0)
        self._beat()

    def _beat(self):
        """What the job says, on its row."""
        job, _ = self.job, self._
        if job is None or self.bar is None:
            return
        stage = "cancel" if job.cancelled else job.stage
        text, part = _(f"wn_stage_{stage}"), None
        if stage in ("download", "install") and len(job.steps) > 1:
            at, verb = job.step()
            name = next((p.title for p in self.parts if p.verb == verb), verb)
            text += f"  ·  {at + 1}/{len(job.steps)}: {name}"
        if stage == "download" and job.said.total:
            part = min(1.0, job.said.done / job.said.total)
            text += f"  ·  {format_bytes(job.said.done)} / {format_bytes(job.said.total)}"
        self.now.set_text(text)
        seconds = int(time.monotonic() - job.began)
        self.clock.set_text(f"{seconds // 60}:{seconds % 60:02d}")
        self.stop.set_sensitive(not job.cancelled and job.stage in ("prepare", "download", "install"))
        if part is None:
            self.bar.pulse()
        else:
            self.bar.set_fraction(part)

    def _follow(self, job: part_job.PartJob):
        self.job = job

        def beat():
            if self.gone or self.job is not job:
                return False
            if not job.over:
                self._beat()
                return True
            self.job = None
            why = {"failed": "wn_remove_failed" if job.home else "wn_part_failed", "busy": "wn_busy"}.get(job.error)
            if why and job.setting:
                self.say(self._(why if why == "wn_busy" else "wn_setting_failed"))
            elif why:
                self.failed[job.verb] = self._(why)
            self.fill()
            self._as_it_is()
            return False
        GLib.timeout_add(150, beat)

    def _go(self, verb: str, home: Optional[Path] = None):
        if self.busy or running(self.app, self.game, self.page):
            GLib.idle_add(lambda: not self.gone and not self.busy and self._as_it_is() and False)
            return
        self.failed.pop(verb, None)
        self.say("")
        job = part_job.PartJob(self.info, verb, win_parts.steps(self.script, verb) if self.script else None, home)
        if not job.start():
            job = part_job.job_of(self.info.prefix)     # another page's, on the same Windows
        if job is not None:
            self._follow(job)
        self.fill()

    def put_in(self, verb: str):
        self._go(verb)

    def take_out(self, verb: str, title: str):
        home = part_job.removable(Path(self.info.prefix)).get(verb)
        if home is None or self.busy:
            return
        if self.app._confirm_yes_no(self._("wn_remove_ask"), title=self._("wn_remove_title").format(name=title),
                                    transient_for=self.page, yes_label=self._("uninstall_btn"), no_label=self._("dialog_cancel")):
            self._go(verb, home)

    def run(self, action: str):
        exe = None
        if action == pt.RUN_EXE:
            exe = self.lo._choose_exe()
            if not exe:
                return

        def ended(code: int, said: str):
            logger.info(f"Prefix tool {action}: ended at once with {code}: {said[-800:]}")
            GLib.idle_add(lambda: not self.gone and self.say(self._("wn_run_failed")) and False)
        try:
            pt.run(self.info, action, exe, ended)
        except pt.MissingTool:
            self.refresh()
        except OSError as e:
            logger.warning(f"Couldn't start the prefix tool: {e}")
            self.say(self._("pfx_failed").format(error=e))
        else:
            self.say(self._("pfx_started"))

    def say(self, text: str):
        self.status.set_text(text)
        self.status.set_visible(bool(text))
