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
"""DLSS: whether this computer's card runs it, and which one a game ships.

The card: an NVIDIA RTX on NVIDIA's own driver (nouveau / NVK has no DLSS),
told by its PCI id.

The game: nvngx_dlss.dll in its folder, version 2 or newer - DLSS 1 doesn't
work on Linux. Proton switches DLSS itself on by default; it's picked in the
game's own settings. PROTON_DLSS_UPGRADE (Proton-GE, Proton-CachyOS) fetches
the newest DLSS and uses it instead of the game's."""

import glob
import mmap
import os
import struct
import threading
import time
from typing import Callable, Dict, Optional, Tuple

from plunderhub.constants import CACHE_DIR
from plunderhub.core import fsr4
from plunderhub.core.persistence import load_json, save_json
from plunderhub.logging_setup import logger

UPGRADE_KEY = "PROTON_DLSS_UPGRADE"
_LIBRARY = "nvngx_dlss.dll"
# in the RTX cards' id ranges, but not RTX: GTX 1660 SUPER and 1650 (TU106), mining cards, MX570
_NOT_RTX = frozenset({0x1e09, 0x1f09, 0x1f0a, 0x1f0b, 0x25a6, 0x25a7, 0x25aa})
_SCAN_SECONDS = 5.0
_KEEP = 600.0               # how long a folder's answer counts: an update may bring another DLSS
KEEP_IN_LIBRARY = 7 * 24 * 3600.0
_FOUND_FILE = CACHE_DIR / "dlss_games.json"     # folder -> [version or "", when looked at]

_lock = threading.Lock()
_card: Optional[Tuple[bool]] = None
_games: Optional[Dict[str, Tuple[str, float]]] = None


def find_card(driver: str = "/sys/bus/pci/drivers/nvidia") -> bool:
    """Whether NVIDIA's driver runs an RTX card here."""
    for device in glob.glob(os.path.join(driver, "*:*")):
        try:
            with open(os.path.join(device, "device"), encoding="ascii") as f:
                pci_id = int(f.read().strip(), 16)
        except (OSError, ValueError):
            continue
        if (0x1e00 <= pci_id <= 0x1f7f or pci_id >= 0x2200) and pci_id not in _NOT_RTX:
            return True
    return False


def card() -> bool:
    """find_card(), looked up once."""
    global _card
    if _card is None:
        _card = (find_card(),)
    return _card[0]


def file_version(path: str) -> Tuple[int, ...]:
    """A Windows file's version, () without one."""
    try:
        with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
            # VS_FIXEDFILEINFO: its signature and structure version, near the file's end
            at = data.rfind(b"\xbd\x04\xef\xfe\x00\x00\x01\x00")
            if at < 0 or at + 16 > len(data):
                return ()
            high, low = struct.unpack_from("<II", data, at + 8)
    except (OSError, ValueError):
        return ()
    return high >> 16, high & 0xffff, low >> 16, low & 0xffff


def _scan(folder: str) -> str:
    """The newest DLSS in the folder ("310.9.1"), "" without one that works."""
    until, best = time.monotonic() + _SCAN_SECONDS, ()
    for root, _dirs, files in os.walk(folder):
        for name in files:
            if name.lower() == _LIBRARY:
                best = max(best, file_version(os.path.join(root, name)))
        if time.monotonic() > until:
            logger.info(f"DLSS: {folder} is too big to look through in {_SCAN_SECONDS:.0f} s")
            break
    if not best or best[0] < 2:
        return ""
    return ".".join(map(str, best[:3] if best[3] == 0 else best))


def _found() -> Dict[str, Tuple[str, float]]:
    """What's remembered of the games' folders (call with _lock held)."""
    global _games
    if _games is None:
        data = load_json(_FOUND_FILE) if _FOUND_FILE.exists() else None
        _games = {folder: (v[0], float(v[1])) for folder, v in data.items()
                  if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str)
                  and isinstance(v[1], (int, float))} if isinstance(data, dict) else {}
    return _games


def game_version(game, keep: float = _KEEP) -> str:
    """The version of the DLSS the game ships, "" without one. Reads the disk
    unless the answer is newer than keep seconds."""
    folder = fsr4._folder(game)
    if not os.path.isdir(folder) or folder in ("/", os.path.realpath(os.path.expanduser("~"))):
        return ""
    with _lock:
        known = _found().get(folder)
    if known is not None and 0 <= time.time() - known[1] <= keep:
        return known[0]
    version = _scan(folder)
    with _lock:
        games = _found()
        games[folder] = (version, time.time())
        for gone in [f for f in games if not os.path.isdir(f)]:
            del games[gone]
        try:
            save_json({f: list(v) for f, v in games.items()}, _FOUND_FILE)
        except OSError as e:
            logger.debug(f"DLSS: couldn't remember the games' folders: {e}")
    return version


def usable(game) -> bool:
    """Whether DLSS can work in this game on this computer."""
    return card() and bool(game_version(game))


def proton_has_it(backend, game, proton: Optional[str]) -> Optional[bool]:
    """Whether the game's Proton can fetch the newest DLSS: Proton-GE and
    Proton-CachyOS do. None when there's no telling."""
    return fsr4.proton_has_it(backend, game, proton, UPGRADE_KEY, ("ge-proton", "proton-ge", "proton-cachyos"))


def when_usable(games, then: Callable[[], object]) -> None:
    """Calls then, on a thread of its own, if DLSS can work in any of the games."""
    if not card():
        return
    games = list(games)

    def look():
        if any([game_version(g) for g in games]):
            then()
    threading.Thread(target=look, daemon=True, name="plunderhub-dlss").start()
