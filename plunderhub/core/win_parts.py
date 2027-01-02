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

"""The Windows parts a game can be given (Visual C++, .NET, DirectX, fonts...):
what Winetricks knows, as a list that can be searched by a part's name or by
the name of a missing .dll, and put in without Winetricks' own windows.

The list is read from the winetricks script itself - the one in Proton-GE
(protonfixes/winetricks, run by "umu-run winetricks"), else the system's."""

import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import List, Optional, Set, Tuple

from plunderhub.core.utils import which

# the ones asked for most, in the order shown before anything is typed
POPULAR = ("vcrun2022", "dotnet48", "d3dx9", "d3dcompiler_47", "corefonts", "xact")


@dataclass(frozen=True)
class Part:
    verb: str
    title: str
    kind: str                       # dlls or fonts
    dlls: Tuple[str, ...] = ()
    year: str = ""


def script(proton: Optional[Path]) -> Optional[Path]:
    """The winetricks that will run: the Proton build's, else the system's."""
    if proton is not None and (Path(proton) / "protonfixes/winetricks").is_file():
        return Path(proton) / "protonfixes/winetricks"
    found = which("winetricks")
    return Path(found) if found else None


def parts(winetricks: Path) -> List[Part]:
    text = winetricks.read_text(encoding="utf-8", errors="replace")
    out = []
    for m in re.finditer(r"^w_metadata (\S+) (dlls|fonts) \\\n((?:.*\\\n)*.*)", text, re.M):
        title = re.search(r'^\s*title="([^"]*)"', m[3], re.M)
        if not title or "$" in title[1] or "deprecated" in title[1].lower():
            continue
        year = re.search(r'year="(\d{4})', m[3])
        names = re.findall(r"[\w?-]+\.(?:dll|ocx)", m[3], re.I)
        short = re.sub(r"\s*\([^()]*\.dll.*$", "", title[1]).strip()
        out.append(Part(m[1], short, m[2], tuple(dict.fromkeys(n.lower() for n in names)), year[1] if year else ""))
    return out


def search(all_parts: List[Part], words: str, limit: int = 12) -> List[Part]:
    """By name, or by a file: "msvcp140", "d3dx9_43.dll"... The newest first
    among equals - a newer Visual C++ covers the older ones' files."""
    words = words.strip().lower()
    if not words:
        by = {p.verb: p for p in all_parts}
        return [by[v] for v in POPULAR if v in by]
    stem = re.sub(r"\.(dll|ocx)$", "", words)
    scored = []
    for p in all_parts:
        files = [re.sub(r"\.(dll|ocx)$", "", d) for d in p.dlls]
        if p.verb.lower() == stem:
            score = 4
        elif any(f == stem or "?" in f and re.fullmatch(re.escape(f).replace(r"\?", "."), stem) for f in files):
            score = 3
        elif all(w in f"{p.verb} {p.title}".lower() for w in stem.split()):
            score = 2
        elif len(stem) > 3 and any(f.startswith(stem) for f in files):
            score = 1
        else:
            continue
        scored.append((-score, p.verb not in POPULAR, -int(p.year or 0), len(p.title), p))
    found = [s[-1] for s in sorted(scored, key=lambda s: s[:-1])]
    # a file's name: the one part that's best for it, not five editions to choose from
    return found[:1] if re.search(r"\.(dll|ocx)$", words) else found[:limit]


def installed(prefix: Path) -> Set[str]:
    """What Winetricks wrote down as put into the prefix."""
    try:
        return set((Path(prefix) / "winetricks.log").read_text(encoding="utf-8", errors="replace").split())
    except OSError:
        return set()


def windows_now(prefix: Path) -> str:
    """The Windows version the prefix says it is: a winetricks verb, "" unknown."""
    def read(name: str) -> str:
        try:
            return (Path(prefix) / name).read_text(encoding="latin-1")
        except OSError:
            return ""
    own = re.search(r"^\[Software\\\\Wine\][^\n]*\n(?:(?!\[)[^\n]*\n)*?\"Version\"=\"(\w+)\"", read("user.reg"), re.M)
    if own:
        return own[1]
    build = re.search(r'"CurrentBuild(?:Number)?"="(\d+)"', read("system.reg"))
    n = int(build[1]) if build else 0
    return "win11" if n >= 22000 else "win10" if n >= 10000 else "win81" if n >= 9600 else "win7" if n >= 7600 else \
        "winxp" if n in (2600, 3790) else ""


