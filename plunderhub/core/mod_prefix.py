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
"""What a mod needs besides its files: the game's own Windows told of it.

- A DLL put in beside the game (BepInEx's winhttp.dll, an .asi loader's
  dinput8.dll...): Wine takes its own of that name, until the prefix's
  registry says "native first" - what BepInEx's guide has one do in winecfg.
- Bethesda's games load the plugins (.esp, .esm, .esl) their plugins.txt
  lists; Fallout 4 and Starfield take loose files only when an .ini says so.
  (Folder names as libloadorder, LOOT's library, has them.)

fit() makes the prefix match the mods that are on. It's run after every
change and before every start, so a prefix made later gets it too. Only what
it wrote itself is ever taken out again: ModStore.told remembers that."""

import os
import re
import struct
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Tuple

from plunderhub.core import bg3, mod_known, mod_registry
from plunderhub.core.mod_install import PROXY_DLLS, ModStore
from plunderhub.logging_setup import logger

_PLUGINS = (".esp", ".esm", ".esl")
_OVERRIDES = "[Software\\\\Wine\\\\DllOverrides]"
# DXVK's and vkd3d's own: Proton sets these itself
_PROTONS = {"dxgi", "d3d8", "d3d9", "d3d10", "d3d11", "d3d12"}


def bethesda(game: Path) -> Optional[Tuple[str, bool, str]]:
    """(its folder in AppData/Local, whether "*" marks an active plugin, the
    .ini that allows loose files - "" where none is needed)."""
    try:
        here = {p.name.lower() for p in game.iterdir()}
    except OSError:
        return None
    gog, epic = "galaxy64.dll" in here, "eossdk-win64-shipping.dll" in here
    if "skyrimse.exe" in here:
        return "Skyrim Special Edition" + (" GOG" if gog else " EPIC" if epic else ""), True, ""
    if "fallout4.exe" in here:
        return "Fallout4" + (" EPIC" if epic else ""), True, "Fallout4Custom.ini"
    if "starfield.exe" in here:
        return "Starfield", True, "StarfieldCustom.ini"
    if "tesv.exe" in here:
        return "Skyrim", False, ""
    if "falloutnv.exe" in here:
        return "FalloutNV" + ("_Epic" if "eossdk-win32-shipping.dll" in here else ""), False, ""
    if "fallout3.exe" in here or "fallout3ng.exe" in here:
        return "Fallout3", False, ""
    if "oblivion.exe" in here:
        return "Oblivion", False, ""
    return None


def _write(path: Path, data: bytes) -> None:
    part = path.with_name(path.name + ".ph-part")
    try:
        part.write_bytes(data)
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


def _overrides(prefix: Path, want: List[str], ours: List[str]) -> List[str]:
    """The registry's DLL overrides; returns those that are ours now."""
    reg = prefix / "user.reg"
    text = reg.read_bytes().decode("latin-1")
    nl = "\r\n" if "\r\n" in text[:200] else "\n"
    m = re.search(r"^" + re.escape(_OVERRIDES) + r"[^\n]*\n(?:(?!\[)[^\n]*\n?)*", text, re.M)
    block = m[0] if m else f"{nl}{_OVERRIDES} 0{nl}"
    lines = block.rstrip().splitlines()
    have = {k[1].lower(): i for i, line in enumerate(lines) if (k := re.match(r'"\*?([^"]+)"=', line))}
    mine = []
    for dll in want:
        if dll not in have:
            lines.append(f'"{dll}"="native,builtin"')
            mine.append(dll)
        elif dll in ours:
            mine.append(dll)
    gone = {f'"{d}"="native,builtin"' for d in ours if d not in want}
    lines = [line for line in lines if line not in gone]
    new = nl.join(lines) + nl * 2
    if m is None and not mine:
        return mine
    done = text[:m.start()] + new + text[m.end():] if m else text.rstrip() + nl + new
    if [x for x in new.split(nl) if x] != [x for x in block.splitlines() if x]:
        _write(reg, done.encode("latin-1"))
    return mine


def _users(prefix: Path) -> List[Path]:
    users = prefix / "drive_c/users"
    if (users / "steamuser").is_dir():
        return [users / "steamuser"]
    try:
        return [u for u in users.iterdir() if u.is_dir() and u.name.lower() != "public"]
    except OSError:
        return []


def strangers(store: ModStore, prefix: Optional[str]) -> Tuple[Dict[str, List[str]], List[str]]:
    """Mods the player put outside the game's folder by hand."""
    if not bg3.is_it(store.game):
        return {}, []
    return bg3.strangers(store, bg3.native_users(store.game) or (_users(Path(prefix)) if prefix else []))


