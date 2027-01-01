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

"""Zip backups of a game's save folders - what Heroic asks for before a
cloud sync - and putting one back.

Each backup is one zip in save-backups/<game>/, a folder per save
location inside (by its name) and backup.json saying where each one
belongs. A restore first backs up what's there now, so it can always be
undone."""

import json
import os
import re
import shutil
import threading
import time
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from plunderhub.logging_setup import logger

_MANIFEST = "backup.json"
# made by a restore, of the saves it replaced
BEFORE_RESTORE = "before-restore"
# made by itself when the game quit (auto_back_up). Only these are ever deleted.
AUTO = "auto"
AUTO_KEEP = 5                       # the newest ones of a game
AUTO_KEEP_DAYS = 5                  # and the last one of this many earlier days
AUTO_MAX_BYTES = 2 * 1024 ** 3      # more than this isn't saves any more
AUTO_ROOM = 1024 ** 3               # what a game's may take together (two stay in any case)
AUTO_TOTAL = 5 * 1024 ** 3          # every game's together: the oldest go, each game's last one stays
DISK_FREE = 5 * 1024 ** 3           # what stays free on the disk: none is made by itself below this
_FAILED = "auto-failed.json"        # uid -> why its last one wasn't made
_failed: Dict[str, str] = {}        # the same since the start: on a full disk the file can't be written
_lock = threading.RLock()           # a restore and a backup made by itself don't cross


class NoRoom(OSError):
    """Too little space left on the disk for a backup made by itself."""


class TooBig(OSError):
    """More in the save folder than saves take."""


def backups_root() -> Path:
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return data / "plunderhub" / "save-backups"


def backup_dir(uid: str) -> Path:
    """Where the game's backups go."""
    return backups_root() / re.sub(r"[^A-Za-z0-9._-]+", "_", uid)


@dataclass
class SaveBackup:
    path: Path
    created: float
    size: int
    before_restore: bool
    # "native" or "flatpak" - which install's saves, when that was asked
    variant: str = ""
    auto: bool = False


def list_backups(uid: str) -> List[SaveBackup]:
    """The game's backups, newest first."""
    return _list(backup_dir(uid))


def _list(directory: Path) -> List[SaveBackup]:
    found = []
    for path in directory.glob("*.zip"):
        try:
            st = path.stat()
        except OSError:
            continue
        variant = ""
        try:
            with zipfile.ZipFile(path) as zf:
                variant = str(json.loads(zf.read(_MANIFEST)).get("variant", ""))
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):
            pass
        found.append(SaveBackup(path, st.st_mtime, st.st_size, BEFORE_RESTORE in path.stem, variant,
                                path.stem.split("~")[0].endswith(f"-{AUTO}")))
    return sorted(found, key=lambda b: b.created, reverse=True)


