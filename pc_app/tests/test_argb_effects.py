import unittest
from pc_app.argb_effects import MODES, render_effect


class ArgbPatterns(unittest.TestCase):
    def test_every_mode_encodes_rgb_for_one_zone(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                frame = render_effect(mode, 25, 1.5, (255, 100, 0), (0, 40, 255))
                self.assertEqual(len(frame), 75)
                self.assertLessEqual(max(frame), 64)

    def test_extended_patterns_are_deterministic_and_animated(self):
        from pc_app.argb_effects import render_native_field
        from pc_app.native_effects_protocol import MODES as NATIVE_MODES
        self.assertEqual(len(NATIVE_MODES),30)
        for mode in NATIVE_MODES[18:]:
            with self.subTest(mode=mode):
                frames=[render_native_field(mode,t,(255,0,0),(0,0,255),255,5)
                        for t in (0,.4,1.6,4,8)]
                self.assertGreater(len(set(frames)),1)
                self.assertEqual(frames[0],render_native_field(mode,0,(255,0,0),(0,0,255),255,5))
                self.assertEqual(render_native_field(mode,0,(255,0,0),(0,0,255),0,5),bytes(768))
                for count in (1,24,170,1808):
                    frame=render_effect(mode,count,1.6,(255,0,0),(0,0,255),64,virtual=True)
                    self.assertEqual(len(frame),3*count)
                    self.assertLessEqual(max(frame),64)

    def test_brightness_zero_is_black(self):
        self.assertEqual(render_effect("Wave", 4, 9, (255,255,255), (200,200,200), 0),
                         bytes(12))

    def test_reject_overlarge_frame_or_invalid_color(self):
        for count in (0, 171):
            with self.assertRaises(ValueError):
                render_effect("Gradient", count, 0, (0,0,0), (255,255,255))
        with self.assertRaises(ValueError):
            render_effect("Rainbow", 1, 0, (0,0,0), (255,255,255))


if __name__ == "__main__":
    unittest.main()
