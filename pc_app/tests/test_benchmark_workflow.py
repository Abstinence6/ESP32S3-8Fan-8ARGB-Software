from dataclasses import replace
import unittest
from unittest.mock import patch

from pc_app.benchmark_cooling import Phase, Rejection, TrialKind


class BenchmarkWorkflowTests(unittest.TestCase):
    def setUp(self):
        from pc_app.benchmark_workflow import BenchmarkWorkflow, demo_plan, SimulatedBenchmarkTransport

        self.now = 100.0
        self.plan = demo_plan()
        self.transport = SimulatedBenchmarkTransport()
        self.workflow = BenchmarkWorkflow(self.plan, self.transport, clock=lambda: self.now)

    def read_original_modes(self):
        lease = self.transport.acquire()
        try:
            return [(r.mode, r.duty_request, r.rpm_request)
                    for r in self.transport.readback(lease, self.now).rows[:3]]
        finally:
            self.transport.release(lease)

    def run_trial(self):
        self.workflow.start()
        self.assertEqual(self.plan.progress.phase, Phase.RUNNING, self.workflow.error)
        for _ in range(6):
            self.now += 1
            self.workflow.poll()
        self.workflow.finish()
        self.assertTrue(self.workflow.restored)

    def test_baseline_candidate_and_confirmation_restore_original_modes_between_runs(self):
        original = self.read_original_modes()
        self.assertEqual(original, [('auto', None, None), ('manual', 65, None), ('rpm', None, 1300)])
        for kind in (TrialKind.BASELINE, TrialKind.CANDIDATE, TrialKind.CONFIRMATION):
            self.assertEqual(self.plan.next_trial.kind, kind)
            self.assertIsNone(self.workflow.recommendation)
            self.run_trial()
            self.assertEqual(self.read_original_modes(), original)
        self.assertEqual(self.plan.progress.phase, Phase.COMPLETE)
        self.assertEqual(self.workflow.recommendation, (90, 85))

    def test_no_write_when_lease_is_held_by_another_owner(self):
        original = self.read_original_modes()
        owner = self.transport.acquire()
        self.workflow.start()
        self.assertIn('зайнято', self.workflow.error)
        self.assertIsNone(self.plan.progress.active_trial)
        self.transport.release(owner)  # still owned by the caller, not the rejected workflow
        self.assertEqual(self.read_original_modes(), original)

    def test_unknown_throttle_missing_tach_and_thermal_margin_block_before_any_write(self):
        for invalidate, reason in (
            (lambda s: replace(s, cpu=replace(s.cpu, thermal_throttled=None)), Rejection.THROTTLE_UNKNOWN),
            (lambda s: replace(s, tach=replace(s.tach, fault_free=None)), Rejection.TACH_UNAVAILABLE),
            (lambda s: replace(s, cpu=replace(s.cpu, temp_c=93)), Rejection.THERMAL_MARGIN),
            (lambda s: replace(s, gpu=replace(s.gpu, at=s.gpu.at - 3)), Rejection.STALE),
        ):
            with self.subTest(reason=reason):
                self.setUp()
                read = self.transport.sample
                with patch.object(self.transport, 'sample', side_effect=lambda *a: invalidate(read(*a))), \
                        patch.object(self.transport, 'set_temporary', wraps=self.transport.set_temporary) as write:
                    self.workflow.start()
                    self.assertIn(reason, self.workflow.error)
                    write.assert_not_called()

    def test_echoed_request_with_different_effective_pwm_cannot_start(self):
        original = self.read_original_modes()
        write = self.transport.set_temporary

        def overridden(lease, duties):
            write(lease, duties)
            self.transport._rows[2] = replace(self.transport._rows[2], pwm=100, reason='overheat')

        with patch.object(self.transport, 'set_temporary', side_effect=overridden):
            self.workflow.start()
        self.assertIn('фактичний PWM', self.workflow.error)
        self.assertTrue(self.workflow.restored)
        self.assertEqual(self.read_original_modes(), original)

    def test_sensor_silence_ticks_to_abort_without_observations(self):
        original = self.read_original_modes()
        self.workflow.start()
        with patch.object(self.transport, 'sample', return_value=None):
            self.now += 1
            self.workflow.poll()
            self.assertEqual(self.plan.progress.phase, Phase.RUNNING)
            self.now += 2
            self.workflow.poll()
        self.assertEqual(self.plan.progress.reason, Rejection.STALE)
        self.assertTrue(self.workflow.restored)
        self.assertEqual(self.read_original_modes(), original)

    def test_cancel_restores_and_never_exposes_recommendation(self):
        original = self.read_original_modes()
        self.workflow.start()
        self.workflow.cancel()
        self.workflow.cancel()
        self.assertEqual(self.plan.progress.phase, Phase.CANCELLED)
        self.assertTrue(self.workflow.restored)
        self.assertIsNone(self.workflow.recommendation)
        self.assertEqual(self.read_original_modes(), original)

    def test_incomplete_restore_frame_never_claims_restoration(self):
        self.workflow.start()
        reply = self.transport._reply
        frames = iter((list(reply()), list(reply())[:-1]))

        with patch.object(self.transport, '_reply', side_effect=lambda: iter(next(frames))):
            self.workflow.finish()
        self.assertFalse(self.workflow.restored)
        self.assertIn('Відновлення не підтверджено', self.workflow.error)
        self.assertIsNone(self.workflow.recommendation)
        self.transport.release(self.transport.acquire())  # the failed confirmation still released the lease

    def test_finish_rechecks_current_readback_instead_of_certifying_last_poll(self):
        self.workflow.start()
        for _ in range(6):
            self.now += 1
            self.workflow.poll()
        self.transport._rows[2] = replace(self.transport._rows[2], pwm=100, reason='overheat')
        self.workflow.finish()
        self.assertIn('фактичний PWM', self.workflow.error)
        self.assertFalse(self.plan.results)
        self.assertTrue(self.workflow.restored)

    def test_lost_lease_reverts_on_device_but_does_not_claim_readback(self):
        original = self.read_original_modes()
        self.workflow.start()
        lease = self.transport._lease
        assert lease is not None
        self.transport.release(lease)  # simulate loss/fallback on the controller
        self.now += 1
        self.workflow.poll()
        self.assertIn('Ексклюзивний доступ втрачено', self.workflow.error)
        self.assertIn('Відновлення не підтверджено', self.workflow.error)
        self.assertFalse(self.workflow.restored)
        self.assertIsNone(self.workflow.recommendation)
        self.assertEqual(self.read_original_modes(), original)

    def test_fault_after_write_aborts_before_workload_and_restores(self):
        original = self.read_original_modes()
        read = self.transport.sample

        def bad_after_write(lease, snapshot, now):
            sample = read(lease, snapshot, now)
            assert sample is not None
            if snapshot.rows[0].mode == 'manual':
                return replace(sample, tach=replace(sample.tach, fault_free=False))
            return sample

        with patch.object(self.transport, 'sample', side_effect=bad_after_write):
            self.workflow.start()
        self.assertEqual(self.plan.progress.reason, Rejection.TACH_UNAVAILABLE)
        self.assertTrue(self.workflow.restored)
        self.assertEqual(self.read_original_modes(), original)
