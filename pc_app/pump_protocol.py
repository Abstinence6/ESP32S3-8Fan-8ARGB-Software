"""Dedicated pump wire records and ordinary fan-write routing."""
from dataclasses import dataclass, field
import re

CHANNELS = frozenset(range(1, 9))
ACTIVE_STATES = {'starting', 'running', 'fault', 'paused'}
PUMP_STATES = ACTIVE_STATES | {'off', 'config_fault'}
_RECORD = re.compile(
    r'PUMP CH=([1-8]) AVAILABLE=([01]) STATE=([a-z_]+) MIN_RPM=([0-9]{1,5}) RUN_PWM=([0-9]{1,3})'
)


def valid_settings(min_rpm, run_pwm):
    return 60 <= min_rpm <= 25000 and 1 <= run_pwm <= 100


@dataclass(frozen=True)
class PumpRecord:
    available: bool
    state: str
    min_rpm: int
    run_pwm: int

    @property
    def provisioned(self):
        return self.state != 'off'

    def confirms(self, min_rpm, run_pwm):
        if (self.min_rpm, self.run_pwm) != (min_rpm, run_pwm):
            return False
        return ((self.available and self.state in ACTIVE_STATES) if min_rpm else self.state == 'off')


@dataclass
class PumpFrame:
    channels: frozenset[int]
    rows: dict[int, PumpRecord] = field(default_factory=dict)
    invalid: bool = False

    def add(self, line):
        match = _RECORD.fullmatch(line)
        if match is None:
            self.invalid = True
            return
        ch, available, state, rpm, pwm = match.groups()
        ch, rpm, pwm = int(ch), int(rpm), int(pwm)
        available = available == '1'
        if (ch not in self.channels or ch in self.rows or state not in PUMP_STATES
                or rpm > 65535 or pwm > 255 or state == 'off' and (rpm or pwm)
                or state in ACTIVE_STATES and not (available and valid_settings(rpm, pwm))):
            self.invalid = True
            return
        self.rows[ch] = PumpRecord(available, state, rpm, pwm)

    def finish(self):
        return None if self.invalid or self.rows.keys() != self.channels else self.rows


def ordinary_targets(words):
    """Return channels a normal fan write targets (queries and telemetry are not writes)."""
    if not words:
        return ()
    command, *args = words
    if command in {'ALLFAN', 'FANPWM'}:
        return CHANNELS
    if command in {'CAL', 'PIDTUNE', 'RTCURVE'}:
        if not args or args[0] not in {'START', 'SMART', 'SET'}:
            return ()
        args = args[1:]
    elif command not in {'FAN', 'AUTO', 'RPM', 'CURVE', 'CURVE2', 'PID', 'PIDGAINS', 'FANCFG', 'TYPE',
                         'PPR', 'FANFLOOR', 'FALLBACKCH', 'RESON', 'DUAL', 'CRIT', 'STALL', 'FANMASK'}:
        return ()
    try:
        if command == 'FANMASK':
            mask = int(args[1])
            return tuple(ch for ch in CHANNELS if mask & (1 << (ch - 1))) if 1 <= mask <= 255 else ()
        channel = int(args[0])
        return (channel,) if channel in CHANNELS else ()
    except (IndexError, ValueError):
        return ()
