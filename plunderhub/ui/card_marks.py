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
"""The row at the foot of the grid cards, on the home page's Continue playing
banner and in Console Mode: the game's ProtonDB rating, whether it can be played
with its anti-cheat (a shield), whether mods are on in it (a puzzle piece), and whether it can use FSR 4, DLSS and HDR here - and has them switched on. Worked out
off the GTK thread (core/protondb.py, core/anticheat.py, core/fsr4.py, core/hdr_games.py) and kept
here; draw_row() draws them.

Which games can is worked out when the library's games change; what's switched
on is read again - only for the games that can use it - when the library is
drawn, options are saved or the window gets the focus back (they may have been
changed in the launcher)."""

import math
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional

from plunderhub.core import anticheat, dlss, fsr4, hdr_detect, hdr_games, mod_count, protondb
from plunderhub.gi_setup import Gdk, GdkPixbuf, GLib
from plunderhub.logging_setup import logger

import cairo  # noqa: E402
from gi.repository import PangoCairo  # noqa: E402  (gi_setup first)

ASSETS = Path(__file__).resolve().parents[1] / "assets"

# the App's fields with the kinds, in the order they're shown
KINDS = ("rating_marks", "anticheat_marks", "mod_marks", "fsr4_marks", "dlss_marks", "hdr_marks")


class Mark(NamedTuple):
    on: bool                # switched on in its launch options
    proton: bool            # its Proton can do it (or there's no telling)
    version: str = ""       # DLSS: the game's own


class CardMarks:
    """One kind of mark."""
    text = ""
    setting = ""                # the App field that shows it

    def __init__(self, app):
        self.app = app
        self.marks: Dict[str, Mark] = {}
        self._games: List = []              # the ones that can use it
        self._library: Optional[frozenset] = None
        self._busy = False
        self._again = False
        self.known = False          # read once already

    @property
    def wanted(self) -> bool:
        return getattr(self.app, self.setting)

    def possible(self) -> bool:
        """Whether this computer can use it at all (GTK thread)."""
        return True

    def usable(self, games: List) -> List:
        """The ones of games that can use it (worker thread)."""
        raise NotImplementedError

    def mark(self, backend, game, opts) -> Mark:
        raise NotImplementedError

    def get(self, uid: str) -> Optional[Mark]:
        return self.marks.get(uid) if self.wanted else None

    def refresh(self, library: bool = False):
        """library: work out which games can use it again too."""
        if not self.wanted or not self.possible():
            return
        if library:
            self._library = None
        if self._busy:
            self._again = True
            return
        self._busy = True
        uids = frozenset(self.app.game_index)
        look = uids != self._library
        self._library = uids
        games = list(self.app.game_index.values()) if look else self._games
        # at the start the covers and the launchers come first
        GLib.timeout_add(1500 if look and not self.marks else 0, lambda: self._start(games, look))

    def _start(self, games, look) -> bool:
        def work():
            marks, usable = {}, games
            try:
                if look:
                    usable = self.usable([g for g in games if g.store_platform != "store-launcher"])
                for game in usable:
                    marks[game.uid] = self._read(game)
            except Exception as e:
                logger.warning(f"{self.text} marks: {e}")
            GLib.idle_add(self._done, marks, usable)
        threading.Thread(target=work, daemon=True, name="plunderhub-card-marks").start()
        return False

    def _read(self, game) -> Mark:
        from plunderhub.core.launch_options import backend_for
        try:
            backend = backend_for(game)
            return self.mark(backend, game, backend.load(game))
        except Exception as e:
            logger.debug(f"{self.text} marks: {game.title!r}'s launch options not read: {e}")
            return Mark(False, True)

    def _done(self, marks, usable) -> bool:
        from plunderhub.ui.home_mixin import GameCard
        self._busy = False
        first, self.known = not self.known, True
        self._games = usable
        changed = {u for u in marks.keys() | self.marks.keys() if marks.get(u) != self.marks.get(u)}
        self.marks = marks
        for card in list(GameCard.live):
            if card.game.uid in changed:
                card.deco.queue_draw()
        if changed or first:
            self.app.hero_marks_changed()
        if self._again:
            self._again = False
            self.refresh()
        return False


