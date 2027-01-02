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
"""What a mod that's on needs and the game hasn't got: its loader, or another
mod. Told from where its files lie and from what they say of themselves."""

import json
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

from plunderhub.core import bg3
from plunderhub.core.mod_prefix import bethesda, masters

Need = Tuple[str, Optional[str]]        # its name, where its maker gives it out

_HUB = "https://github.com/"
# files of the mod -> (name, one of these lies in the game when it's there, page)
_LOADERS = (
    (r"(.*/)?bepinex/(plugins|patchers)/.+\.dll", "BepInEx", r"(.*/)?bepinex/core/.+\.dll", _HUB + "BepInEx/BepInEx/releases"),
    (r".*/binaries/win[^/]+/(ue4ss/)?mods/[^/]+/(scripts/main\.lua|dlls/main\.dll)", "UE4SS", r".*ue4ss\.dll",
     _HUB + "UE4SS-RE/RE-UE4SS/releases"),
    (r"data/skse/plugins/.+\.dll", "SKSE", r"skse(64)?_loader\.exe", "https://skse.silverlock.org"),
    (r"data/f4se/plugins/.+\.dll", "F4SE", r"f4se_loader\.exe", "https://f4se.silverlock.org"),
    (r"data/nvse/plugins/.+\.dll", "xNVSE", r"nvse_loader\.exe", _HUB + "xNVSE/NVSE/releases"),
    (r"data/fose/plugins/.+\.dll", "FOSE", r"fose_loader\.exe", "https://fose.silverlock.org"),
    (r"data/obse/plugins/.+\.dll", "xOBSE", r"obse_(loader\.exe|1_2_416\.dll)", _HUB + "llde/xOBSE/releases"),
    (r"data/sfse/plugins/.+\.dll", "SFSE", r"sfse_loader\.exe", "https://sfse.silverlock.org"),
    (r"(natives|reframework)/.+", "REFramework", r"dinput8\.dll", _HUB + "praydog/REFramework-nightly/releases"),
    (r"(game/)?mods?/((parts|chr|event|map|msg|menu|sfx|sound|sd|param|action|script|material|asset|obj)/.+|regulation\.bin)", "Mod Engine",
     r"(game/)?(modengine2_launcher\.exe|modengine\.ini)", _HUB + "soulsmods/ModEngine2/releases"),
    (r"r6/scripts/.+\.reds", "redscript", r"engine/tools/scc\.exe", _HUB + "jac3km4/redscript/releases"),
    (r"red4ext/plugins/.+\.dll", "RED4ext", r"red4ext/red4ext\.dll", _HUB + "wopss/RED4ext/releases"),
    (r"bin/x64/plugins/cyber_engine_tweaks/mods/.+", "Cyber Engine Tweaks", r"bin/x64/plugins/cyber_engine_tweaks\.asi",
     _HUB + "maximegmd/CyberEngineTweaks/releases"),
    (r"r6/tweaks/.+\.(ya?ml|tweak)", "TweakXL", r"red4ext/plugins/tweakxl/tweakxl\.dll", _HUB + "psiberx/cp2077-tweak-xl/releases"),
    (r"archive/pc/mod/.+\.xl", "ArchiveXL", r"red4ext/plugins/archivexl/archivexl\.dll", _HUB + "psiberx/cp2077-archive-xl/releases"),
)
_SMAPI = ("SMAPI", "https://smapi.io")
_BG3SE = ("Script Extender", _HUB + "Norbyte/bg3se/releases")
# modules that come with Baldur's Gate 3
_LARIAN = re.compile(r"(gustav(dev|x)?|shared(dev)?|honourx?|mainui|engine|game|diceset_\w+|modbrowser|crossplayui|photomode)$", re.I)


def _json(path: Path) -> Dict:
    """SMAPI takes comments and a comma too many; so do its mods' authors."""
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        text = re.sub(r'("(?:[^"\\]|\\.)*")|/\*.*?\*/|//[^\n]*', lambda m: m[1] or "", text, flags=re.S)
        data = json.loads(re.sub(r",(\s*[}\]])", r"\1", text))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _any(d: Dict, name: str):
    return next((v for k, v in d.items() if k.lower() == name.lower()), None)


# who can use Mod Engine: other games have a folder called "mods/script" too
_SOULS = re.compile(r"(.*/)?(eldenring|nightreign|darksoulsiii|sekiro|armoredcore6)\.exe$", re.I)
Token = Tuple[str, str]             # "loader", "plugin", "uid", "thunder" or "uuid", and which


def _gives(files: Iterable[str]) -> Set[Token]:
    """What the files (lower case) bring for others."""
    out: Set[Token] = set()
    for f in files:
        for _files, name, loader, _page in _LOADERS:
            if re.fullmatch(loader, f):
                out.add(("loader", name))
        if f in ("stardewmoddingapi.dll", "stardewmoddingapi.exe"):
            out.add(("loader", _SMAPI[0]))
        elif f == "bin/dwrite.dll":
            out.add(("loader", _BG3SE[0]))
        elif re.fullmatch(r"data( files)?/[^/]+\.es[pml]", f):
            out.add(("plugin", f))
        elif "bepinex/plugins/" in f:
            out.add(("thunder", f.split("bepinex/plugins/")[1].partition("/")[0]))
    return out


