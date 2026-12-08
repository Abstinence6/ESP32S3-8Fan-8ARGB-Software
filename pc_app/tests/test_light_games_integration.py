"""Real Light HTTP -> GSI socket -> shared RGB owner -> mock USB frames."""
import http.client
import json
import time
from unittest.mock import patch
import unittest

from pc_app.light import games, server as server_module
from pc_app.tests import test_light_rgb as rgb_fixture
from pc_app.tests.test_light_games import TOKEN, event


class LightGamesIntegrationTest(unittest.TestCase):
    setUp = rgb_fixture.LightRgbTest.setUp
    serve = rgb_fixture.LightRgbTest.serve
    http = rgb_fixture.LightRgbTest.http
    action = rgb_fixture.LightRgbTest.action
    await_frames = rgb_fixture.LightRgbTest.await_frames
    frame = staticmethod(rgb_fixture.LightRgbTest.frame)

    def start_server(self):
        self.game = games.GameIntegration(port=0)
        self.game._secret = TOKEN
        self.enterContext(patch.object(server_module, 'GameIntegration', lambda *_: self.game))
        self.serve(openrgb_native_port=0)

    def game_action(self, action='start', *, status=200, **changes):
        value = dict(action=action, channels=[1, 8], brightness=64, confirm=True)
        value.update(changes)
        return self.http('/api/games', value, status=status, session=self.session)

    def feed(self):
        peer = http.client.HTTPConnection('127.0.0.1', self.game.snapshot()['port'], timeout=2)
        try:
            peer.request('POST', '/gsi', json.dumps(event()), {'Content-Type': 'application/json'})
            result = peer.getresponse()
            self.assertEqual(result.status, 204)
            result.read()
        finally:
            peer.close()

    def test_session_confirmation_and_fresh_frames_through_shared_owner(self):
        self.start_server()
        value = dict(action='start', channels=[1, 8], brightness=64, confirm=True)
        self.http('/api/games', value, status=400)
        self.http('/api/games', value, status=409, session='f' * 32)
        self.game_action(confirm=False, status=400)
        self.assertFalse(self.game.snapshot()['enabled'])
        self.assertEqual(self.wire.frames, [])
        self.game_action()
        self.assertEqual(self.http('/api/state')['rgb']['owner'], 'game')
        stop = dict(value, action='stop')
        self.http('/api/games', stop, status=400)
        self.http('/api/games', stop, status=409, session='f' * 32)
        self.assertTrue(self.game.snapshot()['enabled'])
        self.assertEqual(self.http('/api/state')['rgb']['owner'], 'game')
        self.feed()
        self.await_frames(lambda: len(self.wire.frames) >= 2)
        self.assertEqual(self.wire.frames[0][2], 1)
        self.assertEqual(self.wire.frames[1][2], 8)
        self.assertLessEqual(max(self.wire.frames[0][5:-2]), 64)
        with self.game._lock:
            theme, stamp = self.game._latest
            self.game._latest = theme, stamp - 6
        time.sleep(.12)
        count = len(self.wire.frames)
        time.sleep(.12)
        self.assertEqual(len(self.wire.frames), count)
        self.assertFalse(self.http('/api/games')['fresh'])

    def test_switching_sources_closes_listener_without_replay(self):
        self.start_server()
        self.action('studio', dict(channel=1, mode='Static', colors=[[20, 80, 200], [0, 0, 0]], brightness=70, speed=50))
        self.await_frames(lambda: bool(self.wire.frames))
        self.game_action()
        self.feed()
        self.assertEqual(self.http('/api/state')['rgb']['owner'], 'game')
        self.action('sdk')
        self.assertFalse(self.game.snapshot()['enabled'])
        self.assertEqual(self.game.frames((2, 0, 0, 0, 0, 0, 0, 1)), {})
        self.game_action()
        self.assertFalse(self.game.snapshot()['fresh'])
        self.http('/api/disconnect', {})
        self.assertFalse(self.game.snapshot()['enabled'])
        self.assertIsNone(self.http('/api/state')['rgb']['owner'])

    def test_bad_channel_preserves_existing_owner_and_export_is_explicit(self):
        self.start_server()
        self.action('studio', dict(channel=1, mode='Static', colors=[[20, 80, 200], [0, 0, 0]], brightness=70, speed=50))
        self.game_action(channels=[2], status=409)
        self.assertEqual(self.http('/api/state')['rgb']['owner'], 'studio')
        self.assertFalse(self.game.snapshot()['enabled'])
        self.http('/api/games/config', {'confirm': False}, status=400)
        result = self.http('/api/games/config', {'confirm': True})
        self.assertIn(TOKEN, result['text'])
        self.assertNotIn(TOKEN, json.dumps(self.http('/api/state')))
        self.assertFalse(self.game.snapshot()['enabled'])
