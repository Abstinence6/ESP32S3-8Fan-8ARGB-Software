import unittest
from pc_app.profiles import PRESETS, validate_profiles

class ProfilesTests(unittest.TestCase):
    def test_preset_curves_are_monotonic(self):
        for points in PRESETS.values():
            self.assertTrue(validate_profiles([points] * 8))
    def test_silent_profile_is_consistent_and_quieter(self):
        from pc_app.config_presets import FAN_CURVES
        self.assertEqual(PRESETS["Silent"], [tuple(p) for p in FAN_CURVES["Silent"]])
        self.assertEqual(PRESETS["Silent"], [(15, 20), (40, 20), (55, 30), (75, 75), (100, 100)])

    def test_five_builtin_profiles_and_export_consistency(self):
        from pc_app.config_presets import FAN_CURVES
        self.assertEqual(tuple(PRESETS),
                         ("Silent", "Quiet", "Balanced", "Performance", "Maximum"))
        self.assertEqual(FAN_CURVES,
                         {k: [list(p) for p in v] for k, v in PRESETS.items()})
        self.assertTrue(all(pwm == 100 for _, pwm in PRESETS["Maximum"]))
        def pwm_at(curve, temp):
            if temp <= curve[0][0]:
                return curve[0][1]
            for (a, pa), (b, pb) in zip(curve, curve[1:]):
                if temp <= b:
                    return pa + (pb - pa) * (temp - a) / (b - a)
            return curve[-1][1]
        for temp in range(126):
            values = [pwm_at(curve, temp) for curve in PRESETS.values()]
            self.assertEqual(values, sorted(values))

    def test_invalid_profiles_rejected(self):
        self.assertFalse(validate_profiles([[(-1, 20)] * 5] * 8))

if __name__ == "__main__":
    unittest.main()
