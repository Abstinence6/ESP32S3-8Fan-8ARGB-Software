"""C6 LAN API 2, with typed operations and no USB console forwarding."""
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
from secrets import token_hex
from tempfile import NamedTemporaryFile
from threading import Event, Lock
import time
from typing import Any

from ..lan_control import C6_TARGETS, LIMIT, LanPort, address, verify_lan_identity
from ..lan_discovery import discover_controllers, find_identity
from ..network_diagnostics import device_id
from . import gpio, lighting, lighting_effects
from .transport import CHANNELS, RequestError, _parse_led_counts, _parse_zone, _plan, _validate_action

LIGHTING_ACTIONS = frozenset(lighting.FIELDS) | {'effect_get', 'effect_save', 'budget_get'}
GPIO_OFFER_SECONDS = 120

POLL_SECONDS = 4.0  # Also keeps the firmware's 20-second idle timeout from expiring in the tray.
RETRY_SECONDS = 2.0
RETRY_MAX_SECONDS = 30.0
AUTO_DISCOVERY_SECONDS = 10.0
HEARTBEAT_SECONDS = 5.0


def _retry_delay(attempts):
    """Keep trying a verified controller without flooding an offline network."""
    return min(RETRY_MAX_SECONDS, RETRY_SECONDS * (2 ** min(attempts, 4)))


@dataclass(frozen=True)
class Selection:
    ip: str
    device_id: str | None
    target: str | None

    @classmethod
    def parse(cls, ip, device_id_value, target):
        if type(ip) is not str or len(ip) > 15 or (device_id_value is None) != (target is None):
            raise RequestError('Choose a discovered ESP32-C6 or enter its local IPv4 address.')
        if device_id_value is not None and (type(device_id_value) is not str or
                device_id(device_id_value) != device_id_value or target not in C6_TARGETS):
            raise RequestError('Invalid C6 LAN identity.')
        try:
            canonical = address(ip)
        except ValueError as exc:
            raise RequestError('Enter a private IPv4 address for the ESP32-C6.') from exc
        if canonical != ip:
            raise RequestError('Enter the exact IPv4 address without whitespace.')
        return cls(ip, device_id_value, target)


class LanRejected(RequestError):
    """The firmware explicitly rejected an operation; the connection is still usable."""


class C6Wire:
    def __init__(self, port, cancelled, capabilities):
        self.port, self.cancelled = port, cancelled
        self.capabilities = capabilities
        self._command = None

    def close(self):
        self.port.close()

    def _reply(self, command, match):
        if self.cancelled.is_set():
            raise OSError('LAN connection cancelled.')
        self.port.write((command + '\n').encode('ascii'))
        deadline = time.monotonic() + 1.0
        pending = bytearray()
        while time.monotonic() < deadline and not self.cancelled.is_set():
            count = self.port.in_waiting
            if count:
                pending.extend(self.port.read(count))
                if len(pending) > LIMIT:
                    break
                if pending.endswith(b'\n'):
                    try:
                        lines = pending.decode('ascii').splitlines()
                    except UnicodeDecodeError as exc:
                        raise OSError('Invalid C6 LAN reply encoding.') from exc
                    if len(lines) == 1 and lines[0].startswith('ERR LAN '):
                        reason = {
                            'ERR LAN ARGB streamed': 'An external RGB stream owns an affected output.',
                            'ERR LAN GPIO pending': 'Apply the pending GPIO configuration over USB first.',
                            'ERR LAN OTA busy': 'Firmware maintenance owns the controller.',
                        }.get(lines[0], 'The controller refused the LAN operation.')
                        raise LanRejected(reason, 409)
                    if lines and match(lines):
                        return lines
            else:
                self.cancelled.wait(.005)
        raise OSError('C6 LAN did not return a complete reply.')

    def zones(self):
        return self._reply('ARGBSTATE?', lambda lines: lines[-1] == 'ARGBSTATE_END')

    def apply(self, command):
        self._reply(command, lambda lines: lines == ['OK'])

    def _read_zones(self):
        return _read_zones(self)

    def _version(self):
        return self.capabilities

    def _led_counts(self):
        return _parse_led_counts(self._record('LEDS', 'LEDCOUNTS '))

    def _record(self, command, prefix):
        return self._reply(command, lambda lines: len(lines) == 1 and lines[0].startswith(prefix))[0]

    def _write(self, command):
        if self._command is not None:
            raise OSError('A C6 LAN operation is already pending.')
        self._command = command

    def _expect(self, response, operation):
        command, self._command = self._command, None
        if command is None:
            raise OSError(f'No C6 LAN command for {operation}.')
        self._reply(command, lambda lines: lines == [response])


