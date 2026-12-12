"""Minimal, dependency-free evdev + uinput bindings (ioctl + struct).

Only what magicpad needs: read events from an evdev node, EVIOCGRAB it, query
abs ranges/capabilities, resync multitouch slots, and create uinput devices.
"""
from __future__ import annotations

import array
import fcntl
import os
import struct
from dataclasses import dataclass

# ---- event types / codes (linux/input-event-codes.h) ----
EV_SYN, EV_KEY, EV_REL, EV_ABS, EV_MSC = 0x00, 0x01, 0x02, 0x03, 0x04
SYN_REPORT, SYN_DROPPED = 0, 3
REL_X, REL_Y, REL_HWHEEL, REL_WHEEL = 0x00, 0x01, 0x06, 0x08
REL_WHEEL_HI_RES, REL_HWHEEL_HI_RES = 0x0B, 0x0C
ABS_X, ABS_Y, ABS_PRESSURE = 0x00, 0x01, 0x18
ABS_MT_SLOT = 0x2F
ABS_MT_TOUCH_MAJOR, ABS_MT_TOUCH_MINOR = 0x30, 0x31
ABS_MT_ORIENTATION = 0x34
ABS_MT_POSITION_X, ABS_MT_POSITION_Y = 0x35, 0x36
ABS_MT_TRACKING_ID = 0x39
ABS_MT_PRESSURE = 0x3A
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE, BTN_SIDE, BTN_EXTRA = 0x110, 0x111, 0x112, 0x113, 0x114
BTN_TOOL_FINGER, BTN_TOOL_QUINTTAP, BTN_TOUCH = 0x145, 0x148, 0x14A
BTN_TOOL_DOUBLETAP, BTN_TOOL_TRIPLETAP, BTN_TOOL_QUADTAP = 0x14D, 0x14E, 0x14F
INPUT_PROP_POINTER, INPUT_PROP_BUTTONPAD = 0x00, 0x02

# Keyboard keys usable in force-click combos (linux/input-event-codes.h)
KEYS = {"esc": 1, "minus": 12, "equal": 13, "backspace": 14, "tab": 15, "enter": 28, "space": 57,
        "ctrl": 29, "leftctrl": 29, "rightctrl": 97, "shift": 42, "leftshift": 42, "rightshift": 54,
        "alt": 56, "leftalt": 56, "rightalt": 100, "altgr": 100, "meta": 125, "super": 125, "leftmeta": 125,
        "rightmeta": 126, "compose": 127, "menu": 139, "home": 102, "up": 103, "pageup": 104, "left": 105,
        "right": 106, "end": 107, "down": 108, "pagedown": 109, "insert": 110, "delete": 111,
        "mute": 113, "volumedown": 114, "volumeup": 115, "print": 99, "sysrq": 99,
        "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63, "f6": 64, "f7": 65, "f8": 66, "f9": 67, "f10": 68,
        "f11": 87, "f12": 88, "back": 158, "forward": 159, "zoomin": 0x1A2, "zoomout": 0x1A3,
        "dashboard": 204, "search": 217, "find": 136}
for _i, _c in enumerate("1234567890"):
    KEYS[_c] = 2 + _i
for _row, _start in (("qwertyuiop", 16), ("asdfghjkl", 30), ("zxcvbnm", 44)):
    for _i, _c in enumerate(_row):
        KEYS[_c] = _start + _i


def parse_combo(spec: str) -> list[int]:
    """'key:ctrl+alt+t' -> [29, 56, 20]. Raises ValueError on unknown names."""
    body = spec.split(":", 1)[1] if ":" in spec else spec
    out = []
    for name in body.lower().replace(" ", "").split("+"):
        if name not in KEYS:
            raise ValueError(f"unknown key '{name}' (known: {', '.join(sorted(KEYS))})")
        out.append(KEYS[name])
    return out
