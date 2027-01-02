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
"""Mods that were in a game before PlunderHub's Mods tab: put in by hand or
by another program. The store's own list of the game's files, kept on this
computer, tells what isn't the game's:
  Steam  depotcache/<depot>_<manifest>.manifest, for every installed depot
  Epic   legendary's manifests/<app>_..._<version>.manifest
  GOG    goggame-<id>.hashdb in the game's folder
Without one (a game from elsewhere) only folders that nothing but mods use
are looked at. Nothing is written here: a found mod becomes one of ours
(ModStore.adopt) when the player first switches it off or takes it out."""

import hashlib
import json
import os
import re
import struct
import zipfile
import zlib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Optional, Tuple

from plunderhub.logging_setup import logger

Sum = Tuple[Optional[int], str, str]        # size, "sha1" | "md5", hex


@dataclass
class Found:
    mods: Dict[str, List[str]] = field(default_factory=dict)     # name -> its files, as paths in the game
    changed: List[str] = field(default_factory=list)             # the game's own files that were written over
    off: List[str] = field(default_factory=list)                 # names of mods the game has but doesn't load


# --- the stores' lists -------------------------------------------------------------------------------

def _varint(b: bytes, i: int) -> Tuple[int, int]:
    value = shift = 0
    while True:
        c = b[i]
        i += 1
        value |= (c & 127) << shift
        shift += 7
        if c < 128:
            return value, i


def _fields(b: bytes):
    i = 0
    while i < len(b):
        key, i = _varint(b, i)
        kind = key & 7
        if kind == 0:
            value, i = _varint(b, i)
        elif kind == 2:
            n, i = _varint(b, i)
            value, i = b[i:i + n], i + n
        elif kind in (1, 5):
            n = 8 if kind == 1 else 4
            value, i = b[i:i + n], i + n
        else:
            raise ValueError("not a protobuf message")
        yield key >> 3, value


def _steam_manifest(path: Path) -> Dict[str, Sum]:
    """ContentManifestPayload: mappings (1) of filename 1, size 2, flags 3, sha_content 5."""
    b, i, out = path.read_bytes(), 0, {}
    while i + 8 <= len(b):
        magic, n = struct.unpack_from("<II", b, i)
        part, i = b[i + 8:i + 8 + n], i + 8 + n
        if magic == 0x1F4812BE and any(k == 4 and v for k, v in _fields(part)):
            raise ValueError("the names are encrypted")
        if magic != 0x71F617D0:
            continue
        for key, entry in _fields(part):
            if key != 1:
                continue
            f = {}
            for k, v in _fields(entry):
                if k == 6:
                    break               # the chunks: not needed, and most of it
                f[k] = v
            flags = f.get(3, 0)
            if flags & 64:
                continue                # a folder
            name = f[1].decode("utf-8", "replace").rstrip("\0").replace("\\", "/")
            # 1, 2: settings the player may change
            out[name] = (None, "", "") if flags & 3 else (f.get(2, 0), "sha1", f.get(5, b"").hex())
    return out


def _steam_list(game_dir: Path) -> Optional[Dict[str, Sum]]:
    from plunderhub.core.steam_heroic import steam_roots
    for acf in game_dir.parent.parent.glob("appmanifest_*.acf"):
        text = acf.read_text(encoding="utf-8", errors="replace")
        folder = re.search(r'"installdir"\s+"([^"]*)"', text)
        if not folder or folder[1].lower() != game_dir.name.lower():
            continue
        block = re.search(r'"InstalledDepots"\s*\{((?:[^{}]|\{[^{}]*\})*)\}', text)
        depots = re.findall(r'"(\d+)"\s*\{[^{}]*?"manifest"\s+"(\d+)"', block[1]) if block else []
        out: Dict[str, Sum] = {}
        for depot, manifest in depots:
            at = next((p for r in steam_roots() for p in (r / "depotcache" / f"{depot}_{manifest}.manifest",) if p.is_file()),
                      None)
            if at is None:
                return None             # not the whole list: the game's own files would look like mods
            out.update(_steam_manifest(at))
        return out or None
    return None


def _gog_list(game_dir: Path) -> Optional[Dict[str, Sum]]:
    """A zip with one file: 12 bytes (version, 1, count), then records of the
    path, padded with zeros, and its MD5 at the end."""
    out: Dict[str, Sum] = {}
    for path in game_dir.glob("goggame-*.hashdb"):
        with zipfile.ZipFile(path) as z:
            b = z.read(z.infolist()[0])
        count = struct.unpack_from("<I", b, 8)[0]
        if not count:
            continue
        size, rest = divmod(len(b) - 12, count)
        if rest or size < 64:
            raise ValueError(f"{path.name}: records of an unknown size")
        for i in range(12, len(b), size):
            rec = b[i:i + size]
            name = rec[:rec.index(0)].decode("utf-8", "replace").replace("\\", "/")
            md5 = re.search(rb"[0-9a-fA-F]{32}", rec[len(name):])
            out[name] = (None, "md5", md5[0].decode().lower()) if md5 else (None, "", "")
    return out or None


