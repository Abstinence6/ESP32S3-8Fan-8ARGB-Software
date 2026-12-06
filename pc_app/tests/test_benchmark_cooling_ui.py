"""Offscreen Windows workspace integration; never open a physical transport."""
from contextlib import ExitStack
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pc_app.tests.test_device_readback import record
from pc_app.tests.test_device_readback_ui import Wire

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    import pyqtgraph  # noqa: F401
    import serial  # noqa: F401
except ImportError:
    QApplication = None


@unittest.skipUnless(QApplication is not None, 'GUI dependencies not installed')
class BenchmarkCoolingUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

    def setUp(self):
        from main import FanArgbWindow, SerialTransmitter, TelemetryStore

        cleanup = self.enterContext(ExitStack())
        temp = Path(cleanup.enter_context(TemporaryDirectory()))
        self.settings = QSettings(str(temp / 'benchmark.ini'), QSettings.Format.IniFormat)
        with patch('main.QSettings', return_value=self.settings), \
                patch('main.TelemetryStore', side_effect=lambda: TelemetryStore(temp / 'telemetry.sqlite3')), \
                patch.object(FanArgbWindow, 'refresh_ports'):
            self.window = FanArgbWindow()
        cleanup.callback(self.window.close)
        for name in ('temperature_timer', 'serial_timer', 'sacn_timer', 'aux_status_timer',
                     'temperature_result_timer', 'metadata_timer'):
            getattr(self.window, name).stop()
        self.shell = self.window.dashboard
        self.shell.diagnostics.poll_timer.stop()
        self.wire = Wire(lan=True)
        self.window.port = self.wire
        self.window.tx = SerialTransmitter(self.wire)
        self.shell.set_connected(True, 'TEST LAN')
        self.window.resize(920, 700)
        self.window.show()
        self.shell.show_page('fans')
        self.app.processEvents()
        self.wire.commands.clear()
        self.before = {k: self.settings.value(k) for k in self.settings.allKeys()}

    def open_dialog(self):
        self.assertTrue(self.shell.benchmark_button.isVisible())
        self.shell.benchmark_button.click()
        self.dialog = self.shell.benchmark_dialog
        assert self.dialog is not None
        self.addCleanup(self.dialog.close)
        self.app.processEvents()
        self.assertTrue(self.dialog.isVisible())
        return self.dialog

    def assert_no_live_side_effects(self):
        self.assertEqual(self.wire.commands, [])
        self.assertEqual({k: self.settings.value(k) for k in self.settings.allKeys()}, self.before)

    def test_completed_diagnostic_readback_never_enables_live_start(self):
        panel = self.shell.diagnostics.readback
        panel.set_version('1')
        self.assertTrue(panel.request())
        for ch in range(1, 9):
            panel.handle_line(record(ch))
        self.wire.commands.clear()  # deliberate mock read request is outside the benchmark
        dialog = self.open_dialog()
        self.assertIn('немає', dialog.live_evidence.text())
        panel.handle_line('READBACK_END')
        dialog.timer.timeout.emit()
        self.assertIn('8/8', dialog.live_evidence.text())
        self.assertFalse(dialog.live_start.isEnabled())
        dialog.live_start.click()
        self.assert_no_live_side_effects()
        panel.reset_session()
        dialog.timer.timeout.emit()
        self.assertIn('немає', dialog.live_evidence.text())

    def test_demo_buttons_complete_three_trials_without_real_commands_or_settings(self):
        with patch('benchmark_cooling_ui.monotonic', return_value=100.0) as clock:
            dialog = self.open_dialog()
            clips = (dialog.live_evidence, dialog.live_blockers, dialog.demo_status)
            for label in clips:
                self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()), label.text())
            for _ in range(3):
                dialog.demo_start.click()
                self.assertTrue(dialog.demo_finish.isEnabled())
                self.assertIn('PWM підтверджено', dialog.demo_status.text())
                for _ in range(6):
                    clock.return_value += 1
                    dialog.timer.timeout.emit()
                dialog.demo_finish.click()
            self.assertIn('90%', dialog.demo_status.text())
            self.assertIn('85%', dialog.demo_status.text())
            self.assertIn('Нічого не застосовано', dialog.demo_status.text())
            self.assertEqual(dialog.results.count(), 3)
            self.assert_no_live_side_effects()
            self.app.processEvents()
            self.assertGreaterEqual(dialog.demo_status.height(),
                                    dialog.demo_status.heightForWidth(dialog.demo_status.width()))
            preview_path = os.getenv('FANARGB_BENCHMARK_PREVIEW')
            if preview_path:
                self.assertTrue(dialog.grab().save(preview_path, 'PNG'))

    def test_explicit_cancel_and_escape_both_restore_and_stop_sampling(self):
        dialog = self.open_dialog()
        dialog.demo_start.click()
        dialog.demo_cancel.click()
        self.assertIn('Скасовано', dialog.demo_status.text())
        workflow = dialog.workflow
        assert workflow is not None
        self.assertTrue(workflow.restored)
        dialog.demo_start.click()  # new demo after cancellation
        workflow = dialog.workflow
        assert workflow is not None
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        self.assertFalse(dialog.isVisible())
        self.assertFalse(dialog.timer.isActive())
        self.assertTrue(workflow.restored)
        self.assertIsNone(workflow.recommendation)
        self.assert_no_live_side_effects()
