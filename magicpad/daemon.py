"""magicpad daemon: find the trackpad, grab it, run the engine, emit through uinput."""
from __future__ import annotations

import atexit
import errno
import socket
import glob
import json
import logging
import os
import select
import signal
import subprocess
import sys
import threading
import time
import traceback

from . import config as C
from . import haptics
from .engine import Engine, Geometry, Output, VTP_W, VTP_H
from .linux_input import (
    AbsInfo, EvdevDevice, UInputDevice,
    EV_SYN, EV_KEY, EV_REL, EV_ABS, SYN_REPORT, SYN_DROPPED,
    REL_X, REL_Y, REL_WHEEL, REL_HWHEEL, REL_WHEEL_HI_RES, REL_HWHEEL_HI_RES,
    ABS_X, ABS_Y, ABS_MT_SLOT, ABS_MT_TRACKING_ID, ABS_MT_POSITION_X, ABS_MT_POSITION_Y,
    ABS_MT_PRESSURE, ABS_MT_TOUCH_MAJOR,
    BTN_LEFT, BTN_RIGHT, BTN_MIDDLE, BTN_SIDE, BTN_EXTRA, BTN_TOUCH, TOOL_FOR_COUNT,
    INPUT_PROP_POINTER, INPUT_PROP_BUTTONPAD, KEYS,
)

log = logging.getLogger("magicpad")
APPLE_IDS = {(0x05AC, 0x0265), (0x004C, 0x0265), (0x05AC, 0x0324), (0x004C, 0x0324)}
VTP_RES = 400  # units/mm on the virtual touchpad (libinput scroll deltas are integer units: fine steps = smooth)
RUNTIME = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "magicpad")
STATUS = os.path.join(RUNTIME, "status.json")
LIVE = os.path.join(RUNTIME, "live.json")
MONITOR_FLAG = os.path.join(RUNTIME, "monitor.request")
VPOINTER_NAME = "magicpad pointer"
VTOUCHPAD_NAME = "magicpad touchpad"


# ---------------------------------------------------------------- discovery
def _sysfs_bits(path):
    try:
        words = open(path).read().split()
    except OSError:
        return set()
    bits = set()
    for i, w in enumerate(reversed(words)):
        v = int(w, 16)
        for b in range(64):
            if v >> b & 1:
                bits.add(i * 64 + b)
    return bits


def find_trackpads(globs) -> list[dict]:
    found = []
    for ev in sorted(glob.glob("/sys/class/input/event*")):
        dev = os.path.join(ev, "device")
        try:
            name = open(os.path.join(dev, "name")).read().strip()
            vendor = int(open(os.path.join(dev, "id/vendor")).read(), 16)
            product = int(open(os.path.join(dev, "id/product")).read(), 16)
            bus = int(open(os.path.join(dev, "id/bustype")).read(), 16)
        except (OSError, ValueError):
            continue
        if name.startswith("magicpad"):
            continue
        absb = _sysfs_bits(os.path.join(dev, "capabilities/abs"))
        if ABS_MT_POSITION_X not in absb:
            continue
        if (vendor, product) in APPLE_IDS or C.name_matches(name, globs):
            node = "/dev/input/" + os.path.basename(ev)
            found.append({"node": node, "name": name, "vendor": vendor, "product": product, "bus": bus,
                          "readable": os.access(node, os.R_OK)})
    return found


