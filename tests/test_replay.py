"""End-to-end replay tests: synthetic raw MT2 evdev streams -> daemon parser -> engine -> outputs."""
import math
import unittest

from magicpad.engine import VTP_CX, VTP_CY
from magicpad.linux_input import BTN_LEFT, BTN_RIGHT, BTN_MIDDLE, EV_SYN, SYN_REPORT
from magicpad.replay import Synth, Harness


def H(**sections):
    return Harness(sections)


def vtp_frames(out):
    return [e[1] for e in out.events if e[0] == "vtp"]


class PointerTests(unittest.TestCase):
    def test_one_finger_moves_pointer(self):
        s = Synth().stroke({0: (60, 60)}, (40, 0), 0.4)
        out = H().run(s.events)
        self.assertGreater(out.px, 100)
        self.assertLess(abs(out.py), 3)
        self.assertEqual(out.clicks(), 0)

    def test_acceleration_fast_moves_further(self):
        slow = H().run(Synth().stroke({0: (40, 60)}, (40, 0), 1.6).events).px
        fast = H().run(Synth().stroke({0: (40, 60)}, (40, 0), 0.15).events).px
        self.assertGreater(fast, slow * 2)

    def test_linear_curve_is_speed_independent(self):
        cfg = {"pointer": {"curve": "linear", "linear_px_per_mm": 10.0}}
        slow = H(**cfg).run(Synth().stroke({0: (40, 60)}, (40, 0), 1.6).events).px
        fast = H(**cfg).run(Synth().stroke({0: (40, 60)}, (40, 0), 0.15).events).px
        self.assertAlmostEqual(slow, 400, delta=6)
        self.assertAlmostEqual(fast, 400, delta=6)

    def test_palm_is_ignored(self):
        s = Synth().stroke({0: (60, 60)}, (40, 20), 0.4, major=1000)
        out = H().run(s.events)
        self.assertEqual((out.px, out.py), (0, 0))

    def test_resting_thumb_does_not_block_pointing(self):
        s = Synth()
        s.stroke({0: (80, 50), 1: (60, 108)}, {0: (30, 0), 1: (0, 0)}, 0.4)
        out = H().run(s.events)
        self.assertGreater(out.px, 80)
        self.assertEqual(vtp_frames(out), [])

    def test_edge_rejection(self):
        s = Synth().stroke({0: (2, 60)}, (0, 30), 0.4)   # moving along the edge
        out = H(palm={"edge_mm": 6.0}).run(s.events)
        self.assertEqual(out.py, 0)