class Fsr4Marks(CardMarks):
    text = "FSR 4"
    setting = "show_fsr4_badge"

    def possible(self) -> bool:
        return fsr4.card() is not None

    def usable(self, games):
        return [g for g in games if fsr4.game_has_it(g, keep=fsr4.KEEP_IN_LIBRARY)]

    def mark(self, backend, game, opts) -> Mark:
        return Mark(opts.fsr4 or opts.env.get(fsr4.UPGRADE_KEY, "0") not in ("", "0"),
                    fsr4.proton_has_it(backend, game, opts.proton) is not False)


class DlssMarks(CardMarks):
    """DLSS works as it is; on: the newest one is used instead of the game's."""
    text = "DLSS"
    setting = "show_dlss_badge"

    def possible(self) -> bool:
        return dlss.card()

    def usable(self, games):
        return [g for g in games if dlss.game_version(g, keep=dlss.KEEP_IN_LIBRARY)]

    def mark(self, backend, game, opts) -> Mark:
        return Mark(opts.dlss or opts.env.get(dlss.UPGRADE_KEY, "0") not in ("", "0"),
                    dlss.proton_has_it(backend, game, opts.proton) is not False,
                    dlss.game_version(game, keep=dlss.KEEP_IN_LIBRARY))


class LookedUpMarks(CardMarks):
    """Marks looked up on the net, slowly: those of the games already known
    come at once, the others' as they're found."""
    PAUSE = 0.0             # between two games (seconds)

    def __init__(self, app):
        super().__init__(app)
        self._asking = False
        self._gave_up = 0.0

    def refresh(self, library: bool = False):
        # known games cost nothing to list
        super().refresh(library=True)

    def unknown(self, games: List) -> List:
        """The ones to ask for."""
        raise NotImplementedError

    def look_up(self, game) -> Optional[bool]:
        """Asks (worker thread): whether the answer is new, None without one."""
        raise NotImplementedError

    def _done(self, marks, usable) -> bool:
        super()._done(marks, usable)
        if not self._asking and "--self-test" not in sys.argv and time.monotonic() >= self._gave_up:
            ask = self.unknown([g for g in self.app.game_index.values() if g.store_platform != "store-launcher"])
            if ask:
                self._asking = True
                threading.Thread(target=self._ask, args=(ask,), daemon=True, name="plunderhub-card-lookup").start()
        return False

    def _ask(self, games):
        silent = 0
        for game in games:
            if not self.wanted or silent >= 3:
                break               # switched off, or no network: tried again later
            try:
                news = self.look_up(game)
            except Exception as e:
                logger.debug(f"{self.text} marks: {game.title!r} not looked up: {e}")
                news = None
            silent = silent + 1 if news is None else 0
            if news:
                GLib.idle_add(lambda: self.refresh() and False)
            time.sleep(self.PAUSE)

        def over():
            self._asking = False
            self._gave_up = time.monotonic() + 600 if silent else 0.0
            return False
        GLib.idle_add(over)


class HdrMarks(LookedUpMarks):
    text = "HDR"
    setting = "show_hdr_badge"

    def __init__(self, app):
        super().__init__(app)
        self._monitor = False

    def usable(self, games):
        # the monitor may have been plugged in or out
        self._monitor = hdr_detect.hdr_monitor(wait=True)
        return [g for g in games if hdr_games.has_it(g)] if self._monitor else []

    def mark(self, backend, game, opts) -> Mark:
        # gamescope's own HDR output counts as well
        return Mark(opts.hdr or opts.gamescope.enabled and opts.gamescope.hdr, True)

    def unknown(self, games):
        return [g for g in games if not hdr_games.fresh(g)] if self._monitor else []

    def look_up(self, game):
        before = hdr_games.has_it(game)
        has = hdr_games.look_up(game)       # spaced there
        return None if has is None else has != before


class RatingMarks(LookedUpMarks):
    """The games' ProtonDB ratings: marks holds protondb.Rating."""
    text = "ProtonDB"
    setting = "show_protondb_badge"
    PAUSE = 5.0             # Steam's store allows some 40 questions a minute

    def __init__(self, app):
        super().__init__(app)
        self._found: Dict = {}

    @property
    def wanted(self) -> bool:
        return self.app.show_protondb_badge and self.app.settings.get("protondb_enabled", True)

    def usable(self, games):
        self._found = protondb.known(games)
        # "pending": too few reports to say anything
        return [g for g in games if (self._found.get(g.uid) or (None,))[0] is not None
                and self._found[g.uid][0].tier != "pending"]

    def _read(self, game):
        return self._found[game.uid][0]

    def unknown(self, games):
        known = protondb.known(games)
        return [g for g in games if not known.get(g.uid, (None, False))[1]]

    def look_up(self, game):
        before = protondb.known([game]).get(game.uid, (None, False))[0]
        now = protondb.rating(game.uid, game.title)
        return now != before if protondb.known([game]).get(game.uid, (None, False))[1] else None


