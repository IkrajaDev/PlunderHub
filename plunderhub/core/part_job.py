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
"""Putting a Windows part into a game's prefix so that it can be followed,
called off and taken out again - Winetricks itself can do none of these.

What's in the prefix is noted before and after: the files of drive_c (but
users/, where the saves are) and the registry. The difference is the part:

    <prefix>/.plunderhub-parts/<id>/
        record.json   what was there and what the part left, file by file,
                      registry value by registry value
        orig/         the files it replaced or deleted

Taking it out puts back only what is still as the part left it. What a later
part changed again stays, and that part's note then leads to the state before
both - so they can go in any order."""

import filecmp
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from plunderhub.core import prefix_tools as pt, win_parts
from plunderhub.core.utils import cp_words
from plunderhub.logging_setup import logger

FOLDER = ".plunderhub-parts"
_REGS = ("system.reg", "user.reg", "userdef.reg")
# the devices plugged in, written anew at every start: no part's doing
_DEVICES = re.compile(r"\[System\\\\ControlSet\d+\\\\(Enum|Control\\\\(DeviceContainers|DeviceClasses|Video|GraphicsDrivers))\b", re.I)


# --- the registry's files ------------------------------------------------------------------

class Reg:
    """One of Wine's registry files: key -> [its head lines, name -> the
    value's text]. What isn't changed is written back as it was read."""

    def __init__(self, text: str):
        self.top: List[str] = []
        self.keys: Dict[str, list] = {}
        here = None
        lines = iter(text.split("\n"))
        for line in lines:
            if line.startswith("["):
                here = self.keys.setdefault(line[:line.rindex("]") + 1], [[line], {}])
            elif here is None:
                self.top.append(line)
            elif line[:1] in ('"', "@"):
                whole = line
                while whole.endswith("\\"):         # a long hex value goes on in the next line
                    more = next(lines, None)
                    if more is None:
                        break
                    whole += "\n" + more
                m = re.match(r'@|"(?:[^"\\]|\\.)*"', whole)
                here[1][m[0] if m else whole] = whole
            elif line:
                here[0].append(line)

    @classmethod
    def read(cls, path: Path) -> "Reg":
        try:
            return cls(path.read_bytes().decode("latin-1"))
        except OSError:
            return cls("")

    def write(self, path: Path) -> None:
        out = ["\n".join(self.top).rstrip("\n"), ""]
        for head, values in self.keys.values():
            out += [*head, *values.values(), ""]
        out.append("")
        part = path.with_name(path.name + ".ph-part")
        part.write_bytes("\n".join(out).encode("latin-1"))
        os.replace(part, path)


def reg_diff(old: Reg, new: Reg) -> Dict[str, Dict]:
    out = {}
    for key in {**old.keys, **new.keys}:
        if _DEVICES.match(key):
            continue
        a, b = old.keys.get(key), new.keys.get(key)
        va, vb = a[1] if a else {}, b[1] if b else {}
        values = {n: [va.get(n), vb.get(n)] for n in {**va, **vb} if va.get(n) != vb.get(n)}
        if values or not a or not b:
            out[key] = {"head": a[0] if a else None, "gone": b is None, "values": values}
    return out


def reg_undo(now: Reg, diff: Dict[str, Dict]) -> None:
    for key, d in diff.items():
        here = now.keys.get(key)
        if here is None:
            if not d["gone"]:
                continue
            here = now.keys[key] = [list(d["head"]), {}]
        for name, (was, left) in d["values"].items():
            if here[1].get(name) == left:
                if was is None:
                    here[1].pop(name, None)
                else:
                    here[1][name] = was
    # the keys it made go too, once empty (one with others inside needs no entry of its own)
    for key, d in diff.items():
        if d["head"] is None and key in now.keys and not now.keys[key][1]:
            del now.keys[key]


# --- the files ------------------------------------------------------------------------------

def _sig(path: Path) -> Optional[list]:
    try:
        st = os.lstat(path)
        return ["link", os.readlink(path)] if os.path.islink(path) else [st.st_size, st.st_mtime_ns]
    except OSError:
        return None


def files_of(prefix: Path) -> Tuple[Dict[str, list], List[str]]:
    """(file -> what it is, the folders) under drive_c, without users/."""
    root, files, folders = prefix / "drive_c", {}, []
    for here, dirs, names in os.walk(root):
        rel = os.path.relpath(here, prefix)
        if rel == "drive_c":
            dirs[:] = [d for d in dirs if d.lower() != "users"]
        links = [d for d in dirs if os.path.islink(os.path.join(here, d))]
        folders += [f"{rel}/{d}" for d in dirs if d not in links]
        for n in names + links:
            sig = _sig(Path(here, n))
            if sig:
                files[f"{rel}/{n}"] = sig
    return files, folders


