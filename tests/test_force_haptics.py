"""Force-click haptics: pulse bytes, caps, host-click mode and every restore path (no hardware)."""
import os
import tempfile
import unittest

from magicpad import config as C, haptics as Hp
from magicpad.daemon import Daemon
from magicpad.engine import Geometry, RecordingOutput
from magicpad.linux_input import BTN_LEFT, BTN_MIDDLE
from magicpad.replay import Synth, Harness

FORCE = [0x01, 0x3F, 0x96, 0x02, 0x26, 0x24, 0x30, 0x06, 0x01, 0x26, 0x18, 0x64, 0x18]


class FakeActuator(Hp.Actuator):
    def __init__(self, kind="bt", marker=None):
        super().__init__("/dev/null-test", kind, marker or os.path.join(tempfile.mkdtemp(), "hostclick-active"))
        self.writes, self.features = [], []

    def _write(self, buf):
        self.writes.append(bytes(buf))

    def _feature(self, buf):
        self.features.append(bytes(buf))


class PulseBytes(unittest.TestCase):
    def test_presets_match_published_values(self):
        self.assertEqual(Hp.pulse_report(Hp.pulse_body("force"), "bt").hex(" "),
                         "f2 53 01 3f 96 02 26 24 30 06 01 26 18 64 18")
        self.assertEqual(Hp.pulse_report(Hp.pulse_body("tick"), "bt").hex(" "),
                         "f2 53 01 12 50 02 07 24 30 06 01 07 18 38 0a")
        self.assertEqual(Hp.pulse_report(Hp.pulse_body("click"), "bt").hex(" "),
                         "f2 53 01 17 78 02 06 24 30 06 01 06 18 48 12")
        self.assertEqual(Hp.pulse_report(Hp.pulse_body("release"), "bt").hex(" "),
                         "f2 53 01 14 78 02 00 24 30 06 01 00 18 48 12")

    def test_framing(self):
        b = Hp.pulse_body("click")
        self.assertEqual(len(Hp.pulse_report(b, "bt")), 15)
        usb = Hp.pulse_report(b, "usb")
        self.assertEqual(len(usb), 14)
        self.assertEqual(usb[0], 0x53)
        self.assertEqual(Hp.hostclick_report(True, "bt"), bytes([0xF2, 0x21, 0x01]))
        self.assertEqual(Hp.hostclick_report(False, "bt"), bytes([0xF2, 0x21, 0x00]))
        self.assertEqual(Hp.hostclick_report(False, "usb"), bytes([0x21, 0x00]))

    def test_every_preset_is_within_the_force_ceiling(self):
        for name in Hp.PULSE_NAMES:
            self.assertTrue(all(v <= c for v, c in zip(Hp.pulse_body(name), FORCE)), name)

    def test_custom_is_capped_and_fixed_bytes_kept(self):
        self.assertEqual(Hp.pulse_body("custom", [255, 255, 255], "force"), FORCE)
        b = Hp.pulse_body("custom", [0x30, 0x1E, 0x1E], "click")
        self.assertEqual((b[1], b[4], b[9]), (0x30, 0x1E, 0x1E))
        self.assertEqual(Hp.cap_body([0xFF] * 13), FORCE)
        junk = Hp.cap_body([0x00] * 13)
        for i, v in Hp.FIXED_POS.items():
            self.assertEqual(junk[i], v)
        # pulse_report caps too, even for a hand-built body
        self.assertEqual(Hp.pulse_report([0xFF] * 13, "usb")[1:], bytes(FORCE))

    def test_bad_input(self):
        with self.assertRaises(ValueError):
            Hp.pulse_body("custom", [1, 2])
        with self.assertRaises(ValueError):
            Hp.pulse_body("thunder")
        with self.assertRaises(ValueError):
            Hp.cap_body([1] * 12)


class ActuatorAndRestore(unittest.TestCase):
    def test_rate_limit(self):
        a = FakeActuator()
        self.assertTrue(a.pulse(Hp.pulse_body("tick"), now=10.0))
        self.assertFalse(a.pulse(Hp.pulse_body("tick"), now=10.01))
        self.assertTrue(a.pulse(Hp.pulse_body("tick"), now=10.05))
        self.assertEqual(len(a.writes), 2)

    def test_hostclick_marker_and_close_restores(self):
        a = FakeActuator()
        a.set_hostclick(True)
        self.assertTrue(os.path.exists(a.marker))
        self.assertEqual(a.features[-1], bytes([0xF2, 0x21, 0x01]))
        a.close("test")
        self.assertEqual(a.features[-1], bytes([0xF2, 0x21, 0x00]))
        self.assertFalse(a.hostclick)
        self.assertFalse(os.path.exists(a.marker))

    def test_restore_is_noop_when_never_enabled(self):
        a = FakeActuator()
        a.close()
        self.assertEqual(a.features, [])

    def test_restore_after_stale_marker(self):
        a = FakeActuator()
        Hp._touch(a.marker)                      # left over from a killed daemon
        a.restore("startup")
        self.assertEqual(a.features, [bytes([0xF2, 0x21, 0x00])])

    def test_watchdog_trips_only_with_hostclick(self):
        a = FakeActuator()
        wd = Hp.Watchdog(lambda: a, timeout=1.0)
        wd.beat = 100.0
        self.assertFalse(wd.check(now=105.0))   # host-click off: nothing to do
        a.set_hostclick(True)
        wd.beat = 100.0
        self.assertFalse(wd.check(now=100.5))
        self.assertTrue(wd.check(now=101.5))
        self.assertFalse(a.hostclick)
        self.assertEqual(a.features[-1], bytes([0xF2, 0x21, 0x00]))

    def test_restore_all_needs_marker_unless_forced(self):
        m = os.path.join(tempfile.mkdtemp(), "hostclick-active")
        self.assertEqual(Hp.restore_all(marker=m, nodes=[("/nonexistent", "bt")]), [])
        Hp._touch(m)
        res = Hp.restore_all(marker=m, nodes=[])
        self.assertEqual(res, [])
        self.assertFalse(os.path.exists(m))
        res = Hp.restore_all(marker=m, force=True, nodes=[("/nonexistent/hidraw", "bt")])
        self.assertIn("FAILED", res[0])


