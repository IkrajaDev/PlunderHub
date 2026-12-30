# -*- coding: utf-8 -*-
# PlunderHub - a unified game launcher for Linux
# Copyright (C) 2026 Ikraja
# SPDX-License-Identifier: GPL-3.0-or-later
"""Shipwright's ship, over the whole window: every part of it is a shelf of
tools, with a label saying what it is and how much of it is there. A click
on either opens the shelf in a drawer on the right, and the ship turns to
show that part. The pictures are renders of a CC0 model (see
assets/shipwright/SOURCES.txt): turn/ all the way round, a step every
STEP degrees, stop/ the views it comes to rest in, large, mask/ which pixel
of those is which part, points.json where the parts are at every step. The
sea has a picture for each of them too (ui/ship_sea.py)."""

import colorsys
import json
import math
import threading
import time
from pathlib import Path

import cairo
from gi.repository import PangoCairo

from plunderhub.gi_setup import Gdk, GdkPixbuf, GLib, Gtk, Pango
from plunderhub.icons import get_icon_pixbuf
from plunderhub.logging_setup import logger
from plunderhub.ui.home_mixin import _accent_rgb, _rounded
from plunderhub.ui.ship_sea import Eye, Sea, coloured, shade

ASSETS = Path(__file__).resolve().parent.parent / "assets" / "shipwright"
STEP = 3                # degrees between two pictures of the turn
TALL = 1.02             # a picture's height to its width
TOP, WATER = 0.13, 0.795        # the flag's top and the water, of its height
# shelf: (the part's number in the masks, the label's side and row)
PARTS = {"proton": (4, "left", 0), "performance": (1, "left", 1), "controllers": (5, "left", 2), "system": (6, "left", 3),
         "apps": (7, "right", 1), "graphics": (3, "right", 2), "launchers": (2, "right", 3)}
# view: (the ship's bearing, how near, where its part comes to across and down the room)
STOPS = {"rest": (-51, 1.0, None, None), "proton": (-21, 1.45, 0.50, 0.40), "performance": (-75, 1.06, None, None),
         "controllers": (-114, 1.55, 0.56, 0.66), "system": (-144, 1.6, 0.55, 0.72), "apps": (105, 1.55, 0.50, 0.52),
         "graphics": (66, 1.5, 0.52, 0.66), "launchers": (12, 1.35, 0.50, 0.72)}


RENDERED = "#22d3ac"        # the colour the pictures were made in


def _lit(accent):
    """The theme's colour as it's read on the night: a light theme's is a dark one."""
    h, s, v = colorsys.rgb_to_hsv(*accent)
    return accent if v >= 0.72 else colorsys.hsv_to_rgb(h, min(s, 0.72), 0.82)


def _themed(ship, colour):
    """The ship in the theme's own light: she was rendered in the PlunderHub theme's green."""
    if ship is None or _hex(colour) == RENDERED:
        return ship
    out = cairo.ImageSurface(cairo.FORMAT_ARGB32, ship.get_width(), ship.get_height())
    cr = cairo.Context(out)
    cr.set_source_surface(ship, 0, 0)
    cr.paint()
    cr.set_operator(cairo.OPERATOR_HSL_COLOR)       # only her light and dark
    cr.set_source_rgb(1, 1, 1)
    cr.paint()
    light = max(0.2, 0.17 * colour[0] + 0.55 * colour[1] + 0.28 * colour[2])
    lamp = [0.72 * c / light + 0.28 for c in colour]        # the colour's light on it, as bright as she was
    most = max(1.0, *lamp)
    cr.set_operator(cairo.OPERATOR_MULTIPLY)
    cr.set_source_rgb(*(c / most for c in lamp))
    cr.paint()
    if most > 1:
        cr.push_group()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_surface(out, 0, 0)
        cr.paint()
        cr.pop_group_to_source()
        cr.set_operator(cairo.OPERATOR_ADD)
        cr.paint_with_alpha(most - 1)
    cr.set_operator(cairo.OPERATOR_DEST_IN)         # and nothing beside her
    cr.set_source_surface(ship, 0, 0)
    cr.paint()
    out.flush()
    return out


def _hex(rgb):
    return "#%02x%02x%02x" % tuple(int(255 * v) for v in rgb)


