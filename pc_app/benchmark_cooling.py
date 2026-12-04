"""Passive, bounded comparison of user-run CPU+GPU benchmarks.

Trials are plans, not permission to control fans. The caller owns interlocks,
exclusive control, configuration readback, identical benchmark settings, and
restoring the original configuration on every exit (including between trials).
Use comparable starting conditions and actual source acquisition timestamps in
one monotonic clock domain. Never stamp retained readings as new or report
unknown throttling as false. Call tick on the same event loop as other events,
even if telemetry stops arriving.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from math import isfinite
from statistics import median
from typing import TypeGuard

if __package__:
    from .fan_groups import FanGroup, validate as validate_groups
else:
    from fan_groups import FanGroup, validate as validate_groups


MAX_CANDIDATES = 8
MAX_SAMPLES = 4096
GroupDuties = tuple[int, ...]  # percent PWM, in the supplied fan-group order


def _number(value: object, low: float, high: float) -> TypeGuard[float]:
    return (isinstance(value, (int, float)) and not isinstance(value, bool) and
            low <= value <= high and isfinite(value))


@dataclass(frozen=True)
class BenchmarkCriteria:
    """Limits are device-specific user inputs, not inferred throttle points.

    Safety checks apply from preflight onwards. Load/power comparisons use the
    post-warmup window. Tolerances are percentage points for load and fractions
    relative to the reference median for power. Defaults are trial heuristics.
    """
    cpu_limit_c: float
    gpu_limit_c: float
    warmup_seconds: float = 60
    measurement_seconds: float = 60
    max_run_seconds: float = 900
    max_sample_age_seconds: float = 5  # also bounds the gap per source
    min_samples: int = 12
    min_cpu_load_pct: float = 80
    min_gpu_load_pct: float = 90
    min_cpu_power_w: float = 15
    min_gpu_power_w: float = 30
    load_tolerance_pct_points: float = 5
    power_tolerance_fraction: float = 0.10
    duration_tolerance_seconds: float = 5
    min_tach_rpm: int = 200
    min_headroom_c: float = 3
    min_improvement_c: float = 2
    confirmation_tolerance_c: float = 2

    def __post_init__(self) -> None:
        for name, low, high in (
            ("cpu_limit_c", 35, 125), ("gpu_limit_c", 35, 125),
            ("warmup_seconds", 0, 600), ("measurement_seconds", 1, 600),
            ("max_run_seconds", 2, 1800), ("max_sample_age_seconds", 0.25, 30),
            ("min_cpu_load_pct", 50, 100), ("min_gpu_load_pct", 50, 100),
            ("min_cpu_power_w", 1, 3000), ("min_gpu_power_w", 1, 3000),
            ("load_tolerance_pct_points", 0, 15), ("power_tolerance_fraction", 0, 0.25),
            ("duration_tolerance_seconds", 0, 30),
            ("min_headroom_c", 1, 20), ("min_improvement_c", 0.1, 20),
            ("confirmation_tolerance_c", 0, 10),
        ):
            if not _number(getattr(self, name), low, high):
                raise ValueError(f"{name} must be between {low} and {high}")
        if type(self.min_samples) is not int or not 3 <= self.min_samples <= MAX_SAMPLES:
            raise ValueError("min_samples outside supported range")
        if type(self.min_tach_rpm) is not int or not 1 <= self.min_tach_rpm <= 25000:
            raise ValueError("min_tach_rpm outside supported range")
        if self.warmup_seconds + self.measurement_seconds >= self.max_run_seconds:
            raise ValueError("max_run_seconds must exceed warmup and measurement combined")


@dataclass(frozen=True)
class ComponentSample:
    at: float
    temp_c: float | None
    load_pct: float | None
    power_w: float | None
    thermal_throttled: bool | None


@dataclass(frozen=True)
class TachSample:
    at: float
    rpm_by_channel: Mapping[int, int]
    fault_free: bool | None  # must be explicit for the tested channels


@dataclass(frozen=True)
class BenchmarkSample:
    cpu: ComponentSample
    gpu: ComponentSample
    tach: TachSample


class Phase(StrEnum):
    READY = "ready"
    RUNNING = "running"
    COMPLETE = "complete"
    INCONCLUSIVE = "inconclusive"
    ABORTED = "aborted"
    CANCELLED = "cancelled"


class TrialKind(StrEnum):
    BASELINE = "baseline"
    CANDIDATE = "candidate"
    CONFIRMATION = "confirmation"


class Rejection(StrEnum):
    STALE = "stale_telemetry"
    BAD_SAMPLE = "bad_sample"
    POWER_UNAVAILABLE = "power_unavailable"
    THROTTLE_UNKNOWN = "thermal_throttle_unknown"
    THROTTLED = "thermal_throttle"
    THERMAL_MARGIN = "thermal_margin"
    TACH_UNAVAILABLE = "tach_unavailable_or_faulted"
    TIMEOUT = "run_timeout"
    SAMPLE_LIMIT = "sample_limit"
    BENCHMARK_INCOMPLETE = "benchmark_incomplete"
    INSUFFICIENT_SAMPLES = "insufficient_samples"
    LOAD_MISMATCH = "load_mismatch"
    POWER_MISMATCH = "power_mismatch"
    DURATION_MISMATCH = "duration_mismatch"
    NO_COMPARABLE_CANDIDATES = "no_comparable_candidates"
    NO_IMPROVEMENT = "no_reliable_improvement"
    NOT_REPRODUCED = "winner_not_reproduced"


@dataclass(frozen=True)
class Trial:
    number: int  # one-based
    kind: TrialKind
    group_duties: GroupDuties


@dataclass(frozen=True)
class TrialMetrics:
    cpu_headroom_c: float  # limit minus observed maximum temperature
    gpu_headroom_c: float
    cpu_load_pct: float  # workload medians
    gpu_load_pct: float
    cpu_power_w: float
    gpu_power_w: float
    sample_count: int
    sample_span_seconds: float

    @property
    def score_c(self) -> float:
        return min(self.cpu_headroom_c, self.gpu_headroom_c)


@dataclass(frozen=True)
class TrialResult:
    trial: Trial
    metrics: TrialMetrics | None = None
    rejection: Rejection | None = None  # None means comparable evidence, not necessarily a winner


@dataclass(frozen=True)
class Progress:
    phase: Phase
    completed_runs: int  # attempts recorded, including rejections
    total_runs: int  # upper bound, including one possible confirmation
    active_trial: Trial | None
    measurement_samples: int
    reason: Rejection | None


@dataclass(frozen=True)
class _Reading:
    temp_c: float
    load_pct: float
    power_w: float


@dataclass(frozen=True)
class _Measurement:
    stamps: tuple[float, float, float]
    cpu: _Reading
    gpu: _Reading


class BenchmarkCalibration:
    """One session: baseline -> candidates in supplied order -> winner rerun.

    Use the exact next_trial object as a ticket for start_run/observe/finish_run.
    Preflight is fresh evidence at start, after verified temporary readback; it
    does not count as a sample. A trial needs an explicit benchmark completion.
    If candidates tie, the first in planned order is the only one rerun.
    Only COMPLETE exposes a recommendation. This module never applies or saves it.
    """

    def __init__(self, groups: Sequence[FanGroup], baseline: GroupDuties,
                 candidates: Sequence[GroupDuties], criteria: BenchmarkCriteria):
        self._groups = validate_groups(groups)
        if not self._groups or not 1 <= len(candidates) <= MAX_CANDIDATES:
            raise ValueError("Provide fan groups and one to eight candidate combinations")
        if not isinstance(criteria, BenchmarkCriteria):
            raise ValueError("Expected validated benchmark criteria")
        self._criteria = criteria
        combinations = (baseline, *candidates)
        if any(type(duties) is not tuple or len(duties) != len(self.groups) or
               any(type(duty) is not int or not 35 <= duty <= 100 for duty in duties)
               for duties in combinations):
            raise ValueError("Each combination needs one 35–100% duty per group")
        if len(set(combinations)) != len(combinations):
            raise ValueError("Baseline and candidate combinations must be distinct")
        self._channels = tuple(ch for group in self.groups for ch in group.channels)
        self._plan = tuple(Trial(i, TrialKind.BASELINE if i == 1 else TrialKind.CANDIDATE,
                                 duties) for i, duties in enumerate(combinations, 1))
        self._results: list[TrialResult] = []
        self._trial: Trial | None = self._plan[0]
        self._winner: TrialResult | None = None
        self._phase = Phase.READY
        self._reason: Rejection | None = None
        self._clock = -1.0
        self._started = 0.0
        self._last_stamps = (0.0, 0.0, 0.0)
        self._samples: list[_Measurement] = []

    @property
    def groups(self) -> tuple[FanGroup, ...]:
        return self._groups

    @property
    def criteria(self) -> BenchmarkCriteria:
        return self._criteria

    @property
    def next_trial(self) -> Trial | None:
        return self._trial if self._phase is Phase.READY else None

    @property
    def progress(self) -> Progress:
        return Progress(self._phase, len(self._results), len(self._plan) + 1,
                        self._trial if self._phase is Phase.RUNNING else None,
                        len(self._samples), self._reason)

    @property
    def results(self) -> tuple[TrialResult, ...]:
        return tuple(self._results)

    @property
    def recommendation(self) -> GroupDuties | None:
        return self._results[-1].trial.group_duties if self._phase is Phase.COMPLETE else None

    def check_preflight(self, sample: BenchmarkSample, *, now: float) -> Rejection | None:
        """Check live evidence before overrides. No state change or hardware authorization."""
        self._check_clock(now)
        checked = self._validate_sample(sample, now)
        return checked if isinstance(checked, Rejection) else None

    def start_run(self, trial: Trial, *, now: float, preflight: BenchmarkSample) -> None:
        self._require_trial(trial, Phase.READY)
        self._set_clock(now)
        checked = self._validate_sample(preflight, now)
        if isinstance(checked, Rejection):
            self._abort(trial, checked)
            return
        self._started = now
        self._last_stamps = checked.stamps
        self._phase = Phase.RUNNING

    def observe(self, trial: Trial, sample: BenchmarkSample, *, now: float) -> None:
        self._require_trial(trial, Phase.RUNNING)
        self.tick(now=now)
        if self._phase is not Phase.RUNNING:
            return
        checked = self._validate_sample(sample, now)
        if isinstance(checked, Rejection):
            self._abort(trial, checked)
            return
        stamps = checked.stamps
        if any(new <= max(old, self._started) for new, old in zip(stamps, self._last_stamps)):
            self._abort(trial, Rejection.STALE)
            return
        self._last_stamps = stamps
        if min(stamps) - self._started < self.criteria.warmup_seconds:
            return
        if len(self._samples) >= MAX_SAMPLES:
            self._abort(trial, Rejection.SAMPLE_LIMIT)
            return
        self._samples.append(checked)

    def tick(self, *, now: float) -> None:
        self._set_clock(now)
        if self._phase is not Phase.RUNNING or self._trial is None:
            return
        if now - self._started > self.criteria.max_run_seconds:
            self._abort(self._trial, Rejection.TIMEOUT)
        elif now - min(self._last_stamps) > self.criteria.max_sample_age_seconds:
            self._abort(self._trial, Rejection.STALE)

    def finish_run(self, trial: Trial, *, now: float, benchmark_completed: bool) -> None:
        self._require_trial(trial, Phase.RUNNING)
        self.tick(now=now)
        if self._phase is not Phase.RUNNING:
            return
        if benchmark_completed is not True:
            self._abort(trial, Rejection.BENCHMARK_INCOMPLETE)
            return
        metrics, reason = self._evaluate()
        if metrics is not None and reason is None and trial.kind is TrialKind.CONFIRMATION:
            reason = self._confirm(metrics)
        self._results.append(TrialResult(trial, metrics, reason))
        self._samples.clear()
        self._advance(trial, reason)

    def cancel(self) -> None:
        if self._phase in (Phase.READY, Phase.RUNNING):
            self._end(Phase.CANCELLED)

    def _check_clock(self, now: float) -> None:
        if not _number(now, 0, 1e12) or now < self._clock:
            raise ValueError("Use nondecreasing monotonic time for benchmark events")

    def _set_clock(self, now: float) -> None:
        self._check_clock(now)
        self._clock = now

    def _require_trial(self, trial: Trial, phase: Phase) -> None:
        if self._phase is not phase or trial is not self._trial:
            raise ValueError(f"Expected the current benchmark trial in {phase}")

    def _validate_sample(self, sample: BenchmarkSample, now: float) -> _Measurement | Rejection:
        c = self.criteria
        if (not isinstance(sample, BenchmarkSample) or
                not isinstance(sample.cpu, ComponentSample) or
                not isinstance(sample.gpu, ComponentSample) or
                not isinstance(sample.tach, TachSample)):
            return Rejection.BAD_SAMPLE
        stamps = (sample.cpu.at, sample.gpu.at, sample.tach.at)
        if any(not _number(at, max(0, now - c.max_sample_age_seconds), now) for at in stamps):
            return Rejection.STALE
        rpm = sample.tach.rpm_by_channel
        if (sample.tach.fault_free is not True or not isinstance(rpm, Mapping) or
                len(rpm) > 8 or any(type(ch) is not int or not 1 <= ch <= 8 for ch in rpm) or
                any(not _number(rpm.get(ch), c.min_tach_rpm, 25000) or
                    type(rpm[ch]) is not int for ch in self._channels)):
            return Rejection.TACH_UNAVAILABLE
        cpu = self._reading(sample.cpu, c.cpu_limit_c)
        if isinstance(cpu, Rejection):
            return cpu
        gpu = self._reading(sample.gpu, c.gpu_limit_c)
        if isinstance(gpu, Rejection):
            return gpu
        return _Measurement(stamps, cpu, gpu)

    def _reading(self, component: ComponentSample, limit: float) -> _Reading | Rejection:
        if component.thermal_throttled is True:
            return Rejection.THROTTLED
        if component.thermal_throttled is not False:
            return Rejection.THROTTLE_UNKNOWN
        power, temp, load = component.power_w, component.temp_c, component.load_pct
        if not _number(power, 0.001, 3000):
            return Rejection.POWER_UNAVAILABLE
        if not _number(temp, 1, 125) or not _number(load, 0, 100):
            return Rejection.BAD_SAMPLE
        if limit - temp < self.criteria.min_headroom_c:
            return Rejection.THERMAL_MARGIN
        return _Reading(temp, load, power)

    def _evaluate(self) -> tuple[TrialMetrics | None, Rejection | None]:
        c = self.criteria
        if len(self._samples) < c.min_samples:
            return None, Rejection.INSUFFICIENT_SAMPLES
        first, last = self._samples[0], self._samples[-1]
        span = min(last.stamps) - max(first.stamps)
        if span < c.measurement_seconds:
            return None, Rejection.INSUFFICIENT_SAMPLES
        cpu = [s.cpu for s in self._samples]
        gpu = [s.gpu for s in self._samples]
        metrics = TrialMetrics(
            c.cpu_limit_c - max(s.temp_c for s in cpu), c.gpu_limit_c - max(s.temp_c for s in gpu),
            median(s.load_pct for s in cpu), median(s.load_pct for s in gpu),
            median(s.power_w for s in cpu), median(s.power_w for s in gpu), len(cpu), span,
        )
        baseline = self._baseline_metrics() if self._results else metrics
        return metrics, self._compare_workload(metrics, baseline, cpu, gpu)

    def _compare_workload(self, metrics: TrialMetrics, reference: TrialMetrics,
                          cpu: list[_Reading], gpu: list[_Reading]) -> Rejection | None:
        c = self.criteria
        if abs(metrics.sample_span_seconds - reference.sample_span_seconds) > c.duration_tolerance_seconds:
            return Rejection.DURATION_MISMATCH
        # Each measured point must sustain both devices' workload, not just the median.
        for samples, min_load, min_power, load, power in (
            (cpu, c.min_cpu_load_pct, c.min_cpu_power_w, reference.cpu_load_pct, reference.cpu_power_w),
            (gpu, c.min_gpu_load_pct, c.min_gpu_power_w, reference.gpu_load_pct, reference.gpu_power_w),
        ):
            if any(s.load_pct < min_load or abs(s.load_pct - load) > c.load_tolerance_pct_points
                   for s in samples):
                return Rejection.LOAD_MISMATCH
            if any(s.power_w < min_power or abs(s.power_w - power) > c.power_tolerance_fraction * power
                   for s in samples):
                return Rejection.POWER_MISMATCH
        return None

    def _baseline_metrics(self) -> TrialMetrics:
        baseline = self._results[0].metrics
        assert baseline is not None  # only an eligible baseline advances the session
        return baseline

    def _confirm(self, metrics: TrialMetrics) -> Rejection | None:
        assert self._winner is not None and self._winner.metrics is not None
        original = self._winner.metrics
        reason = self._compare_workload(metrics, original, [s.cpu for s in self._samples],
                                        [s.gpu for s in self._samples])
        if reason is not None:
            return reason
        baseline = self._baseline_metrics()
        if (metrics.score_c - baseline.score_c < self.criteria.min_improvement_c or
                max(abs(metrics.cpu_headroom_c - original.cpu_headroom_c),
                    abs(metrics.gpu_headroom_c - original.gpu_headroom_c)) >
                self.criteria.confirmation_tolerance_c):
            return Rejection.NOT_REPRODUCED
        return None

    def _advance(self, trial: Trial, reason: Rejection | None) -> None:
        if trial.kind is TrialKind.CONFIRMATION:
            self._end(Phase.INCONCLUSIVE if reason else Phase.COMPLETE, reason)
        elif trial.kind is TrialKind.BASELINE and reason is not None:
            self._end(Phase.INCONCLUSIVE, reason)
        elif len(self._results) < len(self._plan):
            self._trial = self._plan[len(self._results)]
            self._phase = Phase.READY
        else:
            comparable = [(r.metrics.score_c, r) for r in self._results[1:]
                          if r.rejection is None and r.metrics is not None]
            best = max(comparable, key=lambda pair: pair[0], default=None)
            if best is None:
                self._end(Phase.INCONCLUSIVE, Rejection.NO_COMPARABLE_CANDIDATES)
                return
            score, winner = best
            if score - self._baseline_metrics().score_c < self.criteria.min_improvement_c:
                self._end(Phase.INCONCLUSIVE, Rejection.NO_IMPROVEMENT)
                return
            self._winner = winner
            self._trial = Trial(len(self._plan) + 1, TrialKind.CONFIRMATION, winner.trial.group_duties)
            self._phase = Phase.READY

    def _abort(self, trial: Trial, reason: Rejection) -> None:
        self._results.append(TrialResult(trial, rejection=reason))
        self._end(Phase.ABORTED, reason)

    def _end(self, phase: Phase, reason: Rejection | None = None) -> None:
        self._phase, self._reason = phase, reason
        self._trial = None
        self._samples.clear()
