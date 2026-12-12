import unittest

from magicpad import config as C, haptics
from magicpad.linux_input import parse_combo


class HapticTests(unittest.TestCase):
    def ck(self, **kw):
        d = C.defaults()["click"]
        d.update(kw)
        return d

    def test_payload_matches_prior_art(self):
        # dos1 / kernel patch template with medium click 17 06 06
        p = haptics.payload(0x22, (0x17, 0x06, 0x06))
        self.assertEqual(p, [0x22, 0x01, 0x17, 0x78, 0x02, 0x06, 0x24, 0x30, 0x06, 0x01, 0x06, 0x18, 0x48, 0x13])
        self.assertEqual(len(p), 14)                       # USB length; BT prepends 0xF2 -> 15

    def test_kernel_patch_silent_low_layout(self):
        # Fressl patch: feedback 0x000015 -> buf[2]=0x15, buf[5]=0, buf[10]=0
        p = haptics.payload(0x22, (0x15, 0, 0))
        self.assertEqual((p[2], p[5], p[10]), (0x15, 0, 0))

    def test_profiles(self):
        self.assertEqual(haptics.resolve(self.ck(haptic="firm")), ((0x1E, 8, 8), (0x18, 2, 2)))
        self.assertEqual(haptics.resolve(self.ck(haptic="light", silent=True)), ((0x15, 0, 0), (0x10, 0, 0)))
        self.assertIsNone(haptics.resolve(self.ck(haptic="unchanged")))
        self.assertEqual(haptics.resolve(self.ck(haptic="off")), ((0, 0, 0), (0, 0, 0)))

    def test_custom_is_capped(self):
        c, r = haptics.resolve(self.ck(haptic="custom", haptic_click_custom=[255, 255, 255], haptic_release_custom=[1, 2, 3]))
        self.assertEqual(c, (haptics.CAP_A, haptics.CAP_BC, haptics.CAP_BC))
        self.assertEqual(r, (1, 2, 3))

    def test_ioctl_number(self):
        self.assertEqual(haptics.HIDIOCSFEATURE(15), 0xC00F4806)


class ForceConfigTests(unittest.TestCase):
    def test_key_combo_accepted(self):
        cfg = C.parse('[click]\nforce_click = "key:ctrl+alt+t"\n')
        self.assertEqual(cfg["click"]["force_click"], "key:ctrl+alt+t")
        self.assertEqual(parse_combo("key:ctrl+alt+t"), [29, 56, 20])
        self.assertEqual(C.parse('[click]\nforce_click = "bogus"\n').warnings.__len__(), 1)

    def test_bad_key_raises(self):
        with self.assertRaises(ValueError):
            parse_combo("key:hyper+q")


if __name__ == "__main__":
    unittest.main()
