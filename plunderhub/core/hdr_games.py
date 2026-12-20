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
"""Whether a game can show HDR. Its files don't tell, so it's looked up:

  - Steam marks such games ("HDR available") - but only where the publisher
    filled it in: there = yes, missing = not known. Read from Steam's own files
    when it knows the game, else from the store;
  - PCGamingWiki, when Steam doesn't say so: its page's HDR line.

A game from another store is found on Steam by its title, like its ProtonDB
rating (core/protondb.py). What goes out: a title or a Steam id, nothing else.

PCGamingWiki allows 60 requests a minute and answers one game at a time: the
requests are spaced, and answers are kept in CACHE_DIR/hdr_games.json. No GTK;
look_up() blocks, call it from a worker thread."""

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, Optional, Tuple

from plunderhub.constants import CACHE_DIR
from plunderhub.core import protondb
from plunderhub.core.persistence import load_json, save_json
from plunderhub.core.utils import HEADERS, http_get_json
from plunderhub.logging_setup import logger

_STEAM_CATEGORY = 61            # "HDR available"
_WIKI = "https://www.pcgamingwiki.com"
_USER_AGENT = "PlunderHub (https://github.com/IkrajaDev/PlunderHub)"
# the wiki's words for an HDR the game has itself ("hackable" needs a mod)
_YES = frozenset({"true", "limited", "always on"})
_KEEP_YES = 90 * 86400.0
_KEEP_NO = 14 * 86400.0
_PAUSE = 2.5                    # between two requests to the same site (seconds)
_FILE = CACHE_DIR / "hdr_games.json"        # uid -> [has it, when looked up]

_lock = threading.Lock()
_net_lock = threading.Lock()    # one request at a time, however many ask
_last: Dict[str, float] = {}
_answers: Optional[Dict[str, Tuple[bool, float]]] = None


def _known() -> Dict[str, Tuple[bool, float]]:
    """What's remembered (call with _lock held)."""
    global _answers
    if _answers is None:
        data = load_json(_FILE) if _FILE.exists() else None
        _answers = {uid: (bool(v[0]), float(v[1])) for uid, v in data.items()
                    if isinstance(v, list) and len(v) == 2 and isinstance(v[1], (int, float))} \
            if isinstance(data, dict) else {}
    return _answers


def has_it(game) -> bool:
    """Whether the game is known to have HDR - from memory, an old answer too
    (offline). Never waits."""
    with _lock:
        return _known().get(game.uid, (False, 0.0))[0]


def fresh(game) -> bool:
    """Whether there's an answer new enough not to ask again."""
    with _lock:
        answer = _known().get(game.uid)
    return answer is not None and 0 <= time.time() - answer[1] <= (_KEEP_YES if answer[0] else _KEEP_NO)


def _wait(site: str) -> None:
    pause = _last.get(site, 0.0) + _PAUSE - time.monotonic()
    if pause > 0:
        time.sleep(pause)
    _last[site] = time.monotonic()


def _steam_files(appid: str) -> bool:
    """Whether Steam's own files mark the game; no request."""
    from plunderhub.core import steam_appinfo
    from plunderhub.core.launch_options import steam_roots
    for root in steam_roots():
        try:
            if steam_appinfo.available(root):
                common = steam_appinfo.read(root, [int(appid)]).get(int(appid), {}).get("common") or {}
                if f"category_{_STEAM_CATEGORY}" in (common.get("category") or {}):
                    return True
        except Exception as e:
            logger.debug(f"HDR: Steam's app info not read in {root}: {e}")
    return False


def _steam_store(appid: str) -> Optional[bool]:
    _wait("steam")
    data = http_get_json(f"https://store.steampowered.com/api/appdetails?appids={appid}&filters=categories",
                         HEADERS, timeout=10, retries=1)
    if not isinstance(data, dict):
        return None
    entry = data.get(appid)
    details = entry.get("data") if isinstance(entry, dict) else None
    categories = details.get("categories") if isinstance(details, dict) else None
    return any(isinstance(c, dict) and c.get("id") == _STEAM_CATEGORY for c in categories or [])


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_a, **_k):
        return None             # only where it points to is wanted, not the page


def _wiki_title(appid: str) -> Optional[str]:
    """The wiki's page of a Steam game, "" when it has none, None without an answer."""
    _wait("wiki")
    request = urllib.request.Request(f"{_WIKI}/api/appid.php?appid={appid}", headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.build_opener(_Stay).open(request, timeout=10):
            return ""           # an answer of its own: it doesn't know the id
    except urllib.error.HTTPError as e:
        target = e.headers.get("Location") or "" if e.code in (301, 302, 303, 307, 308) else ""
        if "/wiki/" in target:
            return urllib.parse.unquote(target.split("/wiki/", 1)[1].split("?")[0].split("#")[0]).replace("_", " ")
        return "" if target or e.code == 404 else None
    except (OSError, ValueError) as e:
        logger.debug(f"HDR: PCGamingWiki didn't answer for {appid}: {e}")
        return None


def hdr_line(text: str) -> bool:
    """What a wiki page's source says of HDR."""
    found = re.search(r"^\s*\|\s*hdr\s*=\s*([^\n|<{]*)", text, re.M | re.I)
    return found is not None and found.group(1).strip().lower() in _YES


def _wiki(title: str) -> Optional[bool]:
    _wait("wiki")
    query = urllib.parse.urlencode({"action": "query", "format": "json", "prop": "revisions", "rvprop": "content",
                                    "rvslots": "main", "redirects": "1", "titles": title})
    request = urllib.request.Request(f"{_WIKI}/w/api.php?{query}", headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            pages = json.load(answer)["query"]["pages"]
        for page in pages.values():
            for revision in page.get("revisions") or []:
                return hdr_line(revision["slots"]["main"]["*"])
        return False
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        logger.debug(f"HDR: PCGamingWiki didn't answer for {title!r}: {e}")
        return None


def _ask(game) -> Optional[bool]:
    appid = protondb.steam_appid(game.uid, game.title)
    if appid is None:
        return None
    if appid:
        if _steam_files(appid):
            return True
        store = _steam_store(appid)
        if store:
            return True
        page = _wiki_title(appid)
        if page is None or store is None and not page:
            return None
        has = _wiki(page) if page else False
        # "no" only when both answered
        return None if store is None and not has else has
    return _wiki(game.title) if game.title else False


def look_up(game) -> Optional[bool]:
    """has_it(), asked for when it isn't known or the answer is old. None when
    nobody answered (what's remembered stays)."""
    if fresh(game):
        return has_it(game)
    with _net_lock:
        if fresh(game):         # answered while this one waited
            return has_it(game)
        try:
            has = _ask(game)
        except Exception as e:
            logger.warning(f"HDR: {game.title!r} not looked up: {e}")
            has = None
    if has is None:
        return None
    with _lock:
        answers = _known()
        answers[game.uid] = (has, time.time())
        try:
            save_json({uid: list(v) for uid, v in answers.items()}, _FILE)
        except OSError as e:
            logger.debug(f"HDR: couldn't remember the answers: {e}")
    return has
