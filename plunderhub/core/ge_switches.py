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
"""Switches only newer Proton-GE builds have (launch options, Compatibility):
whether the Proton a game runs with knows them. Unknown to it, they do nothing."""

from pathlib import Path
from typing import Callable, Dict, Optional

from plunderhub.core import fsr4


def _in_script(key: str) -> Callable[[str], bool]:
    return lambda script: key in fsr4._read(script)


def _in_xinput(script: str) -> bool:
    # Wine's own library reads it, the start script doesn't name it
    try:
        dll = Path(script).parent / "files/lib/wine/x86_64-windows/xinput1_4.dll"
        return b"PROTON_XINPUT_ASYNC_POLL" in dll.read_bytes()
    except OSError:
        return False


LOOK: Dict[str, Callable[[str], bool]] = {
    "xinput_async": _in_xinput,                         # GE-Proton11-18
    "cnc_ddraw": _in_script("PROTON_USE_CNC_DDRAW"),    # GE-Proton11-20
    "low_latency": _in_script("LOW_LATENCY_LAYER"),
}


def proton_has_it(field: str, backend, game, proton: Optional[str]) -> Optional[bool]:
    """None when there's no telling - also for a Proton that isn't here yet."""
    known = fsr4.proton_has_it(backend, game, proton, field, ("ge-proton", "proton-ge"), LOOK[field])
    return known
