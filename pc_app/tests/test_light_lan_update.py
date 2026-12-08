"""Paired LAN maintenance with an exclusive socket and independently observed reboot."""
from dataclasses import replace
from ipaddress import IPv4Address
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from pc_app.light import firmware_update as firmware
from pc_app.light.lan import LightLan, Selection
from pc_app.light.transport import RequestError
from pc_app.tests.test_light_lan import ZONES

MAC = '6055f9f72ca2'
IP = '192.168.1.15'
SOURCE = IPv4Address('192.168.1.10')
SELECTION = Selection(IP, MAC, firmware.TARGETS['native_usb'])
CURRENT = firmware.FlashTarget(MAC, 'native_usb', 0x10000, '15', 'a1' * 32, b'\xff' * 8, 20, firmware.WAVESHARE_BOARD)
IMAGE = firmware.Image(b'new application' * 100, 'native_usb', 'b2' * 32, b'\xff' * 8, 21, firmware.WAVESHARE_BOARD)


class Wire:
    authenticated = True
    capabilities = {'LIGHT_CTL': '1', 'LAN_MGMT': '1'}

    def __init__(self, target=CURRENT):
        self.target, self.closed, self.armed = target, False, False
        self.commands = []
        self.port = SimpleNamespace(sock=SimpleNamespace(getsockname=lambda: (str(SOURCE), 44321)))

    def _record(self, command, prefix):
        self.commands.append(command)
        target = self.target
        if command == 'VERSION?':
            return (f'FW VERSION={target.version} TARGET=ESP32C6_LIGHT USB=CDC USB_MAC={target.mac} USB_ELF={target.elf}')
        if command == 'OTA?':
            return (f'OTA READY=1 ARMED={int(self.armed)} TARGET={SELECTION.target} MAX={firmware.MAX_IMAGE} '
                    f'ACTIVE={target.slot} MAP_HEX={target.pin_map.hex()} VERSION={target.release} BOARD={target.board} '
                    f'SECURE=1 IP={IP} PORT=8765 WINDOW_MS={44000 if self.armed else 0}' + (' ARM_MODE=SECURE' if self.armed else ''))
        raise AssertionError(command)

    def _write(self, command):
        self.commands.append(command)
        if command.startswith('OTA ARMSEC '):
            self.armed = True
        elif command == 'OTA DISARM':
            self.armed = False
        else:
            raise AssertionError(command)

    def _expect(self, expected, operation):
        if expected not in ('OK OTA_SECURE_ARMED', 'OK OTA_DISARMED'):
            raise AssertionError(expected)

    def zones(self):
        return ZONES.decode().splitlines()

    def close(self):
        self.closed = True