# ---------------------------------------------------------------- uinput output
class UInputOutput(Output):
    def __init__(self, daemon):
        self.d = daemon
        self.mouse = UInputDevice(
            VPOINTER_NAME, keys=(BTN_LEFT, BTN_RIGHT, BTN_MIDDLE, BTN_SIDE, BTN_EXTRA),
            rels=(REL_X, REL_Y, REL_WHEEL, REL_HWHEEL, REL_WHEEL_HI_RES, REL_HWHEEL_HI_RES),
            product=0x4D50)
        W, H = int(VTP_W * VTP_RES), int(VTP_H * VTP_RES)
        axes = {
            ABS_X: AbsInfo(0, 0, W, 0, 0, VTP_RES), ABS_Y: AbsInfo(0, 0, H, 0, 0, VTP_RES),
            ABS_MT_SLOT: AbsInfo(0, 0, 9), ABS_MT_TRACKING_ID: AbsInfo(0, 0, 65535),
            ABS_MT_POSITION_X: AbsInfo(0, 0, W, 0, 0, VTP_RES),
            ABS_MT_POSITION_Y: AbsInfo(0, 0, H, 0, 0, VTP_RES),
        }
        self.tp = UInputDevice(
            VTOUCHPAD_NAME, keys=(BTN_LEFT, BTN_TOUCH, *TOOL_FOR_COUNT.values()), abs_axes=axes,
            props=(INPUT_PROP_POINTER, INPUT_PROP_BUTTONPAD), product=0x4D51)
        self.kbd = UInputDevice("magicpad keys", keys=tuple(sorted(set(KEYS.values()))), product=0x4D52)
        self.slots: dict[int, int] = {}
        self.next_tid = 1
        self.wfrac = [0.0, 0.0]
        self.wleg = [0.0, 0.0]
        self.dirty_m = self.dirty_t = False
        self.cur_tool = None

    def pointer(self, dx, dy):
        if dx:
            self.mouse.emit(EV_REL, REL_X, dx)
        if dy:
            self.mouse.emit(EV_REL, REL_Y, dy)
        self.dirty_m = True

    def button(self, code, pressed):
        self.mouse.emit(EV_KEY, code, 1 if pressed else 0)
        self.dirty_m = True

    def wheel(self, x, y):
        for i, (code, leg) in enumerate(((REL_HWHEEL_HI_RES, REL_HWHEEL), (REL_WHEEL_HI_RES, REL_WHEEL))):
            v = (x, y)[i]
            if not v:
                continue
            self.wfrac[i] += v
            iv = int(self.wfrac[i])
            if iv:
                self.wfrac[i] -= iv
                self.mouse.emit(EV_REL, code, iv)
                self.wleg[i] += iv
                notches = int(self.wleg[i] / 120)
                if notches:
                    self.wleg[i] -= notches * 120
                    self.mouse.emit(EV_REL, leg, notches)
                self.dirty_m = True

    def vtp(self, touches):
        tp = self.tp
        ids = {t[0] for t in touches}
        for tid_key in list(self.slots):
            if tid_key not in ids:
                tp.emit(EV_ABS, ABS_MT_SLOT, self.slots.pop(tid_key))
                tp.emit(EV_ABS, ABS_MT_TRACKING_ID, -1)
        for key, x, y in touches:
            if key not in self.slots:
                used = set(self.slots.values())
                slot = next(s for s in range(10) if s not in used)
                self.slots[key] = slot
                tp.emit(EV_ABS, ABS_MT_SLOT, slot)
                tp.emit(EV_ABS, ABS_MT_TRACKING_ID, self.next_tid)
                self.next_tid = self.next_tid % 65000 + 1
            else:
                tp.emit(EV_ABS, ABS_MT_SLOT, self.slots[key])
            tp.emit(EV_ABS, ABS_MT_POSITION_X, round(x * VTP_RES))
            tp.emit(EV_ABS, ABS_MT_POSITION_Y, round(y * VTP_RES))
        n = len(touches)
        tool = TOOL_FOR_COUNT.get(min(n, 5)) if n else None
        if tool != self.cur_tool:
            if self.cur_tool:
                tp.emit(EV_KEY, self.cur_tool, 0)
            if tool:
                tp.emit(EV_KEY, tool, 1)
            tp.emit(EV_KEY, BTN_TOUCH, 1 if n else 0)
            self.cur_tool = tool
        if touches:
            tp.emit(EV_ABS, ABS_X, round(touches[0][1] * VTP_RES))
            tp.emit(EV_ABS, ABS_Y, round(touches[0][2] * VTP_RES))
        self.dirty_t = True

    def keys(self, codes):
        for c in codes:
            self.kbd.emit(EV_KEY, c, 1)
        self.kbd.syn()
        for c in reversed(codes):
            self.kbd.emit(EV_KEY, c, 0)
        self.kbd.syn()

    def sync(self):
        if self.dirty_m:
            self.mouse.syn()
            self.dirty_m = False
        if self.dirty_t:
            self.tp.syn()
            self.dirty_t = False

    def set_paused(self, p):
        self.d.on_pause(p)

    def haptic(self, kind):
        self.d.on_haptic(kind)

    def close(self):
        self.mouse.close()
        self.tp.close()
        self.kbd.close()


