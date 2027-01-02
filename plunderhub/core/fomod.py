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
"""Mods that ask: an archive with fomod/ModuleConfig.xml (Skyrim, Fallout,
but The Witcher 3's and Cyberpunk's too) says in it which of its files go in
for which answers. This reads it, tells what to ask, and from the answers
makes {path in the game's mod folder: file}.

Read as fomod-docs' schema 5.x has it; what real files get wrong is let go:
a wrong encoding, other upper and lower case, "\\" in paths, no order given."""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

CONFIG = "fomod/moduleconfig.xml"
ONE, AT_MOST_ONE, AT_LEAST_ONE, ALL, ANY = ("SelectExactlyOne", "SelectAtMostOne", "SelectAtLeastOne", "SelectAll",
                                            "SelectAny")
Picked = Dict[Tuple[int, int], Set[int]]        # (step, group) -> its options that are on


@dataclass
class Option:
    name: str
    about: str
    picture: str
    node: ET.Element = field(repr=False, default=None)


@dataclass
class Group:
    name: str
    kind: str
    options: List[Option]


@dataclass
class Step:
    name: str
    groups: List[Group]
    visible: Optional[ET.Element] = field(repr=False, default=None)


def _text(node: Optional[ET.Element]) -> str:
    return re.sub(r"[ \t]+", " ", (node.text or "")).strip() if node is not None else ""


def _ordered(parent: Optional[ET.Element], tag: str) -> List[ET.Element]:
    """Its children in the order it asks for: by name, unless it's Explicit."""
    if parent is None:
        return []
    found = parent.findall(tag)
    order = parent.get("order", "Ascending")
    if order == "Explicit":
        return found
    return sorted(found, key=lambda n: n.get("name", "").lower(), reverse=order == "Descending")


def _parse(data: bytes) -> ET.Element:
    try:
        return ET.fromstring(data)
    except (ET.ParseError, ValueError, LookupError):
        pass
    for enc in ("utf-8-sig", "utf-16", "cp1252"):       # it isn't what its first line says
        try:
            text = data.decode(enc)
            return ET.fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", text.lstrip("\ufeff")))
        except (UnicodeError, ET.ParseError, ValueError):
            continue
    raise ValueError("unreadable ModuleConfig.xml")


