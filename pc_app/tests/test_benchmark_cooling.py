from dataclasses import replace
from typing import cast
import unittest

from pc_app.benchmark_cooling import (
    BenchmarkCalibration, BenchmarkCriteria, BenchmarkSample, ComponentSample,
    MAX_CANDIDATES, MAX_SAMPLES, Phase, Rejection, TachSample, Trial, TrialKind, TrialResult,
)
from pc_app.fan_groups import FanGroup


GROUPS = (FanGroup("intake", (1, 3)), FanGroup("exhaust", (2,)))
BASELINE = (75, 75)
CPU_COOL = (90, 75)
BALANCED = (80, 85)


def criteria(**overrides):
    return BenchmarkCriteria(**({
        "cpu_limit_c": 95, "gpu_limit_c": 90, "warmup_seconds": 2,
        "measurement_seconds": 3, "min_samples": 4, "max_sample_age_seconds": 2,
        "max_run_seconds": 30,
    } | overrides))


def sample(now, cpu_temp=82, gpu_temp=80):
    return BenchmarkSample(
        cpu=ComponentSample(now, cpu_temp, 95, 120, False),
        gpu=ComponentSample(now, gpu_temp, 98, 250, False),
        tach=TachSample(now, {1: 1100, 2: 1250, 3: 1000}, fault_free=True),
    )


def next_trial(cal: BenchmarkCalibration) -> Trial:
    trial = cal.next_trial
    assert trial is not None
    return trial


def metrics(result: TrialResult):
    assert result.metrics is not None
    return result.metrics


