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
"""Where mods go in games that say nothing of it themselves: the folder isn't
there until the player makes it, or it's in Documents / AppData.

GAMES is what the mod managers know (Mod Organizer's basic_games, Vortex's
extensions, r2modman's schema - read 2027-01-02), cut down to what tells a mod
apart: the game by its program, the mod by the file every mod of it has.

A file for the player's own folders lies under USER in the game's folder, like
any mod's file, so on, off and removal work the same; the game doesn't look
there. fit() brings the real folder in step: the prefix's user, or for a
game's Linux version the place it has in the home folder."""

import os
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Tuple

from plunderhub.logging_setup import logger

USER = ".plunderhub-user"
PATCHES = ".plunderhub-paks"        # RE Engine .pak mods wait here for their number, see number_paks()
# a loader that's started instead of the game -> the game's own little launcher it stands in for
_STAND_IN = {"skse64_loader.exe": "SkyrimSELauncher.exe", "skse_loader.exe": "SkyrimLauncher.exe",
             "f4se_loader.exe": "Fallout4Launcher.exe", "nvse_loader.exe": "FalloutNVLauncher.exe",
             "fose_loader.exe": "FalloutLauncher.exe", "obse_loader.exe": "OblivionLauncher.exe",
             "modengine2_launcher.exe": "start_protected_game.exe"}
_LOOK = (".txt", ".md", ".rtf", ".pdf", ".html", ".htm", ".url", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".nfo")


@dataclass(frozen=True)
class Known:
    programs: Tuple[str, ...]       # one of them lies in the game
    to: str                         # the mods' folder in the game - or, with home, below it
    mark: str = ""                  # the file in the top of every mod ("*.x": any such file)
    deep: int = 0                   # how many folders the mark lies below that
    ends: Tuple[str, ...] = ()      # mods that are single files
    home: str = ""                  # the game's folder in the Windows user's
    linux: Tuple[str, ...] = ()     # its Linux version: (program, folder below ~/.local/share, or ~/...)
    whole: str = ""                 # an archive with this file in its top goes in as it is ("*/x": one folder down)
    inside: bool = False            # its mods are switched on in the game too
    own: bool = False               # a folder of its own for each download of single files


def _paradox(name: str, *programs: str) -> Known:
    return Known(tuple(p + ".exe" for p in programs), "mod", home=f"Documents/Paradox Interactive/{name}",
                 linux=(programs[0], f"Paradox Interactive/{name}"), inside=True)


