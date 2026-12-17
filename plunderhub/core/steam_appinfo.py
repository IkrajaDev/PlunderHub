# SPDX-License-Identifier: GPL-3.0-or-later
"""Steam's binary app cache: what each app is (name, type, oslist, DLCs...).

Two layouts, both undocumented (byte layout after xPaw/SteamAppInfo):

  appcache/appinfo.vdf          one file, formats 27-29 (until 2026-11).
  appcache/appinfo/appinfo_XX.vdf  256 shard files, format 42 (magic
                                0x0756442A) - the Steam client writes these
                                since 2026-11-19 and deletes appinfo.vdf.

Steam may change it again: the callers fall back (installed games only) on
any error, and the Treasure Map says the list couldn't be read.
"""

import struct
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

_LEGACY = {0x07564427: 27, 0x07564428: 28, 0x07564429: 29}
SHARD_MAGIC = 0x0756442A
_SHARD_HEADER = 44


def legacy_path(root: Path) -> Path:
    return root / "appcache" / "appinfo.vdf"


def shard_dir(root: Path) -> Path:
    return root / "appcache" / "appinfo"


def shard_of(appid: int) -> int:
    """The shard an app is kept in: the low byte of MurmurHash3's fmix32."""
    h = appid & 0xFFFFFFFF
    h ^= h >> 16
    h = (h * 0x85EBCA6B) & 0xFFFFFFFF
    h ^= h >> 13
    h = (h * 0xC2B2AE35) & 0xFFFFFFFF
    h ^= h >> 16
    return h & 0xFF


def _shard_files(root: Path) -> List[Path]:
    return sorted(shard_dir(root).glob("appinfo_??.vdf"))


def available(root: Path) -> bool:
    return legacy_path(root).is_file() or bool(_shard_files(root))


def stamp_paths(root: Path) -> List[Path]:
    """The files whose mtimes tell that Steam rewrote its app cache."""
    return [legacy_path(root), shard_dir(root)] + _shard_files(root)


def _cstr(b: bytes, p: int) -> Tuple[str, int]:
    e = b.index(b"\0", p)
    return b[p:e].decode("utf-8", "replace"), e + 1


def _kv(b: bytes, p: int, strs: Optional[List[str]]) -> Tuple[Dict, int]:
    """Binary KeyValues; keys are string-table indexes when strs is given."""
    d: Dict = {}
    while True:
        t = b[p]
        p += 1
        if t in (0x08, 0x0B):
            return d, p
        if strs is not None:
            k = strs[struct.unpack_from("<I", b, p)[0]]
            p += 4
        else:
            k, p = _cstr(b, p)
        if t == 0x00:
            v, p = _kv(b, p, strs)
        elif t == 0x01:
            v, p = _cstr(b, p)
        elif t in (0x02, 0x04, 0x06):
            v = struct.unpack_from("<i", b, p)[0]
            p += 4
        elif t == 0x03:
            v = struct.unpack_from("<f", b, p)[0]
            p += 4
        elif t in (0x07, 0x0A):
            v = struct.unpack_from("<Q", b, p)[0]
            p += 8
        else:
            raise ValueError(f"appinfo kv type {t:#x}")
        d[k] = v


def _strings(b: bytes, p: int, n: int) -> List[str]:
    out = []
    for _ in range(n):
        s, p = _cstr(b, p)
        out.append(s)
    return out


def _read_legacy(path: Path, wanted: set) -> Dict[int, Dict]:
    b = path.read_bytes()
    magic = struct.unpack_from("<I", b, 0)[0]
    version = _LEGACY.get(magic)
    if version is None:
        raise ValueError(f"appinfo magic {magic:#x}")
    strs, p, end_at = None, 8, len(b)
    if version >= 29:
        stoff = struct.unpack_from("<q", b, 8)[0]
        strs = _strings(b, stoff + 4, struct.unpack_from("<I", b, stoff)[0])
        p, end_at = 16, stoff
    # state, last updated, token, sha1, change (+ binary sha1 from 28)
    skip = 60 if version >= 28 else 40
    out = {}
    while p + 8 <= end_at:
        appid, size = struct.unpack_from("<II", b, p)
        if appid == 0:
            break
        if appid in wanted:
            d, _ = _kv(b, p + 8 + skip, strs)
            out[appid] = d
        p += 8 + size
    return out


def _read_shard(path: Path, wanted: set) -> Dict[int, Dict]:
    b = path.read_bytes()
    (magic, _universe, _index, _count, apps, index_size, n_strings,
     strings_size, _data_size) = struct.unpack_from("<9I", b, 0)
    if magic != SHARD_MAGIC:
        raise ValueError(f"appinfo shard magic {magic:#x} ({path.name})")
    strings_at = _SHARD_HEADER + index_size
    data_at = strings_at + strings_size
    strs = None
    out = {}
    p = _SHARD_HEADER
    for _ in range(apps):
        appid, offset, size, summary = struct.unpack_from("<4I", b, p)
        p += 16 + summary
        if appid not in wanted:
            continue
        if strs is None:
            strs = _strings(b, strings_at, n_strings)
        start = data_at + offset
        d, end = _kv(b, start + 20, strs)     # 20: the binary data's sha1
        if end > start + size:
            raise ValueError(f"appinfo shard entry {appid} overran ({path.name})")
        out[appid] = d
    return out


def read(root: Path, wanted: Iterable[int]) -> Dict[int, Dict]:
    """appid -> its appinfo section (common, extended, depots...) of the
    wanted apps Steam knows. Raises when neither layout can be read."""
    wanted = {int(a) for a in wanted}
    shards = {}
    for f in _shard_files(root):
        try:
            shards[int(f.stem[-2:], 16)] = f
        except ValueError:
            pass
    legacy = legacy_path(root)
    if not shards or legacy.is_file() and legacy.stat().st_mtime > max(f.stat().st_mtime for f in shards.values()):
        if not legacy.is_file():
            raise FileNotFoundError("Steam's app cache (appinfo) wasn't found")
        raw = _read_legacy(legacy, wanted)
    else:
        raw: Dict[int, Dict] = {}
        by_shard: Dict[int, set] = {}
        for a in wanted:
            by_shard.setdefault(shard_of(a), set()).add(a)
        for n, apps in by_shard.items():
            if n in shards:
                raw.update(_read_shard(shards[n], apps))
        missing = wanted - set(raw)
        if missing:
            # an app not where the hash says: look through the others
            for n, f in shards.items():
                if n in by_shard:
                    continue
                raw.update(_read_shard(f, missing - set(raw)))
                if not missing - set(raw):
                    break
    return {a: d.get("appinfo", d) if isinstance(d.get("appinfo"), dict) else d for a, d in raw.items()}