class ClickTapTests(unittest.TestCase):
    def test_tap_one_two_three(self):
        for fingers, btn in ((1, BTN_LEFT), (2, BTN_RIGHT), (3, BTN_MIDDLE)):
            s = Synth().tap({i: (50 + 15 * i, 60) for i in range(fingers)})
            out = H().run(s.events)
            self.assertEqual(out.clicks(btn), 1, f"{fingers} finger tap")
            self.assertFalse(out.buttons.get(btn))

    def test_tap_disabled(self):
        out = H(tap={"enabled": False}).run(Synth().tap({0: (60, 60)}).events)
        self.assertEqual(out.clicks(), 0)

    def test_long_touch_is_not_tap(self):
        out = H().run(Synth().tap({0: (60, 60)}, hold=0.5).events)
        self.assertEqual(out.clicks(), 0)

    def test_physical_click_clickfinger(self):
        for fingers, btn in ((1, BTN_LEFT), (2, BTN_RIGHT)):
            s = Synth()
            pos = {i: (50 + 15 * i, 60) for i in range(fingers)}
            s.frame(pos).frame(pos, button=True).frame(pos, button=True).frame(pos, button=False).frame({})
            out = H().run(s.events)
            self.assertEqual(out.clicks(btn), 1)
            self.assertEqual(out.clicks(BTN_LEFT if btn != BTN_LEFT else BTN_RIGHT), 0)
            self.assertFalse(out.buttons[btn])

    def test_click_and_drag(self):
        s = Synth()
        s.frame({0: (40, 60)}, button=True)
        s.stroke({0: (40, 60)}, (30, 0), 0.4, button=True)
        out = H().run(s.events)
        self.assertGreater(out.px, 60)
        self.assertEqual(out.clicks(), 1)

    @staticmethod
    def press_seq(pressures, button_at=None, hold=1):
        s = Synth()
        btn = False
        for i, p in enumerate(pressures):
            if button_at is not None:
                btn = button_at[0] <= i < button_at[1]
            for _ in range(hold):
                s.frame({0: (60, 60, p)}, button=btn if button_at is not None else None)
        s.frame({}, button=False if button_at is not None else None)
        return s

    def test_pressure_click_and_force_click(self):
        seq = [40, 80, 130] + [135] * 15 + [160, 200, 220, 220, 120, 40]
        out = H(click={"source": "pressure", "force_click": "middle"}).run(self.press_seq(seq).events)
        self.assertEqual(out.clicks(BTN_LEFT), 1)
        self.assertEqual(out.clicks(BTN_MIDDLE), 1)
        self.assertFalse(out.buttons[BTN_LEFT])
        # left released before the middle click (force_release_left), and only once
        evs = [e for e in out.events if e[0] == "button"]
        self.assertEqual(evs[1], ("button", BTN_LEFT, False))
        self.assertEqual(sum(1 for e in evs if e == ("button", BTN_LEFT, False)), 1)

    def test_force_click_physical_button_relative(self):
        seq = [60, 90, 120] + [125] * 15 + [150, 175, 180, 180, 90, 40]
        out = H().run(self.press_seq(seq, button_at=(2, 22)).events)   # default: force_click = middle
        self.assertEqual(out.clicks(BTN_MIDDLE), 1)
        self.assertFalse(any(out.buttons.values()))

    def test_steady_click_is_not_force(self):
        seq = [60, 90, 120] + [128] * 30 + [60]
        out = H().run(self.press_seq(seq, button_at=(2, 33)).events)
        self.assertEqual(out.clicks(BTN_MIDDLE), 0)
        self.assertEqual(out.clicks(BTN_LEFT), 1)

    def test_force_click_absolute_and_key_combo(self):
        seq = [60, 90, 120] + [125] * 10 + [190, 205, 205, 90]
        out = H(click={"force_mode": "absolute", "force_pressure": 200, "force_click": "key:meta+w"}).run(
            self.press_seq(seq, button_at=(2, 16)).events)
        self.assertIn(("keys", (125, 17)), out.events)
        out2 = H(click={"force_mode": "absolute", "force_pressure": 230}).run(self.press_seq(seq, button_at=(2, 16)).events)
        self.assertEqual(out2.clicks(BTN_MIDDLE), 0)

    def test_secondary_corner(self):
        s = Synth()
        pos = {0: (150, 108)}
        s.frame(pos).frame(pos, button=True).frame(pos, button=False).frame({})
        out = H(click={"secondary_corner": "bottom-right"}).run(s.events)
        self.assertEqual(out.clicks(BTN_RIGHT), 1)

    def test_tap_drag(self):
        s = Synth().tap({0: (60, 60)})
        s.idle(0.05)
        s.stroke({0: (60, 60)}, (30, 0), 0.4)
        out = H(tap={"drag": True}).run(s.events)
        presses = [e for e in out.events if e[0] == "button"]
        self.assertEqual(presses[0], ("button", BTN_LEFT, True))
        self.assertGreater(out.px, 50)
        # held during the drag motion, released after
        first_move = next(i for i, e in enumerate(out.events) if e[0] == "pointer")
        release = next(i for i, e in enumerate(out.events) if e[0] == "button" and not e[2])
        self.assertGreater(release, first_move)


class ScrollTests(unittest.TestCase):
    def test_touchpad_mode_scroll_natural_with_momentum(self):
        s = Synth().stroke({0: (60, 40), 1: (80, 40)}, (0, 30), 0.12)   # fast flick down
        out = H().run(s.events)
        fr = vtp_frames(out)
        self.assertTrue(fr)
        ys = [f[0][2] for f in fr if f]
        self.assertLess(min(ys), VTP_CY - 30)          # natural: fake fingers move up, beyond the 30 mm stroke
        self.assertEqual(fr[-1], ())                     # released at the end
        self.assertGreater(len(fr), 40)                  # momentum frames after lift
        self.assertEqual(out.clicks(), 0)
        self.assertEqual((out.px, out.py), (0, 0))

    def test_traditional_direction(self):
        s = Synth().stroke({0: (60, 40), 1: (80, 40)}, (0, 30), 0.5)
        out = H(scroll={"natural": False}, momentum={"enabled": False}).run(s.events)
        ys = [f[0][2] for f in vtp_frames(out) if f]
        self.assertGreater(max(ys), VTP_CY + 20)

    def test_slow_scroll_and_pause_gives_no_momentum(self):
        s = Synth().stroke({0: (60, 40), 1: (80, 40)}, (0, 20), 1.0, lift=False)
        for _ in range(12):
            s.frame({0: (60, 60), 1: (80, 60)})
        s.frame({})
        out = H().run(s.events)
        fr = vtp_frames(out)
        lift_idx = len(fr) - 1
        self.assertEqual(fr[-1], ())
        moving = [f for f in fr if f]
        self.assertAlmostEqual(moving[-1][0][2], VTP_CY - 20 * 1.0 * 1.0, delta=8)

    def test_touch_stops_momentum_without_click(self):
        s = Synth().stroke({0: (60, 40), 1: (80, 40)}, (0, 30), 0.12)
        s.idle(0.15)
        s.tap({0: (60, 60)})
        h = H()
        out = h.run(s.events)
        self.assertEqual(out.clicks(), 0)
        full = H().run(Synth().stroke({0: (60, 40), 1: (80, 40)}, (0, 30), 0.12).events)
        self.assertLess(len(vtp_frames(out)), len(vtp_frames(full)))

    def test_wheel_mode(self):
        s = Synth().stroke({0: (60, 40), 1: (80, 40)}, (0, 30), 0.5)
        out = H(scroll={"mode": "wheel"}, momentum={"enabled": False}).run(s.events)
        self.assertGreater(out.wy, 200)        # natural: fingers down -> wheel up (+)
        self.assertEqual(out.wx, 0)            # axis lock
        self.assertEqual(vtp_frames(out), [])

    def test_wheel_mode_momentum(self):
        s = Synth().stroke({0: (60, 40), 1: (80, 40)}, (0, 30), 0.12)
        a = H(scroll={"mode": "wheel"}, momentum={"enabled": False}).run(s.events).wy
        b = H(scroll={"mode": "wheel"}).run(s.events).wy
        self.assertGreater(b, a * 1.5)

    def test_lift_one_finger_after_scroll_locks_pointer(self):
        s = Synth().stroke({0: (60, 40), 1: (80, 40)}, (0, 20), 0.4, lift=False)
        s.stroke({0: (60, 60)}, (30, 0), 0.3)
        out = H().run(s.events)
        self.assertEqual(out.px, 0)


