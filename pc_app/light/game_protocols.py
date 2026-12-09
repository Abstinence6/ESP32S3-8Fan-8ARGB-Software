"""Small, explicit game adapters. Wire layouts and limitations are in GAMES.md.

Only the fields needed to choose a visual theme survive parsing. No positions,
player identifiers, raw datagrams, or game processes are exposed to the UI.
"""
from __future__ import annotations

import math
import re
import struct

FRESH_SECONDS = 5.0
MAX_DATAGRAM = 4096
# A valid control packet can change decoder state without refreshing a frame.
IGNORE = object()


def _entry(id, name, protocol, port, setup, *, transport='udp', titles=None):
    return dict(id=id, name=name, protocol=protocol, transport=transport, port=port,
                setup=setup, config_kind='cfg' if transport == 'http' else 'txt',
                titles=titles or [name])


CATALOG = (
    _entry('dota2', 'Dota 2', 'Valve GSI / Dota 2', 8768,
           'Завантажте CFG у game/dota/cfg/gamestate_integration/ у папці Dota 2. '
           'Додайте -gamestateintegration до параметрів запуску Steam і перезапустіть гру. '
           'Здоров’я, мана й команда вашого героя; меню, пауза та спостереження зупиняють кадри. '
           'CFG містить локальний секрет — не публікуйте його.', transport='http'),
    _entry('forza', 'Forza Motorsport / Horizon', 'Forza Data Out', 20055,
           'На цьому ПК: Settings → HUD and Gameplay → Data Out: On, IP: 127.0.0.1, '
           'порт як нижче. У Motorsport виберіть Sled або Dash. '
           'Підтримані пакети: 232, 311, 324, 331 байт; реакції на оберти, швидкість і ковзання. '
           'Не використовуйте порти 5200–5300. Старі Microsoft Store-версії можуть блокувати localhost; '
           'Light не змінює системні винятки. Консолі та інший ПК не підтримуються.',
           titles=['Forza Motorsport (2023)', 'Forza Motorsport 7 (сумісний Data Out)',
                   'Forza Horizon 4 (сумісний Data Out)', 'Forza Horizon 5 (сумісний Data Out)',
                   'Forza Horizon 6']),
    _entry('beamng', 'BeamNG.drive', 'OutGauge / BeamNG', 4444,
           'Options → Other → Protocols → OutGauge: увімкніть, IP: 127.0.0.1, порт як нижче. '
           'Підсвітка реагує на газ, гальма та індикатори автомобіля. '
           'OutGauge не має ознаки меню/паузи: кадри зупиняються через 5 с без пакетів.'),
    _entry('lfs', 'Live for Speed', 'OutGauge / LFS', 4444,
           'Перенесіть рядки OutGauge із завантаженої інструкції у cfg.txt гри: Mode 1, '
           'IP 127.0.0.1, порт як нижче. Mode 1 виключає повтори. '
           'Дані доступні у внутрішньому вигляді; протокол не має окремої ознаки паузи. '
           'Світло реагує на газ, гальма, пальне та індикатори.'),
    *(_entry(f'f1_{year % 100}', 'F1 25 — 2026 Season Pack' if year == 2026 else f'F1 {year % 100}',
             f'EA F1 UDP {year} / v1', 20777,
             f'Settings → Telemetry Settings: UDP Telemetry On, Broadcast Off, IP 127.0.0.1, '
             f'порт як нижче, UDP Format {year}, частота 20–60 Hz. '
             'Обраний формат має точно збігатися. Потрібні свіжі пакети Session та Car Telemetry; '
             'пауза/спостереження зупиняють кадри. Реакції на газ, гальма, DRS та індикатор перемикання.')
      for year in (2023, 2024, 2025, 2026)),
    _entry('cs2', 'Counter-Strike 2 (сумісність)', 'Valve GSI / CS2', 8767,
           'Збережіть CFG у Counter-Strike Global Offensive/game/csgo/cfg і перезапустіть гру. '
           'Збережено попередню інтеграцію: команда, здоров’я, бомба й результат раунду. '
           'CFG містить локальний секрет — не публікуйте його.', transport='http'),
)


def catalog():
    # Callers may serialize or edit their copy without changing the registry.
    return [dict(entry, titles=list(entry['titles'])) for entry in CATALOG]


def selection(game='cs2', port=None):
    if type(game) is not str:
        raise ValueError('Choose a supported game.')
    entry = next((row for row in CATALOG if row['id'] == game), None)
    if entry is None:
        raise ValueError('Choose a supported game.')
    if port is not None and (type(port) is not int or not 1 <= port <= 65535):
        raise ValueError('Choose a local game port between 1 and 65535.')
    resolved = entry['port'] if port is None else port
    if game == 'forza' and 5200 <= resolved <= 5300:
        raise ValueError('Forza uses ports 5200–5300 internally; choose another port.')
    return dict(entry, titles=list(entry['titles'])), resolved


def _obj(value):
    return value if type(value) is dict else {}