class AntiCheatMarks(CardMarks):
    """Whether the game can be played with its anti-cheat: marks holds
    anticheat.Entry. One list for every game, so nothing is asked per game."""
    text = "Anti-cheat"
    setting = "show_anticheat_badge"

    def __init__(self, app):
        super().__init__(app)
        self._found: Dict = {}

    def refresh(self, library: bool = False):
        super().refresh(library=True)       # the list may be newer; looking into it costs nothing

    def usable(self, games):
        if "--self-test" not in sys.argv:
            anticheat.update()
        self._found = {g.uid: entry for g in games if (entry := anticheat.of(g.uid, g.title)) is not None}
        return [g for g in games if g.uid in self._found]

    def _read(self, game):
        return self._found[game.uid]


class Mods(NamedTuple):
    n: int                  # how many are on


class ModMarks(LookedUpMarks):
    """The games with mods switched on: marks holds Mods."""
    text = "Mods"
    setting = "show_mods_badge"
    PAUSE = 1.0             # the disk has others to serve too

    def usable(self, games):
        self._on = {g.uid: n for g in games if (n := mod_count.on(g))}
        return [g for g in games if g.uid in self._on]

    def _read(self, game):
        return Mods(self._on[game.uid])

    def unknown(self, games):
        return [g for g in games if not mod_count.fresh(g)]

    def look_up(self, game):
        before = mod_count.on(game)
        mod_count.look(game)
        return mod_count.on(game) != before


# signs without words: on a card they stand at the end of the name's line
SIGNS = (anticheat.Entry, Mods)


def of_game(app, uid: str) -> List[tuple]:
    """The marks a game shows: [(kind, Mark or protondb.Rating)]."""
    kinds = (getattr(app, name, None) for name in KINDS)
    found = [(kind, kind.get(uid)) for kind in kinds if kind is not None]
    return [(kind, mark) for kind, mark in found if mark is not None]


def pending(app) -> bool:
    """Whether some kind hasn't been read yet (the app just started)."""
    kinds = (getattr(app, name, None) for name in KINDS)
    return any(kind is None or kind.wanted and not kind.known and kind.possible() for kind in kinds)


def words(app, kind, mark) -> str:
    """A mark's tooltip."""
    _ = app._
    if isinstance(mark, protondb.Rating):
        name = _("tm_native") if mark.tier == "native" else mark.tier.capitalize()
        more = _("pdb_with_proton").format(tier=mark.proton.capitalize()) if mark.proton else \
            _("pdb_reports_steam" if mark.by_title else "pdb_reports").format(n=mark.total)
        return f"ProtonDB: {name}\n{more}"
    if isinstance(mark, anticheat.Entry):
        return f"{_('ac_title')}: {', '.join(mark.systems)}\n{_('ac_long_' + mark.verdict)}"
    if isinstance(mark, Mods):
        return _("md_card_on").format(n=mark.n)
    text = f"{_('lo_dlss') if mark.version else kind.text}: {_('lo_value_on') if mark.on else _('lo_value_off')}"
    if mark.version:
        text = f"{_('dlss_own').format(version=mark.version)}\n{text}"
    return text if mark.proton else f"{text}\n{_('lo_fsr4_needs_proton')}"


def word_at(app, places, x: float, y: float) -> Optional[str]:
    """The words of the mark at a point; places: what Row.draw() returned."""
    for left, top, width, height, kind, mark in places:
        if left - 3 <= x <= left + width + 3 and top - 3 <= y <= top + height + 3:
            return words(app, kind, mark)
    return None


# --- drawing ------------------------------------------------------------------------------

_NATIVE = (0.55, 0.85, 0.45)


def tier_colour(tier: str) -> tuple:
    from plunderhub.ui.game_page import TIER_COLOURS
    from plunderhub.ui.home_mixin import _lighter
    if tier not in TIER_COLOURS:
        return _NATIVE
    rgb = TIER_COLOURS[tier].lstrip("#")
    return _lighter(tuple(int(rgb[i:i + 2], 16) / 255 for i in (0, 2, 4)), 0.2)


