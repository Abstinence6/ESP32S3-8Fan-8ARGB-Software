"""Schema 1 fixture mirrors include/DeviceReadback.h; no device is opened."""
import json
import unittest


def record(channel, uptime=10000, **changes):
    fan = dict(available=True, fault=False, resetAllowed=False, canSetAuto=True,
               canSetDuty=True, partialPwm=True, canSetRpm=True, mode="manual",
               pwm=100, rpm=None, dutyRequest=30, rpmRequest=None, temp=475,
               temp2=None, reason="overheat", tempSource="usb", temp2Source=None)
    fan.update(changes)
    light = dict(available=True, outputEnabled=False, mode="OFF", brightness=125,
                 pattern=0, group=0, solidColor=None)
    group = dict(configured=False, outputEnabled=False, fullActive=False, mask=0,
                 pattern=0, brightness=0, speed=0)
    return 'READBACK ' + json.dumps(dict(schema=1, channel=channel, uptimeMs=uptime,
                                         fan=fan, light=light, group=group), separators=(',', ':'))


class ReadbackTests(unittest.TestCase):
    def setUp(self):
        try:
            from pc_app.device_readback import ReadbackSession
        except ModuleNotFoundError as exc:
            if exc.name != 'pc_app.device_readback':
                raise
            self.fail('Canonical READBACK session is not implemented')
        self.session = ReadbackSession()
        self.port = object()

    def test_version_gate_and_terminated_snapshot_separate_request_from_applied(self):
        model, port = self.session, self.port
        self.assertIsNone(model.begin(port, 1, 3))
        model.set_version(port, '2')
        self.assertIsNone(model.begin(port, 1, 3))
        model.set_version(port, '1')
        self.assertEqual(model.begin(port, 1, 3), 'READBACK 3')
        self.assertFalse(model.observe(port, 'OK', 1.1))
        self.assertTrue(model.observe(port, record(3), 1.2))
        self.assertIsNone(model.snapshot)
        self.assertTrue(model.observe(port, 'READBACK_END', 1.3))
        self.assertEqual([row.channel for row in model.snapshot.rows], [3])
        row = model.snapshot.rows[0]
        self.assertEqual((row.duty_request, row.pwm, row.rpm_request, row.rpm, row.reason),
                         (30, 100, None, None, 'overheat'))

    def test_whole_frame_requires_exact_channels_schema_and_common_uptime(self):
        model, port = self.session, self.port
        model.set_version(port, '1')
        rows = [record(n) for n in range(1, 9)]
        for invalid in (rows[:-1], rows + [rows[0]], rows[:-1] + [record(0)],
                        rows[:-1] + [record(8, 10001)], rows[:-1] + ['READBACK broken'],
                        rows[:-1] + [rows[-1].replace('"schema":1', '"schema":true')],
                        rows[:-1] + [rows[-1].replace('"schema":1', '"schema":1,"schema":1')],
                        rows[:-1] + [record(8, pwm=True)], rows[:-1] + [record(8, rpmRequest=700)]):
            with self.subTest(last=invalid[-1][:70]):
                self.assertEqual(model.begin(port, 1), 'READBACK')
                for line in invalid + ['READBACK_END']:
                    model.observe(port, line, 2)
                self.assertIsNone(model.snapshot)
                self.assertEqual(model.status, 'invalid')
        self.assertEqual(model.begin(port, 3), 'READBACK')
        for line in list(reversed(rows)) + ['READBACK_END']:
            model.observe(port, line, 4)
        self.assertEqual([r.channel for r in model.snapshot.rows], list(range(1, 9)))

    def test_pump_state_keeps_configured_duty_separate_from_applied_and_tach_unknown(self):
        model, port = self.session, self.port
        model.set_version(port, '1')
        model.begin(port, 1, 3)
        model.observe(port, record(3, mode='pump', dutyRequest=None, reason='pump_fault',
                                   pumpState='fault', pumpMinRpm=900, pumpRunPwm=40), 2)
        model.observe(port, 'READBACK_END', 2)
        self.assertEqual(model.status, 'live')
        row = model.snapshot.rows[0]
        self.assertEqual((row.pump_state, row.pump_min_rpm, row.pump_run_pwm, row.pwm, row.rpm),
                         ('fault', 900, 40, 100, None))

    def test_timeout_requires_drain_and_late_frame_cannot_be_published(self):
        model, port = self.session, self.port
        model.set_version(port, '1')
        self.assertEqual(model.begin(port, 1, 3), 'READBACK 3')
        self.assertIsNone(model.begin(port, 1.2, 3))
        model.observe(port, record(3), 1.3)
        model.advance(port, 4)
        self.assertEqual(model.status, 'timeout')
        for now in (5, 10, 50):
            self.assertIsNone(model.begin(port, now, 3))
        model.observe(port, 'READBACK_END', 51)
        self.assertIsNone(model.snapshot)
        self.assertEqual(model.begin(port, 52, 3), 'READBACK 3')

    def test_receipt_age_other_messages_and_transport_change_do_not_resurrect_data(self):
        model, port = self.session, self.port
        model.set_version(port, '1')
        model.begin(port, 1, 3)
        model.observe(port, record(3, pwm=0, dutyRequest=0, rpm=0, reason=None), 2)
        model.observe(port, 'READBACK_END', 3)
        row = model.snapshot.rows[0]
        self.assertEqual((row.duty_request, row.pwm, row.rpm, row.reason), (0, 0, 0, None))
        model.observe(port, 'PONG 5', 14)
        model.advance(port, 15)
        self.assertEqual(model.status, 'stale')
        self.assertIsNone(model.snapshot)
        model.begin(port, 16, 3)
        other = object()
        model.observe(other, record(3), 17)
        model.observe(other, 'READBACK_END', 18)
        self.assertIsNone(model.snapshot)
        self.assertIsNone(model.begin(other, 18, 3))

    def test_clock_regression_revokes_capability_until_new_version(self):
        model, port = self.session, self.port
        model.set_version(port, '1')
        for now, uptime in ((1, 40000), (5, 81)):
            model.begin(port, now, 3)
            model.observe(port, record(3, uptime), now + 1)
            model.observe(port, 'READBACK_END', now + 2)
        self.assertIsNone(model.snapshot)
        self.assertEqual(model.status, 'reset')
        self.assertIsNone(model.begin(port, 8, 3))
        model.set_version(port, '1')
        self.assertEqual(model.begin(port, 9, 3), 'READBACK 3')
        model.observe(port, record(3, 104), 10)
        model.observe(port, 'READBACK_END', 11)
        self.assertEqual(model.snapshot.uptime_ms, 104)

    def test_maintenance_revokes_live_rows_and_discards_pending_frame(self):
        model, port = self.session, self.port
        model.set_version(port, '1')
        model.begin(port, 1, 3)
        model.observe(port, record(3), 2)
        model.observe(port, 'READBACK_END', 2.1)
        model.begin(port, 3, 3)
        model.advance(port, 3.1, paused=True)
        self.assertIsNone(model.snapshot)
        self.assertEqual(model.status, 'paused')
        self.assertIsNone(model.begin(port, 10, 3))
        model.observe(port, record(3), 11)
        model.observe(port, 'READBACK_END', 11.1)
        self.assertIsNone(model.snapshot)
        self.assertEqual(model.begin(port, 12, 3), 'READBACK 3')