GAMES = (
    # in the player's folders
    Known(("game/bin/ts4_x64.exe", "game/bin/ts4_dx9_x64.exe"), "Mods", ends=(".package", ".ts4script"), own=True, inside=True,
          home="Documents/Electronic Arts/The Sims 4"),
    Known(("game/bin/ts3.exe", "game/bin/ts3w.exe"), "Mods/Packages", ends=(".package",),
          home="Documents/Electronic Arts/The Sims 3"),
    Known(("farmingsimulator2025.exe",), "mods", ends=(".zip",), whole="moddesc.xml", home="Documents/My Games/FarmingSimulator2025"),
    Known(("farmingsimulator2022.exe",), "mods", ends=(".zip",), whole="moddesc.xml", home="Documents/My Games/FarmingSimulator2022"),
    Known(("farmingsimulator2019.exe",), "mods", ends=(".zip",), whole="moddesc.xml", home="Documents/My Games/FarmingSimulator2019"),
    Known(("bin/win_x64/eurotrucks2.exe",), "mod", ends=(".scs", ".zip"), whole="manifest.sii", home="Documents/Euro Truck Simulator 2",
          linux=("bin/linux_x64/eurotrucks2", "Euro Truck Simulator 2"), inside=True),
    Known(("bin/win_x64/amtrucks.exe",), "mod", ends=(".scs", ".zip"), whole="manifest.sii", home="Documents/American Truck Simulator",
          linux=("bin/linux_x64/amtrucks", "American Truck Simulator"), inside=True),
    Known(("bin/x64/factorio.exe",), "mods", ends=(".zip",), whole="*/info.json", home="AppData/Roaming/Factorio",
          linux=("bin/x64/factorio", "~/.factorio")),
    _paradox("Stellaris", "stellaris"), _paradox("Europa Universalis IV", "eu4"), _paradox("Hearts of Iron IV", "hoi4"),
    _paradox("Crusader Kings III", "binaries/ck3"), _paradox("Imperator", "binaries/imperator"),
    _paradox("Crusader Kings II", "ck2", "ck2game"),
    Known(("binaries/victoria3.exe",), "mod", "metadata.json", 1, home="Documents/Paradox Interactive/Victoria 3",
          linux=("binaries/victoria3", "Paradox Interactive/Victoria 3"), inside=True),
    Known(("base/binaries/win64steam/civilizationvi.exe", "base/binaries/win64eos/civilizationvi.exe"), "Mods", "*.modinfo",
          home="Documents/My Games/Sid Meier's Civilization VI", inside=True),
    Known(("civilizationv.exe",), "MODS", "*.modinfo", home="Documents/My Games/Sid Meier's Civilization 5", inside=True),
    Known(("defed/bin/eocapp.exe",), "Mods", ends=(".pak",), home="Documents/Larian Studios/Divinity Original Sin 2 Definitive Edition",
          inside=True),
    Known(("torchlight2.exe",), "mods", ends=(".mod",), home="Documents/My Games/runic games/torchlight 2"),
    Known(("bin_ship/daorigins.exe",), "packages/core/override", ends=(".erf", ".gda", ".dds", ".mmh", ".mor", ".utc", ".uti", ".ncs"),
          own=True, home="Documents/BioWare/Dragon Age"),
    Known(("bin_ship/dragonage2.exe",), "packages/core/override", ends=(".erf", ".gda", ".dds", ".mmh", ".mor", ".utc", ".uti", ".ncs"),
          own=True, home="Documents/BioWare/Dragon Age 2"),
    Known(("cities.exe",), "Addons/Assets", ends=(".crp",), home="AppData/Local/Colossal Order/Cities_Skylines",
          linux=("cities.x64", "Colossal Order/Cities_Skylines")),
    Known(("cities.exe",), "Addons/Mods", "*.dll", home="AppData/Local/Colossal Order/Cities_Skylines",
          linux=("cities.x64", "Colossal Order/Cities_Skylines")),
    Known(("beamng.drive.exe", "bin64/beamng.drive.x64.exe"), "mods", ends=(".zip",), home="AppData/Local/BeamNG/BeamNG.drive/current",
          linux=("binlinux/beamng.drive.x64", "BeamNG/BeamNG.drive/current")),
    Known(("flightsimulator.exe",), "Packages/Community", "layout.json", home="AppData/Roaming/Microsoft Flight Simulator"),
    Known(("flightsimulator2024.exe",), "Packages/Community", "layout.json", home="AppData/Roaming/Microsoft Flight Simulator 2024"),
    # in the game's folder
    Known(("rimworldwin64.exe", "rimworldlinux"), "Mods", "about.xml", 1, inside=True),
    Known(("stardew valley.exe", "stardewvalley", "stardew valley.dll"), "Mods", "manifest.json"),
    Known(("bin/win64/kingdomcome.exe", "bin/win64mastermastersteampgo/kingdomcome.exe"), "Mods", "mod.manifest"),
    Known(("bin/win64_shipping_client/bannerlord.exe",), "Modules", "submodule.xml", inside=True),
    Known(("7daystodie.exe", "7daystodie.x86_64"), "Mods", "modinfo.xml"),
    Known(("x4.exe", "x4", "xrebirth.exe"), "extensions", "content.xml"),
    Known(("darkest.exe", "_windows/darkest.exe", "_windows/win64/darkest.exe"), "mods", "project.xml", inside=True),
    Known(("starsector.exe", "starsector.sh"), "mods", "mod_info.json", inside=True),
    Known(("kenshi_x64.exe", "kenshi_gog_x64.exe"), "mods", "*.mod", inside=True),
    Known(("conansandbox.exe", "conansandbox/binaries/win64/conansandbox.exe"), "ConanSandbox/Mods", ends=(".pak",), inside=True),
    Known(("binaries/win64/xcom2.exe",), "XComGame/Mods", "*.xcommod", inside=True),
    Known(("xcom2-warofthechosen/binaries/win64/xcom2.exe",), "XCom2-WarOfTheChosen/XComGame/Mods", "*.xcommod", inside=True),
    Known(("system/witcher.exe",), "Data/Override", ends=(".dds", ".utc", ".uti", ".ncs", ".2da", ".mdb", ".mba", ".wav", ".gui")),
    Known(("swkotor.exe", "swkotor2.exe"), "Override", ends=(".tga", ".tpc", ".txi", ".uti", ".utc", ".ncs", ".2da", ".mdl", ".mdx", ".dlg")),
)


def games(index) -> List[Known]:
    return [k for k in GAMES if any(p in index.files for p in (*k.programs, *k.linux[:1]))]


def _there(game: Path, path: str) -> bool:
    return _at(game, path).is_file()


def _programs(game: Path) -> List[Known]:
    """games() without reading the whole folder: asked when a page opens."""
    return [k for k in GAMES if any(_there(game, p) for p in (*k.programs, *k.linux[:1]))]


def ends(game: Path) -> Tuple[str, ...]:
    """The single files that are mods of this game, for the window that picks one."""
    from plunderhub.core import bg3
    return tuple(dict.fromkeys(([".pak"] if bg3.is_it(game) else []) + [e for k in _programs(game) for e in k.ends
                                                                        if e in (".package", ".ts4script", ".scs", ".pak", ".mod", ".crp")]
                               + [".civ5mod" for k in _programs(game) if "civilizationv.exe" in k.programs]))


