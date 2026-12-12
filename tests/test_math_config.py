import math
import os
import tempfile
import unittest

from magicpad import config as C
from magicpad.motion import AppleParametricCurve, PointerCurve, Momentum, scroll_gain, SpeedEstimator, \
    libinput_like_px_per_mm, APPLE_TRACKPAD_CURVES


class AppleCurveTests(unittest.TestCase):
    def test_table_endpoints_match(self):
        for idx, g0, g1, g2, g3, t0, t1 in APPLE_TRACKPAD_CURVES[1:]:
            c = AppleParametricCurve(idx)
            self.assertAlmostEqual(c.g[0], g0, 5)
            self.assertAlmostEqual(c.g[1], g1, 5)
            self.assertAlmostEqual(c.t[0], t0, 5)

    def test_interpolation_between_entries(self):
        a, b, m = AppleParametricCurve(1.0), AppleParametricCurve(1.5), AppleParametricCurve(1.25)
        for i in range(4):
            self.assertAlmostEqual(m.g[i], (a.g[i] + b.g[i]) / 2, 6)

    def test_continuous_and_monotonic(self):
        for idx in (0.0, 0.3, 1.0, 1.5, 2.2, 3.0):
            c = AppleParametricCurve(idx)
            prev = 0.0
            for i in range(1, 4000):
                s = i * 0.01
                y = c.speed(s)
                self.assertGreaterEqual(y, prev - 1e-9, f"idx {idx} not monotonic at {s}")
                self.assertLessEqual(y - prev, 0.01 * c.dq(min(s, c.t[0] or s)) * 1.01 + 1e-9, f"idx {idx} jumps at {s}")
                prev = y
            for t in c.t:
                if t > 0:
                    self.assertAlmostEqual(c.speed(t - 1e-6), c.speed(t + 1e-6), 3)

    def test_gain_grows_with_speed_and_index(self):
        c = AppleParametricCurve(1.0)
        self.assertLess(c.gain(0.2), c.gain(2.0))
        self.assertLess(AppleParametricCurve(0.5).gain(3.0), AppleParametricCurve(2.5).gain(3.0))
        self.assertAlmostEqual(c.gain(0.0), c.g[0])

    def test_sqrt_tail_is_sublinear(self):
        c = AppleParametricCurve(1.0)
        self.assertGreater(c.gain(15.0), c.gain(40.0) * 0.5)
        self.assertLess(c.speed(40) - c.speed(30), c.speed(15) - c.speed(5))


class PointerCurveTests(unittest.TestCase):
    def base(self, **kw):
        d = C.defaults()["pointer"]
        d.update(kw)
        return d

    def test_linear_is_constant(self):
        pc = PointerCurve(self.base(curve="linear", linear_px_per_mm=8.0, speed=1.5))
        for v in (1, 50, 500):
            self.assertAlmostEqual(pc.px_per_mm(v), 12.0)

    def test_custom_interpolates(self):
        pc = PointerCurve(self.base(curve="custom", custom_points=[[0, 0], [10, 50], [100, 1400]]))
        self.assertAlmostEqual(pc.px_per_mm(10), 5.0)
        self.assertAlmostEqual(pc.px_per_mm(55), (50 + 1350 * 0.5) / 55)
        self.assertAlmostEqual(pc.px_per_mm(0), 5.0)
        self.assertGreater(pc.px_per_mm(200), pc.px_per_mm(100))  # extrapolates

    def test_speed_multiplier(self):
        a = PointerCurve(self.base(speed=1.0)).px_per_mm(40)
        b = PointerCurve(self.base(speed=2.0)).px_per_mm(40)
        self.assertAlmostEqual(b, 2 * a)

    def test_libinput_like_monotonic(self):
        for acc in (-1, 0, 1):
            vals = [libinput_like_px_per_mm(v, acc) for v in range(0, 600, 5)]
            self.assertEqual(vals, sorted(vals))


