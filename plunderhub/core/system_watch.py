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

"""Something installed or removed a program - PlunderGear, a terminal,
Discover, another PlunderHub window: told at once (user 12-10: a launcher
PlunderGear removes leaves the sidebar, one it installs comes in).

Watched: the package databases (pacman's local folder, dpkg's status,
rpm's database), the Flatpak app and runtime folders (system and user),
and the folders Proton versions live in. Many changes in a row (an
update) come as one call, once they have settled - and with pacman only
after it let go of its lock, so what is read is the finished state.

    watch = SystemWatch(lambda kinds: ...)     # kinds: {"packages", "flatpak", "proton"}
    watch.start(); ... watch.stop()

Runs on the GTK main loop; the callback too."""

import os
from pathlib import Path
from typing import Callable, Dict, List, Set

from plunderhub.gi_setup import Gio, GLib
from plunderhub.logging_setup import logger

PACMAN_LOCK = Path("/var/lib/pacman/db.lck")
SETTLE_MS = 1500          # quiet this long after the last change
LOCK_WAIT_S = 30 * 60     # a lock older than this is a stale one (a stopped update): read anyway


def watched_folders() -> Dict[Path, str]:
    """Folder -> kind, those that exist here."""
    home = Path.home()
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
    folders = {
        Path("/var/lib/pacman/local"): "packages",
        Path("/var/lib/dpkg"): "packages",                 # its 'status' file is replaced on every change
        Path("/var/lib/rpm"): "packages",
        Path("/usr/lib/sysimage/rpm"): "packages",          # Fedora 36+, openSUSE
        Path("/var/lib/flatpak/app"): "flatpak",
        Path("/var/lib/flatpak/runtime"): "flatpak",        # the Vulkan layers (MangoHud, vkBasalt...)
        data / "flatpak/app": "flatpak",
        data / "flatpak/runtime": "flatpak",
    }
    for steam in (home / ".steam/root", home / ".local/share/Steam", home / ".steam/steam",
                  home / ".var/app/com.valvesoftware.Steam/data/Steam"):
        folders[steam / "compatibilitytools.d"] = "proton"
    for d in (data / "lutris/runners/wine", home / ".config/heroic/tools/proton",
              home / ".config/heroic/tools/wine", data / "bottles/runners", data / "faugus-launcher/compatibilitytools.d"):
        folders[d] = "proton"
    out: Dict[Path, str] = {}
    seen: Set[str] = set()
    for p, kind in folders.items():
        try:
            if not p.is_dir():
                continue
            real = str(p.resolve())
        except OSError:
            continue
        if real not in seen:
            seen.add(real)
            out[p] = kind
    return out


class SystemWatch:
    def __init__(self, on_change: Callable[[Set[str]], None]):
        self.on_change = on_change
        self._monitors: List[Gio.FileMonitor] = []
        self._kinds: Set[str] = set()
        self._timer = 0
        self._lock_since = 0.0

    def start(self) -> None:
        for path, kind in watched_folders().items():
            try:
                mon = Gio.File.new_for_path(str(path)).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
            except GLib.Error as e:
                logger.debug(f"System watch: not watched: {path} ({e})")
                continue
            mon.connect("changed", self._changed, kind, path)
            self._monitors.append(mon)

    def stop(self) -> None:
        for mon in self._monitors:
            mon.cancel()
        self._monitors = []
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0

    def _changed(self, _mon, f, _other, event, kind: str, folder: Path) -> None:
        if event in (Gio.FileMonitorEvent.ATTRIBUTE_CHANGED, Gio.FileMonitorEvent.PRE_UNMOUNT,
                     Gio.FileMonitorEvent.UNMOUNTED):
            return
        if folder.name == "dpkg" and (f is None or f.get_basename() != "status"):
            return                  # dpkg's other files (locks, triggers) change on every look
        self._kinds.add(kind)
        if self._timer:
            GLib.source_remove(self._timer)
        self._timer = GLib.timeout_add(SETTLE_MS, self._settled)

    def _settled(self) -> bool:
        import time
        if PACMAN_LOCK.exists():
            # pacman is still at it: the finished state comes when it lets go
            now = time.monotonic()
            self._lock_since = self._lock_since or now
            if now - self._lock_since < LOCK_WAIT_S:
                return True                     # asked again in SETTLE_MS
        self._lock_since = 0.0
        self._timer = 0
        kinds, self._kinds = self._kinds, set()
        try:
            self.on_change(kinds)
        except Exception:
            logger.exception("System watch: handling a change")
        return False
