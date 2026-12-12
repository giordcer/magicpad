"""Pointer acceleration curves, scroll gain, and momentum physics (pure math, unit-tested)."""
from __future__ import annotations

import bisect
import math
from collections import deque

MM_PER_INCH = 25.4

# Apple's trackpad parametric acceleration table (HIDAccelCurves), 16.16 fixed point
# converted to floats. Same values Apple ships for trackpads (mirrored in VoodooI2CHID's
# Info.plist). Index = the "Tracking speed" setting (0.0 .. 3.0).
APPLE_TRACKPAD_CURVES = [
    # index,  linear,   parabolic, cubic,   quartic, tangent_linear, tangent_parabolic_root
    (0.0,     1.0,      0.0,       0.0,     0.0,     8.0,            0.0),
    (0.125,   0.919998, 0.399994,  0.080002, 0.0,    8.199997,       19.0),
    (0.5,     0.929993, 0.550003,  0.100006, 0.0,    8.299988,       18.0),
    (0.6875,  0.940002, 0.710007,  0.119995, 0.0,    8.399994,       17.0),
    (0.875,   0.949997, 0.880005,  0.149994, 0.0,    8.5,            16.0),
    (1.0,     0.959999, 1.059998,  0.179993, 0.0,    8.600006,       15.0),
    (1.5,     0.970001, 1.25,      0.220001, 0.0,    8.699997,       14.0),
    (2.0,     0.979996, 1.450012,  0.270004, 0.0,    8.800003,       13.0),
    (2.5,     0.990005, 1.660004,  0.330002, 0.0,    8.899994,       12.0),
    (3.0,     1.0,      1.880005,  0.399994, 0.0,    9.0,            12.0),
]


class AppleParametricCurve:
    """macOS-style parametric pointer acceleration (Apple IOHIDFamily, APSL-2.0, publishes this curve).

    Written independently in Python from the published curve definition; it is not a
    translation of Apple's C++ source. Behaviour was checked numerically against the
    earlier implementation.

    Input is device speed in inches/second; output is accelerated speed in 96-dpi
    inches/second. The curve has up to three pieces:
      1. a quartic  out(v) = v * (c0 + c1 v + c2 v^2 + c3 v^3)  at low speeds,
      2. optionally a straight line that continues with the slope at the end of piece 1,
      3. a square-root tail  out(v) = sqrt(a v + b)  so very fast flicks grow slowly.
    Pieces join with matching value (and, where defined, matching slope).
    """

    def __init__(self, index: float):
        index = min(3.0, max(0.0, float(index)))
        rows = APPLE_TRACKPAD_CURVES
        # bracket the requested tracking-speed index and blend the two rows linearly
        upper = next((k for k in range(1, len(rows)) if index <= rows[k][0]), len(rows) - 1)
        lo, hi = rows[upper - 1], rows[upper]
        span = hi[0] - lo[0]
        w = 0.0 if span == 0 else (index - lo[0]) / span
        blended = [max(0.0, lo[j] + w * (hi[j] - lo[j])) for j in range(1, 7)]
        self.g = blended[:4]          # quartic coefficients c0..c3
        self.t = blended[4:]          # [end of quartic piece, end of linear piece]
        end_quartic, end_linear = self.t

        # When the second knot lies strictly between 0 and the first, the linear piece is
        # skipped and the square-root tail starts directly from the quartic at that knot.
        self._sqrt_from_quartic = 0.0 < end_linear < end_quartic
        if self._sqrt_from_quartic:
            knot = end_linear
            knot_out, knot_slope = self.q(knot), self.dq(knot)
            self._line = None
        else:
            knot_out = self.q(end_quartic)
            knot_slope = self.dq(end_quartic)
            intercept = knot_out - knot_slope * end_quartic
            self._line = (knot_slope, intercept)
            knot = end_linear
            knot_out = knot_slope * knot + intercept
        # sqrt tail: value and slope at the knot fix a and b
        a = 2.0 * knot_slope * knot_out
        b = knot_out * knot_out - a * knot
        self._tail = (a, b)

    def q(self, v):
        c0, c1, c2, c3 = self.g
        return v * (c0 + v * (c1 + v * (c2 + v * c3)))

    def dq(self, v):
        c0, c1, c2, c3 = self.g
        return c0 + v * (2 * c1 + v * (3 * c2 + v * 4 * c3))

    def speed(self, v: float) -> float:
        if v <= 0:
            return 0.0
        end_quartic, end_linear = self.t
        if self._sqrt_from_quartic:
            if end_linear != 0 and v <= end_linear:
                return self.q(v)
        else:
            if end_quartic != 0 and v <= end_quartic:
                return self.q(v)
            if end_linear == 0 or v <= end_linear:
                # tracking speed 0 has no second knot: the straight line continues forever
                slope, intercept = self._line
                return slope * v + intercept
        a, b = self._tail
        return math.sqrt(max(0.0, a * v + b))

    def gain(self, v: float) -> float:
        """Output/input speed ratio at input speed v (in/s)."""
        if v <= 1e-6:
            return self.g[0] if self.g[0] > 0 else 1.0
        return self.speed(v) / v


