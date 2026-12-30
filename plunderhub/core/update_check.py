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
import re
import time
import urllib.error
import urllib.request
from typing import Dict, Optional, Tuple

from plunderhub.logging_setup import logger

# "IkrajaDev/PlunderHub", not a full URL - reused to build both the API
# endpoint and the browser-facing release page link.
GITHUB_REPO = "IkrajaDev/PlunderHub"

_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def parse_version(version_str: str) -> Optional[Tuple[int, int, int]]:
    """Pulls a (major, minor, patch) int triple out of a tag like
    "v0.6.39-beta" or "0.6.39" - ignores any "-beta"/"-rc1"/etc. suffix
    and a leading "v", since that's all every tag this project has
    ever used looks like. No external dependency (e.g. `packaging`)
    needed for something this simple.

    Returns None if nothing matching a X.Y.Z pattern can be found, so
    a malformed or unexpected tag never crashes the caller - it just
    means "can't tell, so don't claim there's an update"."""
    if not version_str:
        return None
    match = _VERSION_RE.search(version_str)
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _version_key(version_str: str) -> Optional[Tuple[int, int, int, int]]:
    """parse_version plus whether it's a final release: a "-beta"/"-rc1"
    pre-release sorts before the final release of the same number, so
    someone on 0.8.0-beta is told when 0.8.0 itself comes out. Two
    pre-releases of the same number compare equal."""
    parsed = parse_version(version_str)
    if parsed is None:
        return None
    match = _VERSION_RE.search(version_str)
    is_prerelease = version_str[match.end():].startswith("-")
    return (*parsed, 0 if is_prerelease else 1)


def is_newer_version(remote: str, local: str) -> bool:
    """True only if remote parses AND is strictly greater than local.
    Any parse failure (unexpected tag format on either side) resolves
    to False - silently saying "no update" beats wrongly claiming one
    exists, or crashing the whole check over a malformed tag."""
    remote_key = _version_key(remote)
    local_key = _version_key(local)
    if remote_key is None or local_key is None:
        return False
    return remote_key > local_key


CHECK_EVERY_S = 6 * 3600        # while the app stays open
CHECK_OPENED_S = 10 * 60        # the window comes to the front: the last answer may be this old


class GitHubLimit(Exception):
    """GitHub refuses this network's requests for now (60 an hour from one
    address without a token). until = "HH:MM", when it answers again."""

    def __init__(self, until: str):
        super().__init__(f"GitHub's request limit is used up until {until}")
        self.until = until


_limited_end = 0.0                          # time.time() till which GitHub refuses
_release_files: Dict[str, Tuple[str, str]] = {}     # tag -> (tarball's address, sha256), from the check


def github_limit(e: BaseException) -> Optional[GitHubLimit]:
    """The GitHubLimit behind a failed api.github.com request; None when
    it failed for another reason."""
    global _limited_end
    if not isinstance(e, urllib.error.HTTPError) or e.code not in (403, 429):
        return None
    headers = e.headers or {}
    now = time.time()
    try:
        if headers.get("Retry-After"):
            end = now + float(headers["Retry-After"])
        elif headers.get("X-RateLimit-Remaining") == "0" or e.code == 429:
            end = float(headers.get("X-RateLimit-Reset") or now + 3600)
        else:
            return None
    except ValueError:
        end = now + 3600
    _limited_end = end
    return GitHubLimit(time.strftime("%H:%M", time.localtime(end + 59)))      # the next whole minute


def look_due(now: float, answered: float, tried: float, older_than: float) -> bool:
    """Time for another automatic check? answered / tried: when the last
    one got an answer / was started. Without an answer again after a
    minute; never while GitHub refuses this network's requests."""
    if now < _limited_end or 0 <= now - tried < 60:
        return False
    return not 0 <= now - answered <= older_than        # a clock set back counts as old


def _github_release(which: str) -> Optional[dict]:
    """GitHub's answer about one release ("latest", "tags/v1.2.3"): None
    when there's none, GitHubLimit when the limit is used up. A refusal is
    never asked again (it only burns the limit), a dropped connection once."""
    url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/{which}"
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                       "User-Agent": "PlunderHub"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.load(resp)
            return data if isinstance(data, dict) else None
        except Exception as e:
            logger.warning(f"GitHub request failed ({url}): {e}")
            limit = github_limit(e)
            if limit is not None:
                raise limit from e
            if isinstance(e, (urllib.error.HTTPError, ValueError)) or attempt:
                return None
            time.sleep(0.5)
    return None


def release_file(data: dict, name: str) -> Optional[Tuple[str, str]]:
    """(address, sha256) of a file attached to a release, from GitHub's
    answer; None when it isn't there or has no usable checksum."""
    for asset in data.get("assets") or []:
        if asset.get("name") == name and asset.get("browser_download_url"):
            digest = str(asset.get("digest") or "").lower()
            if re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                return asset["browser_download_url"], digest[7:]
    return None


def _source_name(tag: str) -> str:
    """The source tarball attached to a release (PlunderHubTools/
    make_release_asset.sh makes it from the tag)."""
    return f"plunderhub-{tag[1:] if tag.startswith('v') else tag}.tar.gz"


def fetch_latest_release_tag() -> Optional[str]:
    """Blocking - call this from a background thread, never the GTK
    main thread. Returns the tag_name of the repo's latest GitHub
    Release (e.g. "v0.6.40-beta"), or None if the request failed or
    the repo has no releases yet; raises GitHubLimit. The release's source
    and checksum are noted from the same answer, so installing it asks
    GitHub nothing more."""
    data = _github_release("latest")
    if not data:
        return None
    tag = data.get("tag_name")
    if not tag or not isinstance(tag, str):
        logger.warning(f"GitHub releases/latest response had no usable tag_name: {data!r}")
        return None
    found = release_file(data, _source_name(tag))
    if found:
        _release_files[tag] = found
    return tag


def release_source(tag: str) -> Tuple[Optional[Tuple[str, str]], bool]:
    """Blocking. ((address, sha256) of the release's source or None,
    whether GitHub answered): as the check noted it, else asked now;
    raises GitHubLimit."""
    if tag in _release_files:
        return _release_files[tag], True
    data = _github_release(f"tags/{tag}")
    if data is None:
        return None, False
    found = release_file(data, _source_name(tag))
    if found:
        _release_files[tag] = found
    return found, True


def release_page_url(tag: str) -> str:
    return f"https://github.com/{GITHUB_REPO}/releases/tag/{tag}"


def fetch_release_notes(version: str) -> Optional[dict]:
    """Blocking (a worker thread). PlunderHub's own release for version
    ("1.0.2"): {"tag", "date", "notes", "url"} from GitHub, kept in the
    cache so the Captain's Log opens offline afterwards; None when it
    can't be had."""
    from plunderhub.constants import CACHE_DIR
    tag = version if version.startswith("v") else f"v{version}"
    cache = CACHE_DIR / f"captains-log-{tag}.json"
    try:
        return json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    try:
        data = _github_release(f"tags/{tag}")
    except GitHubLimit:
        return None
    if not data or not data.get("tag_name"):
        return None
    found = {"tag": str(data["tag_name"]), "date": str(data.get("published_at") or "")[:10],
             "notes": str(data.get("body") or ""), "url": str(data.get("html_url") or release_page_url(tag))}
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(found), encoding="utf-8")
    except OSError as e:
        logger.debug(f"Couldn't keep the release notes of {tag}: {e}")
    return found
