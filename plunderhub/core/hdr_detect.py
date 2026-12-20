"""Whether Proton's HDR switch has to be forced on this desktop.

GE-Proton 11 gives a game HDR only when Wine's Wayland driver sees the
monitor already in HDR. Some desktops switch to HDR only once a game asks
for it, so the monitor looks SDR at start and the game's HDR option stays
grey: Hyprland with render:cm_auto_hdr (the monitor on cm = srgb), KDE at
an SDR brightness equal to the peak brightness. PROTON_FORCE_HDR=1 reports
HDR anyway (GE's own proton script names both cases).

Forcing is harmless where the monitor really shows HDR (in HDR mode, or
switched to it by the desktop) and wrong only where it can't - there the
game sends an HDR picture to an SDR screen and it looks washed out. So it's
forced only where this desktop can show it, judged by the monitor a game
opens on - the active one (an HDR and an SDR monitor side by side: a game on
the SDR one would look washed out):
- Hyprland: the focused monitor HDR-capable with cm_auto_hdr on, or already
  on the hdr / hdredid preset;
- KDE: HDR switched on for the primary monitor (its sdr-brightness vs peak
  can't be read: kscreen-doctor doesn't give the peak, and forcing is
  harmless there).
The answer is kept and refreshed in the background (prefetch at start), so
the launch-options dialog never waits for hyprctl / kscreen-doctor.
Elsewhere (GNOME reports HDR right; X11 and SDR monitors can't show it)
PROTON_ENABLE_HDR=1 alone. Both are written together: a Proton that doesn't
know PROTON_FORCE_HDR (Valve's) goes on the ENABLE one.
"""

import glob
import json
import os
import subprocess
import threading
import time
from typing import List, Optional, Tuple

from plunderhub.core.utils import which
from plunderhub.logging_setup import logger

FORCE_HDR_KEY = "PROTON_FORCE_HDR"

_TTL = 30.0          # the launch-options dialog asks on every redraw; a desktop setting rarely changes
_lock = threading.Lock()
_cached: Optional[tuple] = None    # (monotonic time, (force it?, shows HDR?))


def _run_json(cmd: List[str]):
    if not which(cmd[0]):
        return None
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=2.0)
    except (OSError, subprocess.SubprocessError) as e:
        logger.debug(f"{cmd[0]} failed: {e}")
        return None
    if done.returncode != 0:
        return None
    try:
        return json.loads(done.stdout)
    except ValueError:
        return None


def _hyprland() -> bool:
    monitors = _run_json(["hyprctl", "-j", "monitors"])
    if not isinstance(monitors, list):
        return False
    option = _run_json(["hyprctl", "-j", "getoption", "render:cm_auto_hdr"])
    auto = option.get("int", 0) if isinstance(option, dict) else 0
    enabled = [m for m in monitors if isinstance(m, dict) and not m.get("disabled")]
    mon = next((m for m in enabled if m.get("focused")), enabled[0] if enabled else None)
    if mon is None:
        return False
    if str(mon.get("colorManagementPreset", "")).lower() in ("hdr", "hdredid"):
        return True
    hardware = mon.get("hardwareDetails") if isinstance(mon.get("hardwareDetails"), dict) else {}
    # older Hyprland doesn't say: cm_auto_hdr set on purpose is taken as meant for an HDR monitor
    return isinstance(auto, int) and auto > 0 and bool(hardware.get("hdr", True))


def _kde() -> bool:
    data = _run_json(["kscreen-doctor", "-j"])
    outputs = data.get("outputs") if isinstance(data, dict) else None
    if not isinstance(outputs, list):
        return False
    live = [o for o in outputs if isinstance(o, dict) and o.get("connected", True) and o.get("enabled", True)]
    if not live:
        return False
    # priority 1 = the primary monitor (KDE's display settings)
    primary = min(live, key=lambda o: o.get("priority") if isinstance(o.get("priority"), int) else 99)
    return primary.get("hdr") is True


def _gnome() -> bool:
    """HDR switched on for a monitor (GNOME 48 and newer say so)."""
    from plunderhub.gi_setup import Gio
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    state = bus.call_sync("org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
                          "org.gnome.Mutter.DisplayConfig", "GetCurrentState", None, None,
                          Gio.DBusCallFlags.NO_AUTO_START, 2000, None).unpack()
    return any(properties.get("color-mode") == 1 for _monitor, _modes, properties in state[1])


def _sway() -> bool:
    outputs = _run_json(["swaymsg", "-r", "-t", "get_outputs"])
    live = [o for o in outputs if isinstance(o, dict) and o.get("active", True)] if isinstance(outputs, list) else []
    focused = next((o for o in live if o.get("focused")), live[0] if live else {})
    return focused.get("hdr") is True


def _desktop_shows_it() -> bool:
    """Whether the desktop shows a game's HDR as it's set now."""
    if not os.environ.get("WAYLAND_DISPLAY"):
        return False
    if os.environ.get("SWAYSOCK"):
        return _sway()
    if "gnome" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower():
        return _gnome()
    return _detect()


