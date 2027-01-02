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

"""What a mod still needs (core/mod_needs.py), fetched from its maker's releases on
GitHub, for the one button that puts it in.

Only the newest finished release, over https, checked against GitHub's own
checksum where it gives one. SKSE and F4SE are made for one build of the game
each: theirs is looked for, and none is taken rather than a wrong one. What isn't
given out this way has a page the player is led to (page_of)."""

import hashlib
import json
import re
import shutil
import struct
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from plunderhub.logging_setup import logger

_API = "https://api.github.com/repos/{}/releases?per_page=30"
_WEB = "https://github.com/{}/releases"         # when the 60 questions an hour are used up
_HEADERS = {"Accept": "application/vnd.github+json", "User-Agent": "PlunderHub"}
_MOST = 300 * 1024 * 1024
# what mod_needs calls it -> where its maker releases it, and which of the files
_FROM = {
    "Script Extender": ("Norbyte/bg3se", r"BG3SE-Updater-\d+\.zip"),
    "UE4SS": ("UE4SS-RE/RE-UE4SS", r"UE4SS_v[\d.]+\.zip"),
    "SKSE": ("ianpatt/skse64", r"skse64_[\d_]+\.7z"),
    "F4SE": ("ianpatt/f4se", r"f4se_[\d_]+\.7z"),
    "xNVSE": ("xNVSE/NVSE", r"nvse_[\d_]+\.7z"),
    "xOBSE": ("llde/xOBSE", r"xOBSE-[\d.]+\.zip"),
    "REFramework": ("praydog/REFramework-nightly", r"REFramework\.zip"),
    "Mod Engine": ("soulsmods/ModEngine2", r"ModEngine-2[\d.]+-win64\.zip"),
    "redscript": ("jac3km4/redscript", r"redscript-v[\d.]+-windows\.zip"),
    "RED4ext": ("wopss/RED4ext", r"red4ext-[\d.]+\.zip"),
    "Cyber Engine Tweaks": ("maximegmd/CyberEngineTweaks", r"cet_[\d_]+\.zip"),
    "TweakXL": ("psiberx/cp2077-tweak-xl", r"TweakXL-[\d.]+\.zip"),
    "ArchiveXL": ("psiberx/cp2077-archive-xl", r"ArchiveXL-[\d.]+\.zip"),
    "SMAPI": ("Pathoschild/SMAPI", r"SMAPI-[\d.]+-installer\.zip"),
    "BepInEx": ("BepInEx/BepInEx", r"BepInEx_win_{arch}_5[\d.]+\.zip"),
}
# made for one build of the game: its program
_ONE_BUILD = {"SKSE": "skyrimse.exe", "F4SE": "fallout4.exe"}
_lock = threading.Lock()
_answers: Dict[str, Tuple[float, List]] = {}


class FetchError(Exception):
    """kind: "net", or "version" - none for this build of the game."""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(detail or kind)
        self.kind = kind


def _in(game: Path, name: str) -> Optional[Path]:
    try:
        return next((p for p in game.iterdir() if p.name.lower() == name), None)
    except OSError:
        return None


def _arch(program: Path) -> Optional[str]:
    try:
        with open(program, "rb") as f:
            head = f.read(4096)
        at = struct.unpack_from("<I", head, 60)[0]
        return {0x8664: "x64", 0x14c: "x86"}.get(struct.unpack_from("<H", head, at + 4)[0])
    except (OSError, struct.error):
        return None


def _pattern(name: str, game: Path) -> Optional[str]:
    """The file to take for this game; None when there's none that would do."""
    if name not in _FROM:
        return None
    pattern = _FROM[name][1]
    if name in _ONE_BUILD and _in(game, _ONE_BUILD[name]) is None:
        return None                     # the first Skyrim has another SKSE
    if name == "Script Extender" and _in(game / "bin", "bg3.exe") is None and _in(game / "bin", "bg3_dx11.exe") is None:
        return None                     # Windows only
    if name == "BepInEx":
        unity = _in(game, "unityplayer.dll")
        if unity is None or _in(game, "gameassembly.dll") is not None or _arch(unity) is None:
            return None                 # IL2CPP games need a version that isn't released yet
        pattern = pattern.replace("{arch}", _arch(unity))
    return pattern


def can(name: str, game: Path) -> bool:
    return _pattern(name, Path(game)) is not None


def page_of(name: str, page: Optional[str], game: Path, title: str) -> str:
    """Where the player gets it: its own page, else a search for it."""
    if name == "BepInEx" and _in(Path(game), "gameassembly.dll") is not None:
        return "https://builds.bepinex.dev/projects/bepinex_be"
    return page or "https://duckduckgo.com/?" + urllib.parse.urlencode({"q": f"{title} mod {name}"})


def _page(address: str) -> Tuple[str, str]:
    with urllib.request.urlopen(urllib.request.Request(address, headers={"User-Agent": "PlunderHub"}), timeout=15) as r:
        return r.geturl(), r.read(4 << 20).decode("utf-8", "replace")