def whole(index, paths: List[str]) -> bool:
    """An unpacked archive the game reads as it is."""
    low = [p.lower() for p in paths]
    for k in games(index):
        if "BeamNG" in k.home and {p.partition("/")[0] for p in low if "/" in p} & {
                "vehicles", "levels", "lua", "ui", "art", "scripts", "mod_info", "gameplay", "settings"}:
            return True
        if k.whole.startswith("*/") and any(p.count("/") == 1 and p.endswith(k.whole[1:]) for p in low) or \
                k.whole and k.whole in low:
            return True
    return False


# --- a download's files -> their places ---------------------------------------------------------------

def _clean(name: str) -> str:
    """A download's name as a folder's: Nexus writes "Name-123-1-2-1700000000"."""
    name = re.sub(r"(-\d+){2,}$", "", name)
    return re.sub(r'[<>:"/\\|?*]+', " ", name).strip(" .") or "Mod"


def _roots(files: Dict[str, Path], mark: str, deep: int) -> List[str]:
    """The folders ("a/b/" or "") that are a mod each."""
    found = set()
    for p in files:
        name = p.rpartition("/")[2].lower()
        if name.endswith(mark[1:]) if mark.startswith("*") else name == mark:
            parts = p.split("/")[:-1]
            if len(parts) >= deep:
                found.add("/".join(parts[:len(parts) - deep] + [""]).lstrip("/"))
    return [r for r in sorted(found, key=len) if not any(o != r and r.startswith(o) for o in found)]


def sort(files: Dict[str, Path], index, name: str, work: Path) -> Optional[Dict[str, Path]]:
    """Path in the game (or under USER) -> file. None: nothing known here tells."""
    name = _clean(name)
    for rule in (_smapi, _listed, _unreal, _packages, _own_folders):
        out = rule(files, index, name, work)
        if out:
            return out
    return None


def _listed(files: Dict[str, Path], index, name: str, work: Path) -> Optional[Dict[str, Path]]:
    for k in games(index):
        native = bool(k.linux) and k.linux[0] in index.files and not any(p in index.files for p in k.programs)
        if k.home and not native and not any(p in index.files for p in k.programs):
            continue
        to = f"{USER}/{k.home}/{k.to}" if k.home else index.real(k.to + "/x")[:-2]
        if "Paradox Interactive" in k.home and not k.mark:
            out = _descriptors(files, to, name, work)
            if out:
                return out
            continue
        if k.mark:
            roots = _roots(files, k.mark, k.deep)
            inside = {p: r for p in files for r in roots if p.startswith(r)}
            rest = [p for p in files if p not in inside and not p.lower().endswith(_LOOK)]
            if not roots or rest:
                continue
            own = name
            if "" in roots and k.mark.startswith("*"):      # Kenshi wants the folder named as the file
                own = next(PurePosixPath(p).stem for p in files if "/" not in p and p.lower().endswith(k.mark[1:]))
            return {f"{to}/{r.rstrip('/').rpartition('/')[2] or own}/{p[len(r):]}": files[p] for p, r in inside.items()}
        mods = [p for p in files if p.lower().endswith(k.ends)]
        if not mods or k.to.lower() in {p.rpartition("/")[0].lower() for p in mods}:
            continue
        out = {}
        for p in sorted(mods, key=lambda p: p.count("/")):
            at = f"{to}/{name}/" if k.own and len(mods) > 1 else f"{to}/"
            leaf = p.rpartition("/")[2]
            out[at + leaf if at + leaf not in out else at + p.replace("/", " - ")] = files[p]
        if k.to == "Mods/Packages":                 # The Sims 3 looks there only when this tells it to
            cfg = work / "Resource.cfg"
            cfg.write_text("Priority 500\n" + "".join(f"PackedFile Packages/{'*/' * n}*.package\n" for n in range(5)))
            out[f"{USER}/{k.home}/Mods/Resource.cfg"] = cfg
        return out
    return None


def _smapi(files: Dict[str, Path], index, _name: str, work: Path) -> Optional[Dict[str, Path]]:
    """Stardew Valley's loader: what its installer does, without running it
    (InteractiveInstaller.cs, 4.5.2). It starts in the game's place, so any
    launcher's Play starts it."""
    windows = "stardew valley.exe" in index.files
    pack = next((f for p, f in files.items() if p.lower().endswith(f"internal/{'windows' if windows else 'linux'}/install.dat")), None)
    if pack is None or not (windows or "stardewvalley" in index.files):
        return None
    out: Dict[str, Path] = {}
    with zipfile.ZipFile(pack) as z:
        for n in z.namelist():
            if n.endswith("/") or n.startswith("/") or ".." in n.split("/"):
                continue
            at = work / "smapi" / n
            at.parent.mkdir(parents=True, exist_ok=True)
            at.write_bytes(z.read(n))
            out[index.real(n)] = at
    play, to = ("StardewModdingAPI.exe", "Stardew Valley.exe") if windows else ("unix-launcher.sh", "StardewValley")
    if play not in out:
        return None
    if windows:
        out[index.real(to)] = out[play]
    else:
        out[index.real(to)] = out.pop(play)
        out["StardewValley-original"] = index.root / index.real(to)
    deps = index.files.get("stardew valley.deps.json")
    if deps:
        out["StardewModdingAPI.deps.json"] = index.root / deps
    return out


