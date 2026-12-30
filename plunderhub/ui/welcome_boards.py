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

"""The boards of the welcome window (ui/welcome_tour.py): a large one with a page's words on ropes from over the window, small
ones to press hanging under it. They swing as one pendulum, each a little behind the one over it."""

import math
import time

import cairo
from gi.repository import PangoCairo

from plunderhub.gi_setup import Gdk, Gtk, Pango
from plunderhub.icons import get_icon_pixbuf
from plunderhub.ui.home_mixin import _accent_rgb, _rounded


def draw_board(cr, u, x, y, w, h, accent, seed=0, looked=False, main=False, radius=8, warm=0.0):
    """Dark wood with its grain and a lit edge; u: Tour.u, warm: how much of the dawn is on it."""
    cr.save()
    _rounded(cr, x + u(2), y + u(5), w, h, u(radius))
    cr.set_source_rgba(0, 0.02, 0.025, 0.45)
    cr.fill()
    cr.restore()
    base = accent if main else tuple(0.25 + 0.75 * c for c in accent)
    wood = cairo.LinearGradient(0, y, 0, y + h)
    for stop, light in ((0, 0.92 if main else 0.20), (0.5, 0.80 if main else 0.15), (1, 0.62 if main else 0.09)):
        if looked:
            light *= 1.12 if main else 1.7
        wood.add_color_stop_rgba(stop, *(min(1, light * c + warm * dawn) for c, dawn in zip(base, (0.16, 0.07, 0.02))), 0.97)
    _rounded(cr, x, y, w, h, u(radius))
    cr.set_source(wood)
    cr.fill_preserve()
    cr.save()
    cr.clip()
    cr.set_line_width(1)
    rows = max(6, int(h / u(9)))
    for k in range(1, rows):                            # the grain
        gy = y + h * k / rows
        cr.move_to(x, gy + math.sin(k * 2.1 + seed) * u(2))
        cr.curve_to(x + w * 0.3, gy + math.sin(k * 3.7 + seed) * u(6), x + w * 0.65, gy - math.sin(k * 1.9 + seed) * u(6),
                    x + w, gy + math.cos(k * 2.7 + seed) * u(2))
        cr.set_source_rgba(0, 0, 0, 0.15 if main else 0.22)
        cr.stroke()
    if h > u(90):                                       # a large one: three planks
        for k in (1, 2):
            gy = y + h * k / 3
            for down, width, color in ((0, u(2), (0, 0, 0, 0.50)), (u(2), 1, (*accent, 0.13))):
                cr.move_to(x, gy + down)
                cr.line_to(x + w, gy + down)
                cr.set_line_width(width)
                cr.set_source_rgba(*color)
                cr.stroke()
    cr.restore()
    _rounded(cr, x + 0.5, y + 0.5, w - 1, h - 1, u(radius))
    cr.set_source_rgba(*((1, 1, 1) if main else accent), 1 if looked else 0.42)
    cr.set_line_width(1.8 if looked else 1.1)
    cr.stroke()


def draw_rope(cr, u, x, y0, y1, accent):
    for width, light in ((u(5), 0.10), (u(3), 0.34)):
        cr.set_line_width(width)
        cr.set_source_rgb(*(light * (0.55 + 0.45 * c) for c in accent))
        cr.move_to(x, y0)
        cr.line_to(x, y1)
        cr.stroke()
    cr.set_line_width(max(1, u(1.2)))
    cr.set_source_rgba(0, 0, 0, 0.55)
    n = int((y1 - y0) / u(6))
    for i in range(n):                                  # its strands
        y = y0 + (y1 - y0) * i / n
        cr.move_to(x - u(1.6), y)
        cr.line_to(x + u(1.6), y + u(3))
    cr.stroke()


def draw_nail(cr, u, x, y):
    cr.arc(x, y, u(4), 0, 2 * math.pi)
    cr.set_source_rgb(0.01, 0.05, 0.06)
    cr.fill()
    cr.arc(x - u(1), y - u(1), u(1.4), 0, 2 * math.pi)
    cr.set_source_rgba(1, 1, 1, 0.35)
    cr.fill()


