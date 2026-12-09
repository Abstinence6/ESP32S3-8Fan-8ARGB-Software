"""Synthetic wire fixtures transcribed from the primary layouts in GAMES.md.

These are protocol/socket checks, not claims of hardware or real-game testing.
Fixture offsets are explicit so changing a decoder cannot also change its input.
"""
import http.client
import json
import socket
import struct
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from pc_app.light import game_protocols as protocols, games
from pc_app.tests.test_light_games import TOKEN


def dota_event():
    return {'auth': {'token': TOKEN}, 'provider': {'appid': 570},
            'map': {'game_state': 'DOTA_GAMERULES_STATE_GAME_IN_PROGRESS', 'paused': False},
            'player': {'steamid': '76561198000000001', 'activity': 'playing', 'team_name': 'radiant'},
            'hero': {'id': 1, 'alive': True, 'health_percent': 85, 'mana_percent': 60}}


def forza_packet(*, size=232, stamp=1, active=1, rpm=4000, slip=0.0):
    data = bytearray(size)
    struct.pack_into('<iIfff', data, 0, active, stamp, 8000, 750, rpm)
    struct.pack_into('<f', data, 40, 20)  # VelocityZ, not world position.
    struct.pack_into('<f', data, 84, slip)  # TireSlipRatioFrontLeft.
    return bytes(data)


def outgauge_packet(*, game='beamng', size=96, stamp=0, throttle=.8, brake=0, shown=0):
    data = bytearray(size)
    struct.pack_into('<I4sHBB', data, 0, stamp, b'beam' if game == 'beamng' else b'XFG\0', 16384, 3, 0)
    struct.pack_into('<7f', data, 12, 20, 3500, 0, 90, .5, 0, 80)
    struct.pack_into('<IIfff', data, 40, 2047, shown, throttle, brake, 0)
    if size == 96:
        struct.pack_into('<i', data, 92, -123)
    return bytes(data)


def f1_packet(*, year=2025, kind=6, uid=10, overall=1, player=0, paused=0, spectating=0,
              throttle=.8, brake=0, revs=50, drs=0):
    # EA: Session 644/753/753/926; telemetry 22*60 or 24*59 plus header/trailer.
    session_size = {2023: 644, 2024: 753, 2025: 753, 2026: 926}[year]
    cars, row = (24, 59) if year == 2026 else (22, 60)
    data = bytearray(session_size if kind == 1 else 29 + cars * row + 3)
    struct.pack_into('<HBBBBB', data, 0, year, 25 if year == 2026 else year % 100, 1, 0, 1, kind)
    struct.pack_into('<QfII', data, 7, uid, 123.0, overall, overall)
    data[27], data[28] = player, 255
    if kind == 1:
        data[35] = 10
        data[43], data[44] = paused, spectating
    elif player < cars:
        base = 29 + row * player
        struct.pack_into('<HfffBbHBB', data, base, 180, throttle, -.1, brake, 0, 4, 10000, drs, revs)
        struct.pack_into('<4f', data, base + (39 if year == 2026 else 40), 22, 22, 23, 23)
        data[base + 38] = 100
    return bytes(data)


def replace(data, offset, fmt, *values):
    data = bytearray(data)
    struct.pack_into(fmt, data, offset, *values)
    return bytes(data)


class DotaAdapterTest(unittest.TestCase):
    def decode(self, value):
        return games.decode_event(json.dumps(value).encode(), TOKEN, game='dota2')

    def test_local_hero_health_mana_and_team_without_provider_steamid(self):
        event = dota_event()
        self.assertEqual(self.decode(event), 'radiant')
        event['player']['team_name'] = 'dire'
        self.assertEqual(self.decode(event), 'dire')
        event['hero']['mana_percent'] = 20
        self.assertEqual(self.decode(event), 'mana')
        event['hero']['health_percent'] = 30
        self.assertEqual(self.decode(event), 'danger')
        event['hero']['alive'] = False
        self.assertEqual(self.decode(event), 'defeat')

    def test_menu_pause_spectator_missing_hero_and_wrong_title_are_inactive(self):
        variants = [('map', 'paused', True), ('map', 'paused', 0),
                    ('map', 'game_state', 'DOTA_GAMERULES_STATE_HERO_SELECTION'),
                    ('map', 'game_state', 'DOTA_GAMERULES_STATE_POST_GAME'),
                    ('player', 'activity', 'menu'), ('player', 'steamid', ''),
                    ('player', 'team_name', 'spectator'), ('provider', 'appid', 730),
                    ('hero', 'health_percent', True), ('hero', 'mana_percent', 101),
                    ('hero', 'alive', 1), ('hero', 'id', -1)]
        for group, key, value in variants:
            with self.subTest(group=group, key=key, value=value):
                event = dota_event()
                event[group][key] = value
                self.assertIsNone(self.decode(event))
        event = dota_event()
        event['player'] = {'team2': {'player0': event['player']}}
        event['hero'] = {'team2': {'player0': event['hero']}}
        self.assertIsNone(self.decode(event))

    def test_config_selects_dota_fields_and_export_has_no_activation(self):
        integration = games.GameIntegration(port=0)
        integration._secret = TOKEN
        result = integration.export_config(game='dota2', port=18768)
        self.assertEqual(result['filename'], 'gamestate_integration_fanargb_light_dota2.cfg')
        self.assertIn('127.0.0.1:18768/gsi', result['text'])
        self.assertIn('"hero" "1"', result['text'])
        self.assertIn('"player" "1"', result['text'])
        self.assertNotIn('"player_state"', result['text'])
        self.assertFalse(integration.snapshot()['enabled'])
        self.assertNotIn(TOKEN, json.dumps(integration.snapshot()))


