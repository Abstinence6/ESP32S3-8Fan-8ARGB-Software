"""Schema-1 ESP32 fan diagnostics over the shared USB/LAN line protocol."""
from __future__ import annotations

from dataclasses import dataclass, field
import json

try:
    from .pump_protocol import ACTIVE_STATES, valid_settings
except ImportError:
    from pump_protocol import ACTIVE_STATES, valid_settings


CHANNELS = frozenset(range(1, 9))
RESPONSE_TIMEOUT = 3.0
SNAPSHOT_TTL = 12.0
_PREFIX = 'READBACK '
_END = 'READBACK_END'
_MODES = {'auto', 'manual', 'rpm', 'calibration', 'pump'}
_REASONS = {'unavailable', 'calibration', 'pwm_fault', 'pc_standby', 'master_stop',
            'fault', 'overheat', 'sensor', 'dc_lock', 'spinup', 'stop_blocked', 'pump_fault', 'pump_config'}


@dataclass(frozen=True)
class FanReadback:
    channel: int
    available: bool
    mode: str | None
    duty_request: int | None
    pwm: int | None
    rpm_request: int | None
    rpm: int | None
    reason: str | None
    pump_state: str | None = None
    pump_min_rpm: int | None = None
    pump_run_pwm: int | None = None


@dataclass(frozen=True)
class ReadbackSnapshot:
    uptime_ms: int
    received_at: float
    rows: tuple[FanReadback, ...]


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate JSON field')
    return result


def _int(value, maximum: int) -> int:
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError('invalid readback integer')
    return value


def _nullable_int(value, maximum: int) -> int | None:
    return None if value is None else _int(value, maximum)


def _token(value, allowed: set[str]) -> str | None:
    if value is not None and (not isinstance(value, str) or value not in allowed):
        raise ValueError('invalid readback token')
    return value


def _parse_record(line: str) -> tuple[int, FanReadback]:
    # Firmware channelJson has a 768-byte buffer including the trailing NUL.
    if len(line) >= len(_PREFIX) + 768 or not line.startswith(_PREFIX):
        raise ValueError('invalid READBACK record length or prefix')
    data = json.loads(line[len(_PREFIX):], object_pairs_hook=_object)
    if (not isinstance(data, dict) or _int(data['schema'], 1) != 1
            or not all(isinstance(data[key], dict) for key in ('fan', 'light', 'group'))):
        raise ValueError('invalid READBACK schema or envelope')
    channel = _int(data['channel'], 8)
    uptime = _int(data['uptimeMs'], 0xffffffff)
    fan = data['fan']
    available = fan['available']
    mode = _token(fan['mode'], _MODES)
    duty = _nullable_int(fan['dutyRequest'], 100)
    pwm = _nullable_int(fan['pwm'], 100)
    target_rpm = _nullable_int(fan['rpmRequest'], 20000)
    rpm = _nullable_int(fan['rpm'], 0x7fffffff)
    reason = _token(fan['reason'], _REASONS)
    if (channel not in CHANNELS or type(available) is not bool
            or available != (mode is not None) or available != (pwm is not None)
            or (mode == 'manual') != (duty is not None) or (mode == 'rpm') != (target_rpm is not None)
            or not available and (rpm is not None or reason != 'unavailable')):
        raise ValueError('inconsistent FAN readback')
    pump_state = pump_min_rpm = pump_run_pwm = None
    if mode == 'pump':
        pump_state = _token(fan['pumpState'], ACTIVE_STATES | {'config_fault'})
        pump_min_rpm = _nullable_int(fan['pumpMinRpm'], 65535)
        pump_run_pwm = _nullable_int(fan['pumpRunPwm'], 255)
        if (pump_state is None or (pump_state in ACTIVE_STATES
                and not valid_settings(pump_min_rpm or 0, pump_run_pwm or 0))):
            raise ValueError('inconsistent pump readback')
    return uptime, FanReadback(channel, available, mode, duty, pwm, target_rpm, rpm, reason,
                               pump_state, pump_min_rpm, pump_run_pwm)


@dataclass
class _Request:
    channels: frozenset[int]
    deadline: float
    rows: dict[int, FanReadback] = field(default_factory=dict)
    uptime_ms: int | None = None
    malformed: bool = False
    discard: bool = False  # Drain through READBACK_END before reusing the stream.


class ReadbackSession:
    def __init__(self):
        self.reset()

    def reset(self, port=None, *, device_reset=False):
        self._port = port
        self._supported = False
        self._request: _Request | None = None
        self._uptime_ms: int | None = None
        self.snapshot: ReadbackSnapshot | None = None
        self.status = 'reset' if device_reset else 'probing' if port is not None else 'disconnected'

    def set_version(self, port, capability: str | None):
        if port is None:
            return
        if port is not self._port:
            self.reset(port)
        supported = capability == '1'
        if not supported:
            self.snapshot = None
            if self._request is not None:
                self._request.discard = True
            self.status = 'unsupported'
        elif not self._supported:
            self.status = 'waiting'
        self._supported = supported

    def advance(self, port, now: float, *, paused=False):
        if port is not self._port:
            self.reset(port)
        if port is None:
            return
        if paused:
            self.snapshot = None
            if self._request is not None:
                self._request.discard = True
            if self._supported:
                self.status = 'paused'
            return
        request = self._request
        if self.status == 'paused':
            self.status = 'timeout' if request is not None else 'waiting'
        if request is not None and not request.discard and now >= request.deadline:
            request.discard = True
            self.snapshot = None
            self.status = 'timeout'
        if self.snapshot is not None and now - self.snapshot.received_at >= SNAPSHOT_TTL:
            self.snapshot = None
            self.status = 'stale'

    def begin(self, port, now: float, channel: int | None = None) -> str | None:
        self.advance(port, now)
        if not self._supported or self._request is not None:
            return None
        if channel is not None and (type(channel) is not int or channel not in CHANNELS):
            return None
        channels = CHANNELS if channel is None else frozenset({channel})
        self._request = _Request(channels, now + RESPONSE_TIMEOUT)
        return 'READBACK' if channel is None else f'READBACK {channel}'

    def observe(self, port, line: str, now: float, *, paused=False) -> bool:
        if not (line.startswith(_PREFIX) or line in (_END, 'READBACK')):
            return False
        self.advance(port, now, paused=paused)
        request = self._request
        if request is None:
            return True
        if line == _END:
            self._request = None
            if request.discard:
                return True
            uptime = request.uptime_ms
            if request.malformed or uptime is None or request.rows.keys() != request.channels:
                self.snapshot = None
                self.status = 'invalid'
            elif self._uptime_ms is not None and uptime < self._uptime_ms:
                # A reboot or uint32 wrap breaks continuity; wait for a new probe.
                self.reset(port, device_reset=True)
            else:
                self._uptime_ms = uptime
                self.snapshot = ReadbackSnapshot(uptime, now,
                                                 tuple(request.rows[ch] for ch in sorted(request.rows)))
                self.status = 'live'
        elif not request.discard and not request.malformed:
            try:
                uptime, row = _parse_record(line)
                if (row.channel not in request.channels or row.channel in request.rows
                        or request.uptime_ms not in (None, uptime)):
                    raise ValueError('unexpected channel or controller tick')
                request.uptime_ms = uptime
                request.rows[row.channel] = row
            except (KeyError, ValueError, RecursionError):
                request.malformed = True
        return True
