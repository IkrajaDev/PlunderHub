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

"""Mods, patches and translations put into a game from one dropped file.

The player's game isn't what an installer runs on:
  1. an installer runs in a Windows of its own (a helper prefix, never the
     game's), where G:\\Game is a mirror of the game - a copy that shares
     its blocks with the game (reflink: btrfs, XFS), so 60 GB takes no time
     and no room. Without reflinks G: is an empty folder first, a real copy
     when the installer wants to see the game.
  2. what it changed on G: - or put somewhere else on C:, when it didn't
     ask or wasn't told - is the mod's payload. An archive's payload is
     what's in it, its place in the game found from the game's own files.
  3. the payload goes into the game in one step: every file it replaces is
     kept, so a mod can be switched off and taken out again.

Inno Setup, NSIS and .msi installers run by themselves (silent, with G: as
their folder); one that refuses, or is of no known kind, gets its window,
with G: filled in where its kind allows it. A Windows part missing from the
helper (told from Wine's log) is put in and the installer runs again.

Nothing here touches GTK; Job runs on a thread of its own."""

import filecmp
import json
import mmap
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
import zipfile
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from plunderhub.core import bg3, mod_known, mod_registry
from plunderhub.core.utils import cp_shares, cp_words, which
from plunderhub.logging_setup import logger

INSTALLERS = (".exe", ".msi")
ARCHIVES = (".zip", ".7z", ".rar", ".tar", ".gz", ".xz", ".bz2", ".tgz")
STORE = ".plunderhub-mods"          # beside the game's folder, so on its own file system
COPY_LIMIT = 30 * 1024 ** 3         # without reflinks: a game up to this big is really copied

# not the mod's: what its archive has beside it, what an installer leaves for its own uninstaller
_PAPERS = (".txt", ".nfo", ".url", ".md", ".pdf", ".rtf", ".doc", ".docx", ".htm", ".html", ".diz", ".lnk")
_LEFT_BY_SETUP = re.compile(r"^(unins\d{3}\.(exe|dat|msg|ini)|uninst(all)?\.exe)$", re.I)
_JUNK = {"__macosx", ".ds_store", "thumbs.db", "desktop.ini"}

# DLLs games load from their own folder - Wine takes its own instead, till told "native first"
PROXY_DLLS = {"dinput8", "dinput", "version", "winmm", "winhttp", "wininet", "dxgi", "d3d8", "d3d9", "d3d10", "d3d11",
              "d3d12", "ddraw", "dsound", "opengl32", "xinput1_3", "xinput1_4", "xinput9_1_0", "msimg32", "bink2w64", "dwrite",
              "dwmapi", "iphlpapi", "hid", "wsock32", "dbghelp", "uxtheme", "powrprof", "xinput1_1", "xinput1_2"}

# what Wine's log says is missing -> the winetricks verb that brings it
_MISSING = ((re.compile(r"(msvc[pr]1[1-4]\d|vcruntime140|concrt140|mfc14\d)", re.I), "vcrun2022"),
            (re.compile(r"(msvc[pr]100|mfc100)", re.I), "vcrun2010"),
            (re.compile(r"(msvc[pr]90|mfc90)", re.I), "vcrun2008"),
            (re.compile(r"(msvc[pr]80|mfc80)", re.I), "vcrun2005"),
            (re.compile(r"(msvbvm60)", re.I), "vb6run"),
            (re.compile(r"(mfc42)", re.I), "mfc42"),
            (re.compile(r"(d3dx9_\d+)", re.I), "d3dx9"))
_NOT_FOUND = re.compile(r"Library (\S+?)(?:\.dll)? \(which is needed by .*not found", re.I)
_DOTNET = re.compile(r"(Wine Mono is not installed|mscoree.*(not found|failed)|Could not load file or assembly)", re.I)


class ModError(Exception):
    """kind tells the page what to say: no_runner, no_unpacker, password,
    broken, nothing, no_room, running, cancelled, tool (detail: which), failed."""
    def __init__(self, kind: str, detail: str = ""):
        super().__init__(detail or kind)
        self.kind, self.detail = kind, detail


class _Choose(Exception):
    """The mod comes in several versions: the player picks (core/fomod.py)."""


class _Program(Exception):
    """A program among the files: run it, or is it only a part of the mod?"""


# a program that puts the files beside it into the game by itself
_RUN_ME = re.compile(r"setup|install|telep[ií]t|magyar|patch|ford[ií]t|translat|hungarian|(^|[^a-z])hun([^a-z]|$)", re.I)
# ... and ones that only help it, or come along
_HELPERS = re.compile(r"^(xdelta|bspatch|hpatch|ips|7z|unrar|rar|quickbms|wget|curl|vc_?redist|dotnet|ndp\d|dxsetup|dxweb|"
                      r"oalinst|physx|unins|eltavolit|restore|visszaallit|.*(loader|launcher)\.)", re.I)
SCRIPTS = (".bat", ".cmd")
# a backup the patcher made for itself: PlunderHub keeps the originals
_BACKUP = re.compile(r"\.(bak|orig|old|backup)$", re.I)


class _Asked(Exception):
    """The player has to pick a folder: the job's files stay till answer()."""
    def __init__(self, folders: List[str]):
        super().__init__()
        self.folders = folders


# --- what was dropped --------------------------------------------------------------------------

def installer_kind(path: Path) -> str:
    """"inno", "nsis", "msi", or "other" for an .exe of no known kind."""
    if path.suffix.lower() == ".msi":
        return "msi"
    try:
        with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
            if data[:2] != b"MZ":
                raise ModError("broken", path.name)
            if data.find(b"NullsoftInst") >= 0:
                return "nsis"
            if data.find(b"Inno Setup Setup Data") >= 0 or data.find(b"JR.Inno.Setup") >= 0 \
                    or data.find("This installation was built with Inno Setup".encode("utf-16-le")) >= 0:
                return "inno"
    except ValueError:
        raise ModError("broken", path.name)
    return "other"


def _unpackers() -> List[List[str]]:
    return [[p] for p in (which(n) for n in ("7z", "7zz", "7za")) if p] + \
        ([[which("bsdtar")]] if which("bsdtar") else []) + ([[which("unrar")]] if which("unrar") else [])


def unpack(archive: Path, into: Path, password: Optional[str] = None) -> None:
    into.mkdir(parents=True, exist_ok=True)
    if archive.suffix.lower() == ".zip" and not password:
        try:
            with zipfile.ZipFile(archive) as z:
                if any(i.flag_bits & 1 for i in z.infolist()):
                    raise ModError("password")
                if sum(i.file_size for i in z.infolist()) > shutil.disk_usage(into).free:
                    raise ModError("no_room")
                z.extractall(into)          # keeps to the folder whatever the names in it say
                return _only_plain_files(into)
        except (NotImplementedError, zipfile.BadZipFile, RuntimeError, OSError) as e:
            logger.info(f"Mods: {archive.name} isn't for Python's zip reader: {e}")
    tools = _unpackers()
    if not tools:
        raise ModError("no_unpacker")
    said = ""
    for tool in tools:
        name = Path(tool[0]).name
        if name == "unrar" and archive.suffix.lower() != ".rar":
            continue
        if name == "bsdtar":
            cmd = tool + ["-xf", str(archive), "-C", str(into)] + (["--passphrase", password] if password else [])
        elif name == "unrar":
            cmd = tool + ["x", "-y", f"-p{password}" if password else "-p-", str(archive), str(into) + "/"]
        else:
            cmd = tool + ["x", "-y", f"-p{password or ''}", f"-o{into}", str(archive)]
        done = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace")
        if done.returncode == 0:
            return _only_plain_files(into)
        said += done.stderr + done.stdout
        for left in into.iterdir():
            shutil.rmtree(left) if left.is_dir() and not left.is_symlink() else left.unlink()
    logger.info(f"Mods: couldn't unpack {archive.name}: {said[-600:]}")
    raise ModError("password" if re.search(r"password|passphrase|encrypt", said, re.I) else "broken", archive.name)