def _same(a: Path, b: Path) -> bool:
    try:
        return filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def _put_back(was: list, orig: Path, here: Path) -> None:
    here.parent.mkdir(parents=True, exist_ok=True)
    if was[0] == "link":
        here.symlink_to(was[1])
    else:
        _copy(orig, here)


def _copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([*cp_words(), "--", str(src), str(dst)], check=True, stdin=subprocess.DEVNULL, capture_output=True)


def _log_lines(prefix: Path) -> List[str]:
    try:
        return (prefix / "winetricks.log").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


class Note:
    """The prefix before a part; done() makes the part's record of it."""

    def __init__(self, prefix: Path, verb: str):
        self.prefix, self.verb = prefix, verb
        for old in (prefix / FOLDER).glob("*/before"):      # PlunderHub was closed in the middle of one
            shutil.rmtree(old.parent, ignore_errors=True)
        self.home = prefix / FOLDER / uuid.uuid4().hex[:10]
        self.home.mkdir(parents=True)
        self.files, self.folders = files_of(prefix)
        self.regs = {n: Reg.read(prefix / n) for n in _REGS}
        self.log = _log_lines(prefix)
        _copy(prefix / "drive_c/windows", self.home / "before/drive_c/windows")

    def done(self) -> Dict:
        now, folders = files_of(self.prefix)
        changed: Dict[str, list] = {}
        for p in {**self.files, **now}:
            was, left = self.files.get(p), now.get(p)
            if was == left:
                continue
            kept, a_link = self.home / "before" / p, bool(was) and was[0] == "link"
            if was and not a_link and not os.path.lexists(kept):
                continue            # outside Windows's own folder: a program's file, not ours to judge
            if was and left and _same(self.prefix / p, Path(was[1]) if a_link else kept):
                continue            # Proton copies its own in again at every start
            changed[p] = [was, left]
            if was and not a_link:
                at = self.home / "orig" / p
                at.parent.mkdir(parents=True, exist_ok=True)
                os.replace(kept, at)
        log = _log_lines(self.prefix)
        record = {"verb": self.verb, "at": time.time(), "files": changed,
                  "folders": sorted(set(folders) - set(self.folders)),
                  "folders_gone": sorted(set(self.folders) - set(folders)),
                  "regs": {n: reg_diff(r, Reg.read(self.prefix / n)) for n, r in self.regs.items()},
                  "log": log[len(self.log):] if log[:len(self.log)] == self.log else [self.verb]}
        _write(self.home, record)
        (self.home / "verb").write_text(self.verb, encoding="utf-8")
        shutil.rmtree(self.home / "before", ignore_errors=True)
        return record


def _write(home: Path, record: Dict) -> None:
    part = home / "record.part"
    part.write_text(json.dumps(record), encoding="utf-8")
    os.replace(part, home / "record.json")


def records(prefix: Path) -> List[Tuple[Path, Dict]]:
    """Each part's folder and record, the oldest first."""
    out = []
    for at in (Path(prefix) / FOLDER).glob("*/record.json"):
        try:
            out.append((at.parent, json.loads(at.read_text(encoding="utf-8"))))
        except (OSError, ValueError) as e:
            logger.warning(f"Windows part: {at} can't be read: {e}")
    return sorted(out, key=lambda r: r[1].get("at", 0))


def removable(prefix: Path) -> Dict[str, Path]:
    """The parts that can be taken out: verb -> its folder. (Read from a
    small file beside the record, which can be megabytes.)"""
    out = {}
    for at in sorted((Path(prefix) / FOLDER).glob("*/verb"), key=lambda p: p.stat().st_mtime):
        if (at.parent / "record.json").is_file():
            out[at.read_text(encoding="utf-8")] = at.parent
    return out