def _real(parent: Path, name: str) -> Path:
    """The child as it's really spelled there."""
    try:
        return next((c for c in parent.iterdir() if c.name.lower() == name.lower()), parent / name)
    except OSError:
        return parent / name


def _by_age(store: ModStore, on) -> None:
    """Oblivion, Fallout 3, New Vegas and Morrowind load plugins by the files' dates."""
    here = {p.name.lower() for p in store.game.iterdir()}
    if not here & {"oblivion.exe", "fallout3.exe", "fallout3ng.exe", "falloutnv.exe", "morrowind.exe"}:
        return
    found = {PurePosixPath(rel).name: (store.home / m.id / rel, rel) for m in on for rel in m.files
             if re.fullmatch(r"data( files)?/[^/]+\.es[pm]", rel, re.I)}
    if len(found) > 1:
        store.retime([found[name][1] for name in by_masters({n: p for n, (p, _r) in found.items()})])


def _morrowind(store: ModStore, on, ours: List[str]) -> List[str]:
    """Morrowind.ini names the plugins and archives that are on; returns ours."""
    want = [PurePosixPath(rel).name for m in on for rel in m.files if re.fullmatch(r"data files/[^/]+\.(es[pm]|bsa)", rel, re.I)]
    at = _real(store.game, "Morrowind.ini")
    if not at.is_file() or not want and not ours:
        return []
    want = list(dict.fromkeys(want))
    text = at.read_bytes().decode("latin-1")      # whatever its code page, nothing is lost
    mine: List[str] = []
    for head, key, ends in (("Game Files", "GameFile", (".esp", ".esm")), ("Archives", "Archive ", (".bsa",))):
        block = re.search(rf"^\[{head}\][^\n]*\n(?:(?!\[)[^\n]*(?:\n|$))*", text, re.M | re.I)
        whole = block[0] if block else f"[{head}]\r\n"
        names = re.findall(rf"^{key}\d+=([^\r\n]*)", whole, re.M | re.I)
        new = [n for n in names if n not in ours or n in want]
        for n in want:
            if n.lower().endswith(ends):
                if n.lower() not in {x.lower() for x in new}:
                    new.append(n)
                    mine.append(n)
                elif n in ours:
                    mine.append(n)
        if new == names:
            continue
        rest = [line for line in whole.splitlines()[1:] if not re.match(rf"{key}\d+=", line, re.I)]
        made = "\r\n".join([whole.splitlines()[0], *(f"{key}{i}={n}" for i, n in enumerate(new)), *(r for r in rest if r.strip())]) + "\r\n\r\n"
        text = text[:block.start()] + made + text[block.end():] if block else text.rstrip() + "\r\n\r\n" + made
    if text.encode("latin-1", "replace") != at.read_bytes():
        _write(at, text.encode("latin-1", "replace"))
    return mine


def masters(plugin: Path) -> Tuple[List[str], bool]:
    """(the plugins it needs loaded before it, it's a master itself)."""
    try:
        with open(plugin, "rb") as f:
            head = f.read(24)
            if head[:4] == b"TES3":             # Morrowind: longer sizes
                data, at, out = head[16:] + f.read(min(struct.unpack_from("<I", head, 4)[0], 1 << 20)), 0, []
                while at + 8 <= len(data) and data[at:at + 4] in (b"HEDR", b"MAST", b"DATA"):
                    n = struct.unpack_from("<I", data, at + 4)[0]
                    if data[at:at + 4] == b"MAST":
                        out.append(data[at + 8:at + 8 + n].rstrip(b"\0").decode("cp1252", "replace"))
                    at += 8 + n
                return out, plugin.suffix.lower() == ".esm"
            if head[:4] != b"TES4":
                return [], False
            size, flags = struct.unpack_from("<II", head, 4)
            data = f.read(min(size, 1 << 20) + 4)
    except (OSError, struct.error):
        return [], False
    at = next((i for i in (0,) if data[i:i + 4] == b"HEDR"), None)
    if at is None:                              # Oblivion's header is four bytes shorter
        data, at = head[20:] + data, 0
    out = []
    while at + 6 <= len(data) and len(out) < 255:
        kind, n = data[at:at + 4], struct.unpack_from("<H", data, at + 4)[0]
        if kind == b"MAST":
            out.append(data[at + 6:at + 6 + n].rstrip(b"\0").decode("cp1252", "replace"))
        elif not kind.isalnum():
            break
        at += 6 + n
    return out, bool(flags & 1) or plugin.suffix.lower() in (".esm", ".esl")


