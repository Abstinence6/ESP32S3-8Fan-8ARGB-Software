"""Trial orchestration over a RAM-only controller with canonical ESP32 readback.

There is deliberately no live adapter. The real protocol has neither the
required telemetry provenance nor a controller-side temporary fan lease.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import json
from time import monotonic

if __package__:
    from .benchmark_cooling import (
        BenchmarkCalibration, BenchmarkCriteria, BenchmarkSample, ComponentSample,
        Phase, TachSample,
    )
    from .device_readback import CHANNELS, FanReadback, ReadbackSession, ReadbackSnapshot
    from .fan_groups import FanGroup
else:
    from benchmark_cooling import (
        BenchmarkCalibration, BenchmarkCriteria, BenchmarkSample, ComponentSample,
        Phase, TachSample,
    )
    from device_readback import CHANNELS, FanReadback, ReadbackSession, ReadbackSnapshot
    from fan_groups import FanGroup


class BenchmarkBlocked(RuntimeError):
    """A preflight, lease, readback or rollback failed closed."""


def demo_plan() -> BenchmarkCalibration:
    return BenchmarkCalibration(
        (FanGroup("Впуск", (1, 2)), FanGroup("Випуск", (3,))),
        (75, 75), ((90, 85),),
        BenchmarkCriteria(95, 90, warmup_seconds=1, measurement_seconds=3,
                          max_run_seconds=30, max_sample_age_seconds=2, min_samples=4),
    )


class SimulatedBenchmarkTransport:
    """Executable fake device, never takes a PC sampler, port or settings object."""

    def __init__(self):
        self._rows = {
            1: FanReadback(1, True, 'auto', None, 60, None, 1050, None),
            2: FanReadback(2, True, 'manual', 65, 65, None, 1120, None),
            3: FanReadback(3, True, 'rpm', None, 72, 1300, 1300, None),
            **{ch: FanReadback(ch, False, None, None, None, None, None, 'unavailable')
               for ch in range(4, 9)},
        }
        self._port = object()
        self._readback = ReadbackSession()
        self._readback.set_version(self._port, '1')
        self._lease: object | None = None
        self._rollback = self._rows.copy()
        self._uptime = 0

    def acquire(self) -> object:
        if self._lease is not None:
            raise BenchmarkBlocked('Ексклюзивний доступ зайнято')
        self._lease = object()
        self._rollback = self._rows.copy()
        return self._lease

    def _check_lease(self, lease: object) -> None:
        if lease is not self._lease or self._lease is None:
            raise BenchmarkBlocked('Ексклюзивний доступ втрачено')

    def release(self, lease: object) -> None:
        self._check_lease(lease)
        # Fake device-side fallback: dropping a lease cannot leave a trial duty latched.
        self._rows = self._rollback.copy()
        self._lease = None

    def set_temporary(self, lease: object, duties: dict[int, int]) -> None:
        self._check_lease(lease)
        for ch, duty in duties.items():
            self._rows[ch] = replace(self._rows[ch], mode='manual', duty_request=duty,
                                     pwm=duty, rpm_request=None, rpm=500 + 11 * duty)

    def restore(self, lease: object) -> None:
        self._check_lease(lease)
        self._rows = self._rollback.copy()

    def _reply(self):
        self._uptime += 1  # independent virtual controller tick
        for row in self._rows.values():
            yield 'READBACK ' + json.dumps({
                'schema': 1, 'channel': row.channel, 'uptimeMs': self._uptime,
                'fan': {'available': row.available, 'mode': row.mode, 'dutyRequest': row.duty_request,
                        'pwm': row.pwm, 'rpmRequest': row.rpm_request, 'rpm': row.rpm, 'reason': row.reason},
                'light': {}, 'group': {},
            })
        yield 'READBACK_END'

    def readback(self, lease: object, now: float) -> ReadbackSnapshot | None:
        self._check_lease(lease)
        previous = self._readback.snapshot
        if self._readback.begin(self._port, now) != 'READBACK':
            return None
        for line in self._reply():
            self._readback.observe(self._port, line, now)
        current = self._readback.snapshot
        return current if current is not previous else None

    def sample(self, lease: object, snapshot: ReadbackSnapshot, now: float) -> BenchmarkSample | None:
        self._check_lease(lease)
        trial_output = snapshot.rows[0].duty_request
        cpu, gpu = (76, 73) if trial_output == 90 else (82, 80)
        return BenchmarkSample(
            ComponentSample(max(0, now - .02), cpu, 95, 120, False),
            ComponentSample(max(0, now - .01), gpu, 98, 250, False),
            # Fake TACH source explicitly attests to fault status. Real READBACK
            # gives receipt time, not the age or fault validity of each TACH sample.
            TachSample(snapshot.received_at, {row.channel: row.rpm for row in snapshot.rows
                                             if row.rpm is not None}, fault_free=True),
        )


def _setpoints(rows: tuple[FanReadback, ...]):
    return tuple((r.channel, r.mode, r.duty_request, r.rpm_request) for r in rows)


class BenchmarkWorkflow:
    """Single event loop: acquire, preflight, verify, measure, restore, release."""

    def __init__(self, plan: BenchmarkCalibration, transport: SimulatedBenchmarkTransport,
                 *, clock: Callable[[], float] = monotonic):
        self.plan, self._transport, self._clock = plan, transport, clock
        self._channels = {ch for group in plan.groups for ch in group.channels}
        self._lease: object | None = None
        self._original: tuple[FanReadback, ...] | None = None
        self._dirty = False
        self._duties: dict[int, int] = {}
        self._last_uptime = -1
        self.error = ''
        self.restored = False

    @property
    def recommendation(self):
        return self.plan.recommendation if self.restored and not self.error else None

    def _readback(self, now: float):
        assert self._lease is not None
        snapshot = self._transport.readback(self._lease, now)
        if (snapshot is None or snapshot.uptime_ms <= self._last_uptime or
                not max(0, now - self.plan.criteria.max_sample_age_seconds) <= snapshot.received_at <= now or
                len(snapshot.rows) != len(CHANNELS) or {r.channel for r in snapshot.rows} != CHANNELS):
            raise BenchmarkBlocked('READBACK неповний, прострочений або втрачено зв’язок')
        self._last_uptime = snapshot.uptime_ms
        return snapshot, tuple(r for r in snapshot.rows if r.channel in self._channels)

    def _require_duties(self, rows: tuple[FanReadback, ...]) -> None:
        if any(not r.available or r.mode != 'manual' or r.reason is not None or
               r.duty_request != self._duties[r.channel] or r.pwm != self._duties[r.channel] for r in rows):
            raise BenchmarkBlocked('READBACK: режим, запит або фактичний PWM не збігається; можливе втручання захисту')

    def _safe_sample(self, lease: object, snapshot: ReadbackSnapshot, now: float) -> BenchmarkSample:
        sample = self._transport.sample(lease, snapshot, now)
        if sample is None:
            raise BenchmarkBlocked('Немає свіжої телеметрії CPU, GPU і TACH')
        reason = self.plan.check_preflight(sample, now=self._clock())
        if reason is not None:
            raise BenchmarkBlocked(f'Перевірка безпеки: {reason}')
        return sample

    def start(self) -> None:
        trial = self.plan.next_trial
        if trial is None or self.error:
            return
        self.restored = False
        try:
            lease = self._lease = self._transport.acquire()
            now = self._clock()
            snapshot, rows = self._readback(now)
            if any(not r.available or r.mode not in ('auto', 'manual', 'rpm') or
                   r.reason is not None for r in rows):
                raise BenchmarkBlocked('READBACK: канал недоступний, діє захист або режим не відновлюється')
            if self._original is not None and _setpoints(rows) != _setpoints(self._original):
                raise BenchmarkBlocked('READBACK: початкові налаштування змінилися між прогонами')
            self._safe_sample(lease, snapshot, now)
            self._original = rows
            self._duties = {ch: duty for group, duty in zip(self.plan.groups, trial.group_duties)
                            for ch in group.channels}
            self._dirty = True  # a failed command may have changed part of the state
            self._transport.set_temporary(lease, self._duties)
            now = self._clock()
            snapshot, rows = self._readback(now)
            self._require_duties(rows)
            sample = self._transport.sample(lease, snapshot, now)
            if sample is None:
                raise BenchmarkBlocked('Немає телеметрії після тимчасової зміни PWM')
            self.plan.start_run(trial, now=self._clock(), preflight=sample)
            if self.plan.progress.active_trial is None:
                self._restore_and_release()
        except (BenchmarkBlocked, OSError, ValueError) as exc:
            self._stop(str(exc))

    def poll(self) -> None:
        trial = self.plan.progress.active_trial
        if trial is None:
            return
        try:
            now = self._clock()
            self.plan.tick(now=now)  # independent of frame delivery
            if self.plan.progress.active_trial is not None:
                assert self._lease is not None
                snapshot, rows = self._readback(now)
                self._require_duties(rows)
                sample = self._transport.sample(self._lease, snapshot, now)
                if sample is not None:
                    self.plan.observe(trial, sample, now=self._clock())
            if self.plan.progress.active_trial is None:
                self._restore_and_release()
        except (BenchmarkBlocked, OSError, ValueError) as exc:
            self._stop(str(exc))

    def finish(self) -> None:
        trial = self.plan.progress.active_trial
        if trial is None:
            return
        try:
            now = self._clock()
            self.plan.tick(now=now)
            if self.plan.progress.active_trial is None:
                self._restore_and_release()
                return
            assert self._lease is not None
            snapshot, rows = self._readback(now)
            self._require_duties(rows)
            self._safe_sample(self._lease, snapshot, now)
            self._restore_and_release()
            self.plan.finish_run(trial, now=now, benchmark_completed=True)
        except (BenchmarkBlocked, OSError, ValueError) as exc:
            self._stop(str(exc))

    def cancel(self) -> None:
        self._stop()

    def _stop(self, error: str = '') -> None:
        if error:
            self.error = error
        self.plan.cancel()
        try:
            self._restore_and_release()
        except (BenchmarkBlocked, OSError, ValueError) as exc:
            self.error = f'{self.error} · {exc}' if self.error else str(exc)

    def _restore_and_release(self) -> None:
        lease = self._lease
        if lease is None:
            return
        dirty, self._dirty = self._dirty, False
        try:
            try:
                if dirty:
                    assert self._original is not None
                    self._transport.restore(lease)
                    _, rows = self._readback(self._clock())
                    if not all(r.available for r in rows) or _setpoints(rows) != _setpoints(self._original):
                        raise BenchmarkBlocked('READBACK не підтвердив початкові режими та задані значення')
            finally:
                self._lease = None
                self._transport.release(lease)
        except (BenchmarkBlocked, OSError, ValueError) as exc:
            raise BenchmarkBlocked(f'Відновлення не підтверджено: {exc}') from exc
        self.restored = dirty