class PointerCurve:
    """Maps finger speed (mm/s) to cursor pixels per mm of finger travel."""

    def __init__(self, pc: dict):
        self.kind = pc["curve"]
        self.speed = float(pc["speed"])
        self.ppi = float(pc["px_per_inch"])
        self.in_scale = float(pc.get("macos_input_scale", 0.35))
        self.apple = AppleParametricCurve(float(pc["macos_tracking_speed"]))
        self.linear = float(pc["linear_px_per_mm"])
        self.li_accel = float(pc["libinput_accel"])
        pts = sorted((float(a), float(b)) for a, b in pc["custom_points"]) or [(0.0, 0.0), (1.0, 8.0)]
        if pts[0][0] > 0:
            pts.insert(0, (0.0, 0.0))
        self.pts = pts
        self.xs = [p[0] for p in pts]

    def px_per_mm(self, v_mm_s: float) -> float:
        k = self.kind
        if k == "macos":
            g = self.apple.gain(v_mm_s / MM_PER_INCH * self.in_scale)
            return g * self.ppi / MM_PER_INCH * self.speed
        if k == "linear":
            return self.linear * self.speed
        if k == "libinput":
            return libinput_like_px_per_mm(v_mm_s, self.li_accel) * self.speed
        # custom: px/s = interp(mm/s); gain = px/s / mm/s
        return self._custom_gain(v_mm_s) * self.speed

    def _custom_gain(self, v):
        pts = self.pts
        if v <= 1e-6:
            (x0, y0), (x1, y1) = pts[0], pts[1] if len(pts) > 1 else (pts[0][0] + 1, pts[0][1] + 8)
            return (y1 - y0) / (x1 - x0) if x1 != x0 else 1.0
        i = bisect.bisect_right(self.xs, v)
        if i >= len(pts):
            (x0, y0), (x1, y1) = pts[-2], pts[-1]
        else:
            (x0, y0), (x1, y1) = pts[i - 1], pts[i]
        out = y0 + (y1 - y0) * (v - x0) / (x1 - x0) if x1 != x0 else y1
        return max(0.0, out) / v


def libinput_like_px_per_mm(v_mm_s: float, accel: float) -> float:
    """Approximation of libinput's touchpad adaptive profile (filter-touchpad.c), for comparison.

    Baseline ~11.7 px/mm (1000 dpi-normalised * TP_MAGIC_SLOWDOWN 0.2968), flat-ish at low speed,
    linear incline above a threshold, capped. Not bit-exact; it exists so you can A/B the feel.
    """
    base = 1000.0 / MM_PER_INCH * 0.2968
    s = (accel + 1.0)  # 0..2
    thr = 30.0 * (1.2 - 0.4 * s)            # mm/s where acceleration starts
    incline = 0.011 * (0.5 + s)
    max_f = 1.6 + 1.2 * s
    low = min(0.95, 0.5 + 0.2 * s)           # gain at very low speed (<1)
    if v_mm_s <= thr:
        f = low + (1.0 - low) * (v_mm_s / thr)
    else:
        f = min(max_f, 1.0 + incline * (v_mm_s - thr))
    return base * f