def stand_in(payload: Dict[str, Path], index) -> Dict[str, Path]:
    """SKSE and its kin start the game themselves: put where the game's small
    launcher is, which the stores start - the way guides have it done by hand.
    Mod Engine 2 takes the anti-cheat's starter's place; beside the game's
    .exe it finds the game and its settings by itself (its launcher.cpp)."""
    for rel, src in payload.items():
        folder, _sep, name = rel.rpartition("/")
        own = _STAND_IN.get(name.lower())
        if own:
            real = index.files.get((folder + "/" + own).lstrip("/").lower())
            if real and real not in payload:
                return {real: src}
    return {}


# a loader no store starts, and nothing it could stand in for: loader -> the game's program
_ASIDE = {"sfse_loader.exe": "Starfield.exe", "modengine2_launcher.exe": "DarkSoulsIII.exe"}


def loader_line(game: Path) -> Optional[Tuple[str, List[str]]]:
    """(the loader, the words before %command% that start it in the game's
    place). Without the loader there, the game starts as ever - so the line
    may stay when the mod goes."""
    for folder in (game, _at(game, "Game")):
        for loader, program in _ASIDE.items():
            if _at(folder, loader).is_file() and _at(folder, program).is_file():
                swap = f"${{@/%{program}/{loader}}}"
                return loader, ["bash", "-c", f'for x in "{swap}"; do case "$x" in *{loader}) '
                                f'[ -e "$x" ] && exec "{swap}";; esac; done; exec "$@"', "--"]
    return None


# script extender -> the game itself: started so, the extender stays out
_PAST = {"skse64_loader.exe": "SkyrimSE.exe", "skse_loader.exe": "TESV.exe", "f4se_loader.exe": "Fallout4.exe",
         "nvse_loader.exe": "FalloutNV.exe", "fose_loader.exe": "Fallout3.exe", "obse_loader.exe": "Oblivion.exe",
         "sfse_loader.exe": "Starfield.exe"}


def skipped_loader(game: Path, started: str) -> Optional[Path]:
    """The script extender there that the started program goes past."""
    name = started.replace("\\", "/").rpartition("/")[2].lower()
    return next((_at(game, loader) for loader, program in _PAST.items()
                 if program.lower() == name and _at(game, loader).is_file()), None)


def turned_on_inside(game: Path) -> bool:
    """A game whose mods have to be ticked in its own menu or launcher too."""
    return any(k.inside for k in _programs(game))


# mods only another program can put in: it rebuilds the game's archives
_TOOLS = {".fbmod": "Frosty Mod Manager", ".fbcollection": "Frosty Mod Manager", ".daimod": "DAI Mod Manager", ".oiv": "OpenIV",
          ".sims3pack": "The Sims 3 Launcher", ".dazip": "DAUpdater", ".wabbajack": "Wabbajack", ".tpf": "TexMod"}


def needs_tool(files: Dict[str, Path]) -> Optional[str]:
    real = [p for p in files if "/" in p or not p.lower().endswith(_LOOK)]
    found = [_TOOLS.get(PurePosixPath(p.lower()).suffix) for p in real]
    return next((t for t in found if t), None) if any(found) and all(
        t or p.lower().endswith(_LOOK) for t, p in zip(found, real)) else None


def _descriptors(files: Dict[str, Path], to: str, name: str, work: Path) -> Optional[Dict[str, Path]]:
    """Paradox: mod/<name>/ and beside it mod/<name>.mod, which says where the folder is."""
    out: Dict[str, Path] = {}
    roots = _roots(files, "descriptor.mod", 0)
    beside = {p: f for p, f in files.items() if p.lower().endswith(".mod") and p.rpartition("/")[2].lower() != "descriptor.mod"}
    for p in beside:                                # an old one has no descriptor.mod in the folder
        start = p[:-4] + "/"
        if not any(r == start for r in roots) and any(f.startswith(start) for f in files):
            roots.append(start)
    for root in roots:
        folder = root.rstrip("/").rpartition("/")[2] or name
        for p, f in files.items():
            if p.startswith(root) and p not in beside:
                out[f"{to}/{folder}/{p[len(root):]}"] = f
        text = next((f for p, f in beside.items() if root and p == root[:-1] + ".mod"), None) or \
            (next(iter(beside.values())) if len(beside) == 1 and len(roots) == 1 else None) or files.get(root + "descriptor.mod")
        if text is None:
            continue
        lines = [line for line in text.read_text(encoding="utf-8-sig", errors="replace").splitlines()
                 if not re.match(r"\s*(path|archive)\s*=", line)]
        made = work / f"{len(out)}.mod"
        made.write_text("\n".join(lines + [f'path="mod/{folder}"', ""]), encoding="utf-8")
        out[f"{to}/{folder}.mod"] = made
    return out or None


