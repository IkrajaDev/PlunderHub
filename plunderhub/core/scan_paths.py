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


import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from plunderhub.core.utils import which


FAUGUS_DATA_DIR_CANDIDATES: List[Path] = [
    Path.home() / ".local/share/faugus-launcher",
    Path.home() / ".var/app/io.github.Faugus.faugus-launcher/data/faugus-launcher",
]

# Flathub's Steam runs with --persist=., so its sandboxed home is this
# folder on the host.
FLATPAK_STEAM_HOME = Path.home() / ".var/app/com.valvesoftware.Steam"

def _xdg(var: str, default: str) -> Path:
    """An XDG base folder: the variable when it holds an absolute path
    (the spec ignores a relative one), else its default under home."""
    value = os.environ.get(var, "")
    return Path(value) if value.startswith("/") else Path.home() / default


# Ubuntu's Steam snap runs with HOME=~/snap/steam/common - its paths are
# plain host paths, nothing to map.
SNAP_STEAM_HOME = Path.home() / "snap/steam/common"

STEAM_CANDIDATES = [
    # the bootstrapper installs to $XDG_DATA_HOME/Steam and links
    # ~/.steam/steam and ~/.steam/root to it
    _xdg("XDG_DATA_HOME", ".local/share") / "Steam",
    Path.home() / ".local/share/Steam",
    Path.home() / ".steam/steam",
    Path.home() / ".steam/root",
    # Debian's and Ubuntu's steam-installer package (its ~/.steam/steam
    # link is the usual way in; this too in case the link is gone)
    Path.home() / ".steam/debian-installation",
    SNAP_STEAM_HOME / ".local/share/Steam",
    SNAP_STEAM_HOME / ".steam/steam",
    # Where Flathub's Steam actually keeps its data (older builds used
    # data/Steam, now a symlink to it). Its .steam/steam link, below, holds
    # a sandbox path - on the host it dangles, or points at native Steam.
    FLATPAK_STEAM_HOME / ".local/share/Steam",
    FLATPAK_STEAM_HOME / "data/Steam",
    FLATPAK_STEAM_HOME / ".steam/steam",
]

STEAM_NON_GAME_NAME_PREFIXES = (
    "steam linux runtime",
    "steamworks common redistributables",
)

STEAM_PROTON_NAME_PATTERN = re.compile(
    r"^proton\s+(\d|experimental|hotfix|easyanticheat runtime|battleye runtime)",
    re.IGNORECASE,
)

STEAM_SOUNDTRACK_NAME_PATTERN = re.compile(
    r"(?:^|[\s:\-]|\()(the\s+)?(original\s+(game\s+)?)?(soundtrack|ost)\)?\s*$",
    re.IGNORECASE,
)

# Heroic's folder is Electron's appData/heroic = $XDG_CONFIG_HOME/heroic
# (native package, AppImage, AUR, deb, rpm) or the Flatpak's own config.
HEROIC_CONFIG_ROOTS = list(dict.fromkeys([
    _xdg("XDG_CONFIG_HOME", ".config"),
    Path.home() / ".config",
    Path.home() / ".var/app/com.heroicgameslauncher.hgl/config",
    Path.home() / ".var/app/io.github.heroicgameslauncher.hgl/config",
]))

LUTRIS_DATA_DIR_CANDIDATES: List[Path] = [
    Path.home() / ".local/share/lutris",
    Path.home() / ".var/app/net.lutris.Lutris/data/lutris",
]

LUTRIS_CONFIG_DIR_CANDIDATES: List[Path] = [
    Path.home() / ".config/lutris",
    Path.home() / ".var/app/net.lutris.Lutris/config/lutris",
]

BOTTLES_DATA_DIR_CANDIDATES: List[Path] = [
    Path.home() / ".local/share/bottles",
    Path.home() / ".var/app/com.usebottles.bottles/data/bottles",
]


def _first_existing_data_dir(candidates: Sequence[Path], required_name: str) -> Optional[Path]:
    for base in candidates:
        if (base / required_name).exists():
            return base
    return None


def lutris_db_path() -> Optional[Path]:
    base = _first_existing_data_dir(LUTRIS_DATA_DIR_CANDIDATES, "pga.db")
    return (base / "pga.db") if base else None


def lutris_game_config_path(config_id: str) -> Optional[Path]:
    """config_id is the game's `configpath` from pga.db - Lutris names
    each game's config "<slug>-<unix time>.yml" after it, so it can't be
    derived from the numeric game id. Lutris reads ~/.config/lutris
    when that exists and ~/.local/share/lutris otherwise (newer
    installs), so both are searched in that order."""
    if not config_id or "/" in config_id or config_id in (".", ".."):
        return None
    for base in (*LUTRIS_CONFIG_DIR_CANDIDATES, *LUTRIS_DATA_DIR_CANDIDATES):
        candidate = base / "games" / f"{config_id}.yml"
        if candidate.is_file():
            return candidate
    return None


def bottles_library_path() -> Optional[Path]:
    base = _first_existing_data_dir(BOTTLES_DATA_DIR_CANDIDATES, "library.yml")
    return (base / "library.yml") if base else None


def faugus_games_path() -> Optional[Path]:
    base = _first_existing_data_dir(FAUGUS_DATA_DIR_CANDIDATES, "games.json")
    return (base / "games.json") if base else None


