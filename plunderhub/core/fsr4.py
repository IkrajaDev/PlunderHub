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
"""FSR 4: whether this computer's card runs it, and whether a game ships
what it needs.

The card: AMD's own list (gpuopen.com/amd-fsr-upscaling, 2026-12) - RX 9000,
RX 7000, RX 6000, Ryzen AI Max, Ryzen AI 9, Z2 Extreme and Z2 A - told by the
graphics core's version the kernel gives.

The game: Proton's PROTON_FSR4_UPGRADE only works through AMD's FSR 3.1 (or
newer) library for DirectX 12 that the game brings. One that has it can very
likely use FSR 4; one without it can't (bar a game that packs it away)."""

import glob
import os
import threading
import time
from typing import Callable, Dict, Optional, Tuple

from plunderhub.constants import CACHE_DIR
from plunderhub.core.persistence import load_json, save_json
from plunderhub.logging_setup import logger

UPGRADE_KEY = "PROTON_FSR4_UPGRADE"
# the Protons that know it, by name - for one that isn't installed
_KNOW_IT = ("ge-proton", "proton-ge", "proton-cachyos", "proton-em")

# the graphics core (GC) version of each chip AMD lists -> its generation
_CORES = {(12, 0, 0): "rdna4", (12, 0, 1): "rdna4",                                 # Navi 44, 48
          (11, 0, 0): "rdna3", (11, 0, 2): "rdna3", (11, 0, 3): "rdna3",            # Navi 31, 33, 32
          (11, 5, 0): "rdna3.5", (11, 5, 1): "rdna3.5",     # Ryzen AI 9 + Z2 Extreme, Ryzen AI Max
          (10, 3, 0): "rdna2", (10, 3, 2): "rdna2", (10, 3, 4): "rdna2", (10, 3, 5): "rdna2"}   # Navi 21-24
_VAN_GOGH = (10, 3, 1)      # the Z2 A's - and the Steam Deck's, which AMD doesn't list
# the RX cards' PCI ids, for a kernel that doesn't give the version
_PCI_IDS = ((0x73a0, 0x73ef, "rdna2"), (0x73f0, 0x73f0, "rdna3"), (0x73f1, 0x73ff, "rdna2"),
            (0x7420, 0x743f, "rdna2"), (0x7440, 0x749f, "rdna3"), (0x7550, 0x759f, "rdna4"))

# FSR 3.1's one library, and the two FSR 4's SDK splits it into
_LIBRARIES = frozenset({"amd_fidelityfx_dx12.dll", "amd_fidelityfx_loader_dx12.dll",
                        "amd_fidelityfx_upscaler_dx12.dll"})
_SCAN_SECONDS = 5.0         # a huge game on a slow disk: given up, as if it had none
# How long a game found without it counts as such - an update may bring it. The whole
# library isn't read through at every start (remembered in _FOUND_FILE).
_KEEP_MISS = 600.0
KEEP_IN_LIBRARY = 7 * 24 * 3600.0
_FOUND_FILE = CACHE_DIR / "fsr4_games.json"     # folder -> [has it, when looked at]
# Games better off without the switch, by Steam id -> the cards that's so on. Darktide offers
# its own FSR 4 on RDNA3 only without it (GE-Proton's own rule for it, proton #869)
_BETTER_WITHOUT = {"1361210": ("darktide", frozenset({"rdna3"}))}

_lock = threading.Lock()
_card: Optional[Tuple[Optional[str]]] = None
_games: Optional[Dict[str, Tuple[bool, float]]] = None


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def _generation(device: str, cpuinfo: str) -> Optional[str]:
    """The generation of the card at device (its sysfs folder) if FSR 4 runs on it."""
    if _read(os.path.join(device, "vendor")).lower() != "0x1002":
        return None
    core = os.path.join(device, "ip_discovery/die/0/GC/0")
    try:
        version = tuple(int(_read(os.path.join(core, part))) for part in ("major", "minor", "revision"))
    except ValueError:
        try:
            pci_id = int(_read(os.path.join(device, "device")), 16)
        except ValueError:
            return None
        return next((gen for low, high, gen in _PCI_IDS if low <= pci_id <= high), None)
    if version == _VAN_GOGH:
        return "rdna2" if "Ryzen Z2 A" in _read(cpuinfo) else None
    return _CORES.get(version)