def draw_atom(cr, cx: float, cy: float, r: float, rgb) -> None:
    """The rating's sign, in the rating's colour: an atom of our own drawing
    (ProtonDB gives no licence for its logo)."""
    cr.set_source_rgb(*rgb)
    cr.set_line_width(max(1.1, r * 0.13))
    for i in range(3):
        cr.save()
        cr.translate(cx, cy)
        cr.rotate(math.pi / 2 + i * math.pi / 3)
        cr.scale(r, r * 0.4)
        cr.new_path()
        cr.arc(0, 0, 1, 0, 2 * math.pi)
        cr.restore()
        cr.stroke()
    cr.new_path()
    cr.arc(cx, cy, r * 0.2, 0, 2 * math.pi)
    cr.set_source_rgb(1, 1, 1)
    cr.fill()


VERDICT_COLOURS = {anticheat.WORKS: (0.36, 0.83, 0.47), anticheat.FAILS: (1.0, 0.36, 0.36),
                   anticheat.PLANNED: (0.96, 0.75, 0.30)}


def draw_shield(cr, cx: float, cy: float, h: float, verdict: str) -> None:
    """The anti-cheat's sign: a shield with a tick, a cross or a question mark's
    dots in it - not told by the colour alone."""
    w = h * 0.43
    top, bottom = cy - h * 0.5, cy + h * 0.5
    cr.save()
    cr.new_path()
    cr.move_to(cx, top)
    cr.curve_to(cx + w * 0.45, top + h * 0.13, cx + w * 0.8, top + h * 0.15, cx + w, top + h * 0.15)
    cr.curve_to(cx + w * 1.05, cy + h * 0.15, cx + w * 0.6, bottom - h * 0.12, cx, bottom)
    cr.curve_to(cx - w * 0.6, bottom - h * 0.12, cx - w * 1.05, cy + h * 0.15, cx - w, top + h * 0.15)
    cr.curve_to(cx - w * 0.8, top + h * 0.15, cx - w * 0.45, top + h * 0.13, cx, top)
    cr.close_path()
    cr.set_source_rgb(*VERDICT_COLOURS[verdict])
    cr.fill()
    cr.set_source_rgb(0.05, 0.07, 0.10)
    cr.set_line_width(max(1.2, h * 0.12))
    cr.set_line_cap(1)
    cr.set_line_join(1)
    r = h * 0.17
    if verdict == anticheat.WORKS:
        cr.move_to(cx - r * 1.15, cy)
        cr.line_to(cx - r * 0.25, cy + r * 0.9)
        cr.line_to(cx + r * 1.25, cy - r * 0.9)
        cr.stroke()
    elif verdict == anticheat.FAILS:
        cr.move_to(cx - r, cy - r)
        cr.line_to(cx + r, cy + r)
        cr.move_to(cx + r, cy - r)
        cr.line_to(cx - r, cy + r)
        cr.stroke()
    else:
        for i in (-1, 0, 1):
            cr.arc(cx + i * r * 1.2, cy, max(0.8, h * 0.065), 0, 2 * math.pi)
            cr.fill()
    cr.restore()


_piece: Dict[int, "cairo.ImageSurface"] = {}


def draw_piece(cr, cx: float, cy: float, h: float, rgb) -> None:
    """The mods' sign: a puzzle piece, filled, in the accent colour."""
    px = max(8, round(h * max(1.0, cr.get_target().get_device_scale()[0])))
    if px not in _piece:
        svg = (ASSETS / "icons/puzzle.svg").read_text(encoding="utf-8").replace('fill="none"', 'fill="#fff"')
        loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
        loader.set_size(px, px)
        loader.write(svg.replace("currentColor", "#fff").encode())
        loader.close()
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, px, px)
        on = cairo.Context(surface)
        Gdk.cairo_set_source_pixbuf(on, loader.get_pixbuf(), 0, 0)
        on.paint()
        _piece[px] = surface
    cr.save()
    cr.translate(cx - h / 2, cy - h / 2)
    cr.scale(h / px, h / px)
    cr.set_source_rgb(*rgb)
    cr.mask_surface(_piece[px], 0, 0)
    cr.restore()


