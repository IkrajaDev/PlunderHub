# -*- coding: utf-8 -*-
# PlunderHub - a unified game launcher for Linux
# Copyright (C) 2026 Ikraja
# SPDX-License-Identifier: GPL-3.0-or-later
"""The night and the sea round Shipwright's ship. Pictures of it, made by the
same camera as the ship's (assets/shipwright/sea, seaturn), so moon, stars and
waves go round with her and her lamps lie on the water. They are light and
dark only: the colour is the theme's."""

import colorsys
import math

import cairo

# the camera of the renders (PlunderHubDemos/ship-render: scene.py, turntable.py, sea.py)
AWAY, LOOK, WATER_Z, MID_Y = 118.0, 14.6, 2.05, -1.2
FOCAL = 100 / 36 * 1.02         # in widths of the picture
HEIGHTS = {-144: 0, -114: -1, -75: -6, -51: -7, -21: -9, 12: -5, 66: 3, 105: 7}
WIDE, DOWN = 3.2, 0.223         # the sea's width, and how far its middle is under the ship picture's: in the ship's widths


def shade(accent, s, v):
    """The theme's own colour, as dark as asked: the night and the sea are made of it."""
    h, own, _v = colorsys.rgb_to_hsv(*accent)
    return colorsys.hsv_to_rgb(h + (0.03 if own else 0), min(1, s * min(1, own * 1.25)), v)


def _height(a):
    """The camera's height at a bearing, as in turntable.py."""
    k = sorted(HEIGHTS)
    a = (a + 180) % 360 - 180
    i = max((n for n, x in enumerate(k) if x <= a), default=len(k) - 1)
    a0, a1 = k[i], k[(i + 1) % len(k)]
    t = ((a - a0) % 360) / ((a1 - a0) % 360)
    t = t * t * (3 - 2 * t)
    return HEIGHTS[a0] * (1 - t) + HEIGHTS[a1] * t


class Eye:
    """Where a point of the water is on screen, for one view of the ship."""

    def __init__(self, bearing, k, left, sea):
        r, self.h = math.radians(bearing), _height(bearing)
        self.cos, self.sin, self.k = math.cos(r), math.sin(r), k
        self.long = math.hypot(AWAY, self.h)
        self.left, self.top = left + 0.5 * k, 0.0
        self.top = sea - self.at(0, 0)[1]
        self.horizon = self.top - FOCAL * self.h / AWAY * k

    def at(self, x, y):
        """(across, down, pixels to a unit) or None behind the camera."""
        y -= MID_Y
        lx, ly, lz = x * self.cos + y * self.sin - AWAY, y * self.cos - x * self.sin, WATER_Z - LOOK - self.h
        deep = -(AWAY * lx + self.h * lz) / self.long
        if deep < 12:
            return None
        unit = FOCAL * self.k / deep
        return self.left + unit * ly, self.top - unit * (AWAY * lz - self.h * lx) / self.long, unit


def _tables(accent):
    """For every light of the picture its blue, green and red in the theme's colour."""
    out = [bytearray(256) for _ in range(3)]
    for i in range(256):
        v = (i / 255) ** 1.35           # darker than it was made: the labels and the ship stand out on it
        # deep colour in the dark, nearly white in the moon
        for table, c in zip(out, reversed(shade(accent, 0.90 * (1 - v ** 1.5) + 0.05, min(1.0, v * 1.04 + 0.008)))):
            table[i] = min(255, round(255 * c))
    return [bytes(t) for t in out]


_known = {}


def coloured(picture, accent):
    """A picture of the sea in the theme's colour (no alpha: it's copied, not blended)."""
    tables = _known.get(accent)
    if tables is None:
        tables = _tables(accent)
        _known.clear()
        _known[accent] = tables
    w, h = picture.get_width(), picture.get_height()
    data, pixels = picture.get_data(), bytearray(b"\xff") * (w * h * 4)
    # a strip at a time: each of these steps holds Python's lock, and the window waits for it
    strip = w * 4 * 90
    for at in range(0, len(pixels), strip):
        grey = bytes(data[at + 1:at + strip:4])
        for i, table in enumerate(tables):
            pixels[at + i:at + strip:4] = grey.translate(table)
    return cairo.ImageSurface.create_for_data(pixels, cairo.FORMAT_RGB24, w, h, w * 4)


class Sea:
    """What the ship lies in: painted over the whole room, then the water's rows swayed a little."""

    def __init__(self):
        self._back = self._half = self._back_for = None

    @staticmethod
    def lay(cr, picture, k, left, top, a=1.0):
        """The picture where the camera saw it: k, left, top - the ship picture's width and corner."""
        fit = WIDE * k / picture.get_width()
        cr.save()
        cr.translate(left + k / 2 - WIDE * k / 2, top + (0.51 + DOWN) * k - picture.get_height() * fit / 2)
        cr.scale(fit, fit)
        cr.set_source_surface(picture, 0, 0)
        cr.get_source().set_filter(cairo.FILTER_BILINEAR)
        cr.get_source().set_extend(cairo.EXTEND_PAD)
        cr.paint_with_alpha(a) if a < 1 else cr.paint()
        cr.restore()

    def bake(self, picture, w, h, scale, k, left, top):
        """The sea at rest, laid once in the window's size and then only copied (made on ShipScene's thread)."""
        back = cairo.ImageSurface(cairo.FORMAT_RGB24, w * scale, h * scale)
        back.set_device_scale(scale, scale)
        self.lay(cairo.Context(back), picture, k, left, top)
        # the same, half seen through: made once, so its rows are copied as quickly
        half = cairo.ImageSurface(cairo.FORMAT_ARGB32, w * scale, h * scale)
        half.set_device_scale(scale, scale)
        thin = cairo.Context(half)
        thin.set_source_surface(back, 0, 0)
        thin.paint_with_alpha(0.5)
        return (id(picture), w, h, scale, k, left, top), back, half

    def take(self, baked):
        self._back_for, self._back, self._half = baked

    def still(self, cr, picture, w, h, scale, k, left, top):
        if self._back_for != (id(picture), w, h, scale, k, left, top):
            self.take(self.bake(picture, w, h, scale, k, left, top))
        cr.set_source_surface(self._back, 0, 0)
        cr.paint()

    def swell(self, cr, w, h, far, t):
        """The water under the horizon (far), row by row out of its place: twice, the second half as strong and in a
        beat of its own, so no row is seen to move as one."""
        if self._back is None:
            return
        far = max(0, int(far) + 3)
        _x, first, _x2, last = cr.clip_extents()
        for picture, pace, own in ((self._back, 1.0, 0.0), (self._half, -0.8, 2.1)):
            y = far
            while y < min(h, last):
                deep = min(1.0, (y - far) / 260)
                tall = 2 + round(4 * deep)
                if y + tall > first:
                    wave = (y - far) / (5 + 26 * deep) - t * pace * 1.1 + own
                    # nothing at the horizon itself, so there is no line where it begins
                    grow = min(1.0, (y - far) / 14)
                    cr.set_source_surface(picture, grow * (0.5 + 2.6 * deep) * math.sin(wave * 0.7 + own),
                                          grow * (0.3 + 1.9 * deep) * math.sin(wave))
                    cr.get_source().set_extend(cairo.EXTEND_PAD)
                    cr.rectangle(0, y, w, tall)
                    cr.fill()
                y += tall