BUS_USB, BUS_BLUETOOTH, BUS_VIRTUAL = 0x03, 0x05, 0x06
TOOL_FOR_COUNT = {1: BTN_TOOL_FINGER, 2: BTN_TOOL_DOUBLETAP, 3: BTN_TOOL_TRIPLETAP,
                  4: BTN_TOOL_QUADTAP, 5: BTN_TOOL_QUINTTAP}

EVENT_FMT = "llHHi"           # struct input_event on 64-bit
EVENT_SIZE = struct.calcsize(EVENT_FMT)


def _IOC(d, t, nr, size):
    return (d << 30) | (size << 16) | (ord(t) << 8) | nr

_R, _W = 2, 1
EVIOCGID = _IOC(_R, "E", 0x02, 8)
def EVIOCGNAME(n): return _IOC(_R, "E", 0x06, n)
def EVIOCGPROP(n): return _IOC(_R, "E", 0x09, n)
def EVIOCGMTSLOTS(n): return _IOC(_R, "E", 0x0A, n)
def EVIOCGBIT(ev, n): return _IOC(_R, "E", 0x20 + ev, n)
def EVIOCGABS(a): return _IOC(_R, "E", 0x40 + a, 24)
EVIOCGRAB = _IOC(_W, "E", 0x90, 4)
EVIOCSCLOCKID = _IOC(_W, "E", 0xA0, 4)
def EVIOCGKEY(n): return _IOC(_R, "E", 0x18, n)

UI_DEV_CREATE = _IOC(0, "U", 1, 0)
UI_DEV_DESTROY = _IOC(0, "U", 2, 0)
UI_DEV_SETUP = _IOC(_W, "U", 3, 92)
UI_ABS_SETUP = _IOC(_W, "U", 4, 28)
UI_SET_EVBIT = _IOC(_W, "U", 100, 4)
UI_SET_KEYBIT = _IOC(_W, "U", 101, 4)
UI_SET_RELBIT = _IOC(_W, "U", 102, 4)
UI_SET_ABSBIT = _IOC(_W, "U", 103, 4)
UI_SET_PROPBIT = _IOC(_W, "U", 110, 4)
def UI_GET_SYSNAME(n): return _IOC(_R, "U", 44, n)


@dataclass
class AbsInfo:
    value: int = 0
    minimum: int = 0
    maximum: int = 0
    fuzz: int = 0
    flat: int = 0
    resolution: int = 0

    def pack(self) -> bytes:
        return struct.pack("6i", self.value, self.minimum, self.maximum, self.fuzz, self.flat, self.resolution)


def _bits(buf: bytes) -> set[int]:
    out = set()
    for i, b in enumerate(buf):
        for j in range(8):
            if b & (1 << j):
                out.add(i * 8 + j)
    return out


