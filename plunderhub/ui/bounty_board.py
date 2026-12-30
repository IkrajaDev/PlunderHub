# PlunderHub - a GTK3 game launcher for Linux
# Copyright (C) 2026 IkrajaDev
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

"""The Bounty Board page: the PC games free to keep right now
(core/bounty.py), a card each - its picture, the store, how long it stays
free, what it usually costs. A click opens its store page in the browser.

Its sidebar row sits under the Treasure Map (under the Harbors when those
show); Settings can take it away ("bounty_enabled"). Shown over the
library like the Treasure Map: one of them at a time."""

import datetime
import math
import re
import threading
import time
from typing import Dict, List, Optional, Tuple

import cairo
import gi

gi.require_version("PangoCairo", "1.0")
from gi.repository import PangoCairo  # noqa: E402

from plunderhub.core import anticheat, bounty, protondb
from plunderhub.core.treasure import open_uri
from plunderhub.gi_setup import Gdk, GdkPixbuf, GLib, Gtk, Pango
from plunderhub.icons import get_icon_pixbuf
from plunderhub.logging_setup import logger
from plunderhub.perf_guard import allow_hover_relayout
from plunderhub.ui.card_marks import draw_shield
from plunderhub.ui.wrap_row import WrapRow

SETTING = "bounty_enabled"
# 12-17: a wanted poster (user's pick of four designs) - 300 wide, the
# store's picture whole; the description moved to the poster window a click opens
CARD_W = 300
CHECK_EVERY_S = 5 * 60       # looks whether the cache got old (or an offer ended) while the app runs
STORE_COLOURS = {"epic": (0.16, 0.16, 0.18), "steam": (0.10, 0.27, 0.45), "gog": (0.45, 0.20, 0.62),
                 "humble": (0.80, 0.24, 0.20)}
INK = (0.17, 0.09, 0.03)
RED = (0.62, 0.09, 0.06)
PAPER = (0.98, 0.93, 0.80)
SERIF = "Serif"
POSTER_W, POSTER_H = 1000, 600       # the poster window at most, logical px (x the text size)


def enabled(app) -> bool:
    return bool(app.settings.get(SETTING, True))


def _rounded(cr, x, y, w, h, r):
    r = max(0.0, min(r, w / 2, h / 2))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


# --- drawing the poster -------------------------------------------------------------------

def _layout(widget, s: str, scale: float, weight=None, italic=False, spacing=None, markup=False,
            width=None, align="center", lines=None):
    layout = widget.create_pango_layout("")
    ctx = widget.get_style_context()
    desc = ctx.get_font(ctx.get_state()).copy()
    desc.set_size(int(desc.get_size() * scale))
    desc.set_family(SERIF)
    if weight:
        desc.set_weight(weight)
    if italic:
        desc.set_style(Pango.Style.ITALIC)
    layout.set_font_description(desc)
    if spacing:
        attrs = Pango.AttrList()
        attrs.insert(Pango.attr_letter_spacing_new(int(spacing * Pango.SCALE)))
        layout.set_attributes(attrs)
    if markup:
        layout.set_markup(s, -1)
    else:
        layout.set_text(s, -1)
    if width is not None:
        layout.set_width(int(width * Pango.SCALE))
        layout.set_wrap(Pango.WrapMode.WORD_CHAR)
        layout.set_alignment(Pango.Alignment.CENTER if align == "center" else Pango.Alignment.LEFT)
        if lines:
            layout.set_height(-lines)
            layout.set_ellipsize(Pango.EllipsizeMode.END)
    return layout


def _fit(widget, s: str, scale: float, max_w: float, **kw) -> float:
    """The scale at which one line of s fits max_w (never above the asked one):
    a bigger text size or a long translation shrinks the line, never cuts it."""
    while scale > 0.5 and _layout(widget, s, scale, **kw).get_pixel_size()[0] > max_w:
        scale *= 0.95
    return scale


def _title_scale(widget, s: str, scale: float, width: float, max_lines: int = 4, low: float = 0.95) -> float:
    """A game's name as big as it can be within max_lines - shrunk to low,
    only then cut with "...": a long name stays whole."""
    while scale > low:
        layout = _layout(widget, s, scale, Pango.Weight.HEAVY, width=width)
        if layout.get_line_count() <= max_lines - (1 if scale > 1.4 else 0):
            break
        scale *= 0.93
    return max(scale, low)


def _show(cr, widget, layout, x, y, rgba, centre=False) -> Tuple[int, int]:
    """Draws a layout at x, y (x its middle with centre); returns its size."""
    tw, th = layout.get_pixel_size()
    cr.set_source_rgba(*rgba)
    cr.move_to(x - tw / 2 if centre else x, y)
    PangoCairo.show_layout(cr, layout)
    return tw, th


def _art_ratio(pixbuf) -> float:
    """height / width of the store's picture: shown whole, never cut."""
    return pixbuf.get_height() / max(1, pixbuf.get_width()) if pixbuf is not None else 215 / 460