def _from_page(repo: str, several: bool) -> List[Dict]:
    """The same from the releases' own pages; several: not the newest only."""
    web = _WEB.format(repo)
    if several:
        tags = list(dict.fromkeys(re.findall(rf"/{re.escape(repo)}/releases/tag/([^\"<>?#&]+)", _page(web)[1], re.I)))[:10]
    else:
        tags = re.findall(r"/releases/tag/([^/?#]+)$", _page(web + "/latest")[0])
    out = []
    for tag in tags:
        assets: Dict[str, Dict] = {}
        for part in _page(f"{web}/expanded_assets/{tag}")[1].split("<li")[1:]:
            link = re.search(rf'href="(/{re.escape(repo)}/releases/download/[^"]+)"', part, re.I)
            if link:
                digest = re.search(r"sha256:[0-9a-f]{64}", part)
                name = urllib.parse.unquote(link[1].rpartition("/")[2])
                assets[name] = {"name": name, "browser_download_url": "https://github.com" + link[1], "digest": digest[0] if digest else ""}
        out.append({"tag_name": urllib.parse.unquote(tag), "assets": list(assets.values())})
    return out


def _releases(repo: str, several: bool = False) -> List[Dict]:
    with _lock:
        kept = _answers.get(repo)
        if kept and 0 <= time.monotonic() - kept[0] < 600:
            return kept[1]
    try:
        with urllib.request.urlopen(urllib.request.Request(_API.format(repo), headers=_HEADERS), timeout=15) as r:
            data = json.load(r)
    except (OSError, ValueError) as e:
        logger.info(f"Mods: GitHub's API doesn't say what {repo} has ({e}), its page is asked")
        try:
            data = _from_page(repo, several)
        except (OSError, ValueError) as e2:
            raise FetchError("net", f"{repo}: {e2}") from None
    data = [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []
    with _lock:
        _answers[repo] = (time.monotonic(), data)
    return data


def _files(name: str, pattern: str) -> List[Tuple[str, Dict]]:
    """(version, file) of every finished release, the newest first."""
    out = []
    for release in _releases(_FROM[name][0], name in _ONE_BUILD):
        if release.get("draft") or release.get("prerelease"):
            continue
        asset = next((a for a in release.get("assets") or [] if re.fullmatch(pattern, str(a.get("name")), re.I)
                      and str(a.get("browser_download_url")).startswith("https://github.com/")), None)
        if asset is not None:
            out.append((str(release.get("tag_name") or ""), asset))
    return out


def _download(asset: Dict, to: Path, said: Callable[[int], None], stopped: Callable[[], bool]) -> None:
    digest = str(asset.get("digest") or "").lower()
    total, got, sha, last = int(asset.get("size") or 0), 0, hashlib.sha256(), -1
    try:
        request = urllib.request.Request(asset["browser_download_url"], headers={"User-Agent": "PlunderHub"})
        with urllib.request.urlopen(request, timeout=30) as r, open(to, "wb") as out:
            total = total or int(r.headers.get("Content-Length") or 0)
            while not stopped():
                part = r.read(128 * 1024)
                if not part:
                    break
                out.write(part)
                sha.update(part)
                got += len(part)
                if got > _MOST:
                    raise OSError("far too big")
                if total and int(100 * got / total) != last:
                    last = int(100 * got / total)
                    said(min(100, last))
        if stopped():
            return
        if total and got != total:
            raise OSError(f"{got} of {total} bytes came")
        if digest.startswith("sha256:") and digest[7:] != sha.hexdigest():
            raise OSError("its checksum is another")
    except OSError as e:
        to.unlink(missing_ok=True)
        raise FetchError("net", f"{asset.get('name')}: {e}") from None


def fetch(name: str, game: Path, folder: Path, said: Callable[[int], None] = lambda n: None,
          stopped: Callable[[], bool] = lambda: False) -> Optional[Path]:
    """Downloads it into folder; None when it was stopped. FetchError, or
    ModError when its archive can't be looked into (worker thread)."""
    game, pattern = Path(game), _pattern(name, Path(game))
    if pattern is None:
        raise FetchError("version", name)
    files = _files(name, pattern)
    build = None
    if name in _ONE_BUILD:
        from plunderhub.core.dlss import file_version
        build = "_".join(map(str, file_version(str(_in(game, _ONE_BUILD[name])))[:3]))
        if not build:
            raise FetchError("version", name)
    folder.mkdir(parents=True, exist_ok=True)
    for tag, asset in files[:10 if build else 1]:
        version = re.sub(r"^\D*", "", tag)
        file = folder / (name + (f" {version}" if re.fullmatch(r"\d+(\.\d+)*", version) else "") + Path(asset["name"]).suffix)
        _download(asset, file, said, stopped)
        if stopped():
            return None
        if build and not _for_build(file, build, folder / "look"):
            file.unlink(missing_ok=True)
            continue
        logger.info(f"Mods: {asset['name']} fetched from {_FROM[name][0]}")
        return file
    raise FetchError("version", f"{name}: none for {build}" if build else name)


def _for_build(archive: Path, build: str, into: Path) -> bool:
    from plunderhub.core.mod_install import unpack
    shutil.rmtree(into, ignore_errors=True)
    into.mkdir(parents=True)
    try:
        unpack(archive, into)
        return any(re.search(rf"_{build}\.dll$", p.name, re.I) for p in into.rglob("*"))
    finally:
        shutil.rmtree(into, ignore_errors=True)


# --- what the player downloads themself ---------------------------------------------------------------

def looks_like(file: str, name: str) -> bool:
    """A file called like what's waited for."""
    plain = lambda t: re.sub(r"[^a-z0-9]+", "", re.sub(r"([a-z])(?=[A-Z])", r"\1 ", t).lower())
    words = [w for w in re.split(r"[^a-z0-9]+", name.lower()) if len(w) > 2]
    return plain(name) in plain(file) or bool(words) and all(w in plain(file) for w in words)