def take_out(prefix: Path, home: Path) -> None:
    """The part noted in home goes: everything as it was before it. Nothing
    may run in the prefix."""
    every = records(prefix)
    at = next(i for i, (h, _r) in enumerate(every) if h == home)
    record, later = every[at][1], every[at + 1:]
    for name, diff in record["regs"].items():
        now = Reg.read(prefix / name)
        if not now.keys:
            continue
        reg_undo(now, diff)
        now.write(prefix / name)
        for key, d in diff.items():
            for value, (was, _left) in d["values"].items():
                for _h, r in later:
                    over = r["regs"].get(name, {}).get(key, {}).get("values", {})
                    if value in over:
                        over[value][0] = was
                        break
            for _h, r in later:             # a key this one made, the later one only used
                if key in r["regs"].get(name, {}):
                    if r["regs"][name][key]["head"] is not None and d["head"] is None:
                        r["regs"][name][key]["head"] = None
                    break
    touched = set()
    for p, (was, left) in record["files"].items():
        here, orig = prefix / p, home / "orig" / p
        after = next(((h, r) for h, r in later if p in r["files"]), None)
        if after is not None:
            h, r = after
            r["files"][p][0] = was
            touched.add(h)
            theirs = h / "orig" / p
            if os.path.lexists(theirs):
                theirs.unlink()
            if was and was[0] != "link":
                theirs.parent.mkdir(parents=True, exist_ok=True)
                os.replace(orig, theirs)
            continue
        if _sig(here) != left:
            continue
        if left is not None:
            here.unlink()
        if was:
            _put_back(was, orig, here)
    used = [p for _h, r in later for p in r["files"]]
    for folder in sorted(record["folders"], key=len, reverse=True):
        if any(p.startswith(folder + "/") for p in used):
            continue
        if folder.lower().startswith("drive_c/windows/"):
            shutil.rmtree(prefix / folder, ignore_errors=True)      # with what the part wrote there later
        else:
            try:
                (prefix / folder).rmdir()
            except OSError:
                pass
    for folder in record["folders_gone"]:
        (prefix / folder).mkdir(parents=True, exist_ok=True)
    log = _log_lines(prefix)
    for line in record["log"]:
        if line in log:
            log.reverse()
            log.remove(line)
            log.reverse()
    (prefix / "winetricks.log").write_text("".join(f"{x}\n" for x in log), encoding="utf-8")
    for h, r in later:
        _write(h, r)
    shutil.rmtree(home, ignore_errors=True)


# --- the job --------------------------------------------------------------------------------

_SIZE = {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}


def _bytes(text: str) -> int:
    m = re.fullmatch(r"([\d.]+)\s*([kmg]?)i?b?", text.strip().lower())
    return int(float(m[1]) * _SIZE[m[2]]) if m else 0


class Progress:
    """What Winetricks says, made into: which package, and how far its
    download is (curl's, wget's or aria2c's way of telling)."""

    def __init__(self):
        self.rest, self.loading, self.done, self.total = "", "", 0, 0

    def feed(self, text: str) -> None:
        *lines, self.rest = re.split(r"[\r\n]", self.rest + text)
        for line in lines + ([self.rest] if self.loading else []):
            self._line(line)

    def _line(self, line: str) -> None:
        if m := re.match(r"Downloading \S+ to (\S.*)", line):
            self.loading, self.done, self.total = Path(m[1].strip()).name, 0, 0
        elif not self.loading or not line.strip():
            return
        elif m := re.match(r"\s*(\d{1,3})\s+([\d.]+[kMG]?)\s+\d{1,3}\s+([\d.]+[kMG]?)\s+\d", line):       # curl
            self.total, self.done = _bytes(m[2]), _bytes(m[3])
        elif m := re.search(r"([\d.]+[KMG]i?B)/([\d.]+[KMG]i?B)\((\d+)%\)", line):                        # aria2c
            self.done, self.total = _bytes(m[1]), _bytes(m[2])
        elif m := re.match(r"Length: (\d+)", line):                                                      # wget
            self.total = int(m[1])
        elif m := re.search(r"\s(\d{1,3})%[\s\[]", line):
            self.done = self.total * int(m[1]) // 100
        elif re.match(r"(Using|Executing|Setting|Registering|ntsync|Extracting|\S+\.cab)", line.strip()):
            self.loading = ""
        if self.loading and self.total and self.done >= self.total:
            self.loading = ""


JOBS: Dict[str, "PartJob"] = {}             # prefix -> the one under way, so a page opened again shows it
_lock = threading.Lock()


def job_of(prefix) -> Optional["PartJob"]:
    job = JOBS.get(os.path.realpath(prefix)) if prefix else None
    return job if job is not None and not job.over else None


