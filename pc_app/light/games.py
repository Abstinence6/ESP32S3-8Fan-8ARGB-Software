"""Opt-in Counter-Strike 2 GSI input for Light's shared RGB stream owner.

The listener is loopback-only, bounded and token protected. It stores only a
small visual theme, never raw game payloads, player identifiers or positions.
"""
from __future__ import annotations

import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import socket
import threading
import time

from ..argb_effects import render_effect

PORT = 8767
FRESH_SECONDS = 5.0
MAX_BODY = 16 * 1024
MAX_HEADERS = 8 * 1024
REQUEST_SECONDS = 1.0
THEMES = {
    'blue': ('Wave', (20, 100, 255), (0, 230, 255), 1.0),
    'amber': ('Wave', (255, 100, 0), (255, 210, 30), 1.2),
    'active': ('Breathe', (20, 100, 255), (120, 20, 255), 1.0),
    'danger': ('Breathe', (255, 10, 0), (100, 0, 0), 2.5),
    'victory': ('Comet', (0, 255, 70), (180, 255, 90), 1.8),
    'defeat': ('Breathe', (110, 0, 0), (255, 20, 0), .6),
    'planted': ('Scanner', (255, 100, 0), (255, 0, 0), 2.2),
}


def _obj(value):
    return value if type(value) is dict else {}


def cs2_theme(data):
    provider, player, game_map, round_state = (_obj(data.get(key)) for key in ('provider', 'player', 'map', 'round'))
    appid = provider.get('appid')
    if not (type(appid) is int and appid == 730 or type(appid) is str and appid == '730'):
        return None
    own = provider.get('steamid')
    if not isinstance(own, str) or not re.fullmatch(r'[0-9]{1,20}', own) or player.get('steamid') != own:
        return None
    if player.get('activity') != 'playing' or game_map.get('phase') not in ('live', 'warmup'):
        return None
    team = player.get('team')
    health = _obj(player.get('state')).get('health')
    if type(health) is not int or not 0 <= health <= 100:
        return None
    if round_state.get('phase') == 'over' and team in ('CT', 'T') and round_state.get('win_team') in ('CT', 'T'):
        return 'victory' if team == round_state['win_team'] else 'defeat'
    if health == 0:
        return 'defeat'
    if health <= 30:
        return 'danger'
    if round_state.get('bomb') == 'planted':
        return 'planted'
    return 'blue' if team == 'CT' else 'amber' if team == 'T' else 'active'


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate GSI field.')
        result[key] = value
    return result


def _bounded(value, depth=0):
    if depth > 8:
        raise ValueError('GSI nesting exceeds the limit.')
    if isinstance(value, (dict, list)):
        if len(value) > 128:
            raise ValueError('GSI collection exceeds the limit.')
        for item in value.values() if isinstance(value, dict) else value:
            _bounded(item, depth + 1)
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError('Non-finite GSI number.')


def decode_event(body, secret):
    if not isinstance(body, bytes) or len(body) > MAX_BODY:
        raise ValueError('GSI body exceeds the limit.')
    data = json.loads(body, object_pairs_hook=_unique)
    if type(data) is not dict:
        raise ValueError('Expected a GSI object.')
    _bounded(data)
    token = _obj(data.get('auth')).get('token')
    if not isinstance(token, str) or not re.fullmatch('[0-9a-f]{48}', token) or not hmac.compare_digest(token, secret):
        raise PermissionError('Invalid GSI token.')
    return cs2_theme(data)


def config_text(secret, port=PORT):
    if not re.fullmatch('[0-9a-f]{48}', secret) or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('Invalid local GSI configuration.')
    return ('"FanARGB Light CS2"\n{\n'
            f'    "uri" "http://127.0.0.1:{port}/gsi"\n'
            '    "timeout" "1.0"\n    "buffer" "0.2"\n    "throttle" "0.2"\n    "heartbeat" "2.0"\n'
            f'    "auth" {{ "token" "{secret}" }}\n'
            '    "data" { "provider" "1" "map" "1" "round" "1" "player_id" "1" "player_state" "1" }\n}\n')


