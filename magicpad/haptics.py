"""Magic Trackpad 2 haptics over hidraw: click feel, one-shot pulses and host-click mode.

All byte values below are protocol facts reverse-engineered by the community; this file is
original MIT code.

1) Click feel (what macOS's System Settings "Click" slider writes). Persistent, firmware clicks.
  Bluetooth: SET_REPORT(feature) id 0xF2, payload  22|23 01 A 78 02 B 24 30 06 01 C 18 48 13
  USB:       SET_REPORT(feature) id 0x22|0x23 on the interface that also has output report 0x53
  0x22 = press feedback, 0x23 = release feedback; A, B, C set its strength. macOS values (dos1,
  mwyborski/Linux-Magic-Trackpad-2-Driver#28; Christian Fressl's 2026 hid-magicmouse patch):
    light  click 15 04 04 / release 10 00 00
    medium click 17 06 06 / release 14 00 00   (factory default)
    firm   click 1E 08 08 / release 18 02 02
    silent = same but B and C = 0.  off = all zero.

2) One-shot pulse ("actuation"): output report 0x53, same 13-byte body layout.
  Bluetooth: OUTPUT report F2 53 <body>  (15 bytes, written to the hidraw node)
  USB:       OUTPUT report 53 <body>     (14 bytes, on the interface that declares report 0x53)
  body = 01 A s1 02 B 24 30 06 01 C 18 s2 s3   (A, B, C strength; s1/s2/s3 waveform shape)
  Values published by the nexustar and Suyurov hid-magicmouse forks (tested on MT2 over BT).
  The 2024 USB-C model names 0x53 "the one-shot actuator output report" (Fressl patch).

3) Host-click mode: feature report 0x21 (BT: F2 21 xx).  xx = 01 the trackpad stops clicking and
  stops its own haptic, the host must decide clicks and fire pulses; xx = 00 back to normal
  (firmware) clicking. The trackpad also comes back in normal mode after it is power-cycled or
  re-connected.

Safety: every pulse is capped byte-by-byte at the strongest published pulse (FORCE_BODY), the
constant bytes are fixed, pulses are rate-limited, and host-click mode is always switched back
off when magicpad stops, pauses, hangs (watchdog) or is killed (systemd ExecStopPost).
"""
from __future__ import annotations

import fcntl
import glob
import logging
import os
import threading
import time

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

# ---------------------------------------------------------------- one-shot pulses (report 0x53)
PULSE_ID = 0x53
HOSTCLICK_ID = 0x21
BT_WRAP = 0xF2
STRENGTH_POS = (1, 4, 9)                 # A, B, C inside the 13-byte body
FIXED_POS = {0: 0x01, 3: 0x02, 5: 0x24, 6: 0x30, 7: 0x06, 8: 0x01, 10: 0x18}
PULSES = {
    "tick":    [0x01, 0x12, 0x50, 0x02, 0x07, 0x24, 0x30, 0x06, 0x01, 0x07, 0x18, 0x38, 0x0A],
    "click":   [0x01, 0x17, 0x78, 0x02, 0x06, 0x24, 0x30, 0x06, 0x01, 0x06, 0x18, 0x48, 0x12],
    "release": [0x01, 0x14, 0x78, 0x02, 0x00, 0x24, 0x30, 0x06, 0x01, 0x00, 0x18, 0x48, 0x12],
    "force":   [0x01, 0x3F, 0x96, 0x02, 0x26, 0x24, 0x30, 0x06, 0x01, 0x26, 0x18, 0x64, 0x18],
}
FORCE_BODY = PULSES["force"]             # hard per-byte ceiling for anything we send
PULSE_NAMES = tuple(PULSES)
MIN_PULSE_GAP_S = 0.035                  # never more than ~28 pulses/s


def cap_body(body) -> list[int]:
    """Clamp a 13-byte pulse body: fixed bytes forced, every byte <= the published force pulse."""
    b = [int(v) & 0xFF for v in body]
    if len(b) != 13:
        raise ValueError("pulse body must be 13 bytes")
    for i, v in FIXED_POS.items():
        b[i] = v
    return [max(0, min(FORCE_BODY[i], v)) for i, v in enumerate(b)]