def _epic_list(manifest: Path) -> Dict[str, Sum]:
    """legendary/models/manifest.py: header, then meta, chunks and files, each with its length first."""
    b = manifest.read_bytes()
    if b[:1] == b"{":
        return {f["Filename"]: (None, "", "") for f in json.loads(b)["FileManifestList"]}
    magic, head = struct.unpack_from("<II", b)
    if magic != 0x44BEC00C:
        raise ValueError("not an Epic manifest")
    d = zlib.decompress(b[head:]) if b[36] & 1 else b[head:]
    i = struct.unpack_from("<I", d)[0]
    i += struct.unpack_from("<I", d, i)[0]
    _size, _version, count = struct.unpack_from("<IBI", d, i)
    i += 9

    def text(i):
        n = struct.unpack_from("<i", d, i)[0]
        i += 4
        if n < 0:
            return d[i:i - 2 * n].decode("utf-16-le").rstrip("\0"), i - 2 * n
        return d[i:i + n].decode("utf-8", "replace").rstrip("\0"), i + n
    names = []
    for _n in range(count):
        name, i = text(i)
        names.append(name.replace("\\", "/"))
    for _n in range(count):
        _link, i = text(i)
    return {name: (None, "sha1", d[i + 20 * n:i + 20 * n + 20].hex()) for n, name in enumerate(names)}


def _epic_manifest(game) -> Optional[Path]:
    from plunderhub.core.steam_heroic import heroic_roots
    ident = game.uid.rsplit(":", 1)[-1]
    for path in heroic_roots():
        if path.parent.name != "legendary":
            continue
        entry = json.loads(path.read_text(encoding="utf-8")).get(ident)
        if entry:
            # legendary names it <app>_<platform>_<version>.manifest, the version cleaned up; one is kept per version
            clean = re.sub(r"[^\w.\-]+", "", str(entry.get("version") or ""))
            hits = [p for p in (path.parent / "manifests").glob("*.manifest") if p.name.startswith(ident + "_")]
            return next((p for p in hits if clean and p.stem.endswith("_" + clean)), None) or \
                (hits[0] if len(hits) == 1 else None)
    return None


def official(game, game_dir: Path) -> Optional[Dict[str, Sum]]:
    """The game's own files as its store lists them, by lower-case path; None when there's no whole list."""
    try:
        if game.uid.startswith("steam:"):
            got = _steam_list(game_dir)
        else:
            epic = _epic_manifest(game) if game.launcher == "Heroic" else None
            got = _epic_list(epic) if epic else _gog_list(game_dir)
    except (OSError, ValueError, KeyError, IndexError, struct.error, zlib.error, zipfile.BadZipFile) as e:
        logger.info(f"Mods: {game.title}: the store's list of files can't be read: {e}")
        return None
    return {k.lower(): v for k, v in got.items()} if got else None


# --- what isn't the game's ---------------------------------------------------------------------------

# a folder whose every entry is a mod; the first group is where the entry's name starts.
# sure: nothing but mods uses it, so it counts without the store's list too
_PLACES = [(re.compile(p, re.I), sure) for p, sure in (
    (r"bepinex/(?:plugins|patchers)/", True),
    (r"(?:[^/]+/)*content/paks/(?:~\w*|logicmods)/", True),
    (r"(?:[^/]+/)*binaries/win(?:64|gdk)/(?:ue4ss/)?mods/", True),
    (r"archive/pc/mod/", True),
    (r"r6/(?:scripts|tweaks)/", True),
    (r"red4ext/plugins/", True),
    (r"bin/x64/plugins/cyber_engine_tweaks/mods/", True),
    (r"mods/(?=mod[^/]*/content/)", True),              # The Witcher 3
    (r"(?:mods|dlc|plugins|userdata/mods)/", False),
    (r"data/(?=[^/]+\.(?:esp|esm|esl|bsa|ba2)$)", False),
)]
# programs that load mods: their files anywhere, one entry
_LOADERS = (
    ("BepInEx", r"bepinex/core/|doorstop_config\.ini$|\.doorstop_version$|(?:winhttp\.dll|changelog\.txt)$", "bepinex/core/"),
    ("MelonLoader", r"melonloader/|(?:version|dobby)\.dll$|notice\.txt$", "melonloader/"),
    ("UE4SS", r"(?:.+/)?binaries/win(?:64|gdk)/(?:ue4ss|dwmapi\.dll$|xinput1_3\.dll$)", "ue4ss"),
    ("RED4ext", r"red4ext/(?!plugins/)|bin/x64/winmm\.dll$", "red4ext/"),
    ("Cyber Engine Tweaks", r"bin/x64/(?:version\.dll$|global\.ini$|license$|plugins/cyber_engine_tweaks)", "cyber_engine_tweaks"),
    ("ReShade", r"(?:.+/)?(?:reshade|(?:dxgi|d3d9|d3d11|d3d12|opengl32)\.dll$)", "reshade"),
)
# what games and loaders write by themselves, and the stores' own extras
_NOISE = re.compile(r"(^|/)(logs?|crashes|crashdumps?|saved?|saves|savegames?|screenshots?|cache|shadercache|_commonredist|"
                    r"__support|\.egstore|directx|redist(ributables)?)/|(^|/)(goggame-|gog\.ico|goglog|unins\d|support\.ico|"
                    r"installscript|steam_appid|desktop\.ini|thumbs\.db|\.ds_store|vortex\.)|"
                    r"\.(log|dmp|mdmp|tmp|bak|old|lnk|url|vdf|msi|part|crdownload|upipelinecache)$|^bepinex/(cache|config)/", re.I)