def by_masters(plugins: Dict[str, Path]) -> List[str]:
    """In the mods' order, but masters first and each after those it needs."""
    about = {name: masters(path) for name, path in plugins.items()}
    real = {name.lower(): name for name in plugins}
    out: List[str] = []

    def put(name: str, above: Tuple[str, ...] = ()) -> None:
        if name in out or name in above:
            return
        for need in about[name][0]:
            if need.lower() in real:
                put(real[need.lower()], (*above, name))
        out.append(name)
    for name in sorted(plugins, key=lambda n: not about[n][1]):
        put(name)
    return out


def _plugins(game: Path, local: Path, star: bool, want: List[str], ours: List[str]) -> List[str]:
    listed = _real(local, "plugins.txt")
    try:
        text = listed.read_bytes().decode("cp1252", "replace")
    except FileNotFoundError:
        if not want:
            return []
        text = ""
        if not star:            # the old games take this as the whole list: their own stay on it
            text = "\r\n".join(sorted((p.name for p in _real(game, "Data").iterdir() if p.suffix.lower() == ".esm"
                                       and p.name not in want), key=lambda n: (n.lower() not in _MASTERS, n.lower())))
    lines = text.splitlines()
    plain = lambda line: line.strip().lstrip("*").lower()
    have = {plain(line) for line in lines if not line.startswith("#")}
    mine = [p for p in want if p in ours or p.lower() not in have]
    lines = [line for line in lines if plain(line) not in {p.lower() for p in ours if p not in want}]
    if [p for p in want if p in ours] != [p for p in ours if p in want]:      # another mod is to win now
        at = [i for i, line in enumerate(lines) if plain(line) in {p.lower() for p in mine}]
        marked = {plain(lines[i]): lines[i] for i in at}
        for i, name in zip(at, [p.lower() for p in mine if p.lower() in marked]):
            lines[i] = marked[name]
    lines += [("*" if star else "") + p for p in want if p.lower() not in have]
    new = "\r\n".join(lines) + "\r\n" if lines else ""
    if new != text:
        local.mkdir(parents=True, exist_ok=True)
        _write(listed, new.encode("cp1252", "replace"))
    return mine


_MASTERS = {"oblivion.esm", "fallout3.esm", "falloutnv.esm", "skyrim.esm"}


def _loose_files(user: Path, folder: str, ini: str) -> None:
    docs = _real(_real(user, "Documents"), "My Games") / folder
    at = _real(docs, ini)
    try:
        text = at.read_bytes().decode("cp1252", "replace")
    except FileNotFoundError:
        text = ""
    todo = [line for key, line in (("binvalidateolderfiles", "bInvalidateOlderFiles=1"),
                                   ("sresourcedatadirsfinal", "sResourceDataDirsFinal="))
            if not re.search(rf"^\s*{key}\s*=", text, re.M | re.I)]
    if not todo:
        return
    head = re.search(r"^\[Archive\][^\n]*\n?", text, re.M | re.I)
    add = "\r\n".join(todo) + "\r\n"
    if head:
        text = text[:head.end()].rstrip("\r\n") + "\r\n" + add + text[head.end():]
    else:
        text = (text.rstrip() + "\r\n\r\n" if text.strip() else "") + "[Archive]\r\n" + add
    docs.mkdir(parents=True, exist_ok=True)
    _write(at, text.encode("cp1252", "replace"))


def _wanted(store: ModStore) -> Tuple[List[str], List[str], Optional[Tuple[str, bool, str]], bool]:
    """(DLLs, plugins, bethesda(), loose files in Data) of the mods that are on."""
    on = [m for m in store.load() if m.on]
    dlls = sorted({d for m in on for d in m.dlls} - _PROTONS)
    kind = bethesda(store.game)
    plugins = []
    if kind:
        plugins = by_masters({p.name: store.home / m.id / rel for m in on for rel in m.files for p in [PurePosixPath(rel)]
                              if len(p.parts) == 2 and p.parts[0].lower() == "data" and p.suffix.lower() in _PLUGINS})
    return dlls, plugins, kind, bool(kind and kind[2]) and any(p.lower().startswith("data/") for m in on for p in m.files)


