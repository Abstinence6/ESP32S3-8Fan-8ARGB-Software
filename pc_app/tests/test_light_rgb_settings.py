"""Persistent OpenRGB permissions, real local listeners, and host-only HTTP."""
import http.client
import json
import socket
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pc_app.light.rgb_settings import RgbSettings
from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial
from pc_app.tests.test_light_openrgb import RgbWire
from pc_app.tests import test_light_rgb as rgb_fixture


class RgbSettingsStorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.path = Path(self.directory) / 'prefs' / 'rgb-settings.json'

    def test_saved_denial_overrides_old_launch_flags(self):
        settings = RgbSettings(self.path, sdk=True, e131=True)
        self.assertEqual(settings.snapshot(), dict(sdk=True, e131=True, saved=False, error=None))
        settings.save(False, False)
        restored = RgbSettings(self.path, sdk=True, e131=True)
        self.assertEqual(restored.snapshot(), dict(sdk=False, e131=False, saved=True, error=None))
        self.assertEqual(json.loads(self.path.read_text()), dict(version=1, sdk=False, e131=False))

    def test_damaged_saved_policy_fails_closed_and_explicit_save_repairs_it(self):
        self.path.parent.mkdir()
        damaged = [
            '{"version":1,"sdk":true,"e131":false,"sdk":false}',
            '{"version":true,"sdk":true,"e131":true}',
            '{"version":1,"sdk":1,"e131":true}',
            '{"version":2,"sdk":true,"e131":true}',
            '{"version":1,"sdk":true,"e131":true,"extra":0}',
            '["not a policy"]', '{', ' ' * 2049,
        ]
        for raw in damaged:
            with self.subTest(raw=raw[:80]):
                self.path.write_text(raw)
                settings = RgbSettings(self.path, sdk=True, e131=True)
                self.assertFalse(settings.sdk)
                self.assertFalse(settings.e131)
                self.assertFalse(settings.saved)
                self.assertTrue(settings.error)
        settings.save(True, False)
        self.assertEqual(RgbSettings(self.path).snapshot(),
                         dict(sdk=True, e131=False, saved=True, error=None))

    def test_failed_replace_preserves_previous_disk_policy_and_cleans_temporary_file(self):
        settings = RgbSettings(self.path)
        settings.save(False, True)
        before = self.path.read_bytes()
        with patch.object(Path, 'replace', side_effect=OSError('read-only fixture')):
            with self.assertRaises(OSError):
                settings.save(True, False)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(settings.snapshot(), dict(sdk=False, e131=True, saved=True, error=None))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])