class SpeedEstimator:
    """Finger speed over a short sliding window (robust to Bluetooth report bunching)."""

    def __init__(self, window_s: float = 0.024):
        self.window = window_s
        self.hist: deque = deque()

    def reset(self):
        self.hist.clear()

    def add(self, t: float, dist_mm: float) -> float:
        h = self.hist
        h.append((t, dist_mm))
        while len(h) > 2 and t - h[1][0] > self.window:
            h.popleft()
        if len(h) < 2:
            return 0.0
        span = t - h[0][0]
        if span <= 1e-4:
            return 0.0
        return sum(d for _, d in list(h)[1:]) / span


def scroll_gain(v_mm_s: float, acceleration: float, ref: float, max_gain: float) -> float:
    if acceleration <= 0:
        return 1.0
    return min(max_gain, 1.0 + acceleration * (abs(v_mm_s) / ref))


class Momentum:
    """Exponential-decay inertial scrolling. v(t) = v0 * friction^(ms elapsed).

    Displacement between steps is integrated in closed form, so output is independent
    of tick rate: x(T) = v0 * (f^T - 1) / ln(f)   (T in ms, v in units/ms).
    """

    def __init__(self, friction=0.998, stop_speed=5.0, max_ms=4000):
        self.friction = friction
        self.stop_speed = stop_speed
        self.max_ms = max_ms
        self.active = False
        self.vx = self.vy = 0.0
        self.t0 = self.tlast = 0.0

    def start(self, vx: float, vy: float, t: float):
        """vx, vy in units/second."""
        self.vx, self.vy = vx, vy
        self.t0 = self.tlast = t
        self.active = math.hypot(vx, vy) > self.stop_speed

    def velocity(self, t: float):
        ms = (t - self.t0) * 1000.0
        k = self.friction ** ms
        return self.vx * k, self.vy * k

    def _disp(self, ms):
        lf = math.log(self.friction)
        return (self.friction ** ms - 1.0) / lf / 1000.0  # per (unit/s) of v0

    def step(self, t: float):
        """Return (dx, dy) traveled since last step; deactivates when slow or timed out."""
        if not self.active:
            return 0.0, 0.0
        ms_end = min((t - self.t0) * 1000.0, float(self.max_ms))
        ms_beg = (self.tlast - self.t0) * 1000.0
        self.tlast = t
        f = self._disp(ms_end) - self._disp(ms_beg)
        dx, dy = self.vx * f, self.vy * f
        vx, vy = self.velocity(t)
        if math.hypot(vx, vy) < self.stop_speed or ms_end >= self.max_ms:
            self.active = False
        return dx, dy

    def total_distance(self):
        """Distance the glide covers if never interrupted (ignoring the stop threshold)."""
        return math.hypot(self.vx, self.vy) * -1.0 / math.log(self.friction) / 1000.0

    def stop(self):
        self.active = False


class ScrollSmoother:
    """Upsamples ~90 Hz finger-scroll reports to the output rate.

    Each report's distance is spread evenly over the time until the next report is expected
    (an EMA of the real report interval), and sampled at the output rate. Nothing is lost or
    invented: after the last report's segment ends, the emitted total equals the finger total.
    Cost: about one report interval (~11 ms) of extra latency.
    """

    def __init__(self):
        self.interval = 0.011
        self.prev = None
        self.segs: list[list[float]] = []     # [t0, t1, dx, dy, done_fraction]

    @property
    def active(self) -> bool:
        return bool(self.segs)

    def add(self, t: float, dx: float, dy: float):
        if self.prev is not None:
            dt = t - self.prev
            if 0.002 <= dt <= 0.06:
                self.interval += 0.2 * (min(0.025, max(0.004, dt)) - self.interval)
        self.prev = t
        self.segs.append([t, t + self.interval, dx, dy, 0.0])

    def step(self, now: float):
        ox = oy = 0.0
        keep = []
        for s in self.segs:
            frac = 1.0 if now >= s[1] else max(0.0, (now - s[0]) / (s[1] - s[0]))
            d = frac - s[4]
            s[4] = frac
            ox += s[2] * d
            oy += s[3] * d
            if frac < 1.0:
                keep.append(s)
        self.segs = keep
        return ox, oy

    def flush(self):
        """Everything not yet emitted (used when the scroll ends so no distance is lost)."""
        ox = sum(s[2] * (1 - s[4]) for s in self.segs)
        oy = sum(s[3] * (1 - s[4]) for s in self.segs)
        self.segs = []
        self.prev = None
        return ox, oy
