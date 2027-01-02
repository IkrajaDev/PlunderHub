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
"""Baldur's Gate 3's own mods: .pak files that don't go into the game's
folder but into the player's (AppData/Local/Larian Studios/Baldur's Gate 3/
Mods, in the prefix), and are listed in PlayerProfiles/Public/modsettings.lsx.
One that isn't listed is off - but may still change files, so a mod that's
switched off leaves the folder too.

The ModStore keeps them under Mods/ but doesn't put them in the game's folder:
the game doesn't look there, and its launcher said "Data mismatch" at every
start. fit() brings the player's folder in step with the store. The
list is the game's: only our own entries are put in and taken out, and it's
never made here - a game not started yet hasn't got one.

The .pak format: lslib's PackageFormat.cs (versions 15, 16 and 18)."""

import os
import re
import shutil
import struct
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Tuple

from plunderhub.logging_setup import logger

PAKS = "Mods"               # where a ModStore keeps them
_LOCAL = ("AppData", "Local", "Larian Studios", "Baldur's Gate 3")
_LIST = ("PlayerProfiles", "Public", "modsettings.lsx")
_META = re.compile(r"mods/[^/]+/meta\.lsx", re.I)
_LOOSE = {"generated", "public", "mods", "localization"}        # a loose-file mod's folders, for the game's Data
_MAX_LIST, _MAX_META = 256 * 1024 ** 2, 4 * 1024 ** 2


@dataclass
class Module:
    uuid: str
    name: str
    folder: str
    version: str = "36028797018963968"
    md5: str = ""
    handle: str = "0"
    needs: List[str] = field(default_factory=list)
    called: Dict[str, str] = field(default_factory=dict)        # uuid -> name of those it needs
    script: bool = False                                        # made for the Script Extender


def is_it(game: Path) -> bool:
    folder = _at(Path(game), "bin")
    return any(_at(folder, exe).is_file() for exe in ("bg3.exe", "bg3_dx11.exe", "bg3"))


def native_users(game: Path) -> Optional[List[Path]]:
    """Where the Linux version (the Steam Deck's) keeps the player's files; None for the Windows one."""
    folder = _at(Path(game), "bin")
    if not _at(folder, "bg3").is_file() or _at(folder, "bg3.exe").is_file():
        return None
    shares = [Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"),
              Path.home() / ".var/app/com.valvesoftware.Steam/.local/share"]
    return [s / _LOCAL[2] for s in shares]


def _base(user: Path) -> Path:
    return _at(user, _LOCAL[3]) if user.name == _LOCAL[2] else _at(user, *_LOCAL)


def _at(parent: Path, *names: str) -> Path:
    """The path as it's really spelled there."""
    for name in names:
        try:
            parent = next((c for c in parent.iterdir() if c.name.lower() == name.lower()), parent / name)
        except OSError:
            parent = parent / name
    return parent


# --- reading a .pak ---------------------------------------------------------------------------------