def _parchment(cr, w, h, radius):
    _rounded(cr, 1, 1, w - 2, h - 2, radius)
    g = cairo.RadialGradient(w / 2, h / 2, 30, w / 2, h / 2, max(w, h) * 0.72)
    g.add_color_stop_rgb(0, 0.97, 0.92, 0.78)
    g.add_color_stop_rgb(0.72, 0.91, 0.82, 0.62)
    g.add_color_stop_rgb(1, 0.68, 0.50, 0.29)
    cr.set_source(g)
    cr.fill_preserve()
    cr.set_source_rgba(*INK, 0.55)
    cr.set_line_width(1.2)
    cr.stroke()


def _nails(cr, w, h, inset, r):
    for nx, ny in ((inset, inset), (w - inset, inset), (inset, h - inset), (w - inset, h - inset)):
        cr.arc(nx, ny, r, 0, 2 * math.pi)
        cr.set_source_rgb(0.30, 0.30, 0.32)
        cr.fill()
        cr.arc(nx - 1, ny - 1, r * 0.35, 0, 2 * math.pi)
        cr.set_source_rgba(1, 1, 1, 0.5)
        cr.fill()


def _framed_art(cr, widget, offer, pixbuf, x, y, w, h, stamp_scale, free_text, have_text=""):
    """The picture whole in a dark frame, warmed to the paper; the red FREE
    stamp on its corner, "Already aboard" on the other when the player has it."""
    cr.rectangle(x - 3, y - 3, w + 6, h + 6)
    cr.set_source_rgb(*INK)
    cr.fill()
    scale = widget.get_scale_factor()
    if pixbuf is not None:
        sized = pixbuf.scale_simple(max(1, int(w * scale)), max(1, int(h * scale)), GdkPixbuf.InterpType.BILINEAR)
        cr.save()
        cr.translate(x, y)
        cr.scale(1 / scale, 1 / scale)
        Gdk.cairo_set_source_pixbuf(cr, sized, 0, 0)
        cr.paint()
        cr.restore()
    else:
        colour = STORE_COLOURS.get(offer.store, (0.2, 0.2, 0.25))
        gradient = cairo.LinearGradient(x, y, x + w, y + h)
        gradient.add_color_stop_rgb(0, *colour)
        gradient.add_color_stop_rgb(1, *(c * 0.45 for c in colour))
        cr.rectangle(x, y, w, h)
        cr.set_source(gradient)
        cr.fill()
    cr.rectangle(x, y, w, h)
    cr.set_source_rgba(0.55, 0.35, 0.10, 0.14)
    cr.fill()
    stamp = _layout(widget, free_text, stamp_scale, Pango.Weight.HEAVY)
    sw, sh = stamp.get_pixel_size()
    cr.save()
    cr.translate(x + w - sw / 2 - 20, y + h - sh / 2 - 8)
    cr.rotate(-0.22)
    _rounded(cr, -sw / 2 - 12, -sh / 2 - 5, sw + 24, sh + 10, 5)
    cr.set_source_rgba(0.80, 0.10, 0.08, 0.20)
    cr.fill_preserve()
    cr.set_source_rgba(0.80, 0.10, 0.08, 0.95)
    cr.set_line_width(2.6)
    cr.stroke()
    _show(cr, widget, stamp, 0, -sh / 2, (0.80, 0.10, 0.08, 0.98), centre=True)
    cr.restore()
    if have_text:
        pill = _layout(widget, "✓ " + have_text, 0.8, Pango.Weight.BOLD)
        pw, ph = pill.get_pixel_size()
        _rounded(cr, x + 8, y + 8, pw + 16, ph + 6, (ph + 6) / 2)
        cr.set_source_rgba(0.37, 0.81, 0.54, 0.95)
        cr.fill()
        _show(cr, widget, pill, x + 16, y + 11, (0.05, 0.12, 0.08, 1))