def _only_plain_files(folder: Path) -> None:
    """A link in an archive could point out of the game: none is kept."""
    for here, dirs, files in os.walk(folder):
        for name in dirs + files:
            p = Path(here) / name
            if p.is_symlink() or not (p.is_dir() or p.is_file()):
                p.unlink()


def _files(folder: Path) -> Dict[str, Path]:
    """{path in the folder: file}, without what computers leave in archives."""
    out = {}
    for here, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d.lower() not in _JUNK]
        for name in files:
            if name.lower() not in _JUNK:
                p = Path(here) / name
                out[p.relative_to(folder).as_posix()] = p
    return out


# --- where it goes -----------------------------------------------------------------------------

class GameIndex:
    """The game's files and folders by their lower-case path: Windows doesn't
    tell Data from data, Linux would make a second folder of it."""

    def __init__(self, root: Path, leave_out: Iterable[str] = ()):
        self.root = root
        self.dirs: Dict[str, str] = {"": ""}
        self.files: Dict[str, str] = {}
        self.by_name: Dict[str, List[str]] = {}
        self.exes: List[Tuple[int, str]] = []
        skip = {p.lower() for p in leave_out}
        for here, dirs, files in os.walk(root):
            rel = os.path.relpath(here, root).replace(os.sep, "/")
            rel = "" if rel == "." else rel + "/"
            for d in dirs:
                self.dirs[(rel + d).lower()] = rel + d
            for f in files:
                path = rel + f
                low = path.lower()
                self.files[low] = path
                if low in skip:
                    continue                  # another mod's: says nothing about where this one goes
                self.by_name.setdefault(f.lower(), []).append(low)
                if low.endswith(".exe") and not re.search(r"unins|redist|crash|setup|launcher", low):
                    try:
                        self.exes.append((os.path.getsize(os.path.join(here, f)), path))
                    except OSError:
                        pass

    def real(self, path: str) -> str:
        """path as the game writes it, as far as it has it."""
        low = path.lower()
        if low in self.files:
            return self.files[low]
        parts = path.split("/")
        for n in range(len(parts) - 1, 0, -1):
            have = self.dirs.get("/".join(parts[:n]).lower())
            if have:
                return have + "/" + "/".join(parts[n:])
        return path

    def dir_ending(self, tail: str) -> Optional[str]:
        hits = [real for low, real in self.dirs.items() if low == tail or low.endswith("/" + tail)]
        return min(hits, key=lambda d: (d.count("/"), len(d))) if hits else None

    def exe_dir(self) -> str:
        return max(self.exes)[1].rpartition("/")[0] if self.exes else ""


@dataclass
class Place:
    strip: str              # the folder of the archive that's the start ("" or "Mod 1.2/")
    target: str             # the folder of the game it goes to ("" = the game's own)
    sure: bool = True


def _under(paths: Iterable[str], start: str) -> List[str]:
    return [p[len(start):] for p in paths if p.startswith(start)]


def find_place(paths: List[str], game: GameIndex) -> Tuple[Optional[Place], List[str]]:
    """Where an archive's files go in the game. (place, []) - or (None, the
    likeliest folders) when neither the game nor the archive tells."""
    mod = [p for p in paths if not ("/" not in p and p.lower().endswith(_PAPERS))]
    mod = mod or list(paths)            # nothing but .txt files: those are the mod
    starts = [""]                       # the folders it may be wrapped in
    while True:
        tops = {p[len(starts[-1]):].partition("/")[0] if "/" in p[len(starts[-1]):] else "" for p in mod}
        loose = [p for p in mod if "/" not in p[len(starts[-1]):] and not p.lower().endswith(_PAPERS)]
        folders = tops - {""}
        if loose or len(folders) != 1:
            break
        starts.append(starts[-1] + folders.pop() + "/")

    found = _by_engine(mod, starts, game)
    if found:
        return found, []

    # the files it replaces say it best: most of them lie in the game the same way
    votes: Counter = Counter()
    for start in starts:
        for p in _under(mod, start):
            low = p.lower()
            for have in game.by_name.get(low.rpartition("/")[2], ())[:200]:
                if have == low or have.endswith("/" + low):
                    votes[(start, have[:len(have) - len(low)].rstrip("/"))] += 1
    if votes:
        # the same count: the least taken off, the place nearest to the top
        ranked = sorted(votes.items(), key=lambda v: (-v[1], len(v[0][0]), v[0][1].count("/")))
        (start, target), n = ranked[0]
        rivals = {t for (s, t), m in ranked if m == n and s == start}
        if len(rivals) > 1 and n < len(_under(mod, start)) + 1 and "/" not in "".join(_under(mod, start)):
            return None, [game.dirs.get(t, t) for t in sorted(rivals, key=lambda t: t.count("/"))[:4]]
        return Place(start, game.dirs.get(target, target)), []

    # new files, but in folders the game has
    for start in starts:
        tops = {p.partition("/")[0].lower() for p in _under(mod, start) if "/" in p}
        if tops and any(t in game.dirs for t in tops):
            return Place(start, ""), []
    for start in reversed(starts[1:] or starts):
        first = start.rstrip("/").rpartition("/")[2].lower()
        if first and game.dir_ending(first) is not None and len(first) > 3:
            return Place(start, game.dir_ending(first)), []
    for start in starts:                # a Mods folder the game has yet to get
        if {p.partition("/")[0].lower() for p in _under(mod, start)} == {"mods"}:
            return Place(start, ""), []
    likely = list(dict.fromkeys(["", game.exe_dir()] + [d for t in ("mods", "data", "content")
                                                        for d in [game.dir_ending(t)] if d]))
    return None, likely[:4]


def _by_engine(mod: List[str], starts: List[str], game: GameIndex) -> Optional[Place]:
    """The rules of engines and mod loaders whose mods bring only new files."""
    low = [p.lower() for p in mod]
    for start in starts:
        inside = _under(low, start.lower())
        tops = {p.partition("/")[0] for p in inside if "/" in p}
        loose = [p for p in inside if "/" not in p]
        ends = {PurePosixPath(p).suffix for p in inside}
        if any(re.fullmatch(r"(sk|f4|nv|fo|ob|sf)se(64|vr)?_loader\.exe", p) for p in loose):       # a script extender
            return Place(start, game.exe_dir())
        # BepInEx, MelonLoader and mod loaders put in beside the game's .exe
        if "bepinex" in tops or "melonloader" in tops or "reframework" in tops:
            return Place(start, game.exe_dir())
        if "content/content0" in game.dirs or "content/content0/bundles" in game.dirs:       # The Witcher 3
            if tops & {"mods", "dlc", "bin", "content"}:
                return Place(start, "")
            if tops and all(t.startswith("mod") for t in tops) and any("/content/" in p for p in inside):
                return Place(start, "Mods")
            if tops and all(t.startswith("dlc") for t in tops) and any("/content/" in p for p in inside):
                return Place(start, "DLC")
            if "content" in tops and start and start.rstrip("/").lower().rpartition("/")[2].startswith("mod"):
                return Place(start[:start.rstrip("/").rfind("/") + 1], "Mods")
        if "archive/pc/content" in game.dirs:                                                 # Cyberpunk 2077
            if tops & {"archive", "bin", "r6", "red4ext", "engine", "mods"}:
                return Place(start, "")
            if any(p.endswith(".archive") for p in loose):
                return Place(start, "archive/pc/mod")
        paks = game.dir_ending("content/paks")                                                # Unreal Engine
        if paks is not None and ends & {".pak", ".ucas", ".utoc"} and loose \
                and not any(p.rpartition("/")[2] in game.by_name for p in inside):
            return Place(start, paks + "/~mods")
        data = game.dirs.get("data")                                                          # Bethesda's
        if data and any(re.fullmatch(r"data/[^/]+\.(esm|ba2|bsa)", f) for f in game.files):
            if "data" in tops:
                return Place(start, "")
            if {PurePosixPath(p).suffix for p in loose} & {".esp", ".esm", ".esl", ".bsa", ".ba2"} or \
                    tops & {"textures", "meshes", "scripts", "interface", "sound", "strings", "skse", "f4se", "obse", "nvse", "fose", "sfse", "seq", "music", "video",
                            "shadersfx", "lodsettings", "mcm", "calientetools", "materials", "programs", "vis", "dialogueviews"}:
                return Place(start, data)
        plugins = game.dir_ending("bepinex/plugins")
        if plugins and loose and ".dll" in ends and not any(Path(p).stem in PROXY_DLLS for p in loose):
            return Place(start, plugins)
        if loose and ".asi" in ends and all(p.endswith((".asi", ".ini", *_PAPERS)) for p in loose):
            return Place(start, game.exe_dir())
        if any(p.endswith(".dll") and p[:-4] in PROXY_DLLS for p in loose) and not \
                any(p in game.by_name for p in loose):
            return Place(start, game.exe_dir())
    return None


