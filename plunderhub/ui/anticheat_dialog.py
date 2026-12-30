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
"""What's known of a game's anti-cheat (core/anticheat.py): opened by its card
on the game page."""

import webbrowser

from plunderhub.gi_setup import Gtk
from plunderhub.ui.card_marks import draw_shield

_WIDTH = 60         # characters


def _line(text: str, link: str, day: str = "") -> Gtk.Widget:
    """One note or event; a click opens its source when there's one."""
    label = Gtk.Label(label=text, xalign=0)
    label.set_line_wrap(True)
    label.set_max_width_chars(_WIDTH - (12 if day else 0))
    box = Gtk.Box(spacing=12)
    if day:
        when = Gtk.Label(label=day, xalign=0)
        when.set_valign(Gtk.Align.START)
        when.get_style_context().add_class("dim-label")
        box.pack_start(when, False, False, 0)
    box.pack_start(label, True, True, 0)
    if not link:
        box.set_margin_start(11)
        box.set_margin_end(11)
        return box
    arrow = Gtk.Label(label="›")
    arrow.get_style_context().add_class("gp-open-hint")
    box.pack_end(arrow, False, False, 0)
    button = Gtk.Button()
    button.get_style_context().add_class("gm-row")
    button.add(box)
    button.set_tooltip_text(link)
    button.plunderhub_stop = True
    button.connect("clicked", lambda *_: webbrowser.open(link))
    return button


def show(app, parent, game, entry) -> None:
    _ = app._
    shield = Gtk.DrawingArea()
    shield.set_size_request(56, 64)
    shield.set_valign(Gtk.Align.START)
    shield.connect("draw", lambda _w, cr: draw_shield(cr, 28, 32, 60, entry.verdict) or False)

    column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)

    def section(title: str, rows):
        if not rows:
            return
        head = Gtk.Label(label=title.upper(), xalign=0)
        head.get_style_context().add_class("gp-card-label")
        head.set_margin_top(10)
        head.set_margin_start(11)
        column.pack_start(head, False, False, 0)
        for text, link, *day in rows:
            column.pack_start(_line(text, link, *day), False, False, 0)
    section(_("ac_which"), [(" · ".join(entry.systems), "")])
    section(_("ac_notes"), entry.notes)
    section(_("ac_history"), [(text, link, day or "–") for day, text, link in entry.history])
    if entry.reference:
        section(_("ac_source"), [(entry.reference.split("//", 1)[1].split("/")[0], entry.reference)])
    credit = Gtk.Label(label=_("ac_credit"), xalign=0)
    credit.set_line_wrap(True)
    credit.set_max_width_chars(_WIDTH)
    credit.set_margin_top(12)
    credit.set_margin_start(11)
    credit.get_style_context().add_class("gp-card-sub")
    column.pack_start(credit, False, False, 0)

    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.set_propagate_natural_height(True)
    scroll.set_propagate_natural_width(True)
    scroll.set_max_content_height(380)
    scroll.set_overlay_scrolling(False)
    scroll.get_style_context().add_class("settings-scroll")
    scroll.add(column)
    scroll.show_all()
    answer = app._card_dialog(game.title, _("ac_long_" + entry.verdict),
                              [(_("wt_close"), Gtk.ResponseType.CANCEL, "ghost"),
                               ("AreWeAntiCheatYet", Gtk.ResponseType.OK, "accent")],
                              default=Gtk.ResponseType.CANCEL, extra=scroll, art=shield, transient_for=parent)
    if answer == Gtk.ResponseType.OK:
        webbrowser.open(entry.url)