# --- the monitor: its own data sheet (EDID), as the kernel hands it on - the same on
# every distro and desktop, X11 too

# Built-in OLED screens that do HDR but don't say it: the ones gamescope knows
# (its scripts/00-gamescope/displays): Steam Deck OLED, ROG Ally X20, Legion Go 2 -
# and by the name they give: OneXPlayer F1, Zotac Zone
_HDR_PANELS = frozenset({("VLV", 0x3003), ("VLV", 0x3004), ("SDC", 0x4501), ("SDC", 0x4301)})
_HDR_PANEL_NAMES = (b"YHB02P25", b"ZDZ0501", b"DXQ7D0023")


def _cta_blocks_say_hdr(blocks: bytes) -> bool:
    at = 0
    while at < len(blocks):
        tag, size = blocks[at] >> 5, blocks[at] & 0x1f
        body = blocks[at + 1:at + 1 + size]
        # extended tag 6: HDR static metadata; bit 2 of its curves = PQ, what HDR10 uses
        if tag == 7 and len(body) >= 2 and body[0] == 6 and body[1] & 0x04:
            return True
        at += 1 + size
    return False


def edid_says_hdr(edid: bytes) -> bool:
    if len(edid) < 128 or edid[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        return False
    letters = int.from_bytes(edid[8:10], "big")
    maker = "".join(chr(64 + (letters >> shift & 0x1f)) for shift in (10, 5, 0))
    if (maker, int.from_bytes(edid[10:12], "little")) in _HDR_PANELS \
            or any(name in edid[54:126] for name in _HDR_PANEL_NAMES):
        return True
    for start in range(128, len(edid) - 127, 128):
        block = edid[start:start + 128]
        if block[0] == 0x02 and 4 <= block[2] <= 127:         # CTA-861
            if _cta_blocks_say_hdr(block[4:block[2]]):
                return True
        elif block[0] == 0x70:                                # DisplayID, with CTA blocks inside
            at, end = 5, min(5 + block[2], 127)
            while at + 3 <= end:
                size = block[at + 2]
                if block[at] == 0x81 and _cta_blocks_say_hdr(block[at + 3:min(at + 3 + size, end)]):
                    return True
                at += 3 + size
    return False


def _edid_monitor(drm: str = "/sys/class/drm") -> bool:
    for connector in glob.glob(os.path.join(drm, "card*-*")):
        try:
            with open(os.path.join(connector, "status"), encoding="ascii") as f:
                if f.read().strip() != "connected":
                    continue
            with open(os.path.join(connector, "edid"), "rb") as f:
                if edid_says_hdr(f.read()):
                    return True
        except (OSError, ValueError):
            continue
    return False


def hdr_monitor(wait: bool = False) -> bool:
    """Whether an HDR capable monitor is connected. The desktop's word counts
    too (a driver that doesn't hand the EDID on). wait: let the first question
    wait for the desktop - not on the GTK thread."""
    return _edid_monitor() or (shows_hdr() if wait or _cached is not None else False)


def _detect() -> bool:
    if not os.environ.get("WAYLAND_DISPLAY"):
        return False          # X11: no desktop HDR to force into
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return _hyprland()
    desktop = (os.environ.get("XDG_CURRENT_DESKTOP", "") + ":" + os.environ.get("DESKTOP_SESSION", "")).lower()
    if "kde" in desktop or "plasma" in desktop:
        return _kde()
    return False


_refreshing = False


def _ask() -> Tuple[bool, bool]:
    answers = []
    for question in (_detect, _desktop_shows_it):
        try:
            answers.append(question())
        except Exception as e:     # never let a desktop query break saving launch options
            logger.debug(f"HDR detection failed: {e}")
            answers.append(False)
    return answers[0], answers[1]


def _refresh() -> None:
    global _cached, _refreshing
    answer = _ask()
    with _lock:
        _cached = (time.monotonic(), answer)
        _refreshing = False


def prefetch() -> None:
    """Asks the desktop in the background (at start), so the first dialog doesn't."""
    global _refreshing
    with _lock:
        if _refreshing:
            return
        _refreshing = True
    threading.Thread(target=_refresh, daemon=True, name="plunderhub-hdr-detect").start()


def needs_force_hdr() -> bool:
    """True where PROTON_FORCE_HDR=1 should go with PROTON_ENABLE_HDR=1."""
    return _answer()[0]


def shows_hdr() -> bool:
    """True where a game's HDR gets to the screen now: a Wayland desktop with
    HDR on (KDE, GNOME, Sway) or one that switches to it by itself (Hyprland).
    False where that can't be told."""
    return _answer()[1]


def _answer() -> Tuple[bool, bool]:
    """A known answer comes back at once (an old one is refreshed in the
    background); only the very first question waits for the desktop."""
    global _cached
    with _lock:
        cached = _cached
    if cached is not None:
        if time.monotonic() - cached[0] >= _TTL:
            prefetch()
        return cached[1]
    answer = _ask()
    with _lock:
        _cached = (time.monotonic(), answer)
    return answer


def reset_cache() -> None:
    global _cached
    with _lock:
        _cached = None