class RgbSettingsHttpTests(unittest.TestCase):
    action = rgb_fixture.LightRgbTest.action
    await_frames = rgb_fixture.LightRgbTest.await_frames
    query = staticmethod(rgb_fixture.LightRgbTest.query)

    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.path = Path(self.directory) / 'rgb-settings.json'
        RgbSettings(self.path).save(False, False)
        self.wire = RgbWire()
        self.controller = LightSerial(lambda: [{'device': 'COM7'}], lambda _: self.wire, timeout=.1)
        self.addCleanup(self.controller.disconnect)

    def serve(self, *, connected=True):
        self.server = self.enterContext(create_server(
            self.controller, port=0, openrgb_port=0, openrgb_native_port=0,
            rgb_settings_path=self.path, profiles_path=Path(self.directory) / 'profiles.json'))
        thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.session = None
        if connected:
            self.http('/api/connect', {'port': 'COM7'})
            self.session = self.http('/api/state')['session']

    def http(self, path, body=None, *, status=200, session=None, origin='actual', headers_only=False):
        headers = {'Content-Type': 'application/json'}
        if origin == 'actual':
            origin = self.server.origin
        if origin is not None:
            headers['Origin'] = origin
        if session is not None:
            headers['X-Light-USB-Session'] = session
        payload = None if body is None else json.dumps(body).encode()
        if headers_only:
            headers['Content-Length'] = str(len(payload))
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        try:
            conn.request('GET' if body is None else 'POST', path,
                         None if headers_only else payload, headers)
            reply = conn.getresponse()
            result = json.loads(reply.read())
            self.assertEqual(reply.status, status, result)
            return result
        finally:
            conn.close()

    def save(self, sdk, e131, *, status=200):
        return self.http('/api/rgb/settings', dict(sdk=sdk, e131=e131, confirm=True), status=status)

    def test_offline_permissions_persist_without_starting_a_listener_or_device_io(self):
        self.serve(connected=False)
        self.assertEqual(self.http('/api/rgb/settings'),
                         dict(sdk=False, e131=False, saved=True, error=None))
        self.assertEqual(self.save(True, True), dict(sdk=True, e131=True, saved=True, error=None))
        rgb = self.http('/api/state')['rgb']
        self.assertTrue(rgb['sdk_allowed'])
        self.assertTrue(rgb['e131_allowed'])
        self.assertIsNone(rgb['owner'])
        self.assertIsNone(rgb['sdk_address'])
        self.assertIsNone(rgb['e131_address'])
        self.assertEqual(self.wire.commands, [])
        self.assertEqual(self.wire.frames, [])
        self.assertEqual(RgbSettings(self.path).snapshot(), rgb['permissions'])

    def test_saved_policy_survives_restart_and_overrides_autostart_flags(self):
        RgbSettings(self.path).save(True, False)
        self.serve(connected=False)
        self.assertTrue(self.server.rgb.native_port is not None)
        self.assertIsNone(self.server.rgb.e131_port)
        self.assertIsNone(self.server.rgb.sdk)
        self.assertIsNone(self.server.rgb.bridge)
        self.assertIsNone(self.http('/api/state')['rgb']['owner'])
        self.save(False, True)
        other = self.enterContext(create_server(
            LightSerial(lambda: [], self.fail), port=0, rgb_settings_path=self.path,
            profiles_path=Path(self.directory) / 'other-profiles.json'))
        self.assertIsNone(other.rgb.native_port)
        self.assertIsNotNone(other.rgb.e131_port)
        self.assertIsNone(other.rgb.bridge)
        self.assertIsNone(other.rgb.owner)

    def test_host_write_requires_exact_origin_confirmation_and_boolean_fields(self):
        self.serve(connected=False)
        payload = dict(sdk=True, e131=True, confirm=True)
        for origin in (None, 'http://localhost', 'https://unrelated.test'):
            self.http('/api/rgb/settings', payload, origin=origin, status=403, headers_only=True)
        invalid = [
            dict(sdk=True, e131=True, confirm=False),
            dict(sdk=True, e131=True, confirm=1),
            dict(sdk=1, e131=True, confirm=True),
            dict(sdk=True, e131='true', confirm=True),
            dict(sdk=True, confirm=True),
            dict(**payload, session='1' * 32),
        ]
        for body in invalid:
            with self.subTest(body=body):
                self.http('/api/rgb/settings', body, status=400)
        self.assertEqual(self.http('/api/rgb/settings'),
                         dict(sdk=False, e131=False, saved=True, error=None))
        self.assertEqual(self.wire.commands, [])

    def test_disabling_active_sdk_closes_peer_and_stops_source(self):
        self.serve()
        self.save(True, False)
        address = self.action('sdk')['sdk_address']
        peer = self.enterContext(socket.create_connection(address, timeout=2))
        self.query(peer, 0)
        self.save(False, False)
        self.assertEqual(peer.recv(1), b'')
        rgb = self.http('/api/state')['rgb']
        self.assertIsNone(rgb['owner'])
        self.assertIsNone(rgb['sdk_address'])
        self.assertFalse(rgb['sdk_allowed'])
        self.assertEqual(self.wire.frames, [])
        self.action('sdk', status=409)

    def test_failed_save_keeps_live_sdk_and_previous_permissions(self):
        self.serve()
        self.save(True, False)
        address = self.action('sdk')['sdk_address']
        peer = self.enterContext(socket.create_connection(address, timeout=2))
        before = self.path.read_bytes()
        with patch.object(Path, 'replace', side_effect=OSError('read-only fixture')):
            self.save(False, False, status=503)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.query(peer, 0), b'\x01\x00\x00\x00')
        rgb = self.http('/api/state')['rgb']
        self.assertEqual(rgb['owner'], 'sdk')
        self.assertTrue(rgb['permissions']['sdk'])

    def test_e131_binds_only_on_start_and_disable_releases_udp_socket(self):
        self.serve()
        self.save(False, True)
        self.assertIsNone(self.server.openrgb)
        address = self.action('e131')['e131_address']
        self.assertEqual(address[0], '127.0.0.1')
        self.save(False, False)
        self.assertIsNone(self.server.openrgb)
        self.assertIsNone(self.http('/api/state')['rgb']['owner'])
        probe = self.enterContext(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        probe.bind(tuple(address))
        self.action('e131', status=409)

    def test_unrelated_permissions_preserve_studio_and_e131_bind_failure_does_not_stop_it(self):
        self.serve()
        studio = dict(channel=1, mode='Static', colors=[[1, 2, 3], [4, 5, 6]], brightness=64, speed=50)
        self.action('studio', studio)
        self.await_frames(lambda: bool(self.wire.frames))
        self.save(False, True)
        self.assertEqual(self.http('/api/state')['rgb']['owner'], 'studio')
        with patch('pc_app.light.rgb.OpenRgbBridge', side_effect=OSError('occupied fixture port')):
            self.action('e131', status=409)
        self.assertEqual(self.http('/api/state')['rgb']['owner'], 'studio')
        self.assertIsNone(self.server.openrgb)
        self.save(False, False)
        self.assertEqual(self.http('/api/state')['rgb']['owner'], 'studio')
