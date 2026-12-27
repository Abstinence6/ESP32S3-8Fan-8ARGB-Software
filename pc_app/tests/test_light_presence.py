"""Presence policy, queued OS reports and pairing on the actual USB owner."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pc_app.light.lan_security import PairingStore, key_id
from pc_app.light.presence import heartbeat_seconds, validate_policy
from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial, RequestError
from pc_app.tests.test_light_transport import ControllerWire

ID = '02a1b203dcfe'
TARGET = 'FANARGB-OTA-V1:ESP32C6-LIGHT-CDC'
DEFAULT = dict(enabled=True, timeout_ms=30000, startup='standalone', host_events=True, restore_stream=True)


class PresenceWire(ControllerWire):
    def __init__(self):
        super().__init__()
        self.policy = DEFAULT.copy()
        self.ignore_policy = False
        self.key = None
        self.drop_pair_ack = False

    def write(self, payload):
        command = payload.decode().strip()
        reply = None
        if command == 'VERSION?':
            reply = f'FW VERSION=21 SERIAL=8 TARGET=ESP32C6_LIGHT USB=CDC USB_MAC={ID} PC_HEARTBEAT=1 PC_TIMEOUT_MS=30000 PC_POLICY=1 HOST_STATE=1 LAN_AUTH=1'
            if 'source' in self.policy:
                reply += ' PC_PROBE=1'
        elif command in ('PCPOLICY?', 'PCPOLICY GET2'):
            p = self.policy
            reply = (f"PCPOLICY ENABLED={int(p['enabled'])} TIMEOUT_MS={p['timeout_ms']} "
                     f"STARTUP={p['startup'].upper()} HOST_EVENTS={int(p['host_events'])} RESTORE_STREAM={int(p['restore_stream'])}")
            if command == 'PCPOLICY GET2':
                reply += f" SOURCE={p['source']} IPV4={p['address']}"
        elif command.startswith('PCPOLICY SET2 '):
            _, _, enabled, timeout, wait, events, restore, source, address = command.split()
            self.policy.update(source=int(source), address=int(address), timeout_ms=int(timeout),
                               enabled=enabled == '1', startup='wait' if wait == '1' else 'standalone',
                               host_events=events == '1', restore_stream=restore == '1')
            reply = 'OK PCPOLICY_SAVED'
        elif command.startswith('PCPOLICY SET '):
            enabled, timeout, startup, events, restore = map(int, command.split()[2:])
            if not self.ignore_policy:
                self.policy = dict(enabled=bool(enabled), timeout_ms=timeout, startup='wait' if startup else 'standalone',
                                   host_events=bool(events), restore_stream=bool(restore))
            reply = 'OK PCPOLICY_SAVED'
        elif command.startswith('PCHOST '):
            reply = 'OK PCHOST'
        elif command == 'PCHEARTBEAT':
            reply = 'OK PCHEARTBEAT'
        elif command == 'LANAUTH?':
            reply = 'LANAUTH V=1 PAIRED=' + ('1 KEY_ID=' + key_id(self.key) if self.key else '0 KEY_ID=-')
        elif command.startswith('LANAUTH SET '):
            self.key = bytes.fromhex(command.split()[2])
            self.commands.append(command)
            if not self.drop_pair_ack:
                self.out.append(('OK LANAUTH KEY_ID=' + key_id(self.key) + '\r\n').encode())
            return len(payload)
        if reply is None:
            return super().write(payload)
        self.commands.append(command)
        self.out.append((reply + '\r\n').encode())
        return len(payload)


class PresenceTest(unittest.TestCase):
    def setUp(self):
        self.wire = PresenceWire()
        self.serial = LightSerial(lambda: [dict(device='COM7', label='C6')], lambda _: self.wire, timeout=.02)
        self.serial.connect('COM7')
        self.addCleanup(self.serial.disconnect)
        self.session = self.serial.usb_rgb_session()
        self.wire.commands.clear()

    def test_usb_frame_maximum_and_interleaved_pages(self):
        with self.assertRaises(RequestError):
            self.serial.output_frame(session=self.session)
        self.assertEqual(self.wire.commands, [])
        self.serial._capabilities = {'LED_FRAME': '1'}
        raw = bytes.fromhex('00' + ('aaa0' + '123456'*170)*8)
        stale = False
        def write(payload):
            command, token, offset = payload.decode().split()
            self.assertEqual(command, 'LEDFRAME?')
            start = int(offset)
            self.assertEqual(token, '7' if start else '0')
            seq = 8 if stale and start else 7
            line = f'LEDFRAME {seq} {start} {len(raw)} {raw[start:start+480].hex()}'
            self.wire.out.append((line + '\r\n').encode())
            return len(payload)
        self.wire.write = write
        result = self.serial.output_frame(session=self.session)
        self.assertEqual(result['channels'], [dict(ring=160, rgb='341256'*170)] * 8)
        stale = True
        with self.assertRaises(RequestError):
            self.serial.output_frame(session=self.session)

    def test_policy_is_whole_validated_and_ack_requires_matching_readback(self):
        self.assertEqual(self.serial.presence(session=self.session), dict(supported=True, policy=DEFAULT))
        for value in (dict(DEFAULT, timeout_ms=5001), dict(DEFAULT, timeout_ms=True), dict(DEFAULT, enabled=1),
                      dict(DEFAULT, timeout_ms=4999), dict(DEFAULT, timeout_ms=601000), {'enabled': True}):
            before = list(self.wire.commands)
            with self.assertRaises(RequestError):
                self.serial.presence('set', value, session=self.session)
            self.assertEqual(self.wire.commands, before)
        policy = dict(DEFAULT, timeout_ms=6000, startup='wait', restore_stream=False)
        result = self.serial.presence('set', policy, session=self.session)
        self.assertEqual(result['policy'], policy)
        self.assertEqual(self.wire.commands[-3:], ['PCPOLICY?', 'PCPOLICY SET 1 6000 1 1 0', 'PCPOLICY?'])
        self.wire.ignore_policy = True
        with self.assertRaisesRegex(RequestError, 'did not confirm'):
            self.serial.presence('set', DEFAULT, session=self.session)
        self.assertEqual(self.wire.policy, policy)

    def test_sources_require_capability_private_address_and_exact_usb_readback(self):
        policy = dict(DEFAULT, source='usb_or_ping', ip='192.168.1.42')
        with self.assertRaises(RequestError):
            self.serial.presence('set', policy, session=self.session)
        self.assertNotIn('PCPOLICY GET2', self.wire.commands)
        self.wire.policy.update(source=0, address=0)
        for invalid in (dict(policy, source='other'), dict(policy, ip='8.8.8.8'), dict(policy, ip='127.0.0.1'),
                        dict(policy, ip='192.168.1.444'), dict(policy, ip=''), dict(policy, source='usb')):
            with self.assertRaises(RequestError):
                self.serial.presence('set', invalid, session=self.session)
        self.assertFalse(any('PCPOLICY SET' in c for c in self.wire.commands))
        self.assertEqual(self.serial.presence('set', policy, session=self.session)['policy'], policy)
        self.assertEqual(self.wire.commands[-3:], ['PCPOLICY GET2', 'PCPOLICY SET2 1 30000 0 1 1 3 3232235818', 'PCPOLICY GET2'])
        self.serial.presence('set', policy, session=self.session)
        self.assertEqual(sum('PCPOLICY SET' in c for c in self.wire.commands), 1)

    def test_heartbeat_sends_observed_host_first_and_uses_policy_cadence(self):
        self.wire.policy['timeout_ms'] = 6000
        self.serial._heartbeat_at = 0
        with patch('pc_app.light.transport.time.monotonic', return_value=100):
            self.serial.service_heartbeat()
        self.assertEqual(self.wire.commands, ['VERSION?', 'PCPOLICY?', 'PCHOST AWAKE', 'PCHEARTBEAT'])
        self.assertEqual(self.serial._heartbeat_at, 102)
        self.wire.commands.clear()
        self.serial.observe_host('SUSPEND')
        with patch('pc_app.light.transport.time.monotonic', return_value=101):
            self.serial.service_heartbeat()
        self.assertEqual(self.wire.commands, ['PCHOST SUSPEND', 'PCHEARTBEAT'])
        self.wire.commands.clear()
        self.serial.observe_host('AWAKE')
        with patch('pc_app.light.transport.time.monotonic', return_value=102):
            self.serial.service_heartbeat()
        self.assertEqual(self.wire.commands, ['PCHOST AWAKE', 'PCHEARTBEAT'])
        self.assertNotIn('PING', self.wire.commands)
        self.assertEqual(heartbeat_seconds(5000), 5 / 3)
        self.assertEqual(heartbeat_seconds(600000), 5)

    def test_queue_does_no_wire_io_and_stale_session_never_writes(self):
        with create_server(self.serial, port=0) as server:
            server.queue_host_event('SUSPEND', {'source': 'windows', 'event': 'suspend', 'native_flags': 4})
            self.assertEqual(self.wire.commands, [])
            server._drain_host_events()
            self.assertEqual(server._host_status, dict(state='SUSPEND', source='windows', event='suspend'))
            self.assertEqual(self.wire.commands, [])
            self.assertEqual(self.serial._host_state, 'SUSPEND')
            with self.assertRaises(RequestError):
                self.serial.presence('set', DEFAULT, session='0' * 32)
            self.assertEqual(self.wire.commands, [])

    def test_pairing_persists_before_write_and_lost_ack_is_not_replayed(self):
        with TemporaryDirectory() as folder:
            store = PairingStore(Path(folder) / 'pairings.json')
            self.assertEqual(self.serial.lan_pairing('read', store, session=self.session),
                             dict(supported=True, paired=False, remembered=False, key_id=None))
            self.wire.drop_pair_ack = True
            with self.assertRaises(RequestError):
                self.serial.lan_pairing('install', store, session=self.session)
            saved = store.get(ID, TARGET)
            self.assertIsNotNone(saved)
            self.assertEqual(saved.key, self.wire.key)
            self.assertEqual(sum(line.startswith('LANAUTH SET ') for line in self.wire.commands), 1)
            self.assertTrue(self.wire.closed)
            self.assertNotIn(saved.key.hex(), str(self.serial.diagnostics_report()))

    def test_pairing_returns_only_fingerprint_and_matching_pair_is_noop(self):
        store = PairingStore(None)
        result = self.serial.lan_pairing('install', store, session=self.session)
        self.assertEqual(result, dict(supported=True, paired=True, remembered=True, key_id=key_id(self.wire.key)))
        before = sum(line.startswith('LANAUTH SET ') for line in self.wire.commands)
        self.assertEqual(self.serial.lan_pairing('install', store, session=self.session), result)
        self.assertEqual(sum(line.startswith('LANAUTH SET ') for line in self.wire.commands), before)
        self.assertNotIn(self.wire.key.hex(), str(result))
