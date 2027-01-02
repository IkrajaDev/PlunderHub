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

"""The welcome window, a voyage: one camera round the ship, a card at every
stop. She comes out of the fog, the logo rises out of the water and the
boards come down on their ropes (ui/welcome_boards.py); at the end land is
sighted at dawn, with GitHub, Ko-fi and Report bug on boards of their own,
and Set sail! takes her into the sun. The language is picked on the first
page and the whole program follows at once.

The first time (forced) there is no Close, only a quiet Skip; Set sail! or
Skip marks it seen. Opened again from the sidebar's logo Esc closes it too.

Performance: the way is made of small ready pictures (assets/voyage), read
and scaled on a thread of their own (libwebp and cairo let go of Python's
lock there); the window only copies them. Late ones are left out, never
waited for. What moves at a stop (lamps, fog, the boards, the wheel) repaints
its own place alone, and rests when nobody is there (Tour.REST).
How the pictures are made: PlunderHubDemos/welcome-voyage."""

import json
import math
import random
import threading
import time
import webbrowser
from pathlib import Path

import cairo
from gi.repository import PangoCairo

from plunderhub.constants import APP_VERSION, KOFI_URL
from plunderhub.gi_setup import Gdk, GdkPixbuf, GLib, Gtk, Pango, screen_room
from plunderhub.i18n import LANGUAGE_NATIVE_NAMES, LANGUAGE_ORDER
from plunderhub.logging_setup import logger
from plunderhub.ui.animated_hero import _webp_frames, _webp_lib, argb_surface
from plunderhub.ui.home_mixin import _accent_rgb, _rounded
from plunderhub.ui.welcome_boards import Hanger, Plank, SmallBoard

GITHUB_URL = "https://github.com/IkrajaDev/PlunderHub"
LICENSE_URL = "https://github.com/IkrajaDev/PlunderHub/blob/main/LICENSE"
ASSETS = Path(__file__).resolve().parent.parent / "assets" / "voyage"
LOGO = ASSETS.parent / "PlunderHub_ikon.svg"
FPS = 30
BACK = 1.7              # the way back is quicker
W, WIDEST = 1280, 1600  # the window every length is meant for; how wide it gets on a large screen
CARD = 568              # a card's picture
TURNS = 4.2             # seconds a card shows one picture
CORNER = 18

# (title, words, the pictures it shows by turns, the card's side; "ropes": boards over the whole window)
STOPS = [("wt_ahoy", "wt_tagline", None, "ropes"), ("wt_games_t", "wt_games_s", ("library", "overview"), "left"), ("wt_get_t", "wt_get_s", ("map", "mapcard", "bounty"), "left"),
         ("wt_mods_t", "wt_mods_s", ("mods", "moddone"), "left"), ("wt_fix_t", "wt_fix_s", ("tune", "windows", "perf"), "left"), ("wt_ship_t", "wt_ship_s", ("ship", "protons", "bilge"), "right"), ("wt_couch_t", "wt_couch_s", ("console", "horizon", "themes", "gruvbox"), "right"),
         ("wt_land", "wt_helm", None, "ropes")]
LAST = len(STOPS) - 1
OPENING, LEAVING = 0, 8     # the legs that lead to no other stop
CSS = """
button.vy-sign { background: none; border: none; box-shadow: none; padding: 0; min-width: 0; min-height: 0; font-weight: 700; font-size: %(g)d%%; outline: none; }
.vy-card { background-color: rgba(3,16,18,0.80); border: 1px solid alpha(%(a)s,0.30); border-radius: 18px; padding: %(p)dpx; }
.vy-title { color: #fff; font-weight: 800; font-size: %(t)d%%; }
.vy-text { color: rgba(255,255,255,0.80); font-size: %(s)d%%; }
button.vy-btn { background-image: none; background-color: rgba(3,16,18,0.62); border: 1px solid rgba(255,255,255,0.16); box-shadow: none; border-radius: 999px;
  color: #fff; font-weight: 700; padding: %(y)dpx %(x)dpx; font-size: %(s)d%%; }
button.vy-btn:hover, button.vy-btn:focus { background-color: rgba(30,70,68,0.85); border-color: %(a)s; outline: none; }
button.vy-main { background-color: %(a)s; border-color: transparent; color: #04211d; } button.vy-main label { color: #04211d; }
button.vy-main:hover, button.vy-main:focus { background-color: shade(%(a)s,1.12); border-color: #fff; }
button.vy-quiet { background-color: transparent; border-color: transparent; color: rgba(255,255,255,0.72); }
"""


def eased(x):
    """0..1, slow at both ends."""
    x = max(0.0, min(1.0, x))
    return x * x * (3 - 2 * x)


def webp_size(path):
    """(width, height), from the first bytes of the file."""
    with open(path, "rb") as f:
        b = f.read(30)
    if b[12:16] == b"VP8X":
        return 1 + int.from_bytes(b[24:27], "little"), 1 + int.from_bytes(b[27:30], "little")
    if b[12:16] == b"VP8L":
        v = int.from_bytes(b[21:25], "little")
        return 1 + (v & 0x3FFF), 1 + (v >> 14 & 0x3FFF)
    return int.from_bytes(b[26:28], "little") & 0x3FFF, int.from_bytes(b[28:30], "little") & 0x3FFF


def read(name):
    """A picture of the voyage as a surface; None if it can't be read."""
    path = ASSETS / f"{name}.webp"
    try:
        if _webp_lib() is not None:
            return next(_webp_frames(path, *webp_size(path), False, lambda: False, once=True))[0]
        return argb_surface(GdkPixbuf.Pixbuf.new_from_file(str(path)))
    except Exception as e:
        logger.warning(f"Welcome tour, {name}: {e}")
        return None


def scaled(pic, w, h, good=False):
    """pic made w x h real pixels, ready to be copied."""
    out = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    cr = cairo.Context(out)
    if pic is None:             # can't be read: the night, not a hole in the window
        cr.set_source_rgb(0.01, 0.12, 0.13)
        cr.paint()
        return out
    cr.scale(w / pic.get_width(), h / pic.get_height())
    cr.set_operator(cairo.OPERATOR_SOURCE)
    cr.set_source_surface(pic, 0, 0)
    cr.get_source().set_filter(cairo.FILTER_GOOD if good else cairo.FILTER_BILINEAR)
    cr.get_source().set_extend(cairo.EXTEND_PAD)
    cr.paint()
    return out