class Fomod:
    def __init__(self, files: Dict[str, Path], in_game: Callable[[str], bool] = lambda _path: False):
        """files: the unpacked archive; in_game: whether the game's mod
        folder has this file. ValueError when it's none or can't be read."""
        config = next((p for p in files if ("/" + p.lower()).endswith("/" + CONFIG)), None)
        if config is None:
            raise ValueError("no ModuleConfig.xml")
        self.root = config[:len(config) - len(CONFIG)]
        self.files = {p[len(self.root):].lower(): (p[len(self.root):], f) for p, f in files.items()
                      if p.startswith(self.root)}
        self.in_game = in_game
        self.xml = _parse(files[config].read_bytes())
        self.name = _text(self.xml.find("moduleName"))
        self.steps = [Step(s.get("name", ""), [
            Group(g.get("name", ""), g.get("type", ANY), [
                Option(o.get("name", ""), _text(o.find("description")),
                       (o.find("image").get("path", "") if o.find("image") is not None else ""), o)
                for o in _ordered(g.find("plugins"), "plugin")])
            for g in _ordered(s.find("optionalFileGroups"), "group")], s.find("visible"))
            for s in _ordered(self.xml.find("installSteps"), "installStep")]

    # what's asked ------------------------------------------------------------------------------

    def _flags(self, picked: Picked, before: Optional[int] = None) -> Dict[str, str]:
        flags: Dict[str, str] = {}
        for s, step in enumerate(self.steps[:before]):
            if not self._holds(step.visible, flags):
                continue
            for g, group in enumerate(step.groups):
                for o in sorted(picked.get((s, g), ())):
                    for flag in group.options[o].node.findall("conditionFlags/flag"):
                        flags[flag.get("name", "")] = (flag.text or "").strip()
        return flags

    def _holds(self, node: Optional[ET.Element], flags: Dict[str, str]) -> bool:
        if node is None:
            return True
        inner = node.find("dependencies")
        if node.tag not in ("dependencies", "moduleDependencies") and inner is not None and len(node) == 1:
            node = inner
        said = []
        for d in node:
            if d.tag == "flagDependency":
                said.append(flags.get(d.get("flag", ""), "") == (d.get("value") or ""))
            elif d.tag == "fileDependency":
                there = self.in_game((d.get("file") or "").replace("\\", "/"))
                said.append(there == (d.get("state", "Active") == "Active"))
            elif d.tag == "dependencies":
                said.append(self._holds(d, flags))
            elif d.tag in ("gameDependency", "fommDependency", "foseDependency"):
                said.append(True)           # the versions: not known here
        return not said or (any(said) if node.get("operator", "And") == "Or" else all(said))

    def kind(self, option: Option, flags: Dict[str, str]) -> str:
        """Required, Recommended, Optional, CouldBeUsable or NotUsable."""
        about = option.node.find("typeDescriptor")
        if about is None:
            return "Optional"
        plain = about.find("type")
        if plain is not None:
            return plain.get("name", "Optional")
        depends = about.find("dependencyType")
        if depends is None:
            return "Optional"
        for pattern in depends.findall("patterns/pattern"):
            if self._holds(pattern.find("dependencies"), flags):
                return pattern.find("type").get("name", "Optional") if pattern.find("type") is not None else "Optional"
        default = depends.find("defaultType")
        return default.get("name", "Optional") if default is not None else "Optional"

    def usual(self, s: int, picked: Picked) -> None:
        """Step s as it opens: what it recommends, unless it was answered."""
        flags = self._flags(picked, s)
        for g, group in enumerate(self.steps[s].groups):
            if (s, g) in picked:
                continue
            kinds = [self.kind(o, flags) for o in group.options]
            on = {i for i, k in enumerate(kinds) if k == "Required" or group.kind == ALL} or \
                {i for i, k in enumerate(kinds) if k == "Recommended"}
            if group.kind in (ONE, AT_LEAST_ONE) and not on:
                on = {next((i for i, k in enumerate(kinds) if k != "NotUsable"), 0)} if kinds else set()
            picked[(s, g)] = {min(on)} if group.kind in (ONE, AT_MOST_ONE) and on else on

    def next(self, s: int, picked: Picked) -> Optional[int]:
        """The next step to show after s (-1: the first), None after the last."""
        for n in range(s + 1, len(self.steps)):
            if self.steps[n].groups and self._holds(self.steps[n].visible, self._flags(picked, n)):
                return n
        return None

    def kinds(self, s: int, g: int, picked: Picked) -> List[str]:
        flags = self._flags(picked, s)
        return [self.kind(o, flags) for o in self.steps[s].groups[g].options]

    def picture(self, option: Option) -> Optional[Path]:
        found = self.files.get(option.picture.replace("\\", "/").strip("/").lower())
        return found[1] if found else None

    # what goes in ---------------------------------------------------------------------------------

    def result(self, picked: Picked) -> Dict[str, Path]:
        flags = self._flags(picked)
        todo: List[Tuple[int, ET.Element]] = []

        def take(node: Optional[ET.Element], only: Callable[[ET.Element], bool] = lambda _n: True):
            for n in node if node is not None else ():
                if n.tag in ("file", "folder") and only(n):
                    todo.append((int(n.get("priority") or 0), n))
        take(self.xml.find("requiredInstallFiles"))
        for s, step in enumerate(self.steps):
            seen = self._holds(step.visible, self._flags(picked, s))
            for g, group in enumerate(step.groups):
                for o, option in enumerate(group.options):
                    if seen and o in picked.get((s, g), ()):
                        take(option.node.find("files"))
                    else:
                        usable = self.kind(option, self._flags(picked, s)) != "NotUsable"
                        take(option.node.find("files"), lambda n: n.get("alwaysInstall") in ("true", "1")
                             or usable and n.get("installIfUsable") in ("true", "1"))
        for pattern in self.xml.findall("conditionalFileInstalls/patterns/pattern"):
            if self._holds(pattern.find("dependencies"), flags):
                take(pattern.find("files"))
        out: Dict[str, Tuple[str, Path]] = {}
        for _priority, n in sorted(todo, key=lambda t: t[0]):       # the later one lies on top
            source = (n.get("source") or "").replace("\\", "/").strip("/")
            to = n.get("destination")
            to = source if to is None else to.replace("\\", "/").strip("/")
            if n.tag == "file":
                found = self.files.get(source.lower())
                if found:
                    to = to or source.rpartition("/")[2]
                    out[to.lower()] = (to, found[1])
                continue
            start = source.lower() + "/" if source else ""
            for low, (path, f) in self.files.items():
                if low.startswith(start) and not low.startswith("fomod/"):
                    at = (to + "/" if to else "") + path[len(start):]
                    out[at.lower()] = (at, f)
        return dict(out.values())