class BenchmarkCoolingTests(unittest.TestCase):
    def setUp(self):
        self.cal = BenchmarkCalibration(GROUPS, BASELINE, (CPU_COOL, BALANCED), criteria())

    def run_trial(self, start, cpu_temp=82, gpu_temp=80, change=lambda s, offset: s):
        trial = next_trial(self.cal)
        self.cal.start_run(trial, now=start, preflight=sample(start))
        for offset in range(1, 6):
            now = start + offset
            self.cal.observe(trial, change(sample(now, cpu_temp, gpu_temp), offset), now=now)
        self.cal.finish_run(trial, now=start + 5, benchmark_completed=True)
        return trial

    def test_sequential_baseline_candidates_and_balanced_winner_confirmation(self):
        self.assertEqual(self.cal.progress.phase, Phase.READY)
        self.assertEqual(self.cal.progress.total_runs, 4)
        self.assertEqual(self.run_trial(0).kind, TrialKind.BASELINE)
        self.assertEqual(self.run_trial(10, 65, 78).group_duties, CPU_COOL)
        self.assertEqual(self.run_trial(20, 80, 76).group_duties, BALANCED)
        self.assertEqual([metrics(r).score_c for r in self.cal.results], [10, 12, 14])
        self.assertEqual(self.cal.progress.completed_runs, 3)
        self.assertIsNone(self.cal.recommendation)
        self.assertEqual(next_trial(self.cal).kind, TrialKind.CONFIRMATION)
        self.assertEqual(self.run_trial(30, 81, 77).group_duties, BALANCED)
        self.assertEqual(self.cal.progress.phase, Phase.COMPLETE)
        self.assertEqual(self.cal.recommendation, BALANCED)
        self.assertIsNone(self.cal.next_trial)
        self.assertEqual(self.cal.progress.completed_runs, 4)
        self.assertEqual(metrics(self.cal.results[-1]).cpu_headroom_c, 14)
        self.assertEqual(metrics(self.cal.results[-1]).gpu_headroom_c, 13)

    def test_score_uses_peak_temperature_not_the_median(self):
        self.run_trial(0, change=lambda s, t: replace(s, cpu=replace(s.cpu, temp_c=90))
                       if t == 3 else s)
        self.assertEqual(metrics(self.cal.results[0]).score_c, 5)

    def test_confirmation_workload_must_match_the_winner_as_well_as_baseline(self):
        self.run_trial(0)
        self.run_trial(10, 70, 76, lambda s, _: replace(s, cpu=replace(s.cpu, power_w=132)))
        self.run_trial(20)
        self.assertEqual(next_trial(self.cal).group_duties, CPU_COOL)
        self.run_trial(30, 70, 76, lambda s, _: replace(s, cpu=replace(s.cpu, power_w=108)))
        self.assertEqual(self.cal.progress.phase, Phase.INCONCLUSIVE)
        self.assertEqual(self.cal.progress.reason, Rejection.POWER_MISMATCH)
        self.assertIsNone(self.cal.recommendation)

    def test_preflight_age_cannot_be_extended_by_starting_a_run(self):
        trial = next_trial(self.cal)
        self.cal.start_run(trial, now=10, preflight=sample(8))
        self.assertEqual(self.cal.progress.phase, Phase.RUNNING)
        self.cal.tick(now=10.25)
        self.assertEqual(self.cal.progress.phase, Phase.ABORTED)
        self.assertEqual(self.cal.progress.reason, Rejection.STALE)

    def test_safety_rejects_faulted_unknown_and_bad_live_evidence_in_warmup(self):
        good = sample(1)
        cases = (
            (replace(good, cpu=replace(good.cpu, thermal_throttled=True)), Rejection.THROTTLED),
            (replace(good, gpu=replace(good.gpu, thermal_throttled=None)), Rejection.THROTTLE_UNKNOWN),
            (replace(good, cpu=replace(good.cpu, thermal_throttled=cast(bool, 0))),
             Rejection.THROTTLE_UNKNOWN),
            (replace(good, cpu=replace(good.cpu, power_w=None)), Rejection.POWER_UNAVAILABLE),
            (replace(good, gpu=replace(good.gpu, power_w=float("inf"))), Rejection.POWER_UNAVAILABLE),
            (replace(good, cpu=replace(good.cpu, temp_c=float("nan"))), Rejection.BAD_SAMPLE),
            (replace(good, cpu=replace(good.cpu, temp_c=0)), Rejection.BAD_SAMPLE),
            (replace(good, gpu=replace(good.gpu, load_pct=-1)), Rejection.BAD_SAMPLE),
            (replace(good, cpu=replace(good.cpu, temp_c=93)), Rejection.THERMAL_MARGIN),
            (replace(good, tach=replace(good.tach, rpm_by_channel={1: 900, 2: 1200})),
             Rejection.TACH_UNAVAILABLE),
            (replace(good, tach=replace(good.tach, rpm_by_channel={1: 900, 2: 1200, 3: 0})),
             Rejection.TACH_UNAVAILABLE),
            (replace(good, tach=replace(good.tach, rpm_by_channel={True: 900, 2: 1200, 3: 950})),
             Rejection.TACH_UNAVAILABLE),
            (replace(good, tach=replace(good.tach, fault_free=None)), Rejection.TACH_UNAVAILABLE),
            (replace(good, gpu=replace(good.gpu, at=2)), Rejection.STALE),
        )
        for bad, reason in cases:
            with self.subTest(reason=reason, sample=bad):
                cal = BenchmarkCalibration(GROUPS, BASELINE, (CPU_COOL,), criteria())
                trial = next_trial(cal)
                self.assertEqual(cal.check_preflight(bad, now=1), reason)
                cal.start_run(trial, now=0, preflight=sample(0))
                cal.observe(trial, bad, now=1)
                self.assertEqual(cal.progress.phase, Phase.ABORTED)
                self.assertEqual(cal.results[0].rejection, reason)
                self.assertIsNone(cal.next_trial)
                self.assertIsNone(cal.recommendation)

    def test_bad_start_does_not_enter_running(self):
        bad = sample(0)
        self.cal.start_run(next_trial(self.cal), now=0,
                           preflight=replace(bad, tach=replace(bad.tach, fault_free=False)))
        self.assertEqual(self.cal.progress.phase, Phase.ABORTED)
        self.assertEqual(self.cal.progress.reason, Rejection.TACH_UNAVAILABLE)

    def test_repeated_tach_rejected_even_with_fresh_cpu_and_gpu(self):
        trial = next_trial(self.cal)
        self.cal.start_run(trial, now=0, preflight=sample(0))
        self.cal.observe(trial, sample(1), now=1)
        self.cal.observe(trial, replace(sample(2), tach=sample(1).tach), now=2)
        self.assertEqual(self.cal.progress.reason, Rejection.STALE)
        self.assertEqual(self.cal.progress.phase, Phase.ABORTED)

    def test_warmup_does_not_count_and_full_measurement_span_is_required(self):
        trial = next_trial(self.cal)
        self.cal.start_run(trial, now=0, preflight=sample(0))
        for now in (1, 2, 2.5, 3, 3.5):
            self.cal.observe(trial, sample(now), now=now)
        self.assertEqual(self.cal.progress.measurement_samples, 4)
        self.cal.finish_run(trial, now=3.5, benchmark_completed=True)
        self.assertEqual(self.cal.progress.reason, Rejection.INSUFFICIENT_SAMPLES)
        self.assertIsNone(self.cal.next_trial)

    def test_early_stop_is_not_completion(self):
        trial = next_trial(self.cal)
        self.cal.start_run(trial, now=0, preflight=sample(0))
        self.cal.observe(trial, sample(1), now=1)
        self.cal.finish_run(trial, now=1, benchmark_completed=False)
        self.assertEqual(self.cal.progress.phase, Phase.ABORTED)
        self.assertEqual(self.cal.progress.reason, Rejection.BENCHMARK_INCOMPLETE)

    def test_unequal_load_or_power_cannot_win_even_with_better_temperatures(self):
        self.run_trial(0)
        self.run_trial(10, 65, 60, lambda s, t: replace(s, cpu=replace(s.cpu, load_pct=85))
                       if t == 3 else s)
        self.run_trial(20, 65, 60, lambda s, t: replace(s, gpu=replace(s.gpu, power_w=210))
                       if t == 3 else s)
        self.assertEqual([r.rejection for r in self.cal.results],
                         [None, Rejection.LOAD_MISMATCH, Rejection.POWER_MISMATCH])
        self.assertEqual(self.cal.progress.phase, Phase.INCONCLUSIVE)
        self.assertEqual(self.cal.progress.reason, Rejection.NO_COMPARABLE_CANDIDATES)
        self.assertIsNone(self.cal.recommendation)

    def test_baseline_must_supply_sustained_load(self):
        self.run_trial(0, change=lambda s, _: replace(s, gpu=replace(s.gpu, load_pct=30)))
        self.assertEqual(self.cal.progress.phase, Phase.INCONCLUSIVE)
        self.assertEqual(self.cal.progress.reason, Rejection.LOAD_MISMATCH)
        self.assertIsNone(self.cal.next_trial)

    def test_confirmation_cannot_repeat_only_the_aggregate_score(self):
        self.run_trial(0)
        self.run_trial(10, 70, 77)
        self.run_trial(20)
        self.run_trial(30, 80, 77)  # same score, but 10°C hotter CPU than the original winner
        self.assertEqual(self.cal.progress.phase, Phase.INCONCLUSIVE)
        self.assertEqual(self.cal.progress.reason, Rejection.NOT_REPRODUCED)
        self.assertIsNone(self.cal.recommendation)

    def test_mismatched_exposure_duration_is_not_comparable(self):
        self.run_trial(0)
        trial = next_trial(self.cal)
        self.cal.start_run(trial, now=10, preflight=sample(10))
        for now in range(11, 23):
            self.cal.observe(trial, sample(now, 70, 70), now=now)
        self.cal.finish_run(trial, now=22, benchmark_completed=True)
        self.assertEqual(self.cal.results[-1].rejection, Rejection.DURATION_MISMATCH)
        self.assertIsNone(self.cal.recommendation)

    def test_tie_or_small_improvement_does_not_trigger_rerun(self):
        self.run_trial(0)
        self.run_trial(10)
        self.run_trial(20, 78, 79)
        self.assertEqual(self.cal.progress.phase, Phase.INCONCLUSIVE)
        self.assertEqual(self.cal.progress.reason, Rejection.NO_IMPROVEMENT)
        self.assertIsNone(self.cal.next_trial)

    def test_max_runtime_expires_despite_fresh_telemetry(self):
        trial = next_trial(self.cal)
        self.cal.start_run(trial, now=0, preflight=sample(0))
        for now in range(1, 31):
            self.cal.observe(trial, sample(now), now=now)
        self.cal.tick(now=30.25)
        self.assertEqual(self.cal.progress.phase, Phase.ABORTED)
        self.assertEqual(self.cal.progress.reason, Rejection.TIMEOUT)

    def test_sample_storage_is_bounded_even_with_fresh_high_rate_telemetry(self):
        trial = next_trial(self.cal)
        self.cal.start_run(trial, now=0, preflight=sample(0))
        self.cal.observe(trial, sample(1), now=1)
        for i in range(MAX_SAMPLES):
            now = 2 + i / 1000
            self.cal.observe(trial, sample(now), now=now)
        self.assertEqual(self.cal.progress.measurement_samples, MAX_SAMPLES)
        self.cal.observe(trial, sample(7), now=7)
        self.assertEqual(self.cal.progress.phase, Phase.ABORTED)
        self.assertEqual(self.cal.progress.reason, Rejection.SAMPLE_LIMIT)

    def test_trial_ticket_and_cancel_block_replays(self):
        trial = next_trial(self.cal)
        with self.assertRaises(ValueError):
            self.cal.start_run(replace(trial), now=0, preflight=sample(0))
        self.cal.start_run(trial, now=0, preflight=sample(0))
        self.assertIsNone(self.cal.next_trial)
        self.assertIs(self.cal.progress.active_trial, trial)
        with self.assertRaises(ValueError):
            self.cal.start_run(trial, now=1, preflight=sample(1))
        self.cal.cancel()
        self.cal.cancel()
        self.assertEqual(self.cal.progress.phase, Phase.CANCELLED)
        self.assertIsNone(self.cal.progress.active_trial)
        self.assertIsNone(self.cal.recommendation)
        with self.assertRaises(ValueError):
            self.cal.finish_run(trial, now=1, benchmark_completed=True)

    def test_invalid_combinations_and_criteria_are_rejected(self):
        for values in (
            {"warmup_seconds": float("nan")}, {"min_samples": True}, {"cpu_limit_c": 200},
            {"min_cpu_power_w": 0}, {"power_tolerance_fraction": 1}, {"max_run_seconds": 5},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                criteria(**values)
        for combinations in ((), (BASELINE,), ((80,),), ((34, 85),), ((True, 80),),
                             tuple((40 + i, 75) for i in range(MAX_CANDIDATES + 1))):
            with self.subTest(combinations=combinations), self.assertRaises(ValueError):
                BenchmarkCalibration(GROUPS, BASELINE, combinations, criteria())
        with self.assertRaises(ValueError):
            BenchmarkCalibration((FanGroup("one", (1,)), FanGroup("two", (1,))),
                                 BASELINE, (CPU_COOL,), criteria())