class Way:
    """One leg being sailed: its pictures made ready ahead on a thread, in step with the clock."""
    AHEAD = 5

    def __init__(self, leg, back, size):
        n = len(list(ASSETS.glob(f"leg{leg}-*.webp")))
        self.names = [f"leg{leg}-{i:03d}" for i in range(1, n + 1)]
        if back:
            self.names.reverse()
        self.fps = FPS * (BACK if back else 1)
        self.size, self.ready, self.lock = size, {}, threading.Condition()
        self.began = None
        self.now, self.stopped, self.shown, self.missed = -1, False, 0, 0
        threading.Thread(target=self._make, daemon=True).start()

    def _make(self):
        i = 0
        while i < len(self.names):
            with self.lock:
                while not self.stopped and i > self.now + self.AHEAD:
                    self.lock.wait(0.5)
                if self.stopped:
                    return
                i = max(i, self.now)            # those whose time is over aren't made any more
            pic = scaled(read(self.names[i]), *self.size)
            with self.lock:
                self.ready[i] = pic
            i += 1

    def at(self):
        """The picture for this moment (None: nothing newer), and whether the leg is over."""
        if self.began is None:
            if 0 not in self.ready and self.names:
                return None, False              # sails once the first is there
            self.began = time.monotonic()
        due = int((time.monotonic() - self.began) * self.fps)
        with self.lock:
            have = [i for i in self.ready if i <= due]
            pic = None
            if have and max(have) > self.now:
                last = max(have)
                self.missed += last - self.now - 1
                self.shown += 1
                self.now, pic = last, self.ready[last]
            for i in have:
                del self.ready[i]
            self.lock.notify()
        return pic, due >= len(self.names)

    def stop(self):
        with self.lock:
            self.stopped = True
            self.ready.clear()
            self.lock.notify()


