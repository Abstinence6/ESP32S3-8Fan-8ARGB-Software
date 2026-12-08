import threading
import unittest
from unittest.mock import Mock, patch

from pc_app.light import pc_state
from pc_app.light.transport import DeviceRejected, LightSerial, RequestError
from pc_app.tests import test_light_http as http_tests


class PcStateProtocolTests(unittest.TestCase):
    def wire(self, *replies):
        wire = Mock()
        wire._record.side_effect = replies
        return wire

    def test_state_requires_explicit_polarity_and_matching_feedback(self):
        for polarity, level, state in [('none', '1', 'unknown'), ('high', '1', 'on'),
                                       ('high', '0', 'off'), ('low', '0', 'on'),
                                       ('low', '1', 'off'), ('low', 'NA', 'unknown')]:
            with self.subTest(polarity=polarity, level=level):
                wire = self.wire(f'PCSTATE POLARITY={polarity} STATE={state} PWR_LED_LEVEL={level}')
                self.assertEqual(pc_state.read_state(wire), {
                    'polarity': polarity, 'state': state, 'level': None if level == 'NA' else int(level)})
                wire._record.assert_called_once_with('PCSTATE?', 'PCSTATE ')
                wire._write.assert_not_called()

    def test_malformed_or_inconsistent_feedback_is_not_a_power_state(self):
        for reply in [
            'PCSTATE POLARITY=none STATE=on PWR_LED_LEVEL=1',
            'PCSTATE POLARITY=high STATE=on PWR_LED_LEVEL=0',
            'PCSTATE POLARITY=low STATE=on PWR_LED_LEVEL=1',
            'PCSTATE POLARITY=high STATE=off PWR_LED_LEVEL=NA',
            'PCSTATE POLARITY=other STATE=unknown PWR_LED_LEVEL=NA',
            'PCSTATE POLARITY=high STATE=ON PWR_LED_LEVEL=1',
            'PCSTATE POLARITY=high STATE=on PWR_LED_LEVEL=2',
            'PCSTATE POLARITY=high STATE=on',
            'PCSTATE POLARITY=high STATE=on PWR_LED_LEVEL=1 EXTRA=1',
            'PCSTATE POLARITY=high STATE=on STATE=off PWR_LED_LEVEL=1',
            'PCSTATE POLARITY=high STATE=on PWR_LED_LEVEL',
        ]:
            with self.subTest(reply=reply), self.assertRaises(OSError):
                pc_state.read_state(self.wire(reply))

    def test_polarity_save_requires_readback_and_never_emits_power_pulse(self):
        wire = self.wire('PCSTATE POLARITY=none STATE=unknown PWR_LED_LEVEL=1',
                         'PCSTATE POLARITY=low STATE=unknown PWR_LED_LEVEL=NA')
        self.assertEqual(pc_state.set_polarity(wire, 'low'), {'polarity': 'low', 'state': 'unknown', 'level': None})
        wire._write.assert_called_once_with('PCSTATE POLARITY low')
        wire._expect.assert_called_once_with('OK PCSTATE_SAVED', 'PC power indicator polarity')
        self.assertEqual(wire._record.call_count, 2)

    def test_identical_polarity_and_invalid_values_do_not_write(self):
        wire = self.wire('PCSTATE POLARITY=high STATE=on PWR_LED_LEVEL=1')
        self.assertEqual(pc_state.set_polarity(wire, 'high')['state'], 'on')
        wire._write.assert_not_called()
        for invalid in [None, True, 1, 'HIGH', 'low\nPC FORCE', {}, []]:
            wire = self.wire()
            with self.subTest(value=invalid), self.assertRaises(RequestError):
                pc_state.set_polarity(wire, invalid)
            wire._record.assert_not_called()
            wire._write.assert_not_called()

    def test_unconfirmed_or_refused_save_is_not_retried(self):
        unchanged = 'PCSTATE POLARITY=none STATE=unknown PWR_LED_LEVEL=NA'
        wire = self.wire(unchanged, unchanged)
        with self.assertRaises(RequestError):
            pc_state.set_polarity(wire, 'high')
        wire._write.assert_called_once_with('PCSTATE POLARITY high')
        wire = self.wire(unchanged)
        wire._expect.side_effect = DeviceRejected('ERR PC unavailable')
        with self.assertRaises(DeviceRejected):
            pc_state.set_polarity(wire, 'high')
        wire._write.assert_called_once_with('PCSTATE POLARITY high')
        self.assertEqual(wire._record.call_count, 1)

    def test_legacy_and_new_force_durations_are_explicit(self):
        self.assertEqual(pc_state.force_duration({}), 2000)
        self.assertEqual(pc_state.force_duration({'PC_FORCE_MS': '5000'}), 5000)
        for invalid in ['0', '-1', '50000', '5', '5000ms', 5000, None]:
            with self.subTest(value=invalid), self.assertRaises(RequestError):
                pc_state.force_duration({'PC_FORCE_MS': invalid})


