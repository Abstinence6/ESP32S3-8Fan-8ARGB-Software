"""Exercise the Windows pump workflow through the real Qt window and serial TX."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pc_app.tests.test_device_readback_ui import QApplication, Wire
from pc_app.tests.test_device_readback import record as readback_record


VERSION = ('FW VERSION=13 SERIAL=8 PUMP_NVS=1 DEVICE_ID=001122AABBCC '
           'PWM_HZ=1000 DC_READY=0 FANMASK=255 ARGBMASK=255 CHMASK=255')


def record(ch=1, state='off', rpm=0, pwm=0, available=1):
    return f'PUMP CH={ch} AVAILABLE={available} STATE={state} MIN_RPM={rpm} RUN_PWM={pwm}'


def frame(first=None):
    return (first or record(), *(record(ch) for ch in range(2, 9)), 'PUMP_END')


class PumpProtocolTests(unittest.TestCase):
    def test_terminated_frame_rejects_missing_duplicate_and_invalid_records(self):
        from pc_app.pump_protocol import PumpFrame
        for rows in ([record(ch=2)], [record(), record()], [record(state='starting')]):
            with self.subTest(rows=rows):
                reading = PumpFrame(frozenset({1}))
                for row in rows:
                    reading.add(row)
                self.assertIsNone(reading.finish())
        reading = PumpFrame(frozenset({1}))
        reading.add(record(state='config_fault', available=0))
        self.assertTrue(reading.finish()[1].provisioned)


@unittest.skipUnless(QApplication is not None, 'GUI dependencies not installed')
class PumpSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

    def setUp(self):
        from main import FanArgbWindow, SerialTransmitter
        config = TemporaryDirectory()
        self.addCleanup(config.cleanup)
        from PySide6.QtCore import QSettings
        settings = QSettings(str(Path(config.name) / 'pump.ini'), QSettings.Format.IniFormat)
        with patch('main.QSettings', return_value=settings):
            self.window = FanArgbWindow()
        self.addCleanup(self.window.close)
        for name in ('temperature_timer', 'serial_timer', 'sacn_timer', 'aux_status_timer',
                     'temperature_result_timer'):
            getattr(self.window, name).stop()
        self.window.dashboard.diagnostics.poll_timer.stop()
        self.port = Wire()
        self.window.port = self.port
        self.window.tx = SerialTransmitter(self.port)
        self.window.dashboard.set_connected(True, 'COM33')

    def feed(self, *lines):
        self.port.received += ('\r\n'.join(lines) + '\r\n').encode('ascii')
        self.window.poll_serial()

    def direct_usb(self):
        from main import PortIdentity
        self.port.port = 'COM33'
        self.port.is_open = True
        self.window._pump_usb_identity = PortIdentity('COM33', 0x303a, 0x1001, 'board1')
        usb = patch.object(self.window, '_usb_ports', return_value=[self.window._pump_usb_identity])
        wire_class = patch('main.serial.Serial', Wire)
        for mock in (usb, wire_class):
            mock.start()
            self.addCleanup(mock.stop)

    def preflight(self, row=None, **kwargs):
        self.feed(row or record(), 'PUMP_END')  # Selected-channel fence.
        self.feed(kwargs.get('version', VERSION), 'TYPE 1 SET=3 RPM_OK=1 DC_HW=0',
                  'CONFIG 1 PPR=2 TYPE=3', 'GPIO PWM 12 13 14 15 16 17 18 19',
                  'GPIO TACH 4 5 6 7 8 9 10 11', 'GPIO_END REBOOT=0', 'PCSTBY MODE=0 FAN=0',
                  *(f'CH {ch} FAN=100% RPM=0 TEMP=0 MODE={"cal" if kwargs.get("cal") and ch == 2 else "auto"} '
                    'SENSOR=stale FAULT=0 TYPE=3 RPM_OK=1 AVAILABLE=1' for ch in range(1, 9)),
                  *frame(row))

    def review(self, row=None):
        self.direct_usb()
        self.feed(VERSION, *frame(row))
        self.window.show_pump_settings()
        dialog = self.window.pump_settings
        dialog.check.click()
        self.preflight(row)
        return dialog

    def consent(self, button):
        from PySide6.QtWidgets import QMessageBox
        with patch.object(QMessageBox, 'warning', return_value=QMessageBox.StandardButton.Yes) as prompt:
            button.click()
        return prompt.call_args.args[2]

    def test_set_needs_fresh_post_consent_target_ack_and_matching_terminated_readback(self):
        dialog = self.review()
        dialog.min_rpm.setValue(900)
        self.assertFalse(dialog.run_pwm.isEnabled())
        self.assertTrue(dialog.save.isEnabled())
        self.assertNotIn('PUMP SET', '\n'.join(self.port.commands))
        self.assertIn('1000 Гц', self.consent(dialog.save))
        self.assertNotIn('PUMP SET', '\n'.join(self.port.commands))
        self.preflight()
        self.assertEqual(self.port.commands[-1], 'PUMP SET 1 900 100 CONFIRM')
        self.feed('OK PUMP', record(state='starting', rpm=900, pwm=100))
        self.assertNotIn('Налаштування підтверджено', dialog.result.text())
        self.feed('PUMP_END')
        self.assertIn('Налаштування підтверджено', dialog.result.text())
        self.assertIn('очікуємо новий зразок TACH', dialog.live.text())
        self.assertFalse(self.window.manual_mode_button.isEnabled())

    def test_changed_frequency_after_consent_sends_no_write(self):
        dialog = self.review()
        dialog.min_rpm.setValue(900)
        self.consent(dialog.save)
        self.preflight(version=VERSION.replace('1000', '500'))
        self.assertNotIn('PUMP SET', '\n'.join(self.port.commands))
        self.assertIn('Запис не надіслано', dialog.result.text())

    def test_active_calibration_on_other_output_blocks_commissioning(self):
        dialog = self.review()
        dialog.min_rpm.setValue(900)
        self.consent(dialog.save)
        self.preflight(cal=True)
        self.assertFalse(any(c.startswith('PUMP SET ') for c in self.port.commands))
        self.assertIn('Калібрування активне', dialog.result.text())

    def test_same_com_with_different_usb_identity_cannot_write(self):
        from main import PortIdentity
        dialog = self.review()
        dialog.min_rpm.setValue(900)
        self.consent(dialog.save)
        different_device = PortIdentity('COM33', 0x303a, 0x1001, 'board2')
        with patch.object(self.window, '_usb_ports', return_value=[different_device]):
            self.preflight()
        self.assertFalse(any(c.startswith('PUMP SET ') for c in self.port.commands))
        self.assertIn('Змінилася плата', dialog.result.text())

    def test_timeout_cannot_accept_late_readback_or_start_another_transaction(self):
        dialog = self.review()
        dialog.min_rpm.setValue(900)
        self.consent(dialog.save)
        self.preflight()
        self.feed('OK PUMP', record(state='starting', rpm=900, pwm=100))
        with patch('pump_settings_ui.time.monotonic', return_value=dialog.deadline + 1):
            self.feed('PUMP_END')
        before = self.port.commands.copy()
        dialog.poll()
        self.assertEqual(self.port.commands, before)
        self.assertFalse(dialog.records)
        self.assertIn('запис не підтверджено', dialog.result.text())

    def test_group_shared_pwm_and_scheduled_writes_exclude_pump(self):
        self.feed(VERSION + ' RTCURVE=1', *frame(record(state='running', rpm=900, pwm=100)))
        self.assertFalse(self.window.send('FANMASK MANUAL 3 80'))
        self.assertFalse(self.window.send('FANPWM 500'))
        self.assertFalse(self.window.send('CAL SMART 1'))
        self.assertTrue(self.window.send('ALLAUTO'))  # Firmware explicitly skips pump roles.
        self.window.settings.setValue('appProfilesEnabled', True)
        auto_profiles = self.window.dashboard.settings_panel.auto_profiles
        auto_profiles.blockSignals(True)
        auto_profiles.setChecked(True)
        auto_profiles.blockSignals(False)
        with patch('main.choose_automatic_profile', return_value='Balanced'):
            self.window._check_automatic_profile()
        scheduled = [int(c.split()[1]) for c in self.port.commands if c.startswith('CURVE ')]
        self.assertEqual(scheduled, list(range(2, 9)))
        self.assertNotIn('RTCURVE BEGIN', self.port.commands)

    def test_visible_diagnostics_keep_confirmed_startup_tach_distinct_from_applied_pwm(self):
        from PySide6.QtGui import QFont
        row = record(state='starting', rpm=900, pwm=40)
        self.feed(VERSION + ' READBACK=1', *frame(row))
        self.window.show()
        self.window.dashboard.open_fan(1)
        self.app.processEvents()
        self.assertTrue(self.window.pump_button.isVisible())
        self.window.dashboard._open_health_diagnostics()
        self.assertTrue(self.window.pump_diagnostic_button.isVisible())
        self.window.pump_diagnostic_button.click()
        dialog = self.window.pump_settings
        self.assertTrue(dialog.isVisible())
        font = QFont(dialog.font())
        font.setPointSizeF(font.pointSizeF() * 1.15)
        dialog.setFont(font)
        self.assertTrue(self.window.dashboard.diagnostics.readback.request(1))
        self.feed(readback_record(1, mode='pump', dutyRequest=None, reason='dc_lock',
                                  pumpState='starting', pumpMinRpm=900, pumpRunPwm=40), 'READBACK_END')
        self.app.processEvents()
        self.assertIs(self.app.activeModalWidget(), dialog)
        self.assertIn('900 RPM / 40% PWM', dialog.live.text())
        self.assertIn('100% PWM · дійсний TACH: — RPM', dialog.live.text())
        for label in (dialog.connection, dialog.live, dialog.target_label, dialog.notice):
            self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()), label.text())

    def test_ack_with_mismatched_settings_is_not_success(self):
        dialog = self.review()
        dialog.min_rpm.setValue(900)
        self.consent(dialog.save)
        self.preflight()
        self.feed('OK PUMP', record(state='starting', rpm=1000, pwm=100), 'PUMP_END')
        self.assertIn('запис не підтверджено', dialog.result.text())
        self.assertIn('1000 RPM', dialog.live.text())

    def test_disconnect_before_terminator_cannot_confirm_write(self):
        dialog = self.review()
        dialog.min_rpm.setValue(900)
        self.consent(dialog.save)
        self.preflight()
        self.feed('OK PUMP', record(state='starting', rpm=900, pwm=100))
        self.window.disconnect(manual=True)
        self.window.handle_line('PUMP_END')
        self.assertFalse(dialog.records)
        self.assertFalse(dialog.save.isEnabled())
        self.assertIn('запис не підтверджено', dialog.result.text())

    def test_lan_and_proxy_cannot_write_through_any_ui_route(self):
        from lan_control import usb_only
        self.direct_usb()
        for flag in ('is_lan', 'is_proxy'):
            with self.subTest(flag=flag), patch.object(self.port, flag, True, create=True):
                self.feed(VERSION, *frame())
                self.window.show_pump_settings()
                self.assertFalse(self.window.pump_settings.check.isEnabled())
                self.assertFalse(self.window.send('PUMP SET 1 900 100 CONFIRM'))
                self.assertFalse(self.window.send('PUMP OFF 1 CONFIRM'))
        self.assertTrue(usb_only('PUMP OFF 1 CONFIRM'))
        self.assertFalse(usb_only('PUMP? 1'))
        self.assertFalse(any(cmd.startswith('PUMP ') for cmd in self.port.commands))

    def test_remove_warns_not_power_off_and_requires_off_readback(self):
        row = record(state='running', rpm=900, pwm=100)
        dialog = self.review(row)
        self.assertIn('НЕ вимикає живлення', self.consent(dialog.remove))
        self.preflight(row)
        self.assertEqual(self.port.commands[-1], 'PUMP OFF 1 CONFIRM')
        self.feed('OK PUMP', record(), 'PUMP_END')
        self.assertIn('Роль прибрано (підтверджено)', dialog.result.text())
        self.assertFalse(dialog.records[1].provisioned)

    def test_startup_discovers_read_only_and_waits_for_complete_pump_frame(self):
        self.feed(VERSION)
        self.assertEqual([c for c in self.port.commands if c.startswith('PUMP')], ['PUMP?'])
        self.feed(*frame(record(state='starting', rpm=900, pwm=100))[:-1])
        self.assertFalse(self.window.pump_settings.records)
        self.feed('PUMP_END')
        self.assertEqual(self.window.pump_settings.records[1].state, 'starting')
        self.assertFalse(self.window.send('FAN 1 80'))
        self.assertTrue(self.window.send('FAN 2 80'))