def _about(files: Dict[str, Path], stardew: bool) -> Tuple[Set[Token], List[Tuple[Token, str, Optional[str]]]]:
    """What the mods' own manifests bring, and ask for."""
    gives, asks = set(), []
    for low, path in files.items():
        if stardew and re.fullmatch(r"mods/.+/manifest\.json", low):
            about = _json(path)
            uid = _any(about, "UniqueID")
            if not uid:
                continue
            gives.add(("uid", str(uid).lower()))
            asks.append((("loader", _SMAPI[0]), *_SMAPI))
            needs = [d for d in _any(about, "Dependencies") or () if isinstance(d, dict) and _any(d, "IsRequired") is not False]
            pack = _any(about, "ContentPackFor")
            for d in needs + ([pack] if isinstance(pack, dict) else []):
                need = str(_any(d, "UniqueID") or "")
                if need:
                    asks.append((("uid", need.lower()), "Content Patcher" if need.lower() == "pathoschild.contentpatcher" else need, None))
        elif re.fullmatch(r"(.*/)?bepinex/plugins/[^/]+/manifest\.json", low):
            about = _json(path)
            gives.add(("thunder", str(_any(about, "name")).lower()))
            for need in _any(about, "dependencies") or ():
                parts = str(need).split("-")            # Author-Name-1.2.3
                if len(parts) == 3 and not parts[1].lower().startswith("bepinex"):
                    asks.append((("thunder", parts[1].lower()), parts[1].replace("_", " "), None))
    return gives, asks


def _there(token: Token, have: Set[Token]) -> bool:
    if token in have:
        return True
    kind, name = token
    return kind == "thunder" and any(k == kind and (h.endswith("-" + name) or f"-{name}-" in h) for k, h in have)


def missing(store) -> Dict[str, List[Need]]:
    """Mod id -> what it lacks, for the mods that are off too. A need with an empty
    page is here already, but off or waiting for something itself."""
    mods = store.load()
    if not mods:
        return {}
    from plunderhub.core.mod_install import GameIndex
    index = GameIndex(store.game)
    ours = {rel.lower() for rel, f in store.files.items() if not f.get("had")}
    base = {low: store.game / rel for low, rel in index.files.items() if low not in ours}
    stardew = bool({"stardew valley.exe", "stardewvalley", "stardew valley.dll"} & index.files.keys())
    souls = any(_SOULS.match(f) for f in index.files)
    plugins = bethesda(store.game) is not None or "morrowind.exe" in index.files
    larian = bg3.is_it(store.game)
    here = _gives(base) | _about(base, stardew)[0]
    if larian:
        here |= {("uuid", u) for u in set(bg3.known_modules(store)) - set(store.told.get("modules", []))}
    gives: Dict[str, Set[Token]] = {}
    asks: Dict[str, List[Tuple[Token, str, Optional[str]]]] = {}
    for mod in mods:
        files = {rel.lower(): store.home / mod.id / rel for rel in mod.files}
        given, asked = _about(files, stardew)
        gives[mod.id], asks[mod.id] = given | _gives(files), asked
        for wants, name, _loader, page in _LOADERS:
            if (name != "Mod Engine" or souls) and any(re.fullmatch(wants, f) for f in files):
                asked.append((("loader", name), name, page))
        if plugins:
            for low, path in files.items():
                if re.fullmatch(r"data( files)?/[^/]+\.es[pml]", low):
                    asked += [(("plugin", low.rpartition("/")[0] + "/" + need.lower()), need, None) for need in masters(path)[0]]
        if larian:
            for rel in bg3.paks([mod]):
                for m in bg3.modules(store.home / mod.id / rel) or ():
                    gives[mod.id].add(("uuid", m.uuid))
                    if m.script:
                        asked.append((("loader", _BG3SE[0]), *_BG3SE))
                    asked += [(("uuid", need), m.called.get(need) or need, None) for need in m.needs
                              if not _LARIAN.match(m.called.get(need, ""))]

    def lacks(mod_id: str, have: Set[Token]) -> Dict[str, Optional[str]]:
        return {name: page for token, name, page in reversed(asks[mod_id]) if not _there(token, have)}
    out: Dict[str, List[Need]] = {}
    everything = here.union(*gives.values())
    for mod in mods:
        if (found := lacks(mod.id, everything)):
            out[mod.id] = list(reversed(found.items()))
    # the largest set of mods that have all they need among themselves
    def left(some: Set[str]) -> Dict[str, List[Need]]:
        """Those of some that can't be on, and why."""
        some, why = set(some), {}
        while True:
            have = here.union(*(gives[i] for i in some))
            gone = {i: [(name, "") for name in reversed(found)] for i in some if (found := lacks(i, have))}
            if not gone:
                return why
            some -= gone.keys()
            why.update(gone)
    real = set(out)
    on = {m.id for m in mods if (m.on or m.waits) and m.id not in real}
    out.update(left(on))
    for mod in mods:
        if mod.id not in on and mod.id not in real:     # off by the player: could it be switched on?
            why = left(on | {mod.id})
            if mod.id in why:
                out[mod.id] = why[mod.id]
    return out


def settle(store) -> bool:
    """A mod that lacks something waits, switched off, and is on again by
    itself once it's there. True when one was switched."""
    lacks, changed = missing(store), False
    for mod in store.load():
        if mod.on and mod.id in lacks:
            store.switch(mod.id, False, waits=True)
        elif mod.waits and mod.id not in lacks:
            store.switch(mod.id, True)
        else:
            continue
        changed = True
    return changed