def press_seq(pressures, button_at=None):
    s = Synth()
    for i, p in enumerate(pressures):
        btn = None if button_at is None else (button_at[0] <= i < button_at[1])
        s.frame({0: (60, 60, p)}, button=btn)
    s.frame({}, button=False if button_at is not None else None)
    return s


FORCE_SEQ = [60, 90, 120] + [125] * 15 + [150, 175, 180, 180, 90, 40]


class EngineHaptics(unittest.TestCase):
    def run_h(self, click, seq=FORCE_SEQ, button_at=(2, 22), host=False):
        h = Harness({"click": click})
        h.engine.hostclick = host
        return h.run(press_seq(seq, button_at).events)

    def test_pulse_mode_fires_one_force_pulse(self):
        out = self.run_h({"force_haptic": "pulse"})
        self.assertEqual(out.haptics(), ["force"])
        self.assertEqual(out.clicks(BTN_MIDDLE), 1)

    def test_release_pulse_optional(self):
        out = self.run_h({"force_haptic": "pulse", "force_release_pulse": True})
        self.assertEqual(out.haptics(), ["force", "force_release"])

    def test_off(self):
        self.assertEqual(self.run_h({"force_haptic": "off"}).haptics(), [])

    def test_haptic_only_force_click(self):
        out = self.run_h({"force_haptic": "pulse", "force_click": "none"})
        self.assertEqual(out.haptics(), ["force"])
        self.assertEqual(out.clicks(BTN_MIDDLE), 0)

    def test_steady_click_no_pulse(self):
        seq = [60, 90, 120] + [128] * 30 + [60]
        self.assertEqual(self.run_h({"force_haptic": "pulse"}, seq, (2, 33)).haptics(), [])

    def test_hostclick_makes_clicks_from_pressure(self):
        seq = [30, 60, 95, 100, 100, 100, 100, 100, 100, 160, 170, 170, 100, 40, 20]
        out = self.run_h({"force_haptic": "hostclick"}, seq, button_at=None, host=True)
        self.assertEqual(out.clicks(BTN_LEFT), 1)
        self.assertEqual(out.haptics(), ["click", "force", "release"])
        self.assertFalse(any(out.buttons.values()))

    def test_hostclick_ignores_physical_button(self):
        seq = [30] + [40] * 40 + [30]          # long, light touch (not a tap) with the button "pressed"
        out = self.run_h({"force_haptic": "hostclick"}, seq, button_at=(1, 40), host=True)
        self.assertEqual(out.clicks(BTN_LEFT), 0)
        self.assertEqual(out.haptics(), [])


class StrengthSlider(unittest.TestCase):
    def test_endpoints(self):
        self.assertIsNone(Hp.strength_abc(0))
        self.assertIsNone(Hp.strength_body(0))
        self.assertIsNone(Hp.strength_abc(-5))
        self.assertEqual(Hp.strength_abc(1), (0x12, 0x04, 0x04))
        self.assertEqual(Hp.strength_abc(100), (0x3F, 0x26, 0x26))
        self.assertEqual(Hp.strength_abc(500), (0x3F, 0x26, 0x26))
        self.assertEqual(Hp.strength_body(100, "force"), FORCE)

    def test_default_60(self):
        self.assertEqual(Hp.strength_abc(60), (0x2D, 0x18, 0x18))
        self.assertEqual(C.defaults()["click"]["force_strength"], 60)
        self.assertEqual(C.defaults()["click"]["force_pulse"], "strength")

    def test_monotonic_and_capped(self):
        prev = (0, 0, 0)
        for pct in range(1, 101):
            abc = Hp.strength_abc(pct)
            self.assertTrue(all(a >= b for a, b in zip(abc, prev)), pct)
            prev = abc
            for shape in Hp.PULSE_NAMES:
                body = Hp.strength_body(pct, shape)
                self.assertTrue(all(v <= c for v, c in zip(body, FORCE)), (pct, shape))
                self.assertEqual((body[1], body[4], body[9]), abc)

    def test_shape_kept(self):
        b = Hp.strength_body(50, "force")
        self.assertEqual((b[2], b[11], b[12]), (0x96, 0x64, 0x18))
        b = Hp.strength_body(50, "click")
        self.assertEqual((b[2], b[11], b[12]), (0x78, 0x48, 0x12))

    def test_config_range_and_set(self):
        self.assertEqual(C.parse('[click]\nforce_strength = 250\n')["click"]["force_strength"], 100)
        self.assertEqual(C.parse('[click]\nforce_strength = -3\n')["click"]["force_strength"], 0)
        text = C.set_in_text(C.default_text(), "click", "force_strength", "35")
        self.assertEqual(C.parse(text)["click"]["force_strength"], 35)


