"""Counter-Strike 2 parser and real bounded loopback listener, without a game."""
import copy
import http.client
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from pc_app.light import games

TOKEN = 'a' * 48


def event(**changes):
    value = dict(auth=dict(token=TOKEN), provider=dict(appid=730, steamid='12345'),
                 player=dict(steamid='12345', activity='playing', team='CT', state=dict(health=100)),
                 map=dict(phase='live'), round=dict(phase='live'))
    value.update(changes)
    return value


class GameParserTest(unittest.TestCase):
    def test_local_player_and_public_round_themes(self):
        cases = [('blue', event()), ('amber', event(player=dict(steamid='12345', activity='playing', team='T', state=dict(health=80)))),
                 ('danger', event(player=dict(steamid='12345', activity='playing', team='CT', state=dict(health=30)))),
                 ('defeat', event(player=dict(steamid='12345', activity='playing', team='CT', state=dict(health=0)))),
                 ('victory', event(round=dict(phase='over', win_team='CT'))),
                 ('defeat', event(round=dict(phase='over', win_team='T'))),
                 ('planted', event(round=dict(phase='live', bomb='planted')))]
        for expected, value in cases:
            with self.subTest(theme=expected):
                self.assertEqual(games.decode_event(json.dumps(value).encode(), TOKEN), expected)

    def test_no_spectator_menu_other_game_or_invalid_health(self):
        for path, value in [(('provider', 'appid'), 570), (('provider', 'appid'), True),
                            (('player', 'steamid'), '54321'), (('player', 'activity'), 'menu'),
                            (('map', 'phase'), 'gameover'), (('player', 'state'), {'health': True}),
                            (('player', 'state'), {'health': 101}), (('provider', 'steamid'), 'x')]:
            payload = event()
            payload[path[0]][path[1]] = value
            with self.subTest(path=path, value=value):
                self.assertIsNone(games.cs2_theme(payload))

    def test_token_duplicate_nonfinite_and_nested_input_rejected(self):
        with self.assertRaises(PermissionError):
            games.decode_event(json.dumps(event(auth=dict(token='b' * 48))).encode(), TOKEN)
        for payload in (b'{"auth":{},"auth":{}}', b'{"value":NaN}', b'[]', b'{' + b' ' * games.MAX_BODY + b'}',
                        json.dumps({'nested': [[[[[[[[[[0]]]]]]]]]]}).encode()):
            with self.subTest(payload=payload[:50]), self.assertRaises(ValueError):
                games.decode_event(payload, TOKEN)

    def test_settings_persist_only_token_and_export_does_not_enable(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'gsi.json'
            first = games.GameIntegration(path)
            exported = first.export_config()
            self.assertFalse(first.snapshot()['enabled'])
            self.assertEqual(json.loads(path.read_text()).keys(), {'version', 'token'})
            self.assertEqual(games.GameIntegration(path).export_config(), exported)
            self.assertEqual(exported['filename'], 'gamestate_integration_fanargb_light.cfg')
            self.assertIn('http://127.0.0.1:8767/gsi', exported['text'])
            self.assertNotIn('token', json.dumps(first.snapshot()))
            self.assertIn('"heartbeat" "2.0"', exported['text'])

    def test_corrupt_settings_fail_closed_without_replacement(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'gsi.json'
            path.write_text('{"version":1,"token":"bad"}')
            original = path.read_bytes()
            with self.assertRaises(ValueError):
                games.GameIntegration(path).export_config()
            self.assertEqual(path.read_bytes(), original)

    def test_bad_configuration_has_no_listener(self):
        for channels, brightness in (([], 64), ([1, 1], 64), ([True], 64), ([9], 64), ([1], True), ([1], 256)):
            game = games.GameIntegration(port=0)
            with self.subTest(channels=channels, brightness=brightness), self.assertRaises(ValueError):
                game.configure(True, channels, brightness)
            self.assertFalse(game.snapshot()['listening'])

    def test_worker_start_failure_closes_the_bound_listener_and_reports_disabled(self):
        game = games.GameIntegration(port=0)
        receivers = []
        def fail_start(receiver):
            receivers.append(receiver)
            raise RuntimeError('No thread available')
        with patch.object(games.EventReceiver, 'start', fail_start), self.assertRaises(OSError):
            game.configure(True, [1], 64)
        self.assertEqual(receivers[0].socket.fileno(), -1)
        self.assertFalse(game.snapshot()['enabled'])
        self.assertTrue(game.snapshot()['error'])


class GameReceiverTest(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.game = games.GameIntegration(port=0, clock=lambda: self.now)
        self.game._secret = TOKEN
        self.addCleanup(self.game.stop)
        self.game.configure(True, [1, 8], 64)
        self.port = self.game.snapshot()['port']

    def post(self, payload=None, *, headers=None, path='/gsi'):
        body = json.dumps(event() if payload is None else payload).encode('utf-8')
        fields = {'Host': f'127.0.0.1:{self.port}', 'Content-Type': 'application/json',
                  'Content-Length': str(len(body)), **(headers or {})}
        request = (f'POST {path} HTTP/1.1\r\n' + ''.join(f'{key}: {value}\r\n' for key, value in fields.items())
                   + '\r\n').encode('ascii') + body
        # Invalid headers are rejected before reading the body. Send this small
        # fixture in one write so a separate body write cannot race that close.
        with socket.create_connection(('127.0.0.1', self.port), timeout=2) as peer:
            peer.sendall(request)
            with http.client.HTTPResponse(peer) as response:
                response.begin()
                response.read()
                return response.status

    def test_valid_real_http_frames_are_selected_bounded_and_fresh(self):
        self.assertEqual(self.post(), 204)
        frames = self.game.frames({1: 13, 2: 9, 8: 170})
        self.assertEqual(set(frames), {1, 8})
        self.assertEqual([len(frames[ch]) for ch in (1, 8)], [39, 510])
        self.assertLessEqual(max(b''.join(frames.values())), 64)
        self.assertTrue(self.game.snapshot()['fresh'])
        self.now += 5.01
        self.assertFalse(self.game.snapshot()['fresh'])
        self.assertEqual(self.game.frames({1: 13}), {})

    def test_invalid_auth_is_not_fresh_and_menu_clears_previous_frame(self):
        self.assertEqual(self.post(event(auth={'token': 'b' * 48})), 403)
        self.assertEqual(self.game.frames({1: 13}), {})
        self.assertEqual(self.post(), 204)
        self.assertTrue(self.game.snapshot()['fresh'])
        self.assertEqual(self.post(event(player={})), 204)
        self.assertEqual(self.game.frames({1: 13}), {})

    def test_browser_cross_origin_wrong_host_encoding_and_path_rejected(self):
        for headers, path in (({'Origin': 'http://evil.invalid'}, '/gsi'), ({'Host': 'localhost'}, '/gsi'),
                              ({'Content-Encoding': 'gzip'}, '/gsi'), ({'Content-Type': 'text/plain'}, '/gsi'),
                              ({}, '/event')):
            with self.subTest(headers=headers, path=path):
                self.assertEqual(self.post(headers=headers, path=path), 400)
                self.assertEqual(self.game.frames({1: 13}), {})

    def test_duplicate_header_huge_body_and_chunked_rejected(self):
        for headers in ('Content-Length: 2\r\nContent-Length: 2', 'Content-Length: 65535',
                        'Content-Length: 2\r\nTransfer-Encoding: chunked'):
            with self.subTest(headers=headers), socket.create_connection(('127.0.0.1', self.port), timeout=2) as peer:
                peer.sendall((f'POST /gsi HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nContent-Type: application/json\r\n{headers}\r\n\r\n{{}}').encode())
                self.assertIn(b'400 Bad Request', peer.recv(1024))
        self.assertEqual(self.game.frames({1: 13}), {})

    def test_incomplete_body_cannot_hold_stop_or_a_new_generation(self):
        with socket.create_connection(('127.0.0.1', self.port), timeout=2) as peer:
            peer.sendall((f'POST /gsi HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{{').encode())
            time.sleep(.03)
            start = time.monotonic()
            self.game.stop()
            self.assertLess(time.monotonic() - start, 1)
        self.game.configure(True, [8], 20)
        self.port = self.game.snapshot()['port']
        self.assertEqual(self.game.frames({8: 10}), {})
        self.assertEqual(self.post(), 204)
        self.assertEqual(set(self.game.frames({1: 10, 8: 10})), {8})

    def test_closed_listener_and_reserved_port_fail_without_residual_stream(self):
        self.assertEqual(self.post(), 204)
        with socket.socket() as holder:
            holder.bind(('127.0.0.1', 0))
            holder.listen(1)
            self.game.port = holder.getsockname()[1]
            with self.assertRaises(OSError):
                self.game.configure(True, [1], 80)
        self.assertFalse(self.game.snapshot()['enabled'])
        self.assertEqual(self.game.frames({1: 10}), {})