def _starts(files: Dict[str, Path]) -> List[str]:
    """"" and the folders everything but read-mes and pictures is wrapped in."""
    real = [p for p in files if "/" in p or not p.lower().endswith((*_LOOK, "modinfo.ini", "manifest.json"))] or list(files)
    out = [""]
    while all("/" in p[len(out[-1]):] for p in real) and len({p[len(out[-1]):].partition("/")[0] for p in real}) == 1:
        out.append(out[-1] + real[0][len(out[-1]):].partition("/")[0] + "/")
    return out


def _below(files: Dict[str, Path], start: str, to: str, index) -> Dict[str, Path]:
    return {index.real(f"{to}/{p[len(start):]}" if to else p[len(start):]): f for p, f in files.items()
            if p.startswith(start) and ("/" in p[len(start):] or not p.lower().endswith((*_LOOK, "modinfo.ini")))}


def _unreal(files: Dict[str, Path], index, name: str, _work: Path) -> Optional[Dict[str, Path]]:
    paks = index.dir_ending("content/paks")
    if paks is None:
        return None
    project = paks[:-len("/Content/Paks")] if "/" in paks[:-len("Paks") - 1] else ""
    exe = next((d for low, d in index.dirs.items() if low.startswith(project.lower()) and low.endswith(("/win64", "/wingdk"))
                and "/binaries/" in "/" + low), index.exe_dir())
    out: Dict[str, Path] = {}
    # a script mod of UE4SS
    lua = [r for m, n in (("main.lua", 1), ("main.dll", 1)) for r in _roots(files, m, n)]
    if lua and not any(p.lower().endswith("ue4ss.dll") for p in files):
        mods = index.dir_ending("ue4ss/mods") or (exe + "/Mods" if exe and (exe + "/Mods").lower() in index.dirs else exe + "/ue4ss/Mods")
        for p, f in files.items():
            root = next((r for r in lua if p.startswith(r)), None)
            if root is not None:
                out[f"{mods}/{root.rstrip('/').rpartition('/')[2] or name}/{p[len(root):]}"] = f
    for start in reversed(_starts(files)):
        tops = {p[len(start):].partition("/")[0].lower() for p in files if p.startswith(start) and "/" in p[len(start):]}
        loose = {p[len(start):].lower() for p in files if p.startswith(start) and "/" not in p[len(start):]}
        if tops & {"ue4ss"} or "ue4ss.dll" in loose:
            return _below(files, start, exe, index)
        if out:
            break
        if project and tops & {"content", "binaries"}:
            return _below(files, start, project, index)
        if tops & {"~mods", "logicmods"}:
            return _below(files, start, paks, index)
        if tops == {"paks"}:
            return _below(files, start, paks[:-5], index)
    return out or None


def _packages(files: Dict[str, Path], index, name: str, _work: Path) -> Optional[Dict[str, Path]]:
    """BepInEx and MelonLoader, and Thunderstore's packages for them (r2modman's rules)."""
    low = {p.lower(): p for p in files}
    for p in low:                                   # the loader itself, wrapped beside a manifest
        start = p.rpartition("/")[0] + "/" if "/" in p else ""
        if p.endswith(("winhttp.dll", "version.dll")) and any(o.startswith((start + "bepinex/core/", start + "melonloader/")) for o in low):
            return _below(files, low[p][:len(start)], index.exe_dir(), index)
    bep, melon = index.dir_ending("bepinex"), index.dir_ending("melonloader")
    package = "manifest.json" in low and ("icon.png" in low or "readme.md" in low)
    dlls = [p for p in low if p.endswith(".dll")]
    if melon is not None and bep is None and dlls:
        base = melon.rpartition("/")[0]
        parts = ("mods", "plugins", "userlibs", "userdata")
        start = next((s for s in _starts(files) if any(p[len(s):].partition("/")[0].lower() in parts for p in files
                                                       if p.startswith(s) and "/" in p[len(s):])), None)
        if start is not None:
            keep = {p: f for p, f in files.items() if p[len(start):].partition("/")[0].lower() in parts}
            return _below(keep, start, base, index)
        if all("/" not in p or p.count("/") == 1 for p in dlls):
            return {index.real(f"{base}/Mods/{low[p].rpartition('/')[2]}".lstrip("/")): files[low[p]] for p in dlls}
        return None
    if not package or not (dlls or any(p.startswith(("plugins/", "bepinex/", "config/", "patchers/")) for p in low)) or \
            not any(p.lower().endswith(("_data/managed", "_data/il2cpp_data")) for p in index.dirs) and bep is None:
        return None
    base = bep or (index.exe_dir() + "/BepInEx").lstrip("/")
    out = {}
    for p, f in files.items():
        if "/" not in p and p.lower() == "manifest.json":
            out[f"{base}/plugins/{name}/manifest.json"] = f         # says what else it needs (mod_needs.py)
            continue
        if "/" not in p and p.lower().endswith(_LOOK):
            continue
        inside = p[len("BepInEx/"):] if p.lower().startswith("bepinex/") else p
        top, _sep, rest = inside.partition("/")
        if rest and top.lower() == "config":
            out[f"{base}/config/{rest}"] = f
        elif rest and top.lower() in ("plugins", "patchers", "core", "monomod"):
            out[f"{base}/{top.lower()}/{name}/{rest}"] = f
        else:
            out[f"{base}/plugins/{name}/{inside}"] = f
    return out