class EventReceiver:
    """One bounded request at a time; no unbounded worker or request queue."""
    def __init__(self, secret, accept, *, port=PORT):
        self.secret, self.accept = secret, accept
        self.closed = threading.Event()
        self._peer_lock, self._peer = threading.Lock(), None
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            self.socket.bind(('127.0.0.1', port))
            self.socket.listen(4)
            self.socket.settimeout(.1)
            self.port = self.socket.getsockname()[1]
        except BaseException:
            self.socket.close()
            raise
        self.worker = threading.Thread(target=self._serve, name='LightCS2', daemon=True)

    def start(self):
        self.worker.start()

    def _request(self, peer):
        deadline, buffer = time.monotonic() + REQUEST_SECONDS, b''

        def receive(limit):
            remaining = deadline - time.monotonic()
            if self.closed.is_set() or remaining <= 0:
                raise TimeoutError('Expired GSI request.')
            peer.settimeout(remaining)
            data = peer.recv(min(4096, limit))
            if not data:
                raise ValueError('Incomplete GSI request.')
            return data

        while b'\r\n\r\n' not in buffer:
            if len(buffer) >= MAX_HEADERS:
                raise ValueError('GSI headers exceed the limit.')
            buffer += receive(MAX_HEADERS - len(buffer))
        raw, body = buffer.split(b'\r\n\r\n', 1)
        lines = raw.decode('ascii').split('\r\n')
        if lines[0] not in ('POST /gsi HTTP/1.0', 'POST /gsi HTTP/1.1'):
            raise ValueError('Unsupported GSI request.')
        headers = {}
        for line in lines[1:]:
            name, separator, value = line.partition(':')
            if not separator or not re.fullmatch('[A-Za-z0-9-]+', name):
                raise ValueError('Invalid GSI header.')
            name = name.lower()
            if name in headers:
                raise ValueError('Duplicate GSI header.')
            headers[name] = value.strip()
        if (headers.get('host') != f'127.0.0.1:{self.port}'
                or any(key in headers for key in ('origin', 'transfer-encoding', 'content-encoding', 'expect'))
                or headers.get('content-type', '').lower().split(';')[0].strip() != 'application/json'
                or not re.fullmatch('[0-9]{1,5}', headers.get('content-length', ''))):
            raise ValueError('Invalid GSI request framing.')
        length = int(headers['content-length'])
        if not 1 <= length <= MAX_BODY or len(body) > length:
            raise ValueError('GSI body exceeds the limit.')
        while len(body) < length:
            body += receive(length - len(body))
        theme = decode_event(body, self.secret)
        if not self.closed.is_set():
            self.accept(theme)

    def _serve(self):
        while not self.closed.is_set():
            try:
                peer, _ = self.socket.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with self._peer_lock:
                if self.closed.is_set():
                    peer.close()
                    return
                self._peer = peer
            with peer:
                status = '204 No Content'
                try:
                    self._request(peer)
                except PermissionError:
                    status = '403 Forbidden'
                except (OSError, ValueError, UnicodeError, RecursionError):
                    status = '400 Bad Request'
                try:
                    peer.settimeout(.05)
                    peer.sendall(f'HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\nCache-Control: no-store\r\n\r\n'.encode('ascii'))
                except OSError:
                    pass
            with self._peer_lock:
                self._peer = None

    def close(self):
        self.closed.set()
        self.socket.close()
        with self._peer_lock:
            if self._peer is not None:
                try:
                    self._peer.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        if self.worker.ident is not None and self.worker is not threading.current_thread():
            self.worker.join(1.0)


