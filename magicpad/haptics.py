"""Magic Trackpad 2 haptic (click feel) configuration over hidraw.

Protocol (reverse-engineered by the community, used by macOS's System Settings "Click" slider):
  Bluetooth: SET_REPORT(feature) id 0xF2, payload  22|23 01 A 78 02 B 24 30 06 01 C 18 48 13
  USB:       SET_REPORT(feature) id 0x22|0x23 on the interface that also has output report 0x53,
             payload 01 A 78 02 B 24 30 06 01 C 18 48 13
0x22 configures the press ("click") feedback, 0x23 the release feedback; A, B, C set its strength.
macOS values (dos1, mwyborski/Linux-Magic-Trackpad-2-Driver#28; dos1's hid-magicmouse fork;
Christian Fressl's 2026 hid-magicmouse "haptic_click" patch):
  light  click 15 04 04 / release 10 00 00
  medium click 17 06 06 / release 14 00 00   (factory default)
  firm   click 1E 08 08 / release 18 02 02
  silent = same but B and C = 0.  off = all zero.
Only these two report ids are ever written. Nothing else (no firmware/unknown reports).
"""
from __future__ import annotations

import fcntl
import glob
import logging
import os

log = logging.getLogger("magicpad.haptics")

PROFILES = {
    "light": ((0x15, 0x04, 0x04), (0x10, 0x00, 0x00)),
    "medium": ((0x17, 0x06, 0x06), (0x14, 0x00, 0x00)),
    "firm": ((0x1E, 0x08, 0x08), (0x18, 0x02, 0x02)),
    "off": ((0, 0, 0), (0, 0, 0)),
}
# Conservative caps for custom values (macOS's firm profile is 1E 08 08).
CAP_A, CAP_BC = 0x30, 0x0C
TEMPLATE = [0x01, 0x00, 0x78, 0x02, 0x00, 0x24, 0x30, 0x06, 0x01, 0x00, 0x18, 0x48, 0x13]  # after the 0x22/0x23 id


def HIDIOCSFEATURE(n):
    return (3 << 30) | (n << 16) | (ord("H") << 8) | 0x06


def payload(kind: int, abc) -> list[int]:
    a, b, c = abc
    p = list(TEMPLATE)
    p[1], p[4], p[9] = a, b, c
    return [kind] + p


def resolve(cfg_click: dict):
    """Return ((click A,B,C), (release A,B,C)) or None for 'unchanged'."""
    mode = cfg_click["haptic"]
    if mode == "unchanged":
        return None
    if mode == "custom":
        cl = [max(0, min(CAP_A if i == 0 else CAP_BC, int(v))) for i, v in enumerate(cfg_click["haptic_click_custom"][:3])]
        rl = [max(0, min(CAP_A if i == 0 else CAP_BC, int(v))) for i, v in enumerate(cfg_click["haptic_release_custom"][:3])]
        click, rel = tuple(cl), tuple(rl)
    else:
        click, rel = PROFILES[mode]
    if cfg_click["silent"]:
        click, rel = (click[0], 0, 0), (rel[0], 0, 0)
    return click, rel


def _hid_dir_for_event(event_node: str) -> str | None:
    p = os.path.realpath(f"/sys/class/input/{os.path.basename(event_node)}/device/device")
    return p if os.path.isdir(os.path.join(p, "hidraw")) or os.path.exists(os.path.join(p, "report_descriptor")) else None


def _has_output_report_0x53(hid_dir: str) -> bool:
    try:
        d = open(os.path.join(hid_dir, "report_descriptor"), "rb").read()
    except OSError:
        return False
    return b"\x85\x53" in d


def find_target(event_node: str, bustype: int):
    """Return (hidraw path, 'bt'|'usb') for the haptic-config interface, or (None, reason)."""
    hid = _hid_dir_for_event(event_node)
    if not hid:
        return None, "no HID device for " + event_node
    if bustype == 0x05:
        cands = [hid]
        kind = "bt"
    else:
        # USB: the haptic config lives on a sibling interface that declares output report 0x53.
        usbdev = os.path.dirname(os.path.dirname(hid))
        cands = [h for h in glob.glob(os.path.join(usbdev, "*", "*:*:*.*")) if _has_output_report_0x53(h)]
        kind = "usb"
        if not cands:
            return None, "no USB interface with output report 0x53"
    for h in cands:
        raws = glob.glob(os.path.join(h, "hidraw", "hidraw*"))
        if raws:
            return "/dev/" + os.path.basename(raws[0]), kind
    return None, "no hidraw node"


def apply(event_node: str, bustype: int, product: int, cfg_click: dict) -> str:
    """Write the click/release feedback. Returns a human-readable status string."""
    vals = resolve(cfg_click)
    if vals is None:
        return "unchanged (firmware setting kept)"
    if product == 0x0324 and bustype == 0x05:
        return "skipped: 2024 USB-C model over Bluetooth has no documented haptic report"
    node, kind = find_target(event_node, bustype)
    if node is None:
        return "unavailable: " + kind
    if not os.access(node, os.W_OK):
        return f"no permission for {node}: run 'sudo ~/magicpad/install.sh --system' once"
    fd = os.open(node, os.O_RDWR | os.O_CLOEXEC)
    try:
        for rid, abc in ((0x22, vals[0]), (0x23, vals[1])):
            body = payload(rid, abc)
            buf = bytearray(([0xF2] + body) if kind == "bt" else body)
            fcntl.ioctl(fd, HIDIOCSFEATURE(len(buf)), buf)
    finally:
        os.close(fd)
    c, r = vals
    return f"applied via {node} ({kind}): click {c[0]:02X} {c[1]:02X} {c[2]:02X}, release {r[0]:02X} {r[1]:02X} {r[2]:02X}"
