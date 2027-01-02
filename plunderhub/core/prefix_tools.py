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

"""The game's Wine prefix and the three tools Launch options opens on it:
winecfg, Winetricks (Protontricks for a Steam game) and running an .exe
inside it - the way Heroic's Wine tab offers them.

Each launcher's backend (core/launch_options.py) says where the prefix
is and which Wine runs it, as a PrefixInfo; command() turns that into
what to run. The ways to get there, the first that can be:

    umu    umu-run with WINEPREFIX / PROTONPATH: any Proton, the game's own
    wine   a Wine binary (a Proton build's own, or a Wine runner's) with
           WINEPREFIX - what Heroic does for its Winetricks button
    steam  Protontricks, which finds the prefix and the Proton from the App ID
"""
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from plunderhub.core.scan_paths import flatpak_app_installed
from plunderhub.core.utils import which
from plunderhub.logging_setup import logger

PROTONTRICKS_FLATPAK = "com.github.Matoking.protontricks"

WINECFG, TRICKS, RUN_EXE = "winecfg", "tricks", "run"


@dataclass
class PrefixInfo:
    """mode is "steam", "wine" or "umu"; problem, when set, is the i18n
    key saying why the tools can't be used yet (no prefix, no runner)."""
    mode: str
    prefix: Optional[str] = None      # the folder with drive_c in it
    runner: str = ""                  # what runs it, as shown
    wine: Optional[str] = None        # wine mode: the wine binary
    appid: Optional[str] = None       # steam mode
    umu: Optional[str] = None         # umu mode: umu-run
    env: Dict[str, str] = field(default_factory=dict)   # umu mode: PROTONPATH, GAMEID
    problem: Optional[str] = None


class MissingTool(Exception):
    """The tool to install first: a Shipwright tool id."""


def wine_prefix(path) -> Optional[str]:
    """The folder holding drive_c: the path itself, or its pfx/ (Proton's
    layout - umu makes pfx a link back to the folder itself)."""
    if not path:
        return None
    p = Path(os.path.expanduser(str(path)))
    for candidate in (p, p / "pfx"):
        if (candidate / "drive_c").is_dir():
            return str(candidate)
    return None


def proton_wine(proton_dir) -> Optional[str]:
    """A Proton build's own wine: files/ since Proton 5.13, dist/ before."""
    for sub in ("files", "dist"):
        wine = Path(proton_dir) / sub / "bin" / "wine"
        if wine.exists():
            return str(wine)
    return None


def _version_key(name: str) -> List:
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", name.lower())]


def find_proton(name: str, dirs: List[Path]) -> Optional[Path]:
    """A Proton build by its folder name in dirs; a "latest" name (GE-Proton,
    UMU-Proton, "GE-Proton (Latest)") is the newest one starting with it."""
    if not name:
        return None
    entries = []
    for directory in dirs:
        try:
            entries += [e for e in directory.iterdir() if proton_wine(e)]
        except OSError:
            continue
    exact = next((e for e in entries if e.name == name), None)
    if exact is not None:
        return exact
    stem = re.sub(r"\s*\(latest\)\s*$", "", name, flags=re.I).strip()
    stem = re.sub(r"[-\s]*latest$", "", stem, flags=re.I).strip()
    newest = sorted((e for e in entries if e.name.lower().startswith(stem.lower())),
                    key=lambda e: _version_key(e.name))
    return newest[-1] if newest else None


def proton_of(wine: Optional[str]) -> Optional[Path]:
    """The Proton build a wine binary belongs to."""
    p = Path(wine) if wine else None
    if p is None or p.parent.name != "bin" or p.parent.parent.name not in ("files", "dist"):
        return None
    folder = p.parents[2]
    return folder if (folder / "proton").is_file() else None


def steam_wine(prefix: str) -> Optional[str]:
    """The wine of the Proton that last ran a Steam game: Proton writes its
    own folder down beside the prefix (config_info)."""
    try:
        said = (Path(prefix).parent / "config_info").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in said[1:]:
        m = re.match(r"(/.+)/(?:files|dist)/", line)
        if m:
            return proton_wine(m[1]) or proton_wine(_out_of_flatpak(prefix, m[1]))
    return None


def _flatpak_of(path: Optional[str]) -> Optional[Tuple[str, Path]]:
    """(app id, its own home) of the Flatpak a file belongs to."""
    apps = Path.home() / ".var" / "app"
    try:
        app_id = Path(path or "").relative_to(apps).parts[0]
    except (ValueError, IndexError):
        return None
    return app_id, apps / app_id


def _out_of_flatpak(prefix: str, path: str) -> str:
    """A path as the Flatpak Steam sees it, as it is outside: its home is a
    folder of its own, shown to it as the user's."""
    mine = _flatpak_of(prefix)
    try:
        return str(mine[1] / Path(path).relative_to(Path.home())) if mine else path
    except ValueError:
        return path


