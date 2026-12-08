"""Headless discovery and PC heartbeat use the real owners, with no hardware/browser."""
import errno
import json
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from unittest.mock import Mock, patch

from pc_app.lan_discovery import LanCandidate
from pc_app.light.connection import UsbIdentity, save_settings
from pc_app.light.lan import LightLan, Selection
from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial, RequestError
from pc_app.tests.test_light_lan import ID, IP, TARGET, ZONES
from pc_app.tests.test_light_transport import ControllerWire


def native(port='COM7', serial='native-C6'):
    return dict(device=port, label='USB JTAG/serial debug unit', vid=0x303A, pid=0x1001, serial_number=serial)


class PresenceWire(ControllerWire):
    def __init__(self, version='FW VERSION=14 SERIAL=8 TARGET=ESP32C6_LIGHT PC_HEARTBEAT=1 PC_TIMEOUT_MS=30000'):
        super().__init__()
        self.version = version
        self.reject_heartbeat = False

    def write(self, payload):
        if payload in (b'VERSION?\n', b'PCHEARTBEAT\n'):
            self.commands.append(payload.decode().strip())
            reply = self.version if payload == b'VERSION?\n' else (
                'ERR heartbeat refused' if self.reject_heartbeat else 'OK PCHEARTBEAT')
            self.out.append((reply + '\r\n').encode())
            return len(payload)
        return super().write(payload)


class LanPresenceWire:
    def __init__(self, *, capable=True):
        self.capabilities = dict(PC_HEARTBEAT='1', PC_TIMEOUT_MS='30000') if capable else {}
        self.commands = []
        self.closed = False
        self.reject_heartbeat = False

    def zones(self):
        self.commands.append('ARGBSTATE?')
        return ZONES.decode().splitlines()

    def _reply(self, command, match):
        self.commands.append(command)
        if self.reject_heartbeat:
            raise OSError('heartbeat reply lost')
        response = ['OK PCHEARTBEAT']
        if command != 'PCHEARTBEAT' or not match(response):
            raise AssertionError(command)
        return response

    def close(self):
        self.closed = True


class FirstUsbDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'usb.json'
        self.ports = [native()]
        self.wire = PresenceWire()
        self.opener = Mock(return_value=self.wire)
        self.owner = LightSerial(lambda: self.ports, self.opener, timeout=.02, connection_settings=self.path)
        self.addCleanup(self.owner.disconnect)

    def test_unique_native_controller_is_identified_before_handshake_and_remembered(self):
        self.ports.insert(0, dict(device='COM2', label='unrelated UART', vid=0x10C4,
                                 pid=0xEA60, serial_number='adapter'))
        self.assertTrue(self.owner.service_auto_connect())
        self.opener.assert_called_once_with('COM7')
        self.assertEqual(self.wire.commands, ['VERSION?', 'PING', 'ARGBSTATE?'])
        self.assertIsNotNone(self.owner.usb_rgb_session())
        self.assertEqual(json.loads(self.path.read_text())['usb'], vars(UsbIdentity.from_record(native())))

    def test_wrong_firmware_receives_only_the_read_only_identity_query(self):
        self.wire.version = 'FW VERSION=14 SERIAL=8 TARGET=ESP32S3_FULL PC_HEARTBEAT=1 PC_TIMEOUT_MS=30000'
        self.assertFalse(self.owner.service_auto_connect())
        self.assertEqual(self.wire.commands, ['VERSION?'])
        self.assertTrue(self.wire.closed)
        self.assertFalse(self.path.exists())
        self.assertTrue(self.owner.automatic_connection_policy()['lan_allowed'])
        for _ in range(3):
            self.owner._auto_scan_at = 0
            self.assertFalse(self.owner.service_auto_connect())
            self.assertTrue(self.owner.automatic_connection_policy()['lan_allowed'])
        self.opener.assert_called_once()  # Failed identity is not repeatedly probed.

    def test_unconfirmed_identity_replies_do_not_authorize_lan_fallback(self):
        for version in ('FW VERSION=14 SERIAL=8',
                        'FW VERSION=14 SERIAL=8 TARGET=',
                        'FW VERSION=unknown SERIAL=8 TARGET=ESP32S3_FULL',
                        'FW VERSION=14 SERIAL=unknown TARGET=ESP32S3_FULL',
                        'FW VERSION=14 TARGET=ESP32S3_FULL',
                        'FW VERSION=14 SERIAL=8 TARGET=ESP32S3=FULL',
                        'FW VERSION=14 SERIAL=8 TARGET=ESP32S3_FULL TARGET=ESP32C6_LIGHT',
                        'FW VERSION=14 SERIAL=7 TARGET=ESP32C6_LIGHT',
                        'ERR unknown command', ''):
            with self.subTest(version=version):
                wire = PresenceWire(version)
                opener = Mock(return_value=wire)
                owner = LightSerial(lambda: self.ports, opener, timeout=.02)
                self.addCleanup(owner.disconnect)
                self.assertFalse(owner.service_auto_connect())
                self.assertFalse(owner.automatic_connection_policy()['lan_allowed'])
                self.assertTrue(wire.closed)
                owner._auto_scan_at = 0
                self.assertFalse(owner.service_auto_connect())
                self.assertFalse(owner.automatic_connection_policy()['lan_allowed'])
                self.assertEqual(wire.commands, ['VERSION?'])
                opener.assert_called_once_with('COM7')

    def test_busy_native_port_keeps_usb_priority_after_bounded_retries(self):
        self.opener.side_effect = OSError(errno.EBUSY, 'port busy')
        for _ in range(4):
            self.owner._auto_scan_at = 0
            self.assertFalse(self.owner.service_auto_connect())
            self.assertFalse(self.owner.automatic_connection_policy()['lan_allowed'])
        self.assertEqual(self.opener.call_count, 3)
        self.assertEqual(self.wire.commands, [])

    def test_foreign_reply_does_not_describe_a_replacement_usb_identity(self):
        self.wire.version = 'FW VERSION=14 SERIAL=8 TARGET=ESP32S3_FULL'
        original_write = self.wire.write

        def replace_after_reply(payload):
            count = original_write(payload)
            if payload == b'VERSION?\n':
                self.ports = [native(serial='replacement')]
            return count

        with patch.object(self.wire, 'write', side_effect=replace_after_reply):
            self.assertFalse(self.owner.service_auto_connect())
        self.assertFalse(self.owner.automatic_connection_policy()['lan_allowed'])
        self.assertEqual(self.wire.commands, ['VERSION?'])
        self.assertTrue(self.wire.closed)

    def test_foreign_rejection_is_rechecked_after_usb_inventory_changes(self):
        for change in ('unplug', 'port', 'identity', 'second_native', 'duplicate_path'):
            with self.subTest(change=change):
                ports = [native()]
                foreign = PresenceWire('FW VERSION=14 SERIAL=8 TARGET=ESP32S3_FULL')
                light = PresenceWire()
                opener = Mock(side_effect=[foreign, light])
                owner = LightSerial(lambda current=ports: current, opener, timeout=.02)
                self.addCleanup(owner.disconnect)
                self.assertFalse(owner.service_auto_connect())
                self.assertTrue(owner.automatic_connection_policy()['lan_allowed'])
                if change in ('unplug', 'second_native', 'duplicate_path'):
                    ports[:] = ([] if change == 'unplug' else
                                [native(), native('COM8', 'other')] if change == 'second_native' else
                                [native(), dict(device='COM7', label='duplicate path')])
                    owner._auto_scan_at = 0
                    self.assertFalse(owner.service_auto_connect())
                    self.assertEqual(owner.automatic_connection_policy()['lan_allowed'], change == 'unplug')
                    opener.assert_called_once_with('COM7')
                target = native('COM22') if change == 'port' else native(serial='replacement') if change == 'identity' else native()
                ports[:] = [target]
                owner._auto_scan_at = 0
                self.assertTrue(owner.service_auto_connect())
                self.assertEqual(opener.call_count, 2)
                self.assertEqual(opener.call_args.args, (target['device'],))
                self.assertEqual(foreign.commands, ['VERSION?'])
                self.assertEqual(light.commands, ['VERSION?', 'PING', 'ARGBSTATE?'])
                self.assertIsNotNone(owner.usb_rgb_session())
                self.assertFalse(owner.automatic_connection_policy()['lan_allowed'])

    def test_foreign_rejection_does_not_bypass_scan_failure_or_maintenance(self):
        self.wire.version = 'FW VERSION=14 SERIAL=8 TARGET=ESP32S3_FULL'
        self.assertFalse(self.owner.service_auto_connect())
        self.assertTrue(self.owner.automatic_connection_policy()['lan_allowed'])
        with patch.object(self.owner, '_enumerate_ports', side_effect=OSError('inventory unavailable')):
            self.owner._auto_scan_at = 0
            self.assertFalse(self.owner.service_auto_connect())
            self.assertFalse(self.owner.automatic_connection_policy()['lan_allowed'])
        self.owner._auto_scan_at = 0
        self.assertFalse(self.owner.service_auto_connect())
        self.assertTrue(self.owner.automatic_connection_policy()['lan_allowed'])
        self.owner._firmware['active'] = True
        self.assertFalse(self.owner.automatic_connection_policy()['lan_allowed'])
        self.assertFalse(self.owner.service_auto_connect())
        self.owner._firmware['active'] = False
        self.owner._auto_requires_manual = True
        self.owner.set_auto_connect(True)
        self.assertFalse(self.owner.automatic_connection_policy()['lan_allowed'])
        self.assertFalse(self.owner.service_auto_connect())
        self.opener.assert_called_once_with('COM7')

    def test_uncertain_port_close_prevents_foreign_target_lan_fallback(self):
        self.wire.version = 'FW VERSION=14 SERIAL=8 TARGET=ESP32S3_FULL'
        with patch.object(self.wire, 'close', side_effect=OSError('close failed')):
            self.assertFalse(self.owner.service_auto_connect())
        self.assertFalse(self.owner.automatic_connection_policy()['armed'])
        self.assertFalse(self.owner.automatic_connection_policy()['lan_allowed'])

    def test_rearming_rechecks_foreign_usb_and_manual_choice_keeps_its_handshake(self):
        for manual in (False, True):
            with self.subTest(manual=manual):
                foreign = PresenceWire('FW VERSION=14 SERIAL=8 TARGET=ESP32S3_FULL')
                chosen = PresenceWire()
                opener = Mock(side_effect=[foreign, chosen])
                owner = LightSerial(lambda: self.ports, opener, timeout=.02)
                self.addCleanup(owner.disconnect)
                self.assertFalse(owner.service_auto_connect())
                self.assertTrue(owner.automatic_connection_policy()['lan_allowed'])
                owner.disconnect()
                self.assertFalse(owner.automatic_connection_policy()['lan_allowed'])
                if manual:
                    owner.connect('COM7')
                else:
                    owner.set_auto_connect(False)
                    self.assertFalse(owner.automatic_connection_policy()['lan_allowed'])
                    owner.set_auto_connect(True)
                    self.assertFalse(owner.automatic_connection_policy()['lan_allowed'])
                    self.assertTrue(owner.service_auto_connect())
                self.assertEqual(opener.call_count, 2)
                self.assertEqual(chosen.commands, ([] if manual else ['VERSION?']) + ['PING', 'ARGBSTATE?'])

    def test_ambiguous_native_ports_require_selection_and_generic_bridges_are_not_probed(self):
        for ports in ([native(), native('COM8', 'other-C6')], [native(), native('COM8')],
                      [dict(device='COM2', label='ESP32 UART', vid=0x10C4, pid=0xEA60, serial_number='adapter')],
                      [native(serial='5&16e6d554&0&4')]):
            with self.subTest(ports=ports):
                self.ports = ports
                self.owner._auto_scan_at = 0
                self.assertFalse(self.owner.service_auto_connect())
                self.opener.assert_not_called()
                self.assertEqual(self.owner.state()['auto_connect']['ambiguous'], len(ports) > 1)

    def test_manual_disconnect_and_disabled_preference_fence_first_use_discovery(self):
        self.owner.disconnect()
        self.assertFalse(self.owner.service_auto_connect())
        self.owner.set_auto_connect(False)
        self.assertFalse(self.owner.service_auto_connect())
        self.opener.assert_not_called()
        self.owner.set_auto_connect(True)
        self.assertTrue(self.owner.service_auto_connect())

    def test_inventory_failure_does_not_authorize_a_lan_fallback(self):
        self.owner._enumerate_ports = Mock(side_effect=OSError('inventory unavailable'))
        self.assertFalse(self.owner.service_auto_connect())
        self.assertFalse(self.owner.automatic_connection_policy()['lan_allowed'])
        self.opener.assert_not_called()

    def test_com_path_replacement_before_version_is_rejected_without_a_command(self):
        def replace(_port):
            self.ports = [native(serial='replacement')]
            return self.wire
        self.opener.side_effect = replace
        self.assertFalse(self.owner.service_auto_connect())
        self.assertEqual(self.wire.commands, [])
        self.assertTrue(self.wire.closed)

    def test_unverifiable_manual_usb_selection_is_not_replaced_by_a_native_candidate(self):
        self.ports = [dict(device='COM3', label='USB UART'), native()]
        self.owner.connect('COM3')
        original = self.owner.usb_rgb_session()
        self.assertFalse(self.owner.service_auto_connect())
        self.assertEqual(self.owner.usb_rgb_session(), original)
        self.assertFalse(self.wire.closed)
        self.opener.assert_called_once_with('COM3')
        self.assertEqual(self.wire.commands, ['PING', 'ARGBSTATE?'])