def _own_folders(files: Dict[str, Path], index, name: str, _work: Path) -> Optional[Dict[str, Path]]:
    """Folders a game reads that it doesn't come with."""
    wants = ()
    if "morrowind.exe" in index.files:
        tops = {"meshes", "textures", "icons", "sound", "music", "splash", "bookart", "fonts", "video", "mwse", "distantland"}
        for start in _starts(files):
            inside = [p[len(start):].lower() for p in files if p.startswith(start)]
            if any(p.startswith("data files/") for p in inside):
                return _below(files, start, "", index)
            if any(p.partition("/")[0] in tops for p in inside if "/" in p) or \
                    any("/" not in p and p.endswith((".esp", ".esm", ".bsa")) for p in inside):
                return _below(files, start, "Data Files", index)
        return None
    souls = next((p.rpartition("/")[0] for p in ("game/eldenring.exe", "game/armoredcore6.exe", "game/darksoulsiii.exe", "sekiro.exe",
                                                 "eldenring.exe", "armoredcore6.exe", "darksoulsiii.exe") if p in index.files), None)
    if souls is not None:
        souls = index.dirs.get(souls, souls)
        engine = next((p for p in files if p.lower().endswith("modengine2_launcher.exe")), None)
        if engine:                                                  # its .bat files only start it with these words
            keep = {p: f for p, f in files.items() if not p.lower().endswith(".bat") and "/modengine2/include/" not in "/" + p.lower()}
            return _below(keep, engine.rpartition("/")[0] + "/" if "/" in engine else "", souls, index)
        tops = {"parts", "chr", "event", "map", "msg", "menu", "sfx", "sound", "sd", "param", "action", "script", "facegen", "material",
                "asset", "mtd", "obj", "cutscene", "shader", "other", "font", "movie"}
        to = (souls + "/" if souls else "") + ("mods" if "sekiro.exe" in index.files else "mod")
        for start in _starts(files):
            inside = [p[len(start):].lower() for p in files if p.startswith(start)]
            if "regulation.bin" in inside or any(p.partition("/")[0] in tops for p in inside if "/" in p):
                return _below(files, start, to, index)
    if "re_chunk_000.pak" in index.files:                           # Capcom's RE Engine
        wants = ("natives", "reframework")
        paks = [p for p in files if p.lower().endswith(".pak") and p.rpartition("/")[2].lower() not in index.by_name]
        if paks:
            rest = {p: f for p, f in files.items() if p not in paks and not p.lower().endswith((*_LOOK, "modinfo.ini"))}
            return {**{f"{PATCHES}/{_clean(name)} - {p.rpartition('/')[2]}": files[p] for p in paks},
                    **((_own_folders(rest, index, name, _work) or {}) if rest else {})}
    elif "monsterhunterworld.exe" in index.files or "ddda.exe" in index.files:
        wants = ("nativepc",)
    for start in _starts(files) if wants else ():
        if any(p[len(start):].lower().startswith(tuple(w + "/" for w in wants)) for p in files if p.startswith(start)):
            return _below(files, start, "", index)
    if "binaries/nms.exe" in index.files and any(p.lower().endswith((".mbin", ".exml", ".mxml")) for p in files):    # No Man's Sky, 5.50 on
        cut = next((p.lower().index("gamedata/mods/") + 14 for p in files if "gamedata/mods/" in p.lower()), None)
        if cut is not None:
            return {"GAMEDATA/MODS/" + p[cut:]: f for p, f in files.items() if "gamedata/mods/" in p.lower()}
        start = (_starts(files) + [""])[1]
        own = start.rstrip("/")
        if own.lower() in ("", "metadata", "language", "textures", "models", "ui", "globals", "scenes", "audio", "shaders"):
            start, own = "", name
        return {f"GAMEDATA/MODS/{own}/{p[len(start):]}": f for p, f in files.items() if p.startswith(start)}
    return None