def _read_zones(wire):
    lines = wire.zones()
    try:
        if len(lines) != len(CHANNELS) + 1 or lines[-1] != 'ARGBSTATE_END':
            raise ValueError('Incomplete zones')
        zones = {}
        for line in lines[:-1]:
            if not line.startswith('ARGBZONE '):
                raise ValueError('Unexpected zone record')
            row = _parse_zone(line)
            zones[row['channel']] = row
        if zones.keys() == set(CHANNELS):
            return [zones[ch] for ch in CHANNELS]
    except (KeyError, ValueError) as exc:
        raise OSError('Invalid C6 LAN lighting readback.') from exc
    raise OSError('Missing or duplicate C6 LAN lighting channel.')


def _open(selection, cancelled):
    port = LanPort(selection.ip)
    try:
        capabilities = verify_lan_identity(port, cancelled, selection.device_id, selection.target,
                                           allowed_targets=C6_TARGETS, replay_readback=False)
        return C6Wire(port, cancelled, capabilities), Selection(port.ip, port.device_id, port.target)
    except BaseException:
        port.close()
        raise


def _connect(selection, cancelled, rediscover):
    try:
        return _open(selection, cancelled)
    except (OSError, ValueError):
        if not rediscover or cancelled.is_set():
            raise
    found = find_identity(discover_controllers(cancelled), selection.device_id)
    if found is None or found.target != selection.target or cancelled.is_set():
        raise OSError('The previously verified C6 LAN identity was not found.')
    return _open(Selection(found.ip, found.device_id, found.target), cancelled)


