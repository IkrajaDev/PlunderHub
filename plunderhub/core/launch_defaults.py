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

"""The recommended launch options, and asking about a newly added game.

Recommended: GameMode (where it's installed), an FPS limit at the
monitor's refresh rate, Esync and Fsync, Wayland on a Wayland session,
NVAPI with an NVIDIA card, the BattlEye and EasyAntiCheat runtimes where
the launcher has a switch for them (Steam uses them by itself) - only
switched on, nothing else changed; the ones gamescope does itself
(Wayland, FPS limit) left alone while it's on. The game's window mode
(-fullscreen) is the player's own call (user, 11-20): not part of it.

Launch options' Recommended button sets them; for a game that's new to
PlunderHub the person is asked, once (ui/launch_options_mixin.py). Nothing
is written without that answer. Games already there when this came - and
those of a launcher seen for the first time, which were set up in that
launcher before - aren't asked about."""

import copy
import os
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Set, Tuple

from plunderhub.core import fsr4, hdr_detect, hdr_games
from plunderhub.core.launch_options import (
    LaunchOptions, LaunchOptionsBackend, backend_for, missing_tools, window_mode_in,
)
from plunderhub.core.models import GameItem
from plunderhub.logging_setup import logger

# {"launchers": [...], "games": [...]}: what PlunderHub knew already
SETTINGS_KEY = "launch_defaults_known"
# Settings' switch: new games get the recommended options without a question
AUTO_KEY = "auto_recommended_new_games"


@dataclass
class Context:
    refresh: int        # the monitor's refresh rate in Hz, 0 when unknown
    wayland: bool       # a Wayland session


def context(refresh: int) -> Context:
    wayland = bool(os.environ.get("WAYLAND_DISPLAY")) or os.environ.get("XDG_SESSION_TYPE") == "wayland"
    return Context(refresh, wayland)


def tools_missing(game: GameItem) -> Dict[str, bool]:
    """The tools the game can't use (a Flatpak launcher needs their
    Flathub layers, not the system's)."""
    cmd = game.launch_cmd or []
    if cmd[:1] == ["flatpak"]:
        from plunderhub.core import flatpak_layers
        app_id = next((w for w in cmd[2:] if not w.startswith("-")), None) if cmd[1:2] == ["run"] else None
        return flatpak_layers.missing_for_app(app_id) if app_id else {}
    return missing_tools()


def recommended(opts: LaunchOptions, ctx: Context, backend: LaunchOptionsBackend, game: GameItem,
                missing: Dict[str, bool], games: Optional[List[GameItem]] = None) -> LaunchOptions:
    """opts with the recommended ones switched on. games: the ones an
    order is for (Fleet orders) - FSR 4 on if any of them can use it, each
    looked at again, with its Proton, when it's applied."""
    new = copy.deepcopy(opts)
    unsupported = backend.unsupported(game)
    gamescope = new.gamescope.enabled
    if not missing.get("gamemode"):
        new.gamemode = True     # gamemoderun missing would stop the game starting
    if ctx.refresh and not gamescope and not new.fps_limit and "fps_check" not in unsupported:  # a set cap stays
        new.fps_limit = str(ctx.refresh)
    new.esync = new.fsync = True
    if ctx.wayland and not gamescope and "wayland" not in unsupported:
        new.wayland = True
    # only where the game brings what it needs; a version asked for by hand stays
    if "fsr4" not in unsupported and not new.native and fsr4.UPGRADE_KEY not in new.env \
            and (any(fsr4.recommended(g) for g in games) if games else
                 fsr4.recommended(game) and fsr4.proton_has_it(backend, game, new.proton) is not False):
        new.fsr4 = True
    # only a game that has HDR, on a desktop that shows it now. Not inside gamescope it needs
    # Proton's Wayland driver; inside, gamescope's own HDR output goes on with it
    if not new.hdr and "hdr" not in unsupported and not new.native \
            and ("gs_hdr" not in unsupported if gamescope else new.wayland) \
            and any(hdr_games.has_it(g) for g in games or [game]) and hdr_detect.shows_hdr():
        new.hdr = True
        if gamescope:
            new.gamescope.hdr = True
    if backend.anticheat_mode == "toggles":
        for key in ("battleye", "eac"):
            if key not in unsupported:
                setattr(new, key, True)
    return new


