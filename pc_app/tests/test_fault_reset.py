"""Exercise the desktop against an intercepted controller transport, never hardware."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication, QMessageBox
    import pyqtgraph  # noqa: F401
    import serial  # noqa: F401
except ImportError:
    QApplication = None


class InterceptedPort:
    in_waiting = 0

    def __init__(self):
        self.commands = []
        self.received = b""

    def write(self, data):
        self.commands.append(data.decode("ascii").rstrip("\n"))
        return len(data)

    def read(self, size):
        data, self.received = self.received[:size], self.received[size:]
        self.in_waiting = len(self.received)
        return data

    def close(self):
        pass


@unittest.skipUnless(QApplication is not None, "GUI dependencies not yet installed")
class FaultResetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from main import FanArgbWindow, SerialTransmitter

        config = TemporaryDirectory()
        self.addCleanup(config.cleanup)
        settings = QSettings(str(Path(config.name) / "settings.ini"), QSettings.Format.IniFormat)
        with patch("main.QSettings", return_value=settings):
            self.window = FanArgbWindow()
        self.addCleanup(self.window.close)
        for name in ("temperature_timer", "serial_timer", "sacn_timer", "aux_status_timer",
                     "temperature_result_timer"):
            getattr(self.window, name).stop()
        self.panel = self.window.dashboard.diagnostics
        self.panel.poll_timer.stop()
        self.port = InterceptedPort()
        self.window.port = self.port
        self.window.tx = SerialTransmitter(self.port)
        self.window.dashboard.set_connected(True, "TEST")
        self.feed("FW VERSION=13 SERIAL=8 FANMASK=255 ARGBMASK=255 CHMASK=255")
        self.window.fan_box.setCurrentIndex(2)
        self.port.commands.clear()

    def feed(self, *lines):
        self.port.received += ("\n".join(lines) + "\n").encode("ascii")
        self.port.in_waiting = len(self.port.received)
        self.window.poll_serial()

    @staticmethod
    def health(channel, fault="1", available="1"):
        reason = "fault" if fault == "1" else "sensor"
        return (f"HEALTH {channel} PWM=100 RPM=0 TACH=seen TACH_VALID=0 SENSOR=stale "
                f"SOURCE=none AGE_MS=- FAILSAFE={reason} FAULT={fault} DC_READY=0 "
                f"AVAILABLE={available} MODE=auto")

    def poll(self, **health_fields):
        self.panel.refresh()
        self.feed(*(self.health(i, **(health_fields if i == 3 else {"fault": "0"}))
                    for i in range(1, 9)), "HEALTH_END")

    def confirm(self):
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes) as ask:
            self.assertTrue(self.panel.reset_fault_button.isEnabled())
            self.panel.reset_fault_button.click()
        self.assertIn("03", ask.call_args.args[2])
        self.assertEqual(ask.call_args.args[-1], QMessageBox.StandardButton.No)

    def test_only_selected_fan_is_reset_and_completed_firmware_health_proves_it(self):
        self.poll()
        self.confirm()
        self.assertEqual(self.port.commands, ["HEALTH", "HEALTH 3"])
        self.feed(self.health(3), "HEALTH_END")
        self.assertEqual(self.port.commands, ["HEALTH", "HEALTH 3", "CLEARFAULT 3", "HEALTH 3"])
        self.feed("OK", self.health(3, fault="0"))
        self.assertFalse(self.panel.reset_fault_button.isEnabled())
        self.assertIn("очікуємо", self.panel.fault_reset_status.text().lower())
        self.feed("HEALTH_END")
        self.assertIn("FAULT=0", self.panel.fault_reset_status.text())
        self.assertIn("захист", self.panel.table.item(2, 7).text())
        self.assertEqual(self.port.commands.count("CLEARFAULT 3"), 1)

    def test_cancelling_confirmation_does_not_send_anything(self):
        self.poll()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as ask:
            self.panel.reset_fault_button.click()
        ask.assert_called_once()
        self.assertEqual(self.port.commands, ["HEALTH"])

    def test_unverified_or_healthy_channel_cannot_start_the_reset(self):
        self.feed(self.health(3), "HEALTH_END")  # no requested poll
        self.assertFalse(self.panel.reset_fault_button.isEnabled())
        for fields in ({"fault": "0"}, {"available": "0"}, {"fault": "invalid"}):
            with self.subTest(fields=fields):
                self.poll(**fields)
                self.assertFalse(self.panel.reset_fault_button.isEnabled())
        self.window._version_received = False
        self.poll()
        self.assertFalse(self.panel.reset_fault_button.isEnabled())
        self.assertEqual(self.port.commands, ["HEALTH"] * 4)

    def test_service_view_does_not_authorize_uninstalled_fan(self):
        self.poll()
        self.window.dashboard.set_fan_installed_mask(255 ^ (1 << 2))
        self.panel.show_all.setChecked(True)
        self.window.fan_box.setCurrentIndex(2)
        self.assertFalse(self.panel.table.isRowHidden(2))
        self.assertFalse(self.panel.reset_fault_button.isEnabled())
        self.assertEqual(self.port.commands, ["HEALTH", "CONFIG 1", "CONFIG 3"])

    def test_precheck_rejects_changed_selection_and_newly_healthy_fan(self):
        self.poll()
        self.confirm()
        self.window.fan_box.setCurrentIndex(3)
        self.feed(self.health(3), "HEALTH_END")
        self.assertIn("FAN 03", self.panel.fault_reset_status.text())
        self.assertIn("не надіслано", self.panel.fault_reset_status.text())
        self.window.fan_box.setCurrentIndex(2)
        self.confirm()
        self.feed(self.health(3, fault="0"), "HEALTH_END")
        self.assertIn("аварії немає", self.panel.fault_reset_status.text())
        self.assertEqual(self.port.commands, ["HEALTH", "HEALTH 3", "CONFIG 4", "CONFIG 3", "HEALTH 3"])

    def test_transport_change_during_confirmation_cancels_reset(self):
        self.poll()

        def reconnect(*_args):
            self.window.disconnect(manual=True)
            self.window.port = InterceptedPort()
            self.window.dashboard.set_connected(True, "RECONNECTED")
            return QMessageBox.StandardButton.Yes

        with patch.object(QMessageBox, "question", side_effect=reconnect):
            self.panel.reset_fault_button.click()
        self.assertEqual(self.port.commands, ["HEALTH"])
        self.assertEqual(self.window.port.commands, [])
        self.assertFalse(self.panel.reset_fault_button.isEnabled())

    def test_post_reset_fault_remains_without_automatic_retry(self):
        self.poll()
        self.confirm()
        self.feed(self.health(3), "HEALTH_END")
        self.feed("ERR command", self.health(3), "HEALTH_END")
        self.assertIn("аварія залишається (FAULT=1)", self.panel.fault_reset_status.text())
        self.assertEqual(self.port.commands, ["HEALTH", "HEALTH 3", "CLEARFAULT 3", "HEALTH 3"])

    def test_wrong_or_ambiguous_channel_in_readback_is_not_proof(self):
        for rows in ((self.health(4, fault="0"),),
                     (self.health(3, fault="0") + " FAULT=0",),
                     (self.health(3, fault="0"), self.health(3, fault="0"))):
            with self.subTest(rows=rows):
                self.port.commands.clear()
                self.poll()
                self.confirm()
                self.feed(self.health(3), "HEALTH_END")
                self.feed("OK", *rows, "HEALTH_END")
                self.assertIn("результат невідомий", self.panel.fault_reset_status.text())
                self.assertEqual(self.port.commands, ["HEALTH", "HEALTH 3", "CLEARFAULT 3", "HEALTH 3"])

    def test_timed_out_readback_is_not_reused_by_a_later_request(self):
        from PySide6.QtTest import QTest

        with patch("diagnostics_ui.HEALTH_TIMEOUT_MS", 400):
            self.poll()
            self.confirm()
            self.feed(self.health(3), "HEALTH_END")
            self.feed("OK")
            QTest.qWait(500)
            self.panel.refresh()
            self.assertEqual(self.port.commands, ["HEALTH", "HEALTH 3", "CLEARFAULT 3", "HEALTH 3"])
            self.assertIn("результат невідомий", self.panel.fault_reset_status.text())
            self.feed(self.health(3, fault="0"), "HEALTH_END")
            self.assertIn("результат невідомий", self.panel.fault_reset_status.text())
            self.assertFalse(self.panel.reset_fault_button.isEnabled())
            self.poll()
            self.assertTrue(self.panel.reset_fault_button.isEnabled())
            self.assertEqual(self.port.commands, ["HEALTH", "HEALTH 3", "CLEARFAULT 3", "HEALTH 3", "HEALTH"])

    def test_poll_and_raw_console_health_cannot_overlap_reset_readback(self):
        self.poll()
        self.confirm()
        self.feed(self.health(3), "HEALTH_END")
        self.panel.refresh()
        self.window.raw_input.setText("health 03")
        self.window.send_raw()
        self.assertEqual(self.port.commands, ["HEALTH", "HEALTH 3", "CLEARFAULT 3", "HEALTH 3"])
        self.feed(self.health(3, fault="0"), "HEALTH_END")
        self.window.send_raw()
        self.assertEqual(self.port.commands[-1], "health 03")

    def test_expired_fault_does_not_prompt_for_confirmation(self):
        with patch("diagnostics_ui.monotonic", return_value=100) as clock:
            self.poll()
            clock.return_value = 116
            with patch.object(QMessageBox, "question") as ask:
                self.panel.reset_fault_button.click()
            ask.assert_not_called()
        self.assertEqual(self.port.commands, ["HEALTH"])

    def test_disconnect_cannot_turn_a_pending_readback_into_success(self):
        self.poll()
        self.confirm()
        self.feed(self.health(3), "HEALTH_END")
        self.window.disconnect(manual=True)
        self.window.handle_line(self.health(3, fault="0"))
        self.window.handle_line("HEALTH_END")
        self.assertIn("результат невідомий", self.panel.fault_reset_status.text())
        self.assertFalse(self.panel.reset_fault_button.isEnabled())
        self.assertEqual(self.port.commands, ["HEALTH", "HEALTH 3", "CLEARFAULT 3", "HEALTH 3"])