def _lz4(data: bytes, size: int) -> bytes:
    """An LZ4 block. ValueError when it's damaged."""
    out, i, n = bytearray(), 0, len(data)
    try:
        while i < n:
            token = data[i]
            i += 1
            length = token >> 4
            if length == 15:
                while True:
                    length += data[i]
                    i += 1
                    if data[i - 1] != 255:
                        break
            if i + length > n:
                raise ValueError("cut off")
            out += data[i:i + length]
            i += length
            if i >= n:
                break
            back = data[i] | data[i + 1] << 8
            i += 2
            length = (token & 15) + 4
            if length == 19:
                while True:
                    length += data[i]
                    i += 1
                    if data[i - 1] != 255:
                        break
            at = len(out) - back
            if back == 0 or at < 0 or len(out) + length > size:
                raise ValueError("not LZ4")
            if back >= length:
                out += out[at:at + length]
            else:                       # it repeats itself
                out += (bytes(out[at:]) * (length // back + 1))[:length]
    except IndexError:
        raise ValueError("cut off") from None
    if len(out) != size:
        raise ValueError("wrong size")
    return bytes(out)


def _unpacked(data: bytes, method: int, size: int) -> bytes:
    if method == 0:
        return data
    if method == 1:
        return zlib.decompressobj().decompress(data, size)
    if method == 2:
        return _lz4(data, size)
    try:
        from compression import zstd            # Python 3.14
    except ImportError:
        raise ValueError("zstd") from None
    return zstd.decompress(data)


def modules(pak: Path) -> Optional[List[Module]]:
    """_read(), remembered: a large one takes a second, and it's asked again and again."""
    try:
        st = pak.stat()
    except OSError:
        return None
    return _remembered(str(pak), st.st_size, st.st_mtime_ns)


@lru_cache(maxsize=512)
def _remembered(pak: str, _size: int, _time: int) -> Optional[List[Module]]:
    return _read(Path(pak))


def _read(pak: Path) -> Optional[List[Module]]:
    """What a .pak brings; [] for one that only replaces the game's files.
    None when it's no .pak of this game, or a damaged one."""
    try:
        with open(pak, "rb") as f:
            head = f.read(40)
            if head[:4] != b"LSPK":
                return None
            version, offset = struct.unpack_from("<IQ", head, 4)
            if version not in (15, 16, 18):
                return None
            entry = struct.Struct("<256sIHBBII" if version == 18 else "<256sQQQIIII")
            f.seek(offset)
            count, packed = struct.unpack("<II", f.read(8))
            if count * entry.size > _MAX_LIST or packed > _MAX_LIST:
                return None
            listed = _lz4(f.read(packed), count * entry.size)
            found, scripts = [], set()
            for row in entry.iter_unpack(listed):
                name = row[0].split(b"\0", 1)[0].decode("utf-8", "replace").replace("\\", "/")
                if re.fullmatch(r"mods/[^/]+/scriptextender/config\.json", name, re.I):
                    scripts.add(name.split("/")[1].lower())
                if not _META.fullmatch(name):
                    continue
                if version == 18:
                    at, part, flags, on_disk, size = row[1] | row[2] << 32, row[3], row[4], row[5], row[6]
                else:
                    at, on_disk, size, part, flags = row[1:6]
                if part or on_disk > _MAX_META or size > _MAX_META:
                    continue
                f.seek(at)
                module = _module(_unpacked(f.read(on_disk), flags & 15, size or on_disk))
                if module:
                    found.append(module)
            for module in found:
                module.script = module.folder.lower() in scripts
            return found
    except (OSError, ValueError, struct.error, zlib.error) as e:
        logger.info(f"Mods: {pak.name} can't be read: {e}")
        return None
    except Exception as e:  # noqa: BLE001 - zstd's own error, whatever it's called
        logger.info(f"Mods: {pak.name} can't be read: {e!r}")
        return None


def _xml(data: bytes) -> ET.Element:
    if b"<!" in data.replace(b"<!--", b""):        # entities: nothing a mod needs
        raise ValueError("not a plain .lsx")
    try:
        return ET.fromstring(data.strip(b"\0 \r\n\t"))
    except ET.ParseError as e:
        raise ValueError(str(e)) from None


def _values(node: ET.Element) -> Dict[str, str]:
    return {a.get("id", ""): a.get("value", "") for a in node.findall("attribute")}


def _module(data: bytes) -> Optional[Module]:
    root = _xml(data)
    info = next((n for n in root.iter("node") if n.get("id") == "ModuleInfo"), None)
    if info is None:
        return None
    v = _values(info)
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", v.get("UUID", "")) or not v.get("Folder"):
        return None
    version = v.get("Version64", "")
    if not version.isdigit() and v.get("Version", "").isdigit():       # an old one: 4, 4, 8 and 16 bits
        n = int(v["Version"])
        version = str((n >> 28) << 55 | (n >> 24 & 15) << 47 | (n >> 16 & 255) << 31 | n & 65535)
    needs = [_values(d) for top in root.iter("node") if top.get("id") == "Dependencies"
             for d in top.iter("node") if d.get("id") == "ModuleShortDesc"]
    handle = v.get("PublishHandle", "")
    return Module(v["UUID"].lower(), v.get("Name") or v["Folder"], v["Folder"],
                  version if version.isdigit() else Module.version, v.get("MD5", ""),
                  handle if handle.isdigit() else "0", [n["UUID"].lower() for n in needs if n.get("UUID")],
                  {n["UUID"].lower(): n.get("Name") or n.get("Folder", "") for n in needs if n.get("UUID")})


# --- a download ---------------------------------------------------------------------------------------

def sort(files: Dict[str, Path]) -> Optional[Dict[str, Path]]:
    """An archive's files -> their places: .pak files under PAKS, loose ones in
    the game. None when it holds nothing of this game's own ways."""
    out = {}
    for path, src in files.items():
        parts = path.split("/")
        low = [p.lower() for p in parts[:-1]]
        known = next((i for i, p in enumerate(low) if p in ("data", "bin")), None)
        if known is not None:
            out["/".join([low[known].replace("data", "Data"), *parts[known + 1:]])] = src
        elif path.lower().endswith(".pak"):
            out[f"{PAKS}/{parts[-1]}"] = src
        elif "nativemods" in low:
            out["/".join(["bin", "NativeMods", *parts[low.index("nativemods") + 1:]])] = src
        elif (i := next((i for i, p in enumerate(low) if p in _LOOSE), None)) is not None:
            out["/".join(["Data", *parts[i:]])] = src
    return out or None


def versions(files: Dict[str, Path]) -> List[List[str]]:
    """The .pak files that are the same mod in several versions: one of each is to be picked."""
    same: Dict[Tuple[str, ...], List[str]] = {}
    for path, src in files.items():
        if path.lower().endswith(".pak"):
            ids = tuple(sorted(m.uuid for m in modules(src) or ()))
            if ids:
                same.setdefault(ids, []).append(path)
    return [sorted(paths) for paths in same.values() if len(paths) > 1]


def question(files: Dict[str, Path], sets: List[List[str]]) -> bytes:
    """versions() as a FOMOD page, for the window that asks those."""
    config = ET.Element("config")
    ET.SubElement(config, "moduleName").text = modules(files[sets[0][0]])[0].name
    asked = {p for s in sets for p in s}
    first = ET.SubElement(config, "requiredInstallFiles")
    for path in files:
        if path not in asked:
            ET.SubElement(first, "file", source=path, destination=path)
    steps = ET.SubElement(config, "installSteps", order="Explicit")
    groups = ET.SubElement(ET.SubElement(steps, "installStep", name=""), "optionalFileGroups", order="Explicit")
    for paths in sets:
        start = os.path.commonpath([os.path.dirname(p) for p in paths]) if all("/" in p for p in paths) else ""
        group = ET.SubElement(groups, "group", name=modules(files[paths[0]])[0].name, type="SelectExactlyOne")
        plugins = ET.SubElement(group, "plugins", order="Explicit")
        for path in paths:
            plugin = ET.SubElement(plugins, "plugin", name=path[len(start):].lstrip("/")[:-4].replace("/", " - "))
            ET.SubElement(plugin, "description").text = ""
            ET.SubElement(ET.SubElement(plugin, "files"), "file", source=path, destination=path)
            ET.SubElement(ET.SubElement(plugin, "typeDescriptor"), "type", name="Optional")
    return ET.tostring(config, encoding="utf-8", xml_declaration=True)


# --- the player's folder --------------------------------------------------------------------------------

def paks(mods) -> List[str]:
    return paks_of(rel for m in mods for rel in m.files)


def paks_of(rels) -> List[str]:
    return [rel for rel in rels if rel.lower().startswith(PAKS.lower() + "/") and rel.lower().endswith(".pak")]


def has_list(users: List[Path]) -> bool:
    return any(_at(_base(u), *_LIST).is_file() for u in users)


def known_modules(store) -> List[str]:
    """The mods the game's own list has, ours or not - of the prefix fit() was last told of."""
    return [u for u in store.told.get("listed", [])]


def strangers(store, users: List[Path]) -> Tuple[Dict[str, List[str]], List[str]]:
    """The .pak mods in the player's folder that we didn't put there: ({name: [path]}, the names not switched on)."""
    ours, out, off = {p.lower() for p in store.told.get("paks", [])}, {}, []
    for user in users:
        base = _base(user)
        try:
            listed = _at(base, *_LIST).read_text(encoding="utf-8", errors="replace").lower()
            there = sorted(p for p in _at(base, "Mods").iterdir() if p.suffix.lower() == ".pak" and p.is_file())
        except OSError:
            continue
        for pak in there:
            if pak.name.lower() in ours:
                continue
            mods = modules(pak) or []
            name = mods[0].name if mods else pak.stem
            name = name if name not in out else pak.stem
            out.setdefault(name, []).append(str(pak))
            if mods and not any(m.uuid in listed for m in mods):
                off.append(name)
    return out, off


def adopt(store, name: str, files: List[str]):
    """One of strangers() becomes one of ours, as it lies there."""
    lies = {f"{PAKS}/{PurePosixPath(f).name}": Path(f) for f in files}
    mod = store.adopt(name, lies, lies)
    told = store.told
    store.keep_told({**told, "paks": sorted({*told.get("paks", []), *(PurePosixPath(f).name for f in files)}),
                     "modules": list(dict.fromkeys([*told.get("modules", []), *(m.uuid for f in files for m in modules(Path(f)) or ())]))})
    return mod


def fit(store, users: List[Path], on, told: Dict[str, List[str]]) -> Dict[str, List[str]]:
    """The player's folders as the mods that are on need them; returns what's
    ours there now. OSError when it couldn't be done."""
    from plunderhub.core.mod_install import _clone, _put
    store.bring_out()
    ours, listed = set(told.get("paks", [])), set(told.get("modules", []))
    want: Dict[str, Tuple[Path, List[Module]]] = {}
    for mod in on:
        for rel in paks([mod]):
            src = store.home / mod.id / rel
            want.pop(PurePosixPath(rel).name, None)
            want[PurePosixPath(rel).name] = (src, modules(src) or [])
    # the same mod twice (an older version of it): only the one that came last
    owner = {m.uuid: name for name, (_src, mods) in want.items() for m in mods}
    want = {name: (src, mods) for name, (src, mods) in want.items() if not mods or any(owner[m.uuid] == name for m in mods)}
    entries = {m.uuid: m for name, (_src, mods) in want.items() for m in mods if owner[m.uuid] == name}
    kept = store.home / "player"                # files that lay there under the same name before
    mine: List[str] = []
    seen: List[str] = []
    for user in users:
        base = _base(user)
        settings = _at(base, *_LIST)
        if not settings.is_file():
            continue
        folder = _at(base, "Mods")
        for name in want:
            at = _at(folder, name)
            if name not in ours and at.is_file():
                _clone(at, kept / name)
        store.keep_told({**told, "paks": sorted(ours | set(want)), "modules": [*told.get("modules", []), *(u for u in entries if u not in listed)]})
        folder.mkdir(parents=True, exist_ok=True)
        for name, (src, _mods) in want.items():
            at, new = _at(folder, name), src.stat()
            try:
                old = at.stat()
                same = old.st_size == new.st_size and abs(old.st_mtime - new.st_mtime) < 2
            except OSError:
                same = False
            if not same:
                _put(src, at)
        for name in ours - set(want):
            at = _at(folder, name)
            if (kept / name).is_file():
                _put(kept / name, at)
            else:
                at.unlink(missing_ok=True)
        mine = _enlist(settings, entries, told.get("modules", []))
        seen = re.findall(r'id="UUID"[^>]*value="([^"]+)"', settings.read_text(encoding="utf-8", errors="replace").lower().replace('id="uuid"', 'id="UUID"'))
    for name in ours - set(want):
        (kept / name).unlink(missing_ok=True)
    return {"paks": sorted(want), "modules": mine, "listed": seen}


def _enlist(path: Path, want: Dict[str, Module], were: List[str]) -> List[str]:
    """The game's list of mods; returns the entries that are ours."""
    raw, ours = path.read_bytes(), set(were)
    try:
        root = _xml(raw.lstrip(b"\xef\xbb\xbf"))
        mods = next(n for n in root.iter("node") if n.get("id") == "Mods")
    except (ValueError, StopIteration) as e:
        raise OSError(f"{path.name} can't be read: {e}") from None
    children = mods.find("children")
    if children is None:
        children = ET.SubElement(mods, "children")
    uuid = lambda node: _values(node).get("UUID", "").lower()
    have = {uuid(n): n for n in children.findall("node")}
    kind = next((a.get("type") for n in have.values() for a in n.findall("attribute") if a.get("id") == "UUID"), "guid")
    handles = not have or any("PublishHandle" in _values(n) for n in have.values())
    before = ET.tostring(root)
    for u in ours - set(want):
        if u in have:
            children.remove(have.pop(u))

    def entry(m: Module) -> ET.Element:
        node = ET.Element("node", id="ModuleShortDesc")
        for key, type_, value in (("Folder", "LSString", m.folder), ("MD5", "LSString", m.md5), ("Name", "LSString", m.name),
                                  ("PublishHandle", "uint64", m.handle), ("UUID", kind, m.uuid), ("Version64", "int64", m.version)):
            if key != "PublishHandle" or handles:
                ET.SubElement(node, "attribute", id=key, type=type_, value=value)
        return node

    mine = [u for u in want if u in ours or u not in have]
    for u in mine:
        new = entry(want[u])
        if u not in have:
            children.append(new)
        elif _values(have[u]) != _values(new):
            children[list(children).index(have[u])] = new
        else:
            new = have[u]
        have[u] = new
    if [u for u in mine if u in ours] != [u for u in were if u in mine]:        # another mod is to win now
        rows = [i for i, n in enumerate(children) if uuid(n) in mine]
        for i, u in zip(rows, mine):
            children[i] = have[u]
    # a mod comes after those it needs; the player's own order stays otherwise
    place = {uuid(n): i for i, n in enumerate(children)}
    if any(place.get(d, -1) > place[u] for u in mine for d in want[u].needs):
        done: List[str] = []

        def put(u: str, above: Tuple[str, ...] = ()) -> None:
            if u in done or u in above or u not in mine:
                return
            for d in want[u].needs:
                put(d, (*above, u))
            done.append(u)
        for u in sorted(mine, key=place.get):
            put(u)
        for u in done:
            children.remove(have[u])
            children.append(have[u])
    order = next((n for n in root.iter("node") if n.get("id") == "ModOrder"), None)     # before Patch 7
    if order is not None:
        listed = order.find("children")
        if listed is None:
            listed = ET.SubElement(order, "children")
        for n in listed.findall("node"):
            if uuid(n) in ours | set(mine):
                listed.remove(n)
        for u in [uuid(n) for n in children if uuid(n) in mine]:
            ET.SubElement(ET.SubElement(listed, "node", id="Module"), "attribute", id="UUID", type=kind, value=u)
    if ET.tostring(root) != before:
        ET.indent(root, "    ")
        part = path.with_name(path.name + ".ph-part")
        try:
            part.write_bytes(b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8") + b"\n")
            shutil.copymode(path, part)         # some players make it read-only
            os.replace(part, path)
        finally:
            part.unlink(missing_ok=True)
    return mine
