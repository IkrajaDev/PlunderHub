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
"""Which games have an anti-cheat, and whether they can be played on Linux with
it: the list of AreWeAntiCheatYet (areweanticheatyet.com, MIT licence, (c) Starz0r,
Curve and contributors), kept by hand by its volunteers.

The whole list is downloaded (one file from GitHub, every few days) and looked
into here: nothing about the games on this computer goes out. A game is found by
its Steam id, else by the very same title - no sure match: nothing is said.

No GTK; update() blocks, call it from a worker thread."""

import json
import re
import threading
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Dict, List, Optional, Tuple

from plunderhub.constants import CACHE_DIR
from plunderhub.core import protondb
from plunderhub.core.persistence import save_json
from plunderhub.core.utils import HEADERS, http_get_json
from plunderhub.logging_setup import logger

URL = "https://raw.githubusercontent.com/AreWeAntiCheatYet/AreWeAntiCheatYet/master/games.json"
SITE = "https://areweanticheatyet.com"
_FILE = CACHE_DIR / "anticheat.json"
_KEEP = 3 * 86400.0
_RETRY = 600.0                  # after no answer (seconds)

# their status -> what it means for the player
WORKS, FAILS, PLANNED = "works", "fails", "planned"
_VERDICTS = {"Running": WORKS, "Supported": WORKS, "Broken": FAILS, "Denied": FAILS, "Planned": PLANNED}

_lock = threading.Lock()
_net_lock = threading.Lock()
_index: Optional[Tuple[Dict[str, "Entry"], Dict[str, "Entry"]]] = None      # by Steam id, by title
_tried = -_RETRY


@dataclass(frozen=True)
class Entry:
    name: str
    status: str                             # theirs: Supported, Running, Planned, Broken, Denied
    systems: Tuple[str, ...]                # "Easy Anti-Cheat", "BattlEye"...
    notes: Tuple[Tuple[str, str], ...] = ()             # (text, link or "")
    history: Tuple[Tuple[str, str, str], ...] = ()      # (YYYY-MM-DD or "", text, link or ""), newest first
    reference: str = ""
    slug: str = ""

    @property
    def verdict(self) -> str:
        return _VERDICTS[self.status]

    @property
    def url(self) -> str:
        return f"{SITE}/game/{self.slug}" if self.slug else SITE


def _link(value) -> str:
    value = str(value or "").strip()
    return value if value.startswith(("https://", "http://")) else ""


def _day(text: str) -> str:
    """The day of their dates, written in many ways; "" when it can't be told."""
    found = re.match(r"\d{4}-\d\d-\d\d", text)
    if found:
        return found.group(0)
    # "Tue Jul 27 2021 06:07:00 GMT+0000", "Oct 31, 2024, 4:07 PM UTC", "31 Oct 2024"
    found = re.search(r"\b([A-Z][a-z]{2})[a-z]*\.? (\d{1,2}),? (\d{4})", text)
    day = f"{found.group(2)} {found.group(1)} {found.group(3)}" if found else ""
    if not day:
        found = re.search(r"\b(\d{1,2}) ([A-Z][a-z]{2})[a-z]* (\d{4})", text)
        day = " ".join(found.groups()) if found else ""
    try:
        return parsedate_to_datetime(f"{day} 00:00:00 +0000").strftime("%Y-%m-%d") if day else ""
    except (TypeError, ValueError):
        return ""


def _entry(raw) -> Optional[Entry]:
    if not isinstance(raw, dict) or raw.get("status") not in _VERDICTS or not raw.get("anticheats"):
        return None
    notes = tuple((str(n[0]).strip(), _link(n[1] if len(n) > 1 else "")) for n in raw.get("notes") or []
                  if isinstance(n, list) and n and n[0])
    history = tuple(sorted(((_day(str(u.get("date") or "")), str(u["name"]).strip(), _link(u.get("reference")))
                            for u in raw.get("updates") or [] if isinstance(u, dict) and u.get("name")),
                           key=lambda u: u[0], reverse=True))
    slug = str(raw.get("slug") or "")
    return Entry(str(raw.get("name") or ""), raw["status"], tuple(str(a) for a in raw["anticheats"]), notes, history,
                 _link(raw.get("reference")), slug if re.fullmatch(r"[A-Za-z0-9._-]+", slug) else "")


def _build(games: List) -> Tuple[Dict[str, Entry], Dict[str, Entry]]:
    by_id, by_title = {}, {}
    for raw in games:
        try:
            entry = _entry(raw)
        except (KeyError, IndexError, TypeError, AttributeError):
            entry = None
        if entry is None:
            continue
        stores = raw.get("storeIds")
        appid = str(stores.get("steam") or "") if isinstance(stores, dict) else ""
        if appid:
            by_id[appid] = entry
        title = protondb.normalize(entry.name)
        if title:
            by_title.setdefault(title, entry)
    return by_id, by_title


def _known() -> Tuple[Dict[str, Entry], Dict[str, Entry]]:
    """The list on disk (call with _lock held)."""
    global _index
    if _index is None:
        try:
            data = json.loads(_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        _index = _build(data) if isinstance(data, list) else ({}, {})
    return _index


def update() -> None:
    """Downloads the list when the one here is old. Blocks."""
    global _index, _tried
    with _net_lock:
        try:
            age = time.time() - _FILE.stat().st_mtime
        except OSError:
            age = _KEEP
        if 0 <= age < _KEEP or time.monotonic() - _tried < _RETRY:
            return
        _tried = time.monotonic()
        data = http_get_json(URL, HEADERS, timeout=15, retries=1)
        built = _build(data) if isinstance(data, list) else ({}, {})
        if not built[1]:
            logger.debug("Anti-cheat: the list didn't come, the one here stays")
            return
        save_json(data, _FILE)
        with _lock:
            _index = built


def of(uid: str, title: str) -> Optional[Entry]:
    """The game's entry, from memory. A Steam game by its id; by its title only
    when the list has no id for that one."""
    own = uid.split(":", 1)[1] if uid.startswith("steam:") else ""
    with _lock:
        by_id, by_title = _known()
    if own and own in by_id:
        return by_id[own]
    found = by_title.get(protondb.normalize(title)) or by_title.get(protondb.normalize(title, strip_edition=True))
    return None if own and found in by_id.values() else found
