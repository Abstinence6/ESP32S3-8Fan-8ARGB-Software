"""Deterministic owner/worker races when the user disables LAN auto-connect."""
from concurrent.futures import Future
from dataclasses import dataclass
from unittest import TestCase

from pc_app.lan_discovery import LanCandidate
from pc_app.light.lan import LightLan, Selection


SELECTED = Selection('192.168.1.15', 'aabbccddeeff', 'FANARGB-OTA-V1:ESP32C6-LIGHT-CDC')
ZONES = [dict(channel=ch, mode='solid', brightness=255, leds=10, color='#010203') for ch in range(1, 9)]


class Wire:
    capabilities = dict(PC_HEARTBEAT='1', PC_TIMEOUT_MS='30000')

    def __init__(self):
        self.closes = 0
        self.commands = []

    def close(self):
        self.closes += 1

    def _reply(self, command, match):
        self.commands.append(command)
        reply = ['OK PCHEARTBEAT']
        assert match(reply)
        return reply


@dataclass
class Submission:
    future: Future
    args: tuple


class ControlledExecutor:
    """Keep the real LightLan owner logic; finish its worker futures explicitly."""
    def __init__(self):
        self.submissions = []
        self.running = True

    def submit(self, _function, *args):
        future = Future()
        if self.running:
            future.set_running_or_notify_cancel()
        self.submissions.append(Submission(future, args))
        return future

    def shutdown(self, wait=True):
        for item in self.submissions:
            if not item.future.done():
                item.future.set_exception(OSError('test worker stopped'))


class LanAutoCancellationTests(TestCase):
    def owner(self):
        owner = LightLan()
        owner._executor.shutdown(wait=True)
        worker = ControlledExecutor()
        owner._executor = worker
        self.addCleanup(owner.close)
        return owner, worker

    def finish_open(self, owner, worker, wire=None):
        wire = Wire() if wire is None else wire
        worker.submissions[-1].future.set_result((wire, SELECTED, ZONES))
        owner.service()
        return wire

    def begin_automatic_open(self, origin):
        owner, worker = self.owner()
        if origin == 'discovery':
            owner._candidates = [LanCandidate(SELECTED.device_id, SELECTED.ip, SELECTED.target)]
            owner._search_generation = 1
            self.assertTrue(owner.service_auto_connect())
        elif origin == 'remembered':
            owner._remembered = SELECTED
            self.assertTrue(owner.service_auto_connect())
        elif origin == 'reconnect':
            owner.connect(SELECTED)
            first = self.finish_open(owner, worker)
            owner._lost()
            self.assertEqual(first.closes, 1)
            owner._retry_at = 0
            owner.service()
        else:
            raise AssertionError(origin)
        return owner, worker

    def test_disabled_auto_connect_rejects_late_success_from_every_automatic_origin(self):
        for origin in ('discovery', 'remembered', 'reconnect'):
            with self.subTest(origin=origin):
                owner, worker = self.begin_automatic_open(origin)
                cancelled = worker.submissions[-1].args[1]
                remembered = owner.state()['remembered_identity']
                owner.set_auto_connect(False)
                self.assertTrue(cancelled.is_set())
                self.assertTrue(owner.reserved)  # No USB owner until the old worker is reaped.
                wire = self.finish_open(owner, worker)
                self.assertEqual(wire.closes, 1)
                self.assertEqual(wire.commands, [])
                self.assertIsNone(owner.state()['session'])
                self.assertEqual(owner.state()['channels'], [])
                self.assertEqual(owner.state()['remembered_identity'], remembered)
                self.assertFalse(owner.reserved)
                self.assertFalse(owner.service_auto_connect())

    def test_completed_but_unconsumed_automatic_result_is_also_closed(self):
        owner, worker = self.begin_automatic_open('remembered')
        wire = Wire()
        worker.submissions[-1].future.set_result((wire, SELECTED, ZONES))
        owner.set_auto_connect(False)
        owner.service()
        self.assertEqual(wire.closes, 1)
        self.assertEqual(wire.commands, [])
        self.assertIsNone(owner.state()['session'])

    def test_reenable_before_late_success_requires_a_new_uncancelled_attempt(self):
        owner, worker = self.begin_automatic_open('remembered')
        old_cancel = worker.submissions[-1].args[1]
        owner.set_auto_connect(False)
        owner.set_auto_connect(True)
        self.assertFalse(owner.service_auto_connect())
        old_wire = self.finish_open(owner, worker)
        self.assertEqual(old_wire.closes, 1)
        self.assertIsNone(owner.state()['session'])
        self.assertTrue(owner.service_auto_connect())
        self.assertEqual(len(worker.submissions), 2)
        new_cancel = worker.submissions[-1].args[1]
        self.assertIsNot(new_cancel, old_cancel)
        self.assertTrue(old_cancel.is_set())
        self.assertFalse(new_cancel.is_set())
        new_wire = self.finish_open(owner, worker)
        self.assertIsNotNone(owner.state()['session'])
        self.assertEqual(new_wire.closes, 0)

    def test_cancelled_queued_worker_and_late_failure_leave_no_selection_or_error(self):
        for outcome in ('queued', 'failure'):
            with self.subTest(outcome=outcome):
                owner, worker = self.owner()
                owner._remembered = SELECTED
                worker.running = outcome != 'queued'
                self.assertTrue(owner.service_auto_connect())
                future = worker.submissions[-1].future
                owner.set_auto_connect(False)
                if outcome == 'queued':
                    self.assertTrue(future.cancelled())
                else:
                    future.set_exception(OSError('connect stopped'))
                owner.service()
                self.assertFalse(owner.reserved)
                self.assertIsNone(owner.state()['session'])
                self.assertIsNone(owner.state()['error'])

    def test_disabling_during_manual_open_preserves_the_explicit_attempt(self):
        owner, worker = self.owner()
        owner.connect(SELECTED)
        cancelled = worker.submissions[-1].args[1]
        owner.set_auto_connect(False)
        self.assertFalse(cancelled.is_set())
        wire = self.finish_open(owner, worker)
        self.assertEqual(wire.closes, 0)
        self.assertIsNotNone(owner.state()['session'])
        self.assertFalse(owner.state()['auto_connect']['armed'])

    def test_disabling_after_automatic_open_preserves_the_live_session(self):
        owner, worker = self.begin_automatic_open('remembered')
        wire = self.finish_open(owner, worker)
        session = owner.state()['session']
        owner.set_auto_connect(False)
        owner.service()
        self.assertEqual(owner.state()['session'], session)
        self.assertEqual(wire.closes, 0)
        self.assertTrue(owner.reserved)

    def test_search_finishing_after_pause_does_not_open_a_connection(self):
        owner, worker = self.owner()
        owner.discover()
        owner.set_auto_connect(False)
        worker.submissions[-1].future.set_result([LanCandidate(SELECTED.device_id, SELECTED.ip, SELECTED.target)])
        owner.service()
        self.assertFalse(owner.service_auto_connect())
        self.assertEqual(len(worker.submissions), 1)
        self.assertIsNone(owner.state()['session'])