class Hanger:
    """The pendulum a page's boards share. Its clock goes only while they are drawn: after a rest they go on from where they hung."""

    def __init__(self, moves):
        self.moves, self.t, self.last = moves, 0.0, None

    def go_on(self):
        now = time.monotonic()
        if self.last is not None:
            self.t += min(0.05, now - self.last)
        self.last = now

    def rest(self):
        self.last = None

    def angle(self, deep):
        """In degrees; deep: how many boards hang over this one."""
        t = self.t - deep * 0.13
        if not self.moves or t < 0:
            return 0.0
        return 2.1 * math.exp(-0.85 * t) * math.sin(2.7 * t) + 0.16 * math.sin(t * 0.9)


class Plank(Gtk.DrawingArea):
    """The large board; its words are painted on it. A title too long for it gets smaller letters."""
    AIR, IN = 26, 14            # room at the sides to swing in; the ropes from its ends

    def __init__(self, tour, title, words, wide, y, extra="", big=44, warm=0.0):
        super().__init__()
        u = tour.u
        self.v, self.y, self.wide, self.warm = tour, u(y), u(wide), warm
        self.title, self.words, self.extra, self.big = title, words, extra, big
        self.parts = self._lay_out()
        self.tall = sum(layout.get_pixel_size()[1] + gap for layout, gap, _color in self.parts) + 2 * u(18)
        self._ask()
        self.connect("draw", self._draw)
        self.get_accessible().set_name(f"{title}. {words} {extra}".strip())

    def _ask(self):
        self.set_size_request(self.wide + 2 * self.v.u(self.AIR), self.y + self.tall + self.v.u(16))

    def widen(self, wide):
        self.wide = wide
        self._ask()

    def foot(self):
        """Where what hangs under it begins."""
        return self.y + self.tall - self.v.u(2)

    def _layout(self, text, size, weight):
        layout = self.create_pango_layout(text)
        font = Pango.FontDescription("Inter")
        font.set_weight(weight)
        font.set_absolute_size(self.v.u(size) * Pango.SCALE)
        layout.set_font_description(font)
        return layout

    def _lay_out(self):
        u, out = self.v.u, []
        room = self.wide - 2 * u(26)
        size = self.big
        title = self._layout(self.title, size, 900)
        while title.get_pixel_size()[0] > room and size > 16:
            size -= 1
            title = self._layout(self.title, size, 900)
        for layout, gap, color in ((title, 0, (1, 1, 1, 1)), (self._layout(self.words, 18.5, 500), u(6), (1, 1, 1, 0.84)),
                                   (self._layout(self.extra, 17, 600), u(10), (1, 0.84, 0.52, 1))):
            if layout.get_text():
                layout.set_width(room * Pango.SCALE)
                layout.set_wrap(Pango.WrapMode.WORD)
                layout.set_line_spacing(1.12)
                out.append((layout, gap, color))
        return out

    def _draw(self, _w, cr):
        u, accent, left = self.v.u, _accent_rgb(self), self.v.u(self.AIR)
        middle = left + self.wide / 2
        cr.translate(middle, -u(60))                    # it hangs from over the window
        cr.rotate(math.radians(self.v.hang.angle(0)))
        cr.translate(-middle, u(60))
        ropes = (left + u(self.IN), left + self.wide - u(self.IN))
        for x in ropes:
            draw_rope(cr, u, x, -u(40), self.y + u(12), accent)
        draw_board(cr, u, left, self.y, self.wide, self.tall, accent, 3, warm=self.warm)
        for x in ropes:
            draw_nail(cr, u, x, self.y + u(12))
        y = self.y + u(18)
        for layout, gap, color in self.parts:
            y += gap
            for off, ink in ((u(1), (0, 0, 0, 0.55)), (0, color)):
                cr.move_to(left + u(26) + off, y + 2 * off)
                cr.set_source_rgba(*ink)
                PangoCairo.show_layout(cr, layout)
            y += layout.get_pixel_size()[1]
        return False