class MomentumTests(unittest.TestCase):
    def glide(self, rate, v0=300.0):
        m = Momentum(0.998, 0.5, 100000)
        m.start(0.0, v0, 0.0)
        t = d = 0.0
        while m.active:
            t += 1 / rate
            d += m.step(t)[1]
        return d, t

    def test_rate_independent(self):
        d120, _ = self.glide(120)
        d60, _ = self.glide(60)
        self.assertAlmostEqual(d120, d60, delta=0.5)

    def test_total_distance_closed_form(self):
        d, _ = self.glide(240)
        m = Momentum(0.998, 0.5, 100000)
        m.start(0, 300.0, 0.0)
        self.assertAlmostEqual(d, m.total_distance(), delta=1.0)   # ~ v0*tau = 300*0.4995

    def test_decay_rate(self):
        m = Momentum(0.998)
        m.start(0, 100.0, 0.0)
        self.assertAlmostEqual(m.velocity(0.5)[1], 100 * 0.998 ** 500, 6)

    def test_stops_and_respects_limit(self):
        m = Momentum(0.998, 5.0, 300)
        m.start(0, 1000.0, 0.0)
        t = 0
        while m.active:
            t += 0.01
            m.step(t)
        self.assertLessEqual(t, 0.31)

    def test_tiny_velocity_never_starts(self):
        m = Momentum(0.998, 5.0)
        m.start(1.0, 1.0, 0.0)
        self.assertFalse(m.active)


class MiscMathTests(unittest.TestCase):
    def test_scroll_gain(self):
        self.assertEqual(scroll_gain(100, 0, 120, 4), 1.0)
        self.assertAlmostEqual(scroll_gain(120, 0.6, 120, 4), 1.6)
        self.assertEqual(scroll_gain(10000, 0.6, 120, 4), 4)

    def test_speed_estimator(self):
        s = SpeedEstimator(0.03)
        v = 0
        for i in range(20):
            v = s.add(i * 0.01, 1.0)   # 1 mm per 10 ms
        self.assertAlmostEqual(v, 100.0, delta=1)


class ConfigTests(unittest.TestCase):
    def test_default_text_roundtrip(self):
        cfg = C.parse(C.default_text())
        self.assertEqual(cfg.values, C.defaults())
        self.assertEqual(cfg.warnings, [])

    def test_set_preserves_comments_and_clamps(self):
        txt = C.default_text()
        t2 = C.set_in_text(txt, "pointer", "speed", 99)
        self.assertIn("# Overall pointer speed", t2)
        self.assertEqual(C.parse(t2)["pointer"]["speed"], 5.0)
        t3 = C.set_in_text(t2, "scroll", "natural", "false")
        self.assertFalse(C.parse(t3)["scroll"]["natural"])
        self.assertEqual(len(t3.splitlines()), len(txt.splitlines()))

    def test_add_missing_key_and_section(self):
        t = C.set_in_text("[pointer]\nspeed = 1.0\n", "tap", "enabled", False)
        t = C.set_in_text(t, "pointer", "curve", "linear")
        cfg = C.parse(t)
        self.assertFalse(cfg["tap"]["enabled"])
        self.assertEqual(cfg["pointer"]["curve"], "linear")

    def test_bad_values_warn(self):
        cfg = C.parse('[pointer]\ncurve = "warp"\nbogus = 1\n')
        self.assertEqual(cfg["pointer"]["curve"], "macos")
        self.assertEqual(len(cfg.warnings), 2)

    def test_presets_apply(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.toml")
            C.ensure(p)
            C.set_value("device.grab", False, p)
            C.apply_preset("macos-3fd", p)
            cfg = C.load(p)
            self.assertTrue(cfg["three_finger_drag"]["enabled"])
            self.assertFalse(cfg["device"]["grab"])   # device section kept
            for name in C.PRESETS:
                C.apply_preset(name, p)
                self.assertEqual(C.load(p).warnings, [])

    def test_every_option_has_valid_default(self):
        for o in C.S:
            self.assertEqual(C.coerce(o, o.default), o.default, o.key)


if __name__ == "__main__":
    unittest.main()
