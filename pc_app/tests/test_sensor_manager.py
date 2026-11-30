import unittest
from unittest.mock import patch
from pc_app.nwinfo_sensors import NwinfoSensorSampler, sensor_poll_interval_ms


class ProviderManagerTests(unittest.TestCase):
    def test_poll_interval_is_bounded_and_does_not_change_age_or_backoff(self):
        with patch("pc_app.nwinfo_sensors.detect_cpu_vendor", return_value="intel"):
            sampler = NwinfoSensorSampler(executor=object())
        self.assertEqual(sensor_poll_interval_ms("500"),500)
        for value in (0, 10000, "bad", None, True, 500.5):
            self.assertEqual(sensor_poll_interval_ms(value),2000)
        sampler.set_poll_interval_ms(500)
        self.assertEqual(sampler._poll_interval_ms,500)
        self.assertEqual(sampler._max_age,7.0)
        self.assertEqual(sampler._backoff("GPU"),8)
        self.assertEqual(set(sampler.active_providers),set(sampler.permitted_providers))
        sampler.close()

    def test_disable_source_expires_values_and_backoff(self):
        with patch("pc_app.nwinfo_sensors.detect_cpu_vendor", return_value="intel"):
            sampler = NwinfoSensorSampler(executor=object())
        self.assertNotIn("ZEN", sampler.permitted_providers)
        sampler._latest["CPU"] = (1, ["stale"])
        sampler.set_enabled({"GPU", "SMART"})
        self.assertNotIn("CPU", sampler.active_providers)
        self.assertNotIn("CPU", sampler._latest)
        self.assertEqual(sampler._backoff("GPU"), 8)
        self.assertEqual(sampler._backoff("GPU"), 16)
        sampler.refresh_all()
        self.assertEqual(sampler._backoff("GPU"), 8)
        sampler.close()


if __name__ == "__main__":
    unittest.main()
