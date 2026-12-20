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
"""A row that takes as many lines as its width needs."""
from typing import List, Tuple

from plunderhub.gi_setup import Gdk, Gtk


class WrapRow(Gtk.Fixed):
    """Its children side by side while they fit, on more lines when they
    don't - so it asks for no more width than its widest child. even: in
    equal columns (four, then two, then one), as cards are laid out;
    otherwise each at its own width, as buttons are. at_end: the lines
    end at the right edge."""

    def __init__(self, spacing: int = 8, even: bool = False, at_end: bool = False):
        super().__init__()
        self.spacing, self.even, self.at_end = spacing, even, at_end

    def pack_start(self, child: Gtk.Widget, *_expand_fill_padding):
        self.put(child, 0, 0)

    def _kids(self) -> List[Gtk.Widget]:
        return [c for c in self.get_children() if c.get_visible()]

    def _lines(self, width: int) -> List[List[Tuple[Gtk.Widget, int]]]:
        """The children of each line with the width each gets."""
        kids = self._kids()
        if not kids:
            return []
        if self.even:
            widest = max(c.get_preferred_width()[0] for c in kids)
            columns = len(kids)
            while columns > 1 and columns * widest + (columns - 1) * self.spacing > width:
                columns = (columns + 1) // 2
            each = max(1, (width - (columns - 1) * self.spacing) // columns)
            return [[(c, each) for c in kids[i:i + columns]] for i in range(0, len(kids), columns)]
        lines, used = [[]], 0
        for child in kids:
            minimum, natural = child.get_preferred_width()
            wide = max(minimum, min(natural, width))
            if lines[-1] and used + wide > width:
                lines.append([])
                used = 0
            lines[-1].append((child, wide))
            used += wide + self.spacing
        return lines

    @staticmethod
    def _line_height(line) -> int:
        return max(c.get_preferred_height_for_width(w)[1] for c, w in line)

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_get_preferred_width(self):
        kids = self._kids()
        if not kids:
            return 0, 0
        sizes = [c.get_preferred_width() for c in kids]
        gaps = (len(kids) - 1) * self.spacing
        natural = len(kids) * max(n for _m, n in sizes) if self.even else sum(n for _m, n in sizes)
        return max(m for m, _n in sizes), natural + gaps

    def do_get_preferred_height_for_width(self, width):
        lines = self._lines(width)
        height = sum(self._line_height(line) for line in lines) + max(0, len(lines) - 1) * self.spacing
        return height, height

    def do_get_preferred_height(self):
        return self.do_get_preferred_height_for_width(self.do_get_preferred_width()[1])

    def do_size_allocate(self, allocation):
        self.set_allocation(allocation)
        y = allocation.y
        for line in self._lines(allocation.width):
            x, height = allocation.x, self._line_height(line)
            if self.at_end:
                x += max(0, allocation.width - sum(w for _c, w in line) - (len(line) - 1) * self.spacing)
            for child, width in line:
                at = Gdk.Rectangle()
                at.x, at.y, at.width, at.height = x, y, width, height
                child.size_allocate(at)
                x += width + self.spacing
            y += height + self.spacing