def dota2_theme(data):
    provider, player, hero, game_map = (_obj(data.get(key)) for key in ('provider', 'player', 'hero', 'map'))
    appid = provider.get('appid')
    if not (type(appid) is int and appid == 570 or type(appid) is str and appid == '570'):
        return None
    # Dota's provider does not contain the local Steam ID. Spectator data uses
    # nested team/player maps instead of these flat player and hero objects.
    steamid = player.get('steamid')
    if not isinstance(steamid, str) or not re.fullmatch(r'[0-9]{1,20}', steamid):
        return None
    if player.get('activity') != 'playing' or game_map.get('paused') is not False:
        return None
    team = player.get('team_name')
    if team not in ('radiant', 'dire'):
        return None
    state = game_map.get('game_state')
    if state not in ('DOTA_GAMERULES_STATE_PRE_GAME', 'DOTA_GAMERULES_STATE_GAME_IN_PROGRESS'):
        return None
    if type(hero.get('id')) is not int or not 1 <= hero['id'] <= 10000 or type(hero.get('alive')) is not bool:
        return None
    health, mana = hero.get('health_percent'), hero.get('mana_percent')
    if any(type(value) is not int or not 0 <= value <= 100 for value in (health, mana)):
        return None
    if not hero['alive'] or health == 0:
        return 'defeat'
    if health <= 30:
        return 'danger'
    if mana <= 20:
        return 'mana'
    return team


def _finite(*values):
    if not all(math.isfinite(value) for value in values):
        raise ValueError('Non-finite telemetry value.')


def _forward(previous, current):
    """Unsigned packet counters wrap; old/duplicate packets never add freshness."""
    return previous is None or 0 < ((current - previous) & 0xffffffff) < 0x80000000


class ForzaDecoder:
    """Common Sled prefix only; Horizon's extra Dash fields are not guessed."""
    def __init__(self):
        self._stamp = self._received_at = None

    def parse(self, data, now):
        if len(data) not in (232, 311, 324, 331):
            raise ValueError('Expected a 232/311/324/331-byte Forza packet.')
        active, stamp = struct.unpack_from('<iI', data)
        values = struct.unpack_from('<27f', data, 8)
        _finite(*values)
        maximum, idle, rpm = values[:3]
        if active not in (0, 1) or not (0 <= maximum <= 100000 and 0 <= idle <= 100000 and 0 <= rpm <= 100000):
            raise ValueError('Invalid Forza race/RPM values.')
        if self._received_at is not None and now - self._received_at <= FRESH_SECONDS and not _forward(self._stamp, stamp):
            # A stopped game may repeat its last timestamp. It can clear a
            # theme, but must not erase ordering and admit a late active packet.
            if active or stamp != self._stamp:
                raise ValueError('Repeated or out-of-order Forza packet.')
        self._stamp, self._received_at = stamp, now
        if not active:
            return None
        speed = math.hypot(*values[6:9])
        slip = max(abs(value) for value in values[19:23])
        if slip > 1.0 and speed > 3:
            return 'slip'
        if maximum > 0 and rpm >= .92 * maximum:
            return 'shift'
        if maximum > 0 and rpm >= .65 * maximum:
            return 'accelerating'
        return 'cruise'


class OutGaugeDecoder:
    def __init__(self, game):
        self.game = game
        self._stamp = self._received_at = None

    def parse(self, data, now):
        if len(data) not in (92, 96):
            raise ValueError('Expected a 92/96-byte OutGauge packet.')
        stamp, car, flags, gear, player = struct.unpack_from('<I4sHBB', data)
        speed, rpm, turbo, engine, fuel, oil_pressure, oil_temp = struct.unpack_from('<7f', data, 12)
        dash, shown = struct.unpack_from('<II', data, 40)
        throttle, brake, clutch = struct.unpack_from('<3f', data, 48)
        _finite(speed, rpm, turbo, engine, fuel, oil_pressure, oil_temp, throttle, brake, clutch)
        if (not 0 <= speed <= 10000 or not 0 <= rpm <= 100000 or gear > 64
                or any(not 0 <= value <= 1 for value in (fuel, throttle, brake, clutch))):
            raise ValueError('Invalid OutGauge vehicle values.')
        if self.game == 'beamng':
            if car != b'beam':
                raise ValueError('Expected BeamNG OutGauge data.')
            # BeamNG documents Time and PLID as always zero.
        elif not re.fullmatch(rb'[A-Za-z0-9]{1,4}\x00{0,3}', car):
            raise ValueError('Invalid LFS vehicle code.')
        elif self._received_at is not None and now - self._received_at <= FRESH_SECONDS and not _forward(self._stamp, stamp):
            raise ValueError('Repeated or out-of-order OutGauge packet.')
        self._stamp, self._received_at = stamp, now
        lights = shown & dash
        if brake >= .5:
            return 'braking'
        if lights & 1:
            return 'shift'
        if lights & (256 | 512):
            return 'warning'
        if 0 < fuel <= .1:
            return 'fuel'
        return 'accelerating' if throttle >= .7 else 'cruise'