def _read(name, size):
    """A WebP of the ship as a surface, in the size it was made; None if it can't be read."""
    from plunderhub.ui.animated_hero import _webp_frames, _webp_lib, argb_surface
    path = ASSETS / f"{name}.webp"
    try:
        if _webp_lib() is not None:
            return next(_webp_frames(path, *size, False, lambda: False, once=True))[0]
        return argb_surface(GdkPixbuf.Pixbuf.new_from_file(str(path)))
    except (OSError, ValueError, StopIteration, GLib.Error) as e:
        logger.warning(f"Shipwright's ship, {name}: {e}")
        return None


class ShipScene(Gtk.DrawingArea):
    DOCK = 150              # the water under the ship, where the cards float
    REST = 20               # seconds without the pointer: the sea goes still
    BEAT = 0.060            # seconds between two pictures of the swell: it moves a few pixels a second
    AHEAD = 10              # pictures of the turn read before they're needed (4.7 MB each, with their sea)
    FRAME = 1 / 62          # seconds between two pictures of the turn, however many the screen could show
    MELT = 0.26             # seconds a page takes to melt into the next
    TOO_SLOW = 0.075        # a picture of the turn takes this long: no turn on this computer, one view melts into the other

    def __init__(self, icons, on_pick):
        """icons: shelf -> icon name; on_pick(shelf)."""
        super().__init__()
        self.icons, self.on_pick = icons, on_pick
        self.shelves = {}           # shelf -> its name
        self.hot = None             # the shelf under the pointer, or stood on by keyboard
        self.open = None            # the shelf in the drawer
        self.boxes = {}             # shelf -> its label's place
        self.inset = 0              # the drawer's width
        self.stop = "rest"          # the view it's in, or turning to
        self.labelled = True
        self.head = 0               # where the words on the sky end: the labels begin under them
        with open(ASSETS / "points.json", encoding="utf-8") as f:
            self.points = {int(a): p for a, p in json.load(f).items()}
        self._view = self._from = None      # (bearing, width, left edge, water) now, and where the turn began
        self._began, self._takes = 0.0, 0.0
        self._settled = 0.0
        self._turn, self._order = {}, []        # the turn's pictures, and the order they come in
        self._words = self._words_for = None    # the labels' picture
        self._job = 0
        self._sharp, self._masks, self._mask_pix = {}, {}, {}
        self._seas = {}             # (stop, the theme's colour) -> the sea of a view it rests in
        self._made = None           # the colour the turn's seas are in
        self._sea = Sea()
        self._lit = self._lit_for = None
        self._tick = self._beat = 0         # the turn's frames, the swell's timer
        self._last = self._stirred = 0.0
        self._t = 0.0
        self._cost = 0.0            # what a picture of the swell takes here, in seconds
        self._turn_cost = 0.0       # and one of the turn
        self._drawn = 0.0           # when the last one was drawn
        self._melt = None           # what was shown, and since when it melts away (None: not yet)
        self._asked = 0.0           # when that was asked for
        self.leaving = None         # the page on its way out: in the picture that melts away
        self._seen = None           # the step of the turn on screen: stays till a later one is read
        self.set_size_request(200, 340)
        self.set_can_focus(True)
        self.add_events(Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK
                        | Gdk.EventMask.BUTTON_PRESS_MASK)
        self.connect("draw", self._draw)
        self.connect("motion-notify-event", lambda _w, e: self._point(e.x, e.y))
        self.connect("leave-notify-event", lambda *_: self._point(-1, -1))
        self.connect("button-press-event", self._press)
        self.connect("focus-in-event", lambda *_: self._mark(self.hot or self.open or "proton"))
        self.connect("focus-out-event", lambda *_: self._mark(None))
        self.connect("size-allocate", lambda *_: self._still() and self._prepare())
        self.connect("map", lambda *_: (self._prepare(), self._stir()))
        self.connect("unmap", lambda *_: self._stop())
        self.connect("destroy", lambda *_: self._let_go())

    def _let_go(self):
        """The window is closed: its pictures (100 MB and more on a large screen) go now, whoever still holds the widget."""
        self._stop()
        self._job = -1
        self._order = []
        self._seen = self._words = self._words_for = self._lit = self._lit_for = None
        self._sharp, self._seas, self._masks, self._mask_pix = {}, {}, {}, {}
        self._sea = Sea()

    def set_shelves(self, shelves):
        if shelves != self.shelves:
            self.shelves = dict(shelves)
            self.queue_draw()

    def set_head(self, bottom):
        if bottom != self.head:
            self.head = bottom
            self.queue_draw()

    def set_open(self, shelf):
        if shelf != self.open:
            self.open = shelf
            self.queue_draw()

    def show_view(self, stop, inset=None, labelled=None):
        """Turns the ship to a view, making room for a drawer that wide."""
        inset = self.inset if inset is None else inset
        labelled = self.labelled if labelled is None else labelled
        if (stop, inset, labelled) == (self.stop, self.inset, self.labelled):
            return
        moved = (stop, inset) != (self.stop, self.inset)
        # to a page, from one or between two, one picture melts into the next; she turns only when a part of hers is pressed
        paged = stop == self.stop or not (labelled and self.labelled)
        old = self._snapshot() if paged and self._view is not None and self.get_mapped() and self._animated() else None
        self.stop, self.inset, self.labelled = stop, inset, labelled
        self.hot = None
        if old is not None:
            self._from = None
            self._melt, self._asked = (old, None), time.monotonic()
        elif moved and self._view is not None and self._animated() and self.get_mapped() and self._turn_cost < self.TOO_SLOW:
            self._from = self._view
            self._began = time.monotonic()
            self._takes = 0.34 + 0.75 * abs(self._way(self._from[0], STOPS[stop][0])) / 180
        else:
            self._from = None
        self._settled = 0.0
        self._prepare()
        self._stir()
        self.queue_draw()

    def _snapshot(self):
        k = self.get_scale_factor()
        out = cairo.ImageSurface(cairo.FORMAT_ARGB32, self.get_allocated_width() * k, self.get_allocated_height() * k)
        out.set_device_scale(k, k)
        cr = cairo.Context(out)
        self._paint(self, cr)
        if self.leaving is not None:
            x, y = self.leaving.translate_coordinates(self, 0, 0) or (0, 0)
            cr.reset_clip()
            cr.identity_matrix()
            cr.translate(x, y)
            self.leaving.draw(cr)
        return out

    def _melting(self):
        """How much of the picture before is still to be seen, 0..1; it waits for the next one to be read, not for ever."""
        if self._melt is None:
            return 0.0
        old, began = self._melt
        now = time.monotonic()
        if began is None:
            k = self._target()[1]
            ready = ((self.stop, max(1, round(k * self.get_scale_factor()))) in self._sharp
                     and (self.stop, _lit(_accent_rgb(self))) in self._seas)
            if not ready and self._room()[0] > 120 and now - self._asked < 0.9:
                return 1.0
            self._melt, began = (old, now), now
            self._settled = now - 1             # the large picture is there at once under it
        a = 1 - min(1.0, (now - began) / self.MELT)
        if a <= 0:
            self._melt = None
        return a * a * (3 - 2 * a)

    # --- the pictures ----------------------------------------------------------------------

    @staticmethod
    def _way(a, b):
        """The shorter way round from one bearing to another, in degrees."""
        return (b - a + 180) % 360 - 180

    @staticmethod
    def _index(bearing):
        return round((bearing + 180) / STEP) % (360 // STEP)

    def _prepare(self):
        """Reads what the turn needs on a thread: its steps in the order
        they come, then the view it ends in, in the size it's drawn."""
        if self.get_allocated_width() <= 1:
            return
        self._job += 1
        job, stop, scale = self._job, self.stop, self.get_scale_factor()
        _b, k, left, line = self._target()
        width = max(1, round(k * scale))
        w, h = self.get_allocated_width(), self.get_allocated_height()
        top = line - self.points[-180 + STEP * self._index(_b)]["water"] * TALL * k
        looked = self.open if self.open in PARTS else None
        colour, need = _lit(_accent_rgb(self)), []
        if self._made != colour:
            self._turn.clear()
            self._sharp.clear()
            self._made = colour
        if self._from is not None:
            a, way = self._from[0], self._way(self._from[0], STOPS[stop][0])
            need = list(dict.fromkeys(self._index(a + way * i / 60) for i in range(61)))
        self._order = need
        have, wet = (stop, width) in self._sharp, (stop, colour) in self._seas

        steps, turn_at = iter(need), threading.Lock()

        def read_turn():
            while True:
                with turn_at:
                    i = next(steps, None)
                if i is None:
                    return
                while self._job == job and self._from is not None and len(self._turn) >= self.AHEAD:
                    time.sleep(0.008)           # those shown are let go one by one (_draw)
                if self._job != job:
                    return
                if self._from is not None and i in self._order:
                    self._step_picture(i)

        def work():
            if need:                            # two at it: a quick turn shows sixty of them a second
                other = threading.Thread(target=read_turn, daemon=True, name="plunderhub-ship-2")
                other.start()
                read_turn()
                other.join()
            sea = self._seas.get((stop, colour))
            if sea is None and self._job == job:
                sea = _read(f"sea/{stop}", (2560, 1440))
                sea = coloured(sea, colour) if sea is not None else None
            if sea is not None and self._job == job:
                GLib.idle_add(flooded, sea, self._sea.bake(sea, w, h, scale, k, left, top))
            if have or self._job != job:
                return
            big = _themed(_read(f"stop/{stop}", (1300, 1326)), colour)
            if big is None or self._job != job:
                return
            out = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, round(width * TALL))
            cr = cairo.Context(out)
            cr.scale(width / big.get_width(), width / big.get_width())
            cr.set_source_surface(big, 0, 0)
            cr.get_source().set_filter(cairo.FILTER_GOOD)
            cr.paint()
            out.flush()
            GLib.idle_add(done, out, self._make_tint(stop, looked, out, colour) if looked and stop != "rest" else None)

        def flooded(sea, baked):
            if self._job == job:
                self._sea.take(baked)
                self._seas = {(stop, colour): sea}          # 15 MB each: the last view's goes
                self.queue_draw()
            return False

        def done(out, tint):
            if self._job == job:
                if tint is not None:
                    self._lit_for, self._lit = tint
                self._sharp = {**{k: v for k, v in self._sharp.items() if k[0] == "rest" and k[1] == width}, (stop, width): out}
                self._settled = 0.0
                self._stir()
                self.queue_draw()
            return False
        if need or not have or not wet:
            threading.Thread(target=work, daemon=True, name="plunderhub-ship").start()

    def _step_picture(self, i):
        """One step of the turn, (ship, sea), read now if it isn't yet."""
        found = self._turn.get(i)
        if found is None:
            # None in it: it can't be read - not tried (and logged) again at every frame
            ship, sea = _read(f"turn/{i:03d}", (800, 816)), _read(f"seaturn/{i:03d}", (960, 540))
            if self._made:
                ship = _themed(ship, self._made)
            found = self._turn[i] = (ship, coloured(sea, self._made) if sea is not None and self._made else None)
        return found

    def _ready_picture(self, i):
        """The turn's picture for now, never waited for: the latest one that is read, else the one still on screen."""
        for n in reversed(self._order[:self._order.index(i) + 1] if i in self._order else [i]):
            if n in self._turn:
                self._seen = self._turn[n]
                break
        if self._seen is None:
            self._seen = self._step_picture(i)
        return self._seen

    def _shown(self, i):
        """A step of the turn is on screen: those before it are done with."""
        if i in self._order:
            for past in self._order[:self._order.index(i)]:
                self._turn.pop(past, None)
            self._order = self._order[self._order.index(i):]

    def _mask_of(self, stop):
        if stop not in self._mask_pix:
            pb = GdkPixbuf.Pixbuf.new_from_file(str(ASSETS / "mask" / f"{stop}.png"))
            self._mask_pix[stop] = (pb.get_width(), pb.get_height(), pb.get_rowstride(), pb.get_n_channels(), pb.get_pixels())
        return self._mask_pix[stop]

    def _mask(self, stop, part):
        """One part of a view as a mask."""
        if (stop, part) not in self._masks:
            w, h, stride, n, pix = self._mask_of(stop)
            table = bytes(255 if round(v / 36) == part else 0 for v in range(256))
            m = cairo.ImageSurface(cairo.FORMAT_A8, w, h)
            ms, data = m.get_stride(), m.get_data()
            for y in range(h):
                data[y * ms:y * ms + w] = pix[y * stride:y * stride + w * n:n].translate(table)
            m.mark_dirty()
            self._masks[stop, part] = m
        return self._masks[stop, part]

    def _tint(self, stop, shelf, ship, accent):
        """The looked-at part's light, in the size the ship is drawn: her own picture there, to be added to itself - what is
        bright gets brighter, and what is dark at the water stays so. Made once, then only copied."""
        if self._lit_for != (id(ship), stop, shelf, accent):
            self._lit_for, self._lit = self._make_tint(stop, shelf, ship, accent)
        return self._lit

    def _make_tint(self, stop, shelf, ship, accent):
        mask, wide, tall = self._mask(stop, PARTS[shelf][0]), ship.get_width(), ship.get_height()
        lit = cairo.ImageSurface(cairo.FORMAT_ARGB32, wide, tall)
        cr = cairo.Context(lit)
        cr.set_source_surface(ship, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_MULTIPLY)        # in the theme's colour
        cr.set_source_rgb(*(0.45 + 0.55 * v for v in accent))
        cr.paint()
        cr.set_operator(cairo.OPERATOR_DEST_IN)
        cr.scale(wide / mask.get_width(), wide / mask.get_width())
        cr.set_source_surface(mask, 0, 0)
        cr.paint()
        lit.flush()
        return (id(ship), stop, shelf, accent), lit

    # --- the swell and the turn ------------------------------------------------------------

    @staticmethod
    def _animated():
        return Gtk.Settings.get_default().props.gtk_enable_animations

    def _still(self):
        return self._from is None

    def _stir(self):
        """Something happened here: the turn goes on, the sea moves for a while again."""
        self._stirred = time.monotonic()
        if not self.get_mapped() or not self._animated():
            return
        if self._lively():
            if not self._tick:
                self._tick = self.add_tick_callback(self._step)
        elif not self._tick and not self._beat:
            self._beat = GLib.timeout_add(int(self.BEAT * 1000), self._swell)

    def _stop(self):
        if self._tick:
            self.remove_tick_callback(self._tick)
            self._tick = 0
        if self._beat:
            GLib.source_remove(self._beat)
            self._beat = 0
        self._from = self._melt = None
        self._turn.clear()

    def _lively(self):
        """Turning, or its large picture fading in: a picture for every frame of the screen."""
        return self._from is not None or self._melt is not None or bool(self._settled) and time.monotonic() - self._settled < 0.3

    def _step(self, _w, _clock):
        if self._room()[0] <= 120 and self._melt is None:          # a page over all of it: nothing of the ship is seen
            self._stop()
            return False
        if self._lively():
            if time.monotonic() - self._drawn > max(self.FRAME, 1.25 * self._turn_cost) - 0.004:
                self.queue_draw()
            return True
        self._tick = 0
        self._stir()
        return False

    def _swell(self):
        """The sea's own slow beat - a timer: a tick callback wakes the
        program at every frame of the screen, 165 times a second, to draw 20."""
        self._beat = 0
        now = time.monotonic()
        if self._room()[0] <= 120:
            self._stop()
            return False
        if now - self._stirred > self.REST:
            self._turn.clear()
            return False
        if self._lively():
            return False                    # its last step starts the beat again
        top = self.get_toplevel()
        if not isinstance(top, Gtk.Window) or top.is_active():
            self._t += min(0.25, now - self._last)
            self._last = now
            if self._view is not None:
                # only what moves: the ship, and the water
                _a, k, x, sea = self._view
                w = self.get_allocated_width() - self.inset
                left = max(0, int(x) - 8)
                if self.stop == "rest":
                    self.queue_draw_area(left, 0, min(w, int(x + k) + 8) - left, int(sea) + 60)
                far = max(0, int(Eye(_a, k, x, sea).horizon))
                if far < self.get_allocated_height():        # the water may be out of the picture
                    self.queue_draw_area(0, far, w, self.get_allocated_height() - far)
        self._beat = GLib.timeout_add(int(max(self.BEAT, self._cost / 0.10) * 1000), self._swell)
        return False

    # --- where things are ------------------------------------------------------------------

    def _room(self):
        """The width left beside the drawer; too narrow for the labels' names?"""
        w = max(120, self.get_allocated_width() - self.inset)
        return w, w < 820

    def low(self):
        """Too low for the words on the sky over the labels."""
        return 1 < self.get_allocated_height() < 470

    def _rest_sea(self):
        """The water's line with the ship at rest."""
        h = self.get_allocated_height()
        return h * 0.86 if self.inset else h - min(self.DOCK, h * 0.28)

    def _target(self):
        """(bearing, width, left edge, water) of the view it's in or turns to."""
        w, tight = self._room()
        h, sea = self.get_allocated_height(), self._rest_sea()
        bearing, near, across, down = STOPS[self.stop]
        side = (62 if tight else 250) if self.labelled else 20
        k = min((sea - 34) / (TALL * (WATER - TOP)), max(120, w - 2 * side) / 0.72)
        p = self.points[-180 + STEP * self._index(bearing)]
        k *= near
        if across is None:
            return bearing, k, w / 2 - k * 0.49, sea
        ax, ay = p[self.stop]
        # the part where it's looked at; the ship may sink out of sight, never float over the water
        sea = max(sea, min(h * 1.6, down * h + (p["water"] - ay) * TALL * k))
        return bearing, k, w * across - k * ax, sea

    def _part_at(self, x, y):
        if self._from is not None or self._view is None:
            return None
        _b, k, left, sea = self._view
        try:
            w, h, stride, n, pix = self._mask_of(self.stop)
        except GLib.Error:
            return None
        water = self.points[-180 + STEP * self._index(STOPS[self.stop][0])]["water"]
        if y > sea or x > self._room()[0]:
            return None
        px, py = int((x - left) / k * w), int(((y - sea) / k / TALL + water) * h)
        if not (0 <= px < w and 0 <= py < h):
            return None
        part = round(pix[py * stride + px * n] / 36)
        return next((s for s, p in PARTS.items() if p[0] == part and s in self.shelves), None)

    def _point(self, x, y):
        self._stir()
        hot = None
        if self.labelled and x >= 0:
            hot = next((s for s, (bx, by, bw, bh) in self.boxes.items() if bx <= x < bx + bw and by <= y < by + bh), None)
            hot = hot or self._part_at(x, y)
        self._mark(hot)
        return False

    def _mark(self, hot):
        if hot is not None and hot not in self.shelves:
            hot = None
        if hot != self.hot:
            self.hot = hot
            win = self.get_window()
            if win is not None:
                win.set_cursor(Gdk.Cursor.new_from_name(win.get_display(), "pointer") if hot else None)
            self.queue_draw()
        return False

    def _press(self, _w, event):
        self._point(event.x, event.y)
        if event.button == 1 and self.hot:
            self.on_pick(self.hot)
            return True
        return False

    def move(self, action) -> bool:
        """The arrow keys from label to label; False at the edge."""
        here = [s for s in PARTS if s in self.shelves]
        if self.hot not in here:
            self._mark(here[0] if here else None)
            return bool(here)
        _p, side, row = PARTS[self.hot]
        if action in ("left", "right"):
            if side == action:
                return True
            other = [s for s in here if PARTS[s][1] == action]
            if other:
                self._mark(min(other, key=lambda s: abs(PARTS[s][2] - row)))
            return True
        column = sorted((s for s in here if PARTS[s][1] == side), key=lambda s: PARTS[s][2])
        i = column.index(self.hot) + (1 if action == "down" else -1)
        if not 0 <= i < len(column):
            return False
        self._mark(column[i])
        return True

    # --- drawing ---------------------------------------------------------------------------

    def _now(self):
        """(bearing, width, left edge, water) this moment, and whether it's turning."""
        goal = self._target()
        if self._from is None:
            return goal, False
        p = (time.monotonic() - self._began) / self._takes
        if p >= 1:
            self._from = None
            self._settled = time.monotonic()
            return goal, False
        p = p * p * (3 - 2 * p)
        a = self._from
        return (a[0] + self._way(a[0], goal[0]) * p, *(u + (v - u) * p for u, v in zip(a[1:], goal[1:]))), True

    def _paint_ship(self, cr, picture, k, water, a=1.0):
        if picture is None:
            return
        fit = k / picture.get_width()
        cr.save()
        if a == 1 and cr.get_matrix().xy == 0 and abs(fit * self.get_scale_factor() - 1) < 0.002:
            # in its own size and level: a plain copy, on whole pixels
            fit = 1 / self.get_scale_factor()
            cr.translate(-k / 2, -picture.get_height() * fit * water)
            cr.scale(fit, fit)
            m = cr.get_matrix()
            cr.set_matrix(cairo.Matrix(m.xx, 0, 0, m.yy, round(m.x0), round(m.y0)))
            cr.set_source_surface(picture, 0, 0)
            cr.get_source().set_filter(cairo.FILTER_NEAREST)
            cr.paint()
            cr.restore()
            return
        cr.scale(fit, fit)
        cr.set_source_surface(picture, -picture.get_width() / 2, -picture.get_height() * water)
        cr.get_source().set_filter(cairo.FILTER_BILINEAR)
        cr.paint_with_alpha(a) if a < 1 else cr.paint()
        cr.restore()

    def _draw(self, widget, cr):
        began, still = time.monotonic(), self._from is None and self._settled
        turned = self._from is not None
        self._drawn = began
        old, left = self._melt, self._melting()
        if left < 1:
            self._paint(widget, cr)
        if left > 0:
            cr.reset_clip()
            cr.set_source_surface(old[0], 0, 0)
            cr.paint_with_alpha(left)
        if turned:
            self._turn_cost += (min(0.2, time.monotonic() - began) - self._turn_cost) * 0.12
        if still:
            # a slow computer gets fewer pictures of the swell, never a busy one
            self._cost += (min(0.1, time.monotonic() - began) - self._cost) * 0.1
        return False

    def _paint(self, widget, cr):
        w, h = self.get_allocated_width(), self.get_allocated_height()
        accent, scale = _lit(_accent_rgb(widget)), self.get_scale_factor()
        self._view, turning = self._now()
        bearing, k, x, sea = self._view
        points = self.points[-180 + STEP * self._index(bearing)]
        water = points["water"]
        t = self._t
        room = min(w, w - self.inset + 24)      # what the drawer covers isn't drawn
        if self._made != accent:            # another theme, with the window open
            GLib.idle_add(lambda: self._job >= 0 and self._prepare() and False)
        # the window's lower corners are round: cut only from the lowest rows, a round cut makes every row of the water slow
        r = 19
        for low in (False, True):
            cr.save()
            cr.rectangle(0, h - r if low else 0, room if not turning else w, r if low else h - r)
            cr.clip()
            if low:
                self._round(cr, w, h, r)
            self._paint_sea(cr, w, h, scale, accent, bearing, k, x, sea, water, turning)
            cr.restore()
        self._round(cr, w, h, r)
        cr.rectangle(0, 0, room if not turning else w, h)
        cr.clip()
        cr.save()
        # she rises and falls (a little: the waves have cut her where they lie) seen whole; near by only the water moves (so large a picture, all the time, costs too much)
        roll = 1.0 if self.stop == "rest" and not turning else 0.0
        cr.translate(x + k / 2, sea + roll * 1.3 * math.sin(t * 0.9))
        sharp = None if turning else self._sharp.get((self.stop, max(1, round(k * scale))))
        fade = 1.0
        if sharp is not None and self._animated():
            if not self._settled:
                self._settled = time.monotonic()
                self._stir()
            fade = min(1.0, (time.monotonic() - self._settled) / 0.2)
        if sharp is None or fade < 1:
            i = self._index(bearing)
            self._paint_ship(cr, self._ready_picture(i)[0], k, water)
            if turning:
                self._shown(i)
        elif self._turn:
            self._turn.clear()              # come to rest: only the large picture is needed
        if sharp is not None:
            self._paint_ship(cr, sharp, k, water, fade)
        lit = self.hot or self.open
        if lit in PARTS and lit in self.shelves and sharp is not None:
            cr.set_operator(cairo.OPERATOR_ADD)
            try:
                self._paint_ship(cr, self._tint(self.stop, lit, sharp, accent), k, water, fade)
            except GLib.Error as e:
                logger.debug(f"Shipwright's ship: {e}")
        cr.restore()
        if self.labelled:
            if turning:
                self._labels(cr, k, x, sea, water, points, accent, True)
            else:
                # written once: the swell passes under them twenty times a second
                now = (w, h, scale, accent, k, x, sea, self.head, self.stop, self.inset, self.hot, self.open, tuple(self.shelves.items()))
                if self._words_for != now:
                    self._words = cairo.ImageSurface(cairo.FORMAT_ARGB32, w * scale, h * scale)
                    self._words.set_device_scale(scale, scale)
                    self._labels(cairo.Context(self._words), k, x, sea, water, points, accent, False)
                    self._words_for = now
                cr.set_source_surface(self._words, 0, 0)
                cr.paint()
        else:
            self.boxes = {}
            g = cairo.LinearGradient(0, 0, 0, 230)      # the page's name stands on it, sails or not
            dark = shade(accent, 0.72, 0.05)
            g.add_color_stop_rgba(0, *dark, 0.92)
            g.add_color_stop_rgba(0.55, *dark, 0.70)
            g.add_color_stop_rgba(1, *dark, 0)
            cr.set_source(g)
            cr.rectangle(0, 0, room, 230)
            cr.fill()
        return False

    @staticmethod
    def _round(cr, w, h, r):
        cr.move_to(0, 0)
        cr.line_to(w, 0)
        cr.arc(w - r, h - r, r, 0, math.pi / 2)
        cr.arc(r, h - r, r, math.pi / 2, math.pi)
        cr.close_path()
        cr.clip()

    def _paint_sea(self, cr, w, h, scale, accent, bearing, k, x, sea, water, turning):
        wet = None if turning else self._seas.get((self.stop, accent))
        top = sea - water * TALL * k
        if wet is None:
            step = self._ready_picture(self._index(bearing))[1]
            if step is None:
                cr.set_source_rgb(*shade(accent, 0.85, 0.10))
                cr.paint()
            else:
                self._sea.lay(cr, step, k, x, top)
            return
        self._sea.still(cr, wet, w, h, scale, k, x, top)
        if self._t:
            self._sea.swell(cr, w, h, Eye(bearing, k, x, sea).horizon, self._t)

    def _labels(self, cr, k, sx, sea, water, points, accent, turning):
        self.boxes = {}
        room, tight = self._room()
        ctx = self.get_style_context()
        fd = ctx.get_font(ctx.get_state()).copy()
        fd.set_weight(Pango.Weight.BOLD)
        fd.set_size(int(fd.get_size() * 0.95))
        layout = self.create_pango_layout("")
        layout.set_font_description(fd)
        ship_l, ship_r = sx + k * 0.14, sx + k * 0.83
        bh, top = 36, (24 if self.low() else max(112 if not tight else 24, 0 if self.inset else self.head + 10))
        step = min(92, (min(sea, self.get_allocated_height() * 0.86) - 40 - bh - top) / 3)
        for shelf, (_part, side, row) in PARTS.items():
            if shelf not in self.shelves:
                continue
            name = self.shelves[shelf]
            hot = shelf in (self.hot, self.open)
            layout.set_text(name, -1)
            nw, nh = layout.get_pixel_size()
            bw = nw + 54
            if tight:
                name, bw = "", 44
            by = top + row * step
            out = self.inset > 0        # beside a drawer they keep to the edges, out of the ship's way
            bx = room - bw - 12 if side == "right" and out else 12 if out else (
                min(room - bw - 12, ship_r + 18) if side == "right" else max(12, ship_l - bw - 18))
            # a line to its part: to every one at rest, to the one looked at in its own view
            if not turning and (self.stop == "rest" or shelf == self.stop):
                ax, ay = points[shelf]
                px, py = sx + ax * k, sea + (ay - water) * TALL * k
                ex, away = (bx, -14) if side == "right" else (bx + bw, 14)
                cr.new_path()
                cr.move_to(ex, by + bh / 2)
                cr.line_to(ex + away, by + bh / 2)
                cr.line_to(px, py)
                cr.set_source_rgba(*accent, 0.95 if hot else 0.38)
                cr.set_line_width(1.8 if hot else 1)
                cr.stroke()
                cr.arc(px, py, 5 if hot else 3.4, 0, 2 * math.pi)
                cr.set_source_rgb(*accent)
                cr.fill()
            _rounded(cr, bx, by, bw, bh, bh / 2)
            cr.set_source_rgba(*shade(accent, 0.70, 0.36 if hot else 0.10), 0.95 if hot else 0.86)
            cr.fill_preserve()
            cr.set_source_rgba(*accent, 1 if hot else 0.45)
            cr.set_line_width(1.6 if hot else 1.2)
            cr.stroke()
            pb = get_icon_pixbuf(self.icons.get(shelf, "package-symbolic"), 17, _hex(accent))
            if pb is not None:
                Gdk.cairo_set_source_pixbuf(cr, pb, bx + 13, by + (bh - 17) / 2)
                cr.paint()
            if name:
                cr.move_to(bx + 38, by + (bh - nh) / 2)
                cr.set_source_rgb(1, 1, 1)
                PangoCairo.show_layout(cr, layout)
            self.boxes[shelf] = (bx, by, bw, bh)