# ---------------------------------------------------------------- KWin integration
KWIN_SETTINGS = {
    VPOINTER_NAME: [("pointerAccelerationProfileFlat", "b", "true"), ("pointerAccelerationProfileAdaptive", "b", "false"),
                    ("pointerAcceleration", "d", "0"), ("naturalScroll", "b", "false"),
                    ("scrollFactor", "d", "1"), ("middleEmulation", "b", "false")],
    VTOUCHPAD_NAME: [("tapToClick", "b", "false"), ("naturalScroll", "b", "false"), ("scrollFactor", "d", "1"),
                     ("scrollTwoFinger", "b", "true"), ("disableWhileTyping", "b", "false")],
}


def kwin_configure(nodes: dict[str, str]):
    """nodes: device name -> eventN. Runs in a thread; failures are logged, never fatal."""
    for name, ev in nodes.items():
        path = f"/org/kde/KWin/InputDevice/{ev}"
        ok = False
        for _ in range(50):
            r = subprocess.run(["busctl", "--user", "get-property", "org.kde.KWin", path,
                                "org.kde.KWin.InputDevice", "name"], capture_output=True, text=True)
            if r.returncode == 0:
                ok = True
                break
            time.sleep(0.1)
        if not ok:
            log.info("KWin integration: %s (%s) not visible on D-Bus (not KDE?); skipping", name, ev)
            continue
        for prop, sig, val in KWIN_SETTINGS[name]:
            r = subprocess.run(["busctl", "--user", "set-property", "org.kde.KWin", path,
                                "org.kde.KWin.InputDevice", prop, sig, val], capture_output=True, text=True)
            if r.returncode != 0:
                log.debug("KWin: %s.%s failed: %s", name, prop, r.stderr.strip())
        log.info("KWin integration: configured %s (%s)", name, ev)


