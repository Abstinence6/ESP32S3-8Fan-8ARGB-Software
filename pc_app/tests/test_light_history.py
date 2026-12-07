"""Offline proof that Light records measured history independently of a browser or USB."""
import csv
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock
from urllib.request import urlopen
from threading import Event, Thread

from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial
from pc_app.monitor import TemperatureSensor
from pc_app.nwinfo_sensors import NwinfoSensorSampler


class LightHistoryTest(unittest.TestCase):
    def test_sensors_only_expose_new_fresh_provider_receipts(self):
        clock = time.monotonic()
        sampler = NwinfoSensorSampler(executor=Mock())
        sensor = TemperatureSensor('nwinfo/gpu/x', 'GPU fixture', 42.5)
        sampler._latest['GPU'] = (clock - 1, [sensor])
        self.assertEqual(sampler.sample_stamps(clock), {sensor.sensor_id: clock - 1})
        self.assertEqual(sampler.sample_stamps(clock + 15), {})
        sampler._latest.clear()
        sampler._helper_stamps = {sensor.sensor_id: clock - 2}
        sampler._helper_readings = [sensor]
        self.assertEqual(sampler.sample_stamps(clock), {sensor.sensor_id: clock - 2})
        self.assertEqual(sampler.sample_stamps(clock + 15), {})

    def test_provider_samples_survive_restart_and_csv_has_no_formula_or_duplicates(self):
        from pc_app.light.history import SensorHistory
        from pc_app.light.sensors import LightSensors
        now = time.monotonic()
        sensor = TemperatureSensor('nwinfo/gpu/x', '=fixture', 42.5)
        sampler = Mock(unprivileged=False, metrics=[], problems={}, poll=Mock(return_value=[sensor]))
        repeated = Event()
        def stamps(_):
            if sampler.poll.call_count > 1:
                repeated.set()
            return {sensor.sensor_id: now}
        sampler.sample_stamps.side_effect = stamps
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'history.sqlite3'
            with SensorHistory(path) as history:
                with LightSensors(platform='win32', sampler_factory=lambda: sampler, history=history) as service:
                    self.assertTrue(service.ready.wait(3))
                    self.assertEqual(service.snapshot()[0][0]['id'], sensor.sensor_id)
                    service.retry()
                    self.assertTrue(repeated.wait(3))
            with SensorHistory(path) as fresh_process:
                controller = LightSerial(Mock(return_value=[]), Mock())
                with create_server(controller, port=0) as server:
                    server.history = fresh_process
                    worker = Thread(target=server.serve_forever)
                    worker.start()
                    try:
                        with urlopen(server.origin + '/api/sensor-history', timeout=3) as response:
                            result = json.load(response)
                        self.assertEqual(len(result['rows']), 1)
                        self.assertEqual(result['rows'][0]['value'], 42.5)
                        self.assertEqual(result['rows'][0]['name'], '=fixture')
                        with urlopen(server.origin + '/api/sensor-history.csv', timeout=3) as response:
                            self.assertIn('attachment;', response.headers['Content-Disposition'])
                            exported = list(csv.DictReader(io.StringIO(response.read().decode('utf-8-sig'))))
                        self.assertEqual(len(exported), 1)
                        self.assertEqual(exported[0]['name'], "'=fixture")
                        self.assertEqual(exported[0]['value'], '42.5')
                    finally:
                        server.shutdown()
                        worker.join()
                controller._open.assert_not_called()