class DrivingParserTest(unittest.TestCase):
    def test_forza_sizes_rpm_slip_inactive_and_reordered_packets(self):
        for size in (232, 311, 324, 331):
            with self.subTest(size=size):
                parser = protocols.ForzaDecoder()
                self.assertEqual(parser.parse(forza_packet(size=size), 0), 'cruise')
                self.assertEqual(parser.parse(forza_packet(size=size, stamp=2, rpm=6000), .1), 'accelerating')
                self.assertEqual(parser.parse(forza_packet(size=size, stamp=3, rpm=7800), .2), 'shift')
                self.assertEqual(parser.parse(forza_packet(size=size, stamp=4, slip=-1.2), .3), 'slip')
                for stamp in (3, 4):
                    with self.assertRaises(ValueError):
                        parser.parse(forza_packet(size=size, stamp=stamp), .4)
                self.assertIsNone(parser.parse(forza_packet(size=size, active=0, stamp=5), .5))
                self.assertEqual(parser.parse(forza_packet(size=size, stamp=6), .6), 'cruise')

    def test_forza_menu_cannot_admit_a_late_active_packet(self):
        parser = protocols.ForzaDecoder()
        parser.parse(forza_packet(stamp=10), 0)
        self.assertIsNone(parser.parse(forza_packet(stamp=11, active=0), .1))
        self.assertIsNone(parser.parse(forza_packet(stamp=11, active=0), .2))
        for stamp in (10, 11, 0):
            with self.assertRaises(ValueError):
                parser.parse(forza_packet(stamp=stamp), .3)
        self.assertEqual(parser.parse(forza_packet(stamp=0), 6), 'cruise')

    def test_forza_counter_wrap_idle_restart_and_bad_bytes(self):
        parser = protocols.ForzaDecoder()
        parser.parse(forza_packet(stamp=0xffffffff), 0)
        self.assertEqual(parser.parse(forza_packet(stamp=0), .1), 'cruise')
        self.assertEqual(parser.parse(forza_packet(stamp=0), 6), 'cruise')
        for data in (b'', forza_packet()[:-1], forza_packet() + b'\0', b'\0' * 4097,
                     forza_packet(active=2), forza_packet(rpm=-1),
                     replace(forza_packet(), 8, '<f', float('nan')),
                     replace(forza_packet(), 84, '<f', float('inf'))):
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                protocols.ForzaDecoder().parse(data, 0)

    def test_outgauge_both_sizes_pedals_warning_and_optional_signed_id(self):
        for game in ('beamng', 'lfs'):
            for size in (92, 96):
                with self.subTest(game=game, size=size):
                    parser = protocols.OutGaugeDecoder(game)
                    self.assertEqual(parser.parse(outgauge_packet(game=game, size=size), 0), 'accelerating')
                    self.assertEqual(parser.parse(outgauge_packet(game=game, size=size, stamp=1, brake=.8), .1), 'braking')
                    self.assertEqual(parser.parse(outgauge_packet(game=game, size=size, stamp=2, shown=1), .2), 'shift')
                    self.assertEqual(parser.parse(outgauge_packet(game=game, size=size, stamp=3, shown=256), .3), 'warning')
                    self.assertEqual(parser.parse(replace(outgauge_packet(game=game, size=size, stamp=4), 28, '<f', .05), .4), 'fuel')
        parser = protocols.OutGaugeDecoder('beamng')
        parser.parse(outgauge_packet(), 0)
        self.assertEqual(parser.parse(outgauge_packet(), .1), 'accelerating')  # Documented Time=0.
        parser = protocols.OutGaugeDecoder('lfs')
        parser.parse(outgauge_packet(game='lfs'), 0)
        with self.assertRaises(ValueError):
            parser.parse(outgauge_packet(game='lfs'), .1)

    def test_outgauge_rejects_truncation_bad_pedals_nonfinite_and_wrong_car(self):
        for data in (b'\0' * 91, b'\0' * 93, b'\0' * 97,
                     outgauge_packet(throttle=1.1), outgauge_packet(brake=-.1),
                     replace(outgauge_packet(), 12, '<f', float('nan')),
                     replace(outgauge_packet(), 28, '<f', float('inf')),
                     outgauge_packet(game='lfs')):
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                protocols.OutGaugeDecoder('beamng').parse(data, 0)