class Stage(Gtk.DrawingArea):
    """The sea, filling the window."""
    RISES = (1.05, 2.95)        # the opening: when the logo starts to come up, and is up (s)
    BOARDS = 2.85               # and when the boards come down
    WATER = 0.80                # the line the logo rises from, down the window
    LAMPS = ((0.651, 0.618, 1.0), (0.699, 0.618, 1.0), (0.660, 0.688, 0.55), (0.690, 0.725, 0.6))        # at the first stop: x, y, size

    def __init__(self, voyage):
        super().__init__()
        self.v, self.way, self.pic, self.old, self.fade = voyage, None, None, None, None
        self.stills, self.wheel, self.turn, self._tick, self._sway = {}, None, 0.0, 0, 0       # turn: in degrees
        self.spot = json.loads((ASSETS / "wheel.json").read_text())
        self.paints, self.cost = 0, 0.0
        self.waits = None       # a melt whose picture isn't read yet
        self.opening, self.up, self.logo, self.comes = False, 1.0, None, False      # up: how far the logo is; comes: it melts in with the stop
        self.leaving, self.light = False, 0.0
        self._life, self.alive, self.wisps = 0, 0.0, None
        rnd = random.Random(3)
        self.drops = [(rnd.uniform(0.02, 0.98), rnd.uniform(1.5, 3.4), rnd.random()) for _ in range(46)]
        self.connect("draw", self._draw)
        self.connect("unmap", lambda *_: self.let_go())
        self.connect("destroy", lambda *_: self.let_go())

    def px(self):
        k = self.get_scale_factor()
        return self.v.w * k, self.v.h * k

    def still(self, i):
        """A stop's own picture in the window's size; the neighbours are made ready on a thread."""
        key = (i, self.px())
        if key not in self.stills:
            self.stills[key] = scaled(read(f"stop{i}"), *self.px(), good=True)
        return self.stills[key]

    def make_ready(self, page, only=False):
        only = only or self.opening             # the neighbours can wait till she has come
        size, near = self.px(), (page, page + 1, page - 1)
        want = near[:1] if only else near
        self.stills = {k: v for k, v in self.stills.items() if k[0] in near}

        def work():
            for i in want:
                if 0 <= i < len(STOPS) and (i, size) not in self.stills:
                    self.stills[(i, size)] = scaled(read(f"stop{i}"), *size, good=True)
            if page >= len(STOPS) - 2 and self.wheel is None and not only:
                self.wheel = [read(f"wheel-{n:02d}") for n in range(self.spot["steps"])]
        threading.Thread(target=work, daemon=True).start()

    def let_go(self):
        if self.way:
            self.way.stop()
            self.way = None
        if self._tick:
            self.remove_tick_callback(self._tick)
            self._tick = 0
        if self._sway:
            GLib.source_remove(self._sway)
            self._sway = 0
        if self._life:
            GLib.source_remove(self._life)
            self._life = 0

    # --- the opening: out of the fog

    def open(self):
        self.opening, self.up, self.goal, self.done = True, 0.0, 0, self.v._show_card
        self.pic = scaled(read("leg0-001"), *self.px())
        self._make_logo()
        self.way = Way(OPENING, False, self.px())
        self._tick = self.add_tick_callback(self._open_step)

    def _open_step(self, *_):
        pic, over = self.way.at()
        if pic is not None:
            self.pic = pic
        t = time.monotonic() - self.way.began if self.way.began else 0
        self.up = eased((t - self.RISES[0]) / (self.RISES[1] - self.RISES[0]))
        self.queue_draw()
        if (t >= self.BOARDS or over) and not self.v.landed:
            self.done()
        if over:
            self.v.tally.append((self.way.shown, self.way.missed))
            self._opened(0.12)
            return False
        return True

    def _opened(self, takes):
        self.way.stop()
        self.way, self.opening = None, False

        def neighbours():       # not under the boards' coming
            if self.v.page == 0 and not self.v.finished:
                self.make_ready(0)
                self.v.make_pictures(0)
            return False
        GLib.timeout_add(700, neighbours)
        self._melt(takes)
        self._tick = self.add_tick_callback(self._step)

    def skip_open(self):
        """A click or a key: all of it at once."""
        if not self.opening:
            return
        self.remove_tick_callback(self._tick)
        self._tick = 0
        first, began = self.up, time.monotonic()

        def rise(*_):
            p = min(1.0, (time.monotonic() - began) / 0.35)
            self.up = first + (1 - first) * (1 - (1 - p) ** 3)
            self.queue_draw()
            return p < 1
        self.add_tick_callback(rise)
        self._opened(0.35)
        if not self.v.landed:
            self.done()

    # --- from stop to stop

    def sail(self, a, b, arrived):
        """From stop a to stop b: along the way when it's the next one, else one picture melts into the other."""
        self.let_go()
        self.done, self.goal, self.turn, self.waits, self.comes = arrived, b, 0.0, None, True
        if abs(a - b) == 1 and self.v.moves:
            self.old, self.fade = None, None
            self.way = Way(max(a, b), b < a, self.px())
        else:
            self._melt(0.45 if self.v.moves else 0.0)
        self._tick = self.add_tick_callback(self._step)

    def _melt(self, takes):
        """Into the stop's own picture - as soon as it is ready: never read here, the window would stand still for it."""
        if self.pic is not None and (self.goal, self.px()) not in self.stills:
            self.waits = takes
            return
        self.waits = None
        self.old, self.pic = self.pic, self.still(self.goal)
        self.fade = (time.monotonic(), max(0.001, takes))

    def _step(self, *_):
        if self.way:
            pic, over = self.way.at()
            if pic is not None:
                self.pic = pic
                self.queue_draw()
            if over:
                logger.debug(f"Welcome tour: {self.way.shown} pictures shown, {self.way.missed} left out")
                self.v.tally.append((self.way.shown, self.way.missed))
                self.way.stop()
                self.way = None
                self._melt(0.16)
                self.done()
            return True
        if self.waits is not None:
            self._melt(self.waits)
            return True
        if self.fade:
            self.queue_draw()
            if time.monotonic() - self.fade[0] < self.fade[1]:
                return True
            self.fade = self.old = None
            if self.done and not self.v.landed:
                self.done()
        self._tick = 0
        if self.goal == LAST:
            self._sway = self._sway or GLib.timeout_add(80, self._swing)
        elif self.goal == 0:
            self.alive = time.monotonic()
            self._life = self._life or GLib.timeout_add(66, self._live)
        return False

    def _swing(self):
        """The helm at rest: a slow sway, the wheel's own square alone, while the window is used."""
        t = time.monotonic()
        if self.v.moves and self.v.dlg.is_active() and t - self.v.stirred < self.v.REST:
            self.turn = 4.0 * math.sin(t * 0.8) + 1.4 * math.sin(t * 1.9)
            self._touch_wheel()
        return True

    def _touch_wheel(self):
        x, y, w, h = (v * side for v, side in zip(self.spot["box"], (self.v.w, self.v.h) * 2))
        self.queue_draw_area(int(x) - 4, int(y) - 4, int(w) + 8, int(h) + 8)

    def _live(self):
        """At anchor: her lamps flicker and wisps of fog drift by, while the window is used."""
        if self.v.moves and self.v.dlg.is_active() and time.monotonic() - self.v.stirred < self.v.REST:
            self.queue_draw_area(0, int(self.v.h * 0.54), self.v.w, int(self.v.h * 0.30))
        return True

    def leave(self, done):
        """Set sail!: the wheel hard over, the island comes near, the sun fills the window."""
        self.let_go()
        if not self.v.moves:
            done()
            return
        began, first = time.monotonic(), self.turn
        self.way, self.leaving = Way(LEAVING, False, self.px()), True

        def step(*_):
            t = time.monotonic() - began
            if self.way:
                pic, _over = self.way.at()
                if pic is not None:
                    self.pic = pic
            self.turn = first + 330 * eased(t / 1.7)
            self.light = eased((t - 0.75) / 1.05)
            self.queue_draw()
            if t < 1.85:
                return True
            if self.way:
                self.way.stop()
                self.way = None
            done()
            return False
        self.add_tick_callback(step)

    def _copy(self, cr, pic, a=1.0):
        k = self.get_scale_factor()
        cr.save()
        cr.scale(1 / k, 1 / k)
        cr.set_source_surface(pic, 0, 0)
        cr.get_source().set_filter(cairo.FILTER_NEAREST)
        cr.paint_with_alpha(a) if a < 1 else cr.paint()
        cr.restore()

    def _draw(self, _w, cr):
        began = time.perf_counter()
        w, h = self.v.w, self.v.h
        if self.pic is None:
            self.pic = self.still(self.v.page)
        a = min(1.0, (time.monotonic() - self.fade[0]) / self.fade[1]) if self.fade else 1.0
        if a < 1 and self.old is not None:
            self._copy(cr, self.old)
        self._copy(cr, self.pic, a)
        if (not self.way or self.leaving) and self.v.page == LAST and self.wheel is not None:
            self._draw_wheel(cr, w, h)
        # dark under the buttons
        g = cairo.LinearGradient(0, h - self.v.u(110), 0, h)
        g.add_color_stop_rgba(0, 0, 0.03, 0.035, 0)
        g.add_color_stop_rgba(1, 0, 0.03, 0.035, 0.62)
        cr.set_source(g)
        cr.rectangle(0, h - self.v.u(110), w, self.v.u(110))
        cr.fill()
        if self.v.page == 0 and (self.opening or not self.way and self.waits is None):
            if self._life:
                self._draw_life(cr, w, h)
            self._draw_logo(cr, w, h, a if self.comes else 1.0)
        if self.leaving:
            self._draw_sun(cr, w, h)
        # the window's round corners, cut out of what is there
        cr.set_operator(cairo.OPERATOR_CLEAR)
        for cx, cy, x0, y0, s in ((0, 0, CORNER, CORNER, math.pi), (w, 0, w - CORNER, CORNER, 1.5 * math.pi),
                                  (w, h, w - CORNER, h - CORNER, 0), (0, h, CORNER, h - CORNER, math.pi / 2)):
            cr.move_to(cx, cy)
            cr.arc(x0, y0, CORNER, s, s + math.pi / 2)
            cr.close_path()
            cr.fill()
        self.paints += 1
        self.cost += time.perf_counter() - began
        return False

    def _draw_wheel(self, cr, w, h):
        """The nearest of its pictures, one for every step of a spoke's way to the next: it's seen at a slant, so turned flat
        it would bend. What is left, under a degree, is turned here: no steps to be seen in a slow sway."""
        step, n = self.spot["step"], self.spot["steps"]
        i = round(self.turn / step)
        picture = self.wheel[i % n]
        if picture is None:
            return
        x, y, bw, _bh = self.spot["box"]
        fit = bw * w / picture.get_width()
        cr.save()
        cr.translate(self.spot["x"] * w, self.spot["y"] * h)
        cr.rotate(math.radians(self.turn - i * step))
        cr.translate((x - self.spot["x"]) * w, (y - self.spot["y"]) * h)
        cr.scale(fit, fit)
        cr.set_source_surface(picture, 0, 0)
        cr.get_source().set_filter(cairo.FILTER_BILINEAR)
        cr.get_source().set_extend(cairo.EXTEND_PAD)        # it goes on under the window's edge
        cr.rectangle(0, 0, picture.get_width(), picture.get_height() + 12)
        cr.fill()
        cr.restore()

    def _make_logo(self):
        """The skull and the name on nothing, made once."""
        k, u, accent = self.get_scale_factor(), self.v.u, _accent_rgb(self)
        size, side, over = u(136), u(26), u(20)
        layout = self.create_pango_layout("")
        font = Pango.FontDescription("Inter Heavy")
        font.set_absolute_size(u(73) * Pango.SCALE)
        layout.set_font_description(font)
        layout.set_markup('<span color="#ffffff">Plunder</span><span color="#%02x%02x%02x">Hub</span>' % tuple(int(c * 255) for c in accent))
        tw, th = layout.get_pixel_size()
        w, h = size + u(16) + tw + 2 * side, size + 2 * over
        pic = cairo.ImageSurface(cairo.FORMAT_ARGB32, w * k, h * k)
        pic.set_device_scale(k, k)
        cr = cairo.Context(pic)
        glow = cairo.RadialGradient(side + size / 2, h / 2, 0, side + size / 2, h / 2, size * 0.62)
        glow.add_color_stop_rgba(0, *accent, 0.42)
        glow.add_color_stop_rgba(1, *accent, 0)
        cr.set_source(glow)
        cr.paint()
        cr.save()
        cr.translate(side, over)
        cr.scale(1 / k, 1 / k)
        Gdk.cairo_set_source_pixbuf(cr, GdkPixbuf.Pixbuf.new_from_file_at_size(str(LOGO), size * k, size * k), 0, 0)
        cr.paint()
        cr.restore()
        x, y = side + size + u(16), (h - th) / 2 + u(6)
        for down, dark in ((u(5), 0.28), (u(3), 0.45)):
            cr.move_to(x + down * 0.5, y + down)
            PangoCairo.layout_path(cr, layout)
            cr.set_source_rgba(0, 0.04, 0.05, dark)
            cr.fill()
        cr.move_to(x, y)
        PangoCairo.show_layout(cr, layout)
        self.logo = (pic, w, h)

    def _draw_logo(self, cr, w, h, a=1.0):
        if self.logo is None:
            self._make_logo()
        pic, lw, lh = self.logo
        u, up, water = self.v.u, self.up, self.WATER * h
        x, y = u(18), water + (u(14) - water) * up      # from under the water to its place
        cr.save()
        cr.rectangle(0, 0, w, water)
        cr.clip()
        cr.set_source_surface(pic, x, y)
        cr.paint_with_alpha(a) if a < 1 else cr.paint()
        cr.restore()
        if up >= 1:
            return
        t, over = time.monotonic(), water - y - lh      # over: how high its foot is over the water
        near = max(0.0, 1 - over / (h * 0.30)) if over > 0 else 1.0
        if near > 0:
            band = max(2, u(4))                         # what the water gives back of it, wavy
            for i in range(int(h * 0.16 / band)):
                top = water + i * band
                cr.save()
                cr.rectangle(0, top, w, band)
                cr.clip()
                cr.translate(math.sin(t * 5 + i * 0.8) * u(1 + i * 0.28), 2 * water)
                cr.scale(1, -1)
                cr.set_source_surface(pic, x, y)
                cr.paint_with_alpha(0.42 * near * (1 - i * band / (h * 0.16)))
                cr.restore()
            for i in range(4):                          # rings on it
                p = (t * 0.7 + i / 4) % 1
                cr.save()
                cr.translate(x + lw / 2, water)
                cr.scale(lw * (0.42 + 0.30 * p), u(7 + 15 * p))
                cr.arc(0, 0, 1, 0, 2 * math.pi)
                cr.restore()
                cr.set_line_width(u(1.6))
                cr.set_source_rgba(*(0.4 + 0.6 * c for c in _accent_rgb(self)), 0.50 * near * (1 - p) * eased(up * 14))
                cr.stroke()
        for across, size, late in self.drops if up > 0.02 else ():     # water running off it
            p = (up * 2.6 + late) % 1
            top = y + lh * 0.78 + p * p * h * 0.20
            if top < water:
                cr.arc(x + lw * (0.04 + 0.92 * across), top, u(size) * 0.6, 0, 2 * math.pi)
                cr.set_source_rgba(0.75, 1, 0.95, 0.62 * (1 - p) * (1 - up))
                cr.fill()

    def _draw_life(self, cr, w, h):
        t = time.monotonic()
        cr.save()
        cr.set_operator(cairo.OPERATOR_ADD)
        for i, (across, down, size) in enumerate(self.LAMPS):
            lit = 0.55 + 0.20 * math.sin(t * 7.1 + i * 2) + 0.14 * math.sin(t * 13.7 + i * 5) + 0.11 * math.sin(t * 2.3 + i)
            x, y, r = across * w, down * h, self.v.u(46) * size
            glow = cairo.RadialGradient(x, y, 0, x, y, r)
            glow.add_color_stop_rgba(0, 0.25, 0.85, 0.70, 0.46 * lit)
            glow.add_color_stop_rgba(0.35, 0.06, 0.42, 0.34, 0.30 * lit)
            glow.add_color_stop_rgba(1, 0, 0, 0, 0)
            cr.set_source(glow)
            cr.rectangle(x - r, y - r, 2 * r, 2 * r)
            cr.fill()
        cr.restore()
        if self.wisps is None:
            self.wisps = [self._wisp(random.Random(8 + n), w, max(1, int(h * 0.13))) for n in range(3)]
        for n, wisp in enumerate(self.wisps):
            way = ((t - self.alive) * (0.010 + 0.005 * n) + n * 0.37) % 1
            cr.set_source_surface(wisp, (way * 2 - 1) * w * (1 if n % 2 else -1), h * (0.615 + 0.035 * n))
            cr.paint_with_alpha(min(1, (t - self.alive) / 2) * math.sin(math.pi * way) ** 0.7)

    @staticmethod
    def _wisp(rnd, w, h):
        """A long soft cloud, made once."""
        out = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
        cr = cairo.Context(out)
        for _ in range(26):
            r = rnd.uniform(0.16, 0.38) * h
            cr.save()
            cr.translate(rnd.uniform(0.16, 0.84) * w, rnd.uniform(0.40, 0.62) * h)
            cr.scale(rnd.uniform(3, 6), 1)
            puff = cairo.RadialGradient(0, 0, 0, 0, 0, r)
            puff.add_color_stop_rgba(0, 0.22, 0.60, 0.56, 0.085)
            puff.add_color_stop_rgba(1, 0.22, 0.60, 0.56, 0)
            cr.set_source(puff)
            cr.arc(0, 0, r, 0, 2 * math.pi)
            cr.fill()
            cr.restore()
        return out

    def _draw_sun(self, cr, w, h):
        x, y, p = 0.835 * w, 0.30 * h, self.light
        sun = cairo.RadialGradient(x, y, 0, x, y, w * (0.10 + 1.7 * p))
        sun.add_color_stop_rgba(0, 1, 0.97, 0.86, min(1, p * 1.7))
        sun.add_color_stop_rgba(0.45 + 0.4 * p, 1, 0.84, 0.55, min(1, p * 1.25))
        sun.add_color_stop_rgba(1, 1, 0.62, 0.28, max(0, p * 2 - 1))
        cr.set_source(sun)
        cr.paint()