class PartJob:
    """One part put in (or, with home, taken out). stage: prepare, download,
    install, undo, settle; error: "", "failed", "busy" or "cancelled"."""

    def __init__(self, info: pt.PrefixInfo, verb: str, steps: Optional[List[str]] = None, home: Optional[Path] = None):
        self.info, self.verb, self.home = info, verb, home
        self.prefix = Path(info.prefix)
        self.steps = steps or [verb]        # the packages it consists of, itself the last
        self.stage, self.error, self.over, self.cancelled = "undo" if home else "prepare", "", False, False
        self.began = time.monotonic()
        self.said = Progress()
        self._proc: Optional[subprocess.Popen] = None
        self._before: List[str] = []

    @property
    def setting(self) -> bool:
        """A setting, not a part: nothing to note down."""
        return "=" in self.verb or self.verb in ("win11", "win10", "win81", "win7", "winxp")

    def step(self) -> Tuple[int, str]:
        """(which of its packages it's at, counted from 0; that one's verb)."""
        new = set(_log_lines(self.prefix)[len(self._before):])
        at = next((i for i, v in enumerate(self.steps) if v not in new), len(self.steps) - 1)
        return at, self.steps[at]

    def start(self, done: Optional[Callable[["PartJob"], None]] = None) -> bool:
        key = os.path.realpath(self.prefix)
        with _lock:
            if job_of(key):
                return False
            JOBS[key] = self

        def work():
            try:
                self._remove() if self.home else self._put_in()
            except pt.MissingTool as e:
                self.error = "failed"
                logger.warning(f"Windows part {self.verb}: needs {e}")
            except Exception:
                self.error = self.error or "failed"
                logger.exception(f"Windows part {self.verb} broke off")
            self.over = True
            if done:
                done(self)
        threading.Thread(target=work, name="plunderhub-winpart", daemon=True).start()
        return True

    def cancel(self) -> None:
        if self.home or self.cancelled:
            return
        self.cancelled = True
        self._stop()

    def _stop(self) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
        _end_prefix(self.prefix)

    def _quiet(self, seconds: float) -> bool:
        """Wine writes its registry down a moment after its last program quit."""
        from plunderhub.core.running_detector import prefix_busy
        end = time.monotonic() + seconds
        while prefix_busy(str(self.prefix)):
            if time.monotonic() > end:
                return False
            time.sleep(0.25)
        return True

    def _run(self, args: List[str]) -> Tuple[int, str]:
        argv, extra = pt.windows_command(self.info, args)
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "LD_PRELOAD")}
        env.update(extra, WINEDEBUG="-all")
        self._proc = proc = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                             stderr=subprocess.STDOUT, start_new_session=True)
        if self.cancelled:
            self._stop()
        tail = ""
        while chunk := os.read(proc.stdout.fileno(), 65536):
            text = chunk.decode("utf-8", "replace")
            tail = (tail + text)[-4000:]
            if self.stage in ("download", "install"):
                self.said.feed(text)
                self.stage = "download" if self.said.loading else "install"
        proc.stdout.close()
        return proc.wait(), tail

    def _put_in(self) -> None:
        if not self._quiet(8):
            self.error = "busy"
            return
        note = None
        if not self.setting:
            # a Proton updated since brings the prefix up to date first: not the part's doing
            self._run(["wineboot"])
            self._quiet(20)
            if not self.cancelled:
                note = Note(self.prefix, self.verb)
        self._before = _log_lines(self.prefix)
        code, said = -1, ""
        if not self.cancelled:
            self.stage = "install"
            code, said = self._run(["winetricks", "-q", self.verb])
        ok = code == 0 and not self.cancelled and (self.setting or self.verb in win_parts.installed(self.prefix))
        self.stage = "settle" if ok else "undo"
        quiet = self._quiet(20)
        if not ok and not quiet:
            _end_prefix(self.prefix)
            quiet = self._quiet(10)
        logger.info(f"Windows part {self.verb}: exit {code} in {time.monotonic() - self.began:.0f} s"
                    + ("" if ok else f"{' (cancelled)' if self.cancelled else ''} - {said[-800:]}"))
        if note is not None:
            if ok and not quiet:
                # something still runs there: what it writes yet can't be told from the part's
                shutil.rmtree(note.home, ignore_errors=True)
            else:
                record = note.done()
                if not ok:
                    take_out(self.prefix, note.home)
                else:
                    logger.info(f"Windows part {self.verb}: noted down, {len(record['files'])} files")
        if not ok:
            self.error = "cancelled" if self.cancelled else "failed"

    def _remove(self) -> None:
        if not self._quiet(8):
            self.error = "busy"
            return
        take_out(self.prefix, self.home)
        logger.info(f"Windows part {self.verb}: taken out in {time.monotonic() - self.began:.0f} s")


def _end_prefix(prefix: Path) -> None:
    """Ends everything that runs in the prefix - only called while a part is
    being put in, which starts only in a prefix where nothing runs."""
    from plunderhub.core.running_detector import _realpath, _under
    from plunderhub.core.utils import _proc_pids, _read_proc_environ
    root = _realpath(str(prefix))
    if not root:
        return
    for pid in _proc_pids() or []:
        if int(pid) == os.getpid():
            continue
        env = _read_proc_environ(int(pid))
        for key in ("WINEPREFIX", "STEAM_COMPAT_DATA_PATH"):
            real = _realpath(env.get(key) or "")
            if real and (_under(real, root) or _under(root, real)):
                try:
                    os.kill(int(pid), signal.SIGKILL)
                except OSError:
                    pass
                break
