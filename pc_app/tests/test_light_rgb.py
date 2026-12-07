"""Light's shared host RGB owner, exercised over HTTP, real TCP/UDP and a USB fixture."""
import binascii
import http.client
import json
import socket
import struct
import threading
import time
import unittest

from pc_app.argb_effects import render_effect
from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial
from pc_app.openrgb_native import HEADER, MAGIC, pack_packet
from pc_app.tests.test_light_openrgb import RgbWire, openrgb_packet


class LightRgbTest(unittest.TestCase):
    def setUp(self):
        self.wire = RgbWire()
        self.controller = LightSerial(lambda: [{"device": "COM7"}], lambda _: self.wire, timeout=0.1)
        self.addCleanup(self.controller.disconnect)

    def serve(self, **options):
        self.server = self.enterContext(create_server(self.controller, port=0, **options))
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.http('/api/connect', {'port': 'COM7'})
        self.session = self.http('/api/state')['session']

    def http(self, path, body=None, *, status=200, session=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        self.addCleanup(conn.close)
        headers = {'Origin': self.server.origin, 'Content-Type': 'application/json'}
        if session:
            headers['X-Light-USB-Session'] = session
        conn.request('GET' if body is None else 'POST', path, None if body is None else json.dumps(body), headers)
        reply = conn.getresponse()
        content = json.loads(reply.read())
        conn.close()
        self.assertEqual(reply.status, status, content)
        return content

    def action(self, source, config=None, *, action='start', status=200):
        return self.http('/api/rgb', dict(action=action, source=source, config=config or {}),
                         status=status, session=self.session)

    def await_frames(self, predicate):
        deadline = time.monotonic() + 2
        while not predicate():
            self.assertLess(time.monotonic(), deadline, self.wire.frames)
            time.sleep(.01)

    @staticmethod
    def query(peer, command, body=b''):
        peer.sendall(pack_packet(0, command, body))
        with peer.makefile('rb') as stream:
            header = stream.read(HEADER.size)
            magic, _, kind, size = HEADER.unpack(header)
            assert (magic, kind) == (MAGIC, command)
            return stream.read(size)

    @staticmethod
    def frame(ch, colors):
        wire_body = struct.pack('<BH', ch, len(colors) // 3) + colors
        return b'\xa5\x5a' + wire_body + struct.pack('<H', binascii.crc_hqx(wire_body, 0xffff))

    def test_sdk_uses_real_protocol_and_single_owner(self):
        self.serve(openrgb_port=0, openrgb_native_port=0)
        self.assertEqual(self.http('/api/state')['rgb']['owner'], 'e131')
        sdk = self.action('sdk')
        self.assertEqual(sdk['owner'], 'sdk')
        self.assertEqual(sdk['sdk_address'][0], '127.0.0.1')
        peer = self.enterContext(socket.create_connection(sdk['sdk_address'], timeout=2))
        self.assertEqual(self.query(peer, 40, struct.pack('<I', 5)), struct.pack('<I', 1))
        self.assertEqual(self.query(peer, 0), struct.pack('<I', 1))
        for version in (0, 1):
            description = self.query(peer, 1, struct.pack('<I', version))
            self.assertIn(b'FanARGB Light\0', description)
            self.assertIn(b'ARGB Zone 8\0', description)
            self.assertEqual(struct.unpack_from('<I', description)[0], len(description))
        udp = self.enterContext(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        bridge = self.server.openrgb
        assert bridge is not None
        udp.sendto(openrgb_packet(1, b'\xff' * 6), bridge.address)
        colors = bytes((255, 5, 10, 0, 0, 20, 40, 0, 128, 4, 1, 0))
        update = pack_packet(0, 1050, struct.pack('<IH', 18, 3) + colors)
        peer.sendall(update[:7])
        peer.sendall(update[7:])
        self.await_frames(lambda: len(self.wire.frames) >= 2)
        self.assertEqual(self.wire.frames, [self.frame(1, b'\xff\x05\x0a\x00\x14\x28'), self.frame(8, b'\x80\x04\x01')])
        peer.sendall(pack_packet(0, 1052, struct.pack('<i4s', 1, b'\x33\x44\x55\xff')))
        self.await_frames(lambda: len(self.wire.frames) >= 3)
        self.assertEqual(self.wire.frames[2], self.frame(1, b'\xff\x05\x0a\x33\x44\x55'))
        studio = dict(channel=1, mode='Gradient', colors=[[255, 18, 20], [2, 4, 240]], brightness=80, speed=50)
        self.assertEqual(self.action('studio', studio)['owner'], 'studio')
        self.assertEqual(peer.recv(1), b'')
        expected = self.frame(1, render_effect('Gradient', 2, 0, (255, 18, 20), (2, 4, 240), 80, 1))
        self.await_frames(lambda: expected in self.wire.frames)
        self.http('/api/argb', {'channel': 1, 'kind': 'power', 'value': False})
        self.assertIsNone(self.http('/api/state')['rgb']['owner'])
        count = len(self.wire.frames)
        time.sleep(.12)
        self.assertEqual(len(self.wire.frames), count)
        self.assertIn('OFF 1', self.wire.commands)
        self.assertEqual(self.action('e131')['owner'], 'e131')
        udp.sendto(openrgb_packet(8, b'\x01\x02\x03'), bridge.address)
        self.await_frames(lambda: len(self.wire.frames) > count)
        self.assertEqual(self.wire.frames[count:], [self.frame(8, b'\x01\x02\x03')])

    def test_profile_actions_do_not_stop_the_studio_stream(self):
        self.wire.caps = b'FW VERSION=13 SERIAL=8 TARGET=ESP32C6_LIGHT USB_RGB=1 ARGB_RGB=1\n'
        self.serve()
        config = dict(channel=1, mode='Static', colors=[[1, 2, 3], [4, 5, 6]], brightness=64, speed=50)
        self.action('studio', config)
        self.await_frames(lambda: bool(self.wire.frames))
        self.wire.mode = 3  # Observe the firmware's external-stream mode, not its previous scene.
        profile = '/api/argb/profiles'
        scope = dict(channels=[1], mask=1)
        self.http(profile, dict(action='create', value=dict(name='No external capture', **scope)),
                  status=409, session=self.session)
        self.assertEqual(self.http('/api/state')['rgb']['owner'], 'studio')
        apply = dict(action='apply', value=dict(id='off', revision=None, confirm=True, **scope))
        self.http(profile, apply, status=409, session=self.session)
        self.assertEqual(self.http('/api/state')['rgb']['owner'], 'studio')
        self.assertNotIn('OFF 1', self.wire.commands)
        self.http('/api/rgb', dict(action='stop', source='studio', config={}), session=self.session)
        result = self.http(profile, apply, session=self.session)
        self.assertEqual(result, {'verified': [1]})
        self.assertIsNone(self.http('/api/state')['rgb']['owner'])
        count = len(self.wire.frames)
        time.sleep(.12)
        self.assertEqual(len(self.wire.frames), count)
        self.assertIn('OFF 1', self.wire.commands)

    def test_native_is_opt_in_and_streams_require_firmware_capability(self):
        self.wire.caps = b'FW VERSION=13 SERIAL=8 TARGET=ESP32C6_LIGHT USB_RGB=0 TARGB_FULL=1\n'
        self.serve()
        self.assertFalse(self.http('/api/state')['rgb']['sdk_allowed'])
        self.action('sdk', status=409)
        config = dict(channel='all', mode='Static', colors=[[1, 2, 3], [4, 5, 6]], brightness=255, speed=50)
        self.http('/api/rgb', dict(action='start', source='studio', config=config), status=400)
        self.action('studio', {**config, 'brightness': True}, status=400)
        self.assertNotIn('VERSION?', self.wire.commands)
        self.assertIn('does not advertise USB RGB', self.action('studio', config, status=409)['error'])
        self.assertNotIn('LEDS', self.wire.commands)
        self.assertEqual(self.wire.frames, [])

    def test_sdk_launch_opt_in_allows_the_standard_light_port_without_starting_listener(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from unittest.mock import patch
        from pc_app.light.__main__ import main

        with patch('pc_app.light.__main__.create_server', side_effect=OSError('fixture stop')) as create:
            with redirect_stderr(StringIO()):
                self.assertEqual(main(['--no-browser', '--openrgb-sdk']), 1)
            self.assertEqual(create.call_args.kwargs['openrgb_native_port'], 6743)
            self.assertIsNone(create.call_args.kwargs['openrgb_port'])

    def test_studio_can_target_only_the_installed_subset(self):
        self.serve()
        config = dict(channel=[8], mode='Static', colors=[[1, 2, 3], [4, 5, 6]], brightness=255, speed=50)
        self.action('studio', {**config, 'channel': [8, 8]}, status=400)
        self.action('studio', {**config, 'channel': [1, 2]}, status=409)
        self.assertEqual(self.action('studio', config)['channels'], [8])
        self.await_frames(lambda: bool(self.wire.frames))
        self.action('studio', action='stop')
        self.assertTrue(all(frame == self.frame(8, b'\x01\x02\x03') for frame in self.wire.frames))

    def test_sdk_geometry_change_drops_pending_pixels_and_closes_peer(self):
        self.serve(openrgb_native_port=0)
        sdk = self.action('sdk')
        with socket.create_connection(sdk['sdk_address'], timeout=2) as peer:
            self.assertEqual(self.query(peer, 0), struct.pack('<I', 1))
            self.wire.counts = b'LEDCOUNTS 1 0 0 0 0 0 0 1\n'
            peer.sendall(pack_packet(0, 1051, struct.pack('<IIH', 18, 0, 2) + bytes((255, 0, 0, 0) * 2)))
            self.assertEqual(peer.recv(1), b'')
        self.assertEqual(self.wire.frames, [])
        self.assertIsNone(self.http('/api/state')['rgb']['owner'])
        self.assertEqual(self.action('sdk')['owner'], 'sdk')
        old_session = self.session
        self.http('/api/disconnect', {})
        self.http('/api/connect', {'port': 'COM7'})
        self.session = self.http('/api/state')['session']
        self.assertNotEqual(self.session, old_session)
        self.http('/api/rgb', dict(action='start', source='sdk', config={}), status=409, session=old_session)
        self.assertIsNone(self.http('/api/state')['rgb']['owner'])
        self.assertEqual(self.wire.frames, [])

    def test_sdk_new_peer_does_not_inherit_partial_update_colors(self):
        self.serve(openrgb_native_port=0)
        address = self.action('sdk')['sdk_address']
        with socket.create_connection(address, timeout=2) as peer:
            peer.sendall(pack_packet(0, 1051, struct.pack('<IIH', 18, 0, 2) + bytes((255, 0, 0, 0) * 2)))
            self.await_frames(lambda: len(self.wire.frames) == 1)
        with socket.create_connection(address, timeout=2) as peer:
            peer.sendall(pack_packet(0, 1052, struct.pack('<i4s', 1, b'\x00\x80\x80\x00')))
            self.await_frames(lambda: len(self.wire.frames) == 2)
        self.assertEqual(self.wire.frames[1], self.frame(1, b'\x00\x00\x00\x00\x80\x80'))
