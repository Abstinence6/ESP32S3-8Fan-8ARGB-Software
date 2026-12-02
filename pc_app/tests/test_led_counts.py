import unittest

from pc_app.protocol import parse_led_counts
from pc_app.rgb_stream import AdaptiveRgbStream


class LedCountsTests(unittest.TestCase):
    def test_zero_channels_are_valid_geometry(self):
        self.assertEqual(parse_led_counts("LEDCOUNTS 30 0 170 1 0 30 30 0"),
                         [30, 0, 170, 1, 0, 30, 30, 0])
        self.assertEqual(parse_led_counts("LEDCOUNTS 0 0 0 0 0 0 0 0"), [0] * 8)

    def test_malformed_or_out_of_range_geometry_is_ignored(self):
        for line in ("LEDCOUNTS 1 2 3", "LEDCOUNTS 1 2 3 4 5 6 7 8 9",
                     "LEDCOUNTS 1 2 3 4 5 6 7 -1", "LEDCOUNTS 1 2 3 4 5 6 7 171",
                     "LEDCOUNTS 1 2 3 4 5 6 7 x", "LEDCOUNTS 1 2 3 4 5 6 7 1.0",
                     "OTHER 1 2 3 4 5 6 7 8"):
            with self.subTest(line=line):
                self.assertIsNone(parse_led_counts(line))

    def test_disabled_channel_does_not_suppress_other_channels(self):
        stream = AdaptiveRgbStream()
        stream.offer({1: b"\x01\x02\x03", 2: b"\x04\x05\x06"},
                     parse_led_counts("LEDCOUNTS 1 0 0 0 0 0 0 0"), now=1.0)
        sent = []
        stream.dispatch(lambda ch, payload: sent.append((ch, payload)), now=1.0)
        self.assertEqual([ch for ch, _ in sent], [1])


if __name__ == "__main__":
    unittest.main()