# what changes() says of each switch: (field, i18n key of its name)
_SWITCHES = (("gamemode", "lo_gamemode"), ("esync", "lo_esync"), ("fsync", "lo_fsync"),
             ("wayland", "lo_wayland"), ("hdr", "lo_hdr"), ("fsr4", "lo_fsr4"),
             ("battleye", "lo_battleye"), ("eac", "lo_eac"))


def changes(before: LaunchOptions, after: LaunchOptions) -> List[Tuple[str, str, str]]:
    """What differs, for the confirmation: (i18n key of the option,
    before, after) - "on"/"off" for a switch (the window mode's too), the
    value otherwise ("" for none)."""
    found = []
    for key, name in _SWITCHES:
        if getattr(before, key) != getattr(after, key):
            found.append((name, "on" if getattr(before, key) else "off", "on" if getattr(after, key) else "off"))
    if before.gamescope.hdr != after.gamescope.hdr:
        found.append(("lo_gs_hdr", "on" if before.gamescope.hdr else "off", "on" if after.gamescope.hdr else "off"))
    if before.fps_limit != after.fps_limit:
        found.append(("lo_fps_limit", before.fps_limit, after.fps_limit))
    mode_before, mode_after = window_mode_in(before.args), window_mode_in(after.args)
    for mode in ("fullscreen", "borderless"):
        if (mode_before == mode) != (mode_after == mode):
            found.append((f"lo_win_{mode}", "on" if mode_before == mode else "off",
                          "on" if mode_after == mode else "off"))
    return found


def new_games(games: Iterable[GameItem], known: Optional[dict]) -> Tuple[dict, List[GameItem]]:
    """What's known now, and the games to ask about (worker thread). The
    first time (known None) every game there is known; a launcher's games
    the first time it's seen are known as they are too. A game no longer
    in its launcher is forgotten, so installing it again asks again (only
    for launchers this scan found games in: one switched off or gone for
    now keeps its games known)."""
    games = list(games)
    launchers: Set[str] = {g.launcher for g in games}
    if not isinstance(known, dict):
        return {"launchers": sorted(launchers), "games": sorted(g.uid for g in games)}, []
    known_launchers = set(known.get("launchers") or [])
    known_games = set(known.get("games") or [])
    uids = {g.uid for g in games}
    scanned = {uid.split(":", 1)[0] for uid in uids}
    known_games = {uid for uid in known_games if uid in uids or uid.split(":", 1)[0] not in scanned}
    ask: List[GameItem] = []
    for game in games:
        if game.uid in known_games:
            continue
        if game.launcher not in known_launchers:
            known_games.add(game.uid)       # set up in its launcher before PlunderHub saw it
            continue
        if game.store_platform == "store-launcher":
            known_games.add(game.uid)       # a store's own launcher (Faugus): no game options for it
            continue
        backend = backend_for(game)
        if backend is None:
            known_games.add(game.uid)
            continue
        ask.append(game)
    return {"launchers": sorted(known_launchers | launchers), "games": sorted(known_games)}, ask


def apply_answer(game: GameItem, ctx: Context, use_recommended: bool, proton: Optional[str]) -> bool:
    """What the person picked for a new game (worker thread); False while
    its launcher can't be written."""
    backend = backend_for(game)
    try:
        if backend is None:
            return True
        if backend.blocking_process_running():
            return False
        before = backend.load(game)
        after = copy.deepcopy(before)
        if proton:
            after.proton = proton       # first: some options depend on it
            after.native = False
        if use_recommended:
            if hdr_detect.shows_hdr():
                hdr_games.look_up(game)
            after = recommended(after, ctx, backend, game, tools_missing(game))
        if after != before:
            backend.save(game, after)
            logger.info(f"New game {game.title!r}: the options picked for it saved ({backend.where(game)})")
    except Exception as e:
        logger.warning(f"Couldn't save the options picked for {game.title!r}: {e}")
    return True
