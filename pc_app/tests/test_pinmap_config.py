import unittest
from pc_app.pinmap_config import (
    DEFAULTS, N16R8_DEFAULTS, allowed_for_slot, allowed_pc_pin, default_map, validate_map,
)


class GpioMappingTests(unittest.TestCase):
    def test_factory_mapping_is_valid(self):
        validate_map(default_map())
        self.assertTrue(allowed_for_slot(35, "PWM", 2))
        self.assertTrue(allowed_for_slot(46, "ARGB", 7))
        self.assertFalse(allowed_for_slot(46, "PWM", 2))

    def test_native_usb_n16r8_factory_mapping_has_all_eight_channels(self):
        legacy = default_map()
        self.assertEqual((legacy["PWM"][1], legacy["TACH"][1], legacy["ARGB"][1]),
                         (35, 36, 37))
        rerouted = default_map(n16r8=True)
        self.assertEqual((rerouted["PWM"][1], rerouted["TACH"][1], rerouted["ARGB"][1]),
                         (11, 8, 17))
        validate_map(rerouted)
        self.assertEqual(tuple(rerouted["PWM"]), N16R8_DEFAULTS["PWM"])
        for kind, values in legacy.items():
            self.assertEqual(values[0], rerouted[kind][0])
            self.assertEqual(values[2:], rerouted[kind][2:])

    def test_prototype_factory_map_is_distinct_and_valid(self):
        expected = {
            "PWM": [21, 17, 39, 42, 6, 16, 10, 14],
            "TACH": [47, 11, 40, 2, 5, 15, 9, 13],
            "ARGB": [48, 18, 41, 1, 4, 7, 8, 12],
        }
        self.assertEqual(default_map(prototype=True), expected)
        old = default_map(prototype=True, prototype_revision=1)
        self.assertEqual((old['PWM'][1], old['TACH'][1], old['ARGB'][1]), (18, 11, 17))
        validate_map(expected, prototype=True)
        self.assertEqual(len({pin for pins in expected.values() for pin in pins}), 24)
        with self.assertRaises(ValueError):
            validate_map(default_map(n16r8=True), prototype=True)
        with self.assertRaises(ValueError):
            validate_map(default_map(), prototype=True)
        self.assertEqual(default_map(n16r8=True)["PWM"][1], 11)
        self.assertEqual(default_map(n16r8=True)["ARGB"][6], 46)

    def test_unavailable_or_reserved_pins_rejected(self):
        for pin in (0, 3, 19, 20, 22, 25, 27, 31, 35, 43, 44, 45, 46, 49):
            self.assertFalse(allowed_for_slot(pin, "PWM", 1))
        self.assertTrue(allowed_for_slot(18, "PWM", 1))

    def test_uart_pins_require_native_usb_capability(self):
        for pin in (43,44):
            for kind in ("PWM","TACH","ARGB"):
                self.assertFalse(allowed_for_slot(pin,kind,1))
                self.assertTrue(allowed_for_slot(pin,kind,1,prototype=True,uart_free=True))
            self.assertFalse(allowed_pc_pin(pin))
        self.assertFalse(allowed_pc_pin(43,uart_free=True))
        self.assertTrue(allowed_pc_pin(43,uart_free=True,sense=True))
        self.assertTrue(allowed_pc_pin(44,uart_free=True))
        self.assertTrue(allowed_pc_pin(44,uart_free=True,sense=True))
        pins=default_map(prototype=True);pins["PC"]=[38,44]
        validate_map(pins,prototype=True,roles=True,uart_free=True)
        self.assertTrue(all(p for kind in ("PWM","TACH","ARGB") for p in pins[kind]))
        with self.assertRaises(ValueError):validate_map(pins,prototype=True,roles=True)
        pins["PC"]=[43,44]
        with self.assertRaises(ValueError):validate_map(pins,prototype=True,roles=True,uart_free=True)
        pins["PC"]=[38,43];pins["ARGB"][0]=44
        validate_map(pins,prototype=True,roles=True,uart_free=True)
        pins["ARGB"][1]=43
        with self.assertRaises(ValueError):validate_map(pins,prototype=True,roles=True,uart_free=True)

    def test_duplicates_and_invalid_channels_rejected(self):
        data = default_map()
        data["PWM"][0] = data["TACH"][0]
        with self.assertRaises(ValueError):
            validate_map(data)
        data = default_map()
        data["PWM"][0] = 22
        with self.assertRaises(ValueError):
            validate_map(data)
        data = default_map()
        data["PWM"][0] = 18
        validate_map(data)

    def test_release_fan_pair_and_assign_pc_gpio(self):
        pins = default_map(prototype=True)
        pins["PC"] = [14, 13]
        with self.assertRaises(ValueError):
            validate_map(pins, prototype=True, roles=True)
        pins["PWM"][7] = 0
        with self.assertRaises(ValueError):
            validate_map(pins, prototype=True, roles=True)
        pins["TACH"][7] = 0
        validate_map(pins, prototype=True, roles=True)
        self.assertEqual(pins["ARGB"][7], 12)
        pins["PC"] = [14, 12]
        with self.assertRaises(ValueError):
            validate_map(pins, prototype=True, roles=True)
        pins["ARGB"][7] = 0
        validate_map(pins, prototype=True, roles=True)
        for invalid in ([14,0],[14,14],[14,19],[14,35],[14,46]):
            pins["PC"] = invalid
            with self.assertRaises(ValueError):
                validate_map(pins, prototype=True, roles=True)

    def test_all_24_signals_required(self):
        data = default_map()
        data["ARGB"].pop()
        with self.assertRaises(ValueError):
            validate_map(data)


if __name__ == "__main__":
    unittest.main()