class LanUpdateTests(unittest.TestCase):
    def setUp(self):
        self.current = Wire()
        self.after = Wire(replace(CURRENT, slot=0x150000, elf=IMAGE.elf, release=IMAGE.release))
        self.opened = Mock(side_effect=lambda selection, cancel, rediscover: (self.after, selection))
        self.owner = LightLan(connect=self.opened, firmware_reconnect_timeout=0)
        self.owner._wire, self.owner._selection = self.current, SELECTION
        self.owner._session, self.owner._cancel = '1' * 32, Event()
        self.device = self.owner.device(self.owner._session)
        self.addCleanup(self.owner.close)
        self.enterContext(patch('pc_app.light.firmware_update.ota_source', return_value=SOURCE))

    def complete(self):
        self.owner._firmware_future.result(timeout=3)
        self.owner.service()

    def test_paired_unsigned_ota_keeps_control_socket_until_upload_and_verifies_exact_build(self):
        from hashlib import sha256
        inspected = self.device.inspect_firmware()
        self.assertTrue(inspected['secure_ota_ready'])
        self.assertFalse(inspected['usb_ready'])
        self.assertFalse(any(command.startswith('OTA ARM') for command in self.current.commands))
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        def send(address, image, signature, window, *, source):
            self.assertEqual((address, image, signature, window, source), (IPv4Address(IP), IMAGE, None, 44000, SOURCE))
            self.assertFalse(self.current.closed)
            entered.set()
            self.assertTrue(release.wait(2))
        self.device.start_ota_update(inspected['offer'], IMAGE, None, send=send)
        self.assertTrue(entered.wait(1))
        self.assertTrue(self.owner.state()['firmware']['active'])
        self.assertIsNone(self.owner.state()['session'])
        count = len(self.current.commands)
        for action in (lambda: self.owner.device('1' * 32), self.owner.disconnect,
                       lambda: self.device.lighting('effect', {'channel': 1, 'effect': 'off'})):
            with self.assertRaises(RequestError):
                action()
        self.owner.service()
        self.owner.set_auto_connect(False)
        self.assertEqual(len(self.current.commands), count)
        release.set()
        self.complete()
        self.assertTrue(self.current.closed)
        state = self.owner.state()
        self.assertEqual((state['firmware']['phase'], state['firmware']['release']), ('complete', 21))
        self.assertNotEqual(state['session'], '1' * 32)
        self.assertEqual([command for command in self.current.commands if command.startswith('OTA ARM')],
                         [f'OTA ARMSEC {len(IMAGE.data)} {sha256(IMAGE.data).hexdigest()}'])
        self.opened.assert_called_once()
        with self.assertRaises(RequestError):
            self.device.require_usb_session('1' * 32)

    def test_changed_identity_image_source_and_consumed_offer_never_arm(self):
        for field, bad in [('elf', CURRENT.elf), ('release', CURRENT.release), ('pin_map', b'\x01' * 8), ('board', ''), ('variant', 'uart')]:
            offer = self.device.inspect_firmware()['offer']
            sender = Mock()
            with self.subTest(field=field), self.assertRaises(RequestError):
                self.device.start_ota_update(offer, replace(IMAGE, **{field: bad}), None, send=sender)
            sender.assert_not_called()
            with self.assertRaises(RequestError):
                self.device.start_ota_update(offer, IMAGE, None, send=sender)
        offer = self.device.inspect_firmware()['offer']
        self.current.port.sock.getsockname = lambda: ('192.168.1.11', 12345)
        with self.assertRaises(RequestError):
            self.device.start_ota_update(offer, IMAGE, None, send=Mock())
        self.assertFalse(any(command.startswith('OTA ARM') for command in self.current.commands))

    def test_lost_upload_ack_does_not_retry_or_report_success(self):
        self.after = Wire(CURRENT)
        sender = Mock(side_effect=OSError('Lost reply'))
        offer = self.device.inspect_firmware()['offer']
        self.device.start_ota_update(offer, IMAGE, None, send=sender)
        self.complete()
        sender.assert_called_once()
        self.assertEqual(self.owner.state()['firmware']['phase'], 'failed')
        self.assertEqual(sum(command.startswith('OTA ARM') for command in self.current.commands), 1)
        self.assertIn('OTA DISARM', self.current.commands)
        self.assertNotEqual(self.owner.state()['session'], '1' * 32)

    def test_wrong_reconnected_board_mac_slot_or_image_is_never_adopted(self):
        for change in ({'mac': '001122334455'}, {'slot': 0x10000}, {'elf': CURRENT.elf}, {'board': ''}):
            with self.subTest(change=change):
                after = Wire(replace(self.after.target, **change))
                self.opened.side_effect = lambda *args: (after, SELECTION)
                offer = self.device.inspect_firmware()['offer']
                self.device.start_ota_update(offer, IMAGE, None, send=Mock())
                self.complete()
                self.assertTrue(after.closed)
                self.assertIsNone(self.owner.state()['session'])
                self.assertFalse(self.owner.state()['auto_connect']['armed'])
                self.assertEqual(self.owner.state()['firmware']['phase'], 'failed')
                # A new explicit fixture session, never automatic mutation replay.
                self.current = Wire()
                self.owner._wire, self.owner._selection, self.owner._session = self.current, SELECTION, '1' * 32
                self.device = self.owner.device('1' * 32)

    def test_secure_endpoint_requires_exact_arm_mode_and_bounded_window(self):
        from pc_app.light.transport import _wire_fields
        status = _wire_fields(self.current._record('OTA?', 'OTA '))
        self.assertEqual(firmware.ota_endpoint(status, secure=True), (IPv4Address(IP), 0))
        self.current.armed = True
        armed = _wire_fields(self.current._record('OTA?', 'OTA '))
        self.assertEqual(firmware.ota_endpoint(armed, armed=True, secure=True), (IPv4Address(IP), 44000))
        for change in ({'ARM_MODE': 'LOCAL'}, {'ARM_MODE': None}, {'WINDOW_MS': '45001'}, {'SECURE': '0'}, {'BOARD': ''}):
            with self.subTest(change=change), self.assertRaises(firmware.FlashRefused):
                firmware.ota_endpoint({**armed, **change}, armed=True, secure=True)
