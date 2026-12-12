"""The gesture/motion state machine. Pure logic: frames in, abstract output actions out.

Inputs are already in millimetres (origin top-left of the pad, y grows downward).
Output is an object implementing the Output protocol below; the daemon maps it to
uinput devices, tests use RecordingOutput.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from collections import deque

from .linux_input import BTN_LEFT, BTN_RIGHT, BTN_MIDDLE, BTN_SIDE, BTN_EXTRA, parse_combo
from .motion import PointerCurve, SpeedEstimator, Momentum, ScrollSmoother, scroll_gain

# Size of the virtual touchpad used for scroll / pinch / swipe passthrough (mm).
VTP_W, VTP_H = 800.0, 800.0
VTP_CX, VTP_CY = VTP_W / 2, VTP_H / 2
FAKE_SPREAD = 12.0      # mm between the two synthetic scroll fingers

BTN_FOR = {"left": BTN_LEFT, "right": BTN_RIGHT, "middle": BTN_MIDDLE, "back": BTN_SIDE, "forward": BTN_EXTRA}


class Output:
    def pointer(self, dx: int, dy: int): ...
    def button(self, code: int, pressed: bool): ...
    def wheel(self, v120x: float, v120y: float): ...
    def vtp(self, touches: list[tuple[int, float, float]]): ...   # full virtual-touchpad state, mm
    def sync(self): ...
    def set_paused(self, paused: bool): ...
    def keys(self, codes: list[int]): ...       # press codes in order, release in reverse
    def haptic(self, kind: str): ...            # 'click' | 'release' | 'force' | 'force_release'


class RecordingOutput(Output):
    def __init__(self):
        self.events: list = []
        self.px = self.py = 0
        self.wx = self.wy = 0.0
        self.buttons: dict[int, bool] = {}
        self.vtp_state: list = []
        self.vtp_frames = 0
        self.paused = False

    def pointer(self, dx, dy):
        self.px += dx
        self.py += dy
        self.events.append(("pointer", dx, dy))

    def button(self, code, pressed):
        self.buttons[code] = pressed
        self.events.append(("button", code, pressed))

    def wheel(self, x, y):
        self.wx += x
        self.wy += y
        self.events.append(("wheel", x, y))

    def vtp(self, touches):
        self.vtp_state = list(touches)
        self.vtp_frames += 1
        self.events.append(("vtp", tuple(touches)))

    def sync(self):
        pass

    def set_paused(self, p):
        self.paused = p
        self.events.append(("paused", p))

    def keys(self, codes):
        self.events.append(("keys", tuple(codes)))

    def haptic(self, kind):
        self.events.append(("haptic", kind))

    def haptics(self, kind=None):
        return [e[1] for e in self.events if e[0] == "haptic" and (kind is None or e[1] == kind)]

    def clicks(self, code=BTN_LEFT):
        return sum(1 for e in self.events if e[0] == "button" and e[1] == code and e[2])


@dataclass
class Contact:
    slot: int
    tid: int
    x: float
    y: float
    pressure: int = 0
    major: int = 0
    t0: float = 0.0
    sx: float = 0.0
    sy: float = 0.0
    lx: float = 0.0      # last position consumed by pointer motion
    ly: float = 0.0
    moved: float = 0.0   # max distance from start (mm)
    palm: bool = False
    edge: bool = False
    light: bool = False
    clicked: bool = False

    def __post_init__(self):
        self.sx, self.sy, self.lx, self.ly = self.x, self.y, self.x, self.y


@dataclass
class Geometry:
    width: float = 160.0
    height: float = 115.0
    has_pressure: bool = True
    has_size: bool = True


class Engine:
    def __init__(self, cfg, geom: Geometry, out: Output):
        self.geom = geom
        self.out = out
        self.contacts: dict[int, Contact] = {}
        self.paused = False
        self.t = 0.0
        # session state
        self.mode = None
        self.session_active = False
        self.sess = {}
        self.held_click = None          # button code currently held by a click
        self.force_fired = False
        self.left_suppressed = False
        self.click_t = 0.0
        self.click_base = 0
        self.force_threshold = None
        self.live_maxp = 0
        self.log = deque(maxlen=50)     # (t, text) recent click / force events, for 'magicpadctl monitor'
        self.log_count = 0
        self.phys_button = False
        self.pressure_pressed = False
        self.hostclick = False          # set by the daemon while the trackpad is in host-click mode
        # pointer state
        self.primary = None
        self.frac = [0.0, 0.0]
        self.smooth = [0.0, 0.0]
        self.speed = SpeedEstimator()
        # 2-finger classification
        self.pend = None
        # scroll state
        self.scroll_hist: list = []
        self.wfrac = [0.0, 0.0]
        self.fake = None                # (x, y) centroid of synthetic fingers when they are down
        self.fake_hold_until = None
        self.momentum = Momentum()
        self.sscroll = ScrollSmoother()
        self.sc_last = 0.0
        self.mom_last = 0.0
        # passthrough
        self.pass_on = False
        # timers
        self.tap_release_at = None
        self.tap_button = None
        self.tapdrag = False
        self.dragrelease_at = None
        self.drag3_release_at = None
        self.drag3_held = False
        self.five = None
        self.configure(cfg)

    # ------------------------------------------------------------------ config
    def configure(self, cfg):
        self.cfg = cfg
        self.curve = PointerCurve(cfg["pointer"])
        self.speed.window = cfg["pointer"]["speed_window_ms"] / 1000.0
        m = cfg["momentum"]
        self.momentum.friction = m["friction"]
        self.momentum.stop_speed = m["stop_speed_mm_s"]
        self.momentum.max_ms = m["max_ms"]

    # ------------------------------------------------------------------ helpers
    def _c(self, sec, key):
        return self.cfg[sec][key]

    def _mom_hz(self) -> float:
        return float(self._c("momentum", "rate_hz") or self._c("scroll", "output_hz") or 120)

    def _is_thumb(self, c: Contact, others_active: bool) -> bool:
        p = self.cfg["palm"]
        if not others_active:
            return False
        in_zone = c.y > self.geom.height - p["thumb_zone_mm"]
        big = self.geom.has_size and c.major >= p["thumb_size_threshold"]
        return (in_zone and c.moved < 2.0) or big

    def active_contacts(self) -> list[Contact]:
        cs = [c for c in self.contacts.values() if not (c.palm or c.edge or c.light)]
        if len(cs) > 1:
            non_thumb = [c for c in cs if not self._is_thumb(c, True)]
            if non_thumb:
                cs = non_thumb
        return sorted(cs, key=lambda c: c.slot)

    def _update_flags(self, c: Contact):
        p = self.cfg["palm"]
        if self.geom.has_size and c.major > p["size_threshold"]:
            c.palm = True
        if (self.geom.has_pressure and c.pressure > p["pressure_threshold"] and not c.clicked
                and not self.phys_button and self.held_click is None and c.moved < 1.0
                and self.t - c.t0 < 0.15):
            c.palm = True
        if c.edge and (abs(c.x - c.sx) > 5.0 and
                       abs(c.x - self.geom.width / 2) < abs(c.sx - self.geom.width / 2)):
            c.edge = False
        if p["min_pressure"] > 0 and self.geom.has_pressure:
            c.light = c.pressure < p["min_pressure"]
        else:
            c.light = False

    # ------------------------------------------------------------------ main input
    def frame(self, t: float, touches: dict[int, tuple], button: bool):
        """touches: slot -> (tracking_id, x_mm, y_mm, pressure, touch_major)."""
        self.t = t
        new_touch = False
        for slot in list(self.contacts):
            if slot not in touches or touches[slot][0] != self.contacts[slot].tid:
                del self.contacts[slot]
        for slot, (tid, x, y, pr, mj) in touches.items():
            c = self.contacts.get(slot)
            if c is None:
                c = Contact(slot, tid, x, y, pr, mj, t0=t)
                em = self.cfg["palm"]["edge_mm"]
                c.edge = em > 0 and (x < em or x > self.geom.width - em)
                self.contacts[slot] = c
                new_touch = True
            else:
                c.x, c.y, c.pressure, c.major = x, y, pr, mj
                c.moved = max(c.moved, math.hypot(x - c.sx, y - c.sy))
            self._update_flags(c)

        self._five_finger(t)
        if self.paused:
            self.out.sync()
            return

        if new_touch and not self.session_active:
            self._begin_session(t)

        act = self.active_contacts()
        n = len(act)
        if self.session_active:
            s = self.sess
            s["max_n"] = max(s["max_n"], n)
            for c in act:
                s["max_moved"] = max(s["max_moved"], c.moved)

        self._handle_buttons(t, button, act)
        self._dispatch(t, act)

        if not self.contacts and self.session_active:
            self._end_session(t)
        self.out.sync()

    # ------------------------------------------------------------------ session
    def _begin_session(self, t):
        self.session_active = True
        self.sess = {"t0": t, "max_n": 0, "max_moved": 0.0, "clicked": False, "gesture": False,
                     "stopped_momentum": False}
        if self.momentum.active:
            self.momentum.stop()
            self.sess["stopped_momentum"] = True
            if self.fake is not None:
                self.fake_hold_until = t + self._c("momentum", "stop_hold_ms") / 1000.0
        if self.tap_release_at is not None and self._c("tap", "drag"):
            # second touch inside the tap-drag window: keep the button held and drag.
            self.tap_release_at = None
            self.tapdrag = True
        if self.dragrelease_at is not None:
            self.dragrelease_at = None   # drag lock: continue drag
        self.mode = None

    def _end_session(self, t):
        s = self.sess
        self.session_active = False
        prev_mode = self.mode
        self._leave_mode(t, n_after=0)
        if self.tapdrag:
            self.tapdrag = False
            if self._c("tap", "drag_lock"):
                self.dragrelease_at = t + self._c("tap", "drag_lock_ms") / 1000.0
            else:
                self._release_tap_button()
        elif (self._c("tap", "enabled") and not s["clicked"] and not s["gesture"]
              and not s["stopped_momentum"] and prev_mode not in ("drag3",)
              and t - s["t0"] <= self._c("tap", "max_time_ms") / 1000.0
              and s["max_moved"] <= self._c("tap", "max_move_mm") and s["max_n"] >= 1):
            self._tap(t, s["max_n"])
        self.mode = None
        self.primary = None

    def _tap(self, t, n):
        if n == 1:
            name = "left"
        elif n == 2:
            name = self._c("tap", "two_finger")
        elif n == 3:
            name = self._c("tap", "three_finger")
        else:
            return
        if name == "none":
            return
        code = BTN_FOR[name]
        if self.held_click is not None or self.drag3_held:
            return
        self.out.button(code, True)
        self.out.sync()
        if code == BTN_LEFT and self._c("tap", "drag"):
            self.tap_button = code
            self.tap_release_at = t + self._c("tap", "drag_window_ms") / 1000.0
        else:
            self.out.button(code, False)

    def _release_tap_button(self):
        if self.tap_button is not None:
            self.out.button(self.tap_button, False)
            self.out.sync()
        self.tap_button = None
        self.tap_release_at = None
        self.dragrelease_at = None

    # ------------------------------------------------------------------ buttons
    def _handle_buttons(self, t, button: bool, act: list[Contact]):
        src = self._c("click", "source")
        pressed_phys = button
        maxp = max((c.pressure for c in act), default=0)
        host = self.hostclick and self.geom.has_pressure
        if host:
            # the trackpad no longer clicks by itself: decide clicks from pressure
            src, pressed_phys = "pressure", False
            p_on, p_off = self._c("click", "host_press_pressure"), self._c("click", "host_release_pressure")
        else:
            p_on, p_off = self._c("click", "press_pressure"), self._c("click", "release_pressure")
        if src in ("pressure", "both") and self.geom.has_pressure:
            if not self.pressure_pressed and maxp >= p_on:
                self.pressure_pressed = True
            elif self.pressure_pressed and maxp < min(p_off, p_on - 1):
                self.pressure_pressed = False
        else:
            self.pressure_pressed = False
        if src == "button":
            down = pressed_phys
        elif src == "pressure":
            down = self.pressure_pressed
        else:
            down = pressed_phys or self.pressure_pressed
        self.phys_button = pressed_phys

        self.live_maxp = maxp
        if down and self.held_click is None:
            if self.tap_button is not None:
                self._release_tap_button()
            code = self._click_button(act)
            self.held_click = code
            self.force_fired = False
            self.left_suppressed = False
            self.click_t = t
            self.click_base = maxp
            if self.session_active:
                self.sess["clicked"] = True
            for c in self.contacts.values():
                c.clicked = True
            if host:
                self.out.haptic("click")
            self.out.button(code, True)
            self._logev((t, f"click {self._bname(code)} at pressure {maxp}"))
        elif not down and self.held_click is not None:
            if host:
                self.out.haptic("release")
            elif self.force_fired and self._c("click", "force_haptic") != "off"                     and self._c("click", "force_release_pulse"):
                self.out.haptic("force_release")
            if not self.left_suppressed:
                self.out.button(self.held_click, False)
            self._logev((t, f"release (pressure {maxp})"))
            self.held_click = None
            self.left_suppressed = False
            self.force_threshold = None

        # force click: press harder after the click
        fc = self._c("click", "force_click")
        if self.held_click is not None and self.geom.has_pressure:
            if t - self.click_t < 0.06:
                self.click_base = max(self.click_base, maxp)   # settle: firmware click overshoot
            if self._c("click", "force_mode") == "relative":
                thr = min(250, self.click_base + self._c("click", "force_delta"))
            else:
                thr = self._c("click", "force_pressure")
            self.force_threshold = thr
            fh = self._c("click", "force_haptic")
            if (fc != "none" or fh != "off") and not self.force_fired and maxp >= thr and t - self.click_t >= 0.06:
                self.force_fired = True
                if fh != "off":
                    self.out.haptic("force")
                if fc != "none":
                    self._force_action(t, fc, maxp, thr)
                else:
                    self._logev((t, f"FORCE CLICK (haptic only, pressure {maxp} >= {thr})"))
            elif self.force_fired and maxp < thr - self._c("click", "force_hysteresis"):
                self.force_fired = False
                if fh != "off" and self._c("click", "force_release_pulse"):
                    self.out.haptic("force_release")

    def _logev(self, item):
        self.log.append(item)
        self.log_count += 1

    @staticmethod
    def _bname(code):
        return {BTN_LEFT: "left", BTN_RIGHT: "right", BTN_MIDDLE: "middle", BTN_SIDE: "back",
                BTN_EXTRA: "forward"}.get(code, str(code))

    def _force_action(self, t, fc, maxp, thr):
        self.out.sync()
        if self._c("click", "force_release_left") and self.held_click == BTN_LEFT and not self.left_suppressed \
                and fc != "double":
            self.out.button(BTN_LEFT, False)
            self.out.sync()
            self.left_suppressed = True
        if fc == "double":
            if not self.left_suppressed:
                self.out.button(self.held_click, False); self.out.sync()
                self.out.button(self.held_click, True); self.out.sync()
        elif fc.startswith("key:"):
            try:
                self.out.keys(parse_combo(fc))
            except ValueError as e:
                self._logev((t, f"force click: bad key combo: {e}"))
                return
        else:
            code = BTN_FOR[fc]
            self.out.button(code, True); self.out.sync()
            self.out.button(code, False); self.out.sync()
        self._logev((t, f"FORCE CLICK -> {fc} (pressure {maxp} >= {thr})"))

    def _click_button(self, act: list[Contact]) -> int:
        corner = self._c("click", "secondary_corner")
        if corner != "none" and act:
            pct = self._c("click", "corner_pct") / 100.0
            c = act[0] if len(act) == 1 else max(act, key=lambda k: k.pressure)
            in_y = c.y > self.geom.height * (1 - pct)
            in_x = c.x > self.geom.width * (1 - pct) if corner == "bottom-right" else c.x < self.geom.width * pct
            if in_x and in_y:
                return BTN_RIGHT
        if self._c("click", "clickfinger"):
            n = len(act)
            if n == 2:
                return BTN_RIGHT
            if n >= 3:
                return BTN_MIDDLE
        return BTN_LEFT

    # ------------------------------------------------------------------ mode machine
    def _dispatch(self, t, act: list[Contact]):
        n = len(act)
        mode = self.mode
        tfd = self._c("three_finger_drag", "enabled")
        swipe_n = 4 if tfd else 3

        if self.held_click is not None and n >= 1 and mode not in ("swipe",):
            # click-and-drag: move the pointer with the finger that is moving the most
            if mode not in ("pointer", "drag3"):
                self._leave_mode(t, n)
                self.mode = "pointer"
                self.primary = None
            if self.mode == "pointer":
                self._pointer(t, max(act, key=lambda c: c.moved) if n > 1 else act[0])
            elif self.mode == "drag3":
                self._drag3(t, act)
            return

        if mode == "locked":
            if n >= 3 and self.sess.get("lock_n", 0) < n:
                self.mode = None       # more fingers landed: allow a new gesture
            else:
                return
        mode = self.mode

        if n == 0:
            if mode in ("scroll", "pinch", "swipe", "drag3"):
                self._leave_mode(t, 0)
                self.mode = None
            return

        if n >= swipe_n:
            if mode != "swipe":
                self._leave_mode(t, n)
                if self._c("gestures", "swipe_passthrough"):
                    self.mode = "swipe"     # (a still 3-finger tap remains a tap: see _end_session)
                else:
                    self._lock(n)
                    return
            self._passthrough(act)
            return

        if n == 3 and tfd:
            if mode == "swipe":
                self._leave_mode(t, n)
                self._lock(n)
                return
            if mode != "drag3":
                self._leave_mode(t, n)
                self.mode = "drag3"
                self.sess["gesture"] = True
                self.drag3_release_at = None
                self.d3_last = self._centroid(act)
                self.d3_start = self.d3_last
                self.speed.reset()
            self._drag3(t, act)
            return

        if n == 2:
            if mode in ("scroll", "pinch"):
                if mode == "scroll":
                    self._scroll(t, act)
                else:
                    self._passthrough(act)
                return
            if mode in ("swipe", "drag3"):
                self._leave_mode(t, n)
                self._lock(n)
                return
            if mode != "pending2":
                self.mode = "pending2"
                self.pend = {c.slot: (c.x, c.y) for c in act}
                self.pend_spread = self._spread(act)
            self._classify2(t, act)
            return

        # n == 1
        if mode in ("scroll", "pinch", "swipe", "drag3"):
            self._leave_mode(t, 1)
            if self._c("pointer", "after_gesture_lock"):
                self._lock(1)
                return
            self.mode = "pointer"
            self.primary = None
        if mode == "pending2":
            self.mode = "pointer"
            self.primary = None
        if self.mode is None:
            self.mode = "pointer"
        self._pointer(t, act[0])

    def _lock(self, n):
        self.mode = "locked"
        self.sess["lock_n"] = n

    def _leave_mode(self, t, n_after):
        mode = self.mode
        if mode == "scroll":
            self._end_scroll(t, fling=(n_after == 0 or n_after == 1))
        elif mode in ("pinch", "swipe"):
            self._passthrough_end()
        elif mode == "drag3":
            if self.drag3_held:
                delay = self._c("three_finger_drag", "release_delay_ms") / 1000.0
                if n_after == 0 and delay > 0:
                    self.drag3_release_at = t + delay
                else:
                    self._drag3_release()
        if mode is not None and mode != "pointer":
            self.primary = None

    # ------------------------------------------------------------------ pointer
    def _pointer(self, t, c: Contact):
        if self.primary != c.slot:
            self.primary = c.slot
            c.lx, c.ly = c.x, c.y
            self.speed.reset()
            self.smooth = [0.0, 0.0]
            return
        dz = self._c("pointer", "deadzone_mm")
        if dz > 0 and c.moved < dz:
            c.lx, c.ly = c.x, c.y
            return
        dx, dy = c.x - c.lx, c.y - c.ly
        c.lx, c.ly = c.x, c.y
        self._move(t, dx, dy, 1.0)

    def _move(self, t, dx, dy, mult):
        dist = math.hypot(dx, dy)
        v = self.speed.add(t, dist)
        if dist == 0:
            return
        k = self.curve.px_per_mm(v) * mult
        sm = self._c("pointer", "smoothing")
        if sm > 0:
            self.smooth[0] = sm * self.smooth[0] + (1 - sm) * dx * k
            self.smooth[1] = sm * self.smooth[1] + (1 - sm) * dy * k
            ox, oy = self.smooth
        else:
            ox, oy = dx * k, dy * k
        self.frac[0] += ox
        self.frac[1] += oy
        ix, iy = int(self.frac[0]), int(self.frac[1])
        if ix or iy:
            self.frac[0] -= ix
            self.frac[1] -= iy
            self.out.pointer(ix, iy)

    # ------------------------------------------------------------------ three-finger drag
    @staticmethod
    def _centroid(act):
        return (sum(c.x for c in act) / len(act), sum(c.y for c in act) / len(act))

    def _drag3(self, t, act):
        cx, cy = self._centroid(act)
        lx, ly = self.d3_last
        self.d3_last = (cx, cy)
        if not self.drag3_held:
            sx, sy = self.d3_start
            if math.hypot(cx - sx, cy - sy) < 1.0:
                return
            if self.held_click is None:
                self.out.button(BTN_LEFT, True)
                self.drag3_held = True
        self._move(t, cx - lx, cy - ly, self._c("three_finger_drag", "speed"))

    def _drag3_release(self):
        if self.drag3_held:
            self.out.button(BTN_LEFT, False)
            self.out.sync()
        self.drag3_held = False
        self.drag3_release_at = None

    # ------------------------------------------------------------------ two-finger classify
    @staticmethod
    def _spread(act):
        a, b = act[0], act[1]
        return math.hypot(a.x - b.x, a.y - b.y)

    def _classify2(self, t, act):
        p = self.pend
        if set(p) != {c.slot for c in act}:
            self.pend = {c.slot: (c.x, c.y) for c in act}
            self.pend_spread = self._spread(act)
            return
        d = [(c.x - p[c.slot][0], c.y - p[c.slot][1]) for c in act]
        m = [math.hypot(*v) for v in d]
        dspread = abs(self._spread(act) - self.pend_spread)
        start = self._c("scroll", "start_mm")
        pinch_ok = self._c("gestures", "pinch")
        if pinch_ok and dspread >= self._c("gestures", "pinch_start_mm"):
            self.mode = "pinch"
            self.sess["gesture"] = True
            self._passthrough(act)
            return
        if max(m) < start:
            return
        # one finger resting, the other moving -> it's pointing (resting thumb), like macOS
        if min(m) < 0.25 * max(m) and max(m) > 2 * start:
            self.mode = "pointer"
            mover = act[0] if m[0] > m[1] else act[1]
            self.primary = None
            self._pointer(t, mover)
            return
        dot = d[0][0] * d[1][0] + d[0][1] * d[1][1]
        if dot < 0 and pinch_ok:
            self.mode = "pinch"
            self.sess["gesture"] = True
            self._passthrough(act)
            return
        if min(m) < 0.25 * max(m):
            return   # not decided yet
        self.mode = "scroll"
        self.sess["gesture"] = True
        self._start_scroll(t, act)

    # ------------------------------------------------------------------ scrolling
    def _start_scroll(self, t, act):
        self.scroll_last = self._centroid(act)
        self.scroll_hist = []
        smode = self._c("scroll", "mode")
        if smode == "touchpad":
            if self.fake is None:
                self.fake = (VTP_CX, VTP_CY)
                self._emit_fake()
            self.fake_hold_until = None
        elif smode == "passthrough":
            self._passthrough(act)

    def _scroll(self, t, act):
        smode = self._c("scroll", "mode")
        if smode == "passthrough":
            self._passthrough(act)
            return
        cx, cy = self._centroid(act)
        lx, ly = self.scroll_last
        self.scroll_last = (cx, cy)
        dx, dy = cx - lx, cy - ly
        if not self._c("scroll", "horizontal"):
            dx = 0.0
        if dx == 0 and dy == 0:
            return
        self.scroll_hist.append((t, dx, dy))
        cut = t - 0.15
        while self.scroll_hist and self.scroll_hist[0][0] < cut:
            self.scroll_hist.pop(0)
        v = self._hist_speed(t, 0.05)
        g = scroll_gain(math.hypot(*v), self._c("scroll", "acceleration"),
                        self._c("scroll", "accel_ref_mm_s"), self._c("scroll", "max_gain"))
        k = g * self._c("scroll", "speed")
        if self._c("scroll", "output_hz") > 0:
            if not self.sscroll.active:
                self.sc_last = t
            self.sscroll.add(t, dx * k, dy * k)
        else:
            self._scroll_out(dx * k, dy * k)

    def _hist_speed(self, t, window):
        pts = [h for h in self.scroll_hist if h[0] >= t - window]
        if len(pts) < 2:
            if pts:
                # single sample: estimate from it and the previous sample if any
                return (0.0, 0.0)
            return (0.0, 0.0)
        span = pts[-1][0] - pts[0][0]
        if span <= 1e-4:
            return (0.0, 0.0)
        sx = sum(p[1] for p in pts[1:])
        sy = sum(p[2] for p in pts[1:])
        return (sx / span, sy / span)

    def _scroll_out(self, dx, dy):
        """dx, dy: finger-direction scroll distance in mm (already gained)."""
        natural = self._c("scroll", "natural")
        smode = self._c("scroll", "mode")
        if smode == "touchpad":
            # Virtual touchpad is configured non-natural; we invert ourselves for natural.
            sgn = -1.0 if natural else 1.0
            fx, fy = self.fake
            nx, ny = fx + sgn * dx, fy + sgn * dy
            if not (FAKE_SPREAD < nx < VTP_W - FAKE_SPREAD and 5 < ny < VTP_H - 5):
                self.out.vtp([])
                self.out.sync()
                nx, ny = VTP_CX, VTP_CY
            self.fake = (nx, ny)
            self._emit_fake()
        else:
            lock = self._c("scroll", "axis_lock")
            if lock > 0:
                if abs(dy) > lock * abs(dx):
                    dx = 0.0
                elif abs(dx) > lock * abs(dy):
                    dy = 0.0
            u = self._c("scroll", "wheel_units_per_mm")
            sgn = 1.0 if natural else -1.0
            # REL_WHEEL > 0 scrolls up. Traditional: fingers down -> scroll down (negative).
            wy = sgn * dy * u
            wx = -sgn * dx * u
            self.out.wheel(wx, wy)

    def _emit_fake(self):
        fx, fy = self.fake
        self.out.vtp([(0, fx - FAKE_SPREAD / 2, fy), (1, fx + FAKE_SPREAD / 2, fy)])

    def _end_scroll(self, t, fling: bool):
        smode = self._c("scroll", "mode")
        if smode == "passthrough":
            self._passthrough_end()
            return
        rx, ry = self.sscroll.flush()           # emit what the smoother still holds: no distance is lost
        if (rx or ry) and (self.fake is not None or smode == "wheel"):
            self._scroll_out(rx, ry)
        mc = self.cfg["momentum"]
        started = False
        if fling and mc["enabled"] and self.scroll_hist:
            last_t = self.scroll_hist[-1][0]
            if t - last_t <= mc["release_window_ms"] / 1000.0:
                vx, vy = self._hist_speed(last_t, 0.06)
                sp = math.hypot(vx, vy)
                if sp >= mc["min_speed_mm_s"]:
                    g = scroll_gain(sp, self._c("scroll", "acceleration"),
                                    self._c("scroll", "accel_ref_mm_s"), self._c("scroll", "max_gain"))
                    k = g * self._c("scroll", "speed") * mc["gain"]
                    self.momentum.stop_speed = mc["stop_speed_mm_s"]
                    self.momentum.start(vx * k, vy * k, t)
                    self.mom_last = t
                    started = self.momentum.active
        if not started and self.fake is not None:
            self.out.vtp([])
            self.fake = None
        self.scroll_hist = []

    # ------------------------------------------------------------------ passthrough (pinch / swipe)
    def _passthrough(self, act):
        gx, gy = self.geom.width / 2, self.geom.height / 2
        refl = (self.mode == "scroll" and self._c("scroll", "mode") == "passthrough"
                and self._c("scroll", "natural"))
        touches = []
        for c in act:
            ox, oy = c.x - gx, c.y - gy
            if refl:
                ox, oy = -ox, -oy
            touches.append((c.slot + 10, VTP_CX + ox, VTP_CY + oy))
        if self.fake is not None and not self.pass_on:
            self.out.vtp([])
            self.out.sync()
            self.fake = None
        self.pass_on = True
        self.out.vtp(touches)

    def _passthrough_end(self):
        if self.pass_on:
            self.out.vtp([])
            self.pass_on = False

    # ------------------------------------------------------------------ five-finger pause
    def _five_finger(self, t):
        if not self._c("gestures", "five_finger_pause"):
            return
        cs = list(self.contacts.values())
        if len(cs) >= 5:
            if self.five is None:
                self.five = {"t": t, "fired": False, "pos": {c.slot: (c.x, c.y) for c in cs}}
            f = self.five
            moved = max((math.hypot(c.x - f["pos"].get(c.slot, (c.x, c.y))[0],
                                    c.y - f["pos"].get(c.slot, (c.x, c.y))[1]) for c in cs), default=0)
            if moved > 8.0:
                self.five = {"t": t, "fired": False, "pos": {c.slot: (c.x, c.y) for c in cs}}
            elif not f["fired"] and t - f["t"] >= 2.0:
                f["fired"] = True
                self.set_paused(not self.paused)
        elif not cs:
            self.five = None

    def set_paused(self, p: bool):
        if p == self.paused:
            return
        if p:
            self.release_all(self.t)
        self.paused = p
        self.out.set_paused(p)

    # ------------------------------------------------------------------ timers
    def next_deadline(self):
        ds = [d for d in (self.tap_release_at, self.dragrelease_at, self.drag3_release_at,
                          self.fake_hold_until) if d is not None]
        if self.momentum.active:
            ds.append(self.mom_last + 1.0 / self._mom_hz())
        if self.sscroll.active:
            ds.append(self.sc_last + 1.0 / self._c("scroll", "output_hz"))
        if self.five is not None and not self.five["fired"]:
            ds.append(self.five["t"] + 2.0)
        return min(ds) if ds else None

    def tick(self, t: float):
        self.t = t
        did = False
        if self.five is not None and not self.five["fired"] and t - self.five["t"] >= 2.0 \
                and len(self.contacts) >= 5:
            self.five["fired"] = True
            self.set_paused(not self.paused)
            did = True
        if self.tap_release_at is not None and t >= self.tap_release_at and not self.tapdrag:
            self._release_tap_button()
            did = True
        if self.dragrelease_at is not None and t >= self.dragrelease_at:
            self._release_tap_button()
            did = True
        if self.drag3_release_at is not None and t >= self.drag3_release_at and self.mode != "drag3":
            self._drag3_release()
            did = True
        if self.sscroll.active and t >= self.sc_last + 0.5 / self._c("scroll", "output_hz"):
            self.sc_last = t
            dx, dy = self.sscroll.step(t)
            if (dx or dy) and (self.fake is not None or self._c("scroll", "mode") == "wheel"):
                self._scroll_out(dx, dy)
            did = True
        if self.momentum.active and t >= self.mom_last + 0.5 / self._mom_hz():
            dx, dy = self.momentum.step(t)
            self.mom_last = t
            if dx or dy:
                self._scroll_out(dx, dy)
            if not self.momentum.active and self.fake is not None and not self.session_active:
                self.out.vtp([])
                self.fake = None
            did = True
        if self.fake_hold_until is not None and t >= self.fake_hold_until:
            self.fake_hold_until = None
            if self.fake is not None and self.mode != "scroll":
                self.out.vtp([])
                self.fake = None
            did = True
        if did:
            self.out.sync()

    # ------------------------------------------------------------------ teardown
    def release_all(self, t):
        """Release every held button / virtual finger (used on pause, reload, disconnect)."""
        self.momentum.stop()
        self.sscroll.flush()
        if self.held_click is not None:
            if not self.left_suppressed:
                self.out.button(self.held_click, False)
            self.held_click = None
            self.left_suppressed = False
        self._release_tap_button()
        self.tapdrag = False
        self._drag3_release()
        if self.fake is not None or self.pass_on:
            self.out.vtp([])
        self.fake = None
        self.pass_on = False
        self.fake_hold_until = None
        self.mode = None
        self.session_active = False
        self.contacts.clear()
        self.out.sync()