class GameIntegration:
    def __init__(self, settings: Path | None = None, *, port=PORT, clock=time.monotonic):
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError('Invalid local GSI port.')
        self.settings = None if settings is None else Path(settings)
        self.port, self.clock = port, clock
        self._secret = None
        self._receiver = None
        self._lock = threading.Lock()
        self._generation = 0
        self._latest = (None, None)
        self._channels, self._brightness = [], 64
        self._error = None

    def _token(self):
        if self._secret is not None:
            return self._secret
        token = None
        if self.settings is not None and self.settings.exists():
            if self.settings.stat().st_size > 1024:
                raise ValueError('Invalid local GSI settings.')
            value = json.loads(self.settings.read_text(encoding='utf-8'), object_pairs_hook=_unique)
            if type(value) is not dict or value.keys() != {'version', 'token'} or type(value['version']) is not int or value['version'] != 1:
                raise ValueError('Invalid local GSI settings.')
            token = value['token']
            if not isinstance(token, str) or not re.fullmatch('[0-9a-f]{48}', token):
                raise ValueError('Invalid local GSI token.')
        if token is None:
            token = secrets.token_hex(24)
            if self.settings is not None:
                self.settings.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.settings.with_name(self.settings.name + '.' + secrets.token_hex(8) + '.tmp')
                try:
                    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, 'w', encoding='utf-8') as output:
                        json.dump(dict(version=1, token=token), output, separators=(',', ':'))
                        output.flush()
                        os.fsync(output.fileno())
                    os.replace(temporary, self.settings)
                finally:
                    temporary.unlink(missing_ok=True)
        self._secret = token
        return token

    def export_config(self):
        return dict(filename='gamestate_integration_fanargb_light.cfg', text=config_text(self._token(), self.port or PORT))

    def configure(self, enabled, channels, brightness):
        if (type(enabled) is not bool or type(channels) is not list or not 1 <= len(channels) <= 8
                or any(type(ch) is not int or not 1 <= ch <= 8 for ch in channels)
                or len(set(channels)) != len(channels)
                or type(brightness) is not int or not 0 <= brightness <= 255):
            raise ValueError('Choose unique game channels and brightness between 0 and 255.')
        self.stop()
        self._channels, self._brightness, self._error = list(channels), brightness, None
        if not enabled:
            return self.snapshot()
        generation = self._generation

        def accept(theme):
            with self._lock:
                if generation == self._generation:
                    self._latest = theme, self.clock()

        try:
            self._receiver = EventReceiver(self._token(), accept, port=self.port)
            self._receiver.start()
        except (OSError, ValueError, RuntimeError) as exc:
            self.stop()
            self._error = 'Could not start the local Counter-Strike 2 receiver.'
            if isinstance(exc, RuntimeError):
                raise OSError(self._error) from exc
            raise
        return self.snapshot()

    def stop(self):
        with self._lock:
            self._generation += 1
            self._latest = None, None
        receiver, self._receiver = self._receiver, None
        if receiver is not None:
            receiver.close()

    close = stop

    def snapshot(self):
        with self._lock:
            theme, stamp = self._latest
        age = None if stamp is None else max(0.0, self.clock() - stamp)
        active = self._receiver is not None
        fresh = bool(active and theme is not None and age is not None and age <= FRESH_SECONDS)
        return dict(game='cs2', enabled=active, listening=active, channels=list(self._channels),
                    brightness=self._brightness, port=self._receiver.port if active else (self.port or PORT),
                    fresh=fresh, theme=theme if fresh else None, age_seconds=age, error=self._error)

    def frames(self, counts, now=None):
        now = self.clock() if now is None else now
        with self._lock:
            theme, stamp = self._latest
        if self._receiver is None or theme is None or stamp is None or not 0 <= now - stamp <= FRESH_SECONDS:
            return {}
        if isinstance(counts, (tuple, list)) and len(counts) == 8:
            counts = dict(enumerate(counts, 1))
        if not isinstance(counts, dict):
            return {}
        mode, primary, secondary, speed = THEMES[theme]
        return {ch: render_effect(mode, count, now, primary, secondary, self._brightness, speed)
                for ch in self._channels if type(count := counts.get(ch)) is int and 1 <= count <= 170}