class EvdevDevice:
    """A grabbed (or not) evdev node opened non-blocking."""

    def __init__(self, path: str):
        self.path = path
        self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        self.grabbed = False
        try:
            buf = bytearray(256)
            fcntl.ioctl(self.fd, EVIOCGNAME(256), buf)
            self.name = buf.split(b"\0", 1)[0].decode(errors="replace")
            idb = bytearray(8)
            fcntl.ioctl(self.fd, EVIOCGID, idb)
            self.bustype, self.vendor, self.product, self.version = struct.unpack("4H", idb)
            self.abs_codes = self._caps(EV_ABS, 8)
            self.key_codes = self._caps(EV_KEY, 96)
            pb = bytearray(8)
            fcntl.ioctl(self.fd, EVIOCGPROP(8), pb)
            self.props = _bits(bytes(pb))
            self.absinfo = {c: self.get_abs(c) for c in self.abs_codes}
        except Exception:
            os.close(self.fd)
            raise

    def _caps(self, ev, nbytes) -> set[int]:
        buf = bytearray(nbytes)
        fcntl.ioctl(self.fd, EVIOCGBIT(ev, nbytes), buf)
        return _bits(bytes(buf))

    def get_abs(self, code) -> AbsInfo:
        buf = bytearray(24)
        fcntl.ioctl(self.fd, EVIOCGABS(code), buf)
        return AbsInfo(*struct.unpack("6i", buf))

    def grab(self, on: bool = True):
        fcntl.ioctl(self.fd, EVIOCGRAB, 1 if on else 0)
        self.grabbed = on

    def set_monotonic_clock(self):
        try:
            fcntl.ioctl(self.fd, EVIOCSCLOCKID, struct.pack("i", 1))  # CLOCK_MONOTONIC
            return True
        except OSError:
            return False

    def key_state(self) -> set[int]:
        buf = bytearray(96)
        fcntl.ioctl(self.fd, EVIOCGKEY(96), buf)
        return _bits(bytes(buf))

    def mt_slots(self, code: int, nslots: int) -> list[int]:
        """EVIOCGMTSLOTS: current per-slot values for an ABS_MT code (for SYN_DROPPED resync)."""
        arr = array.array("i", [code] + [0] * nslots)
        fcntl.ioctl(self.fd, EVIOCGMTSLOTS(4 * (nslots + 1)), arr, True)
        return list(arr[1:])

    def read_events(self):
        """Yield (sec, type, code, value) for all pending events. Raises OSError(ENODEV) on unplug."""
        try:
            data = os.read(self.fd, EVENT_SIZE * 256)
        except BlockingIOError:
            return
        for off in range(0, len(data) - EVENT_SIZE + 1, EVENT_SIZE):
            s, us, t, c, v = struct.unpack_from(EVENT_FMT, data, off)
            yield s + us / 1e6, t, c, v

    def close(self):
        if self.fd is not None:
            try:
                if self.grabbed:
                    self.grab(False)
            except OSError:
                pass
            os.close(self.fd)
            self.fd = None


class UInputDevice:
    """A virtual input device created through /dev/uinput."""

    def __init__(self, name: str, *, keys=(), rels=(), abs_axes: dict[int, AbsInfo] | None = None,
                 props=(), bustype=BUS_VIRTUAL, vendor=0x1209, product=0x4D50, version=1,
                 path="/dev/uinput"):
        self.name = name
        self.fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            if keys:
                fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
                for k in keys:
                    fcntl.ioctl(self.fd, UI_SET_KEYBIT, k)
            if rels:
                fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_REL)
                for r in rels:
                    fcntl.ioctl(self.fd, UI_SET_RELBIT, r)
            if abs_axes:
                fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_ABS)
                for code, info in abs_axes.items():
                    fcntl.ioctl(self.fd, UI_SET_ABSBIT, code)
                    fcntl.ioctl(self.fd, UI_ABS_SETUP, struct.pack("H2x", code) + info.pack())
            for p in props:
                fcntl.ioctl(self.fd, UI_SET_PROPBIT, p)
            setup = struct.pack("4H80sI", bustype, vendor, product, version, name.encode()[:79], 0)
            fcntl.ioctl(self.fd, UI_DEV_SETUP, setup)
            fcntl.ioctl(self.fd, UI_DEV_CREATE)
        except Exception:
            os.close(self.fd)
            raise
        self._buf: list[bytes] = []

    def sysname(self) -> str | None:
        try:
            buf = bytearray(64)
            fcntl.ioctl(self.fd, UI_GET_SYSNAME(64), buf)
            return buf.split(b"\0", 1)[0].decode()
        except OSError:
            return None

    def event_node(self) -> str | None:
        sn = self.sysname()
        if not sn:
            return None
        base = f"/sys/devices/virtual/input/{sn}"
        try:
            for e in os.listdir(base):
                if e.startswith("event"):
                    return e
        except OSError:
            pass
        return None

    def emit(self, etype: int, code: int, value: int):
        self._buf.append(struct.pack(EVENT_FMT, 0, 0, etype, code, int(value)))

    def syn(self):
        self.emit(EV_SYN, SYN_REPORT, 0)
        data = b"".join(self._buf)
        self._buf.clear()
        try:
            os.write(self.fd, data)
        except BlockingIOError:
            pass

    def close(self):
        if self.fd is not None:
            try:
                fcntl.ioctl(self.fd, UI_DEV_DESTROY)
            except OSError:
                pass
            os.close(self.fd)
            self.fd = None