def find_card(drm: str = "/sys/class/drm", cpuinfo: str = "/proc/cpuinfo") -> Optional[str]:
    """The generation of the newest card here that runs FSR 4, or None."""
    found = []
    for card in glob.glob(os.path.join(drm, "card[0-9]*")):
        if os.path.basename(card)[4:].isdigit():        # card1-DP-1 and the like are its connectors
            generation = _generation(os.path.join(card, "device"), cpuinfo)
            if generation:
                found.append(generation)
    return max(found, default=None)


def card() -> Optional[str]:
    """find_card(), looked up once."""
    global _card
    if _card is None:
        try:
            _card = (find_card(),)
        except Exception as e:
            logger.debug(f"FSR 4: couldn't look at the graphics cards: {e}")
            _card = (None,)
    return _card[0]


def _scan(folder: str) -> bool:
    until = time.monotonic() + _SCAN_SECONDS
    for _root, _dirs, files in os.walk(folder):
        if any(name.lower() in _LIBRARIES for name in files):
            return True
        if time.monotonic() > until:
            logger.info(f"FSR 4: {folder} is too big to look through in {_SCAN_SECONDS:.0f} s")
            return False
    return False


# folders a game's program sits in, inside the game's own
_PROGRAM_FOLDERS = frozenset({"binaries", "bin", "bin64", "win64", "win32", "wingdk", "x64", "x86_64", "x64_dx12",
                              "retail"})


def _top(folder: str) -> str:
    """The game's own folder, from the one its program is in. Unreal games:
    Game/Project/Binaries/Win64/x.exe, with the library often in Game/Engine."""
    while os.path.basename(folder).lower() in _PROGRAM_FOLDERS:
        folder = os.path.dirname(folder)
    above = os.path.dirname(folder)
    return above if os.path.isdir(os.path.join(above, "Engine")) else folder


def _bottles_program(game) -> Optional[str]:
    from plunderhub.core.launch_options import BottlesBackend, _load_yaml
    path, program_id = BottlesBackend()._locate(game)
    program = (_load_yaml(path).get("External_Programs") or {}).get(program_id) or {}
    exe = str(program.get("path") or "").replace("\\", "/")
    if exe[:3].lower() == "c:/":
        exe = str(path.parent / "drive_c" / exe[3:])
    return exe if exe.startswith("/") else None


def _folder(game) -> str:
    """Where the game is, "" when unknown. Lutris, Faugus and Bottles name
    the program, and at most a folder that isn't the game's (a Wine prefix
    with other games in it too)."""
    from plunderhub.core.running_detector import _faugus_executable, _lutris_executable
    find = {"Lutris": _lutris_executable, "Faugus": _faugus_executable,
            "Bottles": _bottles_program}.get(game.launcher)
    exe = None
    if find is not None:
        try:
            exe = find(game)
        except Exception as e:
            logger.debug(f"FSR 4: {game.title!r}'s program not found: {e}")
        if not exe and game.launcher == "Bottles":
            return ""       # only the whole bottle is known
    folder = os.path.dirname(exe) if exe else game.install_dir
    return _top(os.path.realpath(folder)) if folder else ""


def _found() -> Dict[str, Tuple[bool, float]]:
    """What's remembered of the games' folders (call with _lock held)."""
    global _games
    if _games is None:
        data = load_json(_FOUND_FILE) if _FOUND_FILE.exists() else None
        _games = {folder: (bool(v[0]), float(v[1])) for folder, v in data.items()
                  if isinstance(v, list) and len(v) == 2 and isinstance(v[1], (int, float))} \
            if isinstance(data, dict) else {}
    return _games