# ---------------------------------------------------------------- daemon
class Daemon:
    def __init__(self, config_path=C.CONFIG_PATH):
        self.config_path = config_path
        C.ensure(config_path)
        self.cfg = C.load(config_path)
        self.cfg_mtime = self._mtime()
        self.dev: EvdevDevice | None = None
        self.out: UInputOutput | None = None
        self.engine: Engine | None = None
        self.running = True
        self.paused = False
        self.warned_perm: set[str] = set()
        self.slots: dict = {}
        self.cur_slot = 0
        self.button = False
        self.dropped = False
        self.toggle_req = False
        self.reload_req = False
        self.haptic_state = "not applied"
        self.haptic_key = None
        self.monitoring = False
        self.next_live = 0.0
        self.log_seen = 0
        self.max_p_session = 0
        self.act: haptics.Actuator | None = None
        self.wd: haptics.Watchdog | None = None
        self.pulse_state = "not available"

    def _mtime(self):
        try:
            return os.stat(self.config_path).st_mtime_ns
        except OSError:
            return None

    # -------------------------------------------------- status
    def write_status(self, state: str, **extra):
        os.makedirs(RUNTIME, exist_ok=True)
        st = {"state": state, "pid": os.getpid(), "paused": self.paused, "time": time.time(),
              "device": self.dev.path if self.dev else None, "device_name": self.dev.name if self.dev else None,
              "config": self.config_path, "haptics": self.haptic_state, "force_haptic": self.force_haptic_status(),
              **extra}
        tmp = STATUS + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f)
        os.replace(tmp, STATUS)

    # -------------------------------------------------- attach / detach
    def attach(self, info):
        node = info["node"]
        dev = EvdevDevice(node)
        dev.set_monotonic_clock()
        ax, ay = dev.absinfo[ABS_MT_POSITION_X], dev.absinfo[ABS_MT_POSITION_Y]
        rx = ax.resolution or 47
        ry = ay.resolution or 44
        self.geo_scale = (ax.minimum, ay.minimum, rx, ry)
        geom = Geometry(width=(ax.maximum - ax.minimum) / rx, height=(ay.maximum - ay.minimum) / ry,
                        has_pressure=ABS_MT_PRESSURE in dev.abs_codes,
                        has_size=ABS_MT_TOUCH_MAJOR in dev.abs_codes)
        self.nslots = dev.absinfo.get(ABS_MT_SLOT, AbsInfo(maximum=15)).maximum + 1
        self.out = UInputOutput(self)
        self.engine = Engine(self.cfg, geom, self.out)
        self.dev = dev
        self.slots = {}
        self.cur_slot = dev.absinfo.get(ABS_MT_SLOT, AbsInfo()).value
        self.button = False
        self._resync()
        if self.cfg["device"]["grab"] and not self.paused:
            dev.grab(True)
        log.info("attached %s (%s, bus %#x, %04x:%04x) %.0fx%.0f mm, pressure=%s size=%s, slots=%d",
                 node, dev.name, dev.bustype, dev.vendor, dev.product, geom.width, geom.height,
                 geom.has_pressure, geom.has_size, self.nslots)
        self.apply_haptics(force=True)
        self._open_actuator()
        self.sync_hostclick("attach")
        nodes = {VPOINTER_NAME: self.out.mouse.event_node(), VTOUCHPAD_NAME: self.out.tp.event_node()}
        if self.cfg["device"]["kwin_integration"] and all(nodes.values()):
            threading.Thread(target=kwin_configure, args=(nodes,), daemon=True).start()
        self.write_status("running", geometry=[round(geom.width, 1), round(geom.height, 1)],
                          virtual=nodes, abs={k: vars(v) for k, v in
                                              ((str(c), dev.absinfo[c]) for c in sorted(dev.abs_codes))})

    def apply_haptics(self, force=False):
        if not self.dev:
            return
        ck = self.cfg["click"]
        key = (ck["haptic"], ck["silent"], tuple(ck["haptic_click_custom"]), tuple(ck["haptic_release_custom"]))
        if not force and key == self.haptic_key:
            return
        self.haptic_key = key
        try:
            self.haptic_state = haptics.apply(self.dev.path, self.dev.bustype, self.dev.product, ck)
        except OSError as e:
            self.haptic_state = f"failed: {e}"
        log.info("haptics: %s", self.haptic_state)

    # -------------------------------------------------- pulses / host-click mode
    def _open_actuator(self):
        self.act = None
        dev = self.dev
        if dev.product == 0x0324 and dev.bustype == 0x05:
            self.pulse_state = "unavailable: 2024 USB-C model over Bluetooth (pulse framing unknown)"
            return
        node, kind = haptics.find_target(dev.path, dev.bustype)
        if node is None:
            self.pulse_state = "unavailable: " + kind
        elif not os.access(node, os.W_OK):
            self.pulse_state = f"no permission for {node}: {haptics.PERM_HINT}"
        else:
            self.act = haptics.Actuator(node, kind)
            self.pulse_state = f"ready via {node} ({kind})"
        log.info("force-click haptics: %s", self.pulse_state)

    def force_haptic_status(self) -> str:
        mode = self.cfg["click"]["force_haptic"]
        if self.act is None:
            return f"{mode}: {self.pulse_state}"
        hc = "host-click ON" if self.act.hostclick else "firmware clicks"
        return f"{mode} ({hc}), {self.pulse_state}, pulses sent {self.act.sent}, errors {self.act.errors}"

    def want_hostclick(self) -> bool:
        return (self.cfg["click"]["force_haptic"] == "hostclick" and not self.paused and self.dev is not None
                and self.act is not None and self.engine is not None and self.engine.geom.has_pressure)

    def sync_hostclick(self, reason=""):
        """Put the trackpad in the click mode the config asks for (and only while magicpad is in charge)."""
        if self.act is None:
            if self.engine:
                self.engine.hostclick = False
            return
        want = self.want_hostclick()
        if want and not self.act.hostclick:
            if self.engine and self.engine.held_click is not None:
                self.engine.release_all(time.monotonic())
            self.act.set_hostclick(True, reason)
        elif not want and (self.act.hostclick or os.path.exists(self.act.marker)):
            self.act.restore(reason)
        if self.engine:
            self.engine.hostclick = self.act.hostclick

    def pulse_body_for(self, kind: str):
        ck = self.cfg["click"]
        if kind == "force":
            name = ck["force_pulse"]
            if name == "custom":       # raw bytes: the only thing that bypasses the strength slider
                return haptics.pulse_body("custom", ck["force_pulse_custom"], ck["force_pulse_shape"])
            return haptics.strength_body(ck["force_strength"], "force" if name == "strength" else name)
        if kind == "force_release":
            return haptics.pulse_body("tick")
        name = ck["host_click_pulse"] if kind == "click" else ck["host_release_pulse"]
        if name == "strength":
            return haptics.strength_body(ck["host_click_strength"], "click")
        return None if name == "off" else haptics.pulse_body(name)

    def on_haptic(self, kind):
        if self.act is None or self.paused:
            return
        try:
            body = self.pulse_body_for(kind)
        except ValueError as e:
            log.warning("pulse config: %s", e)
            return
        if body is not None:
            self.act.pulse(body)

    def detach(self, reason=""):
        if self.act:
            self.act.close("detach")
            self.act = None
        if self.engine:
            try:
                self.engine.release_all(time.monotonic())
            except Exception:
                pass
        if self.dev:
            log.info("detached %s %s", self.dev.path, reason)
            self.dev.close()
        if self.out:
            self.out.close()
        self.dev = self.out = self.engine = None
        self.write_status("waiting")

    def _resync(self):
        """Read the current multitouch state (after attach or SYN_DROPPED)."""
        dev = self.dev
        try:
            tids = dev.mt_slots(ABS_MT_TRACKING_ID, self.nslots)
            xs = dev.mt_slots(ABS_MT_POSITION_X, self.nslots)
            ys = dev.mt_slots(ABS_MT_POSITION_Y, self.nslots)
            ps = dev.mt_slots(ABS_MT_PRESSURE, self.nslots) if ABS_MT_PRESSURE in dev.abs_codes else [0] * self.nslots
            ms = dev.mt_slots(ABS_MT_TOUCH_MAJOR, self.nslots) if ABS_MT_TOUCH_MAJOR in dev.abs_codes else [0] * self.nslots
            self.slots = {i: {"tid": tids[i], "x": xs[i], "y": ys[i], "p": ps[i], "m": ms[i]}
                          for i in range(self.nslots) if tids[i] >= 0}
            self.button = BTN_LEFT in dev.key_state()
        except OSError as e:
            log.debug("resync failed: %s", e)

    # -------------------------------------------------- pause / reload
    def on_pause(self, p):
        self.paused = p
        if self.dev:
            try:
                self.dev.grab(not p and self.cfg["device"]["grab"])
            except OSError:
                pass
        self.sync_hostclick("paused" if p else "resumed")
        log.info("magicpad %s", "PAUSED - stock driver active" if p else "resumed")
        self.write_status("paused" if p else "running")

    def reload(self):
        try:
            cfg = C.load(self.config_path)
        except Exception as e:
            log.error("config error, keeping previous settings: %s", e)
            return
        for w in cfg.warnings:
            log.warning("config: %s", w)
        self.cfg = cfg
        logging.getLogger().setLevel(cfg["device"]["log_level"].upper())
        if self.engine:
            self.engine.configure(cfg)
            self.apply_haptics()
            self.sync_hostclick("config")
            if self.dev and not self.paused:
                try:
                    self.dev.grab(cfg["device"]["grab"])
                except OSError:
                    pass
        log.info("config reloaded")

    # -------------------------------------------------- events
    def handle(self, t, etype, code, value):
        if self.dropped:
            if etype == EV_SYN and code == SYN_REPORT:
                self.dropped = False
                self._resync()
                self._frame(t)
            return
        if etype == EV_ABS:
            if code == ABS_MT_SLOT:
                self.cur_slot = value
                return
            s = self.slots.get(self.cur_slot)
            if code == ABS_MT_TRACKING_ID:
                if value < 0:
                    self.slots.pop(self.cur_slot, None)
                else:
                    self.slots[self.cur_slot] = {"tid": value, "x": 0, "y": 0, "p": 0, "m": 0} if s is None else {**s, "tid": value}
                return
            if s is None:
                return
            if code == ABS_MT_POSITION_X:
                s["x"] = value
            elif code == ABS_MT_POSITION_Y:
                s["y"] = value
            elif code == ABS_MT_PRESSURE:
                s["p"] = value
            elif code == ABS_MT_TOUCH_MAJOR:
                s["m"] = value
        elif etype == EV_KEY and code == BTN_LEFT:
            self.button = bool(value)
        elif etype == EV_SYN:
            if code == SYN_REPORT:
                self._frame(t)
            elif code == SYN_DROPPED:
                self.dropped = True

    def _frame(self, t):
        x0, y0, rx, ry = self.geo_scale
        touches = {slot: (s["tid"], (s["x"] - x0) / rx, (s["y"] - y0) / ry, s["p"], s["m"])
                   for slot, s in self.slots.items()}
        self.engine.frame(t, touches, self.button)
        e = self.engine
        if e.log_count != self.log_seen:
            new = min(e.log_count - self.log_seen, len(e.log))
            for _, text in list(e.log)[-new:]:
                log.info("%s", text)
            self.log_seen = e.log_count
        if touches:
            self.max_p_session = max(self.max_p_session, e.live_maxp)
        elif self.max_p_session:
            log.debug("touch session max pressure %d", self.max_p_session)
            self.max_p_session = 0
        if self.monitoring and t >= self.next_live:
            self.next_live = t + 0.05
            self._write_live(t, touches)

    def _write_live(self, t, touches):
        e = self.engine
        live = {"t": t, "button": self.button, "held": e.held_click, "force_threshold": e.force_threshold,
                "max_pressure": e.live_maxp, "session_max": self.max_p_session,
                "touches": [{"slot": k, "x": round(v[1], 1), "y": round(v[2], 1), "p": v[3], "size": v[4]}
                            for k, v in sorted(touches.items())],
                "events": list(e.log)[-12:], "log_count": e.log_count, "haptics": self.haptic_state,
                "paused": self.paused}
        tmp = LIVE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(live, f)
        os.replace(tmp, LIVE)

    # -------------------------------------------------- main loop
    def run(self):
        signal.signal(signal.SIGTERM, lambda *a: setattr(self, "running", False))
        signal.signal(signal.SIGINT, lambda *a: setattr(self, "running", False))
        signal.signal(signal.SIGUSR1, lambda *a: setattr(self, "toggle_req", True))
        signal.signal(signal.SIGHUP, lambda *a: setattr(self, "reload_req", True))
        logging.getLogger().setLevel(self.cfg["device"]["log_level"].upper())
        for w in self.cfg.warnings:
            log.warning("config: %s", w)
        if not os.access("/dev/uinput", os.W_OK):
            log.error("/dev/uinput is not writable for this user; run the one-time 'sudo ./install.sh --system' step")
        self.write_status("waiting")
        next_scan = 0.0
        next_cfg = 0.0
        next_notify = 0.0
        atexit.register(lambda: self.act and self.act.close("exit"))
        self.wd = haptics.Watchdog(lambda: self.act, timeout=self.cfg["click"]["watchdog_s"])
        self.wd.start()
        sd_notify("READY=1")
        try:
            while self.running:
                now = time.monotonic()
                self.wd.heartbeat()
                self.wd.timeout = self.cfg["click"]["watchdog_s"]
                if now >= next_notify:
                    next_notify = now + 1.0
                    sd_notify("WATCHDOG=1")
                if self.wd.tripped:
                    self.wd.tripped = False
                    if self.engine:
                        self.engine.hostclick = False
                    self.sync_hostclick("watchdog recovery")
                if self.toggle_req:
                    self.toggle_req = False
                    if self.engine:
                        self.engine.set_paused(not self.engine.paused)
                if self.reload_req or now >= next_cfg:
                    next_cfg = now + 0.4
                    try:
                        self.monitoring = time.time() - os.stat(MONITOR_FLAG).st_mtime < 10
                    except OSError:
                        self.monitoring = False
                    m = self._mtime()
                    if self.reload_req or m != self.cfg_mtime:
                        self.reload_req = False
                        self.cfg_mtime = m
                        self.reload()
                if self.dev is None and now >= next_scan:
                    next_scan = now + 1.0
                    self._try_attach()
                timeout = 0.4 if self.dev else max(0.05, next_scan - now)
                if self.engine:
                    dl = self.engine.next_deadline()
                    if dl is not None:
                        timeout = max(0.0, min(timeout, dl - now))
                fds = [self.dev.fd] if self.dev else []
                try:
                    r, _, _ = select.select(fds, [], [], timeout)
                except InterruptedError:
                    continue
                if self.dev and r:
                    try:
                        for ev in list(self.dev.read_events()):
                            self.handle(*ev)
                    except OSError as e:
                        if e.errno in (errno.ENODEV, errno.EIO, errno.EBADF):
                            self.detach("(device removed)")
                            continue
                        raise
                if self.engine:
                    self.engine.tick(time.monotonic())
        finally:
            self.wd.stop()
            self.detach("(shutdown)")
            self.write_status("stopped")

    def _try_attach(self):
        pads = find_trackpads(self.cfg["device"]["match_names"])
        for p in pads:
            if not p["readable"]:
                if p["node"] not in self.warned_perm:
                    self.warned_perm.add(p["node"])
                    log.error("found %s at %s but cannot read it: install the udev rule "
                              "(sudo ./install.sh --system); it is picked up automatically afterwards", p["name"], p["node"])
                    self.write_status("no-permission", candidate=p)
                continue
            try:
                self.attach(p)
                return
            except OSError as e:
                log.error("could not attach %s: %s", p["node"], e)
                if self.out:
                    self.out.close()
                    self.out = None
                self.engine = None
                self.dev = None


def sd_notify(msg: str):
    """Minimal systemd notify (READY / WATCHDOG keep-alive); no-op outside systemd."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC) as s:
            s.connect(addr)
            s.send(msg.encode())
    except OSError:
        pass


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    path = (argv or sys.argv[1:] or [C.CONFIG_PATH])[0]
    d = Daemon(path)
    try:
        d.run()
    except Exception:
        log.critical("crashed (the trackpad grab has been released; stock driver active):\n%s", traceback.format_exc())
        sys.exit(1)


if __name__ == "__main__":
    main()