def options(files: Dict[str, Path], index) -> Optional[bytes]:
    """Fluffy Mod Manager's archives hold several mods, a folder with a
    modinfo.ini each: asked as a FOMOD page, any of them can be picked."""
    if "re_chunk_000.pak" not in index.files and "monsterhunterworld.exe" not in index.files:
        return None
    roots = [r for r in _roots(files, "modinfo.ini", 0) if r]
    if len(roots) < 2:
        return None
    config = ET.Element("config")
    ET.SubElement(config, "moduleName").text = ""
    steps = ET.SubElement(config, "installSteps", order="Explicit")
    groups = ET.SubElement(ET.SubElement(steps, "installStep", name=""), "optionalFileGroups", order="Explicit")
    plugins = ET.SubElement(ET.SubElement(groups, "group", name="", type="SelectAtLeastOne"), "plugins", order="Explicit")
    for root in sorted(roots):
        ini = next(f for p, f in files.items() if p.startswith(root) and p[len(root):].lower() == "modinfo.ini")
        said = dict(re.findall(r"^\s*(\w+)\s*=\s*(.*?)\s*$", ini.read_text(encoding="utf-8", errors="replace"), re.M))
        said = {k.lower(): re.sub(r"[\x00-\x1f]", "", v) for k, v in said.items()}
        plugin = ET.SubElement(plugins, "plugin", name=said.get("name") or root.rstrip("/").rpartition("/")[2])
        ET.SubElement(plugin, "description").text = said.get("description", "").replace("\\n", "\n")
        if said.get("screenshot"):
            ET.SubElement(plugin, "image", path=root + said["screenshot"])
        ET.SubElement(ET.SubElement(plugin, "files"), "folder", source=root.rstrip("/"), destination="")
        ET.SubElement(ET.SubElement(plugin, "typeDescriptor"), "type", name="Optional")
    return ET.tostring(config, encoding="utf-8", xml_declaration=True)


# --- RE Engine: .pak mods ----------------------------------------------------------------------------

def number_paks(store, on, told: List[str]) -> List[str]:
    """The engine reads re_chunk_000.pak.patch_001.pak, _002... up to the first
    number missing. So the mods' come after the game's own, without a gap,
    and are numbered anew whenever one goes off or the game got a patch.
    Returns "size:time:name" of ours."""
    from plunderhub.core.mod_install import _put
    paks = [store.home / m.id / rel for m in on for rel in m.files if rel.startswith(PATCHES + "/")]
    if not paks and not told:
        return []
    have = {p.name.lower(): p for p in store.game.iterdir()}
    base = "re_chunk_000.pak"
    if base + ".sub_000.pak" in have:           # Monster Hunter Wilds: the patches are the sub-pak's
        base += ".sub_000.pak"
    sign = lambda p: f"{p.stat().st_size}:{p.stat().st_mtime_ns // 1000}"
    ours = {t.split(":", 2)[2]: t.rsplit(":", 1)[0] for t in told}
    ours = {n: have[n.lower()] for n, s in ours.items() if n.lower() in have and sign(have[n.lower()]) == s}
    taken = {int(m[1]) for n, p in have.items() if p not in ours.values()
             and (m := re.fullmatch(re.escape(base) + r"\.patch_(\d+)\.pak", n))}
    first = max(taken, default=0) + 1
    want = {f"{base}.patch_{first + i:03d}.pak": src for i, src in enumerate(paks)}
    for name, at in ours.items():
        if name not in want or sign(want[name]) != sign(at):
            at.unlink()
    for name, src in want.items():
        if not (store.game / name).is_file():
            _put(src, store.game / name)
    return [f"{sign(store.game / n)}:{n}" for n in want]


def loose_files_on(game: Path) -> None:
    """REFramework loads natives/ only once its "Loose File Loader" is ticked."""
    at = game / "re2_fw_config.txt"
    try:
        text = at.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        text = ""
    line = re.search(r"^LooseFileLoader_Enabled=(.*)$", text, re.M)
    if line is None:
        at.write_text(text.rstrip("\n") + ("\n" if text.strip() else "") + "LooseFileLoader_Enabled=true\n", encoding="utf-8")


# --- what an installer wrote into the player's folders ------------------------------------------------

_NOT_ITS = re.compile(r"^(appdata/(local/temp|local/microsoft|locallow/microsoft|roaming/microsoft|local/wine|local/cache)|temp|"
                      r"recent|start menu|sendto|templates|cookies)(/|$)|\.(lnk|tmp|log|url)$|(^|/)desktop\.ini$", re.I)


def from_installer(path: str) -> Optional[str]:
    """users/<who>/Documents/... on the helper's C: -> its place under USER."""
    m = re.match(r"users/([^/]+)/(.+)", path, re.I)
    if not m or m[1].lower() == "public":
        return None
    rest = re.sub(r"^(my documents)/", "Documents/", m[2], flags=re.I)
    if _NOT_ITS.search(rest) or not re.match(r"(documents|appdata|saved games)/", rest, re.I):
        return None
    return f"{USER}/{rest}"


# --- the player's folders -----------------------------------------------------------------------------

def user_files(mods) -> List[str]:
    return [rel for m in mods for rel in m.files if rel.startswith(USER + "/")]