class F1ParserTest(unittest.TestCase):
    def test_season8_product_year_is_independent_of_2026_wire_format(self):
        for game_year in (25, 26):
            parser = protocols.F1Decoder(2026)
            parser.parse(replace(f1_packet(year=2026, kind=1), 2, 'B', game_year), 0)
            self.assertEqual(parser.parse(replace(f1_packet(year=2026), 2, 'B', game_year), .1), 'accelerating')
        with self.assertRaises(ValueError):
            protocols.F1Decoder(2026).parse(replace(f1_packet(year=2026, kind=1), 2, 'B', 24), 0)

    def test_last_documented_session_type_is_active_and_next_type_is_inactive(self):
        for year, last in ((2023, 13), (2024, 18), (2025, 18), (2026, 18)):
            with self.subTest(year=year):
                parser = protocols.F1Decoder(year)
                parser.parse(replace(f1_packet(year=year, kind=1), 35, 'B', last), 0)
                self.assertEqual(parser.parse(f1_packet(year=year), .1), 'accelerating')
                self.assertIsNone(parser.parse(replace(f1_packet(year=year, kind=1, overall=2), 35, 'B', last + 1), .2))
                self.assertIsNone(parser.parse(f1_packet(year=year, overall=2), .3))

    def test_exact_year_layouts_and_last_car_do_not_read_another_driver(self):
        for year in (2023, 2024, 2025, 2026):
            for player in (0, 23 if year == 2026 else 21):
                with self.subTest(year=year, player=player):
                    parser = protocols.F1Decoder(year)
                    self.assertIs(parser.parse(f1_packet(year=year, player=player), 0), protocols.IGNORE)
                    self.assertIsNone(parser.parse(f1_packet(year=year, kind=1, player=player), .1))
                    self.assertEqual(parser.parse(f1_packet(year=year, player=player, overall=2), .2), 'accelerating')
                    self.assertEqual(parser.parse(f1_packet(year=year, player=player, overall=3, brake=.8), .3), 'braking')
                    self.assertEqual(parser.parse(f1_packet(year=year, player=player, overall=4, revs=95), .4), 'shift')
                    self.assertEqual(parser.parse(f1_packet(year=year, player=player, overall=5, drs=1), .5), 'drs')

    def test_session_pause_spectating_freshness_and_heartbeat(self):
        parser = protocols.F1Decoder(2025)
        parser.parse(f1_packet(kind=1), 0)
        self.assertEqual(parser.parse(f1_packet(), 0), 'accelerating')
        self.assertIs(parser.parse(f1_packet(kind=1, overall=2), .5), protocols.IGNORE)
        self.assertIsNone(parser.parse(f1_packet(overall=3), 6))
        self.assertIsNone(parser.parse(f1_packet(kind=1, overall=4, paused=1), 6.1))
        self.assertIsNone(parser.parse(f1_packet(overall=4), 6.2))
        self.assertIsNone(parser.parse(f1_packet(kind=1, overall=5, spectating=1), 6.3))
        self.assertIsNone(parser.parse(f1_packet(overall=5), 6.4))
        self.assertIsNone(parser.parse(f1_packet(kind=1, overall=6), 6.5))
        self.assertEqual(parser.parse(f1_packet(overall=6), 6.6), 'accelerating')
        self.assertIsNone(parser.parse(f1_packet(kind=1, overall=7, player=255), 6.7))
        self.assertIsNone(parser.parse(f1_packet(overall=7, player=255), 6.8))
        self.assertIsNone(parser.parse(replace(f1_packet(kind=1, overall=8), 35, 'B', 255), 6.9))
        self.assertIsNone(parser.parse(f1_packet(overall=8), 7))

    def test_duplicate_reordering_and_old_session_cannot_become_fresh(self):
        parser = protocols.F1Decoder(2025)
        parser.parse(f1_packet(kind=1, overall=20), 0)
        parser.parse(f1_packet(overall=20), 0)
        for kind in (1, 6):
            for overall in (19, 20):
                with self.assertRaises(ValueError):
                    parser.parse(f1_packet(kind=kind, overall=overall), .1)
        self.assertIsNone(parser.parse(f1_packet(kind=1, uid=20), .2))
        self.assertEqual(parser.parse(f1_packet(uid=20), .3), 'accelerating')
        for kind in (1, 6):
            with self.assertRaises(ValueError):
                parser.parse(f1_packet(kind=kind, uid=10, overall=21), .4)

    def test_rejected_telemetry_does_not_advance_frame_order(self):
        parser = protocols.F1Decoder(2025)
        parser.parse(f1_packet(kind=1), 0)
        with self.assertRaises(ValueError):
            parser.parse(f1_packet(overall=5, brake=1.1), .1)
        self.assertEqual(parser.parse(f1_packet(overall=2), .2), 'accelerating')

    def test_header_byte_boundaries_versions_car_indices_and_nonfinite(self):
        data = f1_packet()
        variants = [data[:size] for size in range(29)]
        variants += [data[:-1], data + b'\0', f1_packet(year=2026),
                     replace(data, 5, 'B', 2), replace(data, 6, 'B', 255),
                     replace(data, 27, 'B', 22), replace(data, 28, 'B', 24),
                     replace(data, 7, '<Q', 0), replace(data, 15, '<f', float('nan')),
                     f1_packet(revs=101), f1_packet(drs=2), f1_packet(throttle=-.1),
                     replace(data, 31, '<f', float('inf')), replace(data, 69, '<f', float('nan')),
                     f1_packet(kind=1, paused=2), f1_packet(kind=1, spectating=2)]
        for index, packet in enumerate(variants):
            with self.subTest(index=index), self.assertRaises(ValueError):
                parser = protocols.F1Decoder(2025)
                parser.parse(f1_packet(kind=1), 0)
                parser.parse(packet, .1)

    def test_unneeded_packets_never_refresh_lighting(self):
        parser = protocols.F1Decoder(2025)
        self.assertIs(parser.parse(replace(f1_packet(), 6, 'B', 0), 0), protocols.IGNORE)