class SmallBoard(Gtk.Button):
    """One to press. It swings along with the boards over it, and a little by itself when it's looked at."""
    ROPE, AIR = 24, 10          # its ropes' length; room at the sides to swing in

    def __init__(self, tour, icon, text, action, n, wide=0, warm=0.0):
        super().__init__()
        self.v, self.icon, self.n, self.least, self.warm = tour, icon, n, wide, warm
        self.text = text.replace("Ko-fi", "Ko\u2011fi")        # never broken in two
        self.row = (self,)                      # those that hang from each other: one as wide as the other
        self._push, self._since, self._tick = 0.0, 0.0, 0
        self.get_style_context().add_class("vy-sign")
        self.get_accessible().set_name(text)
        self.set_focus_on_click(False)
        self.connect("draw", self._draw)
        self.connect("clicked", lambda *_: action())
        self.connect("enter-notify-event", lambda *_: self.swing(1.3))
        self.connect("leave-notify-event", lambda *_: self.queue_draw())

    def _layout(self, text=None, size=0):
        layout = self.create_pango_layout(self.text if text is None else text)
        if size:
            font = Pango.FontDescription()
            font.set_absolute_size(size * Pango.SCALE)
        else:
            ctx = self.get_style_context()
            font = ctx.get_font(ctx.get_state())
        layout.set_font_description(font)
        return layout

    def _own_width(self):
        u = self.v.u
        return self._layout().get_pixel_size()[0] + (u(34) if self.icon else 0) + 2 * u(18) + 2 * u(self.AIR)

    def sizes(self):
        """(width, height, height of the board)"""
        u = self.v.u
        board = max(self._layout().get_pixel_size()[1], u(24)) + 2 * u(11)
        return max([self.least] + [b._own_width() for b in self.row]), u(self.ROPE) + board + u(8), board

    def do_get_preferred_width(self):
        w = self.sizes()[0]
        return w, w

    def do_get_preferred_height(self):
        h = self.sizes()[1]
        return h, h

    def do_get_preferred_height_for_width(self, _w):
        return self.do_get_preferred_height()

    def swing(self, push):
        now = time.monotonic()
        if not self.v.moves or not self.get_mapped() or self._angle(now) and push < self._push:
            return False
        self._push, self._since = push, now
        if not self._tick:
            self._tick = self.add_tick_callback(self._step)
        return False

    def _angle(self, now):
        t = max(0.0, now - self._since)
        if not self._push or t > 3.2:
            return 0.0
        return self._push * math.exp(-1.5 * t) * math.sin(4.6 * t + 0.001) * (1 if self.n % 2 else -1)

    def _step(self, *_):
        self.queue_draw()
        if time.monotonic() - self._since < 3.3:
            return True
        self._push = self._tick = 0
        return False

    def _draw(self, _w, cr):
        u, w = self.v.u, self.get_allocated_width()
        tall = self.sizes()[2]
        accent = _accent_rgb(self)
        looked = bool(self.get_state_flags() & (Gtk.StateFlags.PRELIGHT | Gtk.StateFlags.FOCUSED))
        hung = self.v.hang.angle(self.n)
        cr.translate(-math.sin(math.radians(hung)) * u(110 + 60 * self.n), 0)       # goes along with the board it hangs from
        cr.translate(w / 2, 0)
        cr.rotate(math.radians(hung * 1.5 + self._angle(time.monotonic())))
        cr.translate(-w / 2, 0)
        x, y, wide = u(self.AIR), u(self.ROPE), w - 2 * u(self.AIR)
        ropes = (x + u(22), x + wide - u(22))
        for at in ropes:
            draw_rope(cr, u, at, -u(6), y + u(8), accent)
        draw_board(cr, u, x, y, wide, tall, accent, self.n * 4, looked, radius=7, warm=self.warm)
        for at in ropes:
            draw_nail(cr, u, at, y + u(7))
        layout, size = self._layout(), u(22)
        lw, lh = layout.get_pixel_size()
        ix = x + (wide - lw - (size + u(10) if self.icon else 0)) / 2
        cr.set_source_rgb(1, 1, 1)
        if self.icon.endswith("-symbolic"):
            k = self.get_scale_factor()
            pb = get_icon_pixbuf(self.icon, size * k, "#ffffff")
            if pb is not None:
                cr.save()
                cr.translate(ix, y + (tall - size) / 2)
                cr.scale(1 / k, 1 / k)
                Gdk.cairo_set_source_pixbuf(cr, pb, 0, 0)
                cr.paint()
                cr.restore()
        elif self.icon:
            mark = self._layout(self.icon, size * 0.86)
            cr.move_to(ix, y + (tall - mark.get_pixel_size()[1]) / 2)
            PangoCairo.show_layout(cr, mark)
        cr.move_to(ix + (size + u(10) if self.icon else 0), y + (tall - lh) / 2)
        cr.set_source_rgb(1, 1, 1)
        PangoCairo.show_layout(cr, layout)
        return True