def native(game: Path) -> Optional[Tuple[str, Path]]:
    """(the folder in the Windows user's, where the Linux version has it)."""
    for k in _programs(Path(game)):
        if k.linux and not any(_there(Path(game), p) for p in k.programs):
            if k.linux[1].startswith("~/"):
                return k.home, Path.home() / k.linux[1][2:]
            shares = [Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"),
                      Path.home() / ".var/app/com.valvesoftware.Steam/.local/share"]
            there = [s / k.linux[1] for s in shares if (s / k.linux[1]).is_dir()]
            return k.home, max(there, key=lambda d: d.stat().st_mtime) if there else shares[0] / k.linux[1]
    return None


def _at(base: Path, rel: str) -> Path:
    """rel below base as it's really spelled there."""
    for name in rel.split("/"):
        try:
            base = next((c for c in base.iterdir() if c.name.lower() == name.lower()), base / name)
        except OSError:
            base = base / name
    return base


def _place(base: Path, rel: str) -> Path:
    """The Sims calls its folder by the language it was first started in."""
    m = re.match(r"(Documents/Electronic Arts)/The Sims ([34])/(.+)", rel)
    if m:
        ea = _at(base, m[1])
        if not _at(ea, f"The Sims {m[2]}").is_dir() and ea.is_dir():
            other = [d for d in ea.iterdir() if d.is_dir() and re.search(rf"\bSims.*{m[2]}$", d.name) and (d / "Options.ini").is_file()]
            if other:
                return _at(other[0], m[3])
    m = re.match(r"AppData/Local/BeamNG/BeamNG\.drive/current/(.+)", rel)
    if m and not _at(base, "AppData/Local/BeamNG/BeamNG.drive/current").is_dir():      # before 0.37: a folder for each version
        try:
            old = [d for d in _at(base, "AppData/Local/BeamNG.drive").iterdir() if re.fullmatch(r"\d+\.\d+", d.name)]
            if old:
                return _at(max(old, key=lambda d: [int(n) for n in d.name.split(".")]), m[1])
        except OSError:
            pass
    m = re.match(r"(AppData/Roaming/Microsoft Flight Simulator(?: 2024)?)/Packages/(.+)", rel)
    if m:                                       # its packages may have been put elsewhere
        try:
            said = re.search(r'InstalledPackagesPath\s+"([A-Za-z]):\\?([^"]*)"',
                             _at(base, m[1] + "/UserCfg.opt").read_text(encoding="utf-8", errors="replace"))
        except OSError:
            said = None
        if said:
            drive = base.parents[2] / "dosdevices" / (said[1].lower() + ":")
            if drive.exists():
                return _at(drive.resolve(), "/".join(p for p in said[2].split("\\") if p) + "/" + m[2])
    return _at(base, rel)


def fit(store, users: List[Path], on, told: Dict[str, List[str]]) -> List[str]:
    """The player's folders as the mods that are on need them. Returns what's
    ours there now ("size:time:path"). A file the player or the game changed
    since stays as it is while its mod is on."""
    from plunderhub.core.mod_install import _clone, _put
    had = {t.split(":", 2)[2]: t for t in told.get("user", [])}
    want: Dict[str, Path] = {rel: store.home / m.id / rel for m in on for rel in m.files if rel.startswith(USER + "/")}
    mark = {}
    for rel, src in want.items():
        st = src.stat()
        mark[rel] = f"{st.st_size}:{st.st_mtime_ns}:{rel}"
    linux = native(store.game)
    places = [(linux[1], linux[0] + "/")] if linux else [(u, "") for u in users]
    kept = store.home / "player"
    if want.keys() - had.keys():                    # written down first: cut off in the middle it's still known
        store.keep_told({**told, "user": sorted({**mark, **had}.values())})
    for base, cut in places:
        for rel, src in want.items():
            inner = rel[len(USER) + 1:]
            if not inner.startswith(cut):
                continue
            at = _place(base, inner[len(cut):])
            if at.is_file():
                if had.get(rel) == mark[rel]:
                    continue
                if rel not in had:
                    if at.name == "Resource.cfg":
                        continue                    # theirs does the same
                    _clone(at, kept / rel)
            at.parent.mkdir(parents=True, exist_ok=True)
            _put(src, at)
        for rel in had.keys() - want.keys():
            inner = rel[len(USER) + 1:]
            if not inner.startswith(cut):
                continue
            at = _place(base, inner[len(cut):])
            if (kept / rel).is_file():
                at.parent.mkdir(parents=True, exist_ok=True)
                _put(kept / rel, at)
                continue
            at.unlink(missing_ok=True)
            for up in list(at.parents)[:len(PurePosixPath(inner).parts) - 3]:       # a mod's own folder, never Mods' parent
                try:
                    if up.name.lower() in ("mods", "mod", "packages", "override", "assets"):
                        break
                    up.rmdir()
                except OSError:
                    break
    for rel in had.keys() - want.keys():
        (kept / rel).unlink(missing_ok=True)
    if mark.keys() != had.keys():
        logger.info(f"Mods: {store.game.name}: {len(mark)} files in the player's folders")
    return sorted(mark.values())
