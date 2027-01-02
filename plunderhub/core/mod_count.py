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

"""How many mods are on in a game, for the sign on its card.

Ours are counted from the game's own list (ModStore) each time. Those that came
in another way take a look through the whole game folder: once per build of the
game, in a process of its own at the lowest priority so that nothing stutters,
and again whenever the Mods tab has looked anyway."""

import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional

from plunderhub.constants import CACHE_DIR
from plunderhub.core.persistence import load_json, save_json
from plunderhub.logging_setup import logger

_FILE = CACHE_DIR / "mods_found.json"
_lock = threading.Lock()


def _build(game, folder: str) -> str:
    """What the look was at: another build or folder is looked through anew."""
    from plunderhub.core.mod_install import game_version
    from plunderhub.core.treasure import steam_manifest
    if game.uid.startswith("steam:"):
        found = steam_manifest(game.uid.split(":", 1)[1]) or {}
        return f"{folder}|{found.get('SizeOnDisk', '')}"
    return f"{folder}|{game_version(game)}"


def _all() -> dict:
    data = load_json(_FILE)
    return data if isinstance(data, dict) else {}


def folder_of(game) -> Optional[str]:
    from plunderhub.core.mod_install import game_folder
    folder = game_folder(game)
    return folder if folder and Path(folder).is_dir() else None


def fresh(game) -> bool:
    folder = folder_of(game)
    if folder is None:
        return True             # nothing to look at
    entry = _all().get(game.uid)
    return isinstance(entry, dict) and entry.get("build") == _build(game, folder)


def remember(game, n: int) -> None:
    folder = folder_of(game)
    if folder is None:
        return
    with _lock:
        data = _all()
        entry = {"build": _build(game, folder), "n": n}
        if data.get(game.uid) != entry:
            data[game.uid] = entry
            save_json(data, _FILE)


def _outside(game, at: Path) -> int:
    """Those the player put beside the game's folder (Baldur's Gate 3: in the prefix)."""
    from plunderhub.core import bg3, mod_prefix
    from plunderhub.core.launch_options import backend_for
    from plunderhub.core.mod_install import ModStore
    if not bg3.is_it(at):
        return 0
    backend = backend_for(game)
    info = backend.prefix(game) if backend is not None else None
    there, off = mod_prefix.strangers(ModStore(at), info.prefix if info is not None else None)
    return len(set(there) - set(off))


def on(game) -> int:
    """The mods that are on now, as far as it's known."""
    try:
        return _on(game)
    except Exception as e:  # noqa: BLE001 - one game's odd files: the others still get their sign
        logger.debug(f"Mods of {game.title!r} not counted: {e}")
        return 0


def _on(game) -> int:
    from plunderhub.core.mod_install import STORE, ModStore
    folder = folder_of(game)
    if folder is None:
        return 0
    at = Path(folder).resolve()
    ours = sum(m.on for m in ModStore(at).load()) if (at.parent / STORE / at.name / "mods.json").is_file() else 0
    entry = _all().get(game.uid)
    found = entry.get("n") if isinstance(entry, dict) else 0
    return ours + (found if isinstance(found, int) else 0) + _outside(game, at)


_LOOK = """import json, os, sys
os.nice(19)
from pathlib import Path
from types import SimpleNamespace
from plunderhub.core import mod_found
from plunderhub.core.mod_install import ModStore
g = json.loads(sys.argv[1])
found = mod_found.find(SimpleNamespace(**g["game"]), Path(g["folder"]), ModStore(Path(g["folder"])).taken(), changed=False)
print(len(found.mods))
"""


def look(game) -> None:
    """Looks the game's folder through for mods that aren't ours (worker thread; seconds)."""
    folder = folder_of(game)
    if folder is None:
        return
    said = json.dumps({"folder": folder, "game": {"uid": game.uid, "title": game.title, "launcher": game.launcher}})
    n = 0
    try:
        run = subprocess.run([sys.executable, "-c", _LOOK, said], cwd=Path(__file__).resolve().parents[2],
                             capture_output=True, text=True, timeout=180)
        n = int(run.stdout.strip().splitlines()[-1]) if run.returncode == 0 else 0
        if run.returncode:
            logger.debug(f"Mods of {game.title!r} not counted: {run.stderr[-300:]}")
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as e:
        logger.debug(f"Mods of {game.title!r} not counted: {e}")
    remember(game, n)           # a failed look isn't made again at every start