class UsbHeartbeatTests(unittest.TestCase):
    def owner(self, version=None):
        wire = PresenceWire() if version is None else PresenceWire(version)
        owner = LightSerial(lambda: [native()], lambda _: wire, timeout=.02)
        owner.connect('COM7')
        self.addCleanup(owner.disconnect)
        return owner, wire

    def test_headless_http_owner_sends_only_capability_gated_heartbeats_at_five_second_cadence(self):
        owner, wire = self.owner()
        with create_server(owner, port=0) as server, patch('pc_app.light.transport.time.monotonic', return_value=100) as clock:
            owner._heartbeat_at = 0
            owner._auto_scan_at = 1000
            server.service_actions()  # No browser request and no UI state polling.
            self.assertEqual(wire.commands[-2:], ['VERSION?', 'PCHEARTBEAT'])
            clock.return_value = 104.99
            server.service_actions()
            self.assertEqual(wire.commands.count('PCHEARTBEAT'), 1)
            clock.return_value = 105
            server.service_actions()
            self.assertEqual(wire.commands.count('PCHEARTBEAT'), 2)
            self.assertEqual(wire.commands.count('VERSION?'), 1)
            owner._firmware['active'] = True
            clock.return_value = 110
            server.service_actions()
            self.assertEqual(wire.commands.count('PCHEARTBEAT'), 2)
            owner._firmware['active'] = False

    def test_legacy_or_incomplete_capabilities_never_emit_a_new_command(self):
        for version in ('FW VERSION=7 SERIAL=8',
                        'FW VERSION=14 SERIAL=8 TARGET=ESP32C6_LIGHT PC_HEARTBEAT=1',
                        'FW VERSION=14 SERIAL=8 TARGET=ESP32C6_LIGHT PC_HEARTBEAT=1 PC_TIMEOUT_MS=0'):
            with self.subTest(version=version):
                owner, wire = self.owner(version)
                for _ in range(2):
                    owner._heartbeat_at = 0
                    owner.service_heartbeat()
                self.assertEqual(wire.commands, ['PING', 'ARGBSTATE?', 'VERSION?'])

    def test_rejected_heartbeat_drops_session_and_is_not_replayed(self):
        owner, wire = self.owner()
        old_session = owner.usb_rgb_session()
        wire.reject_heartbeat = True
        owner._heartbeat_at = 0
        owner.service_heartbeat()
        self.assertTrue(wire.closed)
        self.assertIsNone(owner.usb_rgb_session())
        owner.service_heartbeat()
        self.assertEqual(wire.commands.count('PCHEARTBEAT'), 1)
        with self.assertRaises(RequestError):
            owner.require_usb_session(old_session)


class LanAutoDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.candidates = [LanCandidate(ID, IP, TARGET)]
        self.wire = LanPresenceWire()
        self.connect = Mock(side_effect=lambda selected, _cancel, _rediscover: (self.wire, selected))
        self.discover = Mock(side_effect=lambda _: self.candidates)
        self.usb_open = Mock()
        self.ports = []

    def server(self, *, lan=None, usb=None):
        if lan is None:
            lan = LightLan(connect=self.connect, discover=self.discover,
                           connection_settings=self.directory / 'lan-connection.json')
        if usb is None:
            usb = LightSerial(lambda: self.ports, self.usb_open,
                              connection_settings=self.directory / 'usb-connection.json')
        server = self.enterContext(create_server(usb, port=0, lan=lan, auto_discovery=True))
        self.addCleanup(usb.disconnect)
        return server

    def await_condition(self, server, predicate):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            server.service_actions()
            if predicate():
                return
            time.sleep(.005)
        self.fail('Automatic LAN owner did not reach the expected state.')

    def request(self, server, path, body):
        # handle_request() runs only this HTTP action, keeping service_actions()
        # in the test's owner loop instead of introducing a second serial owner.
        thread = Thread(target=server.handle_request)
        thread.start()
        connection = HTTPConnection(*server.server_address, timeout=2)
        try:
            connection.request('POST', path, json.dumps(body),
                               {'Origin': server.origin, 'Content-Type': 'application/json'})
            response = connection.getresponse()
            return response.status, json.load(response)
        finally:
            connection.close()
            thread.join(3)
            self.assertFalse(thread.is_alive())

    def test_unique_advertised_controller_connects_headlessly_and_persists_verified_identity(self):
        server = self.server()
        self.await_condition(server, lambda: server.lan.state()['session'])
        selection = Selection(IP, ID, TARGET)
        self.assertEqual(self.connect.call_args.args[::2], (selection, False))
        self.assertEqual(server.lan.state()['remembered_identity'], vars(selection))
        self.assertEqual(json.loads((self.directory / 'lan-connection.json').read_text()), vars(selection))
        self.assertEqual(self.wire.commands, ['ARGBSTATE?', 'PCHEARTBEAT'])
        self.usb_open.assert_not_called()

    def test_confirmed_foreign_native_usb_allows_headless_lan_fallback(self):
        self.ports = [native()]
        foreign = PresenceWire('FW VERSION=14 SERIAL=8 TARGET=ESP32S3_FULL')
        self.usb_open.return_value = foreign
        server = self.server()
        self.await_condition(server, lambda: server.lan.state()['session'])
        self.usb_open.assert_called_once_with('COM7')
        self.assertEqual(foreign.commands, ['VERSION?'])
        self.assertTrue(foreign.closed)
        self.assertIsNone(server.controller.usb_rgb_session())
        self.assertFalse((self.directory / 'usb-connection.json').exists())
        self.assertEqual(server.lan.state()['remembered_identity'], vars(Selection(IP, ID, TARGET)))

    def test_multiple_advertised_identities_never_choose_an_arbitrary_controller(self):
        self.candidates.append(LanCandidate('001122334455', '192.168.1.99', TARGET))
        server = self.server()
        self.await_condition(server, lambda: server.lan.state()['auto_connect']['ambiguous'])
        self.connect.assert_not_called()
        self.assertFalse(server.lan.reserved)
        self.assertFalse((self.directory / 'lan-connection.json').exists())

    def test_generic_preference_and_manual_lan_disconnect_gate_both_transports(self):
        server = self.server()
        self.await_condition(server, lambda: server.lan.state()['session'])
        old = server.lan.state()['session']
        self.assertEqual(self.request(server, '/api/auto-connect', {'enabled': False})[0], 200)
        self.assertFalse(server.controller.automatic_connection_policy()['enabled'])
        self.assertFalse(server.lan.state()['auto_connect']['armed'])
        self.assertEqual(server.lan.state()['session'], old)  # Preference does not disconnect a live session.
        self.assertEqual(self.request(server, '/api/auto-connect', {'enabled': True})[0], 200)
        self.assertEqual(self.request(server, '/api/lan/disconnect', {})[0], 200)
        self.ports = [native()]
        server.controller._auto_scan_at = 0
        server.service_actions()
        server.service_actions()
        self.assertIsNone(server.lan.state()['session'])
        self.assertFalse(server.controller.automatic_connection_policy()['armed'])
        self.usb_open.assert_not_called()
        self.connect.assert_called_once()
        self.ports = []
        self.wire = LanPresenceWire()
        self.assertEqual(self.request(server, '/api/auto-connect', {'enabled': True})[0], 200)
        self.await_condition(server, lambda: server.lan.state()['session'])
        self.assertNotEqual(server.lan.state()['session'], old)
        self.assertEqual(self.connect.call_count, 2)

    def test_failed_identity_is_not_saved_or_exposed_as_a_remembered_target(self):
        self.connect.side_effect = ValueError('HELLO identity mismatch')
        server = self.server()
        self.await_condition(server, lambda: server.lan.state()['error'])
        self.assertIsNone(server.lan.state()['session'])
        self.assertIsNone(server.lan.state()['remembered_identity'])
        self.assertFalse((self.directory / 'lan-connection.json').exists())
        self.connect.assert_called_once()

    def test_remembered_lan_identity_is_reverified_without_selecting_another_advertisement(self):
        first = self.server()
        self.await_condition(first, lambda: first.lan.state()['session'])
        first.lan.disconnect()
        self.connect.reset_mock()
        self.discover.reset_mock()
        self.candidates.append(LanCandidate('001122334455', '192.168.1.99', TARGET))
        second = self.server()
        self.assertEqual(second.lan.state()['remembered_identity'], vars(Selection(IP, ID, TARGET)))
        self.await_condition(second, lambda: second.lan.state()['session'])
        self.assertEqual(self.connect.call_args.args[::2], (Selection(IP, ID, TARGET), True))
        self.discover.assert_not_called()

    def test_remembered_manual_selection_needs_no_new_discovery_but_still_reverifies_identity(self):
        first = self.server()
        self.await_condition(first, lambda: first.lan.state()['session'])
        first.lan.disconnect()
        second = self.server()
        second.lan.set_auto_connect(False)
        self.assertEqual(second.lan.state()['candidates'], [])
        chosen = second.lan.validate_selection(IP, ID, TARGET)
        self.assertEqual(chosen, Selection(IP, ID, TARGET))
        for changed in (('192.168.1.99', ID, TARGET), (IP, '001122334455', TARGET),
                        (IP, ID, TARGET.replace('CDC', 'UART'))):
            with self.subTest(changed=changed), self.assertRaises(RequestError):
                second.lan.validate_selection(*changed)
        self.assertEqual(second.lan.validate_selection(IP, None, None), Selection(IP, None, None))
        # A saved choice authorizes an identity-bound attempt, never a session
        # without the existing HELLO/VERSION verification in _open().
        from pc_app.light.lan import _connect
        cancelled = Event()
        with patch('pc_app.light.lan._open', side_effect=ValueError('wire identity mismatch')) as verify:
            with self.assertRaises(ValueError):
                _connect(chosen, cancelled, False)
            verify.assert_called_once_with(chosen, cancelled)

    def test_usb_priority_manual_pause_disabled_preference_and_maintenance_block_lan_discovery(self):
        for mode in ('remembered_usb', 'native_usb', 'manual_pause', 'disabled', 'maintenance'):
            with self.subTest(mode=mode):
                path = self.directory / f'{mode}.json'
                self.ports = [native()] if mode in ('remembered_usb', 'native_usb') else []
                if mode == 'remembered_usb':
                    save_settings(path, True, UsbIdentity.from_record(native()))
                usb = LightSerial(lambda: self.ports, lambda _: PresenceWire(), connection_settings=path)
                if mode == 'manual_pause':
                    usb.disconnect()
                elif mode == 'disabled':
                    usb.set_auto_connect(False)
                elif mode == 'maintenance':
                    usb._auto_requires_manual = True
                lan = LightLan(connect=self.connect, discover=self.discover)
                server = self.server(usb=usb, lan=lan)
                server.service_actions()
                server.service_actions()
                self.discover.assert_not_called()
                self.connect.assert_not_called()

    def test_lan_heartbeat_has_a_five_second_cadence_and_clears_a_lost_session(self):
        server = self.server()
        self.await_condition(server, lambda: server.lan.state()['session'])
        old = server.lan.state()['session']
        with patch('pc_app.light.lan.time.monotonic', return_value=100) as clock:
            server.lan._poll_at = 1000
            server.lan._heartbeat_at = 100
            server.lan.service()
            before = self.wire.commands.count('PCHEARTBEAT')
            clock.return_value = 104.99
            server.lan.service()
            self.assertEqual(self.wire.commands.count('PCHEARTBEAT'), before)
            clock.return_value = 105
            self.wire.reject_heartbeat = True
            server.lan.service()
            self.assertEqual(self.wire.commands.count('PCHEARTBEAT'), before + 1)
            self.assertTrue(self.wire.closed)
            self.assertIsNone(server.lan.state()['session'])
            server.lan.service()
            self.assertEqual(self.wire.commands.count('PCHEARTBEAT'), before + 1)
            with self.assertRaises(RequestError):
                server.lan.apply(old, 1, 'power', False)

    def test_legacy_lan_and_disabled_reconnect_never_send_new_commands(self):
        self.wire = LanPresenceWire(capable=False)
        server = self.server()
        self.await_condition(server, lambda: server.lan.state()['session'])
        server.lan._heartbeat_at = 0
        server.lan.service()
        self.assertEqual(self.wire.commands, ['ARGBSTATE?'])
        server.lan.set_auto_connect(False)
        server.lan._lost()
        server.lan._retry_at = 0
        server.service_actions()
        self.connect.assert_called_once()