def waits_for_prefix(store: ModStore, prefix: Optional[str]) -> bool:
    """A mod needs the game's prefix told of it, and the game's first start
    hasn't made one yet: it works from the second start on."""
    if bg3.is_it(store.game) and bg3.paks(m for m in store.load() if m.on):
        here = bg3.native_users(store.game)
        if here is not None:
            return not bg3.has_list(here)
        return not prefix or not bg3.has_list(_users(Path(prefix)))
    if prefix and (Path(prefix) / "user.reg").is_file():
        return False
    dlls, plugins, _kind, loose = _wanted(store)
    mine = mod_known.user_files(m for m in store.load() if m.on) and not mod_known.native(store.game)
    return bool(dlls or plugins or loose or mine or mod_registry.files(m for m in store.load() if m.on))


def _in_game(store: ModStore, on, told: Dict[str, List[str]]) -> Dict[str, List[str]]:
    """What's to be done in the game's own folder: needs no prefix."""
    try:
        if any(rel.lower().startswith("natives/") for m in on for rel in m.files) and (store.game / "dinput8.dll").is_file():
            mod_known.loose_files_on(store.game)
        paks = mod_known.number_paks(store, on, told.get("patches", []))
    except OSError as e:
        logger.warning(f"Mods: the .pak mods couldn't be numbered: {e}")
        return told
    try:
        _by_age(store, on)
        ini = _morrowind(store, on, told.get("ini", []))
        if ini != told.get("ini", []):
            told = {**told, "ini": ini}
            store.keep_told(told)
    except (OSError, UnicodeError) as e:
        logger.warning(f"Mods: the plugins couldn't be put in order: {e}")
    if paks != told.get("patches", []):
        told = {**told, "patches": paks}
        store.keep_told(told)
    return told


def fit(store: ModStore, prefix: Optional[str]) -> bool:
    """The prefix (the folder with drive_c) as the game's mods need it.
    False when it couldn't be done now: no prefix yet, or something runs in it."""
    on = [m for m in store.load() if m.on]
    told = store.told
    waiting = bg3.is_it(store.game) and bool(bg3.paks(m for m in store.mods if m.waits))      # for one the game itself may get
    if not on and not waiting and not any(told.get(k) for k in ("dlls", "plugins", "paks", "user", "patches", "registry", "ini")):
        return True
    told = _in_game(store, on, told)
    dlls, plugins, kind, loose = _wanted(store)
    keys = bool(told.get("registry")) or bool(mod_registry.files(on))
    larian = waiting or bool(told.get("paks")) or bg3.is_it(store.game) and bool(bg3.paks(on))
    mine = bool(told.get("user")) or bool(mod_known.user_files(on))
    here = bg3.native_users(store.game) if larian else None
    if here is not None:
        if bg3.paks(on) and not bg3.has_list(here):
            return False
        try:
            store.keep_told({**told, **bg3.fit(store, here, on, told)})
        except OSError as e:
            logger.warning(f"Mods: the player's folder couldn't be brought in step: {e}")
            return False
        return True
    if mine and mod_known.native(store.game):       # a Linux version: no prefix, its folder is in the home
        try:
            user = mod_known.fit(store, [], on, told)
        except OSError as e:
            logger.warning(f"Mods: the player's folder couldn't be brought in step: {e}")
            return False
        if user != told.get("user"):
            store.keep_told({**told, "user": user})
        return True
    if not dlls and not plugins and not kind and not larian and not mine and not keys and not told.get("dlls"):
        return True
    if not prefix or not (Path(prefix) / "user.reg").is_file():
        return False
    from plunderhub.core.running_detector import prefix_busy
    if prefix_busy(prefix):
        return False                # Wine writes its registry back when it quits
    new: Dict[str, List[str]] = {k: told[k] for k in ("patches", "ini") if told.get(k)}
    try:
        new["dlls"] = _overrides(Path(prefix), dlls, told.get("dlls", []))
        new["plugins"] = []
        for user in _users(Path(prefix)) if kind else ():
            folder, star, ini = kind
            new["plugins"] = _plugins(store.game, user / "AppData/Local" / folder, star, plugins, told.get("plugins", []))
            if loose:
                _loose_files(user, folder, ini)
        if keys:
            new["registry"] = mod_registry.fit(store, Path(prefix), on, told.get("registry", []))
        if mine:
            new["user"] = mod_known.fit(store, _users(Path(prefix)), on, told)
        if larian:
            if bg3.paks(on) and not bg3.has_list(_users(Path(prefix))):
                store.keep_told({**told, **new})
                return False            # not started yet: the game makes its list of mods itself
            new.update(bg3.fit(store, _users(Path(prefix)), on, told))
    except OSError as e:
        logger.warning(f"Mods: the game's prefix couldn't be told of them: {e}")
        return False
    if new != told:
        logger.info(f"Mods: {store.game.name}'s prefix: {new}")
        store.keep_told(new)
    return True
