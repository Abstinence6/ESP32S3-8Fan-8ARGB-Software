"""Offscreen startup recovery with fake COM enumeration and transports."""
import importlib
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtCore import QSettings, QTimer
    from PySide6.QtWidgets import QApplication
    import pyqtgraph  # noqa: F401
    import serial
except ImportError:
    QApplication = None


def port(name, serial_number="ESP-S3-007"):
    return SimpleNamespace(device=name, description="USB", vid=0x303a, pid=0x1001,
                           serial_number=serial_number)


@unittest.skipUnless(QApplication is not None, "GUI dependencies not yet installed")
class UsbConnectionRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
            cls.main = importlib.import_module("main")
            cls.recovery = importlib.import_module("port_recovery")

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = QSettings(str(Path(directory.name) / "settings.ini"), QSettings.Format.IniFormat)
        self.saved = self.recovery.PortIdentity.from_port(port("COM7"))
        self.settings.setValue(self.recovery.LAST_CONNECTION_KEY,
                               self.recovery.encode_last_connection(identity=self.saved))
        self.ports = []
        ports = patch.object(self.main.list_ports, "comports", side_effect=lambda: self.ports)
        self.enumerate_ports = ports.start()
        self.addCleanup(ports.stop)
        with patch.object(self.main, "QSettings", return_value=self.settings):
            self.window = self.main.FanArgbWindow()
        self.addCleanup(self.window.close)
        for timer in self.window.findChildren(QTimer):
            timer.stop()
        self.transport = Mock(port="COM9", is_lan=False)
        self.transport.write.side_effect = len

    def saved_usb(self):
        return self.recovery.decode_last_connection(self.settings.value(self.recovery.LAST_CONNECTION_KEY))

    def test_startup_retries_failed_enumeration_and_waits_for_response_to_save_new_com(self):
        self.enumerate_ports.side_effect = OSError("enumerator is not ready")
        with patch.object(self.main, "SerialProxyClient", return_value=self.transport) as agent:
            self.window.restore_last_connection()
            agent.assert_not_called()
            self.assertIsNone(self.window.port)
            self.enumerate_ports.side_effect = lambda: self.ports
            self.ports = [port("COM7", "OTHER"), port("COM9")]
            self.window._try_reconnect()
        agent.assert_called_once_with("COM9")
        self.assertIs(self.window.port, self.transport)
        self.assertEqual(self.saved_usb(), ("usb", self.saved))
        self.assertEqual(self.window.recovery.identity, self.saved)
        self.window.read_device_state()
        self.window.handle_line("PONG 123")
        self.assertEqual(self.saved_usb(), ("usb", self.recovery.PortIdentity.from_port(port("COM9"))))

    def test_recycled_com_after_agent_refusal_is_never_opened(self):
        self.ports = [port("COM9")]

        def refused(_name):
            self.ports = [port("COM9", "OTHER")]
            raise ConnectionRefusedError

        with patch.object(self.main, "SerialProxyClient", side_effect=refused), \
                patch.object(self.main.serial, "Serial", return_value=self.transport) as physical:
            self.window.restore_last_connection()
        physical.assert_not_called()
        self.assertIsNone(self.window.port)
        self.assertTrue(self.window._reconnect_armed)
        self.assertEqual(self.saved_usb(), ("usb", self.saved))

    def test_new_com_opens_directly_only_after_explicit_agent_nonownership(self):
        self.ports = [port("COM7", "OTHER"), port("COM9")]
        with patch.object(self.main, "SerialProxyClient", side_effect=self.main.SerialPortUnownedError), \
                patch.object(self.main.serial, "Serial", return_value=self.transport) as physical:
            self.window.restore_last_connection()
        physical.assert_called_once_with("COM9", self.main.SERIAL_BAUD, timeout=0, write_timeout=0.3)
        self.assertIs(self.window.port, self.transport)

    def test_silent_open_channel_closes_before_retrying_changed_com(self):
        self.ports = [port("COM9")]
        replacement = Mock(port="COM10", is_lan=False)
        with patch.object(self.main, "SerialProxyClient", side_effect=[self.transport, replacement]) as agent:
            self.window.restore_last_connection()
            self.window.read_device_state()
            self.window.heartbeat.pending_since -= self.window.heartbeat.timeout_seconds + 1
            self.window.refresh_aux_status()
            self.assertIsNone(self.window.port)
            self.transport.close.assert_called_once_with()
            self.ports = [port("COM10")]
            self.window._try_reconnect()
        self.assertIs(self.window.port, replacement)
        self.assertEqual([attempt.args[0] for attempt in agent.call_args_list], ["COM9", "COM10"])
        self.assertIsNone(self.window.network_diagnostics.last_reply_at)
        self.assertEqual(self.saved_usb(), ("usb", self.saved))

    def test_quiet_restore_never_guesses_when_no_identity_was_verified(self):
        self.ports = [port("COM7", "OTHER")]
        with patch.object(self.main, "SerialProxyClient", return_value=self.transport) as agent:
            self.assertFalse(self.window.connect_to_port("COM7", quiet=True))
        agent.assert_not_called()

    def test_usb_flash_blocks_startup_and_manual_open_until_released(self):
        panel = self.window.dashboard.maintenance_panel
        self.ports = [port("COM9")]
        with patch.object(type(panel), "usb_flash_active", True), \
                patch.object(self.main, "SerialProxyClient") as agent, \
                patch.object(self.main.serial, "Serial") as physical:
            self.window.restore_last_connection()
            self.window._try_reconnect()
            self.assertFalse(self.window.connect_to_port("COM9"))
        agent.assert_not_called()
        physical.assert_not_called()
        with patch.object(self.main, "SerialProxyClient", return_value=self.transport):
            self.window._try_reconnect()
        self.assertIs(self.window.port, self.transport)

    def test_diagnostics_separate_open_transport_from_a_valid_protocol_response(self):
        self.ports = [port("COM9")]
        with patch.object(self.main, "SerialProxyClient", return_value=self.transport):
            self.window.restore_last_connection()
        model = self.window.network_diagnostics
        panel = self.window.dashboard.diagnostics.network
        panel.refresh()
        self.assertIn("відкрито", panel.transport.text())
        self.assertIn("Очікуємо відповідь", panel.protocol.text())
        self.window.handle_line("PONG bad")
        self.assertIsNone(model.last_reply_at)
        self.window.handle_line("CH 1 FAN=45% RPM=1200 TEMP=350 MODE=auto SENSOR=ok TYPE=3 FAULT=1")
        panel.refresh()
        self.assertIn("ESP32 відповідає", panel.protocol.text())
        self.assertIn("остання відповідь", panel.protocol.text())
        self.assertIn("Свіжа", panel.telemetry.text())
        self.assertIn(1, self.window.fan_status)
        self.window.dashboard._last_fan_update[1] -= self.main.FAN_TELEMETRY_TTL + 1
        self.window.dashboard._telemetry_timer.timeout.emit()
        self.assertNotIn(1, self.window.fan_status)
        self.window.disconnect()
        self.assertEqual(self.window.fan_status, {})
        panel.refresh()
        self.assertIn("Застаріла", panel.telemetry.text())

    def test_agent_busy_reports_a_confirmed_lease_then_recovers(self):
        self.ports = [port("COM9")]
        panel = self.window.dashboard.diagnostics.network
        with patch.object(self.main, "SerialProxyClient", side_effect=self.main.SerialPortLeasedError("BUSY")), \
                patch.object(self.main.serial, "Serial") as physical:
            self.window.restore_last_connection()
            panel.refresh()
            self.assertIn("зайнято оновленням", panel.transport.text())
        physical.assert_not_called()
        with patch.object(self.main, "SerialProxyClient", return_value=self.transport):
            self.window._try_reconnect()
        panel.refresh()
        self.assertIn("відкрито", panel.transport.text())
        self.assertIn("Очікуємо відповідь", panel.protocol.text())

    def test_agent_connect_timeout_never_opens_direct_com(self):
        self.ports = [port("COM9")]
        with patch.object(self.main, "SerialProxyClient", side_effect=TimeoutError), \
                patch.object(self.main.serial, "Serial") as physical:
            self.window.restore_last_connection()
        physical.assert_not_called()
        self.assertIsNone(self.window.port)
        self.assertTrue(self.window._reconnect_armed)


if __name__ == "__main__":
    unittest.main()