class LightLan:
    """The HTTP owner serializes actions; the worker only browses and opens sockets."""
    def __init__(self, *, connect=_connect, discover=discover_controllers, connection_settings=None):
        self._connect, self._discover = connect, discover
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='LightLAN')
        self._search_cancel = Event()
        self._search = self._opening = None
        self._opening_automatic = False
        self._cancel = None
        self._selection = None
        self._wire = self._session = self._gpio_offer = None
        self._channels = []
        self._candidates = []
        self._error = self._search_error = None
        self._poll_at = self._retry_at = 0.0
        self._attempts = 0
        self._reconnecting = False
        self._tray = None
        self._lock = Lock()
        self._connection_settings = connection_settings
        self._remembered = self._load_selection()
        self._auto_enabled = True
        self._auto_paused = self._auto_ambiguous = False
        self._auto_search_at = 0.0
        self._search_generation = self._auto_search_generation = 0
        self._heartbeat_at = 0.0

    def _load_selection(self):
        if self._connection_settings is None:
            return None
        try:
            with self._connection_settings.open('rb') as source:
                raw = source.read(4097)
            if len(raw) > 4096:
                return None
            data = json.loads(raw)
            selection = Selection.parse(data['ip'], data['device_id'], data['target'])
            return selection if selection.device_id is not None else None
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            return None

    def _remember_selection(self, selection):
        if selection.device_id is None:
            return
        self._remembered = selection
        path = self._connection_settings
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False)
        name = Path(temporary.name)
        try:
            with temporary:
                json.dump(asdict(selection), temporary)
            name.replace(path)
        finally:
            name.unlink(missing_ok=True)

    def set_auto_connect(self, enabled):
        self._auto_enabled = enabled
        self._auto_paused = not enabled
        self._auto_search_at = 0.0
        if not enabled:
            self._reconnecting = False
            if self._opening is not None and self._opening_automatic:
                self._cancel.set()
                self._opening.cancel()  # Also stop a worker still queued behind discovery.
                self._selection = self._error = None
                # Keep the future reserved until service() closes any late wire.
        elif self._selection is not None and self._wire is None and self._opening is None:
            self._reconnecting = True
            self._retry_at = 0.0

    def service_auto_connect(self):
        """Select only an already verified identity or one unambiguous C6 advertisement."""
        if not self._auto_enabled or self._auto_paused or self.reserved:
            return False
        if self._remembered is not None:
            self._selection = self._remembered
            self._cancel = Event()
            self._error = None
            self._attempts = 0
            self._reconnecting = True
            self._start_open(rediscover=True, automatic=True)
            return True
        if self._search_generation != self._auto_search_generation:
            self._auto_search_generation = self._search_generation
            identities = {(item.device_id, item.ip, item.target) for item in self._candidates}
            self._auto_ambiguous = len(identities) > 1
            if len(identities) == 1:
                identifier, ip, target = next(iter(identities))
                self.connect(self.validate_selection(ip, identifier, target), automatic=True)
                return True
        now = time.monotonic()
        if self._search is None and now >= self._auto_search_at:
            self._auto_search_at = now + AUTO_DISCOVERY_SECONDS
            self.discover()
        return False

    @property
    def reserved(self):
        return self._selection is not None or self._opening is not None

    def discover(self):
        if self._search is not None:
            raise RequestError('LAN discovery is already running.', 409)
        self._search_error = None
        self._candidates = []
        self._search = self._executor.submit(self._discover, self._search_cancel)

    def validate_selection(self, ip, device_id, target):
        if self.reserved:
            raise RequestError('Disconnect the current LAN selection first.', 409)
        selection = Selection.parse(ip, device_id, target)
        if selection.device_id is not None and selection != self._remembered:
            try:
                found = find_identity(self._candidates, selection.device_id)
            except OSError as exc:
                raise RequestError(str(exc), 409) from exc
            if found is None or (found.ip, found.target) != (selection.ip, selection.target):
                raise RequestError('The LAN discovery selection changed; search again.', 409)
        return selection

    def connect(self, selection, *, automatic=False):
        self._auto_paused = self._auto_ambiguous = False
        self._selection = selection
        self._cancel = Event()
        self._error = None
        self._attempts = 0
        self._start_open(rediscover=False, automatic=automatic)

    def _start_open(self, *, rediscover, automatic):
        self._opening_automatic = automatic
        self._opening = self._executor.submit(self._open_ready, self._selection, self._cancel, rediscover)

    def _open_ready(self, selection, cancelled, rediscover):
        wire, verified = self._connect(selection, cancelled, rediscover)
        try:
            return wire, verified, _read_zones(wire)
        except BaseException:
            wire.close()
            raise

    def _retire(self):
        wire, self._wire = self._wire, None
        self._session = self._gpio_offer = None
        self._channels = []
        self._heartbeat_at = 0.0
        if wire is not None:
            wire.close()

    def disconnect(self):
        self._auto_paused = True
        if self._cancel is not None:
            self._cancel.set()
        self._retire()
        self._selection = self._error = None
        self._reconnecting = False
        with self._lock:
            self._tray = None

    def close(self):
        self.disconnect()
        self._search_cancel.set()
        self._executor.shutdown(wait=True)
        self.service()

    def _lost(self):
        self._retire()
        self._error = 'Зв’язок з ESP32-C6 через LAN втрачено.'
        self._reconnecting = self._auto_enabled and not self._auto_paused
        self._attempts = 0
        self._retry_at = time.monotonic() + RETRY_SECONDS

    def service(self):
        if self._search is not None and self._search.done():
            future, self._search = self._search, None
            try:
                self._candidates = [item for item in future.result() if item.target in C6_TARGETS]
                self._search_generation += 1
            except (ImportError, OSError, ValueError):
                self._search_error = 'Пошук mDNS недоступний. Введіть IPv4-адресу вручну.'
        now = time.monotonic()
        if self._opening is not None and self._opening.done():
            future, self._opening = self._opening, None
            self._opening_automatic = False
            try:
                wire, verified, channels = future.result()
            except (CancelledError, RequestError, OSError, ValueError, ImportError):
                if self._selection is not None:
                    self._error = 'Не вдалося підтвердити ESP32-C6 у локальній мережі.'
                    if self._reconnecting:
                        self._retry_at = now + _retry_delay(self._attempts)
                    else:
                        self._selection = None
            else:
                if self._selection is None:
                    wire.close()
                else:
                    self._wire, self._selection, self._channels = wire, verified, channels
                    self._session = token_hex(16)
                    self._error = None
                    self._reconnecting = False
                    self._poll_at = now + POLL_SECONDS
                    self._heartbeat_at = now
                    try:
                        self._remember_selection(verified)
                    except OSError:
                        self._error = 'Підключено, але не вдалося зберегти LAN-підключення.'
        if self._opening is None and self._reconnecting and now >= self._retry_at:
            self._attempts += 1
            self._start_open(rediscover=True, automatic=True)
        if self._wire is not None and now >= self._poll_at:
            try:
                self._channels = _read_zones(self._wire)
            except (OSError, LanRejected):
                self._lost()
            else:
                self._poll_at = now + POLL_SECONDS
        if self._wire is not None and now >= self._heartbeat_at:
            self._heartbeat_at = now + HEARTBEAT_SECONDS
            caps = getattr(self._wire, 'capabilities', {})
            if caps.get('PC_HEARTBEAT') == '1' and caps.get('PC_TIMEOUT_MS') == '30000':
                try:
                    self._wire._reply('PCHEARTBEAT', lambda lines: lines == ['OK PCHEARTBEAT'])
                except (OSError, LanRejected):
                    self._lost()
        with self._lock:
            self._tray = f'LAN connected · {self._selection.ip}' if self._wire and self._selection else (
                'Connecting via LAN' if self.reserved else None)

    def tray_state(self):
        with self._lock:
            return self._tray

    def state(self) -> dict[str, Any]:
        return dict(reserved=self.reserved, connecting=self._opening is not None or self._reconnecting,
                    searching=self._search is not None, search_error=self._search_error,
                    candidates=[asdict(item) for item in self._candidates], error=self._error,
                    identity=asdict(self._selection) if self._session and self._selection else None,
                    remembered_identity=asdict(self._remembered) if self._remembered is not None else None,
                    session=self._session, channels=self._channels, advanced=self._advanced(), release=self._release(),
                    auto_connect=dict(remembered=self._remembered is not None, ambiguous=self._auto_ambiguous,
                                      armed=self._auto_enabled and not self._auto_paused))

    def _advanced(self):
        return getattr(self._wire, 'capabilities', {}).get('LIGHT_CTL') == '1'

    def _release(self):
        value = getattr(self._wire, 'capabilities', {}).get('RELEASE') if self._advanced() else None
        if type(value) is str and re.fullmatch(r'[1-9][0-9]{0,9}', value) and int(value) <= 0xffffffff:
            return int(value)
        return None

    def _session_wire(self, session, *, advanced=False):
        if type(session) is not str or not re.fullmatch(r'[0-9a-f]{32}', session):
            raise RequestError('Supply the current LAN session.')
        wire = self._wire
        if wire is None or session != self._session:
            raise RequestError('LAN connection changed; read the controller again.', 409)
        if advanced and not self._advanced():
            raise RequestError('This C6 firmware supports basic LAN lighting only.', 409)
        return wire

    def apply(self, session, channel, kind, value):
        wire = self._session_wire(session)
        if kind == 'brightness' and not self._advanced():
            raise RequestError('This C6 firmware supports basic LAN lighting only.')
        value = _validate_action(channel, kind, value)
        try:
            before = _read_zones(wire)
            self._channels = before
            row = before[channel - 1]
            if not row['available'] or row['effect'] == 'external':
                raise RequestError('This ARGB channel is unavailable or owned by an external stream.', 409)
            command, expected = _plan(channel, kind, value, row)
            if command is None:
                return
            wire.apply(command)
            self._channels = _read_zones(wire)
            row = self._channels[channel - 1]
            self._poll_at = time.monotonic() + POLL_SECONDS
        except OSError as exc:
            self._lost()
            raise RequestError('LAN lighting readback was lost; the action was not verified.', 503) from exc
        if not row['available'] or any(row[key] != wanted for key, wanted in expected.items()):
            raise RequestError('Controller did not confirm the LAN lighting change.', 409)

    def lighting(self, session, action, value):
        wire = self._session_wire(session, advanced=True)
        if type(action) is not str or action not in LIGHTING_ACTIONS:
            raise RequestError('This lighting action requires USB.', 409)
        handler = lighting_effects if action in lighting_effects.ACTIONS else lighting
        handler.validate(action, value)
        try:
            if action == 'effect' and value['channel'] == 'all' and any(
                    row['effect'] == 'external' for row in wire._read_zones()):
                raise RequestError('An external RGB stream owns an affected output.', 409)
            result = (lighting_effects._budget(wire) if action == 'budget_get' else
                      lighting_effects.run(wire, action, value, lan=True) if handler is lighting_effects else
                      lighting.run(wire, action, value))
            if action in {'effect', 'group_set', 'group_start', 'group_stop', 'channel_set'}:
                self._channels = wire._read_zones()
            return result
        except OSError as exc:
            self._lost()
            raise RequestError('LAN readback was lost; the operation was not verified.', 503) from exc

    def gpio(self, session, action, value):
        wire = self._session_wire(session, advanced=True)
        selection = self._selection
        if selection is None:
            raise RequestError('LAN connection changed; read the controller again.', 409)
        if action not in ('read', 'count') or not isinstance(value, dict) or value.keys() != (
                set() if action == 'read' else {'channel', 'count', 'revision', 'confirm'}):
            raise RequestError('GPIO assignments and restart require USB.', 409)
        gpio.validate(action, value)
        if wire.capabilities.get('PINCFG') != '1':
            return {'supported': False}
        offer, self._gpio_offer = self._gpio_offer, None
        try:
            current = gpio.read_pins(wire, wire.capabilities.get('PC_GPIO') == '1', wire.capabilities.get('STATUS_GPIO') == '1')
            counts = wire._led_counts()
            count = None
            if action == 'count':
                if (offer is None or offer[:3] != (value['revision'], gpio.configuration(current), counts)
                        or time.monotonic() >= offer[3]):
                    raise RequestError('GPIO readback expired or changed; read the controller again.', 409)
                counts = gpio.save_count(wire, current, value['channel'], value['count'])
                if gpio.configuration(gpio.read_pins(wire, wire.capabilities.get('PC_GPIO') == '1', wire.capabilities.get('STATUS_GPIO') == '1')) != gpio.configuration(current):
                    raise RequestError('GPIO changed; the LED count could not be confirmed.', 409)
                count = counts[value['channel'] - 1]
                self._channels = wire._read_zones()
            revision = token_hex(16)
            self._gpio_offer = (revision, gpio.configuration(current), counts, time.monotonic() + GPIO_OFFER_SECONDS)
            return {**current, 'supported': True, 'writable': True, 'map_writable': False, 'revision': revision,
                    'port': selection.ip, 'verification': None, 'counts': counts, 'count': count}
        except OSError as exc:
            self._lost()
            raise RequestError('LAN GPIO readback was lost; the operation was not verified.', 503) from exc
