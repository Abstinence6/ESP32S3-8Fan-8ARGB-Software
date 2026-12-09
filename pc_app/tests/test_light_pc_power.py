import threading
import unittest
from typing import Any
from unittest.mock import Mock, patch
from pc_app.light.transport import LightSerial, RequestError
from pc_app.tests.test_light_http import HttpTest

class PowerPulseTests(unittest.TestCase):
    def setUp(self):
        self.c: Any = object.__new__(LightSerial)
        self.c._lock = threading.RLock()
        self.c._require_session_locked = Mock()
        self.c._version = Mock(return_value={'TARGET':'ESP32C6_LIGHT','PC_PULSE':'1'})
        self.c._write = Mock()
        self.c._expect = Mock()
    def test_confirmed_power_commands_are_scoped_and_not_retried(self):
        with patch('pc_app.light.gpio.read_pins', return_value={'pending':False, 'pc_effective':[18,23]}):
            self.assertEqual(self.c.pc_power_pulse('press','session')['milliseconds'],500)
            self.c._write.assert_called_once_with('PC PRESS')
            self.c._write.reset_mock()
            self.assertEqual(self.c.pc_power_pulse('force','session')['milliseconds'],2000)
            self.c._write.assert_called_once_with('PC FORCE')
    def test_unconfigured_pending_and_old_firmware_never_write(self):
        with patch('pc_app.light.gpio.read_pins', return_value={'pending':True, 'pc_effective':[18,23]}):
            with self.assertRaises(RequestError): self.c.pc_power_pulse('press','session')
        with patch('pc_app.light.gpio.read_pins', return_value={'pending':False, 'pc_effective':[-1,23]}):
            with self.assertRaises(RequestError): self.c.pc_power_pulse('press','session')
        self.c._version.return_value={'TARGET':'ESP32C6_LIGHT'}
        with self.assertRaises(RequestError): self.c.pc_power_pulse('press','session')
        self.c._write.assert_not_called()
    def test_stale_usb_session_never_writes(self):
        self.c._require_session_locked.side_effect=RequestError('stale',409)
        with self.assertRaises(RequestError): self.c.pc_power_pulse('press','old')
        self.c._write.assert_not_called()

class PowerHttpTests(HttpTest):
    def test_usb_session_and_confirmation_are_required(self):
        self.assertEqual(self.request('POST', '/api/connect', {'port':'COM7'})[0], 200)
        session = self.request('GET', '/api/state')[1]['usb_session']
        headers = {'X-Light-USB-Session': session}
        with patch.object(self.serial, 'pc_power_pulse', return_value={'accepted':True}) as pulse:
            self.assertEqual(self.request('POST','/api/pc-power',{'action':'press','confirm':True},
                                          origin=None, headers=headers, headers_only=True)[0],403)
            self.assertNotEqual(self.request('POST','/api/pc-power',{'action':'press','confirm':True})[0],200)
            self.assertEqual(self.request('POST','/api/pc-power',{'action':'press','confirm':False},headers=headers)[0],400)
            pulse.assert_not_called()
            self.assertEqual(self.request('POST','/api/pc-power',{'action':'press','confirm':True},headers=headers)[0],200)
            pulse.assert_called_once_with('press',session)

if __name__=='__main__': unittest.main()
