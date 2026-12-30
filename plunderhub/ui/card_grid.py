# -*- coding: utf-8 -*-
# PlunderHub - a unified game launcher for Linux
# Copyright (C) 2026 Ikraja
# SPDX-License-Identifier: GPL-3.0-or-later
"""Cards side by side, as many in a line as there's room for: how
Shipwright's pages show what used to be a list of rows."""

from typing import Optional

from plunderhub.gi_setup import Gtk


class CardGrid(Gtk.FlowBox):
    def __init__(self, columns: int = 2, least: int = 340):
        super().__init__()
        self.least = least
        self.set_selection_mode(Gtk.SelectionMode.NONE)
        self.set_homogeneous(True)
        self.set_min_children_per_line(1)
        self.set_max_children_per_line(columns)
        self.set_column_spacing(12)
        self.set_row_spacing(12)
        self.set_can_focus(False)

    def put(self, card: Gtk.Widget, css: Optional[str] = None) -> Gtk.Widget:
        ctx = card.get_style_context()
        ctx.remove_class("settings-row")
        ctx.add_class("sw-cell")
        if css:
            ctx.add_class(css)
        card.set_size_request(self.least, -1)
        self.add(card)
        card.get_parent().set_can_focus(False)      # what's in the card takes the focus, not its place
        return card