def faugus_config_dir(games_path: Path) -> Path:
    """Faugus' config folder (config.json, its stores' own files) for this games.json."""
    parts = games_path.parts
    if ".var" in parts and "data" in parts:
        # Flatpak: ~/.var/app/<id>/data/... -> ~/.var/app/<id>/config/...
        return Path(*parts[:parts.index("data")]) / "config" / "faugus-launcher"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "faugus-launcher"


# Faugus 2.6 and newer install games from the stores themselves, without the
# store's launcher: the entry's field with the store's id, and the list of what's
# installed in Faugus' config folder. "path" is only that id again, not a file.
FAUGUS_STORES: Dict[str, str] = {"epic_app": "legendary", "gog_app": "gog", "bnet_app": "battlenet", "steam_app": ""}


def faugus_store_of(entry: dict) -> Optional[Tuple[str, str]]:
    """(field, the store's id) of a game Faugus installs itself, else None."""
    return next(((f, str(entry[f])) for f in FAUGUS_STORES if entry.get(f)), None)


def faugus_store_dir(games_path: Path, field: str, app: str) -> Optional[str]:
    """Where Faugus installed that game; None when it isn't installed."""
    if not FAUGUS_STORES.get(field):
        return None
    try:
        data = json.loads((faugus_config_dir(games_path) / FAUGUS_STORES[field] / "installed.json")
                          .read_text(encoding="utf-8"))
        path = str(data[app]["install_path"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return path if os.path.isdir(path) else None


def faugus_umu_path() -> Optional[Path]:
    games_path = faugus_games_path()
    if games_path is None:
        return None
    umu = games_path.parent / "umu-run"
    if umu.exists():
        return umu
    # Faugus downloads its own on its first start (even its distro package
    # does, beside a system umu-launcher): till then the system's, if any,
    # so its games aren't missing from the library
    system = which("umu-run")
    return Path(system) if system else None


FLATPAK_APP_DIRS: List[Path] = [
    Path.home() / ".local/share/flatpak/app",
    Path("/var/lib/flatpak/app"),
]


def flatpak_app_installed(app_id: str) -> bool:
    return any((d / app_id).is_dir() for d in FLATPAK_APP_DIRS)


_PY = f"python{sys.version_info.major}.{sys.version_info.minor}"
# where a distro package puts Faugus for the python3 this runs on
FAUGUS_SITE_DIRS: Tuple[Path, ...] = (
    Path("/usr/lib") / _PY / "site-packages", Path("/usr/lib64") / _PY / "site-packages",
    Path("/usr/local/lib") / _PY / "site-packages", Path("/usr/lib/python3/dist-packages"),
)


def _runner_takes_game(runner: Path) -> bool:
    try:
        return '"--game"' in runner.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False


def faugus_own_runner(games_path: Path) -> Optional[List[str]]:
    """The command of Faugus' own game runner ("--game <gameid>" follows),
    None on a Faugus too old to have one. It does what a bare umu-run
    doesn't: fetches umu and a "Latest" Proton that's missing, the
    anti-cheat runtimes, the game's GPU, its .bat, pre/post-launch, the
    settings and variables of Faugus - and shows its splash meanwhile."""
    text = str(games_path)
    for app_id in LAUNCHER_FLATPAK_IDS["Faugus"]:
        if f"/.var/app/{app_id}/" in text:
            for root in FLATPAK_APP_DIRS:
                if any(_runner_takes_game(p) for p in (root / app_id).glob(
                        "current/active/files/lib/python3*/site-packages/faugus/runner.py")):
                    return ["flatpak", "run", "--command=python3", app_id, "-m", "faugus.runner"]
            return None
    if which("faugus-launcher") and any(_runner_takes_game(d / "faugus/runner.py") for d in FAUGUS_SITE_DIRS):
        return ["python3", "-m", "faugus.runner"]
    return None


def resolve_launcher_invocation(
    binary_name: Optional[str], flatpak_app_ids: Sequence[str]
) -> Optional[List[str]]:
    if binary_name and shutil.which(binary_name):
        return [binary_name]
    # Debian's /usr/games, when it isn't on this session's PATH
    path = which(binary_name) if binary_name else None
    if path:
        return [path]
    for app_id in flatpak_app_ids:
        if flatpak_app_installed(app_id):
            return ["flatpak", "run", app_id]
    return None


def invocation_for_data(path: Path, binary_name: Optional[str],
                        flatpak_app_ids: Sequence[str]) -> Optional[List[str]]:
    """The launcher a data folder belongs to: one inside a Flatpak's own
    ~/.var/app/<id>/ runs as that Flatpak, any other as the native
    program - None when that one isn't installed (data left behind after
    a switch): its games aren't listed, nor launched through the other."""
    text = str(path)
    for app_id in flatpak_app_ids:
        if f"/.var/app/{app_id}/" in text + "/":
            return ["flatpak", "run", app_id] if flatpak_app_installed(app_id) else None
    if binary_name and shutil.which(binary_name):
        return [binary_name]
    found = which(binary_name) if binary_name else None
    return [found] if found else None


LAUNCHER_FLATPAK_IDS: Dict[str, List[str]] = {
    "Steam": ["com.valvesoftware.Steam"],
    "Heroic": ["com.heroicgameslauncher.hgl", "io.github.heroicgameslauncher.hgl"],
    "Faugus": ["io.github.Faugus.faugus-launcher"],
    "Lutris": ["net.lutris.Lutris"],
    "Bottles": ["com.usebottles.bottles"],
}
