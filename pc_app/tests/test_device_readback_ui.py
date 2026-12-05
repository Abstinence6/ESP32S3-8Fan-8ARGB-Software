"""Qt integration with intercepted USB/LAN commands, without physical devices."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pc_app.tests.test_device_readback import record

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    import pyqtgraph  # noqa: F401
    import serial  # noqa: F401
except ImportError:
    QApplication = None


class Wire:
    def __init__(self, *, lan=False):
        self.is_lan = lan
        self.received = b''
        self.commands = []

    @property
    def in_waiting(self):
        return len(self.received)

    def write(self, payload):
        self.commands.append(payload.decode('ascii').rstrip('\n'))
        return len(payload)

    def read(self, size):
        data, self.received = self.received[:size], self.received[size:]
        return data

    def close(self):
        pass


@unittest.skipUnless(QApplication is not None, 'GUI dependencies not installed')
class ReadbackUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

    def setUp(self):
        from main import FanArgbWindow, SerialTransmitter

        config = TemporaryDirectory()
        self.addCleanup(config.cleanup)
        settings = QSettings(str(Path(config.name) / 'readback.ini'), QSettings.Format.IniFormat)
        with patch('main.QSettings', return_value=settings):
            self.window = FanArgbWindow()
        self.addCleanup(self.window.close)
        for name in ('temperature_timer', 'serial_timer', 'sacn_timer', 'aux_status_timer',
                     'temperature_result_timer'):
            getattr(self.window, name).stop()
        self.window.dashboard.diagnostics.poll_timer.stop()
        self.port = Wire(lan=True)
        self.window.port = self.port
        self.window.tx = SerialTransmitter(self.port)
        self.window.dashboard.set_connected(True, 'TEST LAN')

    def feed(self, *lines):
        self.port.received += ('\r\n'.join(lines) + '\r\n').encode('ascii')
        self.window.poll_serial()

    def version(self, capability=''):
        self.feed('FW VERSION=13 SERIAL=8 FANMASK=255 ARGBMASK=255 CHMASK=255 ' + capability)

    def test_legacy_poll_and_health_remain_available_without_capability(self):
        for capability in ('', 'READBACK=2'):
            with self.subTest(capability=capability):
                self.version(capability)
                self.window.refresh_aux_status()
                self.feed(*(record(n) for n in range(1, 9)), 'READBACK_END')
                self.assertIsNone(self.window.dashboard.diagnostics.readback.model.snapshot)
        self.window.dashboard.diagnostics.refresh()
        self.window.raw_input.setText('READBACK 1')
        self.window.send_raw()
        self.assertIn('STATUS', self.port.commands)
        self.assertIn('HEALTH', self.port.commands)
        self.assertFalse(any(c.startswith('READBACK') for c in self.port.commands))

    def test_terminated_snapshot_renders_device_values_without_attributing_the_command(self):
        self.version('READBACK=1')
        self.window.refresh_aux_status()
        self.assertIn('READBACK', self.port.commands)
        panel = self.window.dashboard.diagnostics.readback
        self.feed(*(record(n) for n in range(1, 7)))
        self.assertEqual(panel.table.item(0, 2).text(), '—')
        self.feed(record(7, mode='rpm', dutyRequest=None, pwm=0, rpmRequest=1200, rpm=0, reason=None),
                  record(8, available=False, mode=None, dutyRequest=None, pwm=None, reason='unavailable'))
        self.port.received = b'READBACK_E'
        self.window.poll_serial()
        self.assertEqual(panel.table.item(0, 2).text(), '—')
        self.port.received = b'ND\r\n'
        self.window.poll_serial()
        self.assertEqual(panel.table.item(0, 2).text(), '30% / 100%')
        self.assertEqual(panel.table.item(0, 3).text(), '— / —')
        self.assertEqual(panel.table.item(0, 4).text(), 'overheat')
        self.assertEqual(panel.table.item(6, 2).text(), '— / 0%')
        self.assertEqual(panel.table.item(6, 3).text(), '1200 / 0')
        self.assertEqual(panel.table.item(7, 4).text(), 'unavailable')
        self.assertNotIn('usb', panel.table.item(0, 4).text())
        self.assertTrue(self.window.dashboard.diagnostics.findChild(type(panel)) is panel)
        dialog = self.window.dashboard.diagnostics_dialog
        dialog.show()
        self.addCleanup(dialog.close)
        self.app.processEvents()
        table = panel.table
        self.assertTrue(table.isVisible())
        self.assertTrue(table.viewport().rect().contains(table.visualItemRect(table.item(7, 4))))
        for column in (2, 3):
            header = table.horizontalHeader()
            self.assertGreaterEqual(header.sectionSize(column), header.sectionSizeHint(column))

    def test_pending_raw_poll_times_out_and_never_polls_during_maintenance_or_disconnect(self):
        self.port.is_lan = False
        panel = self.window.dashboard.diagnostics
        with patch('device_readback_ui.monotonic', return_value=100) as clock:
            self.version('READBACK=1')
            self.window.raw_input.setText('readback 3')
            self.window.send_raw()
            self.window.refresh_aux_status()
            self.assertEqual([c for c in self.port.commands if c.startswith('READBACK')], ['READBACK 3'])
            self.feed(record(3))
            clock.return_value = 104
            self.window.dashboard._telemetry_timer.timeout.emit()
            self.window.refresh_aux_status()
            self.assertEqual(panel.readback.model.status, 'timeout')
            self.assertEqual(self.port.commands.count('READBACK'), 0)
            self.feed('READBACK_END')
            self.assertIsNone(panel.readback.model.snapshot)
            with patch.object(self.window.dashboard.maintenance_panel, 'busy', return_value=True):
                for _ in range(3):
                    self.window.refresh_aux_status()
                self.assertEqual(self.port.commands.count('READBACK'), 0)
            self.window.refresh_aux_status()
            self.assertEqual(self.port.commands.count('READBACK'), 1)
            self.window.disconnect(manual=True)
            self.window.refresh_aux_status()
            self.window.handle_line('READBACK_END')
            self.assertIsNone(panel.readback.model.snapshot)
            self.assertEqual(panel.readback.model.status, 'disconnected')

    def test_boot_banner_invalidates_and_requires_reprobe(self):
        self.version('READBACK=1')
        self.window.refresh_aux_status()
        self.feed(*(record(n) for n in range(1, 9)), 'READBACK_END')
        panel = self.window.dashboard.diagnostics.readback
        self.assertEqual(panel.table.item(0, 2).text(), '30% / 100%')
        self.feed('8Fan/8ARGB ready | protocol v8 | type HELP')
        self.assertEqual(panel.table.item(0, 2).text(), '—')
        self.port.commands.clear()
        self.window.refresh_aux_status()
        self.assertIn('VERSION?', self.port.commands)
        self.assertNotIn('READBACK', self.port.commands)
        self.version('READBACK=1')
        self.window.refresh_aux_status()
        self.assertIn('READBACK', self.port.commands)