def note_failure(uid: str, why: str) -> None:
    """Why the game's last backup by itself wasn't made ("room", "big",
    "error"), "" once one was: said in its menu, after a restart too."""
    with _lock:
        path = backups_root() / _FAILED
        try:
            kept = json.loads(path.read_text(encoding="utf-8"))
            kept = kept if isinstance(kept, dict) else {}
        except (OSError, ValueError):
            kept = {}
        _failed[uid] = why
        if kept.get(uid, "") == why:
            return
        kept.pop(uid, None)
        if why:
            kept[uid] = why
        tmp = path.with_suffix(".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(kept, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as e:
            logger.debug(f"{path} not written: {e}")


def failure(uid: str) -> str:
    if uid in _failed:
        return _failed[uid]
    try:
        kept = json.loads((backups_root() / _FAILED).read_text(encoding="utf-8"))
        return str(kept.get(uid) or "") if isinstance(kept, dict) else ""
    except (OSError, ValueError):
        return ""


def back_up(uid: str, title: str, locations: List[Tuple[str, str]], kind: str = "",
            variant: str = "") -> Path:
    """Zips the save folders; returns the zip. Raises OSError when
    there's nothing to back up or it can't be written."""
    folders = [(name, Path(folder)) for name, folder in locations if Path(folder).is_dir()]
    if not folders:
        raise OSError("the save folder doesn't exist")
    directory = backup_dir(uid)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
    target = directory / (f"{stamp}-{kind}.zip" if kind else f"{stamp}.zip")
    n = 2
    while target.exists():
        target = directory / f"{target.stem.split('~')[0]}~{n}.zip"
        n += 1
    tmp = target.with_suffix(".zip.part")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as zf:     # a save dated 1970
            zf.writestr(_MANIFEST, json.dumps({
                "uid": uid, "title": title, "created": time.time(), "variant": variant,
                "locations": [{"name": name, "path": str(folder)} for name, folder in folders],
            }, indent=2))
            for name, folder in folders:
                for file in sorted(folder.rglob("*")):
                    if file.is_file():
                        zf.write(file, f"{name}/{file.relative_to(folder).as_posix()}")
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    logger.info(f"Backed up {title}'s saves to {target}")
    return target


def _crc(path: Path) -> int:
    value = 0
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            value = zlib.crc32(chunk, value)
    return value


def _files(locations: List[Tuple[str, str]]) -> Dict[str, Tuple[Path, int, int]]:
    """name in a backup -> (file, size, changed when) of what there is to save."""
    found = {}
    for name, folder in locations:
        for file in Path(folder).rglob("*"):
            if file.is_file():
                st = file.stat()
                found[f"{name}/{file.relative_to(folder).as_posix()}"] = (file, st.st_size, st.st_mtime_ns)
    return found


def _same_as(backup: Path, files: Dict[str, Tuple[Path, int, int]]) -> bool:
    """Whether the backup holds these very files."""
    try:
        with zipfile.ZipFile(backup) as zf:
            kept = {i.filename: i for i in zf.infolist() if i.filename != _MANIFEST}
    except (OSError, zipfile.BadZipFile):
        return False
    return kept.keys() == files.keys() and all(kept[n].file_size == size for n, (_f, size, _t) in files.items()) \
        and all(kept[n].CRC == _crc(file) for n, (file, _s, _t) in files.items())


def _drop_old(uid: str, variant: str) -> None:
    """Too many made by themselves: the newest AUTO_KEEP stay, and the last one
    of each of the AUTO_KEEP_DAYS days before - a save spoiled some sessions ago
    can still be had. Backups asked for are never touched."""
    autos = [b for b in list_backups(uid) if b.auto and b.variant == variant]
    days: List[str] = []
    room = AUTO_ROOM
    for i, backup in enumerate(autos):
        day = time.strftime("%Y-%m-%d", time.localtime(backup.created))
        if i < 2 or backup.size <= room and (i < AUTO_KEEP or day not in days and len(days) < AUTO_KEEP_DAYS):
            room -= backup.size
            if i >= AUTO_KEEP:
                days.append(day)
            continue
        try:
            backup.path.unlink()
        except OSError as e:
            logger.debug(f"An old save backup stays: {e}")


def _drop_over_total() -> None:
    """All games' together over AUTO_TOTAL: the oldest made by themselves go,
    but the last one of each game (and of each install of it) stays."""
    found = []
    try:
        folders = [d for d in backups_root().iterdir() if d.is_dir()]
    except OSError:
        return
    for folder in folders:
        try:
            found += [(z.stat().st_size, folder) for z in folder.glob("*.zip") if z.stem.split("~")[0].endswith(f"-{AUTO}")]
        except OSError:
            continue
    over = sum(size for size, _folder in found) - AUTO_TOTAL
    if over <= 0:
        return
    old = []
    for folder in {folder for _size, folder in found}:
        seen = set()
        for backup in _list(folder):
            if backup.auto and backup.variant in seen:
                old.append(backup)
            elif backup.auto:
                seen.add(backup.variant)
    for backup in sorted(old, key=lambda b: b.created):
        if over <= 0:
            break
        try:
            backup.path.unlink()
            over -= backup.size
        except OSError as e:
            logger.debug(f"An old save backup stays: {e}")


def _free(path: Path) -> int:
    while not path.exists() and path != path.parent:
        path = path.parent
    return shutil.disk_usage(path).free


def auto_back_up(uid: str, title: str, locations: List[Tuple[str, str]], variant: str = "") -> Optional[Path]:
    """After the game quit: a backup, unless its newest one already holds these
    files. None when there was nothing to do. Raises OSError when it can't be
    made (NoRoom, TooBig), BlockingIOError when the files are still being written."""
    with _lock:
        locations = [(name, folder) for name, folder in locations if Path(folder).is_dir()]
        before = _files(locations)
        if not before:
            return None             # an emptied folder must not push the good ones out
        size = sum(s for _f, s, _t in before.values())
        if size > AUTO_MAX_BYTES:
            raise TooBig(f"{size // 1024 ** 2} MB in its save folder")
        for part in backup_dir(uid).glob("*.part"):     # PlunderHub was closed while it wrote one
            part.unlink(missing_ok=True)
        newest = next((b for b in list_backups(uid) if b.variant == variant), None)
        if newest is not None and _same_as(newest.path, before):
            return None
        if _free(backups_root()) - size < DISK_FREE:
            raise NoRoom("too little free space on the disk")
        made = back_up(uid, title, locations, AUTO, variant)
        if _files(locations) != before:
            made.unlink(missing_ok=True)
            raise BlockingIOError("the saves are still being written")
        _drop_old(uid, variant)
        _drop_over_total()
        return made


def restore(backup: Path, uid: str, title: str, locations: List[Tuple[str, str]],
            variant: str = "") -> Optional[Path]:
    with _lock:
        return _restore(backup, uid, title, locations, variant)


def _restore(backup: Path, uid: str, title: str, locations: List[Tuple[str, str]],
             variant: str = "") -> Optional[Path]:
    """Puts the backup's saves back in place of the current ones, after
    backing those up (that backup is returned, None when there was
    nothing to keep). The folders come from the backup itself, the
    game's current ones taking precedence by name."""
    current = dict(locations)
    with zipfile.ZipFile(backup) as zf:
        manifest = json.loads(zf.read(_MANIFEST))
        targets = {loc["name"]: Path(current.get(loc["name"], loc["path"])) for loc in manifest["locations"]}
        names = zf.namelist()
        # read through first: the saves there now are only taken away for a whole backup
        try:
            broken = zf.testzip()
        except (zlib.error, EOFError, zipfile.BadZipFile) as e:
            broken = str(e) or "?"
        if broken:
            raise OSError(f"the backup is damaged ({broken}) - the saves were left as they are")
        for member in names:
            if member != _MANIFEST and (".." in Path(member).parts or member.startswith("/")):
                raise OSError(f"unsafe path in backup: {member}")
        kept = None
        if any(folder.is_dir() and any(folder.iterdir()) for folder in targets.values()):
            kept = back_up(uid, title, [(name, str(folder)) for name, folder in targets.items()],
                           BEFORE_RESTORE, variant)
        for name, folder in targets.items():
            if folder.is_dir():
                for child in folder.iterdir():
                    shutil.rmtree(child) if child.is_dir() and not child.is_symlink() else child.unlink()
            folder.mkdir(parents=True, exist_ok=True)
            prefix = f"{name}/"
            for member in names:
                if not member.startswith(prefix) or member.endswith("/"):
                    continue
                dest = folder / member[len(prefix):]
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
    logger.info(f"Restored {title}'s saves from {backup}")
    return kept