class PosterCard(Gtk.Button):
    """One offer as a wanted poster: the picture whole, the game, what it
    usually costs and the deadline on a red ribbon. A click opens the
    poster window (the whole description, Claim). Drawn by hand; the
    paper is cached per size, hovering only lightens it."""

    def __init__(self, board: "BountyBoard", offer: bounty.Offer, have: bool):
        super().__init__()
        self.board, self.offer, self.have = board, offer, have
        self.get_style_context().add_class("bb-card")
        self.set_relief(Gtk.ReliefStyle.NONE)
        self.set_halign(Gtk.Align.START)
        self.set_valign(Gtk.Align.START)
        for side in ("top", "bottom", "start", "end"):
            getattr(self, f"set_margin_{side}")(4)       # room for the keyboard's ring
        self.set_tooltip_text(board.app._("bb_read_tip"))
        self.pixbuf: Optional[GdkPixbuf.Pixbuf] = None
        self._surface = None
        self._surface_for = None
        self.height = 470
        # "art": the board's tick redraws it (the time left counts down)
        self.art = Gtk.DrawingArea()
        self.art.set_size_request(CARD_W, self.height)
        self.art.connect("draw", self._draw)
        self.add(self.art)
        self.connect("clicked", lambda *_a: PosterWindow(board.app, offer, self.pixbuf, have))
        self.connect("state-flags-changed", self._on_state)
        self._hover = False

    def _on_state(self, *_a):
        hover = bool(self.get_state_flags() & Gtk.StateFlags.PRELIGHT)
        if hover != self._hover:
            self._hover = hover
            self.art.queue_draw()

    def set_art(self, path):
        try:
            self.pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(path))
        except Exception as e:
            logger.debug(f"Bounty Board picture {path}: {e}")
            self.pixbuf = None
        self._surface = None
        self.art.queue_draw()

    def _paint(self, widget, cr, W):
        """The whole poster; returns the height it needs."""
        _ = self.board.app._
        H = widget.get_allocated_height()
        _parchment(cr, W, H, 5)
        _nails(cr, W, H, 12, 3.6)
        pad = 20
        aw = W - 2 * pad
        y = 18
        tag = _("bb_poster_tagline").upper()
        _tw, th = _show(cr, widget, _layout(widget, tag, _fit(widget, tag, 0.78, aw, weight=Pango.Weight.BOLD,
                                                              spacing=2.5), Pango.Weight.BOLD, spacing=2.5),
                        W / 2, y, (*INK, 1), centre=True)
        y += th
        head = _("bb_poster_heading").upper()
        _tw, th = _show(cr, widget, _layout(widget, head, _fit(widget, head, 2.15, aw, weight=Pango.Weight.HEAVY,
                                                               spacing=3), Pango.Weight.HEAVY, spacing=3),
                        W / 2, y, (*INK, 1), centre=True)
        y += th + 6
        ah = aw * _art_ratio(self.pixbuf)
        _framed_art(cr, widget, self.offer, self.pixbuf, pad, y, aw, ah, 1.3, _("bb_free"),
                    _("bb_aboard") if self.have else "")
        y += ah + 12
        title = self.offer.title.upper()
        ts = _title_scale(widget, title, 1.6, aw)
        _tw, th = _show(cr, widget, _layout(widget, title, ts, Pango.Weight.HEAVY, width=aw, lines=4,
                                            spacing=1.5 if ts >= 1.6 else None), pad, y, (*INK, 1))
        y += th + 1
        if self.offer.genres:
            genres = " · ".join(self.offer.genres[:3])
            _tw, th = _show(cr, widget, _layout(widget, genres, _fit(widget, genres, 1.0, aw, weight=600,
                                                                     italic=True), 600, italic=True),
                            W / 2, y, (*INK, 0.92), centre=True)
            y += th
        y += 10
        reward = _reward_markup(self.board.app, self.offer)
        _tw, th = _show(cr, widget, _layout(widget, reward, _fit(widget, reward, 1.05, aw, weight=600, markup=True),
                                            600, markup=True), W / 2, y, (*INK, 1), centre=True)
        y += th + 10
        y += _deadline_band(cr, widget, self.board.app, W / 2, y, aw - 10, self.offer) + 12
        cr.move_to(pad + 10, y)
        cr.line_to(W - pad - 10, y)
        cr.set_source_rgba(*INK, 0.6)
        cr.set_line_width(1)
        cr.stroke()
        foot = f"{bounty.STORE_NAMES.get(self.offer.store, self.offer.store)}  ·  {_('bb_read')}"
        _tw, th = _show(cr, widget, _layout(widget, foot, _fit(widget, foot, 0.95, aw, weight=Pango.Weight.BOLD),
                                            Pango.Weight.BOLD), W / 2, y + 7, (*INK, 1), centre=True)
        return int(y + 7 + th + 22)

    def _draw(self, widget, cr) -> bool:
        W, H = widget.get_allocated_width(), widget.get_allocated_height()
        scale = widget.get_scale_factor()
        # the deadline's text changes by the hour at most: the poster is redrawn when it does
        key = (W, H, scale, self.board.app._text_factor(), _left_text(self.board.app, self.offer))
        if self._surface is None or self._surface_for != key:
            surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, W * scale, H * scale)
            surface.set_device_scale(scale, scale)
            need = self._paint(widget, cairo.Context(surface), W)
            self._surface, self._surface_for = surface, key
            if need != self.height:
                self.height = need
                self.art.set_size_request(CARD_W, need)
        cr.set_source_surface(self._surface, 0, 0)
        cr.paint()
        if self._hover:
            _rounded(cr, 1, 1, W - 2, H - 2, 5)
            cr.set_source_rgba(1, 1, 1, 0.10)
            cr.fill()
        return False


def _reward_markup(app, offer) -> str:
    free = GLib.markup_escape_text(app._("bb_free"))
    if offer.price:
        return f"{GLib.markup_escape_text(app._('bb_reward').upper())} <s>{GLib.markup_escape_text(offer.price)}</s> → <b>{free}</b>"
    return f"<b>{free}</b>"