def rounded(name, w, h):
    """A card's picture, in its size and with its round corners."""
    out, src = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h), read(name)
    if src is not None:
        cr = cairo.Context(out)
        _rounded(cr, 0, 0, w, h, 11 * w / CARD)
        cr.clip()
        cr.scale(w / src.get_width(), h / src.get_height())
        cr.set_source_surface(src, 0, 0)
        cr.get_source().set_filter(cairo.FILTER_BEST)
        cr.paint()
    return out


class Picture(Gtk.DrawingArea):
    """A card's pictures, one melting into the next. All ready made (Tour.make_pictures), only copied here."""

    def __init__(self, voyage, names, cut=0):
        super().__init__()
        self.v, self.names, self.i, self.began = voyage, names, 0, 0.0
        self.tall = voyage.u(CARD * 9 / 16) - cut
        self.set_size_request(voyage.u(CARD), self.tall)
        self.set_halign(Gtk.Align.CENTER)
        self.connect("draw", self._draw)
        if len(names) > 1 and voyage.moves:
            timer = GLib.timeout_add(int(TURNS * 1000), self._turn)
            self.connect("destroy", lambda *_: GLib.source_remove(timer))

    def _turn(self):
        if self.v.dlg.is_active() and self.names[(self.i + 1) % len(self.names)] in self.v.pictures:
            self.i, self.began = (self.i + 1) % len(self.names), time.monotonic()
            self.add_tick_callback(self._melt)
        return True

    def _melt(self, *_):
        self.queue_draw()
        return time.monotonic() - self.began < 0.6

    def _draw(self, _w, cr):
        k = self.get_scale_factor()
        p = min(1.0, (time.monotonic() - self.began) / 0.6) if self.began else 1.0
        _rounded(cr, 0, 0, self.v.u(CARD), self.tall, self.v.u(11))
        if self.tall < self.v.u(CARD * 9 / 16):
            cr.clip()               # cut short: round at its new foot too
        cr.new_path()
        cr.scale(1 / k, 1 / k)
        for name, a in ((self.names[self.i - 1], 1.0), (self.names[self.i], p)):
            if name is not self.names[self.i] and p >= 1:
                continue
            cr.set_source_surface(self.v.picture(name), 0, 0)
            cr.paint_with_alpha(a) if a < 1 else cr.paint()
        return False