def game_has_it(game, keep: float = _KEEP_MISS) -> bool:
    """Whether the game's folder holds AMD's library. Reads the disk the
    first time - when_usable() does that beforehand. keep: how old a "no"
    may be (seconds)."""
    folder = _folder(game)
    if not os.path.isdir(folder) or folder in ("/", os.path.realpath(os.path.expanduser("~"))):
        return False
    with _lock:
        known = _found().get(folder)
    if known is not None and (known[0] or 0 <= time.time() - known[1] <= keep):
        return known[0]
    has = _scan(folder)
    with _lock:
        games = _found()
        games[folder] = (has, time.time())
        for gone in [f for f in games if not os.path.isdir(f)]:
            del games[gone]
        try:
            save_json({f: list(v) for f, v in games.items()}, _FOUND_FILE)
        except OSError as e:
            logger.debug(f"FSR 4: couldn't remember the games' folders: {e}")
    return has


def recommended(game) -> bool:
    """Whether the Recommended options switch FSR 4 on for this game."""
    generation = card()
    if generation is None:
        return False
    for appid, (name, cards) in _BETTER_WITHOUT.items():
        if generation in cards and (game.uid == f"steam:{appid}" or name in game.title.lower()):
            return False
    return game_has_it(game)


def usable(game) -> bool:
    """Whether FSR 4 can work in this game on this computer."""
    return card() is not None and game_has_it(game)


def _proton_script(proton: str) -> Optional[str]:
    """The start script of a Proton as a launcher names it: its path
    (Heroic), its folder's name, or the name Steam knows it by."""
    from plunderhub.core.launch_options import _proton_dirs, _steam_builtin_proton_id
    if "/" in proton:
        return proton if os.path.basename(proton) == "proton" and os.path.isfile(proton) else None
    for directory in _proton_dirs():
        try:
            entries = sorted(directory.iterdir())
        except OSError:
            continue
        for entry in entries:
            script = entry / "proton"
            if script.is_file() and (proton in (entry.name, _steam_builtin_proton_id(entry.name))
                                     or f'"{proton}"' in _read(str(entry / "compatibilitytool.vdf"))):
                return str(script)
    return None


def proton_has_it(backend, game, proton: Optional[str], key: str = UPGRADE_KEY,
                  names: Tuple[str, ...] = _KNOW_IT,
                  look: Optional[Callable[[str], bool]] = None) -> Optional[bool]:
    """Whether the Proton the game runs with knows key, PROTON_FSR4_UPGRADE:
    Proton-GE, Proton-CachyOS and Proton-EM do, Valve's own and plain Wine
    don't. proton: as in LaunchOptions, None = the launcher's default.
    look: asked of its start script instead of searching that for key.
    None when there's no telling."""
    try:
        if not proton and backend.launcher == "Steam":
            proton = backend.default_tool()
        elif not proton and backend.launcher == "Faugus":
            from plunderhub.core.scanner import _faugus_default_runner
            proton = _faugus_default_runner(backend._path()) or "UMU-Proton"
        if not proton:
            return None
        script = _proton_script(proton)
        if script:
            return look(script) if look is not None else key in _read(script)
    except Exception as e:
        logger.debug(f"{key}: {game.title!r}'s Proton not looked at: {e}")
        return None
    # not installed (yet - umu and Lutris fetch theirs), or no Proton at all
    name = proton.lower()
    return any(word in name for word in names)


def when_usable(games, then: Callable[[], object]) -> None:
    """Calls then, on a thread of its own, if FSR 4 can work in any of the
    games. Looks through them all, so nothing waits for the disk later."""
    if card() is None:
        return
    games = list(games)

    def look():
        if any([game_has_it(g) for g in games]):
            then()
    threading.Thread(target=look, daemon=True, name="plunderhub-fsr4").start()