class Stub:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class DaemonRestorePaths(unittest.TestCase):
    def make(self, mode="hostclick"):
        d = Daemon.__new__(Daemon)
        d.cfg = C.parse(f'[click]\nforce_haptic = "{mode}"\n')
        d.paused = False
        d.act = FakeActuator()
        d.engine = Stub(geom=Geometry(1, 1), held_click=None, hostclick=False, release_all=lambda t: None)
        d.dev = Stub(path="/dev/input/eventX", close=lambda: None)
        d.out = None
        d.pulse_state = "ready"
        d.write_status = lambda *a, **k: None
        return d

    def test_enable_then_pause_then_resume(self):
        d = self.make()
        d.sync_hostclick("attach")
        self.assertTrue(d.act.hostclick and d.engine.hostclick)
        d.paused = True
        d.sync_hostclick("paused")
        self.assertFalse(d.act.hostclick or d.engine.hostclick)
        self.assertEqual(d.act.features[-1], bytes([0xF2, 0x21, 0x00]))
        d.paused = False
        d.sync_hostclick("resumed")
        self.assertTrue(d.act.hostclick)

    def test_config_change_away_restores(self):
        d = self.make()
        d.sync_hostclick("attach")
        d.cfg = C.parse('[click]\nforce_haptic = "pulse"\n')
        d.sync_hostclick("config")
        self.assertFalse(d.act.hostclick)
        self.assertEqual(d.act.features[-1], bytes([0xF2, 0x21, 0x00]))

    def test_pulse_mode_never_touches_click_mode(self):
        d = self.make("pulse")
        d.sync_hostclick("attach")
        self.assertEqual(d.act.features, [])

    def test_detach_restores(self):
        d = self.make()
        d.sync_hostclick("attach")
        act = d.act
        d.detach("(shutdown)")
        self.assertIsNone(d.act)
        self.assertEqual(act.features[-1], bytes([0xF2, 0x21, 0x00]))

    def test_on_haptic_maps_config(self):
        d = self.make("pulse")
        d.on_haptic("force")                                # default: force_strength 60 %
        self.assertEqual(d.act.writes[-1].hex(" "), "f2 53 01 2d 96 02 18 24 30 06 01 18 18 64 18")
        d.act.last_pulse = 0
        d.cfg = C.parse('[click]\nforce_pulse = "force"\nforce_strength = 100\n')
        d.on_haptic("force")
        self.assertEqual(d.act.writes[-1].hex(" "), "f2 53 01 3f 96 02 26 24 30 06 01 26 18 64 18")
        d.act.last_pulse = 0
        d.cfg = C.parse('[click]\nforce_pulse = "click"\nforce_strength = 60\n')
        d.on_haptic("force")                                # preset name = shape, slider = strength
        self.assertEqual(d.act.writes[-1].hex(" "), "f2 53 01 2d 78 02 18 24 30 06 01 18 18 48 12")
        d.act.last_pulse = 0
        d.cfg = C.parse('[click]\nforce_pulse = "custom"\nforce_pulse_custom = [255, 1, 2]\n')
        d.on_haptic("force")
        self.assertEqual(d.act.writes[-1][3], 0x3F)        # capped
        d.act.last_pulse = 0
        d.cfg = C.parse('[click]\nforce_strength = 0\n')
        n0 = len(d.act.writes)
        d.on_haptic("force")
        self.assertEqual(len(d.act.writes), n0)             # 0 % = no pulse
        d.cfg = C.parse('[click]\nhost_click_strength = 100\n')
        d.on_haptic("click")
        self.assertEqual(d.act.writes[-1].hex(" "), "f2 53 01 3f 78 02 26 24 30 06 01 26 18 48 12")
        d.paused = True
        n = len(d.act.writes)
        d.act.last_pulse = 0
        d.on_haptic("force")
        self.assertEqual(len(d.act.writes), n)             # nothing while paused

    def test_service_has_execstoppost(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "packaging", "magicpad.service")) as f:
            svc = f.read()
        self.assertIn("ExecStopPost=@PY@ -m magicpad.cli restore-click", svc)
        self.assertIn("WatchdogSec=", svc)


if __name__ == "__main__":
    unittest.main()