class Dots(Gtk.DrawingArea):
    def __init__(self, voyage):
        super().__init__()
        self.v = voyage
        self.gap = voyage.u(20)
        self.set_size_request(self.gap * len(STOPS), voyage.u(26))
        self.set_valign(Gtk.Align.CENTER)
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.connect("draw", self._draw)
        self.connect("button-press-event", lambda _w, e: self.v.go(max(0, min(len(STOPS) - 1, int(e.x // self.gap)))) or True)

    def _draw(self, _w, cr):
        accent, y = _accent_rgb(self), self.get_allocated_height() / 2
        for i in range(len(STOPS)):
            x = self.gap * (i + 0.5)
            here = i == self.v.page
            cr.arc(x, y, self.v.u(5.5) if here else self.v.u(3.6), 0, 2 * math.pi)
            cr.set_source_rgba(*(accent if here else (1, 1, 1)), 1 if here else 0.62 if i < self.v.page else 0.34)
            cr.fill()
        return False


class Tour:
    REST = 12                   # without a sign of anyone for so long (s), what moves at a stop comes to rest

    def __init__(self, app, forced=False):
        self.app, self.forced, self.page, self.finished, self.landed, self.tally = app, forced, 0, False, True, []
        self.pictures = {}
        self.stirred = time.monotonic()         # the last sign of someone there
        s = Gtk.Settings.get_default()
        self.moves = bool(s.get_property("gtk-enable-animations"))
        self.w, self.h = self._size()
        self.k = self.w / W
        self.dlg = Gtk.Dialog(transient_for=app._dialog_transient_parent(), modal=True)
        self.dlg.set_title(app._("wt_ahoy"))
        self.dlg.set_decorated(False)
        self.dlg.set_resizable(False)
        visual = self.dlg.get_screen().get_rgba_visual()
        if visual is not None:
            self.dlg.set_visual(visual)
        self.dlg.get_style_context().add_class("home-launch-dialog")
        self.dlg.get_style_context().add_class("welcome-tour")
        self.dlg.get_action_area().set_no_show_all(True)
        self.dlg.get_action_area().hide()
        self.dlg.get_content_area().set_border_width(0)
        self.provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), self.provider, Gtk.STYLE_PROVIDER_PRIORITY_USER + 5)
        self.signs = []                         # the last page's boards to press
        self.hang = Hanger(self.moves)
        self.no_launcher = not app._any_launcher_installed()       # one line more at the end, and Set sail! leads to the Shipwright
        self.tight, self.crop = 1.0, {}         # how much smaller the letters are; what each card's picture is short of
        self.overlay = Gtk.Overlay()
        self.overlay.set_size_request(self.w, self.h)
        self.stage = Stage(self)
        self.overlay.add(self.stage)
        self.card, self.slide, self.card_tick = None, 0.0, 0
        self.overlay.connect("get-child-position", self._place)
        self.foot = self._foot()
        self.overlay.add_overlay(self.foot)
        self.dlg.get_content_area().pack_start(self.overlay, True, True, 0)
        self.dlg.connect("key-press-event", self._on_key)
        self.dlg.add_events(Gdk.EventMask.POINTER_MOTION_MASK)
        self.dlg.connect("motion-notify-event", self._stir)
        self.dlg.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.dlg.connect("button-press-event", lambda *_: self.stage.skip_open())
        self.dlg.connect("delete-event", lambda *_: self.forced and not self.finished)
        self.dlg.connect("map", lambda *_: GLib.idle_add(lambda: self.dlg.get_window() is not None and self.dlg.set_focus(None)))
        self.dlg.plunderhub_nav = self._nav

    # --- sizes ---

    def _size(self):
        """16:9, as large as the screen lets it (a 1280x720 one leaves about 1100 px)."""
        room = screen_room(self.app)            # what a window may take here (the same as gi_setup._fit_to_screen)
        if room is None:
            w = W
        else:
            wide, high = room
            w = min(WIDEST, max(W, wide * 3 // 4), wide, int(high * 16 / 9))
        w = max(400, w) // 16 * 16
        return w, w * 9 // 16

    def u(self, v):
        """A length of the 1280 px window in this one."""
        return max(1, round(v * self.k))

    def _css(self):
        # the words go with the window, not under what can be read; a large system font counts for less here
        font = Pango.FontDescription(Gtk.Settings.get_default().get_property("gtk-font-name") or "Sans 10").get_size() / Pango.SCALE or 10
        dpi = Gtk.Settings.get_default().get_property("gtk-xft-dpi")
        dpi = dpi / 98304 if dpi > 0 else 1.0           # -1: nobody told (no settings service)
        own = {"small": 0.9, "large": 1.15, "xlarge": 1.3}.get(self.app.settings.get("font_scale"), 1.0)
        base = max(0.76, self.k) * self.tight * 10 / (font * dpi) ** 0.75 * (10 ** -0.25)
        base *= 1 / own ** 0.6
        self.text_k = base * font * dpi / 10
        css = CSS % dict(a=self.app._home_accent_hex(), p=self.u(16), t=round(196 * base), s=round(126 * base), g=round(116 * base),
                         y=self.u(7), x=self.u(20))
        self.provider.load_from_data(css.encode())

    def _fit(self):
        """A small window, a large font, a long language: first the pictures give way (cut from below, down to half), then all the
        letters together, till every card has its place over the buttons."""
        began = time.monotonic()
        self.crop = {}
        self.tight = 1.0
        for _try in range(14):
            self._css()
            over = False
            for i in range(len(STOPS)):
                self.crop[i] = 0                # measured whole, whatever the try before cut
                box = self._card(i)             # measured in its own place (an OffscreenWindow falls over in gi_setup's window hook)
                self.overlay.add_overlay(box)
                box.show_all()
                wide, high = self._card_size(box, i)
                self.crop[i] = max(0, high - self._card_room()) if STOPS[i][2] else 0
                if self.crop[i] > self.u(CARD * 9 / 16) * 0.5 or high - self.crop[i] > self._card_room() or wide > self.w - 2 * self.u(16):
                    over = True
                box.destroy()
            if not over:
                break
            self.tight *= 0.94
        logger.info(f"Welcome tour: {self.w}x{self.h}, letters {self.tight:.2f}, pictures cut {self.crop}, fitted in {(time.monotonic() - began) * 1000:.0f} ms")

    def _card_room(self):
        return self.h - self.foot.get_preferred_height()[1] - self.u(22)

    def _card_size(self, box, page):
        if box.vy_side == "ropes":              # how far to the right and down its boards reach
            self._even_boards(box)
            sizes = [board.get_preferred_size()[1] for board, _x, _y in box.boards]
            return max(x + s.width for s, (_b, x, _y) in zip(sizes, box.boards)), max(y + s.height for s, (_b, _x, y) in zip(sizes, box.boards))
        wide = max(box.get_preferred_width()[0], self.u(CARD) + 2 * self.u(16) + 2)
        return wide, box.get_preferred_height_for_width(wide)[1]

    def t(self, key):
        return self.app._(key)

    # --- the card ---

    def _label(self, text, css):
        lab = Gtk.Label(label=text, xalign=0)
        lab.set_line_wrap(True)
        lab.set_max_width_chars(1)
        lab.get_style_context().add_class(css)
        return lab

    def _card(self, i):
        title, words, picture, side = STOPS[i]
        if side == "ropes":
            return self._boards(i)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=self.u(10))
        box.get_style_context().add_class("vy-card")
        box.pack_start(Picture(self, picture, self.crop.get(i, 0)), False, False, 0)
        name = self._label(self.t(title), "vy-title")
        name.set_margin_top(self.u(6))
        box.pack_start(name, False, False, 0)
        box.pack_start(self._label(self.t(words), "vy-text"), False, False, 0)
        box.vy_side = side
        box.show_all()
        return box

    def _boards(self, i):
        """The first and the last page: a large board on ropes, small ones under it."""
        fixed, u = Gtk.Fixed(), self.u
        title, words = (self.t(key) for key in STOPS[i][:2])
        if i == 0:
            plank = Plank(self, title, words, 642, 212, big=50)
            small = [self._languages()]
            fixed.boards = [(plank, u(26) - u(plank.AIR), 0), (small[0], u(40), plank.foot())]
        else:
            plank = Plank(self, title, words, 440, 96, self.t("wt_no_launcher") if self.no_launcher else "", 56, 0.8)
            self.signs = small = [
                SmallBoard(self, "github-symbolic", self.t("about_view_github"), lambda: webbrowser.open(GITHUB_URL), 1, u(372), 0.8),
                SmallBoard(self, "\U0001F37B", self.t("about_support_kofi"), lambda: webbrowser.open(KOFI_URL), 2, u(372), 0.8),
                SmallBoard(self, "bug-symbolic", self.t("about_report_bug"), lambda: self.app._show_bug_report(self.signs[2]), 3, u(372), 0.8)]
            fixed.boards = [(plank, u(40) - u(plank.AIR), 0)] + [(sign, u(40), 0) for sign in small]
        for sign in small:
            sign.row = small
        for board, x, y in fixed.boards:
            fixed.put(board, x, y)
        fixed.vy_side = "ropes"
        fixed.show_all()
        return fixed

    def _even_boards(self, card):
        """In the window's own letters, so once the card is in it: the small ones under each other in the middle of the large one,
        that never narrower than they are."""
        (plank, left, top), small = card.boards[0], [board for board, _x, _y in card.boards[1:]]
        x, y = self.u(40), plank.foot()
        if small[0] in self.signs:
            wide = small[0].sizes()[0]
            plank.widen(max(self.u(440), wide - 2 * self.u(SmallBoard.AIR) + self.u(24)))
            x += (plank.wide - wide) // 2
        card.boards = [(plank, left, top)]
        for board in small:
            card.boards.append((board, x, y))
            y += board.sizes()[1] - self.u(10)
        for board, x, y in card.boards:
            card.move(board, x, y)

    def _place(self, _o, child, rect):
        """The card where its side is, a little lower while it comes in."""
        if child is not self.card:
            return False
        side = child.vy_side
        if side == "ropes":
            rect.x, rect.y, rect.width, rect.height = 0, 0, self.w, self.h
            return True
        m = self.u(30)
        wide, high = self._card_size(child, self.page)
        rect.x = m if side == "left" else self.w - m - wide
        room = self._card_room()
        rect.y = max(self.u(12), (room - high) // 2 + self.u(12)) + round(self.slide)
        rect.width, rect.height = wide, high
        return True

    def _show_card(self):
        self._drop_card()
        arrived, self.landed = not self.landed, True
        if arrived:
            if self.page == LAST:
                self._show_helm_buttons()
            # the neighbours' pictures now: under way the processor is the voyage's
            self.stage.make_ready(self.page)
            self.make_pictures(self.page)
        self.card = card = self._card(self.page)
        self.overlay.add_overlay(card)
        if card.vy_side == "ropes":
            self._let_down(card)
            return
        if not self.moves:
            return
        began, way = time.monotonic(), self.u(26)
        self.slide = way
        card.set_opacity(0)

        def step(*_):
            p = min(1.0, (time.monotonic() - began) / 0.34)
            q = 1 - (1 - p) ** 3
            self.slide = way * (1 - q)
            card.set_opacity(q)
            card.queue_resize()
            if p < 1:
                return True
            self.card_tick = 0
            return False
        self.card_tick = card.add_tick_callback(step)

    def _let_down(self, card):
        """The boards come down from over the window, and swing."""
        self._words()
        self._even_boards(card)
        self.overlay.set_overlay_pass_through(card, True)
        self.overlay.reorder_overlay(card, 0)           # under the buttons
        if not self.moves:
            return
        self.hang, began = Hanger(True), time.monotonic()

        def step(*_):
            p = min(1.0, (time.monotonic() - began) / 0.75)
            down = 1 - (1 - p) ** 3 + 0.055 * math.sin(p * math.pi * 2) * (1 - p)
            for board, x, y in card.boards:
                card.move(board, x, y + int((down - 1) * self.h * 0.85))
            self.hang.go_on()
            if p < 1:
                return True
            self.card_tick = 0
            self._sway()
            return False
        step()
        self.card_tick = card.add_tick_callback(step)

    def _sway(self):
        """The boards at rest: a slow sway, till nobody is there."""
        card = self.card
        if card is None or card.vy_side != "ropes" or self.card_tick or not self.moves or self.finished:
            return

        def step(*_):
            if time.monotonic() - self.stirred > self.REST:
                self.hang.rest()
                self.card_tick = 0
                return False
            self.hang.go_on()
            for board, _x, _y in card.boards:
                board.queue_draw()
            return True
        self.card_tick = card.add_tick_callback(step)

    def _stir(self, *_):
        self.stirred = time.monotonic()
        self._sway()
        return False

    def picture(self, name):
        if name not in self.pictures:
            k = self.stage.get_scale_factor()
            self.pictures[name] = rounded(name, self.u(CARD) * k, self.u(CARD * 9 / 16) * k)
        return self.pictures[name]

    def make_pictures(self, page, only=False):
        """This card's pictures and the next one's, on a thread; those of cards gone by are let go."""
        if self.stage.opening:
            return
        near = [n for i in (page, page + 1, page - 1) if 0 <= i < len(STOPS) for n in STOPS[i][2] or ()]
        want = list(STOPS[page][2] or ()) if only else near
        self.pictures = {n: p for n, p in self.pictures.items() if n in near}

        def work(mine):
            for n in want:
                if self.pictures is not mine:
                    return
                self.picture(n)
        threading.Thread(target=work, args=(self.pictures,), daemon=True).start()

    def _drop_card(self):
        if self.card is not None:
            if self.card_tick:
                self.card.remove_tick_callback(self.card_tick)
                self.card_tick = 0
            self.card.destroy()
            self.card, self.slide = None, 0.0

    # --- buttons ---

    def _button(self, text, action, css=None):
        b = Gtk.Button(label=text)
        b.get_style_context().add_class("vy-btn")
        if css:
            b.get_style_context().add_class(css)
        b.set_focus_on_click(False)
        b.set_valign(Gtk.Align.CENTER)
        b.connect("clicked", lambda *_: action())
        return b

    def _languages(self):
        b = SmallBoard(self, "", LANGUAGE_NATIVE_NAMES.get(self.app.lang, "English") + "  ▾", lambda: None, 1, self.u(190))
        pop = Gtk.Popover.new(b)
        pop.set_transitions_enabled(False)
        pop.get_style_context().add_class("game-menu")
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)

        def pick(code):
            pop.popdown()
            self.app._change_language(code)
            self._words()
            self._fit()
            self._show_card()
        for code in LANGUAGE_ORDER:
            r = Gtk.Button(label=LANGUAGE_NATIVE_NAMES[code])
            r.get_style_context().add_class("gm-row")
            r.get_child().set_xalign(0)
            r.connect("clicked", lambda _b, c=code: GLib.idle_add(pick, c))
            col.pack_start(r, False, False, 0)
        col.show_all()
        pop.add(col)
        b.connect("clicked", lambda *_: pop.popup())
        return b

    def _foot(self):
        foot = Gtk.Box(spacing=self.u(10))
        foot.set_valign(Gtk.Align.END)
        for side in ("start", "end"):
            getattr(foot, f"set_margin_{side}")(self.u(24))
        foot.set_margin_bottom(self.u(16))
        self.skip_btn = self._button("", self._corner, "vy-quiet")
        self.back_btn = self._button("", lambda: self.go(self.page - 1))
        self.next_btn = self._button("", self.next, "vy-main")
        foot.pack_start(self.skip_btn, False, False, 0)
        foot.pack_end(self.next_btn, False, False, 0)
        foot.pack_end(self.back_btn, False, False, 0)
        self.dots = Dots(self)
        foot.set_center_widget(self.dots)
        return foot

    def _words(self):
        self.skip_btn.set_label(self.t("wt_skip" if self.forced else "wt_close"))
        self.back_btn.set_label("←  " + self.t("wt_back"))
        self.next_btn.set_label(self.t("wt_next") + "  →")
        last = self.page == LAST
        if last:                # where Next was all along: a hand that keeps clicking goes on, never back
            self.next_btn.set_label(self.t("wt_set_sail"))
        # hidden by its look, not taken away: the row keeps its height and its places
        here = self.landed if last or self.stage.opening else True      # at the helm once the ship is there (_show_card)
        for b, on in ((self.back_btn, self.page > 0 and here), (self.next_btn, here), (self.skip_btn, here)):
            b.set_opacity(1 if on else 0)
            b.set_sensitive(on)
        if last:                # nothing left to skip: the version and the licence stand there
            self.skip_btn.set_label(f"v{APP_VERSION} · GPL 3.0")
        self.dots.set_opacity(0 if last or not here else 1)
        self.dots.set_sensitive(not last and here)
        self.dots.queue_draw()

    def _show_helm_buttons(self):
        """They come in with the card, and take a click only once they are seen: one meant for Next doesn't end the voyage."""
        buttons = (self.back_btn, self.next_btn, self.skip_btn)
        began = time.monotonic()

        def step(*_):
            if self.page != LAST:
                return False
            p = min(1.0, (time.monotonic() - began) / 0.45) if self.moves else 1.0
            for b in buttons:
                b.set_opacity(p)
                b.set_sensitive(p >= 1)
            return p < 1
        if step():
            self.next_btn.add_tick_callback(step)

    # --- the way along ---

    def go(self, i):
        if self.stage.opening:
            self.stage.skip_open()
            return
        if not 0 <= i < len(STOPS) or i == self.page or self.finished:
            return
        a, self.page = self.page, i
        self.landed, self.stirred = False, time.monotonic()
        self._drop_card()
        self._words()
        self.dlg.set_focus(None)
        self.stage.sail(a, i, self._show_card)
        self.stage.make_ready(i, only=True)
        self.make_pictures(i, only=True)

    def next(self):
        if self.page < LAST:
            self.go(self.page + 1)
        elif not self.finished and self.landed and self.next_btn.get_sensitive():
            self.finished = True
            self._words_off()
            self._pull_up()
            self.stage.leave(self._leave)

    def _pull_up(self):
        card = self.card
        if self.card_tick:
            card.remove_tick_callback(self.card_tick)
            self.card_tick = 0
        if not self.moves:
            self._drop_card()
            return
        began = time.monotonic()

        def step(*_):
            p = min(1.0, (time.monotonic() - began) / 0.45)
            for board, x, y in card.boards:
                card.move(board, x, y - int(p * p * self.h * 0.9))
            if p < 1:
                return True
            self.card_tick = 0
            return False
        self.card_tick = card.add_tick_callback(step)

    def _words_off(self):
        for b in (self.back_btn, self.next_btn, self.skip_btn):
            b.set_opacity(0)
            b.set_sensitive(False)

    def _leave(self):
        """The sun melts into the library."""
        began, box = time.monotonic(), self.dlg.get_content_area()

        def step(*_):
            p = min(1.0, (time.monotonic() - began) / 0.35)
            box.set_opacity(1 - p)
            if p < 1:
                return True
            self.dlg.response(Gtk.ResponseType.OK)
            return False
        box.add_tick_callback(step) if self.moves else self.dlg.response(Gtk.ResponseType.OK)

    def _corner(self):
        """Skip - and at the helm the licence."""
        if self.page < LAST:
            self._close()
        elif self.landed:
            webbrowser.open(LICENSE_URL)

    def _close(self):
        self.finished = True
        self.dlg.response(Gtk.ResponseType.CANCEL)

    def _on_key(self, _w, ev):
        k = ev.keyval
        if self.stage.opening:
            self.stage.skip_open()
            return True
        focus = self.dlg.get_focus()
        if k in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space) and isinstance(focus, Gtk.Button):
            return False
        if k in (Gdk.KEY_Right, Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space, Gdk.KEY_Page_Down):
            self.next()
        elif k in (Gdk.KEY_Left, Gdk.KEY_BackSpace, Gdk.KEY_Page_Up):
            self.go(self.page - 1)
        elif k == Gdk.KEY_Escape:
            if not self.forced:
                self._close()
        else:
            return False
        return True

    def _nav(self, action):
        """The controller: A / right / RB on, left / LB back, B closes (when free); at the end up and down reach the boards."""
        if self.stage.opening:
            self.stage.skip_open()
            return
        self._stir()
        if self.page == LAST and self.landed:
            at = next((n for n, sign in enumerate(self.signs) if sign.is_focus()), None)
            if action in ("up", "down"):
                places = [None, *range(len(self.signs))]
                to = places[(places.index(at) + (1 if action == "down" else -1)) % len(places)]
                self.dlg.set_focus(None if to is None else self.signs[to])
                return
            if at is not None and action == "activate":
                self.signs[at].clicked()
                return
        if action in ("activate", "right", "next_tab"):
            self.next()
        elif action in ("left", "prev_tab"):
            self.go(self.page - 1)
        elif action == "back":
            self.go(self.page - 1) if self.forced else self._close()

    def run(self):
        self.dlg.get_content_area().show_all()
        self.stage.goal = 0
        self._fit()
        if self.moves:
            self.landed = False
            self.stage.open()
            self._words()
            self.stage.make_ready(0)
        else:
            self._show_card()
            self.stage.make_ready(0)
            self.make_pictures(0)
        self.app._enter_dimmed_dialog()
        try:
            sailed = self.dlg.run() == Gtk.ResponseType.OK
        finally:
            self.app._exit_dimmed_dialog()
            self.let_go()
        if sailed and self.no_launcher:
            GLib.idle_add(lambda: self.app.show_shipwright() and False)
        return self.finished

    def let_go(self):
        """Everything it holds goes: some 100 MB of pictures on a large screen."""
        self.stage.let_go()
        self.stage.stills, self.stage.wheel, self.pictures = {}, None, {}
        self.stage.pic = self.stage.old = self.stage.logo = self.stage.wisps = None
        Gtk.StyleContext.remove_provider_for_screen(Gdk.Screen.get_default(), self.provider)
        self.dlg.destroy()


def show(app, forced: bool = False):
    """The tour as a modal window over the main one; returns once closed.
    forced: the first start's (Set sail! or Skip marks it seen)."""
    return Tour(app, forced).run()