PROGRAM_SUFFIXES = (".exe", ".msi", ".bat")
# Windows's own folders in a fresh prefix's Program Files - nothing to run there
_WINDOWS_OWN = {"common files", "internet explorer", "windows media player", "windows nt", "microsoft.net",
                "windows photo viewer", "windowspowershell", "windows defender", "microsoft", "msbuild",
                "reference assemblies"}


def find_programs(root, depth: int = 4, limit: int = 400) -> List[Path]:
    """The .exe / .msi / .bat files under root, at most depth folders down -
    uninstallers last, then the shallowest first."""
    found: List[Path] = []
    try:
        base = Path(root)
        start = len(base.parts)
        for folder, dirs, files in os.walk(base):
            here = len(Path(folder).parts) - start
            dirs[:] = [d for d in dirs if here + 1 < depth and d.lower() not in _WINDOWS_OWN]
            for name in files:
                if name.lower().endswith(PROGRAM_SUFFIXES):
                    found.append(Path(folder) / name)
            if len(found) >= limit:
                break
    except OSError:
        pass

    def key(path: Path):
        stem = path.name.lower()
        return (stem.startswith(("unins", "uninst")) or "redist" in str(path).lower(),
                len(path.parts), stem)
    return sorted(found, key=key)


def prefix_programs(prefix: Optional[str]) -> List[Path]:
    """What's installed inside the prefix - its C:\\Program Files."""
    if not prefix:
        return []
    drive = Path(prefix) / "drive_c"
    out: List[Path] = []
    for folder in ("Program Files", "Program Files (x86)"):
        out += find_programs(drive / folder, depth=3)
    return out


def _protontricks(launch: bool = False) -> Optional[List[str]]:
    name = "protontricks-launch" if launch else "protontricks"
    path = which(name)
    if path:
        return [path]
    if shutil.which("flatpak") and flatpak_app_installed(PROTONTRICKS_FLATPAK):
        return ["flatpak", "run", f"--command={name}", PROTONTRICKS_FLATPAK]
    return None


def _through_umu(info: PrefixInfo) -> Optional[Tuple[str, Dict[str, str]]]:
    """(umu-run, its environment) when the prefix can be entered with it -
    the way the game itself runs: its own Proton, in Steam's runtime. umu
    wants the folder that holds pfx."""
    if info.mode == "umu":
        return (info.umu, {"WINEPREFIX": info.prefix or "", "GAMEID": "umu-default", **info.env}) if info.umu else None
    proton = proton_of(info.wine)
    if proton is None or not info.prefix:
        return None
    from plunderhub.core.mod_install import find_umu
    umu = find_umu()
    if umu is None:
        return None
    at = Path(info.prefix)
    return str(umu), {"WINEPREFIX": str(at.parent if at.name == "pfx" else at), "PROTONPATH": str(proton),
                      "GAMEID": "umu-default"}


def _own_tricks(info: PrefixInfo) -> bool:
    """Proton-GE and UMU-Proton bring Winetricks along; Valve's doesn't."""
    if info.mode == "umu":
        from plunderhub.core.faugus_add import proton_path
        name = info.env.get("PROTONPATH", "")
        at = Path(proton_path(name)) if name else None
        # a build umu downloads itself is always one of those two
        return at is None or not at.is_absolute() or (at / "protonfixes/winetricks").is_file()
    proton = proton_of(info.wine)
    return proton is not None and (proton / "protonfixes/winetricks").is_file() and _through_umu(info) is not None


def _flatpak_tricks(app_id: str) -> Optional[Path]:
    """The Winetricks a Flatpak launcher brings (Bottles does)."""
    for root in (Path.home() / ".local/share/flatpak", Path("/var/lib/flatpak")):
        at = root / "app" / app_id / "current/active/files/bin/winetricks"
        if at.is_file():
            return at
    return None


def own_tricks_script(info: PrefixInfo) -> Optional[Path]:
    """A Winetricks that comes with what runs the prefix, beside the Proton
    builds looked at anyway: the Flatpak's, or the Proton umu fetched itself."""
    mine = _flatpak_of(info.wine)
    if mine and proton_of(info.wine) is None:
        return _flatpak_tricks(mine[0])
    if info.mode != "umu":
        return None
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    found = [p / "protonfixes/winetricks" for at in (data / "Steam/compatibilitytools.d", data / "umu/compatibilitytools")
             if at.is_dir() for p in at.iterdir()]
    return max((p for p in found if p.is_file()), key=lambda p: _version_key(p.parents[1].name), default=None)


