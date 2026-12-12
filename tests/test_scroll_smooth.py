"""Scroll smoothness: upsampling of ~90 Hz reports to the output rate, conservation, momentum rate."""
import statistics
import unittest

from magicpad import config as C
from magicpad.motion import ScrollSmoother
from magicpad.replay import Synth, Harness


class SmootherUnit(unittest.TestCase):
    def test_conserves_distance(self):
        s = ScrollSmoother()
        tot = 0.0
        t = 0.0
        for i in range(40):
            s.add(t, 1.0 + 0.1 * (i % 3), -0.5)
            for k in range(1, 5):
                tot += s.step(t + k * 0.011 / 4)[0]
            t += 0.011
        tot += s.step(t + 1.0)[0]
        exact = sum(1.0 + 0.1 * (i % 3) for i in range(40))
        self.assertAlmostEqual(tot, exact, places=9)
        self.assertFalse(s.active)

    def test_flush_returns_remainder(self):
        s = ScrollSmoother()
        s.add(0.0, 4.0, 2.0)
        a = s.step(0.005)
        rx, ry = s.flush()
        self.assertAlmostEqual(a[0] + rx, 4.0)
        self.assertAlmostEqual(a[1] + ry, 2.0)
        self.assertFalse(s.active)

    def test_interval_follows_report_rate(self):
        s = ScrollSmoother()
        for i in range(60):
            s.add(i * 0.0125, 1, 0)
        self.assertAlmostEqual(s.interval, 0.0125, places=3)


def scroll_run(**scroll):
    """Two-finger scroll at 90 Hz for 0.6 s; returns (times, steps) of the virtual fingers' centroid y."""
    h = Harness({"scroll": scroll, "momentum": {"enabled": False}})
    seen = []
    orig = h.out.vtp
    def rec(touches, orig=orig):
        orig(touches)
        if touches:
            seen.append((h.t, sum(t[2] for t in touches) / len(touches)))
    h.out.vtp = rec
    s = Synth().stroke({0: (60, 40), 1: (70, 40)}, (0, 50), 0.6)
    h.run(s.events)
    return h, seen


class OutputRate(unittest.TestCase):
    def test_default_is_240(self):
        self.assertEqual(C.defaults()["scroll"]["output_hz"], 240)
        self.assertEqual(C.defaults()["momentum"]["rate_hz"], 0)

    def test_upsampled_rate_and_gaps(self):
        _, raw = scroll_run(output_hz=0)
        _, up = scroll_run(output_hz=240)
        def rate(seq):
            ys = [s for s in seq if s[1] > 0]
            span = ys[-1][0] - ys[0][0]
            return (len(ys) - 1) / span
        self.assertLess(rate(raw), 120)          # one event per ~90 Hz report
        self.assertGreater(rate(up), 150)        # a fresh position about every 1/240 s (test timer grid is 240 Hz)
        gaps = [b[0] - a[0] for a, b in zip(up, up[1:])]
        self.assertLess(sorted(gaps)[int(len(gaps) * 0.95)], 0.0085)   # 95 % of gaps under ~2 timer ticks, not one per 11 ms report

    def test_same_total_distance(self):
        h0, a = scroll_run(output_hz=0)
        h1, b = scroll_run(output_hz=240)
        self.assertAlmostEqual(a[-1][1], b[-1][1], delta=0.05)

    def test_steps_are_more_even(self):
        # per 1/144 s display frame: distance covered. Upsampled output has smaller variation than raw 90 Hz.
        def frame_steps(seq):
            # what a 144 Hz display sees: the latest position at each vsync
            seq = [s for s in seq if s[1] > 0]
            t0, t1 = seq[0][0] + 0.05, seq[-1][0] - 0.05
            ys, i, k = [], 0, 0
            while t0 + k / 144 < t1:
                tv = t0 + k / 144
                while i + 1 < len(seq) and seq[i + 1][0] <= tv:
                    i += 1
                ys.append(seq[i][1])
                k += 1
            return [b - a for a, b in zip(ys, ys[1:])]
        _, raw = scroll_run(output_hz=0)
        _, up = scroll_run(output_hz=240)
        cv = lambda v: statistics.pstdev(v) / abs(statistics.mean(v))
        self.assertLess(cv(frame_steps(up)), cv(frame_steps(raw)) * 0.6)

    def test_momentum_runs_at_output_rate(self):
        h = Harness({"scroll": {"output_hz": 240}, "momentum": {"enabled": True}})
        times = []
        orig = h.out.vtp
        def rec(touches, orig=orig):
            orig(touches)
            times.append(h.t)
        h.out.vtp = rec
        s = Synth().stroke({0: (60, 20), 1: (70, 20)}, (0, 60), 0.25)
        h.run(s.events)
        late = [t for t in times if t > s.t + 0.02]
        self.assertGreater(len(late), 100)
        span = late[-1] - late[0]
        self.assertGreater((len(late) - 1) / span, 180)

    def test_wheel_mode_also_upsampled(self):
        h, _ = scroll_run(mode="wheel", output_hz=240)
        h0, _ = scroll_run(mode="wheel", output_hz=0)
        self.assertAlmostEqual(h.out.wy, h0.out.wy, delta=1.0)
        n1 = sum(1 for e in h.out.events if e[0] == "wheel")
        n0 = sum(1 for e in h0.out.events if e[0] == "wheel")
        self.assertGreater(n1, n0 * 1.8)

    def test_virtual_touchpad_resolution_is_fine(self):
        from magicpad import daemon
        self.assertGreaterEqual(daemon.VTP_RES, 400)


if __name__ == "__main__":
    unittest.main()