# Exact EA version-1 layouts, including the 2026 Season Pack's 24-car grid
# and single-byte engine temperature. See official EA attachments in GAMES.md.
F1_LAYOUTS = {2023: (644, 22, 60), 2024: (753, 22, 60),
              2025: (753, 22, 60), 2026: (926, 24, 59)}
F1_HEADER = struct.Struct('<HBBBBBQfIIBB')


class F1Decoder:
    def __init__(self, year):
        self.year = year
        self._uid = self._session_at = None
        self._active, self._player = False, None
        self._frames = {}
        self._retired = []

    def parse(self, data, now):
        if len(data) < F1_HEADER.size:
            raise ValueError('Truncated F1 header.')
        format_, game_year, major, minor, version, kind, uid, elapsed, frame, overall, player, secondary = F1_HEADER.unpack_from(data)
        session_size, cars, row_size = F1_LAYOUTS[self.year]
        # packetFormat governs the bytes. The 2026 Season Pack is an F1 25
        # product: the latest Season 8 PDF gives gameYear=25, older TXT says 26.
        game_years = (25, 26) if self.year == 2026 else (self.year % 100,)
        if format_ != self.year or game_year not in game_years or version != 1 or not uid or not math.isfinite(elapsed):
            raise ValueError('Unsupported F1 format, packet version, or session.')
        if kind > (16 if self.year == 2026 else 15 if self.year == 2025 else 14 if self.year == 2024 else 13):
            raise ValueError('Unknown F1 packet type.')
        if player != 255 and player >= cars or secondary != 255 and secondary >= cars:
            raise ValueError('Invalid F1 player index.')
        if kind not in (1, 6):
            return IGNORE
        expected = session_size if kind == 1 else F1_HEADER.size + cars * row_size + 3
        if len(data) != expected:
            raise ValueError('Incorrect F1 packet size for the selected year.')
        if uid in self._retired:
            raise ValueError('F1 packet belongs to a previous session.')
        if kind == 1:
            session_type, paused, spectating = data[35], data[43], data[44]
            if paused not in (0, 1) or spectating not in (0, 1) or data[47] > 21:
                raise ValueError('Invalid F1 session state.')
            changed = self._uid != uid
            if changed:
                if self._uid is not None:
                    self._retired = (self._retired + [self._uid])[-8:]
                self._uid, self._frames = uid, {}
            if not _forward(self._frames.get(kind), overall):
                raise ValueError('Repeated or out-of-order F1 session packet.')
            self._frames[kind] = overall
            was_active, old_player = self._active, self._player
            self._active = bool(1 <= session_type <= (13 if self.year == 2023 else 18)
                                and not paused and not spectating and player < cars)
            self._player, self._session_at = player, now
            # A session heartbeat must not renew stale telemetry's lifetime.
            return None if changed or not self._active or not was_active or old_player != player else IGNORE
        if uid != self._uid:
            return IGNORE  # Await a matching Session packet; never guess a car.
        if not _forward(self._frames.get(kind), overall):
            raise ValueError('Repeated or out-of-order F1 telemetry packet.')
        offset = F1_HEADER.size + player * row_size if player < cars else None
        if offset is None:
            return None
        speed, throttle, steer, brake, clutch, gear, rpm, drs, revs = struct.unpack_from('<HfffBbHBB', data, offset)
        pressures = struct.unpack_from('<4f', data, offset + (39 if self.year == 2026 else 40))
        _finite(throttle, steer, brake, *pressures)
        if (not 0 <= throttle <= 1 or not -1 <= steer <= 1 or not 0 <= brake <= 1
                or clutch > 100 or not -1 <= gear <= 8 or drs > 1 or revs > 100
                or any(not 0 <= pressure <= 1000 for pressure in pressures)):
            raise ValueError('Invalid F1 telemetry values.')
        self._frames[kind] = overall
        if (not self._active or player != self._player or self._session_at is None
                or not 0 <= now - self._session_at <= FRESH_SECONDS):
            return None
        if brake >= .5:
            return 'braking'
        if revs >= 90:
            return 'shift'
        if drs:
            return 'drs'
        return 'accelerating' if throttle >= .7 else 'cruise'


def decoder(game):
    if game == 'forza':
        return ForzaDecoder()
    if game in ('beamng', 'lfs'):
        return OutGaugeDecoder(game)
    if game in ('f1_23', 'f1_24', 'f1_25', 'f1_26'):
        return F1Decoder(2000 + int(game[-2:]))
    raise ValueError('The selected game has no UDP decoder.')


def setup_text(game, port):
    entry, port = selection(game, port)
    result = f"FanARGB Light — {entry['name']}\n{entry['protocol']}\n\n{entry['setup']}\n\nIP: 127.0.0.1\nPort: {port}\n"
    if game == 'lfs':
        result += f'\nOutGauge Mode 1\nOutGauge Delay 5\nOutGauge IP 127.0.0.1\nOutGauge Port {port}\nOutGauge ID 0\n'
    result += ('\nУвімкніть інтеграцію кнопкою в Light після підключення USB або сполученого LAN.\n'
               'Гра має працювати на цьому самому ПК. Light не редагує файли гри, не встановлює плагіни '
               'та не відкриває порт у локальну мережу.\n')
    return result