def pulse_body(name: str, abc=None, shape: str = "click") -> list[int]:
    """Body for a preset ('tick'|'click'|'release'|'force') or 'custom' with strength (A, B, C)
    applied to the waveform shape of another preset."""
    if name == "custom":
        if abc is None or len(abc) != 3:
            raise ValueError("custom pulse needs three strength bytes A B C")
        b = list(PULSES[shape if shape in PULSES else "click"])
        for pos, v in zip(STRENGTH_POS, abc):
            b[pos] = int(v)
        return cap_body(b)
    if name not in PULSES:
        raise ValueError(f"unknown pulse {name!r}; choose from {PULSE_NAMES} or custom")
    return cap_body(PULSES[name])


# Strength slider: 1..100 % maps linearly from a tick-level floor to the capped max (the force preset).
STRENGTH_FLOOR = (0x12, 0x04, 0x04)      # A like the tick preset, B/C like macOS's light click
STRENGTH_MAX = (0x3F, 0x26, 0x26)        # A/B/C of the force preset = the hard cap


def strength_abc(pct) -> tuple[int, int, int] | None:
    """0 -> None (no pulse); 1..100 -> (A, B, C) between STRENGTH_FLOOR and STRENGTH_MAX."""
    p = max(0.0, min(100.0, float(pct)))
    if p <= 0:
        return None
    f = p / 100.0
    return tuple(int(round(lo + (hi - lo) * f)) for lo, hi in zip(STRENGTH_FLOOR, STRENGTH_MAX))


def strength_body(pct, shape: str = "force") -> list[int] | None:
    abc = strength_abc(pct)
    return None if abc is None else pulse_body("custom", abc, shape)


def pulse_report(body, kind: str) -> bytes:
    body = cap_body(body)
    return bytes(([BT_WRAP, PULSE_ID] if kind == "bt" else [PULSE_ID]) + body)


def hostclick_report(on: bool, kind: str) -> bytes:
    v = 0x01 if on else 0x00
    return bytes([BT_WRAP, HOSTCLICK_ID, v] if kind == "bt" else [HOSTCLICK_ID, v])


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
    """Return (hidraw path, 'bt'|'usb') for the haptic interface, or (None, reason)."""
    hid = _hid_dir_for_event(event_node)
    if not hid:
        return None, "no HID device for " + event_node
    if bustype == 0x05:
        cands = [hid]
        kind = "bt"
    else:
        # USB: the haptic interface is a sibling that declares output report 0x53.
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


PERM_HINT = "run the repo's installer once: sudo ~/Applications/magicpad/install.sh --system"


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
        return f"no permission for {node}: {PERM_HINT}"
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


# ---------------------------------------------------------------- actuator + host-click guard
RUNTIME = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "magicpad")
HOSTCLICK_MARKER = os.path.join(RUNTIME, "hostclick-active")