def _inside_flatpak(info: PrefixInfo, args: List[str]) -> Optional[List[str]]:
    """The command for a Flatpak launcher's own Wine (Bottles, Lutris): run
    inside that Flatpak, which has the libraries it was built for - and the
    Winetricks, if the launcher brings one."""
    mine = _flatpak_of(info.wine)
    if mine is None or not which("flatpak"):
        return None
    app_id, _home = mine
    command, rest = info.wine, args
    if args[0] == "winetricks":
        if _flatpak_tricks(app_id) is None:
            return None
        command, rest = "winetricks", args[1:]
    env = {"WINEPREFIX": info.prefix or "", "WINE": info.wine}
    server = Path(info.wine).parent / "wineserver"
    if server.exists():
        env["WINESERVER"] = str(server)
    see = [f"--filesystem={Path(args[-1]).parent}"] if Path(args[-1]).is_absolute() else []
    return ["flatpak", "run", f"--command={command}", *see, *(f"--env={k}={v}" for k, v in env.items()), app_id, *rest]


def windows_command(info: PrefixInfo, args: List[str]) -> Tuple[List[str], Dict[str, str]]:
    """A program inside the prefix, and the environment it needs: args[0] is
    "winetricks", a program Wine has ("winecfg", "msiexec") or a file."""
    way = _through_umu(info)
    tricks = args[0] == "winetricks"
    if way and (not tricks or _own_tricks(info)):
        umu, env = way
        if Path(args[-1]).is_absolute():
            env["STEAM_COMPAT_MOUNTS"] = str(Path(args[-1]).parent)     # its runtime sees only what it's told of
        return [umu] + args, env
    if info.mode == "umu" and not tricks:
        raise MissingTool("umu")
    boxed = _inside_flatpak(info, args)
    if boxed:
        return boxed, {}
    wine = info.wine or which("wine")
    if info.mode == "umu":
        from plunderhub.core.faugus_add import proton_path
        wine = proton_wine(proton_path(info.env.get("PROTONPATH", "")))
    if not wine:
        raise MissingTool("protontricks" if info.mode == "steam" else "umu")
    env = {"WINEPREFIX": info.prefix or "", "WINE": wine}
    server = Path(wine).parent / "wineserver"
    if server.exists():
        env["WINESERVER"] = str(server)
    if tricks:
        if not which("winetricks"):
            raise MissingTool("winetricks")
        return [which("winetricks")] + args[1:], env
    return [wine] + args, env


def missing_tool(info: PrefixInfo, args: List[str]) -> Optional[str]:
    try:
        windows_command(info, args)
    except MissingTool as e:
        return str(e)
    return None


def needed_tool(info: PrefixInfo, action: str) -> Optional[str]:
    """The Shipwright tool the action needs that isn't installed, if any."""
    args = {WINECFG: ["winecfg"], TRICKS: ["winetricks", "--gui"]}.get(action, ["start"])
    missing = missing_tool(info, args)
    return missing if info.mode != "steam" or missing is None else _steam_needs(info, action)


def _steam_needs(info: PrefixInfo, action: str) -> Optional[str]:
    """Steam's Proton without umu or Winetricks: Protontricks does it too."""
    if _protontricks(action == RUN_EXE):
        return None
    return "winetricks" if info.wine and action == TRICKS else "protontricks"


def command(info: PrefixInfo, action: str, exe: Optional[str] = None) -> Tuple[List[str], Dict[str, str], Optional[str]]:
    """(argv, environment additions, working folder) for action on the
    prefix - raises MissingTool when its tool isn't installed."""
    cwd = str(Path(exe).parent) if exe else None
    low = (exe or "").lower()
    args = {WINECFG: ["winecfg"], TRICKS: ["winetricks", "--gui"]}.get(action) or (
        ["msiexec", "/i", exe] if low.endswith(".msi") else ["cmd", "/c", exe] if low.endswith(".bat") else [exe])
    try:
        argv, env = windows_command(info, args)
        return argv, env, cwd
    except MissingTool:
        missing = needed_tool(info, action)
        if info.mode != "steam" or missing:
            raise MissingTool(missing or "umu")
    # --no-term: errors come up as a dialog instead of on a terminal
    if action == RUN_EXE:
        return _protontricks(True) + ["--no-term", "--appid", str(info.appid), exe], {}, cwd
    return _protontricks() + ["--no-term", str(info.appid)] + (["winecfg"] if action == WINECFG else ["--gui"]), {}, cwd


def run(info: PrefixInfo, action: str, exe: Optional[str] = None,
        failed: Optional[Callable[[int, str], None]] = None) -> None:
    """Starts the tool on its own; it outlives nothing of ours. failed(code,
    what it said) is called from a thread when it ends at once with an error."""
    argv, extra, cwd = command(info, action, exe)
    env = {**{k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "LD_PRELOAD")}, **extra}
    logger.info(f"Prefix tool: {' '.join(argv)} ({', '.join(f'{k}={v}' for k, v in extra.items())})")
    log = tempfile.TemporaryFile()
    started = time.monotonic()
    proc = subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                            start_new_session=True)

    def reap():                     # no zombie
        code = proc.wait()
        with log:
            if code and failed and time.monotonic() - started < 15:
                log.seek(0)
                failed(code, log.read()[-4000:].decode("utf-8", "replace"))
    threading.Thread(target=reap, daemon=True, name="prefix-tool-reaper").start()