class GuardedForcePowerTests(unittest.TestCase):
    def test_new_force_off_uses_confirmed_state_and_five_seconds_without_retries(self):
        owner = LightSerial(lambda: [], Mock())
        owner._require_session_locked = Mock()
        owner._version = Mock(return_value=dict(TARGET='ESP32C6_LIGHT', PC_PULSE='1', PC_STATE='1', PC_FORCE_MS='5000'))
        owner._write = Mock()
        owner._expect = Mock()
        with patch('pc_app.light.gpio.read_pins', return_value={'pending': False, 'pc_effective': [18, 23]}), \
                patch('pc_app.light.pc_state.read_state') as state:
            for current in ('unknown', 'off'):
                state.return_value = dict(state=current)
                with self.assertRaises(RequestError):
                    owner.pc_power_pulse('force', 'session')
                owner._write.assert_not_called()
            state.return_value = dict(state='on')
            self.assertEqual(owner.pc_power_pulse('force', 'session'), {'accepted': True, 'milliseconds': 5000})
            owner._write.assert_called_once_with('PC FORCE')
            owner._write.reset_mock()
            owner._expect.side_effect = OSError('ACK lost')
            with self.assertRaises(RequestError):
                owner.pc_power_pulse('force', 'session')
            owner._write.assert_called_once_with('PC FORCE')


if __name__ == '__main__':
    unittest.main()
