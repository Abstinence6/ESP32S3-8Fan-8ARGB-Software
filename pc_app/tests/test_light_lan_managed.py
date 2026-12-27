"""Authenticated LAN adapter boundaries: current owner, exact claims and DDP."""
import http.client
import json
import struct
from threading import Thread
import unittest
from unittest.mock import Mock, patch

from pc_app.light.lan import LightLan, Selection
from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial, RequestError

SESSION = 'a' * 32
ID = '02a1b203dcfe'
TARGET = 'FANARGB-OTA-V1:ESP32C6-LIGHT-CDC'


class ManagedLanTest(unittest.TestCase):
    def setUp(self):
        self.owner = LightLan()
        self.wire = Mock()
        self.wire.capabilities = dict(TARGET='ESP32C6_LIGHT', LIGHT_CTL='1', LAN_MGMT='1', NET_RX='1',
                                      NETCFG='1', PC_POLICY='1')
        self.wire._version.return_value = self.wire.capabilities
        self.wire.authenticated = True
        self.wire._led_counts.return_value = (2, 0, 0, 0, 0, 0, 0, 0)
        self.wire.port.sock.getsockname.return_value = ('192.168.1.5', 50000)
        self.owner._wire = self.wire
        self.owner._session = SESSION
        self.owner._selection = Selection('192.168.1.44', ID, TARGET)
        self.owner._poll_at = self.owner._heartbeat_at = float('inf')
        self.addCleanup(self.owner.close)
        self.device = self.owner.device(SESSION)

    def test_live_lan_frame_checks_session_and_converts_grb(self):
        self.wire.capabilities['LED_FRAME'] = '1'
        self.wire._record.return_value = 'LEDFRAME 5 0 20 010101112233' + '0000' * 7
        with self.assertRaises(RequestError):
            self.device.output_frame(session='b'*32)
        self.wire._record.assert_not_called()
        self.assertTrue(self.owner.state()['led_frame'])
        frame = self.device.output_frame(session=SESSION)
        self.assertEqual(frame['channels'][0], dict(ring=1, rgb='221133'))
        self.assertEqual(frame['calibration'], 1)
        self.wire._record.assert_called_once_with('LEDFRAME? 0 0', 'LEDFRAME ')

    def test_authenticated_lan_presence_extended_source(self):
        self.wire.capabilities['PC_PROBE'] = '1'
        prefix = 'PCPOLICY ENABLED=1 TIMEOUT_MS=30000 STARTUP=WAIT HOST_EVENTS=0 RESTORE_STREAM=1'
        self.wire._record.side_effect = [prefix + ' SOURCE=0 IPV4=0', prefix + ' SOURCE=2 IPV4=3232235818']
        policy = dict(enabled=True, timeout_ms=30000, startup='wait', host_events=False,
                      restore_stream=True, source='ping', ip='192.168.1.42')
        self.assertEqual(self.device.presence('set', policy, session=SESSION)['policy'], policy)
        self.wire._write.assert_called_once_with('PCPOLICY SET2 1 30000 1 0 1 2 3232235818')
        self.wire._record.assert_called_with('PCPOLICY GET2', 'PCPOLICY ')

    def test_ddp_needs_confirmed_current_claim_and_matching_count(self):
        self.wire._record.return_value = 'RGBSTREAM MASK=1 OWNED=1'
        datagram = Mock()
        with patch('pc_app.light.lan_device.socket.socket', return_value=datagram):
            self.device.stream_rgb({1: bytes([1, 2, 3, 4, 5, 6])}, session=SESSION,
                                   layout=(2, 0, 0, 0, 0, 0, 0, 0))
        self.wire._write.assert_called_once_with('RGBSTREAM CLAIM 1')
        self.wire._expect.assert_called_once()
        datagram.bind.assert_called_once_with(('192.168.1.5', 0))
        data, target = datagram.sendto.call_args.args
        self.assertEqual(target, ('192.168.1.44', 4048))
        self.assertEqual(struct.unpack('!BBBBIH', data[:10]), (0x41, 1, 1, 1, 0, 6))
        self.assertEqual(data[10:], bytes([1, 2, 3, 4, 5, 6]))
        datagram.sendto.reset_mock()
        with self.assertRaises(RequestError):
            self.device.stream_rgb({1: b'\x01' * 9}, session=SESSION, layout=(3, 0, 0, 0, 0, 0, 0, 0))
        datagram.sendto.assert_not_called()
        self.owner._session = 'b' * 32
        with self.assertRaises(RequestError):
            self.device.stream_rgb({1: b'\x01' * 6}, session=SESSION)
        datagram.sendto.assert_not_called()

    def test_failed_or_wrong_claim_cannot_emit_udp_and_release_is_confirmed(self):
        self.wire._record.return_value = 'RGBSTREAM MASK=2 OWNED=1'
        with patch('pc_app.light.lan_device.socket.socket') as socket:
            with self.assertRaises(RequestError):
                self.device.stream_rgb({1: b'\x01' * 6}, session=SESSION)
            socket.assert_not_called()
        self.assertEqual(self.owner._rgb_mask, 0)
        self.owner._rgb_mask = 1
        self.wire._record.return_value = 'RGBSTREAM MASK=0 OWNED=0'
        self.device.release_rgb_stream()
        self.assertEqual(self.owner._rgb_mask, 0)
        self.wire._write.assert_called_with('RGBSTREAM RELEASE 1')

    def test_legacy_or_maintenance_owner_cannot_acquire_management(self):
        self.wire.authenticated = False
        with self.assertRaises(RequestError):
            self.owner.device(SESSION)
        self.wire.authenticated = True
        self.owner._firmware['active'] = True
        with self.assertRaises(RequestError):
            self.device.presence(session=SESSION)
        self.owner._firmware['active'] = False
        self.wire._record.assert_not_called()

    def test_read_session_in_body_must_also_match_current_lan(self):
        self.wire._record.return_value = 'WIFI_CONFIG ENABLED=1 CONNECTED=1 PASSWORD_SET=1 SSID_HEX=74657374 IP=192.168.1.44'
        with self.assertRaises(RequestError):
            self.device.network_settings('wifi', 'read', {'session': 'b' * 32})
        self.wire._record.assert_not_called()

    def test_common_http_routes_reject_mixed_and_stale_transport_headers_before_io(self):
        serial = LightSerial(lambda: [], lambda _: self.fail('No USB open'))
        server = self.enterContext(create_server(serial, port=0, lan=self.owner, auto_discovery=False))
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        payload = json.dumps({}).encode()
        for headers, status in (({'X-Light-LAN-Session': 'b' * 32}, 409),
                                ({'X-Light-LAN-Session': SESSION, 'X-Light-USB-Session': SESSION}, 400)):
            with self.subTest(headers=headers):
                client = http.client.HTTPConnection(*server.server_address, timeout=3)
                try:
                    # These are header failures, intentionally before body arrival.
                    client.request('POST', '/api/pc/presence/read', None,
                        {'Origin': server.origin, 'Content-Type': 'application/json',
                         'Content-Length': str(len(payload)), **headers})
                    reply = client.getresponse()
                    self.assertEqual(reply.status, status)
                    reply.read()
                finally:
                    client.close()
        self.wire._record.assert_not_called()
        self.wire._write.assert_not_called()
