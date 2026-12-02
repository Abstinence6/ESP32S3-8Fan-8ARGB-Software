import json
import unittest
from unittest.mock import Mock, patch
from pc_app.agent import make_sensor_commands
from pc_app.monitor import TemperatureSensor

class AgentTests(unittest.TestCase):
    def test_headless_rgb_keeps_active_channels_and_ignores_malformed_counts(self):
        from pc_app.agent import run_agent
        from pc_app.sacn_bridge import encode_rgb_frame
        settings = Mock()
        values = {"port": "TEST", "sacnEnabled": True}
        settings.value.side_effect = lambda key, default=None: values.get(key, default)
        reads = [b"LEDCOUNTS 1 0 1 1 1 1 1 1\n",
                 b"LEDCOUNTS 1 invalid 1 1 1 1 1 1\n",
                 b"LEDCOUNTS 0 0 1 1 1 1 1 1\n"]
        writes = []
        serial = Mock(in_waiting=128)
        serial.read.side_effect = lambda _: reads.pop(0) if reads else b""
        serial.write.side_effect = lambda value: writes.append(value) or len(value)
        owner = Mock(has_client=False)
        listener = Mock(sock=object(), error="")
        listener.read_latest.return_value = {1: b"\x01\x02\x03", 2: b"\x04\x05\x06"}
        sampler = Mock()
        sampler.poll.return_value = None
        audio = Mock(running=False)
        clock = [1.0]
        def advance(_):
            clock[0] += .1
            if clock[0] > 1.35:
                raise KeyboardInterrupt
        with (patch("PySide6.QtCore.QSettings", return_value=settings),
              patch("serial.Serial", return_value=serial),
              patch("pc_app.agent.SerialOwnerServer", return_value=owner),
              patch("pc_app.agent.AgentE131Listener", return_value=listener),
              patch("pc_app.agent.NwinfoSensorSampler", return_value=sampler),
              patch("pc_app.agent.LoopbackAudioCapture", return_value=audio),
              patch("pc_app.agent.TelemetryStore"), patch("pc_app.agent.setup_logging") as log,
              patch("pc_app.agent.time.monotonic", side_effect=lambda: clock[0]),
              patch("pc_app.agent.time.sleep", side_effect=advance)):
            self.assertEqual(run_agent(), 0)
        rgb = [packet for packet in writes if packet.startswith(b"\xa5\x5a")]
        self.assertEqual(rgb, [encode_rgb_frame(1, b"\x01\x02\x03")])
        self.assertFalse(any("Serial disconnected" in str(call) for call in log.return_value.warning.call_args_list))
        serial.close.assert_called_once()
        listener.close.assert_called_once()

    def test_sensor_routes_and_dual(self):
        data = {
            'source1':'cpu', 'source21':'gpu', 'dualEnabled1':'true',
            'source2':'__GROUP_AVG__', 'groupSensors2':json.dumps(['cpu','gpu']),
        }
        settings = Mock()
        settings.value.side_effect = lambda key, default=None: data.get(key, default)
        readings=[TemperatureSensor('cpu','CPU',65.0), TemperatureSensor('gpu','GPU',70.0)]
        result=make_sensor_commands(settings, readings)
        self.assertIn('TEMP 1 650', result)
        self.assertIn('TEMP2 1 700', result)
        self.assertIn('TEMP 2 675', result)

if __name__ == '__main__': unittest.main()