# a loose file of these kinds that the store doesn't know is somebody's work
_LOOSE = re.compile(r"\.(pak|utoc|ucas|asi|archive|bundle|esp|esm|esl|bsa|ba2|assets|resource|locres|pck|rpa|vpk|wad|w3strings|"
                    r"forge|dll|xdelta|unity3d)$", re.I)
# settings a game writes over by itself
_SETTINGS = re.compile(r"\.(ini|cfg|conf|config|log|settings|sav|dat|db|vdf|info|id)$|^goggame-|(^|/)(launcher|metadata\.store$)", re.I)


def _name(path: str, start: int) -> str:
    """The entry's own name; a file's without its ending, so a .pak / .utoc / .ucas are one."""
    first, _slash, rest = path[start:].partition("/")
    return first if rest else PurePosixPath(first).stem


def _group(extra: List[str], listed: bool) -> Dict[str, List[str]]:
    mods: Dict[str, List[str]] = {}
    low = {p: p.lower() for p in extra}
    here = [(name, re.compile(pattern), ) for name, pattern, mark in _LOADERS if any(mark in x for x in low.values())]
    for path in extra:
        if _NOISE.search(path):
            continue
        place = next((m for rx, sure in _PLACES if (sure or listed) for m in (rx.match(path),) if m), None)
        if place:
            mods.setdefault(_name(path, place.end()), []).append(path)
            continue
        loader = next((name for name, rx in here if rx.match(low[path])), None)
        if loader:
            mods.setdefault(loader, []).append(path)
        elif listed and _LOOSE.search(path):
            mods.setdefault(PurePosixPath(path).stem, []).append(path)
    # a mod that is no more than a text file or a picture: a note the game or its player left there
    return {n: sorted(f) for n, f in mods.items()
            if n and not all(x.lower().endswith((".txt", ".md", ".png", ".jpg", ".html", ".pdf")) for x in f)}


HASH_AT_MOST = 400 * 1024 * 1024
_known_sums: Dict[Tuple[str, int, int, str], str] = {}


def _sum(path: Path, st: os.stat_result, kind: str) -> str:
    key = (str(path), st.st_size, st.st_mtime_ns, kind)
    if key not in _known_sums:
        h = hashlib.new(kind, usedforsecurity=False)
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        _known_sums[key] = h.hexdigest()
    return _known_sums[key]


def _written_over(game_dir: Path, have: Dict[str, os.stat_result], own: Dict[str, Sum]) -> List[str]:
    """The store's files that aren't as it put them: another size, or - only for
    files written at another time than most, smallest first - another checksum."""
    hours = Counter(int(st.st_mtime // 3600) for path, st in have.items() if path.lower() in own)
    usual = {h + n for h, count in hours.items() if count >= sum(hours.values()) * 0.25 for n in (-1, 0, 1)}
    out, look = [], []
    for path, st in have.items():
        size, kind, want = own.get(path.lower(), (None, "", ""))
        if not kind or _SETTINGS.search(path):
            continue
        if size is not None and size != st.st_size:
            out.append(path)
        elif int(st.st_mtime // 3600) not in usual:
            look.append((st.st_size, path, kind, want))
    left = HASH_AT_MOST
    for size, path, kind, want in sorted(look):
        left -= size
        if left < 0:
            break
        try:
            if _sum(game_dir / path, have[path], kind) != want:
                out.append(path)
        except OSError:
            pass
    return sorted(out)


def find(game, game_dir: Path, ours: Iterable[str] = (), changed: bool = True) -> Found:
    """changed: look for the game's own files written over too. ours: the files the Mods tab put in, or keeps. Seconds on a big game: off the GTK thread."""
    skip = {p.lower() for p in ours}
    have: Dict[str, os.stat_result] = {}
    for here, dirs, files in os.walk(game_dir):
        rel = os.path.relpath(here, game_dir).replace(os.sep, "/")
        rel = "" if rel == "." else rel + "/"
        for f in files:
            try:
                if (rel + f).lower() not in skip:
                    have[rel + f] = os.stat(os.path.join(here, f))
            except OSError:
                pass
    own = official(game, game_dir)
    if own is not None and sum(p.lower() in own for p in have) < len(own) * 0.5:
        own = None                      # another version's list, or the game is half there
    extra = [p for p in have if own is None or p.lower() not in own]
    return Found(_group(extra, own is not None), _written_over(game_dir, have, own) if own and changed else [])
