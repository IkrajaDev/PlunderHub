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
"""What a mod's installer wrote into Windows' registry, for the game's prefix.

The installer runs in a helper Windows (mod_install.Job). Its keys become a
file of the mod, under HOME in the game's folder - so they come and go with
it - and fit() writes them into the prefix, or takes them back. Windows' own
keys, and the list of installed programs, aren't the game's: left out."""

import json
import re
import uuid
from pathlib import Path
from typing import Dict, List

from plunderhub.core.part_job import Reg, reg_diff, reg_undo

HOME = ".plunderhub-registry"
_FILES = ("user.reg", "system.reg")
_GAMES = re.compile(r"\[software\\\\(wow6432node\\\\)?(?!(microsoft|wine|classes|wow6432node|khronos|policies|clients|odbc|"
                    r"registeredapplications|valve|netscape|mozilla|gecko|openxr|intel|nvidia corporation|ati technologies|amd)\b)", re.I)


def read(prefix: Path) -> Dict[str, Reg]:
    return {name: Reg.read(prefix / name) for name in _FILES}


def wrote(before: Dict[str, Reg], prefix: Path, game: Path, work: Path) -> Dict[str, Path]:
    """{its place in the game: the file}, {} when it wrote nothing of the game's."""
    there = "Z:" + "".join("\\\\" + "".join(c if ord(c) < 128 else f"\\x{ord(c):04x}" for c in part) for part in game.parts[1:])
    out: Dict[str, Dict[str, Dict[str, str]]] = {}
    for name, old in before.items():
        for key, d in reg_diff(old, Reg.read(prefix / name)).items():
            if d["gone"] or not _GAMES.match(key):
                continue
            values = {n: re.sub(r"G:\\\\Game(?=\\\\|\")", lambda _m: there, new, flags=re.I)
                      for n, (_was, new) in d["values"].items() if new is not None}
            if values:
                out.setdefault(name, {})[key] = values
    if not out:
        return {}
    at = work / f"{uuid.uuid4().hex[:10]}.json"
    at.write_text(json.dumps(out), encoding="utf-8")
    return {f"{HOME}/{at.name}": at}


def files(mods) -> List[str]:
    return [rel for m in mods for rel in m.files if rel.startswith(HOME + "/")]


def fit(store, prefix: Path, on, told: List[str]) -> List[str]:
    """The prefix's registry as the mods that are on need it; returns those that are in it."""
    want = {rel: store.home / m.id / rel for m in on for rel in m.files if rel.startswith(HOME + "/")}
    undo = lambda rel: store.home / "registry" / rel.rpartition("/")[2]
    if set(want) == set(told):
        return told
    now = {name: Reg.read(prefix / name) for name in _FILES}
    before = {name: {k: dict(v[1]) for k, v in reg.keys.items()} for name, reg in now.items()}
    for rel in [r for r in told if r not in want]:
        try:
            for name, diff in json.loads(undo(rel).read_text(encoding="utf-8")).items():
                reg_undo(now[name], diff)
        except (OSError, ValueError, KeyError):
            continue
    for rel in [r for r in want if r not in told]:
        notes = {}
        for name, keys in json.loads(want[rel].read_text(encoding="utf-8")).items():
            if name not in _FILES:
                continue
            spelled = {k.lower(): k for k in now[name].keys}
            for key, values in keys.items():
                real = spelled.get(key.lower(), key)
                here = now[name].keys.get(real)
                notes.setdefault(name, {})[real] = {"head": list(here[0]) if here else None, "gone": False, "values": {
                    n: [here[1].get(n) if here else None, v] for n, v in values.items()}}
                if here is None:
                    here = now[name].keys[real] = [[real], {}]
                here[1].update(values)
        undo(rel).parent.mkdir(parents=True, exist_ok=True)
        undo(rel).write_text(json.dumps(notes), encoding="utf-8")
    for name, reg in now.items():
        if {k: v[1] for k, v in reg.keys.items()} != before[name]:
            reg.write(prefix / name)
    for rel in [r for r in told if r not in want]:
        undo(rel).unlink(missing_ok=True)
    return list(want)