class PcStateTransportTests(unittest.TestCase):
    def setUp(self):
        self.controller = object.__new__(LightSerial)
        self.controller._lock = threading.RLock()
        self.controller._require_session_locked = Mock()
        self.controller._version = Mock(return_value={'TARGET': 'ESP32C6_LIGHT', 'PC_STATE': '1'})
        self.controller._write = Mock()
        self.controller._expect = Mock()
        self.controller._record = Mock(return_value='PCSTATE POLARITY=high STATE=on PWR_LED_LEVEL=1')

    def test_state_read_and_configuration_are_bound_to_current_usb_session(self):
        result = self.controller.pc_state('read', session='current')
        self.assertEqual(result, {'supported': True, 'polarity': 'high', 'state': 'on', 'level': 1})
        self.controller._require_session_locked.assert_called_once_with('current')
        self.controller._require_session_locked.side_effect = RequestError('stale session', 409)
        with self.assertRaises(RequestError):
            self.controller.pc_state('polarity', 'low', session='old')
        self.controller._write.assert_not_called()

    def test_old_firmware_has_no_inferred_state_and_receives_no_new_commands(self):
        self.controller._version.return_value = {'TARGET': 'ESP32C6_LIGHT', 'PC_PULSE': '1'}
        self.assertEqual(self.controller.pc_state('read', session='current'), {'supported': False})
        with self.assertRaises(RequestError):
            self.controller.pc_state('polarity', 'high', session='current')
        self.controller._record.assert_not_called()
        self.controller._write.assert_not_called()


class PcStateHttpTests(unittest.TestCase):
    setUp = http_tests.HttpTest.setUp
    request = http_tests.HttpTest.request

    def test_pc_state_endpoints_require_origin_session_and_exact_fields(self):
        self.assertEqual(self.request('POST', '/api/connect', {'port': 'COM7'})[0], 200)
        session = self.request('GET', '/api/state')[1]['usb_session']
        headers = {'X-Light-USB-Session': session}
        state = {'supported': True, 'polarity': 'high', 'state': 'on', 'level': 1}
        with patch.object(self.serial, 'pc_state', return_value=state) as read:
            self.assertEqual(self.request('POST', '/api/pc/state/read', {}, origin=None, headers=headers)[0], 403)
            self.assertNotEqual(self.request('POST', '/api/pc/state/read', {})[0], 200)
            self.assertEqual(self.request('POST', '/api/pc/state/polarity', {'polarity': 'high', 'extra': 1}, headers=headers)[0], 400)
            read.assert_not_called()
            self.assertEqual(self.request('POST', '/api/pc/state/read', {}, headers=headers), (200, state))
            read.assert_called_once_with('read', session=session)
            read.reset_mock()
            self.assertEqual(self.request('POST', '/api/pc/state/polarity', {'polarity': 'low'}, headers=headers), (200, state))
            read.assert_called_once_with('polarity', 'low', session=session)


if __name__ == '__main__':
    unittest.main()