class Actuator:
    """Sends pulses and host-click mode switches to one hidraw node. Thread-safe (the watchdog
    thread may restore normal clicking while the main loop is stuck)."""

    def __init__(self, node: str, kind: str, marker: str = HOSTCLICK_MARKER):
        self.node, self.kind, self.marker = node, kind, marker
        self.lock = threading.RLock()
        self.fd = None
        self.hostclick = False
        self.last_pulse = 0.0
        self.sent = 0
        self.errors = 0

    # low-level I/O (overridden in tests)
    def _open(self):
        if self.fd is None:
            self.fd = os.open(self.node, os.O_RDWR | os.O_CLOEXEC)

    def _write(self, buf: bytes):
        self._open()
        os.write(self.fd, buf)

    def _feature(self, buf: bytes):
        self._open()
        fcntl.ioctl(self.fd, HIDIOCSFEATURE(len(buf)), bytearray(buf))

    def pulse(self, body, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self.lock:
            if now - self.last_pulse < MIN_PULSE_GAP_S:
                return False
            self.last_pulse = now
            try:
                self._write(pulse_report(body, self.kind))
                self.sent += 1
                return True
            except OSError as e:
                self.errors += 1
                log.warning("haptic pulse failed on %s: %s", self.node, e)
                return False

    def set_hostclick(self, on: bool, reason: str = "") -> bool:
        with self.lock:
            try:
                if on:
                    _touch(self.marker)      # marker first: ExecStopPost restores if we die right after
                self._feature(hostclick_report(on, self.kind))
                self.hostclick = on
                if not on:
                    _unlink(self.marker)
                log.info("host-click mode %s%s", "ON" if on else "off (firmware clicks)", f" ({reason})" if reason else "")
                return True
            except OSError as e:
                self.errors += 1
                log.warning("host-click %s failed on %s: %s", "enable" if on else "restore", self.node, e)
                if not on:
                    self.hostclick = False
                return False

    def restore(self, reason: str = "") -> bool:
        """Back to normal firmware clicking if we switched it off. Safe to call any time."""
        with self.lock:
            if not self.hostclick and not os.path.exists(self.marker):
                return True
            return self.set_hostclick(False, reason)

    def close(self, reason: str = "close"):
        with self.lock:
            self.restore(reason)
            if self.fd is not None:
                try:
                    os.close(self.fd)
                except OSError:
                    pass
                self.fd = None


class Watchdog(threading.Thread):
    """If the main loop stops beating while host-click mode is on, restore firmware clicks."""

    def __init__(self, actuator_getter, timeout: float = 2.0, period: float = 0.25):
        super().__init__(name="magicpad-hostclick-watchdog", daemon=True)
        self.get = actuator_getter
        self.timeout = timeout
        self.period = period
        self.beat = time.monotonic()
        self.tripped = False
        self.stop_ev = threading.Event()

    def heartbeat(self):
        self.beat = time.monotonic()

    def check(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        act = self.get()
        if act is not None and act.hostclick and now - self.beat > self.timeout:
            log.error("main loop stalled %.1fs with host-click on: restoring firmware clicks", now - self.beat)
            act.restore("watchdog")
            self.tripped = True
            return True
        return False

    def run(self):
        while not self.stop_ev.wait(self.period):
            try:
                self.check()
            except Exception as e:  # never let the watchdog die silently
                log.error("watchdog error: %s", e)

    def stop(self):
        self.stop_ev.set()


def restore_all(marker: str = HOSTCLICK_MARKER, force: bool = False, nodes=None) -> list[str]:
    """Used by 'magicpadctl restore-click' / systemd ExecStopPost: send 'host-click off' to every
    Magic Trackpad 2 hidraw node if magicpad left host-click on (marker), or always with force."""
    if not force and not os.path.exists(marker):
        return []
    done = []
    for node, kind in (nodes if nodes is not None else trackpad_hidraws()):
        try:
            fd = os.open(node, os.O_RDWR | os.O_CLOEXEC)
            try:
                buf = bytearray(hostclick_report(False, kind))
                fcntl.ioctl(fd, HIDIOCSFEATURE(len(buf)), buf)
            finally:
                os.close(fd)
            done.append(f"{node} ({kind}): firmware clicks restored")
        except OSError as e:
            done.append(f"{node} ({kind}): FAILED {e}")
    if all("FAILED" not in d for d in done):
        _unlink(marker)
    return done


def trackpad_hidraws():
    """(hidraw node, 'bt'|'usb') of every connected MT2 haptic interface (from sysfs, no daemon)."""
    out = []
    for h in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        try:
            ue = open(os.path.join(h, "device", "uevent")).read()
        except OSError:
            continue
        hid = next((l.split("=", 1)[1] for l in ue.splitlines() if l.startswith("HID_ID=")), "")
        parts = hid.split(":")
        if len(parts) != 3:
            continue
        bus, ven, prod = (int(p, 16) for p in parts)
        if prod != 0x0265 or ven not in (0x004C, 0x05AC):
            continue
        dev = os.path.realpath(os.path.join(h, "device"))
        if bus == 0x05:
            out.append(("/dev/" + os.path.basename(h), "bt"))
        elif _has_output_report_0x53(dev):
            out.append(("/dev/" + os.path.basename(h), "usb"))
    return out


def _touch(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(str(os.getpid()))


def _unlink(path):
    try:
        os.unlink(path)
    except OSError:
        pass