def _left_text(app, offer) -> str:
    left = max(0.0, (offer.ends or 0) - time.time())
    if offer.ends is None:
        return ""
    if left <= 0:
        return app._("bb_ended")
    days, hours = int(left // 86400), int(left % 86400 // 3600)
    if days:
        return app._("bb_left_days").format(d=days, h=hours)
    if hours:
        return app._("bb_left_hours").format(n=hours)
    return app._("bb_left_soon")


def _deadline_band(cr, widget, app, cx, y, max_w, offer, scale=1.0) -> float:
    """The deadline on a dark red ribbon, paper-coloured text; returns its height."""
    if offer.ends is None:
        return 0
    when = datetime.datetime.fromtimestamp(offer.ends)
    day = app._format_day_label(when.strftime("%Y-%m-%d")) + when.strftime(" · %H:%M")
    top = app._("bb_until").format(when=day).upper()
    low = _left_text(app, offer)
    l1 = _layout(widget, top, _fit(widget, top, 0.86 * scale, max_w - 28, weight=Pango.Weight.BOLD, spacing=1),
                 Pango.Weight.BOLD, spacing=1)
    l2 = _layout(widget, low, _fit(widget, low, 1.0 * scale, max_w - 28, weight=Pango.Weight.BOLD, italic=True),
                 Pango.Weight.BOLD, italic=True)
    (tw1, th1), (tw2, th2) = l1.get_pixel_size(), l2.get_pixel_size()
    bw = min(max_w, max(tw1, tw2) + 28)
    bh = th1 + th2 + 12
    x, n = cx - bw / 2, 9
    cr.move_to(x - n, y)
    cr.line_to(x + bw + n, y)
    cr.line_to(x + bw, y + bh / 2)
    cr.line_to(x + bw + n, y + bh)
    cr.line_to(x - n, y + bh)
    cr.line_to(x, y + bh / 2)
    cr.close_path()
    cr.set_source_rgb(*RED)
    cr.fill()
    _show(cr, widget, l1, cx, y + 5, (*PAPER, 1), centre=True)
    _show(cr, widget, l2, cx, y + 6 + th1, (*PAPER, 1), centre=True)
    return bh


def draw_medal(cr, cx: float, cy: float, r: float, tier: str) -> None:
    """ProtonDB's tier as a coin with a star struck on it, as on the Treasure Map's cards."""
    colour = {"platinum": "#b4c7dc", "gold": "#cfb53b", "silver": "#a6a6a6", "bronze": "#cd7f32",
              "borked": "#d13a30", "native": "#3ec95a"}.get(tier, "#9aa7b0")
    rgb = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    shade = cairo.LinearGradient(cx, cy - r, cx, cy + r)
    shade.add_color_stop_rgb(0, *[min(1, v * 1.15 + 0.05) for v in rgb])
    shade.add_color_stop_rgb(1, *[v * 0.68 for v in rgb])
    cr.new_path()
    cr.arc(cx, cy, r, 0, 2 * math.pi)
    cr.set_source(shade)
    cr.fill_preserve()
    cr.set_source_rgba(*INK, 0.75)
    cr.set_line_width(1.4)
    cr.stroke()
    for i in range(10):
        a = -math.pi / 2 + i * math.pi / 5
        reach = r * (0.55 if i % 2 == 0 else 0.24)
        cr.line_to(cx + reach * math.cos(a), cy + reach * math.sin(a))
    cr.close_path()
    cr.set_source_rgba(*INK, 0.85)
    cr.fill()


class PosterWindow:
    """A click on a poster: the same poster in landscape - the picture and
    the deadline on the left, the game's whole description on the right
    (it scrolls), Close and "Claim it on <store>" under it. As big as the
    screen it opens on allows (logical px - scaled screens too); a low one
    scrolls the title along with the text."""

    def __init__(self, app, offer: bounty.Offer, pixbuf, have: bool = False):
        from plunderhub.gi_setup import screen_room
        self.app, self.offer, self.pixbuf, self.have = app, offer, pixbuf, have
        _ = app._
        self._surface = None
        self._surface_for = None
        parent = app._dialog_transient_parent() if hasattr(app, "_dialog_transient_parent") else app
        room = screen_room(parent) or (1280, 720)
        f = max(1.0, app._text_factor())
        self.W = int(min(POSTER_W * f, room[0] - 40))
        self.H = int(min(POSTER_H * f, room[1] - 40))
        compact = self.W < 820
        dlg = Gtk.Dialog(transient_for=parent, modal=True)
        dlg.set_title(offer.title)
        dlg.set_decorated(False)
        dlg.set_resizable(False)
        screen = dlg.get_screen()
        self.round = screen.is_composited() and screen.get_rgba_visual() is not None
        if self.round:
            dlg.set_visual(screen.get_rgba_visual())
        dlg.set_app_paintable(True)
        dlg.get_style_context().add_class("bb-poster")
        dlg.set_size_request(self.W, self.H)
        dlg.connect("draw", self._draw_paper)
        dlg.connect("response", lambda *_a: dlg.destroy())
        action_area = dlg.get_action_area()
        if action_area is not None:
            action_area.set_no_show_all(True)
            action_area.hide()
        self.dialog = dlg

        pad = 34 if not compact else 24
        outer = Gtk.Box(spacing=pad)
        outer.set_border_width(pad)
        self.left_w = int(min(self.W * (0.44 if not compact else 0.40), 460 * f))
        self.left = Gtk.DrawingArea()
        self.left.set_size_request(self.left_w, -1)
        self.left.connect("draw", self._draw_left)
        outer.pack_start(self.left, False, False, 0)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        low = self.H < 520
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        title = Gtk.Label(label=offer.title.upper(), xalign=0)
        title.set_line_wrap(True)
        # a wrapping label asks for its whole text on one line: capped, the window keeps its size
        title.set_max_width_chars(16)
        title.get_style_context().add_class("bb-poster-title")
        if len(offer.title) > 28 or low:
            title.get_style_context().add_class("bb-poster-title-long")
        words.pack_start(title, False, False, 0)
        if offer.genres:
            genres = Gtk.Label(label="  ·  ".join(offer.genres[:4]), xalign=0)
            genres.set_line_wrap(True)
            genres.set_max_width_chars(16)
            genres.get_style_context().add_class("bb-poster-genres")
            words.pack_start(genres, False, False, 0)
        rule = Gtk.DrawingArea()
        rule.set_size_request(-1, 14)
        rule.connect("draw", self._draw_rule)
        words.pack_start(rule, False, False, 0)
        desc = Gtk.Label(label=offer.description or "", xalign=0, yalign=0)
        desc.set_line_wrap(True)
        desc.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        desc.set_selectable(True)
        desc.set_can_focus(False)
        desc.set_max_width_chars(30)
        desc.get_style_context().add_class("bb-poster-desc")
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_overlay_scrolling(False)
        scroller.get_style_context().add_class("settings-scroll")
        if low:
            words.pack_start(desc, False, False, 0)
            words.set_margin_end(10)
            scroller.add(words)
            right.pack_start(scroller, True, True, 0)
        else:
            desc.set_margin_end(10)
            scroller.add(desc)
            right.pack_start(words, False, False, 0)
            right.pack_start(scroller, True, True, 0)
        # is it worth claiming: how it runs here, and its anti-cheat - looked up,
        # there only for a game something is known of
        self.verdicts = WrapRow(spacing=10)
        self.verdicts.set_no_show_all(True)
        self.verdicts.set_margin_top(8)
        right.pack_start(self.verdicts, False, False, 0)
        buttons = Gtk.Box(spacing=12)
        buttons.set_margin_top(14)
        store = bounty.STORE_NAMES.get(offer.store, offer.store)
        claim = Gtk.Button(label=_("bb_claim_on").format(store=store) + "  ↗")
        claim.get_style_context().add_class("bb-poster-claim")
        claim.connect("clicked", lambda *_a: (open_uri(offer.url), dlg.destroy()))
        close = Gtk.Button(label=_("close_btn"))
        close.get_style_context().add_class("bb-poster-close")
        close.connect("clicked", lambda *_a: dlg.destroy())
        buttons.pack_end(claim, False, False, 0)
        buttons.pack_end(close, False, False, 0)
        right.pack_start(buttons, False, False, 0)
        outer.pack_start(right, True, True, 0)
        dlg.get_content_area().set_border_width(0)
        dlg.get_content_area().pack_start(outer, True, True, 0)
        dlg.get_content_area().show_all()
        dlg.show()
        dlg.set_focus(None)
        threading.Thread(target=self._look_up, daemon=True).start()

    def _look_up(self):
        """Off the GTK thread: the ProtonDB rating and the anti-cheat - of the
        very game in a Steam offer, by the title in any other."""
        app, offer = self.app, self.offer
        m = re.search(r"steampowered\.com/app/(\d+)", offer.url or "") if offer.store == "steam" else None
        uid = f"steam:{m.group(1)}" if m else f"{offer.store}:{offer.id}"
        rating = found = None
        if app.settings.get("protondb_enabled", True):
            try:
                rating = protondb.rating(uid, offer.title)
            except Exception as e:
                logger.debug(f"Bounty Board: no ProtonDB rating for {offer.title!r}: {e}")
        if app.show_anticheat_badge:
            try:
                anticheat.update()
                found = anticheat.of(uid, offer.title)
            except Exception as e:
                logger.debug(f"Bounty Board: no anti-cheat entry for {offer.title!r}: {e}")
        if rating is not None or found is not None:
            GLib.idle_add(self._show_verdicts, rating, found)

    def _show_verdicts(self, rating, found) -> bool:
        if not self.dialog.get_mapped():
            return False            # closed meanwhile
        _ = self.app._
        if rating is not None:
            tier = {"pending": _("tm_pdb_pending"), "native": _("tm_native")}.get(rating.tier, rating.tier.capitalize())
            self._verdict("ProtonDB", tier, lambda cr: draw_medal(cr, 15, 17, 12, rating.tier),
                          lambda: open_uri(rating.url))
        if found is not None:
            from plunderhub.ui import anticheat_dialog
            self._verdict(_("ac_title"), _("ac_" + found.verdict), lambda cr: draw_shield(cr, 15, 17, 30, found.verdict),
                          lambda: anticheat_dialog.show(self.app, self.dialog, self.offer, found))
        self.verdicts.show()
        return False

    def _verdict(self, what: str, says: str, draw, action):
        mark = Gtk.DrawingArea()
        mark.set_size_request(30, 34)
        mark.set_valign(Gtk.Align.CENTER)
        mark.connect("draw", lambda _w, cr: draw(cr) or False)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        words.set_valign(Gtk.Align.CENTER)
        for text, css in ((says, "bb-verdict-says"), (what + "  ›", "bb-verdict-what")):
            label = Gtk.Label(label=text, xalign=0)
            label.get_style_context().add_class(css)
            words.pack_start(label, False, False, 0)
        line = Gtk.Box(spacing=10)
        line.pack_start(mark, False, False, 0)
        line.pack_start(words, False, False, 0)
        button = Gtk.Button()
        button.get_style_context().add_class("bb-verdict")
        button.set_focus_on_click(False)
        button.add(line)
        button.connect("clicked", lambda *_a: action())
        button.show_all()
        self.verdicts.pack_start(button, False, False, 0)

    def close(self):
        self.dialog.destroy()

    def _corner(self) -> float:
        if not self.round:
            return 0.0      # no compositor: square, no black corners
        return float(getattr(self.app, "dialog_corner_radius", None) or 8)

    def _draw_paper(self, widget, cr) -> bool:
        w, h = widget.get_allocated_width(), widget.get_allocated_height()
        scale = widget.get_scale_factor()
        if self._surface is None or self._surface_for != (w, h, scale):
            surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, w * scale, h * scale)
            surface.set_device_scale(scale, scale)
            c = cairo.Context(surface)
            _parchment(c, w, h, self._corner())
            _nails(c, w, h, 15, 4.6)
            self._surface, self._surface_for = surface, (w, h, scale)
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_surface(self._surface, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        return False

    def _draw_rule(self, widget, cr) -> bool:
        cr.move_to(0, 7)
        cr.line_to(widget.get_allocated_width(), 7)
        cr.set_source_rgba(*INK, 0.55)
        cr.set_line_width(1)
        cr.stroke()
        return False

    def _draw_left(self, widget, cr) -> bool:
        _ = self.app._
        W, H = widget.get_allocated_width(), widget.get_allocated_height()
        y = 0
        tag = _("bb_poster_tagline").upper()
        _tw, th = _show(cr, widget, _layout(widget, tag, _fit(widget, tag, 0.9, W, weight=Pango.Weight.BOLD,
                                                              spacing=3), Pango.Weight.BOLD, spacing=3),
                        W / 2, y, (*INK, 1), centre=True)
        y += th
        head = _("bb_poster_heading").upper()
        size = 2.9 if self.H >= 520 else 2.0
        _tw, th = _show(cr, widget, _layout(widget, head, _fit(widget, head, size, W, weight=Pango.Weight.HEAVY,
                                                               spacing=4), Pango.Weight.HEAVY, spacing=4),
                        W / 2, y, (*INK, 1), centre=True)
        y += th + 8
        reward = _reward_markup(self.app, self.offer)
        rl = _layout(widget, reward, _fit(widget, reward, 1.15, W, weight=600, markup=True), 600, markup=True)
        band = (_layout(widget, "X", 0.95, Pango.Weight.BOLD).get_pixel_size()[1]
                + _layout(widget, "X", 1.1, Pango.Weight.BOLD).get_pixel_size()[1] + 12)
        below = 14 + rl.get_pixel_size()[1] + 12 + band + 4
        ratio = _art_ratio(self.pixbuf)
        ah = max(40.0, min(W * ratio, H - y - below))
        aw = ah / ratio
        _framed_art(cr, widget, self.offer, self.pixbuf, (W - aw) / 2, y + 3, aw, ah, 1.9 * aw / 420,
                    _("bb_free"), _("bb_aboard") if self.have else "")
        y += ah + 3 + 14
        _tw, th = _show(cr, widget, rl, W / 2, y, (*INK, 1), centre=True)
        y += th + 12
        _deadline_band(cr, widget, self.app, W / 2, y, W - 20, self.offer, scale=1.1)
        return False


class BountyBoard(Gtk.Box):
    def __init__(self, app):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.app = app
        self._ = app._
        self.offers: List[bounty.Offer] = bounty.cached()
        self.store = "all"
        self.query = ""
        self.loading = False
        self.failed = False
        self.cards: Dict[str, PosterCard] = {}
        self.get_style_context().add_class("bb-page")

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_overlay_scrolling(False)
        scroller.get_style_context().add_class("settings-scroll")
        self.scroller = scroller
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        page.set_margin_start(16)
        page.set_margin_end(24)
        page.set_margin_top(4)
        page.set_margin_bottom(28)
        page.pack_start(self._head(), False, False, 0)
        self.flow = Gtk.FlowBox()
        self.flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.flow.set_homogeneous(True)
        self.flow.set_min_children_per_line(1)
        self.flow.set_max_children_per_line(8)
        self.flow.set_column_spacing(18)
        self.flow.set_row_spacing(18)
        self.flow.set_valign(Gtk.Align.START)
        # the cards keep their size: a single offer stretched across the
        # whole page made it huge
        self.flow.set_halign(Gtk.Align.START)
        self.flow.set_filter_func(self._shown)
        page.pack_start(self.flow, False, False, 0)
        self.empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.empty.get_style_context().add_class("bb-empty")
        self.empty.set_no_show_all(True)
        page.pack_start(self.empty, False, False, 0)
        scroller.add(page)
        self.pack_start(scroller, True, True, 0)
        self._fill()
        GLib.timeout_add_seconds(CHECK_EVERY_S, self._tick)

    # the top ----------------------------------------------------------------------------------

    def _head(self) -> Gtk.Widget:
        _ = self._
        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        row = Gtk.Box(spacing=12)
        title = Gtk.Label(label=_("bb_title"), xalign=0)
        title.get_style_context().add_class("home-section")
        row.pack_start(title, False, False, 0)
        row.pack_start(self.app._home_count_label("bounty"), False, False, 0)
        self.refresh_btn = Gtk.Button()
        self.refresh_btn.get_style_context().add_class("about-close")
        self.refresh_btn.add(self.app._icon_image_at_size("view-refresh-symbolic", 16))
        self.refresh_btn.set_tooltip_text(_("bb_refresh"))
        self.refresh_btn.set_valign(Gtk.Align.CENTER)
        self.refresh_btn.set_focus_on_click(False)
        self.refresh_btn.connect("clicked", lambda *_a: self.refresh(force=True))
        row.pack_end(self.refresh_btn, False, False, 0)
        self.when = Gtk.Label(xalign=1)
        self.when.get_style_context().add_class("tm-sub")
        self.when.set_valign(Gtk.Align.CENTER)
        row.pack_end(self.when, False, False, 0)
        head.pack_start(row, False, False, 0)
        sub = Gtk.Label(xalign=0)
        sub.set_line_wrap(True)
        sub.set_max_width_chars(90)
        sub.set_markup(_("bb_sub"))
        sub.get_style_context().add_class("tm-sub")
        sub.connect("activate-link", lambda _l, uri: open_uri(uri) or True)
        head.pack_start(sub, False, False, 0)
        # one row: every store, with how many are free there now (0 too - see _fill)
        chips = Gtk.Box(spacing=8)
        chips.set_margin_top(12)
        self.chips: Dict[str, Gtk.ToggleButton] = {}
        for key in ("all",) + bounty.STORES:
            chip = Gtk.ToggleButton()
            chip.get_style_context().add_class("sw-chip")
            chip.set_focus_on_click(False)
            allow_hover_relayout(chip, "its dimmed text lights up under the pointer")
            chip.add(Gtk.Label(label=_("sw_filter_all") if key == "all" else bounty.STORE_NAMES[key]))
            chip.connect("toggled", lambda b, k=key: b.get_active() and self._pick_store(k))
            chips.pack_start(chip, False, False, 0)
            chip.set_no_show_all(True)
            chip.get_child().show()
            chip.show()
            self.chips[key] = chip
        self.chips["all"].set_active(True)
        head.pack_start(chips, False, False, 0)
        return head

    def _pick_store(self, key: str):
        self.store = key
        for other, chip in self.chips.items():
            if other != key and chip.get_active():
                chip.set_active(False)
        if not hasattr(self, "flow"):
            return      # still being built
        self.flow.invalidate_filter()
        self._update_empty()

    def set_query(self, text: str):
        self.query = (text or "").strip().lower()
        self.flow.invalidate_filter()
        self._update_empty()

    def _shown(self, child) -> bool:
        card = child.get_child()
        offer = getattr(card, "offer", None)
        if offer is None:
            return True
        return (self.store == "all" or offer.store == self.store) and \
            (not self.query or self.query in offer.title.lower())

    # the offers -------------------------------------------------------------------------------

    def _owned_titles(self) -> List[str]:
        titles = [g.title for g in self.app.game_index.values()]
        view = getattr(self.app, "_tm_view", None)
        for state in (getattr(view, "states", None) or {}).values():
            titles += [getattr(g, "title", "") for g in getattr(state, "games", [])]
        return titles

    def _fill(self):
        for child in self.flow.get_children():
            child.destroy()
        self.cards = {}
        self.offers = [o for o in self.offers if o.running()]
        have = bounty.owned(self.offers, self._owned_titles())
        for offer in self.offers:
            card = PosterCard(self, offer, have.get(offer.id, False))
            self.flow.add(card)
            self.cards[offer.id] = card
        self.flow.show_all()
        for key, chip in self.chips.items():
            n = len(self.offers) if key == "all" else sum(1 for o in self.offers if o.store == key)
            label = chip.get_child()
            # all of them: the heading says how many
            label.set_text(self._("sw_filter_all") if key == "all" else f"{bounty.STORE_NAMES[key]}  {n}")
        self._update_when()
        self._update_empty()
        self._load_art()
        refresh = getattr(self.app, "_refresh_home_counts", None)
        if refresh is not None:
            refresh()

    def _update_when(self):
        at = bounty.fetched_at()
        if self.loading:
            self.when.set_text(self._("bb_checking"))
        elif at:
            mins = int((time.time() - at) // 60)
            self.when.set_text(self._("bb_checked").format(
                when=self._("bb_just_now") if mins < 1 else
                self._("wc_minutes").format(n=mins) if mins < 60 else f"{mins // 60} h"))
        else:
            self.when.set_text("")

    def _update_empty(self):
        for child in self.empty.get_children():
            child.destroy()
        visible = [o for o in self.offers if (self.store == "all" or o.store == self.store)
                   and (not self.query or self.query in o.title.lower())]
        if visible:
            self.empty.hide()
            return
        _ = self._
        pb = get_icon_pixbuf("anchor-symbolic", 46, self.app._home_accent_hex())
        if pb is not None:
            self.empty.pack_start(Gtk.Image.new_from_pixbuf(pb), False, False, 0)
        # a store with nothing free (picked on its 0 chip): a word from the crew
        store_empty = (self.store != "all" and not self.query and self.offers
                       and not any(o.store == self.store for o in self.offers))
        store = bounty.STORE_NAMES.get(self.store, "")
        head = Gtk.Label(label=_("bb_offline") if self.failed and not self.offers else
                         _("bb_store_empty").format(store=store) if store_empty else
                         _("bb_none_here") if self.offers else _("bb_none"))
        head.get_style_context().add_class("pf-record-title")
        self.empty.pack_start(head, False, False, 0)
        text = Gtk.Label(label=_("bb_store_empty_sub").format(store=store) if store_empty else _("bb_none_sub"))
        text.set_line_wrap(True)
        text.set_justify(Gtk.Justification.CENTER)
        text.set_max_width_chars(60)
        text.get_style_context().add_class("tm-sub")
        self.empty.pack_start(text, False, False, 0)
        self.empty.set_no_show_all(False)
        self.empty.show_all()

    def _load_art(self):
        offers = list(self.offers)

        def work():
            for offer in offers:
                path = bounty.art_path(offer)
                if path is not None:
                    GLib.idle_add(self._art_ready, offer.id, path)
            bounty.tidy_art(offers)
        threading.Thread(target=work, name="plunderhub-bounty-art", daemon=True).start()

    def _art_ready(self, offer_id: str, path) -> bool:
        card = self.cards.get(offer_id)
        if card is not None:
            card.set_art(path)
        return False

    def refresh(self, force: bool = False):
        if self.loading:
            return
        self.loading = True
        self._update_when()
        self.refresh_btn.set_sensitive(False)

        def work():
            try:
                found = bounty.refresh(force=force)
            except Exception as e:
                logger.warning(f"Bounty Board not refreshed: {e}")
                found = None
            GLib.idle_add(done, found)

        def done(found) -> bool:
            self.loading = False
            self.refresh_btn.set_sensitive(True)
            self.failed = found is None
            if found is not None:
                self.offers = found
            self._fill()
            return False
        threading.Thread(target=work, name="plunderhub-bounty", daemon=True).start()

    def _tick(self) -> bool:
        if not enabled(self.app):
            return True
        if bounty.stale():
            self.refresh()
        else:
            # an offer that ran out goes; the time left counts down
            if any(not o.running() for o in self.offers):
                self._fill()
            else:
                for card in self.cards.values():
                    card.art.queue_draw()
                self._update_when()
        return True

    def count(self) -> int:
        return sum(1 for o in self.offers if o.running())


# --- in the main window ---------------------------------------------------------------------------

def attach(app) -> Optional[BountyBoard]:
    """The page over the library (hidden until picked) and its sidebar row
    right under the Harbors' row (under the Treasure Map's when there are
    no Harbors)."""
    view = BountyBoard(app)
    view.set_no_show_all(True)
    app.main_overlay.add_overlay(view)
    app.main_overlay.reorder_overlay(view, 1)
    app._bb_view, app._bb_active = view, False
    icon = app._icon_image_at_size("wanted-poster-symbolic", 18)
    row = app._home_nav_row("bounty", icon, "bb_title")
    children = app.home_nav_main.get_children()
    after = app.home_nav_harbors if app.home_nav_harbors in children else getattr(app, "_tm_row", None)
    app.home_nav_main.insert(row, children.index(after) + 1 if after in children else -1)
    row.show_all()
    row.set_no_show_all(True)
    app._bb_row = row
    row.set_visible(enabled(app))
    import sys
    if enabled(app) and "--self-test" not in sys.argv:       # the self-test reads nothing from the net
        GLib.timeout_add_seconds(4, lambda: view.refresh() and False)
    return view


def shown(app) -> Optional[BountyBoard]:
    return getattr(app, "_bb_view", None) if getattr(app, "_bb_active", False) else None


def show_board(app, on: bool):
    view = getattr(app, "_bb_view", None)
    if view is None or on == app._bb_active:
        return
    app._bb_active = on
    app._sync_topbar_tools()
    app.scroller.set_visible(not on)
    if on:
        app._set_scroll_top_visible(False)
        view.set_query(app.search_entry.get_text())
        view.set_no_show_all(False)
        view.show_all()
        import sys
        if bounty.stale() and "--self-test" not in sys.argv:
            view.refresh()
    else:
        view.set_query("")
        if app.search_entry.get_text():
            app.search_entry.set_text("")
        view.hide()
        app._on_main_scroll_value_changed(app.scroller.get_vadjustment())
        app._on_search_changed()
    app._update_decorative_animation_pause_state()
    app._home_select_nav_row()


def set_enabled(app, on: bool):
    """Settings' switch: the row (and the page, if it's open) go or come back."""
    row = getattr(app, "_bb_row", None)
    if row is None:
        return
    if not on and shown(app) is not None:
        app._set_home_nav(app.home_nav)
    row.set_visible(on)
    if on:
        view = getattr(app, "_bb_view", None)
        if view is not None and not view.offers:
            view.refresh()
