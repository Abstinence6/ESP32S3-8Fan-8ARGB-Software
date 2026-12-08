"""USB console transaction framing, no physical controller."""
import unittest
from unittest.mock import patch
from pc_app.light.transport import LightSerial, RequestError
from pc_app.tests.test_light_transport import ControllerWire

class Wire(ControllerWire):
    sync = True
    capability = True
    def write(self, payload):
        command = payload.decode('ascii').strip()
        if command == 'VERSION?':
            self.commands.append(command)
            self.out.append(('FW VERSION=13 TARGET=ESP32C6_LIGHT CONSOLE_SYNC=' + ('1' if self.capability else '0') + '\r\n').encode())
            return len(payload)
        if command.startswith('CONSOLE_SYNC '):
            self.commands.append(command)
            if self.sync:
                self.out.extend([b'CONSOLE_', ('SYNC ' + command.split()[1] + '\r\n').encode()])
            return len(payload)
        if command == 'HELLO':
            self.commands.append(command)
            self.out.extend([b'first\r\n', b'ERR rejected\r\n', b'last\r\n'])
            return len(payload)
        return super().write(payload)

class RawConsoleTest(unittest.TestCase):
    def setUp(self):
        self.wire = Wire()
        self.controller = LightSerial(lambda: [{'device':'COM7','label':'C6'}], lambda _: self.wire, timeout=.02)
        self.controller.connect('COM7')
        self.session = self.controller.state()['session']
        self.wire.commands.clear()
        self.addCleanup(self.controller.disconnect)
    def test_multiline_and_errors_are_returned_with_unique_boundary(self):
        with patch('pc_app.light.transport.token_hex', return_value='0123456789abcdef'):
            self.assertEqual(self.controller.raw_console('HELLO', self.session), {'lines':['first','ERR rejected','last']})
        self.assertEqual(self.wire.commands, ['VERSION?', 'HELLO', 'CONSOLE_SYNC 0123456789abcdef'])
    def test_invalid_and_stale_session_do_not_write(self):
        for value in ('HELLO\nPC FORCE', '', 'HELLO\r', 'é', 'x'*193):
            with self.assertRaises(RequestError): self.controller.raw_console(value, self.session)
        with self.assertRaises(RequestError): self.controller.raw_console('HELLO', 'a'*32)
        self.assertEqual(self.wire.commands, [])
    def test_old_firmware_never_receives_command(self):
        self.wire.capability = False
        with self.assertRaises(RequestError): self.controller.raw_console('HELLO', self.session)
        self.assertEqual(self.wire.commands, ['VERSION?'])
    def test_missing_marker_closes_connection_and_never_replays(self):
        self.wire.sync = False
        with self.assertRaises(RequestError): self.controller.raw_console('HELLO', self.session)
        self.assertTrue(self.wire.closed)
        self.assertEqual(self.wire.commands.count('HELLO'), 1)
        self.assertFalse(self.controller.state()['connected'])
