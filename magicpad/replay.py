"""Synthetic Magic Trackpad 2 event streams + an offline replay harness.

Generates the same evdev event sequences hid-magicmouse produces for the MT2
(protocol B multitouch, ABS ranges from the kernel driver) so the whole pipeline
(event parsing -> engine -> outputs) can be tested without hardware or uinput.
"""
from __future__ import annotations

import json
import math

from . import config as C
from .engine import Engine, Geometry, RecordingOutput
from .linux_input import (EV_SYN, EV_KEY, EV_ABS, SYN_REPORT, ABS_MT_SLOT, ABS_MT_TRACKING_ID,
                          ABS_MT_POSITION_X, ABS_MT_POSITION_Y, ABS_MT_PRESSURE, ABS_MT_TOUCH_MAJOR,
                          ABS_MT_TOUCH_MINOR, BTN_LEFT, BTN_TOUCH, TOOL_FOR_COUNT, ABS_X, ABS_Y, AbsInfo)

# hid-magicmouse.c TRACKPAD2_* constants (kernel 6.x/7.x)
MT2_X = AbsInfo(0, -3678, 3934, 4, 0, 47)
MT2_Y = AbsInfo(0, -2478, 2587, 4, 0, 44)
RATE = 90.0   # Hz, roughly what the MT2 reports over Bluetooth


class Synth:
    """Build a raw event stream. Coordinates are in mm from the pad's top-left."""

    def __init__(self, t0=100.0, rate=RATE):
        self.t = t0
        self.dt = 1.0 / rate
        self.events: list[tuple] = []
        self.slots: dict[int, dict] = {}
        self.tid = 100
        self.button = False

    def _ux(self, x):
        return int(MT2_X.minimum + x * MT2_X.resolution)

    def _uy(self, y):
        return int(MT2_Y.minimum + y * MT2_Y.resolution)

    def _emit(self, typ, code, val):
        self.events.append((self.t, typ, code, val))

    def frame(self, fingers: dict[int, tuple], button=None, advance=True):
        """fingers: slot -> (x_mm, y_mm[, pressure[, major]]); missing slots are lifted."""
        for slot in list(self.slots):
            if slot not in fingers:
                self._emit(EV_ABS, ABS_MT_SLOT, slot)
                self._emit(EV_ABS, ABS_MT_TRACKING_ID, -1)
                del self.slots[slot]
        for slot, f in fingers.items():
            x, y = f[0], f[1]
            p = f[2] if len(f) > 2 else 60
            m = f[3] if len(f) > 3 else 300
            self._emit(EV_ABS, ABS_MT_SLOT, slot)
            if slot not in self.slots:
                self.tid += 1
                self._emit(EV_ABS, ABS_MT_TRACKING_ID, self.tid)
                self.slots[slot] = {}
            self._emit(EV_ABS, ABS_MT_TOUCH_MAJOR, m)
            self._emit(EV_ABS, ABS_MT_TOUCH_MINOR, int(m * 0.8))
            self._emit(EV_ABS, ABS_MT_POSITION_X, self._ux(x))
            self._emit(EV_ABS, ABS_MT_POSITION_Y, self._uy(y))
            self._emit(EV_ABS, ABS_MT_PRESSURE, p)
        if button is not None and button != self.button:
            self.button = button
            self._emit(EV_KEY, BTN_LEFT, 1 if button else 0)
        self._emit(EV_KEY, BTN_TOUCH, 1 if fingers else 0)
        if fingers:
            f0 = fingers[min(fingers)]
            self._emit(EV_ABS, ABS_X, self._ux(f0[0]))
            self._emit(EV_ABS, ABS_Y, self._uy(f0[1]))
        self._emit(EV_SYN, SYN_REPORT, 0)
        if advance:
            self.t += self.dt
        return self

    def idle(self, seconds):
        self.t += seconds
        return self

    def stroke(self, starts: dict[int, tuple], delta: tuple | dict, duration, *, pressure=60, major=300,
               button=None, lift=True, ease=False):
        """Move fingers from starts by delta (same for all, or per-slot dict) over duration."""
        n = max(1, int(round(duration / self.dt)))
        for i in range(n + 1):
            a = i / n
            if ease:
                a = 0.5 - 0.5 * math.cos(math.pi * a)
            fs = {}
            for s, (x, y) in starts.items():
                dx, dy = delta[s] if isinstance(delta, dict) else delta
                fs[s] = (x + dx * a, y + dy * a, pressure, major)
            self.frame(fs, button=button)
        if lift:
            self.frame({}, button=False if button else None)
        return self

    def tap(self, starts: dict[int, tuple], hold=0.07):
        n = max(1, int(round(hold / self.dt)))
        for _ in range(n):
            self.frame({s: (x, y) for s, (x, y) in starts.items()})
        self.frame({})
        return self


class Harness:
    """Feeds raw events through the daemon's parser into an Engine with RecordingOutput,
    running timers at 240 Hz in between frames like the real select() loop."""

    def __init__(self, overrides: dict | None = None, geom=None):
        from .daemon import Daemon
        text = C.default_text(overrides or {})
        self.cfg = C.parse(text)
        self.out = RecordingOutput()
        g = geom or Geometry(width=(MT2_X.maximum - MT2_X.minimum) / MT2_X.resolution,
                             height=(MT2_Y.maximum - MT2_Y.minimum) / MT2_Y.resolution)
        self.engine = Engine(self.cfg, g, self.out)
        d = Daemon.__new__(Daemon)       # parser only; no files, devices or uinput
        d.engine = self.engine
        d.geo_scale = (MT2_X.minimum, MT2_Y.minimum, MT2_X.resolution, MT2_Y.resolution)
        d.slots, d.cur_slot, d.button, d.dropped = {}, 0, False, False
        d.log_seen, d.max_p_session, d.monitoring, d.next_live = 0, 0, False, 0.0
        self.d = d
        self.t = None

    def run(self, events, settle=6.0):
        for ev in events:
            t = ev[0]
            self._ticks_until(t)
            self.d.handle(*ev)
        if events:
            self._ticks_until(events[-1][0] + settle)
        return self.out

    def _ticks_until(self, t):
        if self.t is None:
            self.t = t
        while self.t + 1 / 240 <= t:
            self.t += 1 / 240
            dl = self.engine.next_deadline()
            if dl is not None and dl <= self.t:
                self.engine.tick(self.t)
        self.t = max(self.t, t)


def replay_file(path, overrides=None):
    data = json.load(open(path))
    h = Harness(overrides)
    out = h.run([tuple(e) for e in data["events"]])
    return out