class MultiGameSocketTest(unittest.TestCase):
    def setUp(self):
        self.now = 10.0
        self.integration = games.GameIntegration(port=0, clock=lambda: self.now)
        self.integration._secret = TOKEN
        self.addCleanup(self.integration.close)
        self.sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(self.sender.close)

    def await_status(self, predicate):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            value = self.integration.snapshot()
            if predicate(value):
                return value
            time.sleep(.01)
        self.fail(f'Expected game status; got {self.integration.snapshot()}')

    def send(self, packet):
        self.sender.sendto(packet, ('127.0.0.1', self.integration.snapshot()['port']))

    def test_udp_themes_reach_only_selected_rgb_channels_with_brightness_limit(self):
        for game, packet in (('forza', forza_packet()), ('beamng', outgauge_packet()),
                             ('lfs', outgauge_packet(game='lfs'))):
            with self.subTest(game=game):
                self.integration.configure(True, [1, 8], 64, game=game)
                self.assertEqual(self.integration._receiver.socket.getsockname()[0], '127.0.0.1')
                self.send(packet)
                self.await_status(lambda state: state['fresh'])
                frames = self.integration.frames((2, 10, 0, 0, 0, 0, 0, 3))
                self.assertEqual(set(frames), {1, 8})
                self.assertEqual(len(frames[1]), 6)
                self.assertLessEqual(max(frames[1] + frames[8]), 64)
                self.now += 6
                self.assertEqual(self.integration.frames((2,) * 8), {})

    def test_f1_session_heartbeat_and_invalid_packets_do_not_refresh_sample(self):
        self.integration.configure(True, [1], 64, game='f1_26')
        self.send(f1_packet(year=2026, kind=1))
        self.send(f1_packet(year=2026))
        self.await_status(lambda state: state['fresh'])
        self.now += 4
        self.send(f1_packet(year=2026, kind=1, overall=2))
        self.await_status(lambda state: state['ignored'] == 1)
        self.send(f1_packet(year=2025, overall=3))
        self.await_status(lambda state: state['rejected'] == 1)
        self.now += 2
        self.assertFalse(self.integration.snapshot()['fresh'])
        self.assertEqual(self.integration.frames((2,) * 8), {})

    def test_bad_udp_bytes_and_repeated_packets_are_counted_without_freshness(self):
        self.integration.configure(True, [1], 64, game='forza')
        for packet in (b'', b'wrong game', b'\0' * 5000, forza_packet(rpm=float('nan'))):
            self.send(packet)
        state = self.await_status(lambda state: state['rejected'] == 4)
        self.assertEqual(state['received'], 0)
        self.assertFalse(state['fresh'])
        self.send(forza_packet())
        self.await_status(lambda state: state['fresh'])
        self.now += 4
        self.send(forza_packet())
        self.await_status(lambda state: state['rejected'] == 5)
        self.now += 2
        self.assertFalse(self.integration.snapshot()['fresh'])

    def test_switch_and_stop_close_udp_socket_and_fence_late_callbacks(self):
        self.integration.configure(True, [1], 64, game='forza')
        old = self.integration._receiver
        self.send(forza_packet())
        self.await_status(lambda state: state['fresh'])
        self.integration.configure(True, [8], 64, game='beamng')
        self.assertEqual(old.socket.fileno(), -1)
        self.assertFalse(old.worker.is_alive())
        old.accept('shift')
        old.observe('received')
        self.assertFalse(self.integration.snapshot()['fresh'])
        self.assertEqual(self.integration.snapshot()['received'], 0)
        self.integration.stop()
        self.assertFalse(self.integration.snapshot()['listening'])
        self.assertEqual(self.integration.frames((2,) * 8), {})

    def test_port_conflict_and_thread_failure_leave_no_socket_or_frames(self):
        reserved = self.enterContext(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        reserved.bind(('127.0.0.1', 0))
        with self.assertRaises(OSError):
            self.integration.configure(True, [1], 64, game='beamng', port=reserved.getsockname()[1])
        self.assertFalse(self.integration.snapshot()['enabled'])
        captured = []
        def failed_start(receiver):
            captured.append(receiver)
            raise RuntimeError('Synthetic thread failure')
        with patch.object(games.DatagramReceiver, 'start', failed_start), self.assertRaises(OSError):
            self.integration.configure(True, [1], 64, game='forza')
        self.assertEqual(captured[0].socket.fileno(), -1)
        self.assertFalse(self.integration.snapshot()['enabled'])

    def test_dota_real_http_auth_and_pause_clear_a_previous_frame(self):
        self.integration.configure(True, [1], 64, game='dota2')
        def post(event):
            peer = http.client.HTTPConnection('127.0.0.1', self.integration.snapshot()['port'], timeout=2)
            try:
                peer.request('POST', '/gsi', json.dumps(event), {'Content-Type': 'application/json'})
                result = peer.getresponse()
                result.read()
                return result.status
            finally:
                peer.close()
        self.assertEqual(post(dota_event()), 204)
        self.assertTrue(self.integration.snapshot()['fresh'])
        value = dota_event()
        value['auth']['token'] = '0' * 48
        self.assertEqual(post(value), 403)
        self.assertEqual(self.integration.snapshot()['rejected'], 1)
        value = dota_event()
        value['map']['paused'] = True
        self.assertEqual(post(value), 204)
        self.assertFalse(self.integration.snapshot()['fresh'])
        self.assertEqual(self.integration.frames((2,) * 8), {})

    def test_validation_preserves_active_listener_and_udp_export_needs_no_secret(self):
        self.integration.configure(True, [1], 64, game='forza')
        receiver = self.integration._receiver
        for changes in ({'game': 'unknown'}, {'game': []}, {'game': 'forza', 'port': True},
                        {'game': 'forza', 'port': 0}, {'game': 'forza', 'port': 5300},
                        {'game': 'forza', 'port': 65536}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.integration.configure(True, [1], 64, **changes)
            self.assertIs(self.integration._receiver, receiver)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'game.json'
            integration = games.GameIntegration(path)
            result = integration.export_config(game='lfs', port=12345)
            self.assertEqual(result['filename'], 'fanargb_light_lfs_setup.txt')
            self.assertIn('OutGauge Port 12345', result['text'])
            self.assertFalse(path.exists())
            self.assertFalse(integration.snapshot()['enabled'])

    def test_catalog_copy_isolated_and_legacy_default_remains_cs2(self):
        value = self.integration.snapshot()
        self.assertEqual(value['game'], 'cs2')
        self.assertEqual(value['catalog'][0]['id'], 'dota2')
        self.assertEqual({row['id'] for row in value['catalog']},
                         {'dota2', 'forza', 'beamng', 'lfs', 'f1_23', 'f1_24', 'f1_25', 'f1_26', 'cs2'})
        value['catalog'][0]['titles'].clear()
        self.assertEqual(self.integration.snapshot()['catalog'][0]['titles'], ['Dota 2'])
