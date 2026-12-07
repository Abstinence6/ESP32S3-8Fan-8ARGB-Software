"""Check the read-only NWinfo output adapter, independently of Windows hardware."""
import json
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import Mock, patch

from pc_app.light.sensors import LightSensors
from pc_app.monitor import TemperatureSensor
from pc_app.nwinfo_sensors import HardwareMetric


class SensorTest(unittest.TestCase):
    def test_sampler_publishes_only_finite_non_fan_readings_without_a_controller(self):
        class FakeSampler:
            unprivileged = True
            helper_connected = False
            problems = {"HELPER": "Not connected"}
            metrics = [HardwareMetric("load", "CPU load", 0, "%", "load"),
                       HardwareMetric("fan", "RPM Sensor", 800, "RPM", "fan"),
                       HardwareMetric("bad", "Broken", float("inf"), "W", "power")]

            def poll(self, now):
                return [TemperatureSensor("temp", "GPU", 61.5)]

            def sample_stamps(self, now):
                return {"load": now - 4, "temp": now, "fan": now, "bad": now}

            def set_poll_interval_ms(self, interval):
                pass

            def close(self):
                closed.set()

        closed = threading.Event()
        with LightSensors(platform="win32", sampler_factory=Mock(return_value=FakeSampler())) as service:
            self.assertTrue(service.ready.wait(2))
            rows, error = service.snapshot()
            self.assertEqual(rows, [{"name": "CPU load", "value": 0, "unit": "%"},
                                    {"name": "GPU", "value": 61.5, "unit": "°C"}])
            self.assertIn("HELPER", error)
            self.assertEqual(service.reactive_snapshot(), [dict(id="temp:temp", name="GPU", value=61.5, unit="°C")])
        self.assertTrue(closed.is_set())

    def test_non_windows_reports_source_unavailable_without_starting_it(self):
        factory = Mock()
        with LightSensors(platform="linux", sampler_factory=factory) as service:
            rows, error = service.snapshot()
        self.assertEqual(rows, [])
        self.assertIn("Windows", error)
        factory.assert_not_called()

    def test_missing_optional_ipc_runtime_is_reported_not_fabricated(self):
        factory = Mock(side_effect=ImportError("PySide6"))
        with LightSensors(platform="win32", sampler_factory=factory) as service:
            self.assertTrue(service.ready.wait(2))
            rows, error = service.snapshot()
        self.assertEqual(rows, [])
        self.assertIn("PySide6", error)
        _, _, status = service.readback()
        self.assertIsNone(status['last_poll_ms'])
        self.assertFalse(status['running'])

    def test_live_interval_changes_drive_one_worker_and_persist_across_restart(self):
        path = Path(self.enterContext(TemporaryDirectory())) / 'pc-sensors.json'
        path.write_text('{"sensorPollIntervalMs": 3000}', encoding='utf-8')
        started = Queue()
        sampler = Mock(unprivileged=False, metrics=[], problems={})
        sampler.poll.side_effect = lambda now: started.put((now, threading.get_ident())) or []
        factory = Mock(return_value=sampler)

        with LightSensors(platform='win32', sampler_factory=factory, settings=path) as service:
            slow, worker = started.get(timeout=2)
            self.assertTrue(service.ready.wait(2))
            first_timestamp = service.readback()[2]['last_poll_ms']
            assert isinstance(first_timestamp, int)
            for _ in range(8):
                self.assertEqual(service.readback()[2]['last_poll_ms'], first_timestamp)
            self.assertTrue(started.empty())

            service.set_interval(500)
            fast1, worker1 = started.get(timeout=2)
            fast2, worker2 = started.get(timeout=2)
            for elapsed in (fast1 - slow, fast2 - fast1):
                self.assertGreaterEqual(elapsed, .49)
                self.assertLess(elapsed, 1.4)
            self.assertEqual((worker1, worker2), (worker, worker))
            latest_timestamp = service.readback()[2]['last_poll_ms']
            assert isinstance(latest_timestamp, int)
            self.assertGreater(latest_timestamp, first_timestamp)
            factory.assert_called_once()
            self.assertEqual([call.args[0] for call in sampler.set_poll_interval_ms.call_args_list], [3000, 500])

            service.set_interval(3000)
            slow2, worker3 = started.get(timeout=4.5)
            self.assertGreaterEqual(slow2 - fast2, 2.99)
            self.assertLess(slow2 - fast2, 4.5)
            self.assertEqual(worker3, worker)

        sampler.close.assert_called_once()
        self.assertEqual(LightSensors(platform='win32', settings=path).readback()[2]['interval_ms'], 3000)

    def test_retry_queues_existing_sampler_and_stale_snapshot_drops_readings_and_helper(self):
        path = Path(self.enterContext(TemporaryDirectory())) / 'pc-sensors.json'
        path.write_text('{"sensorPollIntervalMs": 3000}', encoding='utf-8')
        blocked, release = threading.Event(), threading.Event()
        threads = []

        def poll(now):
            threads.append(threading.get_ident())
            if len(threads) > 1:
                blocked.set()
                release.wait(5)
            return [TemperatureSensor('fixture/gpu', 'GPU', 42)]

        sampler = Mock(unprivileged=True, helper_connected=True, metrics=[], problems={})
        sampler.poll.side_effect = poll
        sampler.sample_stamps.side_effect = lambda now: {'fixture/gpu': now}
        with LightSensors(platform='win32', sampler_factory=Mock(return_value=sampler), settings=path) as service:
            try:
                self.assertTrue(service.ready.wait(2))
                _, _, original = service.readback()
                self.assertTrue(original['helper_connected'])
                service.retry()
                self.assertTrue(blocked.wait(2), 'retry must wake the 3 s worker')
                sampler.refresh_all.assert_called_once()
                self.assertEqual(threads, [threads[0]] * 2)

                real_now = time.monotonic()
                with patch('pc_app.light.sensors.time', Mock(wraps=time)) as clock:
                    clock.monotonic.return_value = real_now + 3.2
                    self.assertEqual(service.readback()[0][0]['value'], 42)
                    self.assertEqual(service.reactive_snapshot()[0]['value'], 42)
                    clock.monotonic.return_value = real_now + 6.1
                    rows, error, status = service.readback()
                    self.assertEqual(service.reactive_snapshot(), [])
                self.assertEqual(rows, [])
                self.assertEqual(error, 'NWinfo sampling is temporarily unavailable.')
                self.assertIsNone(status['helper_connected'])
                self.assertTrue(status['stale'])
                self.assertEqual(status['last_poll_ms'], original['last_poll_ms'])
            finally:
                release.set()

    def test_failed_or_invalid_setting_does_not_change_worker_interval(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        path = directory / 'settings.json'
        path.write_text('{"sensorPollIntervalMs": 999}', encoding='utf-8')
        service = LightSensors(platform='win32', settings=path)
        for value in (None, True, 500.0, '500', 999):
            with self.subTest(value=value), self.assertRaises(ValueError):
                service.set_interval(value)
        self.assertEqual(service.readback()[2]['interval_ms'], 2000)
        blocked = LightSensors(platform='win32', settings=path / 'pc-sensors.json')
        with self.assertRaises(OSError):
            blocked.set_interval(500)
        self.assertEqual(blocked.readback()[2]['interval_ms'], 2000)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'sensorPollIntervalMs': 999})


if __name__ == "__main__":
    unittest.main()