def own_window(prefix: Path) -> bool:
    """Whether the game runs in a window of Wine's own (a virtual desktop)."""
    try:
        text = (Path(prefix) / "user.reg").read_text(encoding="latin-1")
    except OSError:
        return False
    return re.search(r"^\[Software\\\\Wine\\\\Explorer\][^\n]*\n(?:(?!\[)[^\n]*\n)*?\"Desktop\"=\"\w", text, re.M) is not None


@lru_cache(maxsize=400)
def _recipe(winetricks: Path, _mtime: float, verb: str) -> str:
    """What the script does for the verb."""
    m = re.search(rf"^load_{re.escape(verb)}\(\)\n\{{\n(.*?)^\}}", winetricks.read_text(encoding="utf-8", errors="replace"),
                  re.M | re.S)
    return m[1] if m else ""


def _recipe_of(winetricks: Path, verb: str) -> str:
    try:
        return _recipe(winetricks, winetricks.stat().st_mtime, verb)
    except OSError:
        return ""


def steps(winetricks: Path, verb: str) -> List[str]:
    """The packages a part is made of, in order, itself the last."""
    out = []
    for m in re.finditer(r"^\s*w_call (\w+)\s*$", _recipe_of(winetricks, verb), re.M):
        if m[1] != verb and not re.fullmatch(r"win\w+", m[1]):        # (a Windows version set for it is no package)
            out += [v for v in steps(winetricks, m[1]) if v not in out]
    return out + [verb]


def _builtin(path: Path) -> Optional[bool]:
    """Whether the .dll is Wine's own (it says so), None without one."""
    try:
        if path.is_symlink():
            return True             # into the Proton build
        with open(path, "rb") as f:
            return f.read(96)[64:].startswith((b"Wine builtin DLL", b"Wine placeholder DLL"))
    except OSError:
        return None


def _dotnet_now(prefix: Path) -> Tuple[int, ...]:
    """Microsoft's .NET 4.x in the prefix (Wine's Mono has no clr.dll): its version."""
    for folder in ("Framework64", "Framework"):
        try:
            data = (Path(prefix) / "drive_c/windows/Microsoft.NET" / folder / "v4.0.30319/clr.dll").read_bytes()
        except OSError:
            continue
        at = data.rfind("FileVersion".encode("utf-16-le"))
        m = re.match(r"\D*(\d+)\.(\d+)\.(\d+)", data[at + 22:at + 90].decode("utf-16-le", "ignore")) if at >= 0 else None
        if m:
            return tuple(int(g) for g in m.groups())
    return ()


def there(prefix: Path, part: Part, winetricks: Path, proton: Optional[Path]) -> str:
    """"real": Microsoft's own is in the prefix, whoever put it there (the
    game's setup, Winetricks); "own": Wine or Proton brings its own version
    of it; "" neither."""
    windows = Path(prefix) / "drive_c/windows"
    if m := re.fullmatch(r"dotnet4(\d)(\d?)", part.verb):
        now = _dotnet_now(prefix)
        want = (4, int(m[1]), 9000 if m[1] == "8" and m[2] else int(m[2] or 0) if m[1] != "8" else 0)
        # 4.0 is the only one whose files say 4.0; 4.5.1 to 4.7.2 number theirs too unevenly to tell apart
        return "real" if now and now[:2] >= want[:2] and (m[1] != "8" or now >= want) else ""
    if part.verb.startswith("dotnet"):
        return ""
    if part.verb == "corefonts":
        if sum((windows / "Fonts" / f).is_file() and not (windows / "Fonts" / f).is_symlink()
               for f in ("arial.ttf", "Arial.TTF", "times.ttf", "Times.TTF", "verdana.ttf", "Verdana.TTF")) >= 3:
            return "real"
        return "own" if proton and (Path(proton) / "files/share/fonts/arial.ttf").is_file() else ""
    names = set()                   # the files it makes the game take from it, else the ones it's listed with
    for m in re.finditer(r"^\s*w_override_dlls \S+ (.+)$", _recipe_of(winetricks, part.verb), re.M):
        names |= {n.lower() for n in m[1].split() if re.fullmatch(r"[\w.-]+", n)}
    found = []
    names = names or {d.rpartition(".")[0] for d in part.dlls if d.endswith(".dll") and "?" not in d}
    for n in names:
        kinds = [k for k in (_builtin(windows / f / f"{n}.dll") for f in ("system32", "syswow64")) if k is not None]
        if kinds:
            found.append(all(kinds))
    if not found or len(found) * 2 < len(names):
        return ""
    return "real" if found.count(False) * 2 > len(found) else "own"