def draw_sign(cr, cx: float, cy: float, h: float, mark, accent) -> None:
    """One of SIGNS."""
    from plunderhub.ui.home_mixin import _lighter
    if isinstance(mark, Mods):
        draw_piece(cr, cx, cy, h * 1.08, _lighter(accent, 0.25))
    else:
        draw_shield(cr, cx, cy, h, mark.verdict)


def _lamp(cr, cx: float, cy: float, r: float, on: bool, accent) -> None:
    """Lit: switched on. A ring: only supported - not told by the colour alone."""
    cr.new_path()
    cr.arc(cx, cy, r, 0, 2 * math.pi)
    if on:
        cr.set_source_rgb(*accent)
        cr.fill()
        cr.arc(cx, cy, r * 1.8, 0, 2 * math.pi)
        cr.set_source_rgba(*accent, 0.25)
        cr.fill()
    else:
        cr.set_source_rgba(1, 1, 1, 0.55)
        cr.set_line_width(max(1.0, r * 0.4))
        cr.stroke()


GAP = 0.55      # between two marks, in text heights


class Row:
    """The marks of one card laid out in a line. marks: [(kind, Mark or
    Rating)]; words: the rating's name too, not only its sign. column: (width,
    text x) of the launcher's logo and the game's name in the line above - the
    first sign goes right under the logo, its words under the name."""

    def __init__(self, cr, widget, marks, native: str, size_pt: Optional[float], words: bool, column=None):
        from plunderhub.ui.home_mixin import _pango_layout
        self.items = []             # (kind, mark, its words laid out, x, width, the sign's size, middle and the words' x)
        x = 0.0
        self.height = 0
        for kind, mark in marks:
            rated = isinstance(mark, protondb.Rating)
            shield = isinstance(mark, SIGNS)
            text = (native if mark.tier == "native" else mark.tier.capitalize()) if rated else kind.text
            layout = _pango_layout(cr, widget, text, 1000, size_pt, True)
            tw, th = layout.get_pixel_size()
            self.height = max(self.height, th)
            sign = th * (1.0 if rated else 0.82 if shield else 0.62)
            if column and not self.items:
                sign = min(sign, column[0])
            middle, text_x = (column[0] / 2, column[1]) if column and not self.items else (sign / 2, sign + th * 0.22)
            shown = not shield and (words or not rated)
            width = text_x + tw if shown else middle + sign / 2
            self.items.append((kind, mark, layout if shown else None, x, width, sign, middle, text_x))
            x += width + th * GAP
        self.width = x - self.height * GAP if self.items else 0.0

    def draw(self, cr, left: float, top: float, accent) -> List[tuple]:
        """Draws it; returns where each mark is: [(x, y, w, h, kind, mark)]."""
        from plunderhub.ui.home_mixin import _lighter
        places = []
        cy = top + self.height / 2
        for kind, mark, layout, x, width, sign, middle, text_x in self.items:
            x += left
            if isinstance(mark, protondb.Rating):
                colour = (*tier_colour(mark.tier), 1)
                draw_atom(cr, x + middle, cy, sign / 2, colour[:3])
            elif isinstance(mark, SIGNS):
                draw_sign(cr, x + middle, cy, sign * 1.12, mark, accent)
            else:
                colour = (*_lighter(accent, 0.4), 1) if mark.on else (1, 1, 1, 0.65)
                _lamp(cr, x + middle, cy, self.height * 0.18, mark.on, accent)
            if layout is not None:
                cr.set_source_rgba(*colour)
                cr.move_to(x + text_x, cy - layout.get_pixel_size()[1] / 2)
                PangoCairo.show_layout(cr, layout)
            places.append((x, top, width, self.height, kind, mark))
        return places


def fit_row(cr, widget, marks, native: str, size_pt: float, room: float, beside: float = 0.0,
            column=None):
    """(the row, whether what's `beside` px wide still fits next to it in room):
    with the rating's name if that fits, else only its sign, else smaller."""
    for words in (True, False):
        row = Row(cr, widget, marks, native, size_pt, words, column)
        if row.width + beside <= room:
            return row, True
    for words in (True, False):
        row = Row(cr, widget, marks, native, size_pt, words, column)
        if row.width <= room:
            return row, False
    while row.width > room and size_pt > 5:
        size_pt *= 0.9
        row = Row(cr, widget, marks, native, size_pt, False, column)
    return row, False