# --- the mods of a game ---------------------------------------------------------------------------

@dataclass
class Mod:
    id: str
    name: str
    added: float
    on: bool = True
    files: Dict[str, Dict] = field(default_factory=dict)     # path in the game -> {"had": it replaced a file}
    dlls: List[str] = field(default_factory=list)            # to be loaded native first
    waits: bool = False                                      # off only till it has what it needs (mod_needs.settle)


def _clone(src: Path, dst: Path) -> None:
    """A copy that shares the file's blocks where the file system can. (No
    rights copied: exFAT and NTFS have none, and cp fails on them.)"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not cp_shares():             # Alpine's
        shutil.copyfile(src, dst)
        at = os.stat(src)
        os.utime(dst, ns=(at.st_atime_ns, at.st_mtime_ns))
        return
    subprocess.run(["cp", "--reflink=auto", "--preserve=timestamps", "--", str(src), str(dst)], check=True,
                   stdin=subprocess.DEVNULL, capture_output=True)


def _put(src: Path, dst: Path) -> None:
    """src in dst's place, whole or not at all."""
    part = dst.with_name(f".{dst.name}.ph-part")
    try:
        _clone(src, part)
        try:
            with open(part, "rb") as f:
                runs = f.read(4).startswith((b"\x7fELF", b"#!"))         # a Linux version's program
            os.chmod(part, 0o755 if runs or dst.suffix.lower() in (".exe", ".dll") else 0o644)
        except OSError:
            pass
        os.replace(part, dst)
    finally:
        part.unlink(missing_ok=True)


# what mod loaders write by themselves, no mod's own file (only once the loader is out of the game)
_LOADERS = (("BepInEx/core", ("BepInEx/cache", "BepInEx/LogOutput.log", "BepInEx/LogOutput.log.1", "BepInEx/ErrorLog.log",
                              "BepInEx/config/BepInEx.cfg"),
             ("BepInEx/config", "BepInEx/plugins", "BepInEx/patchers", "BepInEx")),)