class GestureTests(unittest.TestCase):
    def test_pinch_passthrough(self):
        s = Synth().stroke({0: (70, 60), 1: (90, 60)}, {0: (-15, 0), 1: (15, 0)}, 0.4)
        out = H().run(s.events)
        fr = [f for f in vtp_frames(out) if f]
        self.assertTrue(fr)
        spread = [abs(f[1][1] - f[0][1]) for f in fr if len(f) == 2]
        self.assertGreater(spread[-1], spread[0] + 20)
        self.assertEqual(vtp_frames(out)[-1], ())

    def test_three_finger_swipe_passthrough(self):
        s = Synth().stroke({0: (50, 60), 1: (70, 60), 2: (90, 60)}, (40, 0), 0.3)
        out = H().run(s.events)
        three = [f for f in vtp_frames(out) if len(f) == 3]
        self.assertGreater(len(three), 10)
        self.assertGreater(three[-1][0][1] - three[0][0][1], 30)
        self.assertEqual((out.px, out.clicks()), (0, 0))

    def test_three_finger_drag(self):
        s = Synth().stroke({0: (50, 60), 1: (70, 60), 2: (90, 60)}, (30, 0), 0.4)
        h = H(three_finger_drag={"enabled": True, "release_delay_ms": 200})
        out = h.run(s.events)
        self.assertEqual(out.clicks(BTN_LEFT), 1)
        self.assertGreater(out.px, 50)
        self.assertFalse(out.buttons[BTN_LEFT])
        self.assertEqual([f for f in vtp_frames(out) if f], [])
        # four fingers still swipe
        s4 = Synth().stroke({i: (40 + 15 * i, 60) for i in range(4)}, (40, 0), 0.3)
        out4 = H(three_finger_drag={"enabled": True}).run(s4.events)
        self.assertTrue([f for f in vtp_frames(out4) if len(f) == 4])
        self.assertEqual(out4.clicks(), 0)

    def test_five_finger_pause_toggle(self):
        s = Synth()
        pos = {i: (30 + 22 * i, 60) for i in range(5)}
        for _ in range(int(2.3 * 90)):
            s.frame(pos)
        s.frame({})
        s.stroke({0: (60, 60)}, (40, 0), 0.4)
        out = H().run(s.events)
        self.assertIn(("paused", True), out.events)
        self.assertEqual(out.px, 0)     # paused: magicpad emits nothing


class RobustnessTests(unittest.TestCase):
    def test_random_streams_never_leave_buttons_or_fingers_stuck(self):
        import random
        rnd = random.Random(7)
        for trial in range(60):
            s = Synth()
            for _ in range(rnd.randint(1, 6)):
                n = rnd.randint(1, 5)
                starts = {i: (rnd.uniform(10, 150), rnd.uniform(10, 100)) for i in range(n)}
                s.stroke(starts, (rnd.uniform(-30, 30), rnd.uniform(-30, 30)), rnd.uniform(0.03, 0.6),
                         button=rnd.random() < 0.2, pressure=rnd.randint(20, 240), major=rnd.choice([300, 600, 950]))
                s.idle(rnd.uniform(0, 0.4))
            cfg = {"three_finger_drag": {"enabled": rnd.random() < 0.5},
                   "scroll": {"mode": rnd.choice(["touchpad", "wheel", "passthrough"])},
                   "tap": {"drag": rnd.random() < 0.5, "drag_lock": rnd.random() < 0.5},
                   "click": {"source": rnd.choice(["button", "pressure", "both"]), "force_click": "middle"},
                   "gestures": {"five_finger_pause": False}}
            out = Harness(cfg).run(s.events, settle=12)
            stuck = [b for b, v in out.buttons.items() if v]
            self.assertEqual(stuck, [], f"trial {trial} stuck buttons {stuck}")
            fr = vtp_frames(out)
            if fr:
                self.assertEqual(fr[-1], (), f"trial {trial} virtual fingers left down")


if __name__ == "__main__":
    unittest.main()
