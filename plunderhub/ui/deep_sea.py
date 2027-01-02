# -*- coding: utf-8 -*-
# PlunderHub - a unified game launcher for Linux
# Copyright (C) 2026 Ikraja
# SPDX-License-Identifier: GPL-3.0-or-later
"""The water the bubbles rise in, behind the main window's cards: light
falling in from above, the dark below, and a wreck on the bottom one can
only just make out. A still picture, made once for a size and a theme -
under a bubble it is only copied."""

import math
import random
from pathlib import Path

import cairo

from plunderhub.gi_setup import GLib

try:
    WRECK = cairo.ImageSurface.create_from_png(str(Path(__file__).resolve().parent.parent / "assets" / "wreck.png"))
except (OSError, cairo.Error):
    WRECK = None        # the water without her


def _mix(a, b, t):
    return tuple(x + (y - x) * t for x, y in zip(a, b))


def _bell(t):
    return 0.5 + 0.5 * math.cos(math.pi * max(-1.0, min(1.0, t)))


class DeepSea:
    """The whole column beside the sidebar is one picture - the top bar shows
    its top (App.draw_sea), so there's no line under the bar."""

    # what is soft anyway is painted this much smaller, in floats, and brought
    # up in one go with dithering: painted in 8 bits its few dark shades
    # showed as steps and blocks (user 12-29)
    SMALL = 4

    def __init__(self, again=None):
        """again: called when a picture for a new size is ready to be drawn."""
        self.bg, self.accent, self.dark = (0.02, 0.09, 0.09), (0.13, 0.83, 0.67), True
        self._picture = self._for = None
        self._again, self._wanted, self._wait = again, None, None

    def set_theme(self, bg, accent, dark):
        if (bg, accent, dark) != (self.bg, self.accent, self.dark):
            self.bg, self.accent, self.dark = bg, accent, dark
            self._picture = self._for = None

    def draw(self, cr, window, w, h, x=0, y=0):
        """The part of the w x h picture that begins at x, y."""
        key = (w, h, window.get_scale_factor() if window is not None else 1)
        if self._picture is None or (key != self._for and self._again is None):
            self._picture, self._for = self._make(*key), key
        elif key != self._for and key != self._wanted:
            # the window is being resized: the one there is, stretched, till it stops
            self._wanted = key
            if self._wait is not None:
                GLib.source_remove(self._wait)
            self._wait = GLib.timeout_add(140, self._settled)
        cr.save()
        cr.translate(-x, -y)
        if key != self._for:
            cr.scale(w / self._for[0], h / self._for[1])
        cr.set_source_surface(self._picture, 0, 0)
        cr.paint()
        cr.restore()

    def let_go(self):
        """The window went to the tray: made again when it's back."""
        self._picture = self._for = None

    def _settled(self):
        self._wait = None
        key, self._wanted = self._wanted, None
        self._picture, self._for = self._make(*key), key
        self._again()
        return False

    def _make(self, w, h, scale):
        s = cairo.ImageSurface(cairo.FORMAT_RGB24, w * scale, h * scale)
        s.set_device_scale(scale, scale)
        cr = cairo.Context(s)
        bg, light = self.bg, self.accent
        # a light theme keeps its page light: there the water is only a breath of colour
        k = 1.0 if self.dark else 0.55
        deep = _mix(bg, (0, 0, 0), 0.38) if self.dark else _mix(bg, light, 0.10)
        haze = _mix(bg, light, 0.155) if self.dark else _mix(bg, light, 0.16)
        unit = min(h, w * 0.7)

        small = cairo.ImageSurface(getattr(cairo, "FORMAT_RGBA128F", cairo.FORMAT_ARGB32),
                                   w // self.SMALL + 2, h // self.SMALL + 2)
        c = cairo.Context(small)
        c.scale(1 / self.SMALL, 1 / self.SMALL)
        self._water(c, w, h, k, deep)
        # behind the wreck the water is a little lighter, or it wouldn't be seen
        g = cairo.RadialGradient(w * 0.74, h, 0, w * 0.74, h, unit * 0.80)
        for i in range(9):
            g.add_color_stop_rgba(i / 8, *haze, 0.95 * _bell(i / 8))
        c.set_source(g)
        c.paint()
        far = _mix(haze, deep, 0.45)
        self._floor(c, w, h, unit * 0.105, 0.6, far, _mix(far, deep, 0.75))
        # out of the sidebar's side of the frame: no line where the water and its floor begin
        g, shown = cairo.LinearGradient(0, 0, 80, 0), cairo.LinearGradient(0, 0, 80, 0)
        for i in range(7):
            g.add_color_stop_rgba(i / 6, *bg, _bell(i / 6))
            shown.add_color_stop_rgba(i / 6, 0, 0, 0, 1 - _bell(i / 6))
        c.set_source(g)
        c.paint()
        small.flush()

        p = cairo.SurfacePattern(small)
        p.set_filter(cairo.FILTER_BILINEAR)
        p.set_extend(cairo.EXTEND_PAD)          # else a dark line along the edges
        dithers = hasattr(p, "set_dither")
        if dithers:
            p.set_dither(cairo.DITHER_BEST)
        cr.save()
        cr.scale(self.SMALL, self.SMALL)
        cr.set_source(p)
        cr.paint()
        cr.restore()

        wide = unit * 0.66
        cr.save()
        self._wreck(cr, w * 0.74, h + wide * 0.10, wide, _mix(haze, deep, 0.66) if self.dark else _mix(bg, light, 0.21))
        cr.restore()
        near = _mix(haze, deep, 0.80)
        cr.push_group()
        self._floor(cr, w, h, unit * 0.055, 2.4, near, _mix(near, deep, 0.7))
        cr.pop_group_to_source()
        cr.mask(shown)
        if not dithers:         # cairo before 1.18
            self._grain(cr)
        s.flush()
        return s

    def _water(self, c, w, h, k, deep):
        bg, light = self.bg, self.accent
        top, mid, low = _mix(bg, light, 0.115 * k), _mix(bg, light, 0.035 * k), _mix(bg, deep, 0.75)
        end = _mix(deep, light, 0.055 * k)
        g = cairo.LinearGradient(0, 0, 0, h)
        for i in range(25):         # eased from one to the next: no crease at the stops
            t = i / 24
            for (at, one), (to, two) in (((0, top), (0.42, mid)), ((0.42, mid), (0.76, low)), ((0.76, low), (1, end))):
                if at <= t <= to:
                    g.add_color_stop_rgb(t, *_mix(two, one, _bell((t - at) / (to - at))))
                    break
        c.set_source(g)
        c.paint()
        # light from the surface: beams with no edge, each fading as it goes down
        rnd, ray = random.Random(5), _mix(light, (1, 1, 1), 0.45)
        for i in range(7):
            x = w * (0.02 + 0.155 * i + rnd.uniform(-0.03, 0.03))
            half, lean = w * rnd.uniform(0.03, 0.12), 0.20 + 0.035 * i + rnd.uniform(-0.03, 0.03)
            reach, a = h * rnd.uniform(0.70, 1.0), rnd.uniform(0.035, 0.085) * k
            n = 1 / (1 + lean * lean)       # across a beam that leans by `lean` px a px down
            beam = cairo.LinearGradient(x - half * n, half * lean * n, x + half * n, -half * lean * n)
            for j in range(17):
                t = j / 8 - 1
                beam.add_color_stop_rgba(j / 16, *ray, a * _bell(t) ** 1.4)
            fall = cairo.LinearGradient(0, 0, 0, reach)
            for j in range(13):
                fall.add_color_stop_rgba(j / 12, 0, 0, 0, _bell(j / 12))
            c.set_source(beam)
            c.mask(fall)

    @staticmethod
    def _floor(cr, w, h, high, phase, crest, foot):
        """A dune: lighter along its crest, lost in the dark below."""
        g = cairo.LinearGradient(0, h - high, 0, h)
        g.add_color_stop_rgb(0, *crest)
        g.add_color_stop_rgb(1, *foot)
        cr.set_source(g)
        cr.move_to(-20, h + 20)
        for x in range(-20, w + 24, 6):
            u = x / max(500, w) * 6.28
            cr.line_to(x, h - high * (0.62 + 0.26 * math.sin(u * 1.3 + phase) + 0.12 * math.sin(u * 3.1 + phase * 2)))
        cr.line_to(w + 24, h + 20)
        cr.close_path()
        cr.fill()

    def _wreck(self, cr, x, bottom, wide, colour):
        """An old sailing ship broken on the bottom, her stern deep in the
        sand: the outline of a real model (Poly Haven's "Dutch Ship
        Medium", CC0; PlunderHubDemos/wreck-render), in one colour."""
        if WRECK is None:
            return
        k = wide / WRECK.get_width()
        cr.translate(x - wide / 2, bottom - WRECK.get_height() * k)
        cr.scale(k, k)
        outline = cairo.SurfacePattern(WRECK)
        outline.set_filter(cairo.FILTER_GOOD)       # made much smaller: every rope still there
        cr.set_source_rgb(*colour)
        cr.mask(outline)

    @staticmethod
    def _grain(cr):
        """So few shades over so large a room show as stripes: a grain too fine to see breaks them up."""
        n, rnd = 128, random.Random(3)
        m = cairo.ImageSurface(cairo.FORMAT_A8, n, n)
        data, stride = m.get_data(), m.get_stride()
        for y in range(n):
            data[y * stride:y * stride + n] = bytes(rnd.choice((0, 0, 1, 2, 3)) for _ in range(n))
        m.mark_dirty()
        p = cairo.SurfacePattern(m)
        p.set_extend(cairo.EXTEND_REPEAT)
        cr.set_source_rgb(1, 1, 1)
        cr.mask(p)