class ModStore:
    """What's in one game, beside its folder:
        mods.json   the mods, in the order they were switched on, and the files
                    of theirs that lie in the game now
        <id>/       a mod's files
        orig/       the game's own files that mods replaced - once each
    What belongs at a path is always worked out anew: the file of the last mod
    switched on that has one, else the game's own. So mods on the same file can
    be switched and taken out in any order.

    A file found changed is the player's or the game's: see _look()."""

    def __init__(self, game_dir: Path, version: str = ""):
        """version: the launcher's own word for the installed build, if it has one."""
        self.game, self.version = Path(game_dir).resolve(), version
        self.home = self.game.parent / STORE / self.game.name
        self.list = self.home / "mods.json"
        self.orig = self.home / "orig"
        self.lock = threading.Lock()
        self._read()

    # the list ------------------------------------------------------------------------------

    def _read(self) -> None:
        data = None
        for path in (self.list, self.list.with_suffix(".bak")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self.mods = [Mod(**m) for m in data["mods"]]
                break
            except FileNotFoundError:
                continue
            except (OSError, ValueError, TypeError, KeyError) as e:
                logger.warning(f"Mods: {path} can't be read: {e}")
                data = None
        data = data or {"mods": []}
        self.mods = [Mod(**m) for m in data["mods"]]
        # path -> {"had", "mod", "size", "mtime_ns" of what was put there, "lost": written over since}
        self.files: Dict[str, Dict] = data.get("files", {})
        self.dirs: List[str] = data.get("dirs", [])
        self.stamp: Dict = data.get("stamp", {})
        self.told: Dict[str, List[str]] = data.get("told", {})       # what the game's prefix was told (mod_prefix.py)
        self.scripts_at: float = data.get("scripts_at", 0)           # when a mod with Witcher scripts last came or went

    def _save(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        part = self.list.with_suffix(".part")
        with open(part, "w", encoding="utf-8") as f:
            json.dump({"mods": [asdict(m) for m in self.mods], "files": self.files, "dirs": self.dirs,
                       "stamp": self.stamp, "told": self.told, "scripts_at": self.scripts_at}, f, indent=1, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        if self.list.exists():
            os.replace(self.list, self.list.with_suffix(".bak"))
        os.replace(part, self.list)

    def load(self) -> List[Mod]:
        with self.lock:
            self._read()
            return list(self.mods)

    def keep_told(self, told: Dict[str, List[str]]) -> None:
        with self.lock:
            self._read()
            self.told = told
            self._save()

    def stale_merge(self) -> bool:
        """The Witcher 3's Script Merger made one file of several mods'
        scripts, and those mods have changed since: it has to run again."""
        merged = next((d for m in self.game.glob("[Mm]ods") for d in m.iterdir()
                       if d.name.lower() == "mod0000_mergedfiles"), None)
        if merged is None or not self.scripts_at:
            return False
        made = [f.stat().st_mtime for f in merged.rglob("*") if f.is_file()]
        return bool(made) and max(made) < self.scripts_at

    def _outside(self, rel: str) -> bool:
        """A file the game reads from the player's folder: bg3.fit() puts it there, and
        in the game's own folder its launcher would take it for a damaged game."""
        return bool(bg3.paks_of([rel])) and bg3.is_it(self.game)

    def bring_out(self) -> None:
        """Those of _outside() that were put in the game's folder before (till 2027-01-02)."""
        with self.lock:
            self._read()
            rels = [rel for rel in self.files if self._outside(rel)]
            if rels:
                self._change(self.mods, rels)

    def paths(self) -> Set[str]:
        """The files that are mods' own, not the game's."""
        with self.lock:
            self._read()
            return {p for p, f in self.files.items() if not f["had"]}

    # what the player does --------------------------------------------------------------------

    def add(self, name: str, payload: Dict[str, Path]) -> Mod:
        """payload: path in the game -> the file to put there."""
        with self.lock:
            self._read()
            mod = Mod(uuid.uuid4().hex[:10], name, time.time())
            try:
                for rel, src in payload.items():
                    if rel.startswith("/") or ".." in rel.split("/"):
                        raise ModError("broken", rel)
                    _clone(src, self.home / mod.id / rel)
                    here = self.files.get(rel)
                    mod.files[rel] = {"had": here["had"] if here else (self.game / rel).is_file()}
                mod.dlls = sorted({PurePosixPath(r).stem.lower() for r in payload
                                   if r.lower().endswith(".dll")} & PROXY_DLLS)
                self._change(self.mods + [mod], mod.files)
            except (OSError, subprocess.CalledProcessError) as e:
                shutil.rmtree(self.home / mod.id, ignore_errors=True)
                raise ModError("no_room" if getattr(e, "errno", 0) == 28 else "failed", str(e))
            except ModError:
                shutil.rmtree(self.home / mod.id, ignore_errors=True)
                raise
            return mod

    def adopt(self, name: str, rels: Iterable[str], lies: Optional[Dict[str, Path]] = None) -> Mod:
        """A mod that was in the game already (core/mod_found.py) becomes one of
        ours: a copy of its files is kept, the game isn't touched.
        lies: where those of _outside() are."""
        with self.lock:
            self._read()
            if self.mods:
                self._look()
            mod = Mod(uuid.uuid4().hex[:10], name, time.time())
            try:
                for rel in rels:
                    if rel in self.files:
                        continue            # one of ours lies there, this one's is kept as the original
                    _clone((lies or {}).get(rel, self.game / rel), self.home / mod.id / rel)
                    mod.files[rel] = {"had": False}
                    if self._outside(rel):
                        continue
                    st = (self.game / rel).stat()
                    self.files[rel] = {"had": False, "mod": mod.id, "size": st.st_size, "mtime_ns": st.st_mtime_ns}
                    self.dirs += [str(p) for p in PurePosixPath(rel).parents if str(p) not in (".", *self.dirs)]
            except (OSError, subprocess.CalledProcessError) as e:
                shutil.rmtree(self.home / mod.id, ignore_errors=True)
                self._read()
                raise ModError("no_room" if getattr(e, "errno", 0) == 28 else "failed", str(e))
            mod.dlls = sorted({PurePosixPath(r).stem.lower() for r in mod.files if r.lower().endswith(".dll")} & PROXY_DLLS)
            self.mods.insert(0, mod)        # it was there first: what came later wins
            self.stamp = self._stamp_now()
            self._save()
            return mod

    def taken(self) -> Set[str]:
        """Every path our mods have a file for, in the game now or not."""
        with self.lock:
            self._read()
            return set(self.files) | {rel for m in self.mods for rel in m.files} | \
                {t.split(":", 2)[2] for t in self.told.get("patches", [])}

    def conflicts(self) -> Dict[str, Dict[str, int]]:
        """Mod -> the mods whose files lie over its own now, and how many."""
        with self.lock:
            self._read()
            out: Dict[str, Dict[str, int]] = {}
            on = [m for m in self.mods if m.on]
            for i, mod in enumerate(on):
                for rel in mod.files:
                    top = next((m for m in reversed(on[i + 1:]) if rel in m.files), None)
                    if top is not None and ("/" in rel or not rel.lower().endswith(_PAPERS)) and \
                            not self._equal(self.home / mod.id / rel, self.home / top.id / rel):
                        here = out.setdefault(mod.id, {})
                        here[top.id] = here.get(top.id, 0) + 1
            return out

    def retime(self, order: List[str]) -> None:
        """Files the game reads by their age, the oldest first: made so."""
        with self.lock:
            self._read()
            last, moved = 0, False
            for rel in order:
                info, at = self.files.get(rel), self.game / rel
                if not info or not at.is_file() or self._whose(rel, info, False) != "mod":
                    continue
                now = at.stat().st_mtime_ns
                if now <= last:
                    now = last + 60 * 10 ** 9
                    for p in (at, self.home / info["mod"] / rel):
                        os.utime(p, ns=(now, now))
                    info["mtime_ns"], moved = at.stat().st_mtime_ns, True
                last = now
            if moved:
                self._save()

    def win(self, mod_id: str) -> None:
        """This mod's files over those of every other."""
        with self.lock:
            self._read()
            mod = self._mod(mod_id)
            self._change([m for m in self.mods if m is not mod] + [mod], mod.files)

    def switch(self, mod_id: str, on: bool, waits: bool = False) -> None:
        with self.lock:
            self._read()
            mod = self._mod(mod_id)
            if mod.on != on:
                other = Mod(**dict(asdict(mod), on=on, waits=waits))
                # switched on it's the last one: its files win (one that only waited keeps its place)
                mods = [m for m in self.mods if m is not mod] + [other] if on and not mod.waits else \
                    [other if m is mod else m for m in self.mods]
                self._change(mods, mod.files)

    def remove(self, mod_id: str) -> None:
        with self.lock:
            self._read()
            mod = self._mod(mod_id)
            self._change([m for m in self.mods if m is not mod], mod.files)
            shutil.rmtree(self.home / mod.id, ignore_errors=True)

    def again(self, mod_id: str) -> None:
        """Back into the game after Verify or an update wrote over it."""
        with self.lock:
            self._read()
            mod = self._mod(mod_id)
            self._look()
            for rel in mod.files:
                self.files.get(rel, {}).pop("lost", None)
            self._change(self.mods, mod.files)

    def state(self, mod: Mod) -> str:
        """"off", "ok", or "overwritten": on, but the game's own files are back."""
        return self.states([mod])[mod.id]

    def states(self, mods: List[Mod]) -> Dict[str, str]:
        new = self._stamp_now() != self.stamp
        return {m.id: self._state(m, new) for m in mods}

    def _state(self, mod: Mod, new: bool) -> str:
        if not mod.on:
            return "off"
        for rel in mod.files:
            info = self.files.get(rel)
            if info and info["mod"] == mod.id and (info.get("lost") or self._whose(rel, info, new) == "game"):
                return "overwritten"
        return "ok"

    def _mod(self, mod_id: str) -> Mod:
        return next(m for m in self.mods if m.id == mod_id)

    # how it's done -----------------------------------------------------------------------------

    def _stamp_now(self) -> Dict:
        """Tells an updated or reinstalled game from one that's only been played:
        its programs, and the store's own notes about the build."""
        out = {"version": self.version} if self.version else {}
        for here, _dirs, files in os.walk(self.game):
            for f in files:
                low = f.lower()
                if low.endswith((".exe", ".manifest")) or low.startswith("goggame-"):
                    rel = os.path.relpath(os.path.join(here, f), self.game)
                    if rel not in self.files:
                        try:
                            st = os.stat(os.path.join(here, f))
                            out[rel] = [st.st_size, int(st.st_mtime)]
                        except OSError:
                            pass
        if self.game.parent.name == "common":               # Steam: the build's number
            for acf in self.game.parent.parent.glob("appmanifest_*.acf"):
                try:
                    text = acf.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                if f'"{self.game.name}"' in text:
                    build = re.search(r'"buildid"\s+"(\d+)"', text)
                    out["buildid"] = build[1] if build else ""
        return out

    def _whose(self, rel: str, info: Dict, new_game: bool) -> str:
        """Who wrote the file that lies there now: "mod" (as it was put),
        "player" (the mod's, edited since), or "game" (gone, the original,
        or an update's)."""
        at = self.game / rel
        try:
            st = at.stat()
        except OSError:
            return "game"
        if st.st_size == info["size"] and abs(st.st_mtime_ns - info["mtime_ns"]) < 2_000_000_000:
            return "mod"
        if info["had"] and (new_game or self._equal(at, self.orig / rel)):
            return "game"
        return "player"

    @staticmethod
    def _equal(a: Path, b: Path) -> bool:
        import filecmp
        try:
            return filecmp.cmp(a, b, shallow=False)
        except OSError:
            return False

    def _look(self) -> None:
        """Before anything is changed: what happened to the files meanwhile?
          player  an edited settings file: kept as the mod's from now on, so it
                  goes and comes back with it
          game    the launcher's Verify, an update or a new install: what lies
                  there is the game's own file now - the old one kept for it
                  would only harm an updated game"""
        new_game = self._stamp_now() != self.stamp
        for rel, info in self.files.items():
            whose = self._whose(rel, info, new_game)
            at = self.game / rel
            if whose == "player":
                if (self.home / info["mod"]).is_dir():
                    _clone(at, self.home / info["mod"] / rel)
                    st = at.stat()
                    info.update(size=st.st_size, mtime_ns=st.st_mtime_ns)
            elif whose == "game":
                info["lost"] = True
                if new_game:
                    info["had"] = at.is_file()
                    if info["had"]:
                        _clone(at, self.orig / rel)
                    else:
                        (self.orig / rel).unlink(missing_ok=True)
        self.stamp = self._stamp_now()

    def _change(self, mods: List[Mod], rels: Iterable[str]) -> None:
        """The list becomes mods, and the game's files at rels follow."""
        self._look()
        before = self.mods
        rels = list(rels)
        try:
            self.mods = mods
            self._settle(rels)
        except (OSError, subprocess.CalledProcessError):
            self.mods = before
            self._settle(rels)
            raise
        self._tidy(rels)
        if any(p.lower().endswith(".ws") for p in rels):
            self.scripts_at = time.time()
        self.stamp = self._stamp_now()
        self._save()

    def _settle(self, rels: List[str]) -> None:
        todo = []
        for rel in rels:
            at, info = self.game / rel, self.files.get(rel)
            top = None if self._outside(rel) else \
                next((m for m in reversed(self.mods) if m.on and rel in m.files), None)
            if top is None:
                if info:
                    todo.append((rel, None))
                continue
            src = (self.home / top.id / rel).stat()
            if info is None:
                info = self.files[rel] = {"had": at.is_file()}
                if info["had"]:
                    _clone(at, self.orig / rel)         # every original is safe before the first change
            elif info["mod"] == top.id and not info.get("lost") and self._whose(rel, info, False) == "mod":
                continue
            info.pop("lost", None)
            info.update(mod=top.id, size=src.st_size, mtime_ns=src.st_mtime_ns)
            todo.append((rel, top))
            for parent in reversed(PurePosixPath(rel).parents):
                if str(parent) != "." and not (self.game / parent).is_dir() and str(parent) not in self.dirs:
                    self.dirs.append(str(parent))
        self._save()                # written down first: cut off in the middle it can still be put right
        for rel, top in todo:
            at, info = self.game / rel, self.files[rel]
            if top is not None:
                at.parent.mkdir(parents=True, exist_ok=True)
                _put(self.home / top.id / rel, at)
                continue
            if info["had"]:
                if not (info.get("lost") and at.is_file()):
                    at.parent.mkdir(parents=True, exist_ok=True)
                    _put(self.orig / rel, at)
            else:
                at.unlink(missing_ok=True)
        for rel, top in todo:
            if top is None:
                del self.files[rel]
                (self.orig / rel).unlink(missing_ok=True)

    def _tidy(self, rels: List[str]) -> None:
        """What mods made while they ran, and the folders they needed."""
        for core, made, folders in _LOADERS:
            if any(r.lower().startswith(core.lower() + "/") for r in rels) and not any((self.game / core).glob("*")):
                for name in made:
                    path = self.game / name
                    shutil.rmtree(path, ignore_errors=True) if path.is_dir() else path.unlink(missing_ok=True)
                self.dirs += [d for d in folders if d not in self.dirs]
        # Cyberpunk 2077: its scripts are compiled together with the mods' at the start, and kept
        if any(r.lower().startswith(("r6/scripts/", "engine/tools/", "engine/config/")) for r in rels):
            cache = self.game / "r6/cache"
            if "r6/cache/modded/final.redscripts" not in self.files:
                shutil.rmtree(cache / "modded", ignore_errors=True)
            if (cache / "final.redscripts.bk").is_file():
                os.replace(cache / "final.redscripts.bk", cache / "final.redscripts")
        left = []
        for d in sorted(set(self.dirs), key=lambda d: -d.count("/")):
            try:
                (self.game / d).rmdir()
            except FileNotFoundError:
                pass
            except OSError:
                left.append(d)              # something is in it
        self.dirs = left


def saves_need_mods(game_dir: Path) -> bool:
    """Bethesda's games write a mod's scripts into the save: taken out in the
    middle of a playthrough, later saves may break. Worth a word before."""
    data = next((d for d in Path(game_dir).glob("[Dd]ata") if d.is_dir()), None)
    return data is not None and any(f.suffix.lower() == ".esm" for f in data.iterdir())


# below a game's folder, where its .exe lies: Faugus and Bottles know only that
_EXE_FOLDERS = re.compile(r"(/[^/]+/binaries/(win64|win32|wingdk)|/bin/(x64(_dx12)?|win64|win32|release)|"
                          r"/(bin|x64|win64|win32|system))$", re.I)


def game_folder(game) -> Optional[str]:
    """The folder of a game's files, None when it has none of its own: a
    Windows' C: or the home folder isn't a game."""
    folder = game.install_dir
    if game.uid.startswith("bottles:"):
        folder = _bottles_folder(game)          # its install_dir is the whole bottle
    if not folder or game.store_platform == "store-launcher":
        return None
    try:
        at = Path(os.path.expanduser(folder)).resolve()
    except OSError:
        return None
    if game.launcher in ("Faugus", "Bottles"):
        up = Path(_EXE_FOLDERS.sub("", str(at)))
        at = up if len(up.parts) > 3 else at
    low = at.name.lower()
    if not at.is_dir() or at == Path.home() or len(at.parts) < 3 or (at / "drive_c").exists() or \
            low in ("drive_c", "windows", "program files", "program files (x86)", "users", "desktop", "downloads",
                    "games", "common") or low == "desktop" or at.parent == Path("/home") or os.path.ismount(at):
        return None
    return str(at)


def _bottles_folder(game) -> Optional[str]:
    from plunderhub.core.launch_options import _load_yaml, backend_for
    try:
        config, ident = backend_for(game)._locate(game)
        programs = _load_yaml(config).get("External_Programs") or {}
    except (OSError, AttributeError, ValueError):
        return None
    for key, p in programs.items():
        if isinstance(p, dict) and (str(p.get("id") or key) == ident or p.get("name") == game.title):
            path = str(p.get("path") or "")
            if re.match(r"[cC]:", path):
                path = str(config.parent / "drive_c" / path[2:].replace("\\", "/").strip("/"))
            return str(Path(path).parent) if path.startswith("/") else p.get("folder")
    return None


def game_version(game) -> str:
    """Heroic's own word for the build (Epic, Amazon, GOG); Steam's is in its
    manifest, which ModStore reads."""
    if game.launcher != "Heroic":
        return ""
    from plunderhub.core.steam_heroic import heroic_roots
    ident = game.uid.rsplit(":", 1)[-1]
    for path in heroic_roots():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        found = data.get("installed", data.get(ident)) if isinstance(data, dict) else data
        entries = found if isinstance(found, list) else [dict(found, appName=ident)] if isinstance(found, dict) else []
        for e in entries:
            if isinstance(e, dict) and str(e.get("appName") or e.get("id") or e.get("app_name")) == ident:
                return str(e.get("buildId") or e.get("version") or "")
    return ""


def store_of(game) -> Optional[ModStore]:
    folder = game_folder(game)
    return ModStore(Path(folder), game_version(game)) if folder else None


def has_mods(game) -> bool:
    """Quick: asked before every start."""
    folder = game_folder(game)
    return bool(folder) and (Path(folder).parent / STORE / Path(folder).name / "mods.json").is_file()


# --- running an installer ----------------------------------------------------------------------------

def find_umu() -> Optional[Path]:
    """umu-run: Faugus' own, the system's, or the one Heroic brings."""
    from plunderhub.core.scan_paths import faugus_umu_path
    home = Path.home()
    faugus = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share") / "faugus-launcher/umu-run"
    for p in (faugus_umu_path(), faugus, home / ".var/app/io.github.Faugus.faugus-launcher/data/faugus-launcher/umu-run",
              which("umu-run"), home / ".config/heroic/tools/runtimes/umu/umu-run",
              home / ".var/app/com.heroicgameslauncher.hgl/config/heroic/tools/runtimes/umu/umu-run"):
        if p and Path(p).exists():
            return Path(p)
    return None


def helper_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "plunderhub" / "mod-helper"


Stamp = Dict[str, Tuple[int, int, int]]


def _stamp(root: Path, skip: Tuple[str, ...] = ()) -> Stamp:
    out: Stamp = {}
    for here, dirs, files in os.walk(root):
        rel = os.path.relpath(here, root).replace(os.sep, "/")
        rel = "" if rel == "." else rel + "/"
        dirs[:] = [d for d in dirs if not (rel + d).lower().startswith(skip)] if skip else dirs
        for f in files:
            try:
                st = os.lstat(os.path.join(here, f))
            except OSError:
                continue
            out[rel + f] = (st.st_size, st.st_mtime_ns, st.st_ino)
    return out


def _changed(before: Stamp, root: Path, skip: Tuple[str, ...] = ()) -> List[str]:
    return [p for p, s in _stamp(root, skip).items() if before.get(p) != s]


def _dump_folders() -> Set[Path]:
    home = Path.home()
    out = {home, Path("/tmp"), *(home / n for n in ("Downloads", "Desktop", "Documents", "Letöltések", "Asztal"))}
    try:
        text = (Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs").read_text(encoding="utf-8")
        out |= {Path(p.replace("$HOME", str(home))) for p in re.findall(r'^XDG_\w+_DIR="([^"]+)"', text, re.M)}
    except OSError:
        pass
    return {Path(os.path.realpath(p)) for p in out}


class Job:
    """One dropped file, start to end. tell(step, **more) is called from the
    job's thread: look, unpack, prepare, mirror, install, window, part (verb),
    place; then done (mod), ask (folders), choose (fomod), program (names) or
    error (ModError)."""

    def __init__(self, game_dir, file, tell: Callable, password: Optional[str] = None, version: str = ""):
        self.game, self.file = Path(game_dir).resolve(), Path(file).resolve()
        self.tell, self.password = tell, password
        self.store = ModStore(self.game, version)
        self.work = self.store.home / f"work-{uuid.uuid4().hex[:8]}"
        self.name = re.sub(r"[_\s]+", " ", self.file.stem).strip()
        self.cancelled = False
        self.ways: List[str] = []              # what was tried, for the log and "Details"
        self._proc: Optional[subprocess.Popen] = None
        self._waiting: Optional[Tuple[Dict[str, Path], str]] = None
        self._players: Dict[str, Path] = {}         # what an installer wrote into Documents or AppData
        self.fomod = None                      # the questions of a mod that asks
        self._programs: Optional[Tuple[Dict[str, Path], Path]] = None      # after "program"
        self._verbs: Set[str] = set()

    def start(self) -> "Job":
        threading.Thread(target=self._guard, args=(self._run,), name="plunderhub-mod", daemon=True).start()
        return self

    def answer(self, folder: str) -> None:
        """The folder picked after "ask"."""
        (files, start), self._waiting = self._waiting, None
        threading.Thread(target=self._guard, args=(lambda: self._apply(files, Place(start, folder)),),
                         name="plunderhub-mod", daemon=True).start()

    def choose(self, picked) -> None:
        """What was picked after "choose"."""
        fomod, self.fomod = self.fomod, None
        threading.Thread(target=self._guard, args=(lambda: self._chosen(fomod, picked),),
                         name="plunderhub-mod", daemon=True).start()

    def waits(self) -> bool:
        return self._waiting is not None or self.fomod is not None or self._programs is not None

    def run_it(self, name: Optional[str]) -> None:
        """After "program": the one to run, None to only put the files in."""
        (files, base), self._programs = self._programs, None
        threading.Thread(target=self._guard, name="plunderhub-mod", daemon=True, args=(
            (lambda: self._installer(files[name], base)) if name else (lambda: self._place(files)),)).start()

    def cancel(self) -> None:
        self.cancelled = True
        self._stop()
        if self.waits():
            self._clean()

    def _guard(self, what: Callable) -> None:
        try:
            what()
        except _Asked as e:
            return self.tell("ask", folders=e.folders)      # answer() may run before this returns
        except _Choose:
            return self.tell("choose", fomod=self.fomod)
        except _Program as e:
            return self.tell("program", names=e.args[0])
        except ModError as e:
            logger.info(f"Mods: {self.file.name}: {e.kind} {e.detail} (tried: {', '.join(self.ways) or '-'})")
            self.tell("error", error=ModError("cancelled") if self.cancelled else e)
        except Exception as e:
            logger.exception("Mods: the job broke off")
            self.tell("error", error=ModError("failed", str(e)))
        self._clean()

    def _clean(self) -> None:
        shutil.rmtree(self.work, ignore_errors=True)

    def _check(self) -> None:
        if self.cancelled:
            raise ModError("cancelled")

    def _run(self) -> None:
        self.tell("look")
        if not self.game.is_dir() or not self.file.is_file():
            raise ModError("broken", str(self.file))
        self.work.mkdir(parents=True)
        self._take(self.file, depth=0)

    def _take(self, file: Path, depth: int) -> None:
        if file.suffix.lower() in INSTALLERS + SCRIPTS:
            return self._installer(file, self._unpacked_folder(file))
        if file.suffix.lower() not in (*ARCHIVES, ".civ5mod"):
            return self._place({file.name: file})       # a single loose file: a .pak, a .dll
        self.tell("unpack")
        out = self.work / f"out{depth}"
        unpack(file, out, self.password)
        self._check()
        files = _files(out)
        real = {p: f for p, f in files.items() if not p.lower().endswith(_PAPERS)}
        if not files:
            raise ModError("nothing")
        if file.suffix.lower() in (".zip", ".scs") and mod_known.whole(GameIndex(self.game), list(files)):
            return self._place({file.name: file})       # the game reads the archive itself
        asks = self._asks(files)
        if asks is not None:
            if asks.next(-1, {}) is None:
                return self._chosen(asks, {})
            self.fomod = asks
            raise _Choose()
        files = {p: f for p, f in files.items() if "fomod" not in p.lower().split("/")[:-1]}
        if any(p.lower().endswith(("/internal/windows/install.dat", "modengine2_launcher.exe")) for p in files):
            return self._place(files)           # SMAPI, Mod Engine: put in directly, their scripts are for Windows
        # an archive that only wraps an installer, or another archive
        inner = [f for p, f in real.items() if f.suffix.lower() in INSTALLERS + ARCHIVES]
        if depth < 2 and len(real) == 1 and inner:
            return self._take(inner[0], depth + 1)
        setups = [f for f in inner if f.suffix.lower() in INSTALLERS and installer_kind(f) != "other"
                  or re.search(r"setup|install|telep[ií]t|magyar[ií]t", f.stem, re.I)]
        if len(setups) == 1 and setups[0].suffix.lower() in INSTALLERS:
            beside = setups[0].parent
            if all(f.parent == beside or beside in f.parents for f in real.values()) and len(real) <= 12:
                return self._installer(setups[0], beside)
        if not self._programs_in(real):
            self._place(files)

    def _programs_in(self, files: Dict[str, Path]) -> bool:
        """Files with a program that's to be run in the game's folder: a patcher.
        One whose name says so is run; of any other the player is asked."""
        known = GameIndex(self.game).by_name
        programs = [p for p in files if p.lower().endswith(INSTALLERS + SCRIPTS)
                    and PurePosixPath(p).name.lower() not in known and not _HELPERS.match(PurePosixPath(p).name)]
        if not programs:
            return False
        base = Path(os.path.commonpath([f.parent for f in files.values()]))
        sure = [p for p in programs if _RUN_ME.search(PurePosixPath(p).stem)]
        if len(sure) == 1:
            self._installer(files[sure[0]], base)
            return True
        # only ones lying on top: a tool deep among a mod's files is the mod's own
        top = sure or [p for p in programs if files[p].parent == base]
        if top:
            self._programs = files, base
            raise _Program(top[:4])
        return False

    def _unpacked_folder(self, exe: Path) -> Optional[Path]:
        """The folder of an .exe picked out of an unpacked archive: the files
        beside it belong to it - unless it's Downloads or such, where anything lies."""
        folder = exe.parent
        if folder in _dump_folders() or self.game in (folder, *folder.parents):
            return None
        size = count = 0
        for here, _dirs, names in os.walk(folder):
            for n in names:
                count += 1
                try:
                    size += os.path.getsize(os.path.join(here, n))
                except OSError:
                    pass
            if count > 5000 or size > 8 * 1024 ** 3:
                return None
        return folder if count > 1 else None

    def _data(self) -> Optional[str]:
        """A Bethesda game's Data folder: where its mods' paths start."""
        from plunderhub.core.mod_prefix import bethesda
        if bethesda(self.game) is None:
            return None
        return next((d.name for d in self.game.iterdir() if d.name.lower() == "data" and d.is_dir()), "Data")

    def _asks(self, files: Dict[str, Path]):
        from plunderhub.core import fomod
        if not any(("/" + p.lower()).endswith("/" + fomod.CONFIG) for p in files):
            sets = bg3.versions(files) if bg3.is_it(self.game) else []
            asked = bg3.question(files, sets) if sets else mod_known.options(files, GameIndex(self.game))
            if not asked:
                return None
            page = self.work / "versions.xml"       # one of several versions: asked the same way
            page.write_bytes(asked)
            files = {**files, fomod.CONFIG: page}
        index, data = GameIndex(self.game), self._data()
        start = data.lower() + "/" if data else ""
        try:
            return fomod.Fomod(files, lambda p: start + p.lower() in index.files)
        except ValueError as e:
            logger.info(f"Mods: {self.file.name}: {e}")
            return None

    def _chosen(self, fomod, picked) -> None:
        files = fomod.result(picked)
        if not files:
            raise ModError("nothing")
        data = self._data()
        if data and not any(p.lower().startswith("data/") for p in files):
            return self._apply(files, Place("", data))
        self._place(files)

    # an installer ----------------------------------------------------------------------------

    def _beside(self, mirror: Path, exe: Path, base: Optional[Path]) -> Tuple[Path, Set[str]]:
        """exe and the files that came with it copied into the game's copy, as
        such patches ask for; where it lies there, and the paths to forget."""
        if self.game in exe.parents:            # copied there by the player already
            at = mirror / exe.relative_to(self.game)
            return at, {exe.relative_to(self.game).as_posix()}
        base = base or exe.parent
        files = {f.relative_to(base).as_posix(): f for f in _files(base).values()} if base != exe.parent or \
            self._unpacked_folder(exe) or self.work in base.parents else {exe.name: exe}
        index = GameIndex(self.game, self.store.paths())
        place, _folders = find_place([p for p in files if not p.lower().endswith(INSTALLERS + SCRIPTS + _PAPERS)] or ["-"], index)
        target = place.target if place and not place.strip else \
            "" if any("/" not in e for _s, e in index.exes) else index.exe_dir()
        at, tools = mirror, set()
        for p, f in files.items():
            rel = index.real(f"{target}/{p}" if target else p)
            _clone(f, mirror / rel)
            if f == exe:
                at = mirror / rel
            paper = "/" not in p and p.lower().endswith(_PAPERS) and rel.lower() not in index.files
            if f == exe or paper or p.lower().endswith(SCRIPTS) or _HELPERS.match(PurePosixPath(p).name):
                tools.add(rel)
        return at, tools

    def _installer(self, exe: Path, base: Optional[Path] = None) -> None:
        """base: the folder whose files came with it."""
        kind = "script" if exe.suffix.lower() in SCRIPTS else installer_kind(exe)
        umu = find_umu()
        if umu is None:
            raise ModError("no_runner")
        self.tell("prepare")
        prefix = self._helper(umu)
        self._check()
        self.tell("mirror")
        mirror, whole = self._mirror(full=False)
        silent = {"inno": ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/NOICONS", "/SP-", "/DIR=G:\\Game"],
                  "nsis": ["/S", "/D=G:\\Game"],
                  "msi": ["/qn", "/norestart", "TARGETDIR=G:\\Game", "INSTALLDIR=G:\\Game", "INSTALLFOLDER=G:\\Game"]}.get(kind)
        window = {"inno": ["/SP-", "/NOICONS", "/DIR=G:\\Game"], "nsis": ["/D=G:\\Game"],
                  "msi": ["TARGETDIR=G:\\Game", "INSTALLDIR=G:\\Game", "INSTALLFOLDER=G:\\Game"]}.get(kind, [])
        # an empty folder is enough for most; one that looks for the game gets a copy, and only then its window
        tries = ([("silent", silent)] if silent else []) + ([("silent", silent)] if silent and not whole else []) \
            + [("window", window)]
        first = True
        for way, args in tries:
            for _again in range(4):
                if not first and not whole or way == "window" and not whole:
                    self.tell("mirror")
                    mirror, whole = self._mirror(full=True)
                    self._drive(prefix, mirror)
                first = False
                before_g, before_c = _stamp(mirror), _stamp(prefix / "drive_c", ("windows",))
                before_real = _stamp(self.game)
                before_reg = mod_registry.read(prefix)
                self._check()
                self.tell("install" if way == "silent" else "window")
                run, tools, ready = exe, set(), before_g
                if way == "window" and kind != "msi":
                    # it may look for the game around itself: run where the player would have copied it
                    run, tools = self._beside(mirror, exe, base)
                    ready = _stamp(mirror)
                try:
                    code, log = self._wine(umu, prefix, run, args, kind)
                finally:
                    direct = self._take_back(before_real, mirror, ready) if whole else {}
                self._check()
                got = self._payload(mirror, before_g, prefix, before_c)
                if run is not exe:
                    did = _changed(ready, mirror)
                    for p in [p for p in got[0] if p in tools or p not in before_g and _BACKUP.search(p)]:
                        del got[0][p]
                    if not [p for p in did if p not in tools]:
                        got[0].clear()          # only what was copied there: it did nothing
                keys = mod_registry.wrote(before_reg, prefix, self.game, self.work)
                for p in self._backups(got[0], before_g, [p for p in before_g if not (mirror / p).exists()], self.game):
                    del got[0][p]
                if direct:                      # into the game itself: the folder the player picked
                    got = {**got[0], **{p: f for p, f in direct.items() if not _LEFT_BY_SETUP.match(f.name)}}, got[1]
                self.ways.append(f"{kind} {way}: exit {code}, {len(got[0]) + len(got[1])} files"
                                 + (", picked the game's own folder" if direct else ""))
                logger.info(f"Mods: {exe.name}: {self.ways[-1]}")
                if keys and (got[0] or got[1]):
                    got[0].update(keys)
                if (got[0] or got[1]) and (code == 0 or way == "window"):
                    on_g, elsewhere = got
                    if elsewhere and all(p.startswith((mod_known.USER, mod_registry.HOME)) for p in on_g):
                        self._players = on_g            # the rest has yet to find its place in the game
                        return self._place(elsewhere)
                    if on_g:
                        return self._apply(on_g, Place("", ""))
                    return self._place(elsewhere)
                if got[0] or got[1]:            # half done: the next try starts from a clean mirror
                    mirror, whole = self._mirror(full=whole)
                    self._drive(prefix, mirror)
                verb = self._missing_part(log)
                if not verb:
                    break
                self.tell("part", verb=verb)
                self._wine(umu, prefix, None, ["winetricks", "-q", verb], "verb")
                self.ways.append(f"winetricks {verb}")
        raise ModError("nothing" if code == 0 else "failed", f"exit {code}")

    def _take_back(self, before: Stamp, mirror: Path, copied: Stamp) -> Dict[str, Path]:
        """An installer that asks for the game's folder gets the real one
        from the player, not the copy on G: (2027-01-02, Transistor). What it
        wrote there is taken out and the game put back as it was, from the
        copy; then it goes in as any mod, so it can be switched off. Returns
        path in the game -> the installer's file, without its own backups."""
        if self.cancelled:
            time.sleep(1)                   # its programs are being closed: let none write after this
        now = _stamp(self.game)
        new = [p for p in now if before.get(p) != now[p]]
        gone = [p for p in before if p not in now]
        if not new and not gone:
            return {}
        aside, same = self.work / f"direct-{uuid.uuid4().hex[:6]}", _stamp(mirror)
        out: Dict[str, Path] = {}
        for p in new:                       # all of it kept before anything is put back
            _clone(self.game / p, aside / p)
            out[p] = aside / p
        whole = lambda p: p in same and same[p] == copied.get(p)
        for p in gone + [p for p in new if p in before]:
            if whole(p):
                _put(mirror / p, self.game / p)
            else:
                logger.warning(f"Mods: no untouched copy of {p} to put back")
        for p in self._backups(out, before, gone, mirror):
            del out[p]
        for p in new:
            if p in before:
                continue
            (self.game / p).unlink(missing_ok=True)
            for folder in (self.game / p).parents:
                if folder == self.game or (mirror / folder.relative_to(self.game)).is_dir():
                    break
                try:
                    folder.rmdir()
                except OSError:             # something else is in it
                    break
        logger.info(f"Mods: {self.file.name} wrote into the game's own folder: {len(new)} files taken back, "
                    f"{len(gone)} missing ones restored")
        return out

    @staticmethod
    def _backups(files: Dict[str, Path], before: Stamp, gone: Iterable[str], originals: Path) -> List[str]:
        """Those new files that are only the installer's own copies of the
        game's files it replaced, whatever it calls them ("x.HUNbak", a
        folder "frHUNbak")."""
        sizes: Dict[int, List[str]] = {}
        gone = set(gone)
        for p, st in before.items():
            if p in files or p in gone:
                sizes.setdefault(st[0], []).append(p)
        out = []
        for p, f in files.items():
            if p in before:
                continue
            try:
                alike = sizes.get(f.stat().st_size, ())
                name = PurePosixPath(p).name.lower()
                # the same file under a longer name, or the same name elsewhere
                if any(name.startswith(PurePosixPath(o).name.lower()) and (originals / o).is_file()
                       and filecmp.cmp(f, originals / o, shallow=False) for o in alike):
                    out.append(p)
            except OSError:
                continue
        return out

    def _helper(self, umu: Path) -> Path:
        """A Windows for this job alone: a copy of one made once, so nothing an
        earlier installer wrote down gets in the way."""
        home = helper_home()
        clean = home / "windows"
        if not (home / "ready").is_file():
            shutil.rmtree(clean, ignore_errors=True)
            clean.mkdir(parents=True)
            code, log = self._wine(umu, clean, None, ["wineboot", "-u"], "verb")
            if not (clean / "drive_c/windows/system32").is_dir():
                raise ModError("cancelled" if self.cancelled else "failed", f"wineboot: {code} {log[-300:]}")
            (home / "ready").write_text("1")
        prefix = self.work / "windows"
        subprocess.run([*cp_words(), "--", str(clean), str(prefix)], check=True, capture_output=True)
        link = prefix / "pfx"
        if link.is_symlink():
            link.unlink()
            link.symlink_to(".")
        return prefix

    def _mirror(self, full: bool) -> Tuple[Path, bool]:
        mirror = self.work / "drive" / "Game"       # not G: itself: installers refuse a drive's root
        shutil.rmtree(mirror, ignore_errors=True)
        mirror.parent.mkdir(exist_ok=True)
        cp = lambda how: subprocess.run([*cp_words(how), "--", str(self.game), str(mirror)],
                                        stdin=subprocess.DEVNULL, capture_output=True).returncode == 0
        whole = cp_shares() and cp("always")
        if not whole:
            shutil.rmtree(mirror, ignore_errors=True)
            if full:
                size = sum(s[0] for s in _stamp(self.game).values())
                if size > COPY_LIMIT or size > shutil.disk_usage(self.work).free * 0.9:
                    raise ModError("no_room")
                whole = cp("auto")
            if not whole:
                mirror.mkdir(exist_ok=True)
        if (self.work / "windows").is_dir():
            self._drive(self.work / "windows", mirror)
        return mirror, whole

    @staticmethod
    def _drive(prefix: Path, mirror: Path) -> None:
        g = prefix / "dosdevices/g:"
        g.unlink(missing_ok=True)
        g.symlink_to(mirror.parent)

    def _wine(self, umu: Path, prefix: Path, exe: Optional[Path], args: List[str], kind: str) -> Tuple[int, str]:
        from plunderhub.core.faugus_add import GE_LATEST, proton_path
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "LD_PRELOAD",
                                                                "WINEDLLOVERRIDES", "WINEARCH")}
        env.update(WINEPREFIX=str(prefix), PROTONPATH=proton_path(GE_LATEST), GAMEID="umu-default", WINEDEBUG="-all,err+all",
                   PROTON_LOG="0", STEAM_COMPAT_MOUNTS=":".join({str(self.work), str(self.file.parent), str(self.game)}),
                   STEAM_COMPAT_INSTALL_PATH=str(self.work))
        cmd = [str(umu)]
        if exe is not None:
            cmd += ["msiexec", "/i", str(exe)] if kind == "msi" else ["cmd", "/c", exe.name] if kind == "script" else [str(exe)]
        cmd += args
        log_at = self.work / "log.txt"
        with open(log_at, "wb") as log:
            self._proc = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                          cwd=str(exe.parent) if exe else str(self.work), start_new_session=True)
            code = self._proc.wait()
        self._proc = None
        text = log_at.read_text(encoding="utf-8", errors="replace")
        if code:
            logger.info(f"Mods: {' '.join(cmd)} ended with {code}: {text[-800:]}")
        return code, text

    def _stop(self) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        from plunderhub.core.faugus_add import _kill_in_prefix
        _kill_in_prefix((".exe", ".msi"), str(self.work / "windows"))

    def _missing_part(self, log: str) -> Optional[str]:
        names = " ".join(_NOT_FOUND.findall(log))
        verb = next((v for rx, v in _MISSING if rx.search(names)), None)
        if verb is None and _DOTNET.search(log):
            verb = "dotnet48"
        if verb is None or verb in self._verbs:
            return None
        self._verbs.add(verb)
        return verb

    def _payload(self, mirror: Path, before_g: Stamp, prefix: Path, before_c: Stamp
                 ) -> Tuple[Dict[str, Path], Dict[str, Path]]:
        """(what it changed in the game, what it put elsewhere on C:)."""
        own = lambda p: not _LEFT_BY_SETUP.match(p.rpartition("/")[2])
        on_g = {p: mirror / p for p in _changed(before_g, mirror) if own(p)}
        drive = prefix / "drive_c"
        for p in _changed(before_c, drive, ("windows", "programdata", "proton_shortcuts", "openxr", "vrclient")):
            user = mod_known.from_installer(p) if own(p) else None
            if user:
                on_g[user] = drive / p              # into Documents or AppData: the game's own prefix gets it
        elsewhere = {}
        for p in _changed(before_c, drive, ("windows", "users", "programdata", "proton_shortcuts", "openxr", "vrclient")):
            if own(p):
                elsewhere[re.sub(r"^Program Files( \(x86\))?/", "", p, flags=re.I)] = drive / p
        return on_g, elsewhere

    # into the game -----------------------------------------------------------------------------

    def _place(self, files: Dict[str, Path]) -> None:
        self.tell("place")
        tool = mod_known.needs_tool(files)
        if tool:
            raise ModError("tool", tool)
        if bg3.is_it(self.game) and (sorted_ := bg3.sort(files)):
            return self._larian(sorted_)
        index = GameIndex(self.game, self.store.paths())
        known = mod_known.sort(files, index, self.name, self.work)
        if known:
            return self._apply(known, Place("", ""))
        place, folders = find_place(list(files), index)
        if place is None:
            start = ""
            mod = [p for p in files if "/" in p or not p.lower().endswith(_PAPERS)]
            while mod and all("/" in p[len(start):] for p in mod) and \
                    len({p[len(start):].partition("/")[0] for p in mod}) == 1:
                start += mod[0][len(start):].partition("/")[0] + "/"
            self._waiting = (files, start)
            raise _Asked(folders)
        self._apply(files, place)

    def _larian(self, files: Dict[str, Path]) -> None:
        """Baldur's Gate 3: a mod's .pak files are named by what they say of themselves."""
        paks = [f for p, f in files.items() if p.startswith(bg3.PAKS + "/")]
        known = [bg3.modules(f) for f in paks]
        if paks and all(k is None for k in known):
            raise ModError("broken", "no .pak of this game")
        names = [m.name for k in known for m in k or ()]
        if len(names) == 1 and names[0].strip():
            self.name = names[0].strip()[:80]
        self._apply(files, Place("", ""))

    def _apply(self, files: Dict[str, Path], place: Place) -> None:
        self._check()
        self.tell("place")
        index = GameIndex(self.game)
        payload = {}
        for p, src in files.items():
            if not p.startswith(place.strip):
                continue
            rel = p[len(place.strip):]
            at = index.real(f"{place.target}/{rel}" if place.target else rel)
            if "/" not in rel and rel.lower().endswith(_PAPERS) and at.lower() not in index.files:
                continue                # its read-me
            payload[at] = src
        payload.update(self._players)
        payload.update(mod_known.stand_in(payload, index))
        if not payload:
            raise ModError("nothing")
        mod = self.store.add(self.name, payload)
        logger.info(f"Mods: {self.file.name} -> {self.game.name}: {len(mod.files)} files "
                    f"({sum(f['had'] for f in mod.files.values())} replaced), in {place.target or 'the game folder'}")
        self.tell("done", mod=mod)
