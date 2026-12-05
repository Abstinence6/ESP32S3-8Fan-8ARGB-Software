"""Windows/offscreen Qt smoke test: build the real dashboard without hardware.

Runs separately *after* installing the GUI requirements. The regular
stdlib-only unit suite intentionally skips this on build workers without Qt.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication, QPushButton, QLabel
    import pyqtgraph  # noqa: F401
    import serial  # noqa: F401
except ImportError:
    QApplication = None


@unittest.skipUnless(QApplication is not None, "GUI dependencies not yet installed")
class DashboardSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        from PySide6.QtGui import QFont, QFontDatabase
        # CI Windows offscreen occasionally runs without its system font cache:
        # register a real installed UI font so preview labels render as glyphs.
        font_dir = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        for filename in ("segoeui.ttf", "arial.ttf", "tahoma.ttf"):
            path = font_dir / filename
            if path.is_file():
                family_id = QFontDatabase.addApplicationFont(str(path))
                if family_id >= 0:
                    fonts = QFontDatabase.applicationFontFamilies(family_id)
                    if fonts:
                        cls.app.setFont(QFont(fonts[0], 10))
                        break
        else:
            font = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)
            font.setPointSize(10)
            cls.app.setFont(font)

    def setUp(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from PySide6.QtCore import QSettings

        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from main import FanArgbWindow
        # Retain coverage of dormant optional peripheral editors as well as
        # the production configuration in its own test below.
        if self._testMethodName not in ("test_optional_peripherals_unavailable_without_firmware_capability", "test_render_preview"):
            for name in ("PC_POWER", "LOCAL_ESP_SENSORS"):
                patcher = patch("feature_flags." + name, True)
                patcher.start()
                self.addCleanup(patcher.stop)
        config = TemporaryDirectory()
        self.addCleanup(config.cleanup)
        settings = QSettings(str(Path(config.name) / "settings.ini"), QSettings.Format.IniFormat)
        with patch("main.QSettings", return_value=settings):
            self.window = FanArgbWindow()
        self._stop_window_timers(self.window)

    @staticmethod
    def _stop_window_timers(window):
        window.temperature_timer.stop()
        window.serial_timer.stop()
        window.sacn_timer.stop()
        window.aux_status_timer.stop()
        window.temperature_result_timer.stop()


    def tearDown(self):
        self.window.close()

    def test_main_shows_window_except_explicit_tray_start_with_visible_icon(self):
        from unittest.mock import Mock, patch
        from PySide6.QtCore import QStandardPaths
        import main

        for args, tray_visible, visible in (
            ([], True, True), (["--start-in-tray"], True, False),
            (["--start-in-tray"], False, True), (["--start-in-tray"], None, True),
        ):
            with self.subTest(args=args, tray_visible=tray_visible):
                self.window.hide()
                tray = None if tray_visible is None else Mock(isVisible=lambda: tray_visible)
                with patch.object(QStandardPaths, "writableLocation",
                                  return_value=str(Path(self.window.settings.fileName()).parent)), \
                        patch.object(self.window, "tray_icon", tray), \
                        patch.object(sys, "argv", ["FanARGBControl", *args]), \
                        patch.object(main, "FanArgbWindow", return_value=self.window), \
                        patch.object(main, "QApplication", return_value=self.app), \
                        patch.object(self.app, "exec", return_value=0), \
                        patch.object(main.QTimer, "singleShot"):
                    with self.assertRaises(SystemExit):
                        main.main()
                    self.assertEqual(self.window.isVisible(), visible)

    def test_e131_busy_port_preserves_enabled_preference_and_recovers(self):
        import socket
        import time
        from unittest.mock import Mock
        from e131_ownership import HANDSHAKE_SECONDS, RETRY_SECONDS
        from serial_tx import SerialTransmitter
        window = self.window
        window.port = Mock(is_lan=False)
        window.port.write.side_effect = lambda packet: len(packet)
        window.tx = SerialTransmitter(window.port)
        window.set_led_counts([1] * 8)
        blocker = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        blocker.bind(("127.0.0.1", 0))
        window.sacn.port = blocker.getsockname()[1]
        # Reserve a non-listening TCP port for the full test: another process
        # must not turn the no-agent scenario into an unrelated handshake.
        unused = socket.socket()
        unused.bind(("127.0.0.1", 0))
        self.addCleanup(unused.close)
        window.sacn.lease_port = unused.getsockname()[1]
        self.addCleanup(lambda: window.disconnect(manual=True))
        # A Windows connect refusal can use the whole handshake timeout. A
        # retry may start just as UDP becomes available, so allow two complete
        # handshake/retry cycles plus scheduling margin, not a two-second race.
        transition_timeout = 2 * (HANDSHAKE_SECONDS + RETRY_SECONDS) + 1
        try:
            window.bridge_checkbox.setChecked(True)
            # Windows reports nonblocking connect refusal asynchronously.
            deadline = time.monotonic() + transition_timeout
            while not window.sacn.error and time.monotonic() < deadline:
                window.poll_sacn()
                time.sleep(.005)
            self.assertTrue(window.bridge_checkbox.isChecked())
            self.assertTrue(window.settings.value("sacnEnabled", type=bool))
            self.assertIsNone(window.sacn.sock)
            self.assertIn("повторюємо", window.bridge_status.text())
        finally:
            blocker.close()
        deadline = time.monotonic() + transition_timeout
        while window.sacn.sock is None and time.monotonic() < deadline:
            window.poll_sacn()
            time.sleep(.01)
        self.assertIsNotNone(window.sacn.sock)
        window.bridge_checkbox.setChecked(False)
        self.assertFalse(window.settings.value("sacnEnabled", type=bool))
        self.assertIsNone(window.sacn.sock)

    def test_e131_foreground_lease_requires_controller_and_releases_on_disconnect(self):
        import socket
        import time
        from unittest.mock import Mock
        from e131_ownership import AgentE131Listener
        window = self.window
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("127.0.0.1", 0))
            udp_port = sock.getsockname()[1]
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            lease_port = sock.getsockname()[1]
        agent = AgentE131Listener(port=udp_port, lease_port=lease_port)
        self.addCleanup(agent.close)
        window.sacn.port = udp_port
        window.sacn.lease_port = lease_port
        agent.maintain(True)
        self.assertIsNotNone(agent.sock)

        def poll():
            agent.maintain(True)
            window.poll_sacn()

        def until(predicate):
            deadline = time.monotonic() + 3
            while not predicate() and time.monotonic() < deadline:
                poll()
                time.sleep(.005)
            self.assertTrue(predicate(), "E1.31 handoff did not complete")

        def attach(*, lan):
            port = Mock(is_lan=lan)
            port.write.side_effect = lambda packet: len(packet)
            window.port = port
            window._attach_port("LAN 192.168.1.15" if lan else "TEST", lan=lan)

        # Opening an enabled GUI without a controller cannot steal background RGB.
        window.bridge_checkbox.setChecked(True)
        for _ in range(20):
            poll()
            time.sleep(.002)
        self.assertIsNone(window.sacn.sock)
        self.assertFalse(window.sacn.leased)
        self.assertIsNotNone(agent.sock)
        self.assertTrue(window.settings.value("sacnEnabled", type=bool))

        attach(lan=True)
        poll()
        self.assertIsNone(window.sacn.sock)  # Fresh LED geometry is still missing.
        window.handle_line("LEDCOUNTS 1 0 1 1 1 1 1 1")
        until(lambda: window.sacn.leased and window.sacn.sock is not None)
        self.assertIsNone(agent.sock)

        for manual in (False, True):
            with self.subTest(manual=manual):
                window.disconnect(manual=manual)
                self.assertIsNone(window.sacn.sock)  # Release immediately, before next GUI poll.
                until(lambda: agent.sock is not None)
                self.assertFalse(window.sacn.leased)
                self.assertTrue(window.bridge_checkbox.isChecked())
                self.assertTrue(window.settings.value("sacnEnabled", type=bool))
                attach(lan=False)
                poll()
                self.assertIsNone(window.sacn.sock)
                window.handle_line("LEDCOUNTS 1 0 1 1 1 1 1 1")
                until(lambda: window.sacn.leased and window.sacn.sock is not None)
                self.assertIsNone(agent.sock)
        window.disconnect(manual=True)

    def test_ledcounts_zero_clears_queued_geometry_without_disconnect(self):
        from unittest.mock import Mock
        from serial_tx import SerialTransmitter
        from sacn_bridge import encode_rgb_frame
        window = self.window
        port = Mock(is_lan=False)
        window.port = port
        window.tx = SerialTransmitter(port)
        try:
            window.handle_line("LEDCOUNTS 1 1 1 1 1 1 1 1")
            window.tx.queue_rgb(2, encode_rgb_frame(2, b"\x01\x02\x03"))
            window.handle_line("LEDCOUNTS 1 0 1 1 1 1 1 1")
            self.assertEqual(window.led_counts, [1, 0, 1, 1, 1, 1, 1, 1])
            self.assertFalse(window.tx.pending_rgb)
            window.handle_line("LEDCOUNTS 1 broken 1 1 1 1 1 1")
            self.assertIs(window.port, port)
            self.assertEqual(window.led_counts[1], 0)
        finally:
            window.port = None
            window.tx = None

    def test_network_panel_distinguishes_tcp_loss_and_last_observed_radio(self):
        window = self.window
        model = window.network_diagnostics
        panel = window.dashboard.diagnostics.network
        model.attach("LAN / TCP")
        window.handle_line("WIFI_CONFIG ENABLED=1 CONNECTED=1 SSID_HEX=54657374 PASSWORD_SET=1 "
                           "IP=192.168.1.15 STATE=CONNECTED RSSI=-63 CHANNEL=6 REASON=200 "
                           "DROPS=2 ATTEMPTS=3 UPTIME_MS=120000 RESET=1 DEVICE_ID=aabbccddeeff")
        panel.refresh()
        self.assertIn("-63 dBm", panel.wifi.text())
        self.assertIn("канал 6", panel.wifi.text())
        self.assertIn("втрат Wi-Fi 2", panel.controller.text())

        window.disconnect(error=OSError("reset"))
        panel.refresh()
        self.assertIn("закрито", panel.transport.text())
        self.assertIn("Застарілі дані · останній стан: Підключено", panel.wifi.text())
        self.assertIn("останні дані", panel.wifi.text())
        self.assertNotIn("dBm", panel.wifi.text())
        self.assertNotIn("канал", panel.wifi.text())
        self.assertEqual("Розширені дані застаріли", panel.controller.text())

    def test_network_diagnostics_can_be_opened_after_disconnect(self):
        window = self.window
        shell = window.dashboard
        window.show()
        shell.show_page("argb")
        window.disconnect()
        self.assertFalse(shell.workspace_health_action.isHidden())
        shell.network_diagnostics_button.click()
        self.app.processEvents()
        self.assertTrue(shell.diagnostics_dialog.isVisible())
        self.assertIn("зв’язок", shell.diagnostics_dialog.windowTitle())
        self.assertIs(shell.diagnostics_scroll.widget(), shell.diagnostics)
        shell.diagnostics_dialog.reject()

    def test_discovered_lan_uses_verified_identity_before_attaching(self):
        from unittest.mock import patch
        from concurrent.futures import Future
        from lan_discovery import LanCandidate
        from lan_control import open_verified_lan
        candidate = LanCandidate("aabbccddeeff", "192.168.1.15", "FANARGB-OTA-V1:N16R8-LC25-LOCKED")
        with patch.object(self.window._lan_executor, "submit", return_value=Future()) as submit:
            self.assertTrue(self.window.connect_to_lan(candidate.ip, candidate=candidate))
            call = submit.call_args
            self.assertIs(call.args[0], open_verified_lan)
            self.assertEqual(call.args[1], candidate.ip)
            self.assertEqual(call.args[3:5], (candidate.device_id, candidate.target))
            self.assertFalse(call.kwargs["rediscover"])
            self.assertIsNone(self.window.port)
            self.window.disconnect(manual=True)

    def test_discovery_dialog_runs_off_gui_and_cancels_without_waiting(self):
        from unittest.mock import patch
        import threading
        import time
        from lan_control_ui import LanDialog
        started = threading.Event()
        finished = threading.Event()
        def discover(cancelled):
            self.assertIsNot(threading.current_thread(), threading.main_thread())
            started.set()
            cancelled.wait(2)
            finished.set()
            return []
        dialog = LanDialog(self.window, self.window)
        self.addCleanup(dialog.close)
        with patch("lan_control_ui.discover_controllers", side_effect=discover):
            before = time.monotonic()
            dialog.start_discovery()
            self.assertLess(time.monotonic() - before, .3)
            self.assertTrue(started.wait(1))
            dialog.reject()
            self.assertTrue(finished.wait(1))
            self.assertTrue(dialog._discovery_cancel.is_set())
            self.assertFalse(dialog._discovery_timer.isActive())

    def test_stable_lan_identity_restores_without_falling_back_to_unverified_ip(self):
        from unittest.mock import patch
        from port_recovery import LAST_CONNECTION_KEY, LanIdentity, encode_last_connection
        identity = LanIdentity("192.168.1.23", "aabbccddeeff", "FANARGB-OTA-V1:N16R8-LC25-LOCKED")
        self.window.settings.setValue(LAST_CONNECTION_KEY, encode_last_connection(identity=identity))
        with patch.object(self.window, "connect_to_lan", return_value=False) as connect:
            self.window.restore_last_connection()
            connect.assert_called_once_with(identity.ip, quiet=True)
            self.assertEqual(self.window._lan_identity, identity.device_id)
            self.assertEqual(self.window._lan_hardware_target, identity.target)

    def test_resonance_editor_removed_from_fan_channels(self):
        from PySide6.QtWidgets import QGroupBox
        shell = self.window.dashboard
        panel = shell.device_settings
        shell.show_page("fans")
        shell.fan_control_tabs.setCurrentIndex(2)
        self.assertFalse(hasattr(panel, "resonance_panel"))
        self.assertFalse(any("резонанс" in w.title().lower()
                             for w in panel.channel_page.findChildren(QGroupBox)))
        self.assertTrue(hasattr(panel, "web_control"))

    def test_pc_standby_panel_config_and_verified_readback(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        panel=self.window.dashboard.device_settings.pc_standby
        with patch.object(self.window,"send",return_value=True) as send:
            panel.set_connected(True);panel.set_supported(True,False)
            send.assert_called_with("PCSTBY?")
            panel.handle_line("PCSTBY MODE=0 TIMEOUT=30 COOLDOWN=60 TARGETS=3 READY=1 PLED=disabled PORT=active OFF=0 ARGB=0 FAN=0 PWM_MASK=255")
            self.assertFalse(panel.mode.model().item(1).isEnabled())
            panel.mode.setCurrentIndex(2);panel.save()
            send.assert_called_with("PCSTBY SET 2 30 60 3")
            panel.handle_line("OK PCSTBY");send.assert_called_with("PCSTBY?")
            panel.handle_line("PCSTBY MODE=2 TIMEOUT=30 COOLDOWN=60 TARGETS=3 READY=1 PLED=disabled PORT=active OFF=0 ARGB=0 FAN=0 PWM_MASK=255")
            self.assertEqual(panel.confirmed,(2,30,60,3))
            self.assertIn("Збережено і перевірено",panel.status.text())
            panel.set_connected(False)

    def test_web_panel_keyless_usb_enable_and_verified_status(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        panel=self.window.dashboard.device_settings.web_control
        with patch.object(self.window,"send",return_value=True) as send:
            self.window.port=SimpleNamespace(is_lan=False)
            try:
                panel.set_connected(True);panel.set_supported(True)
                send.assert_called_with("WEB?")
                panel.handle_line("WEB READY=1 ENABLED=0 IP=192.168.1.80 PORT=8080")
                self.assertFalse(hasattr(panel,"key"))
                self.assertFalse(panel.open.isEnabled())
                panel.save();send.assert_called_with("WEB ON")
                panel.handle_line("OK WEB");send.assert_called_with("WEB?")
                panel.handle_line("WEB READY=1 ENABLED=1 IP=192.168.1.80 PORT=8080")
                self.assertTrue(panel.open.isEnabled())
                self.assertIn("192.168.1.80:8080",panel.address.text())
                self.window.port=SimpleNamespace(is_lan=True);panel._buttons()
                self.assertFalse(panel.enable.isEnabled())
                self.assertFalse(panel.disable.isEnabled())
                panel.set_connected(False)
                self.assertFalse(panel.open.isEnabled())
            finally:self.window.port=None

    def test_fanargb_icon_and_windows_ico(self):
        from tempfile import TemporaryDirectory
        import struct
        from PySide6.QtGui import QIcon
        from app_icon import application_icon, build_ico, ICON_SIZES
        self.assertFalse(self.window.windowIcon().isNull())
        icon = application_icon()
        self.assertEqual(self.window.windowIcon().pixmap(32, 32).toImage(),
                         icon.pixmap(32, 32).toImage())
        if self.window.tray_icon is not None:
            self.assertEqual(self.window.tray_icon.icon().pixmap(32, 32).toImage(),
                             icon.pixmap(32, 32).toImage())
        with TemporaryDirectory() as directory:
            path = Path(directory) / "fanargb.ico"
            build_ico(path)
            data = path.read_bytes()
            self.assertEqual(struct.unpack_from("<HHH", data), (0, 1, len(ICON_SIZES)))
            for index, size in enumerate(ICON_SIZES):
                width, height, _, _, planes, bpp, length, offset = struct.unpack_from(
                    "<BBBBHHII", data, 6 + 16 * index)
                self.assertEqual((width or 256, height or 256, planes, bpp),
                                 (size, size, 1, 32))
                self.assertEqual(data[offset:offset + 8], b"\x89PNG\r\n\x1a\n")
                self.assertLessEqual(offset + length, len(data))
            self.assertFalse(QIcon(str(path)).isNull())

    def test_pc_power_tab_is_not_accessible_but_gpio_remains(self):
        shell = self.window.dashboard
        self.assertNotIn("pc", shell.nav)
        self.assertNotIn("pc", shell.page_index)
        palette = shell.create_command_palette()
        palette.search.setText("Живлення ПК")
        self.assertEqual(palette.results.count(), 0)
        palette.close()
        shell.show_page("pc")
        self.assertIs(shell.device_settings.tabs.currentWidget(),
                      shell.device_settings.gpio_dialog)
        self.window.show()
        self.app.processEvents()
        self.assertTrue(shell.device_settings.gpio_dialog.pc_pin_card.isVisible())
        self.assertFalse(any(button.isVisible() for button in shell.pc_buttons.values()))

    def test_manual_windows_update_can_repeat_after_startup(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from startup_update_ui import StartupUpdater

        updater = self.window.startup_updater = StartupUpdater(self.window)
        updater.checked = True
        button = self.window.dashboard.settings_panel.check_updates
        self.assertEqual(button.text(), "Перевірити оновлення")
        with patch.object(updater, "_start") as start, \
             patch("startup_update_ui.APP_VERSION", "v1.0.20"), \
             patch("startup_update_ui.QMessageBox.information") as info:
            button.click()
            start.assert_called_once()
            operation, callback = start.call_args.args
            release = SimpleNamespace(tag="v1.0.20")
            with patch("startup_update_ui.latest_release", return_value=release) as latest:
                self.assertIs(operation(), release)
                latest.assert_called_once_with(component="windows")
            callback(release, "")
            self.assertIn("Нових оновлень немає", info.call_args.args[2])
            button.click()
            self.assertEqual(start.call_count, 2)

    def test_unknown_windows_build_offers_stable_release_with_explicit_confirmation(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from startup_update_ui import StartupUpdater
        from PySide6.QtWidgets import QMessageBox
        updater = StartupUpdater(self.window)
        with patch("startup_update_ui.APP_VERSION", "development"), \
             patch("startup_update_ui.updater.supported", return_value=True), \
             patch.object(updater, "_maintenance_busy", return_value=False), \
             patch.object(self.window, "_restore_from_tray"), \
             patch("startup_update_ui.QMessageBox.question", return_value=QMessageBox.StandardButton.Cancel) as question, \
             patch.object(updater, "_start") as start:
            updater._checked(SimpleNamespace(tag="v1.0.20"), "", manual=True)
            self.assertIn("v1.0.20", question.call_args.args[2])
            self.assertIn("невідомий", question.call_args.args[2])
            self.assertEqual(question.call_args.args[-1], QMessageBox.StandardButton.Cancel)
            start.assert_not_called()

    def test_sidebar_app_and_firmware_versions_are_not_confused(self):
        from unittest.mock import patch
        from github_updates import APP_VERSION
        shell = self.window.dashboard
        self.assertIn(APP_VERSION, shell.app_version_label.text())
        shell.set_connected(True, "COM7")
        self.assertIn("очікуємо", shell.firmware_version_label.text())
        with patch.object(self.window, "send", return_value=True):
            self.window.handle_line("FW VERSION=13 SERIAL=8 DC_READY=1 RELEASE=v1.0.21 BUILD=" + "a"*40)
            self.assertIn("v1.0.21", shell.firmware_version_label.text())
            self.assertIn("aaaaaaaa", shell.firmware_version_label.text())
            self.assertIn("API v13", shell.firmware_version_label.text())
            self.assertIn("Serial API 8", shell.firmware_status.text())
            self.window.handle_line("FW VERSION=13 SERIAL=8 DC_READY=1")
            self.assertIn("реліз невідомий", shell.firmware_version_label.text())
            self.assertNotIn("v1.0.21", shell.firmware_version_label.text())
        shell.set_connected(False)
        self.assertIn("не підключено", shell.firmware_version_label.text())
        self.assertNotIn("v1.0.21", shell.firmware_status.text())

    def test_manual_windows_update_reports_errors_and_prevents_duplicate_workers(self):
        from unittest.mock import patch
        from startup_update_ui import StartupUpdater

        updater = self.window.startup_updater = StartupUpdater(self.window)
        with patch.object(updater, "_start") as start, \
             patch("startup_update_ui.QMessageBox.warning") as warning, \
             patch("startup_update_ui.QMessageBox.information") as info:
            updater.check_manual()
            start.call_args.args[1](None, "offline")
            warning.assert_called_once_with(self.window, "Оновлення", "offline")
            with patch.object(updater, "busy", return_value=True):
                updater.check_manual()
            start.assert_called_once()
            self.assertIn("вже триває", info.call_args.args[2])

    def test_calibration_completion_refreshes_the_addressed_fan_thresholds(self):
        from unittest.mock import patch
        shell = self.window.dashboard
        panel = shell.device_settings
        shell.fan_channel_buttons[4].click()
        with patch.object(self.window, "send", return_value=True) as send:
            self.window.handle_line("CAL_SAVED 3")
            send.assert_any_call("CONFIG 3")
            send.assert_any_call("CAL GET 3")
        self.window.handle_line("CONFIG 4 TYPE=3 PPR=2 CRIT=90 STALL=120 CALIBRATED=1 START=35 RUN=20")
        self.assertIn("Поріг запуску: 35%", panel.fan_info.text())
        self.assertIn("мін. хід: 20%", panel.fan_info.text())
        self.window.handle_line("CONFIG 3 TYPE=3 PPR=2 CRIT=90 STALL=120 CALIBRATED=1 START=55 RUN=40")
        self.assertIn("Поріг запуску: 35%", panel.fan_info.text())
        self.window.handle_line("CONFIG 4 TYPE=3 PPR=2 CRIT=90 STALL=120 CALIBRATED=0 START=30 RUN=20")
        self.assertIn("потрібне калібрування", panel.fan_info.text())

    def test_n16r8_board_capability_disables_second_channel_in_view(self):
        shell = self.window.dashboard
        shell.set_connected(True, "COM7")
        self.window.handle_line("FW VERSION=8 SERIAL=7 N16R8=1 CHMASK=253 DC_READY=1")
        self.assertEqual(shell.available_channel_mask, 253)
        self.assertFalse(shell.is_channel_available(2))
        self.assertTrue(shell.is_channel_available(1))
        self.assertIn("7/8", shell.channel_availability.text())
        self.assertFalse(self.window.fan_box.model().item(1).isEnabled())
        self.assertFalse(shell.zone_box.model().item(1).isEnabled())
        shell.set_connected(False)
        self.assertTrue(self.window.fan_box.model().item(1).isEnabled())

    def test_fan_and_argb_channels_use_eight_buttons_with_shared_state(self):
        shell = self.window.dashboard
        self.assertEqual(len(shell.fan_channel_buttons), 8)
        self.assertEqual(len(shell.argb_channel_buttons), 8)
        self.assertTrue(self.window.fan_box.isHidden())
        self.assertTrue(shell.zone_box.isHidden())
        self.assertTrue(shell.fan_channel_buttons[1].isChecked())
        self.assertTrue(shell.argb_channel_buttons[1].isChecked())

        shell.fan_channel_buttons[4].click()
        self.assertEqual(self.window.current_fan, 4)
        self.assertEqual(shell.zone_box.currentData(), 1)
        self.assertTrue(shell.fan_channel_buttons[4].isChecked())
        self.assertTrue(shell.argb_channel_buttons[1].isChecked())

        shell.argb_channel_buttons[7].click()
        self.assertEqual(self.window.current_fan, 4)
        self.assertEqual(self.window.fan_box.currentData(), 4)
        self.assertTrue(shell.fan_channel_buttons[4].isChecked())
        self.assertTrue(shell.argb_channel_buttons[7].isChecked())

        shell.set_channel_mask(253)
        self.assertFalse(shell.fan_channel_buttons[2].isEnabled())
        self.assertFalse(shell.argb_channel_buttons[2].isEnabled())
        shell.set_connected(False)
        self.assertTrue(shell.fan_channel_buttons[2].isEnabled())
        self.assertTrue(shell.argb_channel_buttons[2].isEnabled())

    def test_controller_settings_are_scoped_to_operational_channel_buttons(self):
        from unittest.mock import patch
        shell = self.window.dashboard
        panel = shell.device_settings
        self.assertEqual([panel.tabs.tabText(i) for i in range(panel.tabs.count())],
                         ["Windows", "Прошивка", "Wi-Fi", "MQTT / HA", "GPIO",
                          "Консоль", "Графіки"])
        self.assertTrue(shell.fan_control_tabs.widget(2).isAncestorOf(panel.fan_ppr))
        self.assertTrue(shell.stack.widget(shell.page_index["argb"])
                        .isAncestorOf(panel.rgb_count))
        self.assertTrue(panel.fan_zone.isHidden())
        self.assertTrue(panel.rgb_zone.isHidden())
        shell.fan_channel_buttons[4].click()
        self.assertEqual(panel.fan_zone.currentData(), 4)
        # FAN and ARGB use the same currently selected channel in this app.
        # Read FAN4 before selecting ARGB7 (which also selects FAN7).
        self.window.handle_line("CONFIG 1 TYPE=3 PPR=2 CRIT=90 STALL=0")
        self.window.handle_line("CONFIG 4 TYPE=3 PPR=4 CRIT=95 STALL=500")
        self.assertEqual((panel.fan_ppr.value(), panel.fan_critical.value(),
                          panel.fan_stall.value()), (4, 95, 500))
        shell.argb_channel_buttons[7].click()
        self.assertEqual(panel.rgb_zone.currentData(), 7)
        self.window.handle_line("STRIPCFG CH=1 LEDS=30 REVERSE=0 BRIGHT=64")
        self.window.handle_line("LEDCOUNTS 30 30 30 30 30 30 30 30")
        self.window.handle_line("STRIPCFG CH=7 LEDS=66 REVERSE=1 BRIGHT=180")
        self.assertEqual(self.window.led_counts[6], 66)
        self.assertEqual(shell.argb_zone_counts[7].text(), "66 LED")
        self.assertEqual(shell.overview_rgb_counts[7].text(), "66 LED")
        # Changing selection mid-write must not redirect verification to a
        # different fan / strip; transaction remains bound to its saved channel.
        shell.fan_channel_buttons[4].click()
        panel.on_fan_config("CONFIG 4 TYPE=3 PPR=4 CRIT=95 STALL=500")
        with patch.object(self.window, "send", return_value=True) as sent:
            panel._verify = "fan"
            panel._expected = {"channel": 4}
            panel._operations.clear()
            shell.fan_channel_buttons[5].click()
            panel._send_next()
            sent.assert_any_call("CONFIG 4")
            panel._verify = None
            panel.ack_timer.stop()
            panel._active = None
            panel._update_buttons()
            shell.fan_channel_buttons[4].click()
        shell.argb_channel_buttons[7].click()
        self.assertEqual(panel.rgb_count.value(), 66)
        self.assertTrue(panel.rgb_reverse.isChecked())
        self.assertEqual(panel.rgb_brightness.value(), 180)
        shell.fan_channel_buttons[4].click()
        panel.on_fan_config("CONFIG 4 TYPE=3 PPR=4 CRIT=95 STALL=500")
        with patch.object(self.window, "send", return_value=True) as send:
            panel.version = 13
            panel.serial_version = 8
            panel.connected = True
            panel._update_buttons()
            panel.fan_ppr.setValue(5)
            panel.save_fan()
            send.assert_any_call("FANCFG 4 5 95 500")

    def test_tray_faults_are_logged_without_windows_balloons(self):
        from unittest.mock import patch
        shell = self.window.dashboard
        self.assertFalse(hasattr(shell.settings_panel, "notify_faults"))
        self.assertNotIn("showMessage(", __import__("inspect").getsource(
            self.window.handle_line
        ))
        self.assertTrue(hasattr(self.window, "fault_gate"))

    def test_one_fan_quick_presets_only_write_selected_channel(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        from protocol import make_curve_command, DEFAULT_CURVE
        shell = self.window.dashboard
        shell.set_connected(True, "COM5")
        shell.set_channel_mask(253)
        shell.open_fan(3)
        self.assertTrue(shell.fan_preset_buttons["Silent"].isEnabled())
        self.window.port = object()
        with patch.object(self.window, "send", return_value=True) as send:
            with patch.object(
                QMessageBox, "question",
                return_value=QMessageBox.StandardButton.No
            ):
                shell.fan_preset_buttons["Default"].click()
            send.assert_not_called()
            with patch.object(
                QMessageBox, "question",
                return_value=QMessageBox.StandardButton.Yes
            ):
                shell.fan_preset_buttons["Default"].click()
            send.assert_any_call(make_curve_command(3, list(DEFAULT_CURVE)))
            send.assert_any_call("AUTO 3")
            send.assert_any_call("CURVE? 3")
            self.assertEqual(send.call_count, 3)
        self.window.port = None
        shell.set_connected(False)
        self.assertFalse(shell.fan_preset_buttons["Silent"].isEnabled())

    def test_local_channel_names_persist_without_changing_numbered_targets(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLineEdit
        from main import FanArgbWindow

        with TemporaryDirectory() as directory:
            path = str(Path(directory) / "channel-names.ini")

            def open_window():
                with patch("main.QSettings", return_value=QSettings(path, QSettings.Format.IniFormat)):
                    window = FanArgbWindow()
                self._stop_window_timers(window)
                return window

            def edit(window, changes, *, save=True):
                def finish(dialog):
                    for field, value in changes.items():
                        dialog.findChild(QLineEdit, field).setText(value)
                    box = dialog.findChild(QDialogButtonBox)
                    button = box.StandardButton.Save if save else box.StandardButton.Cancel
                    box.button(button).click()
                    return dialog.result()

                # Interact with the real dialog without running the USB timers.
                with patch.object(QDialog, "exec", new=finish):
                    window.dashboard._edit_channel_names()

            window = open_window()
            shell = window.dashboard
            self.assertTrue(shell.device_settings.channel_name_fields["FAN", 3].isEnabled())  # offline
            shell.open_fan(3)
            shell.sync_zone(2)
            with patch.object(window, "send") as send:
                edit(window, {"channelNameFAN3": "  Радіатор  ", "channelNameARGB3": "Кільце"})
                edit(window, {"channelNameFAN3": "discard me"}, save=False)
                send.assert_not_called()
            self.assertEqual(shell.fan_cards[3]["title"].accessibleName(), "FAN 03 · Радіатор")
            self.assertEqual(shell.fan_cards[4]["title"].accessibleName(), "FAN 04")
            self.assertIn("FAN 03 · Радіатор", shell.fan_history_panel.title())
            self.assertIn("FAN 03 · Радіатор", shell.fan_channel_buttons[3].accessibleName())
            self.assertIn("ARGB 03 · Кільце", shell.argb_channel_buttons[3].accessibleName())
            self.assertEqual(shell.fan_live_title.accessibleName(), "FAN 03 · Радіатор")
            self.assertIn("ARGB 03 · Кільце", shell.argb_quick_target.accessibleName())
            window.close()

            reopened = open_window()
            shell = reopened.dashboard
            shell.open_fan(3)
            shell.sync_zone(2)
            self.assertEqual(shell.fan_live_title.accessibleName(), "FAN 03 · Радіатор")
            self.assertIn("ARGB 03 · Кільце", shell.argb_quick_target.accessibleName())
            shell.set_connected(True, "COM7")
            with patch.object(reopened, "port", object()):
                with patch.object(reopened, "send", return_value=True) as send:
                    edit(reopened, {"channelNameFAN3": "   "})
                    send.assert_not_called()
                    self.assertEqual(reopened.fan_box.currentData(), 3)
                    self.assertEqual(shell.zone_box.currentData(), 3)
                    self.assertEqual(shell.fan_live_title.accessibleName(), "FAN 03")
                    self.assertIn("ARGB 03 · Кільце", shell.argb_quick_target.accessibleName())
                    reopened.apply_argb_scene("Off", False)
                    send.assert_called_once_with("OFF 3")

            reopened.close()
            last = open_window()
            last.dashboard.open_fan(3)
            last.dashboard.sync_zone(2)
            self.assertEqual(last.dashboard.fan_live_title.accessibleName(), "FAN 03")
            self.assertIn("ARGB 03 · Кільце", last.dashboard.argb_quick_target.accessibleName())
            last.close()

    def test_compact_overview_keeps_all_eight_animated_cards_in_view(self):
        from PySide6.QtCore import QPoint
        shell = self.window.dashboard
        self.window.resize(1080, 760)
        self.window.show()
        shell.set_connected(True, "COM5")
        self.window.handle_line("FW VERSION=8 SERIAL=7 CHMASK=253 DC_READY=0")
        for channel in range(1, 9):
            self.window.handle_line(
                f"CH {channel} FAN=55% RPM=1250 TEMP=440 MODE=auto SENSOR=ok TYPE=3 FAULT=0"
            )
        shell._last_fan_update[4] -= 30
        shell.refresh_telemetry_freshness()
        self.app.processEvents()
        shell.show_page("overview")
        self.app.processEvents()
        scroll = shell.stack.widget(shell.page_index["overview"])
        for channel, frame in shell._fan_frames.items():
            scroll.ensureWidgetVisible(frame)
            top_left = frame.mapTo(scroll.viewport(), QPoint(0, 0))
            self.assertTrue(scroll.viewport().rect().contains(top_left + frame.rect().bottomRight()))
            self.assertTrue(shell.fan_cards[channel]["rotor"].isVisible())
            self.assertTrue(shell.fan_cards[channel]["title"].text().startswith(f"FAN {channel:02d}"))
        # A8 secondary cards may scroll; primary fan cards remain visible.
        self.assertFalse(shell.fan_cards[2]["settings_button"].isEnabled())
        shell.fan_cards[8]["settings_button"].click()
        self.assertEqual(self.window.current_fan, 8)
        self.assertEqual(shell.stack.currentIndex(), shell.page_index["fans"])

    def test_connection_diagnostics_distinguish_port_reply_and_demo(self):
        shell = self.window.dashboard
        shell.set_connected(True, "COM5")
        self.assertIn("очікуємо", shell.connection_text.text())
        self.window.handle_line("PONG 123")
        self.assertIn("відповіла", shell.connection_text.text())
        self.assertNotIn("працює", shell.health_title.text())
        self.window.handle_line("FW VERSION=8 SERIAL=7 CHMASK=1 DC_READY=0")
        self.window.handle_line("CH 1 FAN=100% RPM=0 TEMP=440 MODE=auto SENSOR=stale TYPE=3 FAULT=0")
        self.assertIn("температур", shell.health_title.toolTip())
        self.assertIn("силов", shell.health_title.toolTip().lower())
        shell.set_connected(False)
        shell.set_connected(True, "DEMO", demo=True)
        self.window.handle_line("PONG 123")
        self.assertIn("DEMO", shell.connection_text.text())

    def test_fan_rotor_responds_to_rpm_and_stops_on_expiration(self):
        shell = self.window.dashboard
        shell.set_connected(True, "COM5")
        shell.set_channel_mask(253)
        self.window.handle_line(
            "CH 1 FAN=55% RPM=1250 TEMP=440 MODE=auto SENSOR=ok TYPE=3 FAULT=0"
        )
        rotor = shell.fan_cards[1]["rotor"]
        self.assertEqual(rotor.rpm, 1250)
        rotor.advance(.05)
        self.assertGreater(rotor.angle, 0)
        shell._last_fan_update[1] -= 30
        shell.refresh_telemetry_freshness()
        self.assertEqual(rotor.rpm, 0)
        self.window.handle_line(
            "CH 1 FAN=55% RPM=2000 TEMP=440 MODE=auto SENSOR=ok TYPE=3 FAULT=0 RPM_OK=0"
        )
        self.assertEqual(rotor.rpm, 0)
        shell.set_connected(False)
        self.assertEqual(rotor.rpm, 0)

    def test_overview_a8_live_metrics_and_rgb_structure(self):
        import time
        from unittest.mock import patch
        from monitor import TemperatureSensor
        shell=self.window.dashboard
        self.assertEqual(len(shell._summary_cards),4)
        self.assertNotIn(shell.system_banner,shell._summary_cards)
        self.assertEqual(shell._summary_grid_columns,4)
        self.assertTrue(shell.show_sources.isHidden())
        self.assertEqual(set(shell.overview_profile_buttons),{"Silent","Balanced","Performance"})
        self.assertEqual(len(shell.overview_rgb_tiles),8)
        self.assertTrue(all(v.text()=="—" for v in shell.overview_metrics.values()))
        self.window.temperatures=[
            TemperatureSensor("nwinfo/cpu/package","CPU",42.1),
            TemperatureSensor("nwinfo/cpu/core","CPU core",39.0),
            TemperatureSensor("nwinfo/gpu/core","GPU",51.5),
            TemperatureSensor("nwinfo/smart/ssd","SSD",70.0),
        ]
        self.window.last_temperature_sample_at=time.monotonic()
        shell.set_sensor_count(4)
        self.assertEqual(shell.overview_metrics["cpu"].text(),"42.1 °C")
        self.assertEqual(shell.overview_metrics["gpu"].text(),"51.5 °C")
        self.window.last_temperature_sample_at-=20
        shell.refresh_telemetry_freshness()
        self.assertEqual(shell.overview_metrics["cpu"].text(),"—")
        shell.set_connected(True,"COM5")
        shell.set_channel_mask(255)
        self.window.handle_line("CH 1 FAN=50% RPM=1100 TEMP=440 MODE=auto SENSOR=ok TYPE=3 FAULT=0")
        self.window.handle_line("CH 2 FAN=70% RPM=1400 TEMP=440 MODE=auto SENSOR=ok TYPE=3 FAULT=0")
        self.assertEqual(shell.overview_metrics["running"].text(),"2/8")
        self.assertEqual(shell.overview_metrics["pwm"].text(),"60 %")
        shell._last_fan_update[2]-=30
        shell.refresh_telemetry_freshness()
        self.assertEqual(shell.overview_metrics["running"].text(),"1/8")
        self.assertEqual(shell.overview_metrics["pwm"].text(),"50 %")
        with patch.object(self.window,"send") as send, patch.object(self.window,"apply_profile") as apply:
            shell.set_installed_mask(253)
            self.assertTrue(shell.overview_rgb_tiles[2][0].isHidden())
            shell.overview_profile_buttons["Silent"].click()
            apply.assert_called_once_with(channels=[1,3,4,5,6,7,8])
            shell.overview_rgb_buttons[3].click()
            self.assertEqual(shell.stack.currentIndex(),shell.page_index["argb"])
            self.assertEqual(shell.zone_box.currentData(),3)
            send.assert_not_called()
        shell.set_installed_mask(255)
        shell.show_page("overview")
        for width in (1080,1510):
            self.window.resize(width,850)
            self.window.show()
            self.app.processEvents()
            for index in range(4):
                self.assertEqual(shell._summary_grid.itemAtPosition(0,index).widget(),shell._summary_cards[index])
            self.assertEqual(len({w.y() for w in shell._summary_cards}),1)

    def test_argb_workspace_switches_without_writes(self):
        from unittest.mock import patch
        shell=self.window.dashboard
        self.window.resize(1080,760)
        self.window.show()
        shell.show_page("argb")
        tabs=shell.argb_workspace_tabs
        with patch.object(self.window,"send") as send:
            self.assertEqual([tabs.tabText(i) for i in range(tabs.count())],
                             ["Керування","OpenRGB / мережа","Канали ARGB"])
            self.assertTrue(tabs.widget(0).isAncestorOf(shell.case_layout))
            self.assertFalse(shell.argb_zone_map.isVisible())
            self.assertFalse(shell.native_checkbox.isVisible())
            tabs.setCurrentIndex(1)
            self.app.processEvents()
            self.assertTrue(shell.native_checkbox.isVisible())
            self.assertTrue(self.window.bridge_checkbox.isVisible())
            self.assertFalse(shell.native_checkbox.isChecked())
            self.assertFalse(self.window.bridge_checkbox.isChecked())
            tabs.setCurrentIndex(2)
            self.app.processEvents()
            self.assertTrue(shell.device_settings.rgb_channel_page.isVisible())
            self.assertFalse(tabs.widget(2).isAncestorOf(shell.device_settings.channel_page))
            send.assert_not_called()

    def test_argb_effect_chooser_switches_families_without_writes(self):
        from unittest.mock import patch

        shell = self.window.dashboard
        panels = (
            ("Gradient", shell.native_effects),
            ("За температурою", shell.temperature_argb),
            ("За показниками датчиків", shell.reactive_argb),
            ("За звуком", shell.audio_reactive),
        )
        shell.show_page("argb")
        self.window.show()
        shell.set_connected(True, "COM5")
        shell.scope_all.click()
        for panel in (shell.native_effects, shell.reactive_argb, shell.audio_reactive):
            panel.set_supported(True)
        capture_checked = shell.audio_reactive.capture.isChecked()
        with (
            patch.object(self.window, "port", object()),
            patch.object(self.window, "send") as send,
            patch.object(self.window, "set_audio_capture_enabled") as capture,
            patch.object(self.window, "apply_argb_scene") as apply_scene,
            patch.object(self.window.settings, "setValue") as persist,
        ):
            for label, panel in panels:
                with self.subTest(effect=label):
                    self.assertGreaterEqual(shell.scene_box.findText(label), 0)
                    for ch in (5, 3, 8):
                        shell.argb_channel_buttons[ch].click()
                        shell.scene_box.setCurrentText(label)
                        self.app.processEvents()
                        self.assertEqual([item for _, item in panels if item.isVisible()], [panel])
                        self.assertIn(f"ARGB {ch:02d}", shell.argb_effect_target_hint.text())
                        rows = shell.temperature_argb.sources
                        if panel is shell.temperature_argb:
                            self.assertEqual([zone for zone, source in rows.items()
                                              if source.isVisible()], [ch])
                        for control in (shell.scope_one,shell.scope_all,shell.argb_scene_target):
                            self.assertTrue(control.isVisible())
                        self.assertFalse(shell.argb_apply_button.isVisible())
                    shell._apply_scene()  # The manual handler must also reject family entries.
            shell.scene_box.setCurrentText("Wave")
            self.assertEqual(shell.native_effects.mode.currentText(), "Wave")
            self.assertTrue(shell.native_effects.isVisible())
            self.assertTrue(shell.native_effects.mode.isHidden())
            shell.scene_box.setCurrentText("Власний ефект (Studio)")
            self.assertTrue(shell.studio.isVisible())
            self.assertFalse(any(panel.isVisible() for _, panel in panels))
            shell.scene_box.setCurrentText("Static warm")
            self.app.processEvents()
            self.assertFalse(shell.studio.isVisible())
            self.assertFalse(any(panel.isVisible() for _, panel in panels))
            self.assertTrue(shell.argb_apply_button.isVisible())
            self.assertTrue(shell.scope_all.isVisible())
            self.assertTrue(shell.scope_all.isChecked())
            self.assertEqual(shell.scene_box.findText("OpenRGB"), -1)
            self.assertEqual(shell.audio_reactive.capture.isChecked(), capture_checked)
            send.assert_not_called()
            capture.assert_not_called()
            apply_scene.assert_not_called()
            self.assertTrue(persist.call_args_list)
            self.assertTrue(all(call.args[0].startswith("argb/editor/")
                                for call in persist.call_args_list))

    def test_argb_chooser_restores_per_zone_across_restart(self):
        from unittest.mock import patch
        from PySide6.QtCore import QSettings
        from main import FanArgbWindow

        settings = self.window.settings
        shell = self.window.dashboard
        shell.set_connected(True, "COM5")
        with (
            patch.object(self.window, "port", object()),
            patch.object(self.window, "send") as send,
            patch.object(self.window, "queue_rgb") as queue,
            patch.object(self.window, "set_audio_capture_enabled") as capture,
        ):
            shell.scene_box.setCurrentText("За температурою")
            shell.argb_channel_buttons[3].click()
            self.assertEqual(shell.scene_box.currentText(), "Статичний")
            shell.scene_box.setCurrentText("Static warm")
            with patch.object(settings, "setValue") as persist:
                shell.argb_channel_buttons[1].click()
                self.assertEqual(shell.scene_box.currentText(), "За температурою")
                shell.argb_channel_buttons[3].click()
                self.assertEqual(shell.scene_box.currentText(), "Static warm")
                persist.assert_not_called()
            send.assert_not_called()
            queue.assert_not_called()
            capture.assert_not_called()
        settings.setValue("argb/editor/8", "unknown-editor")
        settings.sync()
        restored_settings = QSettings(settings.fileName(), QSettings.Format.IniFormat)
        with patch("main.QSettings", return_value=restored_settings):
            restarted = FanArgbWindow()
        restarted.temperature_timer.stop()
        restarted.temperature_result_timer.stop()
        try:
            self.assertEqual(restarted.dashboard.scene_box.currentText(), "За температурою")
            restarted.dashboard.argb_channel_buttons[3].click()
            self.assertEqual(restarted.dashboard.scene_box.currentText(), "Static warm")
            restarted.dashboard.argb_channel_buttons[8].click()
            self.assertEqual(restarted.dashboard.scene_box.currentText(), "Статичний")
        finally:
            restarted.close()

    def test_case_effect_preview_follows_target_and_local_draft(self):
        from unittest.mock import patch
        from case_layout import preview_group
        shell=self.window.dashboard
        case=shell.case_layout
        self.window.show()
        shell.show_page("argb")
        self.app.processEvents()
        with patch.object(self.window,"send") as send, patch.object(self.window,"queue_rgb") as queue:
            case.select_fan(1)
            self.assertFalse(hasattr(case,"preview_draft"))
            self.assertFalse(hasattr(case,"preview_note"))
            shell.scene_box.setCurrentIndex(shell.scene_box.findData("static"))
            shell.static_color=(100,200,40)
            shell.static_brightness.setValue(128)
            case._preview(1.0)
            self.assertEqual(case.fans[1].preview,[(50,100,20)])
            self.assertFalse(case.fans[3].preview)
            shell.scope_all.setChecked(True)
            case._preview(1.0)
            self.assertEqual(case.fans[3].preview,[(50,100,20)])
            shell.scope_one.setChecked(True)
            case._preview(1.0)
            self.assertFalse(case.fans[3].preview)
            shell.scene_box.setCurrentText("Wave")
            case._preview(1.0)
            first=list(case.fans[1].preview)
            case._preview(1.8)
            self.assertNotEqual(first,case.fans[1].preview)
            case.data["groups"][0].update(channels=[1,3],mode=7,bright=180)
            case._load()
            case.edit_group(1)
            case._preview(2.0)
            expected=preview_group(case._effective_group(),case.data["positions"],self.window.led_counts or [24]*8,2.0)
            self.assertEqual(case.fans[1].preview,expected[1])
            self.assertEqual(case.fans[3].preview,expected[3])
            shell.set_argb_installed_mask(251)
            case._preview(2.0)
            self.assertFalse(case.fans[3].preview)
            # v57 recomputes the chain over visible/available channels,
            # without deleting a hidden channel from the saved local draft.
            self.assertEqual(case._channels(),[1,3])
            self.assertEqual(case._effective_group()["channels"],[1])
            filtered=preview_group(case._effective_group(),case.data["positions"],self.window.led_counts or [24]*8,2.0)
            self.assertEqual(case.fans[1].preview,filtered[1])
            shell.set_argb_installed_mask(255)
            case._preview(2.0)
            self.assertEqual(case.fans[1].preview,expected[1])
            self.assertEqual(case.fans[3].preview,expected[3])
            shell.set_argb_installed_mask(251)
            case.select_fan(1)
            case._preview(2.0)
            self.assertFalse(case.group_editor_active)
            self.assertTrue(case.fans[1].preview)
            self.assertFalse(case.fans[3].preview)
            self.assertFalse(shell._argb_colors)
            send.assert_not_called()
            queue.assert_not_called()

    def test_argb_draft_blades_never_touch_overview_or_transport(self):
        from unittest.mock import patch
        from PySide6.QtGui import QColor
        shell = self.window.dashboard
        shell.set_connected(True, "COM5")
        shell.show_page("argb")
        self.window.show()
        self.app.processEvents()
        selected = shell.fan_cards[1]["rotor"]
        shell.note_argb_command("LED 1 0 100 50")
        sent_preview = selected._strip_colors
        with (
            patch.object(self.window, "port", object()),
            patch.object(self.window, "send") as send,
            patch.object(self.window, "queue_rgb") as queue,
            patch.object(self.window, "set_audio_capture_enabled") as capture,
        ):
            shell.scene_box.setCurrentText("Static warm")
            self.assertEqual(shell.argb_draft_rotor._strip_colors, (QColor(64, 28, 8),))
            shell.scene_box.setCurrentText("Gradient")
            panel = shell.native_effects
            panel.colors = ((0, 150, 0), (0, 0, 200))
            panel.brightness.setValue(255)
            shell._advance_fan_rotors()
            self.assertEqual(shell.argb_draft_rotor._strip_colors[0], QColor(0, 150, 0))
            panel.direction.setChecked(True)
            shell._advance_fan_rotors()
            self.assertEqual(shell.argb_draft_rotor._strip_colors[0], QColor(0, 0, 200))
            shell.argb_channel_buttons[3].click()
            self.assertNotIn(QColor(0, 0, 200), shell.argb_draft_rotor._strip_colors)
            shell.argb_channel_buttons[1].click()
            self.assertEqual(shell.argb_draft_rotor._strip_colors[0], QColor(0, 0, 200))
            self.assertEqual(selected._strip_colors, sent_preview)
            self.assertIn("LED · команду надіслано", shell.argb_owner.text())
            shell.set_channel_mask(0b110)
            self.assertFalse(shell.argb_draft_rotor._strip_colors)
            send.assert_not_called()
            queue.assert_not_called()
            capture.assert_not_called()

    def test_argb_temperature_gradient_uses_draft_source_and_expires_marker(self):
        from unittest.mock import patch
        from monitor import TemperatureSensor
        shell = self.window.dashboard
        panel = shell.temperature_argb
        shell.set_connected(True, "COM5")
        shell.scene_box.setCurrentText("За температурою")
        with (
            patch("temperature_argb_ui.time.monotonic", return_value=100.0) as clock,
            patch.object(self.window, "send") as send,
            patch.object(self.window, "queue_rgb") as queue,
        ):
            self.window.temperatures = [TemperatureSensor("cpu", "CPU", 60.0),
                                        TemperatureSensor("gpu", "GPU", 84.0)]
            self.window.last_temperature_sample_at = 100.0
            panel.refresh_sensors()
            panel.sources[1].setCurrentIndex(panel.sources[1].findData("cpu"))
            marker = panel.gradient.marker
            assert marker is not None
            self.assertAlmostEqual(marker, (60 - 30) / (85 - 30))
            self.assertIn("ПК · CPU · 60.0 °C", panel.gradient_status.text())
            panel.palette_supported = True
            panel.palettes[1] = ((20, 0, 0, 255), (40, 0, 255, 0),
                                 (50, 255, 255, 0), (100, 255, 0, 0))
            panel.refresh_gradient()
            self.assertEqual(panel.gradient.marker, 0.5)
            shell.argb_channel_buttons[3].click()
            self.assertIsNone(panel.gradient.marker)
            shell.argb_channel_buttons[1].click()
            self.assertEqual(panel.gradient.marker, 0.5)
            clock.return_value += 8
            shell.refresh_telemetry_freshness()
            self.assertIsNone(panel.gradient.marker)
            self.assertIn("застаріли", panel.gradient_status.text())
            self.window.last_temperature_sample_at = clock.return_value
            self.window.temperatures.pop(0)
            panel.refresh_sensors()
            self.assertIsNone(panel.gradient.marker)
            self.assertIn("немає температури", panel.gradient_status.text())
            send.assert_not_called()
            queue.assert_not_called()

    def test_argb_state_poll_synchronizes_geometry_and_actual_mode(self):
        shell = self.window.dashboard
        shell.set_connected(True, "LAN 192.168.1.23")
        for ch in range(1, 9):
            self.window.handle_line(f"ARGBZONE CH={ch} MODE=1 BRIGHT=255 LEDS=12")
        self.window.handle_line("ARGBSTATE_END")
        self.assertEqual(self.window.led_counts, [12]*8)
        self.assertIn("Статичний колір", shell._argb_readback[1][0])
        self.assertEqual(shell._argb_brightness[1], 255)

    def test_argb_owner_distinguishes_zone_readback_from_local_evidence(self):
        from unittest.mock import Mock, patch
        shell = self.window.dashboard
        shell.set_connected(True, "COM5")
        shell.native_effects.set_supported(True)
        shell.audio_reactive.set_supported(True)
        reply = self._argb_readback_cases()[0][4]
        with patch("ui_dashboard.time.monotonic", return_value=100.0) as clock:
            self.window.handle_line(reply.format(3))
            self.assertIn("невідомий", shell.argb_owner.text())
            shell.argb_channel_buttons[3].click()
            self.assertIn("FX · відповідь ESP32", shell.argb_owner.text())
            self.window.handle_line(self._argb_readback_cases()[1][4].format(3).replace("ACTIVE=1", "ACTIVE=0"))
            self.assertIn("FX · відповідь ESP32", shell.argb_owner.text())
            shell.scene_box.setCurrentText("За звуком")
            self.assertIn("FX · відповідь ESP32", shell.argb_owner.text())
            with patch.object(self.window, "audio_capture", Mock(running=True)):
                shell.refresh_telemetry_freshness()
                self.assertIn("Захоплення звуку", shell.argb_owner.toolTip())
                self.assertIn("FX · відповідь ESP32", shell.argb_owner.text())
            with patch.object(self.window, "port", object()), patch.object(self.window, "tx", Mock()):
                self.assertTrue(self.window.queue_rgb(3, b"frame", source="OpenRGB SDK"))
            self.assertIn("OpenRGB SDK · кадр у черзі", shell.argb_owner.text())
            self.assertIn("невідомий", shell.argb_owner.text())
            clock.return_value += 30
            shell.refresh_telemetry_freshness()
            self.assertNotIn("OpenRGB", shell.argb_owner.text())
            self.window.handle_line(reply.format(3))
            self.window.handle_line(reply.format(3).replace("ACTIVE=1", "ACTIVE=0"))
            self.assertIn("невідомий", shell.argb_owner.text())
            shell.note_argb_command("LED 3 10 20 30")
            self.assertIn("LED · команду надіслано", shell.argb_owner.text())
            shell.set_connected(False)
            self.assertNotIn("LED · команду надіслано", shell.argb_owner.text())
            self.assertIn("невідомий", shell.argb_owner.text())

    def test_studio_selection_does_not_redirect_active_stream(self):
        from unittest.mock import patch
        shell=self.window.dashboard
        shell.set_connected(True,"COM5")
        shell.set_channel_mask(255)
        self.window.led_counts=[24]*8
        shell.sync_zone(0)
        studio=shell.studio
        with patch.object(self.window,"port",object()), patch.object(self.window,"queue_rgb",return_value=True) as queue:
            studio.start()
            studio.timer.stop()
            shell.sync_zone(5)
            studio.mode.setCurrentIndex((studio.mode.currentIndex()+1)%studio.mode.count())
            studio._tick()
            self.assertEqual(queue.call_args.args[0],1)
            self.assertEqual(studio.active_config["channels"],[1])
            studio.stop()

    def test_argb_effect_scope_all_uses_only_visible_physical_channels(self):
        from unittest.mock import patch
        shell=self.window.dashboard
        shell.set_connected(True,"COM5")
        shell.set_channel_mask(0b00001111)
        shell.set_argb_installed_mask(0b00001101)
        shell.argb_channel_buttons[1].click()
        shell.scope_all.setChecked(True)
        for title,panel,prefix in (("Wave",shell.native_effects,"FX"),
             ("За показниками датчиків",shell.reactive_argb,"RFX"),
             ("За звуком",shell.audio_reactive,"AUDIOCFG")):
            shell.scene_box.setCurrentText(title)
            panel.set_supported(True)
            with patch.object(self.window,"port",object()), patch.object(self.window,"send",return_value=True) as send:
                self.assertTrue(panel.preview())
                commands=[x.args[0] for x in send.call_args_list if x.args[0].startswith(prefix+" SET ")]
                self.assertEqual([int(x.split()[2]) for x in commands],[1,3,4])
                send.reset_mock()
                shell.scope_one.setChecked(True)
                self.assertTrue(panel.preview())
                self.assertEqual([int(x.args[0].split()[2]) for x in send.call_args_list if x.args[0].startswith(prefix+" SET ")],[1])
                shell.scope_all.setChecked(True)

    def test_argb_advanced_serial_actions_follow_independent_lighting_selection(self):
        from unittest.mock import call, patch

        shell = self.window.dashboard
        shell.set_connected(True, "COM5")
        shell.scope_all.click()
        for panel, buttons, prefix in (
            (shell.native_effects, shell.native_effects.buttons, "FX"),
            (shell.reactive_argb, shell.reactive_argb.actions, "RFX"),
            (shell.audio_reactive, shell.audio_reactive.buttons, "AUDIOCFG"),
        ):
            with (
                self.subTest(prefix=prefix),
                patch.object(self.window, "port", object()),
                patch.object(self.window, "send", return_value=True) as send,
                patch.object(self.window.settings, "setValue"),
            ):
                panel.set_supported(True)
                shell.open_fan(5)  # Cooling selection must not change lighting.
                shell.argb_channel_buttons[7].click()
                send.assert_not_called()
                for button in buttons:
                    button.click()
                commands = [entry.args[0] for entry in send.call_args_list]
                self.assertEqual(len(commands), 6)
                self.assertTrue(commands[0].startswith(f"{prefix} SET 7 "), commands)
                self.assertEqual(commands[1:3], [f"{prefix} STOP 7", f"{prefix}? 7"])
                self.assertEqual(commands[3], commands[0])
                self.assertEqual(commands[4:], [f"{prefix} BOOT 7 0", f"{prefix} SAVE"])
                send.reset_mock()
                shell.set_channel_mask(0b111111)
                self.assertFalse(any(button.isEnabled() for button in buttons))
                panel.preview()
                panel.stop()
                panel.readback()
                panel.save()
                send.assert_not_called()
                shell.set_channel_mask(0xFF)
                shell.open_fan(5)
                buttons[2].click()
                self.assertEqual(send.call_args_list, [call(f"{prefix}? 7")])
                send.reset_mock()
                shell.argb_channel_buttons[5].click()
                send.assert_not_called()
                buttons[2].click()
                self.assertEqual(send.call_args_list, [call(f"{prefix}? 5")])

    def test_argb_advanced_drafts_stay_with_their_channel(self):
        shell = self.window.dashboard
        shell.argb_channel_buttons[3].click()
        controls = (shell.native_effects.speed, shell.reactive_argb.speed,
                    shell.audio_reactive.gain, shell.temperature_argb.lows[3])
        for widget, value in zip(controls, (8, 9, 180, 43)):
            widget.setValue(value)
        panel = shell.reactive_argb
        panel.source.setCurrentIndex(panel.source.findData(27))
        panel.host_sensor.addItem("CPU package", "temp:nwinfo/cpu/pkg")
        panel.host_sensor.setCurrentIndex(panel.host_sensor.count() - 1)
        shell.argb_channel_buttons[8].click()
        self.assertEqual([widget.value() for widget in controls[:3]], [3, 3, 100])
        self.assertNotEqual(panel.host_sensor.currentData(), "temp:nwinfo/cpu/pkg")
        shell.argb_channel_buttons[3].click()
        self.assertEqual([widget.value() for widget in controls], [8, 9, 180, 43])
        self.assertEqual(panel.source.currentData(), 27)
        self.assertEqual(panel.host_sensor.currentData(), "temp:nwinfo/cpu/pkg")

    def _argb_readback_cases(self):
        shell = self.window.dashboard
        native, audio, reactive = shell.native_effects, shell.audio_reactive, shell.reactive_argb
        return (
            ("FX", native, native.speed, 7,
             "FX CH={} MODE=2 R1=1,2,3 R2=4,5,6 SPEED=7 BRIGHT=90 DIR=1 BOOT=1 ACTIVE=1"),
            ("AUDIOCFG", audio, audio.gain, 140,
             "AUDIOCFG CH={} STYLE=2 GAIN=140 BRIGHT=90 R1=1,2,3 R2=4,5,6 BOOT=1 ACTIVE=1 FRESH=1"),
            ("RFX", reactive, reactive.speed, 7,
             "RFX CH={} SRC=27 FALL=1 STYLE=2 LOW=120 HIGH=910 PATTERN=2 "
             "R1=1,2,3 R2=4,5,6 SPEED=7 BRIGHT=90 DIR=1 BOOT=1 ACTIVE=1 FRESH=1 VALUE=420"),
        )

    def test_argb_delayed_readback_loads_the_addressed_channel(self):
        from unittest.mock import call, patch

        shell = self.window.dashboard
        shell.set_connected(True, "COM5")
        for prefix, panel, field, value, reply in self._argb_readback_cases():
            with (
                self.subTest(prefix=prefix),
                patch.object(self.window, "port", object()),
                patch.object(self.window, "send", return_value=True) as send,
                patch.object(self.window.settings, "setValue") as persist,
                patch.object(self.window, "set_audio_capture_enabled") as capture,
            ):
                panel.set_supported(True)
                shell.argb_channel_buttons[3].click()
                original = field.value()
                if prefix == "RFX":
                    panel.host_sensor.addItem("CPU package", "temp:nwinfo/cpu/pkg")
                    panel.host_sensor.setCurrentIndex(panel.host_sensor.count() - 1)
                panel.readback()
                shell.argb_channel_buttons[8].click()
                field.setValue(9)
                status = panel.status.text()
                self.window.handle_line(reply.format(3))
                self.assertEqual(field.value(), 9)
                self.assertFalse(panel.boot.isChecked())
                self.assertEqual(panel.status.text(), status)
                shell.argb_channel_buttons[3].click()
                self.assertNotEqual(original, value)
                self.assertEqual(field.value(), value)
                self.assertEqual(panel.colors, ((1, 2, 3), (4, 5, 6)))
                self.assertTrue(panel.boot.isChecked())
                if prefix == "RFX":
                    self.assertEqual(panel.source.currentData(), 27)
                    self.assertEqual((panel.low.value(), panel.high.value()), (12.0, 91.0))
                    self.assertEqual(panel.host_sensor.currentData(), "temp:nwinfo/cpu/pkg")
                self.assertEqual(send.call_args_list, [call(f"{prefix}? 3")])
                persist.assert_not_called()
                capture.assert_not_called()

    def test_argb_delayed_readback_preserves_draft_until_explicit_reread(self):
        from unittest.mock import call, patch

        shell = self.window.dashboard
        shell.set_connected(True, "COM5")
        for prefix, panel, field, value, reply in self._argb_readback_cases():
            buttons = panel.actions if prefix == "RFX" else panel.buttons
            with (
                self.subTest(prefix=prefix),
                patch.object(self.window, "port", object()),
                patch.object(self.window, "send", return_value=True) as send,
                patch.object(self.window.settings, "setValue") as persist,
            ):
                panel.set_supported(True)
                shell.argb_channel_buttons[3].click()
                buttons[2].click()
                field.setValue(8)  # Newer than the first request.
                shell.argb_channel_buttons[8].click()
                self.window.handle_line(reply.format(3))
                shell.argb_channel_buttons[3].click()
                self.assertEqual(field.value(), 8)
                self.assertIn("чернетк", panel.status.text())

                panel.readback()  # A background read into the visible editor cannot discard edits.
                self.window.handle_line(reply.format(3))
                self.assertEqual(field.value(), 8)

                buttons[2].click()
                shell.argb_channel_buttons[8].click()
                self.window.handle_line(reply.format(3))
                shell.argb_channel_buttons[3].click()
                self.assertEqual(field.value(), value)
                self.assertNotIn("чернетк", panel.status.text())
                self.assertEqual(send.call_args_list, [call(f"{prefix}? 3")] * 3)
                persist.assert_not_called()

    def test_argb_delayed_readback_preserves_edit_back_to_cached_value(self):
        from unittest.mock import call, patch

        shell = self.window.dashboard
        shell.set_connected(True, "COM5")
        for prefix, panel, field, value, reply in self._argb_readback_cases():
            buttons = panel.actions if prefix == "RFX" else panel.buttons
            field_key = "GAIN" if prefix == "AUDIOCFG" else "SPEED"
            newer_reply = reply.replace(f"{field_key}={value}", f"{field_key}={value - 1}").format(3)
            for switch_channel in (False, True):
                with (
                    self.subTest(prefix=prefix, switch_channel=switch_channel),
                    patch.object(self.window, "port", object()),
                    patch.object(self.window, "send", return_value=True) as send,
                    patch.object(self.window.settings, "setValue") as persist,
                ):
                    panel.set_supported(True)
                    shell.argb_channel_buttons[3].click()
                    self.window.handle_line(reply.format(3))
                    self.assertEqual(field.value(), value)
                    field.setValue(value + 1)
                    buttons[2].click()
                    field.setValue(value)  # Equals the old cache, but is newer than the request.
                    if switch_channel:
                        shell.argb_channel_buttons[8].click()
                    self.window.handle_line(newer_reply)
                    if switch_channel:
                        shell.argb_channel_buttons[3].click()
                    self.assertEqual(field.value(), value)
                    self.assertIn("чернетк", panel.status.text())

                    buttons[2].click()  # A fresh explicit read can replace the newer draft.
                    self.window.handle_line(newer_reply)
                    self.assertEqual(field.value(), value - 1)
                    self.assertEqual(send.call_args_list, [call(f"{prefix}? 3")] * 2)
                    persist.assert_not_called()

    def test_argb_readback_cache_and_intent_reset_on_disconnect(self):
        from unittest.mock import Mock, patch

        shell = self.window.dashboard
        # The old device's channel 8 differs from the editor defaults in just one field.
        old_device = {
            "FX": "FX CH=8 MODE=1 R1=20,160,255 R2=255,50,140 SPEED=7 BRIGHT=64 DIR=0 BOOT=0 ACTIVE=0",
            "AUDIOCFG": "AUDIOCFG CH=8 STYLE=1 GAIN=140 BRIGHT=64 R1=0,150,255 R2=255,40,100 BOOT=0",
            "RFX": "RFX CH=8 SRC=16 FALL=0 STYLE=1 LOW=300 HIGH=850 PATTERN=2 "
                   "R1=0,100,255 R2=255,0,0 SPEED=7 BRIGHT=64 DIR=0 BOOT=0 ACTIVE=0 FRESH=0 VALUE=0",
        }
        for prefix, panel, field, value, reply in self._argb_readback_cases():
            buttons = panel.actions if prefix == "RFX" else panel.buttons
            with (
                self.subTest(prefix=prefix),
                patch.object(self.window, "port", Mock()),
                patch.object(self.window, "send", return_value=True),
            ):
                shell.set_connected(True, "COM5")
                panel.set_supported(True)
                shell.argb_channel_buttons[3].click()
                default = field.value()
                panel.readback()
                self.window.handle_line(reply.format(3))
                self.assertEqual(field.value(), value)
                shell.argb_channel_buttons[8].click()
                panel.readback()
                self.window.handle_line(old_device[prefix])
                self.assertEqual(field.value(), value)
                field.setValue(default)  # Deliberately returning to defaults is still a draft.
                buttons[2].click()

                self.window.disconnect()
                self.window.handle_line(reply.format(8))
                self.window.port = Mock()
                shell.set_connected(True, "COM6")
                panel.set_supported(True)
                panel.readback()
                self.window.handle_line(reply.format(8))
                self.assertEqual(field.value(), default)
                self.assertFalse(panel.boot.isChecked())
                shell.argb_channel_buttons[3].click()
                self.assertEqual(field.value(), default)

    def test_argb_effect_panels_fit_compact_scroll_viewport(self):
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QScrollArea

        shell = self.window.dashboard
        self.window.show()
        self.window.resize(1080, 760)  # Resize while the lighting page is hidden.
        shell.show_page("argb")
        self.app.processEvents()
        scroll = shell.stack.currentWidget()
        shell.scene_box.setCurrentText("Власний ефект (Studio)")
        self.app.processEvents()
        self.assertTrue(shell.studio.isVisible())
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        shell.scene_box.setCurrentText("Off")
        effects = (
            ("Gradient", shell.native_effects),
            ("За температурою", shell.temperature_argb),
            ("За показниками датчиків", shell.reactive_argb),
            ("За звуком", shell.audio_reactive),
        )
        for label, panel in effects:
            with self.subTest(effect=label):
                shell.scene_box.setCurrentText(label)
                self.app.processEvents()
                self.assertTrue(panel.isVisible())
                self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                self.assertLess(
                    panel.mapTo(scroll.viewport(), panel.rect().bottomRight()).x(),
                    scroll.viewport().width(),
                )
                scroll.ensureWidgetVisible(panel, 0, 0)
                self.assertTrue(scroll.viewport().rect().contains(
                    panel.mapTo(scroll.viewport(), QPoint(0, 0))
                ))
                scroll.ensureWidgetVisible(shell.argb_draft_rotor)
                self.assertTrue(scroll.viewport().rect().contains(
                    shell.argb_draft_rotor.mapTo(scroll.viewport(), shell.argb_draft_rotor.rect().bottomRight())
                ))
                self.assertFalse(any(
                    area.verticalScrollBar().isVisible()
                    for area in panel.findChildren(QScrollArea)
                ))

        last_palette = shell.temperature_argb.palette_buttons[8]
        status = shell.temperature_argb.labels[8]
        save = shell.temperature_argb.save_buttons[8]
        shell.temperature_argb.lows[8].setValue(31)  # Show the longer dirty status.
        shell.argb_channel_buttons[8].click()
        shell.scene_box.setCurrentText("За температурою")
        self.app.processEvents()
        self.assertLess(status.geometry().right(), save.geometry().left())
        scroll.ensureWidgetVisible(last_palette)
        self.assertTrue(scroll.viewport().rect().contains(
            last_palette.mapTo(scroll.viewport(), QPoint(0, 0))
            + last_palette.rect().bottomRight()
        ))

    def test_argb_scene_targets_only_available_zones_and_labels_quick_target(self):
        from unittest.mock import Mock
        shell = self.window.dashboard
        self.window.port = object()
        self.window.tx = Mock()
        try:
            shell.set_connected(True, "COM5")
            shell.set_channel_mask(0b101)
            shell.argb_channel_buttons[3].click()
            shell.scope_all.click()
            self.assertIn("01, 03", shell.argb_scene_target.text())
            self.assertIn("03", shell.argb_quick_target.text())
            shell.scene_box.setCurrentText("Static warm")
            shell.argb_apply_button.click()
            self.assertEqual([call.args[0] for call in self.window.tx.send_command.call_args_list],
                             ["BRIGHT 1 64", "LED 1 255 110 30", "BRIGHT 3 64", "LED 3 255 110 30"])
            self.assertTrue(shell.fan_cards[1]["rotor"]._strip_colors)
            self.assertFalse(shell.fan_cards[2]["rotor"]._strip_colors)
            self.assertTrue(shell.fan_cards[3]["rotor"]._strip_colors)
            self.assertIn("не телеметрія", shell.fan_cards[3]["rotor"].toolTip())
            shell.set_channel_mask(1)
            self.assertFalse(shell.fan_cards[3]["rotor"]._strip_colors)
            shell.set_bridge_state(True)
            self.assertFalse(shell.fan_cards[1]["rotor"]._strip_colors)
        finally:
            self.window.port = None
            self.window.tx = None

    def test_render_preview(self):
        """Optional offscreen screenshots for visual QA of the actual Qt layout."""
        if os.environ.get("SAVE_DASHBOARD_PREVIEW") != "1":
            self.skipTest("Set SAVE_DASHBOARD_PREVIEW=1 to capture screenshots")
        self.window.dashboard.set_connected(True, "DEMO", demo=True)
        from monitor import TemperatureSensor
        import time
        self.window.temperatures=[TemperatureSensor("nwinfo/cpu/package","CPU",42.1), TemperatureSensor("nwinfo/gpu/core","GPU",51.3)]
        self.window.last_temperature_sample_at=time.monotonic()
        self.window.dashboard.set_sensor_count(2)
        for ch in range(1, 9):
            line = (
                f"CH {ch} FAN={28 + ch * 5}% RPM={760 + ch * 155} "
                f"TEMP={335 + ch * 23} MODE=auto SENSOR=ok TYPE=3 FAULT=0"
            )
            self.window.handle_line(line)
        self.window.dashboard.set_bridge_state(True, 128)
        self.window.dashboard.set_mqtt_state("ENABLED=1 CONNECTED=1")
        self.window.dashboard.update_pc_state("on BUSY=0")
        self.window.statusBar().showMessage(
            "DEMO · тестові дані інтерфейсу · реальний контролер не підключено"
        )
        self.window.handle_line(
            "FW VERSION=8 SERIAL=7 N16R8=1 CHMASK=253 "
            "DC_READY=1 DS18B20=0 SENSORS=0"
        )
        self.window.handle_line(
            "WIFI_CONFIG ENABLED=1 CONNECTED=1 SSID_HEX=4D792057694669 "
            "PASSWORD_SET=1 IP=192.168.1.10"
        )
        self.window.handle_line(
            "MQTT_CONFIG ENABLED=1 CONNECTED=1 HOST_HEX=6D7174742E6C6F63616C "
            "PORT=1883 USER_HEX=- AUTH=0 DISCOVERY=1 TEMP_ALLOW=0 "
            "STORAGE_OK=1 TOPIC=esp32fan/demo"
        )
        self.window.handle_line("STRIPCFG CH=1 LEDS=30 REVERSE=0 BRIGHT=64")
        self.window.handle_line("ARGBSTATUS LIMIT_MA=2000 REQUESTED_MA=320")
        self.window.handle_line("CONFIG 1 TYPE=3 PPR=2 CRIT=90 STALL=0")
        self.window.dashboard.set_bridge_state(False)
        self.window.dashboard.note_argb_command("LED 1 255 110 30")
        self.window.dashboard.note_argb_command("RAINBOW 3")
        self.window.dashboard.note_argb_command("LED 8 60 130 255")
        self.window.show()
        self.app.processEvents()
        output = Path("dist/ui-preview")
        output.mkdir(parents=True, exist_ok=True)
        case = self.window.dashboard.case_layout
        case.data["groups"][0].update(channels=[1,3,4,5,6], mode=7, bright=180)
        case._load()
        case.select_fan(3)
        for key in ("overview", "fans", "sensors", "argb", "pc", "esp32", "service", "logs", "case"):
            if key not in self.window.dashboard.page_index:
                continue
            self.window.dashboard.show_page(key)
            if key=="argb":case.select_fan(3)
            elif key=="case":
                case.edit_group(1)
                case._preview()
            self.app.processEvents()
            target = output / f"{key}.png"
            self.assertTrue(self.window.grab().save(str(target), "PNG"))
            self.assertGreater(target.stat().st_size, 10_000)
        panel = self.window.dashboard.device_settings
        self.window.dashboard.show_page("esp32")
        for tab_key in ("windows", "firmware", "wifi", "mqtt", "gpio", "console", "charts"):
            self.assertTrue(panel.select_tab(tab_key))
            self.app.processEvents()
            target = output / f"esp32-{tab_key}.png"
            self.assertTrue(self.window.grab().save(str(target), "PNG"))
            self.assertGreater(target.stat().st_size, 10_000)
        shell = self.window.dashboard
        from application_profiles import AppRule
        shell.application_profiles_panel.add_rule(AppRule("cs2.exe","Performance",10))
        shell.application_profiles_panel.add_rule(AppRule("blender.exe","Balanced",5))
        for page, tab, index in (
            ("fans", "control", 0), ("fans", "apps", 1), ("fans", "channels", 2),
            ("argb", "control", 0), ("argb", "network", 1), ("argb", "channels", 2),
        ):
            shell.show_page(page)
            tabs = shell.fan_control_tabs if page == "fans" else shell.argb_workspace_tabs
            tabs.setCurrentIndex(index)
            self.app.processEvents()
            target = output / f"v57-{page}-{tab}.png"
            self.assertTrue(self.window.grab().save(str(target), "PNG"))
            self.assertGreater(target.stat().st_size, 10_000)
        shell.show_page("fans")
        shell.fan_control_tabs.setCurrentIndex(0)
        board=shell.fan_group_board
        board.begin()
        board.name.setText("Радіатор")
        shell.fan_channel_buttons[1].click()
        shell.fan_channel_buttons[3].click()
        board.finish()
        board.refresh_live()
        self.app.processEvents()
        target=output/"v57-fans-group.png"
        self.assertTrue(self.window.grab().save(str(target),"PNG"))
        self.assertGreater(target.stat().st_size,10_000)
        shell.show_page("esp32")
        self.assertTrue(panel.select_tab("wifi"))
        for width, height in ((1080, 760), (1510, 930)):
            self.window.resize(width, height)
            self.app.processEvents()
            for key in ("overview", "fans", "argb", "esp32", "service", "case"):
                self.window.dashboard.show_page(key)
                if key=="argb":case.select_fan(3)
                elif key=="case":
                    case.edit_group(1)
                    case._preview()
                self.app.processEvents()
                file = output / f"{key}-{width}.png"
                self.assertTrue(self.window.grab().save(str(file), "PNG"))
                self.assertGreater(file.stat().st_size, 10_000)
        shell.show_page("esp32")
        panel.select_tab("firmware")
        for width,height in ((1080,760),(1920,1080)):
            self.window.resize(width,height)
            self.app.processEvents()
            target = output / f"v57-firmware-{width}.png"
            self.assertTrue(self.window.grab().save(str(target), "PNG"))
            self.assertGreater(target.stat().st_size, 10_000)
        self.window.resize(1510, 930)
        shell=self.window.dashboard
        shell.apply_dashboard_theme("light",persist=False)
        shell.show_page("overview")
        self.app.processEvents()
        self.assertTrue(self.window.grab().save(str(output/"overview-light.png"),"PNG"))
        shell.show_page("argb")
        case.select_fan(3)
        self.app.processEvents()
        self.assertTrue(self.window.grab().save(str(output/"argb-light.png"),"PNG"))
        case.edit_group(1)
        self.app.processEvents()
        self.assertTrue(self.window.grab().save(str(output/"case-light.png"),"PNG"))
        shell.apply_dashboard_theme("dark",persist=False)
        model = self.window.network_diagnostics
        model.attach("LAN / TCP")
        model.observe_wifi("WIFI_CONFIG ENABLED=1 CONNECTED=1 IP=192.168.1.10 STATE=CONNECTED "
                           "RSSI=-63 CHANNEL=6 REASON=200 DROPS=2 ATTEMPTS=3 "
                           "UPTIME_MS=120000 RESET=1 DEVICE_ID=aabbccddeeff")
        model.protocol_reply()
        model.transport_lost("Демонстрація втрати TCP")
        shell.diagnostics.network.refresh()
        shell.diagnostics_dialog.show()
        self.app.processEvents()
        self.assertTrue(shell.diagnostics_dialog.grab().save(str(output/"network-diagnostics.png"), "PNG"))
        shell.diagnostics_dialog.reject()
        from lan_control_ui import LanDialog
        from lan_discovery import LanCandidate
        dialog = LanDialog(self.window, self.window)
        dialog.devices.addItem("aabbccddeeff · 192.168.1.10 · N16R8-LC25-LOCKED",
                               LanCandidate("aabbccddeeff", "192.168.1.10", "FANARGB-OTA-V1:N16R8-LC25-LOCKED"))
        dialog.devices.setCurrentIndex(1)
        dialog.status.setText("Демонстрація списку · реальний пошук не запускався")
        dialog.show()
        self.app.processEvents()
        self.assertTrue(dialog.grab().save(str(output/"lan-discovery.png"), "PNG"))
        dialog.reject()

    def test_workspaces_are_focused_and_responsive(self):
        shell = self.window.dashboard
        self.assertEqual(shell.service_workspace_tabs.count(), 7)
        self.window.show()
        for width in (1080, 1510):
            self.window.resize(width, 850)
            self.app.processEvents()
            shell.show_page("overview")
            self.app.processEvents()
            self.assertIn(shell._fan_grid_columns, (2, 3, 4))
            card_widths = {frame.width() for frame in shell._fan_frames.values()}
            self.assertLessEqual(max(card_widths) - min(card_widths), 3)
            summary_widths = {card.width() for card in shell._summary_cards}
            self.assertLessEqual(max(summary_widths) - min(summary_widths), 3)
            if width == 1080:
                self.assertIn(shell._fan_grid_columns, (3, 4))
                self.assertEqual(shell._summary_grid_columns, 4)
            else:
                self.assertEqual(shell._fan_grid_columns, 4)
                self.assertEqual(shell._summary_grid_columns, 4)
            for key in ("overview", "fans", "sensors", "argb", "esp32", "service", "case"):
                shell.show_page(key)
                self.app.processEvents()
                scroll = shell.stack.widget(shell.page_index[key])
                self.assertLessEqual(
                    scroll.widget().width(), scroll.viewport().width() + 3,
                    f"Horizontal clipping in {key} at {width}px",
                )

    def test_cooling_history_is_not_a_visible_workspace(self):
        from unittest.mock import patch
        shell = self.window.dashboard
        self.window.show()
        shell.open_fan(1)
        with patch.object(self.window, "send") as send:
            self.assertEqual([shell.fan_control_tabs.tabText(i)
                              for i in range(shell.fan_control_tabs.count())],
                             ["Керування", "За програмами", "Канали FAN"])
            self.assertFalse(self.window.history_tabs.isVisible())
            send.assert_not_called()

    def test_cooling_history_follows_channel_even_without_samples(self):
        shell = self.window.dashboard
        shell.set_connected(True, "COM5")
        self.window.handle_line("CH 1 FAN=41% RPM=1100 TEMP=420 MODE=auto SENSOR=ok TYPE=3 FAULT=0")
        self.window.handle_line("CH 4 FAN=61% RPM=1800 TEMP=510 MODE=auto SENSOR=ok TYPE=3 FAULT=0")
        curves = (self.window.history_pwm_curve, self.window.history_rpm_curve,
                  self.window.history_temperature_curve)
        for channel, values in ((1, (41, 1100, 42)), (4, (61, 1800, 51)), (8, None)):
            shell.fan_channel_buttons[channel].click()
            data = [curve.getData()[1] for curve in curves]
            if values is None:
                self.assertTrue(all(y is None or len(y) == 0 for y in data))
            else:
                self.assertEqual([y.tolist() for y in data], [[value] for value in values])

    def test_v28_animated_tiles_and_verified_critical_region(self):
        from unittest.mock import patch
        shell = self.window.dashboard
        tile = shell.fan_channel_buttons[4]
        self.assertEqual(tile.rotor.rpm, 0)
        self.assertEqual(tile.metrics.text(), "—% · —°C")
        self.assertFalse(self.window.curve_critical_region.isVisible())
        shell.set_connected(True, "COM5")
        with patch.object(self.window, "send") as send:
            shell.fan_channel_buttons[4].click()
            self.window.handle_line("CH 4 FAN=62% RPM=1870 TEMP=482 MODE=auto SENSOR=ok TYPE=3 FAULT=0")
            self.assertEqual(tile.rotor.rpm, 1870)
            self.assertEqual(tile.duty.value(), 62)
            self.assertIn("48.2", tile.metrics.text())
            self.assertEqual(shell.fan_live_bar.value(), 62)
            self.assertEqual(shell.fan_live_pwm.text(), "62%")
            self.assertTrue(self.window.curve_live_line.isVisible())
            self.window.handle_line("CONFIG 4 TYPE=3 PPR=2 CRIT=85 STALL=0")
            self.assertTrue(self.window.curve_critical_region.isVisible())
            self.assertAlmostEqual(self.window.curve_critical_region.getRegion()[0], 85)
            # A local settings draft cannot move the confirmed safety threshold.
            shell.device_settings.channel_rows["FAN"][4]["crit"].setValue(95)
            shell._refresh_curve_operating_point()
            self.assertAlmostEqual(self.window.curve_critical_region.getRegion()[0], 85)
            send.assert_not_called()
        shell.set_connected(False)
        self.assertEqual(tile.rotor.rpm, 0)
        self.assertEqual(shell.fan_live_pwm.text(), "— %")
        self.assertFalse(self.window.curve_critical_region.isVisible())

    def test_cooling_selector_updates_telemetry_for_unselected_channels(self):
        from ui_dashboard import FAN_TELEMETRY_TTL

        shell = self.window.dashboard
        button = shell.fan_channel_buttons[4]
        self.assertIn("— RPM", button.text())
        shell.set_connected(True, "COM5")
        self.window.handle_line("CH 4 FAN=62% RPM=1870 TEMP=482 MODE=auto SENSOR=ok TYPE=3 FAULT=0")
        self.assertFalse(button.isChecked())
        self.assertIn("1 870 RPM", button.text())
        self.assertIn("62%", button.text())
        self.window.handle_line("CH 4 FAN=100% RPM=0 TEMP=482 MODE=auto SENSOR=stale TYPE=2 FAULT=0 RPM_OK=0")
        self.assertIn("— RPM", button.text())
        self.assertIn("100%", button.text())
        shell._last_fan_update[4] -= FAN_TELEMETRY_TTL + 1
        shell.refresh_telemetry_freshness()
        self.assertNotIn("100%", button.text())
        self.assertIn("застарів", button.toolTip())
        shell.set_channel_mask(247)
        self.assertFalse(button.isEnabled())
        button.click()
        self.assertEqual(self.window.current_fan, 1)
        shell.set_connected(False)
        self.assertTrue(button.isEnabled())
        self.assertIn("— RPM", button.text())

    def test_cooling_sections_scroll_and_channel_editor_is_selected(self):
        shell=self.window.dashboard
        self.window.resize(1080,760)
        self.window.show()
        shell.show_page("fans")
        self.app.processEvents()
        scroll=shell.stack.currentWidget()
        tabs=shell.fan_control_tabs
        self.assertEqual([tabs.tabText(i) for i in range(tabs.count())],
                         ["Керування","За програмами","Канали FAN"])
        self.assertTrue(shell._fan_editor_stacked)
        self.assertEqual(scroll.horizontalScrollBar().maximum(),0)
        for widget in (self.window.curve_plot,self.window.save_button,
                       self.window.reread_curve_button,shell.temperature_source_button):
            scroll.ensureWidgetVisible(widget)
            self.assertTrue(scroll.viewport().rect().contains(
                widget.rect().translated(widget.mapTo(scroll.viewport(),widget.rect().topLeft()))),
                f"{widget.objectName() or type(widget).__name__}: viewport={scroll.viewport().rect()}, "
                f"widget={widget.rect().translated(widget.mapTo(scroll.viewport(),widget.rect().topLeft()))}")
        shell.open_fan(6)
        self.assertEqual(self.window.current_fan,6)
        tabs.setCurrentIndex(2)
        shell.open_fan(3)
        self.assertEqual(tabs.currentIndex(),0)
        self.assertEqual(self.window.current_fan,3)
        self.assertTrue(shell.fan_channel_buttons[3].isChecked())
        self.assertTrue(self.window.curve_plot.isVisible())

    def test_v3_fan_editor_has_balanced_curve_and_live_side_panel(self):
        shell = self.window.dashboard
        self.window.show()
        for width in (1080, 1510):
            self.window.resize(width, 850)
            shell.show_page("fans")
            self.app.processEvents()
            self.assertTrue(shell.fan_chart_box.isAncestorOf(self.window.save_button))
            self.assertTrue(shell.fan_control_panel.isAncestorOf(self.window.pid_checkbox))
            self.assertGreater(self.window.curve_plot.width(), 190)
            self.assertGreaterEqual(shell.fan_control_panel.width(), 270)
            if width==1080:
                self.assertTrue(shell._fan_editor_stacked)
                self.assertAlmostEqual(shell.fan_control_panel.width(),shell._fan_chart_column.width(),delta=3)
            else:
                self.assertFalse(shell._fan_editor_stacked)
                self.assertLessEqual(shell.fan_control_panel.width(), 360)
            chart_parent = self.window.curve_plot.parentWidget()
            self.assertIsNotNone(chart_parent)

        self.window.dashboard.set_connected(True, "COM5")
        self.window.handle_line(
            "CH 4 FAN=62% RPM=1870 TEMP=482 MODE=auto SENSOR=ok TYPE=3 FAULT=0"
        )
        shell.open_fan(4)
        self.assertEqual(shell.fan_live_title.text(), "FAN 04")
        self.assertIn("1 870 RPM", shell.fan_live_rpm.text())
        self.assertIn("62%", shell.fan_live_metrics.text())
        self.window.handle_line(
            "CH 4 FAN=100% RPM=0 TEMP=482 MODE=auto SENSOR=stale TYPE=3 FAULT=1"
        )
        self.assertEqual(shell.fan_live_state.property("role"), "negative")
        shell.set_connected(False)
        self.assertIn("Немає", shell.fan_live_state.text())

    def test_compact_curve_axes_are_visible_and_allow_15_to_100_c(self):
        from PySide6.QtCore import QPoint
        shell = self.window.dashboard
        self.window.resize(1080, 760)
        self.window.show()
        shell.open_fan(1)
        self.app.processEvents()
        plot = self.window.curve_plot
        scroll = shell.stack.currentWidget()
        scroll.ensureWidgetVisible(plot)
        bounds=plot.rect().translated(plot.mapTo(scroll.viewport(),QPoint(0,0)))
        self.assertTrue(scroll.viewport().rect().contains(bounds),
                        f"Plot {bounds} outside {scroll.viewport().rect()}")
        (x_min, x_max), (y_min, y_max) = plot.viewRange()
        self.assertLessEqual(x_min, 15)
        self.assertGreaterEqual(x_max, 100)
        self.assertGreater(x_min, 0)
        self.assertLess(x_max, 125)
        self.assertLess(y_min, 0)
        self.assertGreater(y_max, 100)

    def test_cooling_distinguishes_global_profile_storage_and_selected_mode_targets(self):
        from unittest.mock import call, patch
        from PySide6.QtWidgets import QInputDialog, QPushButton

        shell = self.window.dashboard
        all_fans = shell.fan_global_panel
        self.assertTrue(all_fans.isAncestorOf(self.window.profile_box))
        all_actions = {button.text(): button for button in all_fans.findChildren(QPushButton)}
        self.assertIn("NVS", all_actions["Записати в ESP32"].toolTip())
        self.assertIn("основні криві", all_actions["Зберегти Custom на ПК"].toolTip())

        shell.fan_channel_buttons[4].click()
        self.assertEqual(shell.fan_live_title.text(), "FAN 04")
        selected_actions = {button.text(): button for button in shell.fan_curve_editor.findChildren(QPushButton)}
        self.assertIn("Датчики для кривої…", selected_actions)
        shell.set_connected(True,"COM5")
        self.window.manual_pwm_slider.setValue(42)
        with patch.object(self.window, "send", return_value=True) as send:
            self.window.manual_mode_button.setChecked(True)
            self.window.manual_pwm_apply.click()
            selected_actions["Авто"].click()
            all_actions["Усі вентилятори → Авто"].click()
            self.assertEqual(send.call_args_list, [call("FAN 4 42"), call("AUTO 4"), call("ALLAUTO")])

    def test_application_profiles_have_a_cooling_workspace(self):
        from unittest.mock import patch
        shell=self.window.dashboard
        self.window.show()
        self.window.resize(1080,760)
        shell.show_page("fans")
        with patch.object(self.window,"send") as send:
            shell.fan_control_tabs.setCurrentIndex(1)
            self.app.processEvents()
            self.assertTrue(shell.application_profiles_panel.isVisible())
            self.assertEqual(shell.fan_control_tabs.currentIndex(),1)
            self.assertTrue(shell.cooling_tools_panel.isHidden())
            send.assert_not_called()

    def test_cooling_windows_source_editor_targets_only_selected_channel(self):
        from unittest.mock import patch
        from monitor import GROUP_AVG, GROUP_MAX, MAX_ALL

        shell = self.window.dashboard
        self.window.show()
        shell.open_fan(1)
        box1, box4 = self.window.source_boxes[0], self.window.source_boxes[3]
        draft=self.window.fan_source_draft
        box1.setCurrentIndex(box1.findData(MAX_ALL))
        box4.setCurrentIndex(box4.findData(MAX_ALL))
        self.assertTrue(draft.isVisible())
        self.assertFalse(box1.isVisible())
        self.assertFalse(box4.isVisible())
        with patch.object(self.window.settings, "setValue") as save, patch.object(self.window, "send") as send:
            shell.fan_channel_buttons[4].click()
            idx=draft.findData(GROUP_MAX)
            draft.setCurrentIndex(idx)
            draft.activated.emit(idx)
            self.assertEqual(box4.currentData(),MAX_ALL)
            save.assert_not_called()
            self.window.source_save_button.click()
            self.assertEqual(box4.currentData(),GROUP_MAX)
            shell.fan_channel_buttons[1].click()
            self.assertEqual(box1.currentData(),MAX_ALL)
            idx=draft.findData(GROUP_AVG)
            draft.setCurrentIndex(idx)
            draft.activated.emit(idx)
            self.assertEqual(box1.currentData(),MAX_ALL)
            self.window.source_save_button.click()
            self.assertEqual(box1.currentData(),GROUP_AVG)
            self.assertEqual([entry.args for entry in save.call_args_list if entry.args[0] in ("source1","source4")],
                             [("source4", GROUP_MAX), ("source1", GROUP_AVG)])
            send.assert_not_called()
        self.assertEqual(box4.currentData(),GROUP_MAX)

    def test_curve_operating_point_separates_reported_duty_and_draft_model(self):
        from unittest.mock import patch
        from protocol import DEFAULT_CURVE

        shell = self.window.dashboard
        shell.set_connected(True, "COM7")
        self.window.fan_box.setCurrentIndex(2)
        self.window.curves[3] = list(DEFAULT_CURVE)
        self.window._update_targets()
        self.window.fan_dual_enabled[3] = False
        self.window.fan_pid_enabled[3] = False
        status = "CH 3 FAN=62% RPM=1200 TEMP=400 MODE=auto SENSOR=ok"
        with patch.object(self.window, "send") as send:
            self.window.handle_line(status)
            self.assertEqual(list(self.window.curve_live_point.getData()[1]), [62])
            self.assertEqual(list(self.window.curve_model_point.getData()[1]), [42])
            self.window.target_items[2].setPos(50, 65)
            self.assertIn("чернетка", shell.fan_curve_operating.text())
            self.assertEqual(list(self.window.curve_model_point.getData()[1]), [45])
            self.window.handle_line(status.replace("MODE=auto", "MODE=manual"))
            self.assertTrue(self.window.curve_live_point.isVisible())
            self.assertFalse(self.window.curve_model_point.isVisible())
            self.window.handle_line(status.replace("SENSOR=ok", "SENSOR=stale"))
            self.assertFalse(self.window.curve_live_point.isVisible())
            self.window.handle_line(status)
            self.window.secondary_checkbox.setChecked(True)
            self.assertFalse(self.window.curve_live_point.isVisible())
            self.window.secondary_checkbox.setChecked(False)
            self.window.fan_dual_enabled[3] = True
            self.window.handle_line(status)
            self.assertFalse(self.window.curve_model_point.isVisible())
            shell._last_fan_update[3] -= 20
            shell.refresh_telemetry_freshness()
            self.assertFalse(self.window.curve_live_point.isVisible())
            self.assertIn("застар", shell.fan_curve_operating.text())
            send.assert_not_called()

    def test_numeric_curve_editor_is_local_validated_and_uses_existing_save(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QSpinBox
        from protocol import DEFAULT_CURVE, make_curve_command

        shell = self.window.dashboard
        shell.set_connected(True, "COM7")
        self.window.fan_box.setCurrentIndex(2)
        self.window.curves[3] = list(DEFAULT_CURVE)
        self.window.secondary_curves[3] = list(DEFAULT_CURVE)
        self.window.secondary_checkbox.setChecked(True)
        self.window.resize(1080, 760)
        self.window.show()
        shell.show_page("fans")
        self.app.processEvents()
        self.assertFalse(hasattr(shell, "fan_curve_numeric"))
        with patch.object(self.window, "send", return_value=True) as send:
            # Keep testing the internal validation routine without a visible
            # numerical editor button.
            self.window.edit_curve_numbers()
            dialog = self.window.findChild(QDialog, "curveNumericEditor")
            spins = dialog.findChildren(QSpinBox)
            self.assertEqual(len(spins), 10)
            buttons = dialog.findChild(QDialogButtonBox)
            apply = buttons.button(QDialogButtonBox.StandardButton.Ok)
            spins[0].setValue(35)
            self.assertFalse(apply.isEnabled())
            spins[0].setValue(24)
            spins[1].setValue(36)
            self.assertFalse(apply.isEnabled())
            spins[1].setValue(24)
            self.assertTrue(apply.isEnabled())
            apply.click()
            self.assertEqual(self.window.secondary_curves[3][0], (24, 24))
            self.assertEqual(self.window.curves[3][0], DEFAULT_CURVE[0])
            self.assertEqual(self.window.target_items[0].pos().x(), 24)
            self.assertIn("не збережено", shell.fan_curve_status.text())
            send.assert_not_called()
            self.window.save_button.click()
            expected = make_curve_command(3, self.window.secondary_curves[3]).replace("CURVE", "CURVE2", 1)
            send.assert_any_call(expected)
            send.assert_any_call("CURVE2? 3")
            self.window.handle_line(expected)
            self.assertIn("крива збігається", shell.fan_curve_status.text())

    def test_cooling_source_uses_only_recent_primary_health_evidence(self):
        from unittest.mock import patch

        shell = self.window.dashboard
        shell.set_connected(True, "COM7")
        self.window.fan_box.setCurrentIndex(2)
        source = shell.fan_curve_esp_source
        health = ("HEALTH 3 PWM=65 RPM=1200 TACH=seen TACH_VALID=1 SENSOR=ok "
                  "FAULT=0 DC_READY=1 MODE=auto")
        with patch.object(self.window, "send") as send, patch("ui_dashboard.time.monotonic", return_value=100) as clock:
            self.window.handle_line("CH 3 FAN=65% RPM=1200 TEMP=400 MODE=auto SENSOR=ok")
            self.window.handle_line(health)
            self.assertIn("невідоме", source.text())
            self.window.handle_line(health.replace("HEALTH 3", "HEALTH 4") + " SOURCE=mqtt AGE_MS=1000")
            self.assertIn("невідоме", source.text())
            self.window.handle_line(health + " SOURCE=ds18b20 AGE_MS=1000")
            self.assertIn("DS18B20", source.text())
            self.assertIn("Датчик Windows", shell.fan_curve_source.text())
            self.window.secondary_checkbox.setChecked(True)
            self.assertNotIn("DS18B20", source.text())
            self.window.secondary_checkbox.setChecked(False)
            self.assertIn("DS18B20", source.text())
            clock.return_value = 110
            shell.refresh_telemetry_freshness()
            self.assertIn("застар", source.text())
            self.window.handle_line(health + " SOURCE=usb AGE_MS=0")
            self.assertIn("USB", source.text())
            self.window.handle_line(health.replace("SENSOR=ok", "SENSOR=stale") + " SOURCE=mqtt AGE_MS=500")
            self.assertIn("застар", source.text())
            shell.set_connected(False)
            shell.set_connected(True, "COM7")
            self.assertIn("невідоме", source.text())
            send.assert_not_called()

    def test_pc_aggregation_evidence_follows_selection_and_expires_without_sending(self):
        from unittest.mock import patch
        from monitor import GROUP_AVG, MAX_ALL, TemperatureSensor

        shell = self.window.dashboard
        channel = self.window.current_fan
        box = self.window.source_boxes[channel - 1]
        self.window.sensor_groups[channel] = ["cpu", "gpu"]
        self.window.temperatures = [TemperatureSensor("cpu", "CPU Package", 40),
                                    TemperatureSensor("gpu", "GPU Hot Spot", 60)]
        with patch.object(self.window, "send") as send, patch("main.time.monotonic", return_value=100) as clock:
            self.window.last_temperature_sample_at = 100
            self.window._update_source_boxes()
            evidence = shell.fan_curve_pc_evidence
            box.setCurrentIndex(box.findData(MAX_ALL))
            self.assertIn("60.0 °C", evidence.text())
            self.assertIn("GPU Hot Spot", evidence.text())
            box.setCurrentIndex(box.findData(GROUP_AVG))
            self.assertIn("50.0 °C", evidence.text())
            self.assertIn("2", evidence.text())
            self.assertIn("CPU Package", evidence.toolTip())
            self.assertIn("GPU Hot Spot", evidence.toolTip())
            self.window.temperatures.pop()
            self.window._update_source_boxes()
            self.assertIn("неповна", evidence.text())
            self.assertIn("gpu", evidence.toolTip())
            box.setCurrentIndex(box.findData("cpu"))
            self.assertIn("CPU Package", shell.fan_curve_source.text())
            self.assertNotIn("°C", shell.fan_curve_source.text())
            clock.return_value = 110
            shell.refresh_telemetry_freshness()
            self.assertIn("застар", evidence.text())
            self.assertNotIn("°C", evidence.text())
            send.assert_not_called()

    def test_curve_save_status_waits_for_matching_channel_and_curve(self):
        from unittest.mock import patch
        from protocol import make_curve_command
        shell = self.window.dashboard
        shell.set_connected(True, "COM5")
        shell.set_channel_mask(253)
        shell.open_fan(3)
        startup_reply = make_curve_command(3, self.window.curves[3])
        self.window.target_items[0].setPos(24, 24)
        self.assertIn("не збережено", shell.fan_curve_status.text())
        command = make_curve_command(3, self.window.curves[3])
        with patch.object(self.window, "send", return_value=True) as send:
            with patch.object(self.window, "port", object()):
                self.window.read_device_state()
            self.window.save_button.click()
            curve_commands = [call.args[0] for call in send.call_args_list
                              if call.args[0] in (command, "CURVE? 3")]
            self.assertEqual(curve_commands, ["CURVE? 3", command, "CURVE? 3"])
        self.window.handle_line("OK CURVE_SAVED")
        self.window.handle_line(command.replace("CURVE 3", "CURVE2 3"))
        self.window.handle_line(command.replace("CURVE 3", "CURVE 4"))
        self.assertIn("Очікуємо", shell.fan_curve_status.text())
        self.window.handle_line(startup_reply)
        self.assertIn("Очікуємо", shell.fan_curve_status.text())
        self.assertFalse(self.window.save_button.isEnabled())
        self.assertFalse(self.window.reread_curve_button.isEnabled())
        self.assertEqual(self.window.curves[3][0], (24, 24))
        self.window.handle_line(command)
        self.assertIn("крива збігається", shell.fan_curve_status.text())
        self.assertTrue(self.window.save_button.isEnabled())
        self.assertTrue(self.window.reread_curve_button.isEnabled())

    def test_curve_save_reports_mismatch_at_timeout_and_keeps_edits(self):
        from unittest.mock import patch
        from protocol import make_curve_command
        shell = self.window.dashboard
        shell.set_connected(True, "COM5")
        shell.open_fan(3)
        self.window.secondary_checkbox.setChecked(True)
        reply = make_curve_command(3, self.window.secondary_curves[3]).replace("CURVE", "CURVE2", 1)
        self.window.target_items[0].setPos(24, 24)
        with (
            patch.object(self.window, "send", return_value=True) as send,
            patch("main.QTimer.singleShot") as timeout,
        ):
            self.window.save_button.click()
        send.assert_any_call("CURVE2? 3")
        self.window.target_items[0].setPos(23, 23)
        self.window.handle_line(reply)
        self.assertIn("Очікуємо", shell.fan_curve_status.text())
        self.assertFalse(self.window.save_button.isEnabled())
        self.assertEqual(self.window.secondary_curves[3][0], (23, 23))

        timeout.assert_called_once()
        timeout.call_args.args[2]()
        self.assertIn("не збігається", shell.fan_curve_status.text())
        self.assertIn("запис не підтверджено", shell.fan_curve_status.text())
        self.assertEqual(self.window.secondary_curves[3][0], (23, 23))
        self.assertTrue(self.window.save_button.isEnabled())
        self.assertTrue(self.window.reread_curve_button.isEnabled())

    def test_gpio_esp_nvs_save_requires_readback_and_reboot(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        panel = self.window.dashboard.device_settings.gpio_dialog
        sent = []
        self.window.send = lambda command: sent.append(command) or True
        self.window.dashboard.set_connected(True, "COM9")
        panel.set_supported(True)
        self.assertEqual(sent[-1], "GPIO?")
        factory = {
            "PWM": "21 35 39 42 6 16 10 14",
            "TACH": "47 36 40 2 5 15 9 13",
            "ARGB": "48 37 41 1 4 7 46 12",
        }
        for kind, pins in factory.items():
            self.window.handle_line(f"GPIO {kind} {pins}")
        self.window.handle_line("GPIO_END REBOOT=0")
        self.assertTrue(panel._loaded)
        self.assertFalse(panel.reboot_required)
        target = panel.controls[("PWM", 1)]
        target.setCurrentIndex(target.findData(18))
        self.assertTrue(panel._dirty)
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.Yes):
            panel.save()
        self.assertEqual(sent[-1], "GPIO BEGIN")
        self.window.handle_line("OK GPIO_BEGIN")
        self.assertEqual(sent[-1], "GPIO PWM 1 18")
        self.window.handle_line("OK GPIO_PIN")
        self.assertEqual(sent[-1], "GPIO COMMIT")
        self.window.handle_line("OK GPIO_SAVED REBOOT_REQUIRED")
        self.assertEqual(sent[-1], "GPIO?")
        self.window.handle_line("GPIO PWM 18 35 39 42 6 16 10 14")
        self.window.handle_line("GPIO TACH " + factory["TACH"])
        self.window.handle_line("GPIO ARGB " + factory["ARGB"])
        self.window.handle_line("GPIO_END REBOOT=1")
        self.assertFalse(panel._dirty)
        self.assertTrue(panel.reboot_required)
        self.assertIn("Перезавантаж", panel.status.text())
        self.assertEqual(panel._saved["PWM"][0], 18)

    def test_gpio_role_reassignment_requires_reboot_and_independent_masks(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        shell = self.window.dashboard
        panel = shell.device_settings.gpio_dialog
        sent = []
        self.window.send = lambda command: sent.append(command) or True
        shell.set_connected(True, "COM9")
        shell.set_channel_mask(255)
        panel.set_supported(True, n16r8=True, prototype=True, roles=True)
        factory = {"PWM": [21,17,39,42,6,16,10,14],
                   "TACH": [47,11,40,2,5,15,9,13],
                   "ARGB": [48,18,41,1,4,7,8,12], "PC": [0,0]}

        def readback(pins, reboot):
            for kind, values in pins.items():
                panel.handle_line("GPIO " + kind + " " + " ".join(map(str, values)))
            panel.handle_line(f"GPIO_END REBOOT={reboot}")

        readback(factory, 0)
        self.assertTrue(panel._loaded)
        pwr, sense = panel.pc_pin_controls
        self.assertFalse(pwr.model().item(pwr.findData(14)).isEnabled())
        pwm = panel.controls["PWM",8]
        tach = panel.controls["TACH",8]
        pwm.setCurrentIndex(pwm.findData(0))
        self.assertEqual(tach.currentData(),0)
        self.assertTrue(pwr.model().item(pwr.findData(14)).isEnabled())
        pwr.setCurrentIndex(pwr.findData(14))
        sense.setCurrentIndex(sense.findData(13))
        argb = panel.controls["ARGB",6]
        argb.setCurrentIndex(argb.findData(0))
        with patch.object(QMessageBox,"question",return_value=QMessageBox.StandardButton.Yes):
            panel.save()
        self.assertEqual(sent[-1],"GPIO BEGIN")
        panel.handle_line("OK GPIO_BEGIN")
        for expected in ("GPIO PWM 8 0","GPIO TACH 8 0","GPIO ARGB 6 0","GPIO PC 14 13"):
            self.assertEqual(sent[-1],expected)
            panel.handle_line("OK GPIO_PIN")
        self.assertEqual(sent[-1],"GPIO COMMIT")
        panel.handle_line("OK GPIO_SAVED REBOOT_REQUIRED")
        self.assertEqual(sent[-1],"GPIO?")
        saved = {key:list(values) for key,values in factory.items()}
        saved["PWM"][7]=saved["TACH"][7]=saved["ARGB"][5]=0
        saved["PC"]=[14,13]
        readback(saved,1)
        self.assertTrue(panel.reboot_required)
        self.assertEqual(panel._saved,saved)
        self.assertEqual(panel.pc_saved_pins.text(), "GPIO14 / GPIO13")
        self.assertNotEqual(panel.pc_pwr_pin.text(), "GPIO14")
        self.assertTrue(shell.is_channel_available(8))  # active map unchanged
        self.assertTrue(shell.is_argb_available(6))
        shell.set_channel_mask(127,223)
        self.assertFalse(shell.is_channel_available(8))
        self.assertTrue(shell.is_argb_available(8))
        self.assertTrue(shell.is_channel_available(6))
        self.assertFalse(shell.is_argb_available(6))
        self.assertFalse(shell.device_settings.power_buttons["FAN",8].isEnabled())
        self.assertTrue(shell.device_settings.power_buttons["ARGB",8].isEnabled())
        self.assertTrue(shell.device_settings.power_buttons["FAN",6].isEnabled())
        self.assertFalse(shell.device_settings.power_buttons["ARGB",6].isEnabled())
        self.window.handle_line("FW VERSION=13 SERIAL=8 PC_POWER=1 PC_PWR_GPIO=14 PC_SENSE_GPIO=13 NTC_NVS=1 DS18B20_NVS=1 FANMASK=127 ARGBMASK=223 CHMASK=95")
        sensor = shell.hardware_sensor
        self.window.handle_line("DS18B20 PIN=0 PINS=0,7,38 ADC=0,7")
        self.assertGreaterEqual(sensor.ds_gpio.findData(7),0)
        self.assertEqual(sensor.ds_gpio.findData(14),-1)
        self.assertGreaterEqual(sensor.ntc_gpio.findData(7),0)

    def test_v62_pc_gpio_respects_confirmed_sensor_pins(self):
        from unittest.mock import patch
        shell = self.window.dashboard
        panel = shell.device_settings.gpio_dialog
        sensor = shell.hardware_sensor
        with patch.object(self.window, "send", return_value=True) as sent:
            shell.set_connected(True, "COM9")
            panel.set_supported(True, n16r8=True, prototype=True, roles=True)
            sensor.set_ds_supported(True)
            sensor.set_ntc_supported(True)
            # FAN8 and ARGB6 have already been released and rebooted.
            for kind, values in (
                ("PWM", "21 17 39 42 6 16 10 0"),
                ("TACH", "47 11 40 2 5 15 9 0"),
                ("ARGB", "48 18 41 1 4 0 8 12"),
                ("PC", "0 0"),
            ):
                panel.handle_line(f"GPIO {kind} {values}")
            panel.handle_line("GPIO_END REBOOT=0")
            pwr, sense = panel.pc_pin_controls
            self.assertTrue(pwr.model().item(pwr.findData(7)).isEnabled())
            pwr.setCurrentIndex(pwr.findData(7))
            sense.setCurrentIndex(sense.findData(13))
            # Sensor readback arrives after the PC draft was made.
            self.window.handle_line("DS18B20 PIN=7 PINS=0,7,13,14,38 ADC=0,7,13,14")
            self.window.handle_line("NTC PIN=14 R25=10000 BETA=3950 RPULL=10000 MV=3300")
            for box in (pwr, sense):
                self.assertFalse(box.model().item(box.findData(7)).isEnabled())
                self.assertFalse(box.model().item(box.findData(14)).isEnabled())
            self.assertEqual(pwr.currentData(), 7)
            sent.reset_mock()
            panel.save()
            sent.assert_not_called()
            self.assertIn("DS18B20", panel.status.text())
            # An unsaved selection in the sensor editor cannot release a pin.
            sensor.ds_gpio.setCurrentIndex(sensor.ds_gpio.findData(0))
            self.assertFalse(pwr.model().item(pwr.findData(7)).isEnabled())
            # Only confirmed readback releases the occupied pin.
            self.window.handle_line("DS18B20 PIN=0 PINS=0,7,13,38 ADC=0,7,13,14")
            self.assertTrue(pwr.model().item(pwr.findData(7)).isEnabled())
            self.assertFalse(pwr.model().item(pwr.findData(14)).isEnabled())
            self.window.handle_line("NTC PIN=0 R25=10000 BETA=3950 RPULL=10000 MV=3300")
            self.assertTrue(pwr.model().item(pwr.findData(14)).isEnabled())
            shell.set_connected(False)
            self.assertFalse(panel._sensor_pins)
            self.assertEqual(panel.pc_saved_pins.text(), "—")

    def test_uart_gpio_candidates_follow_firmware_capability(self):
        from unittest.mock import patch
        panel=self.window.dashboard.device_settings.gpio_dialog
        with patch.object(self.window,"send",return_value=True):
            panel.set_connected(True)
            panel.set_supported(True, n16r8=True, prototype=True, roles=True)
            pwm=panel.controls["PWM",1]
            pwr,sense=panel.pc_pin_controls
            self.assertFalse(pwm.model().item(pwm.findData(43)).isEnabled())
            self.assertFalse(sense.model().item(sense.findData(44)).isEnabled())
            self.assertEqual(pwr.findData(43),-1)
            panel.set_connected(False)
            panel.set_connected(True)
            panel.set_supported(True,n16r8=True,prototype=True,roles=True,uart_free=True)
            panel.handle_line("GPIO PWM 21 17 39 42 6 16 10 14")
            panel.handle_line("GPIO TACH 47 11 40 2 5 15 9 13")
            panel.handle_line("GPIO ARGB 48 18 41 1 4 7 8 12")
            panel.handle_line("GPIO PC 38 44")
            panel.handle_line("GPIO_END REBOOT=0")
            self.assertTrue(pwm.model().item(pwm.findData(43)).isEnabled())
            self.assertEqual(pwr.currentData(),38)
            self.assertEqual(sense.currentData(),44)
            panel._observe_sensor_pin("DS18B20",43)
            self.assertFalse(sense.model().item(sense.findData(43)).isEnabled())
            panel.set_connected(False)
            panel.set_connected(True)
            panel.set_supported(True,n16r8=True,prototype=True,roles=True)
            self.assertFalse(pwm.model().item(pwm.findData(43)).isEnabled())
            self.assertFalse(sense.model().item(sense.findData(44)).isEnabled())
            panel.set_connected(False)

    def test_n16r8_gpio_factory_uses_active_rerouted_pinmap(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        panel = self.window.dashboard.device_settings.gpio_dialog
        self.window.send = lambda _command: True
        self.window.dashboard.set_connected(True, "COM9")
        panel.set_supported(True, n16r8=True)
        panel.handle_line("GPIO PWM 21 11 39 42 6 16 10 14")
        panel.handle_line("GPIO TACH 47 8 40 2 5 15 9 13")
        panel.handle_line("GPIO ARGB 48 17 41 1 4 7 46 12")
        panel.handle_line("GPIO_END REBOOT=0")
        self.assertTrue(panel._loaded)
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.Yes):
            panel.factory()
        self.assertEqual(panel._expected["PWM"][1], 11)
        self.assertEqual(panel._expected["TACH"][1], 8)
        self.assertEqual(panel._expected["ARGB"][1], 17)

    def test_prototype_gpio_factory_uses_confirmed_pinmap(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        panel = self.window.dashboard.device_settings.gpio_dialog
        self.window.send = lambda _command: True
        self.window.dashboard.set_connected(True, "COM9")
        panel.set_supported(True, n16r8=True, prototype=True)
        panel.handle_line("GPIO PWM 21 17 39 42 6 16 10 14")
        panel.handle_line("GPIO TACH 47 11 40 2 5 15 9 13")
        panel.handle_line("GPIO ARGB 48 18 41 1 4 7 8 12")
        panel.handle_line("GPIO_END REBOOT=0")
        self.assertTrue(panel._loaded)
        self.assertFalse(panel.controls[("ARGB", 7)].model().item(
            panel.controls[("ARGB", 7)].findData(46)).isEnabled())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            panel.factory()
        self.assertEqual(panel._expected["PWM"][1], 17)
        self.assertEqual(panel._expected["TACH"][1], 11)
        self.assertEqual(panel._expected["ARGB"][1], 18)
        self.assertEqual(panel._expected["ARGB"][6], 8)

    def test_flash_only_needs_explicit_button_not_bench_popup(self):
        from unittest.mock import Mock, patch
        from PySide6.QtWidgets import QMessageBox
        shell = self.window.dashboard
        panel = shell.maintenance_panel
        self.assertFalse(hasattr(panel, "isolated_bench"))
        self.assertIn("Прошити", panel.flash_button.text())
        self.assertNotIn("СТЕНД", panel.status.text())
        panel.firmware_path = "verified-firmware.bin"
        panel.selected_sha256 = "test-sha"
        port = self.window.port = Mock(port="COM77", is_lan=False, is_open=True)
        port.close.side_effect = lambda: setattr(port, "is_open", False)

        def check_released_before_start():
            port.close.assert_called_once()
            self.assertFalse(port.is_open)
            self.assertIsNone(self.window.port)

        with (
            patch("maintenance_ui.inspect_flash_image", return_value=("test-sha", 2048, "0x10000")),
            patch("maintenance_ui.FlashWorker") as worker,
            patch.object(panel, "worker", None),  # The intercepted worker never emits finished.
            patch.object(QMessageBox, "warning") as warning,
            patch.object(QMessageBox, "question") as question,
        ):
            # A verified running PC blocks the write without a popup or COM release.
            shell.current_pc_state = "on"
            panel.flash_button.click()
            self.assertIn("заблоковано", panel.status.text())
            worker.assert_not_called()
            port.close.assert_not_called()

            shell.current_pc_state = "unknown"
            worker.return_value.start.side_effect = check_released_before_start
            panel.flash_button.click()
            worker.assert_called_once()
            worker.return_value.start.assert_called_once()
            warning.assert_not_called()
            question.assert_not_called()

    def test_github_update_panel_requires_explicit_update_action(self):
        shell = self.window.dashboard
        panel = shell.maintenance_panel.github_updates
        self.assertIn("GitHub", panel.title())
        self.assertFalse(hasattr(panel, "windows_button"))
        from PySide6.QtWidgets import QPushButton
        texts = [b.text() for b in shell.maintenance_panel.findChildren(QPushButton)]
        self.assertFalse(any("Експорт історії" in text or "Windows EXE" in text for text in texts))
        self.assertFalse(panel.firmware_button.isEnabled())
        self.assertFalse(panel.page_button.isEnabled())
        self.assertFalse(panel.ota_download.isEnabled())
        self.assertFalse(shell.maintenance_panel.firmware_path)
        self.assertEqual(panel.latest_ota_button.text(),"Оновити OTA")
        self.assertEqual(panel.latest_usb_button.text(),"Оновити USB")
        from unittest.mock import patch
        with patch.object(shell.maintenance_panel,"_latest_preflight",side_effect=ValueError("not ready")), patch("maintenance_ui.LatestApplicationWorker") as worker:
            shell.maintenance_panel.start_latest("usb")
            worker.assert_not_called()

    def test_windows_sensor_helper_and_poll_interval_use_all_sources(self):
        from unittest.mock import patch
        from nwinfo_sensors import SENSOR_POLL_KEY
        shell=self.window.dashboard
        manager=shell.sensor_manager
        self.window.show()
        shell.show_page("service")
        shell.device_settings.select_tab("windows")
        self.app.processEvents()
        self.assertTrue(manager.isVisible())
        self.assertFalse(hasattr(manager,"checkboxes"))
        self.assertFalse(hasattr(shell,"_sensor_mapping_rows"))
        self.assertEqual(set(self.window.sensor_sampler.active_providers),
                         set(self.window.sensor_sampler.permitted_providers))
        with patch.object(self.window,"send") as send, patch.object(self.window,"refresh_temperatures") as refresh:
            manager.poll_interval.setCurrentIndex(manager.poll_interval.findData(500))
            self.assertEqual(self.window.temperature_timer.interval(),500)
            self.assertEqual(self.window.sensor_sampler._poll_interval_ms,500)
            self.assertEqual(int(self.window.settings.value(SENSOR_POLL_KEY)),500)
            manager.force_scan_button.click()
            refresh.assert_called_once()
            send.assert_not_called()
        self.window.set_sensor_poll_interval(2000)

    def test_global_profile_capture_uses_wire_state_without_writes(self):
        from unittest.mock import patch
        from collections import deque
        shell=self.window.dashboard
        op=shell.profile_operation
        selector=shell.global_fan_profiles
        shell.set_connected(True,"COM5")
        shell.set_channel_mask(1)
        with patch.object(self.window,"port",object()), patch.object(self.window,"send",return_value=True) as send:
            op.start(selector,"new","Тест")
            self.assertTrue(op.busy)
            self.assertEqual(send.call_args.args[0],"STATUS")
            replies={
                "STATUS":"CH 1 FAN=40% RPM=900 TEMP=450 MODE=auto SENSOR=ok TYPE=3 FAILSAFE=none",
                "CURVE? 1":"CURVE 1 25 25 35 35 50 55 65 80 80 100",
                "CURVE2? 1":"CURVE2 1 25 25 35 35 50 55 65 80 80 100",
                "CONFIG 1":"CONFIG 1 TYPE=3 PPR=2 CRIT=90 STALL=0 PID=0 DUAL=0 CALIBRATED=1",
            }
            for _ in range(8):
                if not op.busy:break
                op.observe(replies[send.call_args.args[0]])
                self.app.processEvents()
            self.assertFalse(op.busy)
            saved=selector._profiles["Тест"]
            self.assertEqual(saved["channels"][0]["mode"],"auto")
            self.assertEqual(saved["channels"][0]["curve"][0],[25,25])
            self.assertIsNone(saved["channels"][1])
            self.assertTrue(all(call.args[0] in replies for call in send.call_args_list))

    def test_global_fan_profile_applies_and_verifies_without_obsolete_dashboard_draft(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        from profiles import PRESETS
        shell=self.window.dashboard
        op=shell.profile_operation;selector=shell.global_fan_profiles
        shell.set_connected(True,"COM5");shell.set_channel_mask(1)
        curve="CURVE 1 25 25 35 35 50 55 65 80 80 100"
        status="CH 1 FAN=40% RPM=900 TEMP=450 MODE=auto SENSOR=ok TYPE=3 FAILSAFE=none"
        config="CONFIG 1 TYPE=3 PPR=2 CRIT=90 STALL=0 PID=0 DUAL=0 CALIBRATED=1"
        with patch.object(self.window,"port",object()), patch.object(self.window,"send",return_value=True) as send, patch.object(QMessageBox,"question",return_value=QMessageBox.StandardButton.Yes), patch.object(op,"schedule",side_effect=lambda delay,callback:callback()):
            self.assertFalse(hasattr(shell,"_sensor_mapping_drafts"))
            self.window._inline_source_drafts[1]="unsaved"
            op.start(selector,"apply","Balanced","builtin")
            for _ in range(24):
                if not op.busy:break
                cmd=send.call_args.args[0]
                if cmd.startswith("CURVE 1 "):
                    curve=cmd;reply="OK CURVE_SAVED"
                else:
                    reply={"STATUS":status,"CURVE? 1":curve,
                           "CURVE2? 1":"CURVE2 1 25 25 35 35 50 55 65 80 80 100",
                           "CONFIG 1":config}[cmd]
                op.observe(reply)
            self.assertFalse(op.busy)
            self.assertEqual(selector.current,("builtin","Balanced"))
            self.assertTrue(selector.combo.isEnabled())
            self.assertIn("підтверджено",selector.message.text())
            self.assertEqual(self.window.curves[1],list(PRESETS["Balanced"]))
            self.assertNotIn(1,self.window._inline_source_drafts)

    def test_compact_logical_group_tiles_and_case_artwork(self):
        from unittest.mock import patch
        shell=self.window.dashboard
        board=shell.fan_group_board
        case=shell.case_layout
        self.window.resize(1510,930)
        self.window.show()
        shell.show_page("fans")
        self.app.processEvents()
        self.assertTrue(board.header_title.isVisible())
        self.assertFalse(hasattr(board,"chip_panel"))
        with patch.object(self.window,"send") as send:
            board.begin()
            board.name.setText("Радіатор")
            shell.fan_channel_buttons[1].click()
            shell.fan_channel_buttons[3].click()
            board.finish()
            self.app.processEvents()
            tile=board.group_tiles[0]
            board.refresh()
            self.assertIs(board.group_tiles[0],tile)
            self.assertTrue(tile.isVisible())
            self.assertTrue(tile.isChecked())
            self.assertTrue(shell.fan_channel_buttons[1].isHidden())
            self.assertTrue(shell.fan_channel_buttons[3].isHidden())
            self.assertEqual(tile.name_label.text(),"Радіатор")
            self.assertEqual(len(board.display_tiles()),7)
            shell.show_page("argb")
            case.edit_group(1)
            self.app.processEvents()
            self.assertLessEqual(case.view.width(),610)
            self.assertLessEqual(case.view.height(),542)
            self.assertLessEqual(case.group_buttons[1].width(),215)
            self.assertFalse(shell.theme_button.icon().isNull())
            self.assertFalse(shell.refresh_ports_button.icon().isNull())
            self.window.resize(1080,760)
            self.app.processEvents()
            self.assertTrue(case._stacked)
            self.assertLessEqual(case.view.width(),610)
            send.assert_not_called()

    def test_fan_groups_are_created_directly_on_channel_tiles_without_writes(self):
        from unittest.mock import patch
        shell=self.window.dashboard
        board=shell.fan_group_board
        self.window.open_fan_groups()
        self.assertTrue(board.editing)
        with patch.object(self.window,"send",return_value=True) as send:
            board.name.setText("Радіатор")
            shell.fan_channel_buttons[1].click()
            shell.fan_channel_buttons[2].click()
            board.finish()
            self.assertEqual(board.model.groups[0].channels,(1,2))
            self.assertEqual(board.index,0)
            self.assertTrue(board.group_tiles[0].isChecked())
            self.assertTrue(shell.fan_channel_buttons[1].isHidden())
            self.assertTrue(shell.fan_channel_buttons[2].isHidden())
            self.assertTrue(shell.fan_curve_editor.isHidden())
            board.begin()
            self.assertTrue(board.group_tiles[0].isHidden())
            self.assertFalse(shell.fan_channel_buttons[1].isHidden())
            self.assertFalse(shell.fan_channel_buttons[1].isEnabled())
            board.name.setText("Корпус")
            shell.fan_channel_buttons[3].click()
            shell.fan_channel_buttons[4].click()
            board.finish()
            self.assertEqual([g.channels for g in board.model.groups],[(1,2),(3,4)])
            self.assertEqual(board.active_group().channels,(3,4))
            self.assertEqual(len(board.display_tiles()),6)
            board.group_tiles[0].click()
            self.assertEqual(board.active_group().channels,(1,2))
            self.assertTrue(board.group_tiles[0].isChecked())
            self.assertFalse(board.group_tiles[1].isChecked())
            board.group_tiles[1].click()
            self.assertEqual(board.active_group().channels,(3,4))
            board.points[1].setPos(45,45)
            self.assertEqual(board.draft()["points"][1],(45,45))
            send.assert_not_called()
            shell.fan_channel_buttons[5].click()
            self.assertEqual(board.index,-1)
            self.assertEqual(self.window.current_fan,5)
            send.assert_not_called()
            shell.open_fan(2)
            self.assertEqual(board.active_group().channels,(1,2))
            board.begin(0)
            self.assertFalse(shell.fan_channel_buttons[1].isHidden())
            self.assertTrue(shell.fan_channel_buttons[1].isChecked())
            board.cancel()
            self.assertTrue(shell.fan_channel_buttons[1].isHidden())
            self.assertTrue(board.group_tiles[0].isChecked())
            send.assert_not_called()

    def test_only_primary_curve_controls_are_visible(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        shell = self.window.dashboard
        shell.set_connected(True, "COM5")
        shell.set_channel_mask(255)
        shell.show_page("fans")
        self.window.show()
        shell.advanced_fan_toggle.setChecked(True)
        self.app.processEvents()
        for widget in (self.window.secondary_checkbox, self.window.dual_checkbox,
                       self.window.secondary_source_box):
            self.assertTrue(widget.isHidden())
        self.assertFalse(self.window._active_curve_key()[1])
        ch = self.window.current_fan
        with patch.object(self.window, "send", return_value=True) as send:
            self.window.handle_line(f"CONFIG {ch} TYPE=3 PPR=2 CRIT=90 STALL=0 PID=0 DUAL=1")
            self.assertFalse(shell.single_curve_button.isHidden())
            send.assert_not_called()
            with patch.object(QMessageBox, "warning", return_value=QMessageBox.StandardButton.No):
                shell.single_curve_button.click()
            send.assert_not_called()
            with patch.object(QMessageBox, "warning", return_value=QMessageBox.StandardButton.Yes):
                shell.single_curve_button.click()
            send.assert_any_call(f"DUAL {ch} 0")
            send.assert_any_call(f"CONFIG {ch}")
            self.window.handle_line(f"CONFIG {ch} TYPE=3 PPR=2 CRIT=90 STALL=0 PID=0 DUAL=0")
            self.assertTrue(shell.single_curve_button.isHidden())

    def test_v57_argb_budget_only_edit_is_verified(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        shell = self.window.dashboard
        panel = shell.device_settings
        shell.set_connected(True, "COM5")
        shell.set_channel_mask(255)
        with patch.object(self.window, "send", return_value=True) as send:
            panel.set_version(13, 8)
            panel.handle_line("STRIPCFG CH=1 LEDS=30 REVERSE=0 BRIGHT=64")
            panel.handle_line("ARGBSTATUS LIMIT_MA=2000 REQUESTED_MA=320")
            self.assertTrue(panel.channel_tables["ARGB"].isAncestorOf(panel.rgb_budget))
            self.assertTrue(panel.rgb_box.isHidden())
            panel.rgb_budget.setValue(3000)
            panel.handle_line("ARGBSTATUS LIMIT_MA=2000 REQUESTED_MA=320")
            self.assertEqual(panel.rgb_budget.value(), 3000)
            send.reset_mock()
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                panel._save_channel_rows("ARGB")
            send.assert_called_once_with("ARGBCFG 1 30 0 3000 64")
            panel.handle_line("OK ARGBCFG_SAVED")
            panel.handle_line("STRIPCFG CH=1 LEDS=30 REVERSE=0 BRIGHT=64")
            panel.handle_line("ARGBSTATUS LIMIT_MA=3000 REQUESTED_MA=320")
            self.app.processEvents()
            self.assertIsNone(panel._row_batch_kind)
            self.assertEqual(panel._budget_current, 3000)
            self.assertIn("підтверджено", panel.channel_batch_status["ARGB"].text())

    def test_v57_settings_navigation_and_removed_duplicates(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QPushButton, QGroupBox
        shell = self.window.dashboard
        self.window.show()
        with patch.object(self.window, "send") as send:
            shell.show_page("esp32")
            panel = shell.device_settings
            self.assertIs(shell.service_workspace_tabs, panel.tabs)
            self.assertEqual(panel._tab_keys,
                ("windows", "firmware", "wifi", "mqtt", "gpio", "console", "charts"))
            self.assertTrue(panel.select_tab("windows"))
            self.app.processEvents()
            self.assertTrue(shell.sensor_manager.isVisible())
            self.assertTrue(self.window.sensor_table.isVisible())
            self.assertFalse(any("приховані канали" in b.text()
                for b in shell.settings_panel.findChildren(QPushButton)))
            self.assertTrue(panel.select_tab("firmware"))
            self.app.processEvents()
            self.assertTrue(shell.maintenance_panel.ota_dialog.isVisible())
            self.assertFalse(any("Резервні копії ПК" == b.title()
                for b in shell.maintenance_panel.findChildren(QGroupBox)))
            self.window.configure_mqtt()
            self.assertEqual(panel._tab_keys[panel.tabs.currentIndex()], "mqtt")
            self.assertTrue(panel.action_stack.currentWidget().isAncestorOf(panel.mqtt_save))
            self.window.configure_wifi()
            self.assertEqual(panel._tab_keys[panel.tabs.currentIndex()], "wifi")
            self.assertTrue(panel.action_stack.currentWidget().isAncestorOf(panel.wifi_save))
            shell.show_page("logs")
            self.assertEqual(panel._tab_keys[panel.tabs.currentIndex()], "console")
            self.assertFalse(shell.diagnostics_dialog.isVisible())
            send.assert_not_called()

    def test_v57_channel_headers_and_local_names(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QPushButton
        shell=self.window.dashboard
        panel=shell.device_settings
        with patch.object(self.window,"send") as send:
            shell.set_fan_installed_mask(253)
            shell.set_argb_installed_mask(251)
            self.assertIn("7 відображаються",panel.channel_header_counts["FAN"].text())
            self.assertIn("7 / 8 показано",panel.channel_header_counts["ARGB"].text())
            self.assertEqual(panel.argb_channel_checks[3].text(),"Приховано")
            self.assertEqual(panel.argb_channel_checks[1].text(),"Показано")
            panel.argb_channel_checks[3].setChecked(True)
            self.assertIn("8 / 8 показано",panel.channel_header_counts["ARGB"].text())
            self.assertEqual(panel.argb_channel_checks[3].text(),"Показано")
            for kind in ("FAN","ARGB"):
                self.assertFalse(any(b.text() in ("Усі","Жодного")
                    for b in panel.channel_cards[kind].findChildren(QPushButton)))
            panel.channel_name_fields["ARGB",2].setText("Передня підсвітка")
            panel.argb_names_save.click()
            self.assertEqual(shell.channel_names.names["ARGB",2],"Передня підсвітка")
            self.assertIn("збережено на ПК",panel.channel_batch_status["ARGB"].text())
            send.assert_not_called()

    def test_v57_network_cards_and_game_sync(self):
        from unittest.mock import patch
        import json
        from game_sync import KEY
        shell=self.window.dashboard
        panel=shell.device_settings
        service=self.window.game_sync
        service.timer.stop()
        self.window.show()
        shell.show_page("argb")
        shell.argb_workspace_tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertTrue(shell.sdk_host.isReadOnly())
        self.assertEqual(shell.sdk_host.text(),"127.0.0.1")
        self.assertTrue(shell.game_sync_panel.isVisible())
        self.window.resize(1920,1080)
        self.app.processEvents()
        grid=shell.rgb_network_grid
        self.assertEqual(grid.columns,2)
        self.assertIs(grid.grid.itemAtPosition(1,0).widget(),shell.game_sync_card)
        self.assertIsNone(grid.grid.itemAtPosition(1,1))
        with patch.object(self.window,"send",return_value=True) as send:
            shell.sdk_port.setValue(6751)
            shell.sdk_apply.click()
            self.assertEqual(self.window.openrgb_native.port,6751)
            self.assertEqual(int(self.window.settings.value("openRgbSdkPortV57")),6751)
            self.assertFalse(shell.native_checkbox.isChecked())
            with patch.object(self.window,"port",object()), \
                 patch.object(self.window,"led_counts",[30]*8), \
                 patch.object(self.window.openrgb_native,"start") as start, \
                 patch.object(self.window.openrgb_native,"stop") as stop:
                shell.native_checkbox.setChecked(True)
                start.assert_called_once_with([30]*8)
                self.assertIn("6751",shell.sdk_status.text())
                shell.sdk_port.setValue(6752)
                shell.sdk_apply.click()
                self.assertEqual(self.window.openrgb_native.port,6752)
                self.assertEqual(start.call_count,2)
                self.assertTrue(stop.called)
                shell.native_checkbox.setChecked(False)
            self.assertFalse(shell.ddp_indicator.isEnabled())
            panel.handle_line("WIFI_CONFIG ENABLED=1 CONNECTED=1 SSID_HEX=54657374 PASSWORD_SET=1 IP=192.168.1.10")
            self.assertTrue(shell.ddp_indicator.isChecked())
            self.assertIn("192.168.1.10",shell.ddp_status.text())
            panel.handle_line("WIFI_CONFIG ENABLED=0 CONNECTED=0 SSID_HEX=- PASSWORD_SET=0 IP=-")
            self.assertFalse(shell.ddp_indicator.isChecked())
            self.assertIn("вимкнено",shell.ddp_status.text())
            game=shell.game_sync_panel
            game.enabled.setChecked(True)
            game.adapter.setCurrentIndex(game.adapter.findData("process"))
            game.exe.setText("example.exe")
            game.group.setCurrentIndex(1)
            game.theme.setCurrentText("blue")
            game.apply_button.click()
            self.assertEqual(service.config["executable"],"example.exe")
            self.assertEqual(service.config["slot"],2)
            self.assertEqual(service.config["theme"],"blue")
            self.assertTrue(json.loads(str(self.window.settings.value(KEY)))["enabled"])
            self.assertTrue(game.isVisible())
            self.window.open_game_sync()
            self.assertEqual(shell.argb_workspace_tabs.currentIndex(),1)
            send.assert_not_called()

    def test_v57_application_rule_table_persistence_and_simulation(self):
        from unittest.mock import patch
        from application_profiles import AppRule, loads
        shell=self.window.dashboard
        panel=shell.application_profiles_panel
        self.window.show()
        shell.show_page("fans")
        shell.fan_control_tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual([panel.table.horizontalHeaderItem(i).text() for i in range(3)],
                         ["EXE", "Профіль", "Пріоритет"])
        with patch.object(self.window,"send") as send:
            panel.enabled.setChecked(True)
            panel.add_rule(AppRule("Game.EXE","Performance",80))
            panel.add_rule(AppRule("render.exe","Balanced",50))
            self.assertEqual(panel.table.rowCount(),2)
            panel.simulate_button.click()
            self.assertIn("game.exe → Performance",panel.status.text())
            self.assertFalse(loads(str(self.window.settings.value("appProfileRulesV1",""))))
            panel.save_button.click()
            saved=loads(str(self.window.settings.value("appProfileRulesV1")))
            self.assertEqual(saved,(AppRule("game.exe","Performance",80),AppRule("render.exe","Balanced",50)))
            panel.add_rule(AppRule("GAME.EXE","Silent",99))
            panel.save_button.click()
            self.assertIn("дублікати",panel.status.text())
            self.assertEqual(loads(str(self.window.settings.value("appProfileRulesV1"))),saved)
            panel.table.cellWidget(2,3).click()
            self.assertEqual(panel.table.rowCount(),2)
            panel.table.cellWidget(0,3).click()
            panel.save_button.click()
            self.assertEqual(loads(str(self.window.settings.value("appProfileRulesV1"))),(saved[1],))
            send.assert_not_called()

    def test_group_curve_refreshes_after_explicit_profile(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        from profiles import PRESETS
        shell=self.window.dashboard;board=shell.fan_group_board
        with patch.object(self.window,"send",return_value=True), patch.object(QMessageBox,"question",return_value=QMessageBox.StandardButton.Yes):
            shell.set_connected(True,"COM5")
            self.window.port=object()
            board.begin();board.name.setText("Група")
            shell.fan_channel_buttons[1].click();shell.fan_channel_buttons[3].click()
            board.finish()
            board.select(0)
            board.draft()["points"]=[(20,1),(40,10),(60,20),(80,30),(100,40)]
            board.draft()["dirty"]=True;board.draw_curve()
            self.assertTrue(self.window.apply_profile(profile_name="Balanced"))
            expected=list(PRESETS["Balanced"])
            self.assertEqual(board.draft()["points"],expected)
            self.assertEqual([round(p.pos().y()) for p in board.points],[p for _,p in expected])
            self.assertEqual(board.plot.viewRange()[0],self.window.curve_plot.viewRange()[0])
            self.assertEqual(board.plot.height(),self.window.curve_plot.height())
            for ch in (1,3):
                self.window._accept_curve_readback(ch,expected,secondary=False)
            self.assertEqual(board.draft()["points"],expected)
            self.window.port=None

    def test_v57_group_reading_rows_and_curve_footer(self):
        from unittest.mock import patch
        shell=self.window.dashboard
        board=shell.fan_group_board
        self.window.show()
        shell.show_page("fans")
        self.assertIs(shell.curve_footer.itemAt(0).widget(),shell.fan_curve_operating)
        self.assertEqual(shell.curve_footer.count(),1)
        self.assertFalse(hasattr(shell,"fan_curve_numeric"))
        with patch.object(self.window,"send",return_value=True) as send:
            shell.set_connected(True,"COM5")
            board.begin()
            board.name.setText("Тест")
            shell.fan_channel_buttons[1].click()
            shell.fan_channel_buttons[3].click()
            board.finish()
            for ch,pwm,rpm in ((1,35,1100),(3,65,1500)):
                self.window.handle_line(f"CH {ch} FAN={pwm}% RPM={rpm} TEMP=450 MODE=auto SENSOR=ok TYPE=3 FAULT=0")
            board.refresh_live()
            self.app.processEvents()
            row,rotor,rpm,pwm=board.reading_rows[1]
            self.assertFalse(row.isHidden())
            self.assertEqual(rpm.text(),"1100 RPM")
            self.assertEqual(pwm.text(),"35%")
            self.assertEqual(rotor.rpm,1100)
            self.assertTrue(board.reading_rows[2][0].isHidden())
            self.assertEqual(board.reading_rows[3][2].text(),"1500 RPM")
            with patch.object(shell,"_fan_telemetry_stale",return_value=True):
                board.refresh_live()
                self.assertEqual(rpm.text(),"— RPM")
                self.assertEqual(pwm.text(),"—%")
                self.assertEqual(rotor.rpm,0)
            shell.set_fan_installed_mask(251)
            board.refresh_live()
            self.assertTrue(board.reading_rows[3][0].isHidden())
            self.assertEqual(board.model.groups[0].channels,(1,3))
            send.assert_not_called()

    def test_v57_network_diagrams_use_readback_and_chart_card(self):
        from unittest.mock import patch
        shell=self.window.dashboard
        panel=shell.device_settings
        self.window.show()
        shell.show_page("esp32")
        with patch.object(self.window,"send",return_value=True) as send:
            panel.select_tab("wifi")
            self.app.processEvents()
            self.assertTrue(panel.wifi_diagram.isVisible())
            panel.handle_line("WIFI_CONFIG ENABLED=1 CONNECTED=1 SSID_HEX=54657374 PASSWORD_SET=1 IP=192.168.1.10")
            self.assertIn("Test",panel.wifi_diagram.details[1].text())
            self.assertIn("192.168.1.10",panel.wifi_diagram.details[1].text())
            panel.wifi_ssid.setText("unsaved")
            self.assertNotIn("unsaved",panel.wifi_diagram.details[1].text())
            panel.select_tab("mqtt")
            self.app.processEvents()
            self.assertTrue(panel.mqtt_diagram.isVisible())
            panel.handle_line("MQTT_CONFIG ENABLED=1 CONNECTED=1 HOST_HEX=6D7174742E6C6F63616C "
                "PORT=1883 USER_HEX=- AUTH=0 DISCOVERY=1 TEMP_ALLOW=0 STORAGE_OK=1 TOPIC=esp32fan/demo")
            self.assertIn("mqtt.local:1883",panel.mqtt_diagram.details[1].text())
            self.assertIn("Стан HA не перевірено",panel.mqtt_diagram.details[2].text())
            panel.set_connected(False)
            self.assertNotIn("192.168.1.10",panel.wifi_diagram.details[1].text())
            self.assertNotIn("mqtt.local",panel.mqtt_diagram.details[1].text())
            panel.select_tab("charts")
            self.app.processEvents()
            self.assertTrue(shell.sensor_chart_card.isVisible())
            self.assertTrue(shell.sensor_chart_card.isAncestorOf(self.window.sensor_charts))
            send.assert_not_called()

    def test_v57_firmware_and_console_layout(self):
        from unittest.mock import patch
        from PySide6.QtCore import QRect
        from PySide6.QtWidgets import QBoxLayout, QPushButton
        shell=self.window.dashboard
        panel=shell.maintenance_panel
        ota=panel.ota_dialog
        self.window.show()
        shell.show_page("esp32")
        shell.device_settings.select_tab("firmware")
        with patch.object(self.window,"send") as send:
            self.window.resize(1920,1080)
            self.app.processEvents()
            self.assertIn("Оновлення ESP32",panel.github_updates.title())
            self.assertTrue(panel.github_updates.latest_usb_button.isVisible())
            self.assertTrue(panel.github_updates.latest_ota_button.isVisible())
            self.assertFalse(panel.usb_card.isVisible())
            self.assertTrue(panel.advanced.isVisible())
            self.assertIs(panel.advanced.menu(),panel.advanced_menu)
            self.assertEqual(ota.port_label.text(),"8765")
            self.assertFalse(any(b.text()=="LAN…" for b in panel.findChildren(QPushButton)))
            actions=(ota.pair_button,ota.disable_button,ota.probe_button,
                     ota.download_button,ota.rollback,ota.upload,ota.choose_button,
                     panel.github_updates.firmware_button,panel.github_updates.ota_download,
                     panel.github_updates.page_button,panel.flash_button)
            self.assertTrue(all(not button.isVisible() for button in actions))
            panel._refresh_advanced_actions()
            mapped={button:action for action,button in panel._advanced_actions}
            self.assertIn(ota.pair_button,mapped)
            self.assertIn(ota.rollback,mapped)
            self.assertIn(panel.flash_button,mapped)
            self.assertFalse(mapped[panel.github_updates.firmware_button].isEnabled())
            with patch.object(panel,"busy",return_value=True):
                panel._refresh_advanced_actions()
                self.assertTrue(all(not action.isEnabled() for action,_ in panel._advanced_actions))
            panel._refresh_advanced_actions()
            shell.device_settings.select_tab("wifi")
            self.assertTrue(shell.device_settings.lan_settings_button.isVisible())
            shell.show_page("logs")
            self.window.log_text.setPlainText("Test")
            self.assertTrue(shell.console_clear_button.isVisible())
            shell.console_clear_button.click()
            self.assertEqual(self.window.log_text.toPlainText(),"")
            send.assert_not_called()

    def test_individual_fallback_range_write_and_readback(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        shell=self.window.dashboard
        panel=shell.device_settings
        shell.set_connected(True,"COM5")
        shell.set_channel_mask(255)
        with patch.object(self.window,"send",return_value=True) as send:
            panel.set_version(13,8)
            panel.set_fallback_supported(True)
            def read(ch,pwm):
                panel.on_fan_config(f"CONFIG {ch} TYPE=3 PPR=2 CRIT=90 STALL=0 FALLBACK={pwm}")
            for ch in range(1,9):read(ch,100)
            self.assertTrue(panel.channel_rows["FAN"][1]["fallback"].isEnabled())
            panel.channel_rows["FAN"][1]["fallback"].setValue(0)
            panel.channel_rows["FAN"][2]["fallback"].setValue(37)
            send.reset_mock()
            with patch.object(QMessageBox,"question",return_value=QMessageBox.StandardButton.Yes):
                panel._save_channel_rows("FAN")
            self.assertEqual(send.call_args.args,("FALLBACKCH 1 0",))
            panel.handle_line("OK FALLBACKCH_SAVED")
            self.assertEqual(send.call_args.args,("CONFIG 1",))
            read(1,0)
            self.app.processEvents()
            self.assertEqual(send.call_args.args,("FALLBACKCH 2 37",))
            panel.handle_line("OK FALLBACKCH_SAVED")
            read(2,37)
            self.app.processEvents()
            self.assertIsNone(panel._row_batch_kind)
            self.assertEqual(panel._fan_snapshot[1]["fallback"],0)
            self.assertEqual(panel._fan_snapshot[2]["fallback"],37)
            self.assertEqual(panel._fan_snapshot[3]["fallback"],100)
            self.assertIn("підтверджено",panel.channel_batch_status["FAN"].text())
            panel.set_fallback_supported(False)
            self.assertFalse(panel.channel_rows["FAN"][1]["fallback"].isEnabled())
            self.assertTrue(panel.channel_rows["FAN"][1]["ppr"].isEnabled())

    def test_manual_pwm_floors_for_two_pin_fan_are_independent_and_verified(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        shell=self.window.dashboard
        panel=shell.device_settings
        shell.set_connected(True,"COM5")
        shell.set_channel_mask(255)
        with patch.object(self.window,"send",return_value=True) as send:
            panel.set_version(13,8)
            panel.set_fan_floor_supported(True)
            def read(ch,start,run,e_start=0,e_run=0):
                panel.on_fan_config(f"CONFIG {ch} TYPE=2 PPR=2 CRIT=90 STALL=0 CALIBRATED=0 PWMSTART={start} PWMRUN={run} EFFECTIVE_START={e_start} EFFECTIVE_RUN={e_run} PID=0")
            for ch in range(1,9):read(ch,-1,-1)
            row=panel.channel_rows["FAN"][1]
            self.assertTrue(row["pwm_start"].isEnabled())
            self.assertTrue(row["pwm_run"].isEnabled())
            self.assertEqual(row["pwm_run"].value(),-1)
            row["pwm_start"].setValue(20)
            row["pwm_run"].setValue(35)
            send.reset_mock()
            with patch.object(QMessageBox,"question",return_value=QMessageBox.StandardButton.Yes):
                panel._save_channel_rows("FAN")
            send.assert_not_called()
            self.assertIn("нижчим",panel.channel_batch_status["FAN"].text())
            row["pwm_start"].setValue(40)
            row["pwm_run"].setValue(25)
            with patch.object(QMessageBox,"question",return_value=QMessageBox.StandardButton.Yes):
                panel._save_channel_rows("FAN")
            self.assertEqual(send.call_args.args,("FANFLOOR 1 40 25",))
            panel.handle_line("OK FANFLOOR_SAVED")
            self.assertEqual(send.call_args.args,("CONFIG 1",))
            read(1,40,25,40,25)
            self.app.processEvents()
            self.assertIsNone(panel._row_batch_kind)
            self.assertEqual(panel._fan_snapshot[1]["pwm_run"],25)
            self.assertEqual(panel._fan_snapshot[2]["pwm_run"],-1)
            self.assertIn("мін. 25%",panel.fan_calibration_status[1].text())
            row["pwm_start"].setValue(-1)
            row["pwm_run"].setValue(0)
            with patch.object(QMessageBox,"question",return_value=QMessageBox.StandardButton.Yes):
                panel._save_channel_rows("FAN")
            self.assertEqual(send.call_args.args,("FANFLOOR 1 AUTO 0",))
            panel.handle_line("OK FANFLOOR_SAVED")
            read(1,-1,0)
            self.app.processEvents()
            self.assertIsNone(panel._row_batch_kind)
            panel.set_fan_floor_supported(False)
            self.assertFalse(row["pwm_start"].isEnabled())
            self.assertFalse(row["pwm_run"].isEnabled())
            self.assertTrue(row["ppr"].isEnabled())

    def test_fan_tach_and_shared_parameters_live_in_one_full_height_table(self):
        from unittest.mock import patch
        shell=self.window.dashboard
        panel=shell.device_settings
        table=panel.channel_tables["FAN"]
        scroll=panel.channel_table_scrolls["FAN"]
        self.window.show()
        with patch.object(self.window,"send") as send:
            shell._open_device_tab("channels")
            for width in (1080,1510):
                self.window.resize(width,850)
                self.app.processEvents()
                scroll.fit_rows()
                self.app.processEvents()
                self.assertTrue(panel.fan_box.isHidden())
                self.assertTrue(panel.fan_pwm_box.isHidden())
                self.assertFalse(hasattr(panel,"fallback_box"))
                self.assertFalse(hasattr(shell,"fan_hardware_toggle"))
                self.assertEqual(set(panel.channel_rows["FAN"]),set(range(1,9)))
                for ch in range(1,9):
                    for widget in panel.channel_rows["FAN"][ch].values():
                        self.assertTrue(widget.isVisible())
                        self.assertTrue(table.isAncestorOf(widget))
                    editor=panel.channel_rows["FAN"][ch]["ppr"]
                    self.assertLessEqual(editor.mapTo(scroll.viewport(),editor.rect().bottomRight()).y(),
                                         scroll.viewport().height()-1)
                for widget in (panel.fan_pwm_frequency,panel.fan_pwm_save,panel.fan_pwm_refresh):
                    self.assertTrue(table.isAncestorOf(widget))
                    self.assertTrue(widget.isVisible())
                    self.assertLessEqual(widget.mapTo(scroll.viewport(),widget.rect().bottomRight()).y(),
                                         scroll.viewport().height()-1)
                self.assertEqual(scroll.verticalScrollBar().maximum(),0)
            shell.set_fan_installed_mask(1)
            self.assertTrue(panel.channel_rows["FAN"][8]["ppr"].isVisible())
            send.assert_not_called()
        panel.on_fan_config("CONFIG 8 TYPE=3 PPR=2 CRIT=90 STALL=0 CALIBRATED=1 START=30 RUN=20 PID=1")
        self.assertIn("Пуск 30%",panel.fan_calibration_status[8].text())
        self.assertIn("PID 1",panel.fan_calibration_status[8].text())

    def test_channel_selection_lives_only_in_settings(self):
        from unittest.mock import patch
        shell = self.window.dashboard
        panel = shell.device_settings
        shell._open_device_tab("channels")
        self.assertEqual(shell.fan_control_tabs.currentIndex(),2)
        self.assertTrue(shell.fan_control_tabs.currentWidget().isAncestorOf(panel.channel_page))
        with patch.object(self.window, "send", return_value=True) as send:
            field = panel.channel_name_fields["FAN", 5]
            field.setText("Передній")
            field.editingFinished.emit()
            self.assertEqual(shell.channel_names.names["FAN", 5], "Передній")
            self.assertIn("Передній", shell.case_layout.selection.itemText(4))
            self.assertIn("Передній", shell.fan_cards[5]["title"].accessibleName())
            panel.channel_checks[5].setChecked(False)
            self.assertFalse(shell.is_channel_installed(5))
            self.assertTrue(shell._fan_frames[5].isHidden())
            panel.channel_checks[5].setChecked(True)
            self.assertTrue(shell.is_channel_installed(5))
            send.assert_not_called()
        self.assertFalse(hasattr(shell, "installed_channels_button"))
        self.assertFalse(hasattr(shell.case_layout, "manage_channels"))
        self.assertFalse(hasattr(shell.case_layout, "hide_fan"))

    def test_autoconnect_remembers_confirmed_lan_and_com_without_version_reply(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from port_recovery import LAST_CONNECTION_KEY, PortIdentity, decode_last_connection
        window = self.window
        self.assertTrue(window.dashboard.auto_connect.isChecked())
        window.port = object()
        window._lan_target = ("192.168.1.23",)
        window._connection_unconfirmed = True
        window.heartbeat.ping(1)
        window.handle_line("PONG 123")
        self.assertEqual(decode_last_connection(window.settings.value(LAST_CONNECTION_KEY)), ("lan", "192.168.1.23"))
        self.assertIn("192.168.1.23", window.dashboard.auto_connect.toolTip())
        identity = PortIdentity("COM7", 0x303a, 0x1001, "ESP-123")
        window.recovery.identity = identity
        window._lan_target = None
        window._connection_unconfirmed = True
        window.heartbeat.ping(2)
        window.handle_line("PONG 124")
        self.assertEqual(decode_last_connection(window.settings.value(LAST_CONNECTION_KEY)), ("usb", identity))
        self.assertIn("COM7", window.dashboard.auto_connect.toolTip())

        window.port = None
        window._reconnect_armed = False
        ports = [
            SimpleNamespace(device="COM7", description="Other", vid=0x303a, pid=0x1001, serial_number="OTHER"),
            SimpleNamespace(device="COM9", description="ESP32", vid=0x303a, pid=0x1001, serial_number="ESP-123"),
        ]
        with patch("main.list_ports.comports", return_value=ports), patch.object(window, "connect_to_port", return_value=False) as connect:
            window.restore_last_connection()
            connect.assert_called_once_with("COM9", quiet=True)
            window.dashboard.auto_connect.setChecked(False)
            self.assertFalse(window._reconnect_armed)
            window._try_reconnect()
            window.restore_last_connection()
            connect.assert_called_once()

    def test_last_connection_restored_and_manual_disconnect_disarms_retry(self):
        from unittest.mock import patch
        from port_recovery import LAST_CONNECTION_KEY, encode_last_connection
        window = self.window
        window.settings.setValue(LAST_CONNECTION_KEY, encode_last_connection(ip="192.168.1.23"))
        with patch.object(window, "connect_to_lan", return_value=False) as connect:
            window.restore_last_connection()
            connect.assert_called_once_with("192.168.1.23", quiet=True)
            self.assertTrue(window._reconnect_armed)
            self.assertEqual(window.port_box.currentData(), "LAN")
            window.disconnect(manual=True)
            self.assertFalse(window._reconnect_armed)
            window._try_reconnect()
            connect.assert_called_once()
        self.assertTrue(window.settings.value(LAST_CONNECTION_KEY))

    def test_installed_channels_hide_and_restore_without_mutating_hardware(self):
        from unittest.mock import patch
        from pc_app.case_layout import INSTALLED_KEY
        shell = self.window.dashboard
        panel = shell.case_layout
        shell.show_page("case")
        panel.select_fan(2)
        panel.angle.setValue(137)
        panel.fans[2].setPos(390, 210)
        panel._toggle_member()
        panel.select_fan(1)
        panel._toggle_member()
        shell.open_fan(2)
        with patch.object(self.window, "send", return_value=True) as send:
            shell.set_installed_mask(253)
            self.assertTrue(shell._fan_frames[2].isHidden())
            self.assertNotIn(2, shell._fan_grid_visible)
            self.assertTrue(shell.fan_channel_buttons[2].isHidden())
            self.assertTrue(shell.argb_zone_tiles[2][0].isHidden())
            self.assertFalse(panel.fans[2].isVisible())
            self.assertTrue(panel.selection.view().isRowHidden(1))
            self.assertNotEqual(self.window.current_fan, 2)
            self.assertEqual(panel._visible_channels(), [1])
            self.assertEqual(panel._channels(), [2, 1])
            self.assertEqual(panel._effective_group()["channels"], [1])
            self.assertTrue(shell.diagnostics.table.isRowHidden(1))
            self.assertEqual(int(self.window.settings.value(INSTALLED_KEY)), 253)
            self.assertEqual(shell.hardware_channel_mask, 255)
            shell.set_channel_mask(0b11111011)
            self.assertEqual(shell.available_channel_mask, 249)
            shell.set_connected(False)
            self.assertEqual(shell.available_channel_mask, 253)
            self.assertTrue(shell._fan_frames[2].isHidden())
            shell.set_installed_mask(0)
            self.assertEqual(shell._fan_grid_visible, ())
            self.assertTrue(shell.fan_curve_editor.isHidden())
            self.assertTrue(shell.argb_scene_editor.isHidden())
            self.assertFalse(panel.selection.isEnabled())
            shell.set_installed_mask(255)
            self.assertFalse(shell._fan_frames[2].isHidden())
            self.assertFalse(shell.fan_channel_buttons[2].isHidden())
            self.assertTrue(panel.fans[2].isVisible())
            self.assertEqual(panel.data["positions"][1], [390, 210, 137])
            self.assertEqual(panel._visible_channels(), [2, 1])
            self.assertFalse(shell.diagnostics.table.isRowHidden(1))
            send.assert_not_called()

    def test_independent_fan_argb_visibility_and_case_membership(self):
        from unittest.mock import patch
        shell=self.window.dashboard
        case=shell.case_layout
        case.select_fan(2)
        case._toggle_member()
        with patch.object(self.window,"send") as send:
            shell.set_fan_installed_mask(253)
            self.assertTrue(shell.fan_channel_buttons[2].isHidden())
            self.assertFalse(shell.argb_zone_tiles[2][0].isHidden())
            self.assertEqual(case._visible_channels(),[2])
            self.assertTrue(case.fans[2].isVisible())
            shell.set_fan_installed_mask(255)
            shell.set_argb_installed_mask(253)
            self.assertFalse(shell.fan_channel_buttons[2].isHidden())
            self.assertTrue(shell.argb_zone_tiles[2][0].isHidden())
            self.assertEqual(case._channels(),[2])
            self.assertEqual(case._visible_channels(),[])
            self.assertTrue(case.fans[2].isVisible())
            self.assertTrue(shell.is_channel_available(2))
            self.assertFalse(shell.is_argb_available(2))
            self.assertNotIn(2,shell.argb_targets(True))
            send.assert_not_called()

    def test_channel_power_fan_hides_only_after_confirmed_safe_stop(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        shell=self.window.dashboard;panel=shell.device_settings
        shell.set_connected(True,"COM5")
        shell.set_channel_mask(255)
        with patch.object(self.window,"send",return_value=True) as send, patch.object(QMessageBox,"warning",return_value=QMessageBox.StandardButton.Yes):
            panel._toggle_channel_power("FAN",2)
            send.assert_any_call("FAN 2 0")
            self.assertTrue(shell.is_channel_installed(2))
            panel.observe_power_line("CH 2 FAN=100% RPM=1200 TEMP=450 MODE=manual SENSOR=stale TYPE=3 FAILSAFE=sensor")
            self.assertTrue(shell.is_channel_installed(2))
            panel.observe_power_line("CH 2 FAN=0% RPM=0 TEMP=450 MODE=manual SENSOR=ok TYPE=3 FAILSAFE=none")
            self.assertFalse(shell.is_channel_installed(2))
            self.assertTrue(shell.is_argb_installed(2))
            panel._toggle_channel_power("FAN",2)
            send.assert_any_call("AUTO 2")
            self.assertFalse(shell.is_channel_installed(2))
            panel.observe_power_line("CH 2 FAN=40% RPM=800 TEMP=450 MODE=auto SENSOR=ok TYPE=3 FAILSAFE=none")
            self.assertTrue(shell.is_channel_installed(2))

    def test_channel_power_argb_restores_verified_color(self):
        from unittest.mock import patch
        shell=self.window.dashboard;panel=shell.device_settings
        shell.set_connected(True,"COM5")
        shell.set_channel_mask(255)
        self.window.argb_state_supported=True;self.window.argb_rgb_supported=True
        def state(mode,rgb):
            panel.observe_power_line(f"ARGBZONE CH=2 MODE={mode} BRIGHT=100 LEDS=24 GROUP=0 RGB={rgb}")
            panel.observe_power_line("ARGBSTATE_END")
        with patch.object(self.window,"send",return_value=True) as send:
            panel._toggle_channel_power("ARGB",2)
            send.assert_called_once_with("ARGBSTATE?")
            state(1,"11,22,33")
            send.assert_any_call("OFF 2")
            self.assertTrue(shell.is_argb_installed(2))
            state(0,"0,0,0")
            self.assertFalse(shell.is_argb_installed(2))
            self.assertTrue(shell.is_channel_installed(2))
            panel._toggle_channel_power("ARGB",2)
            state(0,"0,0,0")
            send.assert_any_call("LED 2 11 22 33")
            send.assert_any_call("BRIGHT 2 100")
            self.assertFalse(shell.is_argb_installed(2))
            state(1,"11,22,33")
            self.assertTrue(shell.is_argb_installed(2))

    def test_channel_table_readback_and_batch_save_verify_each_channel(self):
        from unittest.mock import patch, call
        from PySide6.QtWidgets import QMessageBox
        shell=self.window.dashboard
        panel=shell.device_settings
        shell.set_connected(True,"COM5")
        panel.version=13
        panel.serial_version=8
        panel.sync_installed_channels(255,255,shell.channel_names)
        panel.on_fan_config("CONFIG 2 TYPE=3 PPR=2 CRIT=90 STALL=0")
        panel.on_fan_config("CONFIG 7 TYPE=3 PPR=2 CRIT=90 STALL=0")
        row=panel.channel_rows["FAN"][2]
        self.assertEqual(row["ppr"].value(),2)
        row["ppr"].setValue(4)
        panel.channel_rows["FAN"][7]["crit"].setValue(95)
        with patch.object(self.window,"send",return_value=True) as send, patch.object(QMessageBox,"question",return_value=QMessageBox.StandardButton.Yes):
            panel._save_channel_rows("FAN")
            send.assert_called_once_with("FANCFG 2 4 90 0")
            panel.handle_line("OK FANCFG_SAVED")
            send.assert_any_call("CONFIG 2")
            self.assertFalse(any(c.args[0].startswith("FANCFG 7") for c in send.call_args_list))
            panel.on_fan_config("CONFIG 2 TYPE=3 PPR=4 CRIT=90 STALL=0")
            self.app.processEvents()
            send.assert_any_call("FANCFG 7 2 95 0")
            panel.handle_line("OK FANCFG_SAVED")
            panel.on_fan_config("CONFIG 7 TYPE=3 PPR=2 CRIT=90 STALL=0")
            self.assertIsNone(panel._row_batch_kind)
            self.assertIn("зупинено",panel.channel_batch_status["FAN"].text())

    def test_brightness_widgets_show_percent_and_preserve_wire_value(self):
        from brightness_widgets import BrightnessSlider
        shell = self.window.dashboard
        full_scale = (shell.device_settings.rgb_brightness, shell.native_effects.brightness,
                      shell.audio_reactive.brightness, shell.reactive_argb.brightness,
                      shell.case_layout.bright)
        capped = (shell.studio.brightness, shell.temperature_argb.brightness[1])
        for widget in (*full_scale, *capped):
            self.assertIsInstance(widget, BrightnessSlider)
            self.assertEqual(widget.slider.minimum(), 0)
            self.assertEqual(widget.slider.maximum(), 100)
            widget.setValue(83)
            self.assertEqual(widget.value(), 83)
            self.assertTrue(widget.readout.text().endswith("%"))
            widget.slider.setValue(0)
            self.assertEqual(widget.value(), 0)
        for widgets, maximum in ((full_scale, 255), (capped, 255)):
            for widget in widgets:
                widget.slider.setValue(100)
                self.assertEqual(widget.value(), maximum)
                self.assertEqual(widget.readout.text(), "100%")

    def test_optional_peripherals_unavailable_without_firmware_capability(self):
        from unittest.mock import patch
        shell = self.window.dashboard
        gpio = shell.device_settings.gpio_dialog
        self.assertEqual(list(shell.nav), ["fans", "argb", "esp32"])
        self.assertNotIn("pc", shell.page_index)
        self.window.show()
        shell.show_page("pc")  # legacy route opens GPIO, never power buttons
        self.app.processEvents()
        self.assertEqual(shell.stack.currentIndex(), shell.page_index["esp32"])
        self.assertIs(shell.device_settings.tabs.currentWidget(), gpio)
        self.assertFalse(shell.pc_buttons["on"].isVisible())
        self.assertFalse(shell.pc_buttons["on"].isEnabled())
        shell.show_page("esp32")
        self.assertTrue(shell.device_settings.select_tab("gpio"))
        self.app.processEvents()
        self.assertIs(shell.device_settings.tabs.currentWidget(), gpio)
        self.assertNotIn("local", shell.device_settings._tab_keys)
        panel = shell.hardware_sensor
        self.assertTrue(gpio.isAncestorOf(panel.gpio_card))
        self.assertTrue(gpio.isAncestorOf(panel.ds_gpio))
        self.assertTrue(gpio.isAncestorOf(panel.ntc_gpio))
        self.assertTrue(panel.ds_gpio.isVisible())
        self.assertTrue(panel.ntc_gpio.isVisible())
        self.assertFalse(panel.ds_gpio.isEnabled())
        self.assertFalse(panel.ntc_gpio.isEnabled())
        self.assertFalse(shell.temperature_source_button.isEnabled())
        self.assertTrue(gpio.pc_pin_card.isVisible())
        with patch.object(self.window, "send", return_value=True) as send:
            with patch.object(self.window, "port", object()):
                self.window.read_device_state()
            send.assert_any_call("PC STATUS")
            self.assertFalse(any(call.args[0].startswith(("PC ON", "PC OFF", "PC FORCE", "HTEMP", "HTLIST"))
                                 for call in send.call_args_list))
        self.window.handle_line("FW VERSION=13 SERIAL=8 PC_POWER=0 PC_PWR_GPIO=-1 PC_SENSE_GPIO=-1 NTC_NVS=0 DS18B20_NVS=0 DS18B20=0")
        self.assertEqual(gpio.pc_pwr_pin.text(), "Не призначено")
        self.assertEqual(gpio.pc_sense_pin.text(), "Не призначено")
        self.assertIn("вимкнено", gpio.pc_pin_status.text())
        self.assertEqual(shell.current_pc_state, "disabled")
        self.assertFalse(shell.pc_buttons["on"].isEnabled())
        self.assertFalse(panel.ntc_supported)
        self.assertFalse(panel.available)
        self.assertFalse(shell.temperature_source_button.isEnabled())
        self.assertTrue(shell.device_settings.select_tab("local"))  # legacy alias
        self.app.processEvents()
        self.assertIs(shell.device_settings.tabs.currentWidget(), gpio)
        self.assertTrue(panel.ds_gpio.isVisible())

    def test_pc_power_pin_readback_and_state_gating(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        shell = self.window.dashboard
        gpio = shell.device_settings.gpio_dialog
        shell.set_connected(True, "COM7")
        with patch.object(self.window, "port", object()), \
                patch.object(self.window, "send", return_value=True) as send:
            self.window.handle_line("FW VERSION=13 SERIAL=8 PC_POWER=1 PC_PWR_GPIO=33 PC_SENSE_GPIO=34")
            self.assertEqual(gpio.pc_pwr_pin.text(), "GPIO33")
            self.assertEqual(gpio.pc_sense_pin.text(), "GPIO34")
            self.assertFalse(shell.pc_buttons["on"].isEnabled())
            self.window.handle_line("PC off BUSY=0")
            self.assertTrue(shell.pc_buttons["on"].isEnabled())
            self.assertFalse(shell.pc_buttons["off"].isEnabled())
            send.reset_mock()
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                self.window.pc_power_action("PC OFF")
                send.assert_not_called()
                self.window.pc_power_action("PC ON")
                send.assert_any_call("PC ON")
                self.assertFalse(shell.pc_buttons["on"].isEnabled())
                self.window.pc_power_action("PC ON")
                self.assertEqual(sum(c.args[0]=="PC ON" for c in send.call_args_list),1)
            self.window.handle_line("ERR PC unavailable")
            self.assertEqual(shell.current_pc_state,"disabled")
            self.assertFalse(shell.pc_buttons["on"].isEnabled())
        shell.set_connected(False)
        self.assertEqual(gpio.pc_pwr_pin.text(),"—")
        self.assertEqual(gpio.pc_sense_pin.text(),"—")

    def test_case_layout_identify_only_selected_available_channel(self):
        from unittest.mock import patch
        shell = self.window.dashboard
        panel = shell.case_layout
        shell.set_connected(True, "COM5")
        panel.select_fan(4)
        with patch.object(self.window, "port", object()), patch.object(self.window, "send", return_value=True) as send:
            panel.set_identify_supported(True)
            self.assertTrue(panel.identify_button.isEnabled())
            self.assertEqual(panel.identify_button.text(),"Блимнути ARGB 04")
            panel.identify_button.click()
            self.assertFalse(panel.identify_button.isEnabled())
            panel._identify()
            send.assert_called_once_with("IDENTIFY 4")
            self.assertIsNone(panel._identify_started)
            self.window.handle_line("OK IDENTIFY CH=3")
            self.assertIsNone(panel._identify_started)
            self.window.handle_line("OK IDENTIFY CH=4")
            self.assertEqual(panel._identify_channel,4)
            self.assertTrue(panel._identify_on)
            with patch("case_layout_ui.time.monotonic",return_value=panel._identify_started+.3):
                panel._tick_identify()
                self.assertFalse(panel._identify_on)
            with patch("case_layout_ui.time.monotonic",return_value=panel._identify_started+.6):
                panel._tick_identify()
                self.assertTrue(panel._identify_on)
            self.assertIn("підтвердив", panel.status.text())
            self.assertIn("підтвердив", panel.identify_status.text())
            self.assertFalse(panel.identify_status.isHidden())
            panel.set_mask(0xf7)
            self.assertIsNone(panel._identify_channel)
            self.assertFalse(panel.identify_button.isEnabled())
            panel._identify()
            send.assert_called_once_with("IDENTIFY 4")
            panel.set_mask(255)
            self.assertTrue(panel.identify_button.isEnabled())
            panel.identify_button.click()
            with patch("case_layout_ui.time.monotonic",return_value=panel._identify_requested+3.1):
                panel._tick_identify()
            self.assertIsNone(panel._identify_channel)
            self.assertTrue(panel.identify_button.isEnabled())
            self.assertIn("немає підтвердження",panel.identify_status.text())
            self.assertEqual(send.call_count,2)

    def test_case_first_led_calibration_and_physical_fan_size(self):
        from unittest.mock import patch
        panel=self.window.dashboard.case_layout
        self.window.dashboard.set_connected(True,"COM5")
        panel.select_fan(4)
        with patch.object(self.window,"port",object()),patch.object(self.window,"send",return_value=True) as send:
            panel.set_identify_supported(True)
            self.assertFalse(panel.calibration_button.isEnabled())
            panel.set_calibration_supported(True)
            self.assertTrue(panel.calibration_button.isEnabled())
            panel.calibration_button.click()
            send.assert_called_once_with("LEDCAL 4 1")
            self.assertFalse(panel._identify_on)
            self.window.handle_line("OK LEDCAL CH=3 ON=1")
            self.assertFalse(panel._identify_on)
            self.window.handle_line("OK LEDCAL CH=4 ON=1")
            self.assertTrue(panel._identify_on)
            self.assertFalse(panel.identify_button.isEnabled())
            panel.select_fan(5)
            panel.calibration_button.click()
            self.assertEqual(send.call_args.args[0],"LEDCAL 4 0")
            self.window.handle_line("OK LEDCAL CH=4 ON=0")
            self.assertIsNone(panel._identify_channel)
            panel.calibration_button.click()
            self.window.handle_line("OK LEDCAL CH=5 ON=1")
            with patch("case_layout_ui.time.monotonic",return_value=panel._identify_started+60.1):panel._tick_identify()
            self.assertIsNone(panel._identify_channel)
            send.reset_mock()
            panel.select_fan(4)
            panel.fan_size.setCurrentIndex(panel.fan_size.findData(120))
            before=panel.fans[4].boundingRect().width()
            panel.fan_size.setCurrentIndex(panel.fan_size.findData(140))
            self.assertAlmostEqual(panel.fans[4].boundingRect().width()/before,140/120)
            self.assertEqual(panel.fans[4].diameter,140)
            self.assertTrue(panel.scene.sceneRect().contains(panel.fans[4].sceneBoundingRect()))
            send.assert_not_called()

    def test_v28_workspace_health_and_local_curve_readout(self):
        from unittest.mock import patch
        shell = self.window.dashboard
        shell.show_page("fans")
        self.assertFalse(shell.workspace_health.isHidden())
        self.assertIn("не підключено", shell.workspace_health_title.text())
        shell.show_page("overview")
        self.assertTrue(shell.workspace_health.isHidden())
        shell.show_page("argb")
        self.assertFalse(shell.workspace_health.isHidden())
        with patch.object(self.window, "send") as send:
            readout = self.window.curve_readout
            readout.show_at(55, 65)
            self.assertEqual(readout.toPlainText(), "55°C · 65% PWM")
            self.assertTrue(readout.isVisible())
            readout.hide()
            self.assertFalse(readout.isVisible())
            send.assert_not_called()

    def test_v28_case_order_excludes_unavailable_channels_without_losing_draft(self):
        from unittest.mock import patch
        shell = self.window.dashboard
        case = shell.case_layout
        with patch.object(self.window, "send") as send:
            for ch in (3, 1, 2):
                case.select_fan(ch)
                case._toggle_member()
            self.assertEqual(case._visible_channels(), [3, 1, 2])
            case.select_fan(1)
            self.assertEqual(case.order.currentRow(), 1)
            case._move_order(-1)
            self.assertEqual(case._channels(), [1, 3, 2])
            case.set_mask(251)
            self.assertEqual(case._channels(), [1, 3, 2])
            self.assertEqual(case._visible_channels(), [1, 2])
            self.assertEqual(case._effective_group()["channels"], [1, 2])
            self.assertTrue(case.order.item(1).isHidden())
            case.set_mask(255)
            self.assertEqual(case._visible_channels(), [1, 3, 2])
            self.assertFalse(case.order.item(1).isHidden())
            case.direction.setChecked(True)
            self.assertEqual(case._display_order, [1, 3, 2])
            shell.apply_dashboard_theme("light", persist=False)
            self.assertFalse(case.backdrop.dark)
            shell.apply_dashboard_theme("dark", persist=False)
            self.assertTrue(case.backdrop.dark)
            send.assert_not_called()

    def test_v28_case_rows_group_chips_and_rotation_are_local(self):
        from unittest.mock import patch
        shell=self.window.dashboard
        case=shell.case_layout
        shell.show_page("case")
        with patch.object(self.window,"send") as send:
            for ch in (3,1,2):
                case.select_fan(ch)
                case._toggle_member()
            case.set_mask(253)  # ARGB 2 hidden by hardware, but membership retained.
            case._order_action(1,-1,1)
            self.assertEqual(case._channels(),[1,3,2])
            case._order_action(3,0,1)
            self.assertEqual(case._channels(),[1,2])
            case._order_action(2,0,1)
            self.assertEqual(case._channels(),[1,2])
            case.set_mask(255)
            case.select_fan(1)
            case.angle_slider.setValue(135)
            self.assertEqual(case.angle.value(),135)
            self.assertEqual(case.data["positions"][0][2],135)
            self.assertEqual(case.selected_ring._angle,135)
            case.new_group_button.click()
            self.assertEqual(case.slot,2)
            case.group_name.setText("Корпус")
            case.group_name.editingFinished.emit()
            self.assertEqual(case.group_buttons[2].text(),"Корпус")
            case.group_buttons[1].click()
            self.assertEqual(case.slot,1)
            self.assertEqual(case._channels(),[1,2])
            send.assert_not_called()

    def test_v33_lighting_context_has_single_editor_and_no_implicit_commands(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QPushButton
        shell=self.window.dashboard
        case=shell.case_layout
        self.window.resize(1510,900)
        self.window.show()
        shell.show_page("argb")
        self.app.processEvents()
        self.assertNotIn("case",shell.nav)
        self.assertEqual(shell.page_index["case"],shell.page_index["argb"])
        self.assertEqual(shell.page_index["sensors"],shell.page_index["service"])
        self.assertTrue(case.isVisible())
        self.assertTrue(case.isAncestorOf(shell.argb_scene_editor))
        self.assertTrue(case.group_editor.isHidden())
        self.assertTrue(case.order_card.isHidden())
        self.assertFalse(shell.argb_zone_map.isVisible())
        self.assertTrue(case.appearance.isHidden())
        self.assertTrue(case.snap.isHidden())
        self.assertTrue(case.route.isHidden())
        self.assertFalse(case.selected_ring.isVisible())
        self.assertTrue(shell.argb_draft_rotor.isVisible())
        with patch.object(self.window,"send") as send:
            case.select_fan(4)
            self.assertEqual(shell.zone_box.currentData(),4)
            self.assertEqual(self.window.current_fan,1)
            shell.scene_box.setCurrentText("Gradient")
            case.group_buttons[1].click()
            self.assertTrue(case.group_editor.isVisible())
            self.assertTrue(case.order_card.isVisible())
            self.assertFalse(shell.argb_scene_editor.isVisible())
            self.assertFalse(shell.argb_draft_rotor.isVisible())
            self.assertTrue(case.selected_ring.isVisible())
            self.assertTrue(case.group_buttons[1].isChecked())
            case.select_fan(6)
            self.assertEqual(shell.zone_box.currentData(),6)
            self.assertTrue(shell.argb_scene_editor.isVisible())
            self.assertTrue(case.group_editor.isHidden())
            self.assertTrue(case.order_card.isHidden())
            self.assertFalse(case.group_buttons[1].isChecked())
            case.select_fan(4)
            self.assertEqual(shell.scene_box.currentText(),"Gradient")
            case.group_buttons[1].click()
            shell.set_argb_installed_mask(253)
            self.assertTrue(case.group_editor_active)
            case.return_to_channel.click()
            self.assertFalse(case.group_editor_active)
            case.select_fan(2)  # FAN installed; ARGB hidden.
            self.assertEqual(shell.zone_box.currentData(),2)
            self.assertTrue(shell.argb_unavailable.isVisible())
            self.assertTrue(shell.argb_scene_editor.isHidden())
            self.assertFalse(shell.argb_draft_rotor.isVisible())
            shell.set_argb_installed_mask(255)
            self.assertEqual(case.selected,2)
            self.assertTrue(shell.argb_scene_editor.isVisible())
            self.assertFalse(shell.argb_unavailable.isVisible())
            self.assertTrue(shell.argb_draft_rotor.isVisible())
            self.assertFalse(case.selected_ring.isVisible())
            send.assert_not_called()
        captions=[b.text() for b in shell.findChildren(QPushButton)]
        self.assertNotIn("Скинути позиції",captions)
        self.assertNotIn("Усі → Авто",captions)
        self.window.resize(1080,760)
        self.app.processEvents()
        self.assertTrue(case._stacked)
        self.assertEqual(shell.stack.currentWidget().horizontalScrollBar().maximum(),0)

    def test_physical_case_views_share_geometry_and_do_not_write(self):
        from unittest.mock import patch
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QMessageBox
        from pc_app.case_geometry import CaseGeometry, KEY as PHYSICAL_KEY
        shell=self.window.dashboard
        panel=shell.case_layout
        shell.show_page("argb")
        self.window.resize(1510,930);self.window.show()
        self.app.processEvents()
        panel.select_fan(3)
        old=[list(p) for p in panel.data["positions"]]
        with patch.object(self.window,"send") as send:
            for mode in ("iso","front","top","side"):
                panel.projection_choice.setCurrentIndex(panel.projection_choice.findData(mode))
                self.app.processEvents()
                self.assertIs(panel.view_stack.currentWidget(),panel.physical_canvas)
                self.assertEqual(panel.physical_canvas.mode,mode)
                self.assertFalse(panel.physical_canvas.grab().isNull())
            controls=panel.geometry_controls
            controls.plane.setCurrentIndex(controls.plane.findData("front"))
            controls.air.setCurrentIndex(controls.air.findData("in"))
            controls.coords[1].setValue(100);controls.coords[2].setValue(220)
            controls.coords[2].editingFinished.emit()
            model=panel.physical_geometry
            self.assertEqual(model.fan(3)["xyz"][1:],[100,220])
            self.assertFalse(controls.coords[0].isEnabled())
            panel.projection_choice.setCurrentIndex(panel.projection_choice.findData("top"))
            self.assertEqual(model.fan(3)["xyz"][1:],[100,220])
            self.assertEqual(panel.data["positions"],old)
            stored=CaseGeometry.loads(str(self.window.settings.value(PHYSICAL_KEY)),panel.fan_sizes)
            self.assertEqual(stored.fan(3),model.fan(3))
            panel.projection_choice.setCurrentIndex(panel.projection_choice.findData("xy"))
            self.assertIs(panel.view_stack.currentWidget(),panel.view)
            self.assertTrue(controls.isHidden())
            with patch.object(QMessageBox,"question",return_value=QMessageBox.StandardButton.Yes):
                panel.copy_physical_xy.click()
            self.assertEqual(panel.data["positions"][2][:2],model.legacy_xy(3))
            self.assertEqual(panel.data["positions"][2][2],old[2][2])
            self.assertEqual(model.fan(3)["xyz"][1:],[100,220])
            send.assert_not_called()

    def test_detailed_case_artwork_reuses_cache_without_changing_layout(self):
        from unittest.mock import patch
        shell=self.window.dashboard;panel=shell.case_layout
        shell.show_page("argb");self.window.resize(1510,930);self.window.show()
        panel.set_installed_masks(255,255);panel.select_fan(1)
        panel.projection_choice.setCurrentIndex(panel.projection_choice.findData("iso"))
        self.app.processEvents()
        canvas=panel.physical_canvas
        with patch.object(self.window,"send") as send:
            before=panel.physical_geometry.dumps()
            for mode in ("iso","side","front","top"):
                panel.projection_choice.setCurrentIndex(panel.projection_choice.findData(mode))
                self.app.processEvents()
                image=canvas.grab()
                self.assertFalse(image.isNull())
                self.assertIsNotNone(canvas._art_cache)
                key=canvas._art_cache_key;cached=canvas._art_cache
                canvas.grab()
                self.assertEqual(canvas._art_cache_key,key)
                self.assertIs(canvas._art_cache,cached)
                self.assertEqual(len(canvas._hits),8)
            self.assertEqual(before,panel.physical_geometry.dumps())
            send.assert_not_called()

    def test_cpu_and_argb_bar_have_independent_3d_controls(self):
        from unittest.mock import patch
        from pc_app.case_geometry import CaseGeometry, KEY as PHYSICAL_KEY
        shell=self.window.dashboard;panel=shell.case_layout
        shell.show_page("argb");self.window.resize(1510,930);self.window.show()
        panel.set_installed_masks(255,255)
        panel.projection_choice.setCurrentIndex(panel.projection_choice.findData("iso"))
        panel.select_fan(3)
        self.app.processEvents()
        controls=panel.geometry_controls;model=panel.physical_geometry
        old_xy=[list(p) for p in panel.data["positions"]]
        with patch.object(self.window,"send") as send:
            controls.plane.setCurrentIndex(controls.plane.findData("cpu"))
            self.assertEqual(model.fan(3)["plane"],"cpu")
            self.assertTrue(all(s.isEnabled() for s in controls.coords))
            self.assertFalse(controls.rotation_row.isHidden())
            for spin,value in zip(controls.coords,[150,100,200]):spin.setValue(value)
            controls.coords[2].editingFinished.emit()
            self.assertEqual(model.fan(3)["xyz"],[150,100,200])
            for spin,value in zip(controls.rotation,[0,0,90]):spin.setValue(value)
            controls.rotation[2].editingFinished.emit()
            self.assertEqual(model.fan(3)["rotation"],[0,0,90])
            controls.argb_kind.setCurrentIndex(controls.argb_kind.findData("strip"))
            self.assertEqual(controls.object_kind,"strip")
            self.assertFalse(controls.size_row.isHidden())
            controls.strip_length.setValue(270)
            controls.strip_length.editingFinished.emit()
            self.assertEqual(model.strip(3)["size"],[270,12,5])
            self.assertEqual(controls.strip_length.minimum(),1)
            self.assertEqual(controls.strip_length.maximum(),1000)
            for spin,value in zip(controls.coords,[220,70,100]):spin.setValue(value)
            controls.coords[2].editingFinished.emit()
            self.assertEqual(model.strip(3)["xyz"],[220,70,100])
            self.assertEqual(model.fan(3)["xyz"],[150,100,200])
            for mode in ("iso","front","top","side"):
                panel.projection_choice.setCurrentIndex(panel.projection_choice.findData(mode))
                self.app.processEvents()
                self.assertFalse(panel.physical_canvas.grab().isNull())
                self.assertIn((3,"fan"),[(ch,kind) for ch,kind,_ in panel.physical_canvas._hits])
                self.assertIn((3,"strip"),[(ch,kind) for ch,kind,_ in panel.physical_canvas._hits])
            controls.select_object("fan")
            self.assertEqual([s.value() for s in controls.coords],[150,100,200])
            controls.select_object("strip")
            self.assertEqual([s.value() for s in controls.coords],[220,70,100])
            self.assertEqual(panel.data["positions"],old_xy)
            stored=CaseGeometry.loads(str(self.window.settings.value(PHYSICAL_KEY)),panel.fan_sizes)
            self.assertEqual(stored.dumps(),model.dumps())
            panel.set_installed_masks(251,255)
            self.assertEqual(controls.object_kind,"strip")
            panel.set_installed_masks(255,255)
            controls.argb_kind.setCurrentIndex(controls.argb_kind.findData("ring"))
            self.assertIsNone(model.strip(3))
            self.assertEqual(controls.object_kind,"fan")
            self.assertEqual(model.fan(3)["xyz"],[150,100,200])
            send.assert_not_called()

    def test_case_layout_drag_rotation_and_group_draft_do_not_write(self):
        from unittest.mock import patch
        shell=self.window.dashboard
        panel=shell.case_layout
        shell.show_page("case")
        with patch.object(self.window,"send",return_value=True) as send:
            panel.select_fan(2)
            panel.fans[2].setPos(390,210)
            panel.angle.setValue(135)
            panel._toggle_member()
            panel.select_fan(1)
            panel._toggle_member()
            self.assertEqual(panel._channels(),[2,1])
            self.assertEqual(panel.data["positions"][1],[390,210,135])
            send.assert_not_called()
            panel.set_mask(255)
            panel.set_supported(True)
            self.window.port=object()
            panel._apply(False)
            self.assertTrue(send.call_args.args[0].startswith("FXGROUP SET 1 "))
            self.assertEqual(send.call_args.args[0].split()[-7],"135")
            self.window.port=None
            panel.set_supported(False)

    def test_group_effect_catalog_has_one_visible_selector_and_custom_editor(self):
        from unittest.mock import patch
        from case_layout import GROUP_PRESETS
        panel=self.window.dashboard.case_layout
        with patch.object(self.window,"send",return_value=True) as send:
            panel.edit_group(1)
            self.assertTrue(panel.manual_effect_panel.isHidden())
            group=panel._current()
            initial=(group["layout"],group["mode"])
            panel._activate_effect_choice(panel.effect_preset.findData(0))
            self.assertFalse(panel.manual_effect_panel.isHidden())
            self.assertEqual(initial,(group["layout"],group["mode"]))
            panel.layout.setCurrentIndex(15)
            panel.effect.setCurrentIndex(5)
            self.assertEqual((group["layout"],group["mode"]),(15,6))
            self.assertEqual(panel.effect_preset.currentData(),0)
            panel._load()
            self.assertFalse(panel.manual_effect_panel.isHidden())
            preset=next(i for i,(_,l,m) in enumerate(GROUP_PRESETS,1) if (l,m)==(12,2))
            panel._activate_effect_choice(panel.effect_preset.findData(preset))
            self.assertEqual((group["layout"],group["mode"]),(12,2))
            self.assertTrue(panel.manual_effect_panel.isHidden())
            self.assertTrue(panel.gap.isHidden())
            self.assertEqual(panel.effect_preset.currentData(),preset)
            panel._load()
            self.assertTrue(panel.manual_effect_panel.isHidden())
            send.assert_not_called()

    def test_argb_group_buttons_explain_missing_members_and_enable_after_add(self):
        panel=self.window.dashboard.case_layout
        panel.edit_group(1)
        panel._order([]);panel._changed()
        panel.set_installed_masks(255,255);panel.set_mask(255)
        self.window.port=object()
        try:
            panel.set_supported(True,24,30)
            self.assertFalse(panel.apply.isEnabled())
            self.assertFalse(panel.save.isEnabled())
            self.assertIn("Додай хоча б один",panel.action_hint.text())
            panel.select_fan(1,activate=False);panel._toggle_member()
            self.assertTrue(panel.apply.isEnabled())
            self.assertTrue(panel.save.isEnabled())
            self.assertEqual(panel.action_hint.text(),"")
        finally:
            self.window.port=None;panel.set_supported(False)

    def test_new_group_pattern_and_layout_are_capability_gated(self):
        from unittest.mock import patch
        from case_layout import GROUP_PRESETS
        panel=self.window.dashboard.case_layout
        panel.edit_group(1)
        with patch.object(self.window,"send",return_value=True) as send:
            panel.select_fan(1)
            if 1 not in panel._channels():panel._toggle_member()
            self.window.port=object()
            try:
                panel._select_preset(next(i for i,(_,l,m) in enumerate(GROUP_PRESETS,1) if (l,m)==(0,30)))
                panel.set_supported(True,24,18)
                self.assertFalse(panel.apply.isEnabled())
                self.assertIn("FXMAX",panel.action_hint.text())
                self.assertFalse(panel.effect.model().item(29).isEnabled())
                panel._apply(False)
                send.assert_not_called()
                panel._select_preset(next(i for i,(_,l,m) in enumerate(GROUP_PRESETS,1) if (l,m)==(24,22)))
                panel.set_supported(True,18,30)
                self.assertFalse(panel.apply.isEnabled())
                panel._apply(False)
                send.assert_not_called()
                panel.set_supported(True,24,30)
                self.assertTrue(panel.apply.isEnabled())
                panel._apply(False)
                self.assertTrue(send.call_args.args[0].startswith("FXGROUP SET 1 24 "))
            finally:
                self.window.port=None
                panel.set_supported(False)

    def test_spatial_group_presets_and_coordinate_verification(self):
        from unittest.mock import patch
        from case_layout import GROUP_PRESETS
        shell=self.window.dashboard
        panel=shell.case_layout
        shell.show_page("case")
        with patch.object(self.window,"send",return_value=True) as send:
            panel.select_fan(1)
            panel._toggle_member()
            panel.select_fan(2)
            panel._toggle_member()
            panel.fans[1].setPos(100,200)
            panel._select_preset(next(i for i,(_,l,m) in enumerate(GROUP_PRESETS,1) if (l,m)==(11,7)))
            self.assertEqual(panel._current()["layout"],11)
            self.assertEqual(panel._current()["mode"],7)
            self.assertFalse(panel.gap.isEnabled())
            send.assert_not_called()
            self.window.port=object()
            try:
                panel.set_supported(True)
                self.assertFalse(panel.apply.isEnabled())
                panel._apply(False)
                send.assert_not_called()
                panel.set_supported(True,18)
                self.assertTrue(panel.apply.isEnabled())
                panel._apply(True)
                self.assertEqual(list(map(int,send.call_args.args[0].split()[-16:])),
                                 [v for p in panel.data["positions"] for v in p[:2]])
                panel.handle_line("OK FXGROUP")
                g=panel._effective_group()
                angles=",".join(str(p[2]) for p in panel.data["positions"])
                wrong=[p[:2] for p in panel.data["positions"]];wrong[0][0]+=10
                line=(f"FXGROUP ID=1 ACTIVE=3 BOOT=0 LAYOUT=11 GAP={g['gap']} REVERSE={g['reverse']} "
                      f"MODE=7 SPEED={g['speed']} BRIGHT={g['bright']} DIR={g['direction']} "
                      f"R1={','.join(map(str,g['primary']))} R2={','.join(map(str,g['secondary']))} "
                      f"CHANNELS={','.join(map(str,g['channels']))} ANGLES={angles} XY=")
                panel.handle_line(line+",".join(str(v) for p in wrong for v in p))
                self.assertIsNone(panel.pending)
                self.assertIn("Readback",panel.status.text())
                self.assertFalse(any(c.args[0].startswith("FXGROUP SAVE") for c in send.call_args_list))
            finally:
                self.window.port=None
                panel.set_supported(False)

    def test_lan_dialog_connects_by_ip_only(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from PySide6.QtWidgets import QLineEdit
        from lan_control_ui import LanDialog
        dialog=LanDialog(self.window,self.window)
        self.addCleanup(dialog.close)
        self.assertEqual(dialog.findChildren(QLineEdit),[dialog.ip])
        dialog.ip.setText("192.168.1.9")
        with patch.object(self.window,"connect_to_lan",return_value=True) as connect:
            dialog.connect_lan()
            connect.assert_called_once_with("192.168.1.9")
        settings=LanDialog(self.window,self.window,settings_mode=True)
        self.addCleanup(settings.close)
        with patch.object(self.window,"send",return_value=True) as send:
            settings.set_enabled(True)
            send.assert_not_called()
            with patch.object(self.window,"port",SimpleNamespace(is_lan=False)):
                settings.set_enabled(True)
                self.assertEqual([call.args[0] for call in send.call_args_list],["LAN ON","LAN?"])
            settings.handle_line("LAN READY=1 ENABLED=1 AUTH=0 API=2 ACTIVE=0 IP=192.168.1.9 PORT=8766")
            self.assertEqual(settings.ip.text(),"192.168.1.9")
            self.assertIn("без ключа",settings.status.text())

    def test_latest_firmware_worker_checks_version_before_verified_download(self):
        from unittest.mock import patch
        from github_updates import Release
        from github_update_ui import LatestApplicationWorker
        release=Release("v2.0.0","",{})
        results=[]
        for current,allow_unknown,expected in (("v2.0.0",False,False),("v2.0.1",True,False),("v1.0.0",False,True),
                                               ("development",False,False),("",True,True),("development",True,True)):
            worker=LatestApplicationWorker(current,"temp/firmware.bin",allow_unknown=allow_unknown)
            worker.outcome.connect(lambda *args:results.append(args))
            with patch("github_update_ui.latest_release",return_value=release),patch("github_update_ui.download_release",return_value=("verified-sha",2048)) as download:
                worker.run()
                if expected:download.assert_called_once_with(release,"firmware","temp/firmware.bin",application=True)
                else:download.assert_not_called()
        self.assertEqual(results[2][2:],("verified-sha",2048))
        self.assertTrue(results[3][1])
        self.assertEqual(results[4][2:],("verified-sha",2048))
        self.assertEqual(results[5][2:],("verified-sha",2048))

    def test_latest_ota_worker_requires_fresh_compatible_network_challenge(self):
        from unittest.mock import patch
        from github_updates import FIRMWARE_TARGET, Release
        from github_update_ui import LatestApplicationWorker
        release=Release("v2.0.0","",{})
        for target,limit,error,downloads in ((FIRMWARE_TARGET,4096,False,True),
                                              ("wrong",4096,True,False),
                                              (FIRMWARE_TARGET,1024,True,True)):
            with self.subTest(target=target,limit=limit):
                results=[]
                worker=LatestApplicationWorker("","temp/firmware.bin",allow_unknown=True,ota_ip="192.168.1.230")
                worker.outcome.connect(lambda *args:results.append(args))
                with patch("github_update_ui.latest_release",return_value=release),patch("github_update_ui.probe_ota",return_value=("ab"*32,target,limit)) as probe,patch("github_update_ui.download_release",return_value=("verified-sha",2048)) as download:
                    worker.run()
                    probe.assert_called_once_with("192.168.1.230")
                    self.assertEqual(download.called,downloads)
                    self.assertEqual(bool(results[0][1]),error)
        worker=LatestApplicationWorker("","temp/firmware.bin",allow_unknown=True,ota_ip="192.168.1.230")
        with patch("github_update_ui.latest_release",return_value=release),patch("github_update_ui.probe_ota",side_effect=ValueError("offline")),patch("github_update_ui.download_release") as download:
            worker.run()
            download.assert_not_called()

    def test_legacy_firmware_without_release_allows_confirmed_application_update(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from github_updates import FIRMWARE_TARGET, Release
        from PySide6.QtWidgets import QMessageBox
        panel=self.window.dashboard.maintenance_panel
        port=SimpleNamespace(port="COM23",is_lan=False)
        with patch.object(self.window,"port",port), patch("maintenance_ui.unprotect",return_value="test-key"), patch.object(QMessageBox,"warning",return_value=QMessageBox.StandardButton.No) as confirm, patch("maintenance_ui.LatestApplicationWorker") as worker:
            panel.set_device_version({"VERSION":"13","SERIAL":"8"})
            # Exact legacy case: VERSION works but no serial OTA metadata.
            panel.ota_dialog.ip.setText("192.168.1.230")
            self.assertEqual(panel._latest_preflight("ota"),"192.168.1.230")
            with self.assertRaises(ValueError):panel._latest_preflight("usb")
            panel.handle_ota_line("OTA READY=1 ENABLED=1 TARGET="+FIRMWARE_TARGET+" IP=192.168.1.230 PORT=8765 ACTIVE=65536")
            self.assertTrue(panel.ota_supported)
            self.assertEqual(panel._latest_preflight("ota"),panel.ota_ip)
            self.assertEqual(panel._latest_preflight("usb"),"COM23")
            panel.github_updates._checked(Release("v1.0.28","",{}),"")
            self.assertIn("реліз не повідомлено",panel.github_updates.status.text())
            panel.start_latest("ota")
            self.assertIn("відкат",confirm.call_args.args[2]);worker.assert_not_called()
            panel.ota_target="wrong"
            with self.assertRaises(ValueError):panel._latest_preflight("ota")
            panel.ota_target=FIRMWARE_TARGET
            panel.ota_dialog.ip.setText("192.168.1.231")
            with self.assertRaises(ValueError):panel._latest_preflight("ota")
            panel.ota_dialog.ip.setText(panel.ota_ip)
            with patch.object(self.window.dashboard,"current_pc_state","on"):
                with self.assertRaises(ValueError):panel._latest_preflight("ota")
            panel.clear_device()
            self.assertEqual(panel.device_api_version,0)
            with self.assertRaises(ValueError):panel._latest_preflight("ota")

    def test_usb_update_requests_fresh_slot_before_confirmation(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        panel=self.window.dashboard.maintenance_panel
        port=SimpleNamespace(port="COM23",is_lan=False)
        reply="OTA READY=1 ENABLED=1 TARGET=FANARGB-OTA-V1:N16R8-PROTO2-DC IP=192.168.1.230 PORT=8765 ACTIVE=65536"
        with patch.object(self.window,"port",port), patch.object(self.window,"send",return_value=True) as send, patch.object(QMessageBox,"warning",return_value=QMessageBox.StandardButton.No) as confirm:
            panel.set_device_version({"VERSION":"13","SERIAL":"8"})
            self.assertIsNone(panel.ota_active_offset)
            panel.start_latest("usb")
            send.assert_called_once_with("OTA?");confirm.assert_not_called()
            self.assertTrue(panel.busy())
            self.window.handle_line(reply)
            self.app.processEvents()
            confirm.assert_called_once()
            self.assertEqual(panel.ota_active_offset,65536)
            self.assertFalse(panel.busy())
            # Even a populated cache must not start flashing before fresh evidence.
            confirm.reset_mock();panel.start_latest("usb");confirm.assert_not_called()
            self.window.handle_line(reply.replace("PROTO2-DC","PROTO2-LOCKED"))
            self.app.processEvents();confirm.assert_not_called()
            self.assertIn("TARGET=",panel.status.text())
            panel.start_latest("usb")
            panel._cancel_usb_probe("USB: timeout")
            self.window.handle_line(reply);self.app.processEvents()
            confirm.assert_not_called();self.assertFalse(panel.busy())
            panel.start_latest("usb");panel.clear_device()
            self.window.handle_line(reply);self.app.processEvents()
            confirm.assert_not_called();self.assertFalse(panel.busy())

    def test_ota_finished_without_result_releases_controls(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        panel=self.window.dashboard.maintenance_panel
        dialog=panel.ota_dialog
        for result in (None,(False,"Connection reset"),(True,"UPDATE_ACCEPTED")):
            worker=SimpleNamespace(result=result,isRunning=lambda:False,deleteLater=lambda:None)
            panel.worker=dialog._active_worker=worker
            dialog._worker_kind="write"
            controls=(dialog.upload,dialog.rollback,dialog.pair_button,dialog.disable_button,
                      dialog.probe_button,dialog.download_button,panel.flash_button)
            for button in controls:button.setEnabled(False)
            dialog.status.setText("OTA: перевірка і передавання…")
            dialog._worker_finished()
            self.assertIsNone(panel.worker)
            self.assertIsNone(dialog._active_worker)
            self.assertTrue(all(button.isEnabled() for button in controls))
            self.assertFalse(panel.busy())
            self.assertTrue(panel.github_updates.latest_ota_button.isEnabled())
            if result is None or not result[0]:
                self.assertIn("VERSION?",dialog.status.text())
            else:self.assertEqual(dialog.status.text(),"UPDATE_ACCEPTED")
        worker=SimpleNamespace(result=None,isRunning=lambda:True,deleteLater=lambda:None)
        panel.worker=dialog._active_worker=worker;dialog._worker_kind="write"
        dialog.upload.setEnabled(False)
        dialog._worker_finished()
        self.assertIs(panel.worker,worker)
        self.assertFalse(dialog.upload.isEnabled())
        worker.isRunning=lambda:False
        dialog._worker_finished()
        self.assertTrue(dialog.upload.isEnabled())

    def test_ota_status_is_logged_in_embedded_panel(self):
        from unittest.mock import patch
        panel = self.window.dashboard.maintenance_panel
        self.assertTrue(panel.ota_dialog.embedded)
        response = "OTA READY=1 ENABLED=0 TARGET=FANARGB-OTA-V1:N16R8-PROTO2-DC IP=192.168.1.9 PORT=8765 ACTIVE=65536"
        with patch.object(self.window, "log") as log:
            self.window.handle_line(response)
            log.assert_any_call(response)
        self.assertEqual(panel.ota_active_offset, 65536)

    def test_ota_dialog_prepares_without_manual_key_and_stores_only_after_ack(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from PySide6.QtWidgets import QLineEdit, QMessageBox
        from ota_credentials import SETTING
        panel = self.window.dashboard.maintenance_panel
        settings = self.window.settings
        key = "12" * 32
        protected = "encrypted-by-windows"
        with patch.object(self.window, "send", return_value=True) as send, \
             patch("lan_ota_ui.secrets.token_hex", return_value=key), \
             patch("lan_ota_ui.protect", return_value=protected), \
             patch("lan_ota_ui.unprotect", return_value=key):
            panel.open_ota()
            dialog = panel.ota_dialog
            self.assertEqual(dialog.findChildren(QLineEdit), [dialog.ip])
            send.assert_not_called()
            dialog.provision()
            send.assert_not_called()  # USB is mandatory for provisioning
            with patch.object(self.window, "port", SimpleNamespace(is_lan=False)):
                dialog.provision()
                send.assert_called_once_with("OTA KEY " + key)
                self.assertFalse(settings.value(SETTING, ""))
                self.assertFalse(dialog.upload.isEnabled())
                self.assertFalse(panel.flash_button.isEnabled())
                with patch("maintenance_ui.FlashWorker") as flash_worker:
                    panel.flash()
                    flash_worker.assert_not_called()
                self.window.handle_line("OK OTA_KEY")
                send.assert_any_call("OTA?")
                self.assertEqual(settings.value(SETTING), protected)
                self.assertTrue(dialog.upload.isEnabled())
                self.assertTrue(panel.flash_button.isEnabled())
                self.window.handle_line("OTA READY=1 ENABLED=1 TARGET=FANARGB-OTA-V1:N16R8-R2-DC IP=192.168.1.9 PORT=8765 ACTIVE=65536")
            self.assertEqual(dialog.ip.text(), "192.168.1.9")
            self.assertFalse(any(key in str(settings.value(k)) for k in settings.allKeys()))
            dialog.path = "firmware.bin"
            with patch.object(QMessageBox, "warning", return_value=QMessageBox.StandardButton.Yes), \
                 patch("lan_ota_ui.OtaWorker") as worker:
                dialog.start(False)
                worker.assert_called_once_with("192.168.1.9", key, "firmware.bin", panel)
                worker.return_value.start.assert_called_once()
                panel.worker = None
                dialog._ota_finished(True, "OK")
            with patch.object(self.window, "port", SimpleNamespace(is_lan=False)):
                dialog.disable()
                self.assertEqual(settings.value(SETTING), protected)
                self.window.handle_line("OK OTA_KEY")
            self.assertFalse(settings.value(SETTING, ""))
            dialog.reject()

    def test_safe_pid_autotune_requires_verified_esp_reply(self):
        from main import time
        from protocol import parse_status
        from PySide6.QtWidgets import QMessageBox
        from unittest.mock import patch

        from unittest.mock import Mock
        self.window.pid_tune_supported = True
        self.window.port = Mock()
        sent = []
        self.window.send = lambda command: sent.append(command) or True
        self.window.dashboard.set_connected(True, "COM7")
        dialog = self.window.pid_tune_dialog = __import__(
            "pid_autotune_ui").PidAutotuneDialog(self.window, self.window)
        dialog.show_for_channel(1)
        self.assertEqual(sent[-1], "PIDGAINS? 1")
        self.window.handle_line("PIDGAINS CH=1 KP=30 KI=3 KD=4")
        self.assertEqual(dialog.current, (30, 3, 4))

        start = time.time() - 45
        series = [
            (0, 40, 1000, 45), (5, 40, 1000, 45),
            (10, 40, 1010, 45), (15, 40, 1005, 45),
            (20, 60, 1080, 45), (25, 60, 1230, 45),
            (30, 60, 1450, 45), (35, 60, 1600, 45),
            (40, 60, 1602, 45), (45, 60, 1598, 45),
        ]
        self.window.history[1].extend(
            (start + t, pwm, rpm, temp) for t, pwm, rpm, temp in series
        )
        self.window.fan_status[1] = parse_status(
            "CH 1 FAN=60% RPM=1600 TEMP=450 MODE=auto SENSOR=ok TYPE=3 FAULT=0"
        )
        dialog.analyze()
        self.assertIsNotNone(dialog.recommendation)
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.Yes):
            dialog.apply()
        self.assertTrue(sent[-1].startswith("PIDGAINS 1 "))
        self.window.handle_line("OK PIDGAINS_SAVED")
        self.assertEqual(sent[-1], "PIDGAINS? 1")
        kp, ki, kd = dialog.recommendation.gains
        self.window.handle_line(f"PIDGAINS CH=1 KP={kp} KI={ki} KD={kd}")
        self.assertEqual(dialog.current, (kp, ki, kd))
        self.assertIn("підтвердив", dialog.status.text())
        dialog.hide()

    def test_predictive_cooling_nvs_readback(self):
        panel = self.window.dashboard.device_settings.assist_dialog
        sent = []
        self.window.send = lambda msg: sent.append(msg) or True
        self.window.dashboard.set_connected(True, "COM5")
        panel.set_supported(True)
        self.assertEqual(sent[-1], "ASSIST?")
        line = ("ASSIST ENABLE=0 CPU_START=65 CPU_FULL=160 GPU_START=100 "
                "GPU_FULL=300 BOOST=15 BIAS=5 MAP=0:3,0:3,0:3,0:3,0:3,0:3,0:3,0:3")
        self.window.handle_line(line)
        self.assertIsNotNone(panel._saved)
        self.assertFalse(panel._busy)
        self.assertEqual(panel._saved.roles, (0,) * 8)
        panel.enabled.setChecked(True)
        panel.roles[0].setCurrentIndex(1)
        from PySide6.QtWidgets import QMessageBox
        from unittest.mock import patch
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.Yes):
            panel.save()
        self.assertTrue(sent[-1].startswith("ASSIST SET 1"))
        self.window.handle_line("OK ASSIST_SAVED")
        self.assertEqual(sent[-1], "ASSIST?")
        self.window.handle_line(line.replace("ENABLE=0", "ENABLE=1").
                                replace("MAP=0:3", "MAP=1:3", 1))
        self.assertFalse(panel._busy)
        self.assertEqual(panel._saved.roles[0], 1)
        self.assertTrue(panel._saved.enabled)

    def test_temperature_argb_esp_readback_save_and_reload(self):
        shell = self.window.dashboard
        panel = shell.temperature_argb
        sent = []
        self.window.send = lambda command: sent.append(command) or True
        shell.set_connected(True, "COM9")
        panel.set_version(8)
        self.assertEqual(sent[-1], "TARGB? 1")
        self.window.handle_line(
            "TARGB CH=1 SOURCE_HEX=6E77696E666F2F6370752F706B67 "
            "LOW=30 HIGH=85 BRIGHT=64 COUNT=0"
        )
        self.window.handle_line("TARGB_END CH=1")
        self.assertEqual(panel.configs[1].source, "nwinfo/cpu/pkg")
        self.assertEqual(sent[-1], "TARGB? 2")
        # Simulate completing the eight independent readback transactions.
        for ch in range(2, 9):
            self.window.handle_line(
                f"TARGB CH={ch} SOURCE_HEX=5F5F4F46465F5F "
                "LOW=30 HIGH=85 BRIGHT=64 COUNT=0"
            )
            self.window.handle_line(f"TARGB_END CH={ch}")
        self.assertTrue(panel.save_buttons[1].isEnabled() is False)
        panel.lows[1].setValue(35)
        self.assertIn(1, panel._dirty)
        panel.save_zone(1)
        self.assertEqual(sent[-1], "TARGB BEGIN 1")
        self.window.handle_line("OK TARGB_BEGIN")
        self.assertTrue(sent[-1].startswith("TARGB SOURCE "))
        self.window.handle_line("OK TARGB_SOURCE")
        self.assertEqual(sent[-1], "TARGB RANGE 35 85 64")
        self.window.handle_line("OK TARGB_RANGE")
        self.assertEqual(sent[-1], "TARGB COMMIT")
        self.window.handle_line("OK TARGB_SAVED")
        self.assertEqual(sent[-1], "TARGB? 1")
        self.window.handle_line(
            "TARGB CH=1 SOURCE_HEX=6E77696E666F2F6370752F706B67 "
            "LOW=35 HIGH=85 BRIGHT=64 COUNT=0"
        )
        self.window.handle_line("TARGB_END CH=1")
        self.assertIn("підтвердив", panel.status.text())
        self.assertEqual(panel.configs[1].low_c, 35)
        self.assertNotIn(1, panel._dirty)

    def test_temperature_argb_reads_and_saves_only_selected_row(self):
        from unittest.mock import call, patch

        shell = self.window.dashboard
        panel = shell.temperature_argb
        shell.set_connected(True, "COM5")
        panel.supported = True
        shell.argb_channel_buttons[6].click()
        with patch.object(self.window, "send", return_value=True) as send:
            panel.refresh_button.click()
            self.assertEqual(send.call_args_list, [call("TARGB? 6")])
            shell.argb_channel_buttons[8].click()
            self.window.handle_line(
                "TARGB CH=6 SOURCE_HEX=5F5F4F46465F5F LOW=36 HIGH=85 BRIGHT=64 COUNT=0"
            )
            self.window.handle_line("TARGB_END CH=6")
            self.assertEqual(send.call_args_list, [call("TARGB? 6")])
            self.assertEqual(panel.lows[6].value(), 36)
            self.assertEqual(panel.lows[8].value(), 30)
            shell.argb_channel_buttons[6].click()
            panel.lows[6].setValue(37)
            shell.set_channel_mask(0b11011111)
            self.assertFalse(panel.refresh_button.isEnabled())
            self.assertFalse(panel.save_buttons[6].isEnabled())
            panel.refresh_selected()
            panel.save_zone(6)
            self.assertEqual(send.call_args_list, [call("TARGB? 6")])
            shell.set_channel_mask(0xFF)
            panel.save_buttons[6].click()
            self.assertEqual(send.call_args_list[-1], call("TARGB BEGIN 6"))

    def test_temperature_argb_global_run_survives_editor_selection(self):
        from unittest.mock import patch
        from temperature_argb import MAX_ALL, ZoneTemperatureConfig

        shell = self.window.dashboard
        panel = shell.temperature_argb
        shell.set_connected(True, "COM5")
        panel.supported = True
        for ch in (3, 8):
            panel._load_readback(ch, ZoneTemperatureConfig(source=MAX_ALL))
        shell.argb_channel_buttons[3].click()
        with (
            patch.object(self.window, "port", object()),
            patch.object(self.window, "led_counts", [10] * 8),
            patch.object(self.window, "queue_rgb", return_value=True) as queue,
        ):
            panel.start_button.click()
            self.assertEqual([entry.args[0] for entry in queue.call_args_list], [3, 8])
            queue.reset_mock()
            shell.argb_channel_buttons[8].click()
            shell.scene_box.setCurrentText("За звуком")
            self.assertTrue(panel.active)
            queue.assert_not_called()
            panel._tick()
            self.assertEqual([entry.args[0] for entry in queue.call_args_list], [3, 8])
            panel.stop_button.click()
            self.assertFalse(panel.active)

    def test_v3_argb_zone_map_is_read_only_until_apply(self):
        shell = self.window.dashboard
        self.assertEqual(len(shell.argb_zone_tiles), 8)
        columns=shell._argb_columns
        self.assertEqual(shell.argb_zone_grid.itemAtPosition(7//columns,7%columns).widget(),shell.argb_zone_tiles[8][0])
        self.assertTrue(shell.argb_zone_tiles[1][0].property("selected"))
        shell.zone_box.setCurrentIndex(4)
        self.assertFalse(shell.argb_zone_tiles[1][0].property("selected"))
        self.assertTrue(shell.argb_zone_tiles[5][0].property("selected"))
        self.assertEqual(self.window.fan_box.currentIndex(), 0)
        shell.sync_zone(7)
        self.assertTrue(shell.argb_zone_tiles[8][0].property("selected"))

    def test_esp32_settings_fill_canvas_and_keep_tab_actions(self):
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QLabel, QPushButton

        shell = self.window.dashboard
        panel = shell.device_settings
        self.window.show()
        self.assertEqual(panel.action_stack.count(), 2)
        for width, height in ((1510, 930), (1080, 760)):
            with self.subTest(width=width):
                shell.show_page("overview")
                self.window.resize(width, height)
                shell.show_page("esp32")
                self.app.processEvents()
                scroll = shell.stack.currentWidget()
                canvas = panel.parentWidget()
                available = canvas.rect().marginsRemoved(canvas.layout().contentsMargins())
                self.assertEqual(panel.x(), available.x())
                self.assertEqual(panel.width(), available.width())
                self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                self.assertNotIn("ЯК ЦЕ ПРАЦЮЄ", [
                    label.text() for label in scroll.widget().findChildren(QLabel)
                ])
                self.assertNotIn("Перевірити діагностику", [
                    button.text() for button in scroll.widget().findChildren(QPushButton)
                ])
                for tab_name, button in (
                    ("wifi", panel.wifi_save), ("mqtt", panel.mqtt_save),
                ):
                    with self.subTest(tab=tab_name):
                        self.assertTrue(panel.select_tab(tab_name))
                        self.app.processEvents()
                        self.assertTrue(panel.action_stack.currentWidget().isAncestorOf(button))
                        self.assertTrue(panel.action_footer.isAncestorOf(button))
                        self.assertTrue(button.isVisible())
                        scroll.ensureWidgetVisible(button)
                        viewport = scroll.viewport()
                        self.assertTrue(viewport.rect().contains(
                            button.rect().translated(button.mapTo(viewport, QPoint()))
                        ))

    def test_gpio_and_assist_are_in_their_operational_workspaces(self):
        shell=self.window.dashboard
        panel=shell.device_settings
        self.window.show()
        shell.show_page("esp32")
        self.assertEqual(panel.tabs.count(),7)
        self.assertTrue(panel.select_tab("gpio"))
        self.app.processEvents()
        self.assertIs(panel.tabs.currentWidget(),panel.gpio_dialog)
        self.assertFalse(panel.action_footer.isVisible())
        shell._open_device_tab("assist")
        self.app.processEvents()
        self.assertFalse(panel.assist_dialog.isVisible())
        self.assertEqual(shell.fan_control_tabs.currentIndex(), 0)
        shell._open_device_tab("wifi")
        self.app.processEvents()
        self.assertTrue(panel.action_footer.isVisible())

    def test_nwinfo_chart_has_separate_units_and_real_samples(self):
        from types import SimpleNamespace
        import math
        chart = self.window.sensor_charts
        temps = [SimpleNamespace(sensor_id="cpu", name="CPU Package Temperature", celsius=70)]
        metrics = [SimpleNamespace(sensor_id="power", name="CPU Power", unit="W", value=45)]
        chart.add_sample(temps, metrics, now=100)
        chart.add_sample(temps, (), now=102)
        self.assertEqual(chart.history[("°C", "cpu")][-1], (102, 70))
        self.assertTrue(math.isnan(chart.history[("W", "power")][-1][1]))
        chart.unit.setCurrentIndex(chart.unit.findData("W"))
        self.assertIn("немає свіжих даних", chart.status.text())
        chart.set_filter("does not exist")
        self.assertEqual(chart.sensor.count(), 0)

    def test_quick_navigation_and_search_palette(self):
        shell = self.window.dashboard
        self.assertEqual(len(shell._shortcuts), len(shell.nav))
        self.assertNotIn("overview",shell.nav)
        self.assertNotIn("logs",shell.nav)
        palette = shell.create_command_palette()
        palette.search.setText("Вентилятор 6")
        self.assertGreater(palette.results.count(), 0)
        palette.activate_selection()
        self.assertEqual(shell.stack.currentIndex(), shell.page_index["fans"])
        self.assertEqual(self.window.current_fan, 6)

        palette = shell.create_command_palette()
        palette.search.setText("Home Assistant")
        self.assertEqual(palette.results.count(), 1)
        palette.activate_selection()
        self.assertEqual(shell.stack.currentIndex(), shell.page_index["esp32"])
        self.assertEqual(shell.device_settings.tabs.currentIndex(), 3)

        palette = shell.create_command_palette()
        palette.search.setText("невідомий розділ")
        self.assertEqual(palette.results.count(), 0)
        palette.close()

    def test_expired_fan_status_is_not_shown_as_live_rpm(self):
        shell = self.window.dashboard
        shell.set_connected(True, "COM7")
        normal = "CH 1 FAN=55% RPM=1250 TEMP=440 MODE=auto SENSOR=ok TYPE=3 FAULT=0"
        self.window.handle_line(normal)
        self.assertIn("RPM", shell.fan_cards[1]["rpm"].text())
        shell._last_fan_update[1] -= 20.0
        shell.refresh_telemetry_freshness()
        self.assertEqual(shell.fan_cards[1]["rpm"].text(), "— RPM")
        self.assertIn("застарів", shell.fan_cards[1]["state"].text().lower())
        self.assertIn("застаріла", shell.health_title.text())
        shell._toggle_attention_filter(True)
        self.assertIn(1, shell._fan_grid_visible)
        self.window.handle_line(normal)
        self.assertIn("1 250 RPM", shell.fan_cards[1]["rpm"].text())
        self.assertNotIn("застарів", shell.fan_cards[1]["state"].text().lower())

    def test_overview_safety_hierarchy_and_detail_visibility(self):
        shell = self.window.dashboard
        self.assertIn("не підключено", shell.health_title.text().lower())
        shell.set_connected(True, "COM7")
        self.assertIn("Очікуємо", shell.health_title.text())
        self.window.handle_line(
            "CH 1 FAN=100% RPM=1200 TEMP=450 MODE=auto SENSOR=stale TYPE=3 FAULT=0"
        )
        self.assertIn("Захисне", shell.health_title.text())
        self.assertEqual(shell.system_banner.property("state"), "warning")
        self.window.handle_line(
            "CH 1 FAN=55% RPM=1200 TEMP=450 MODE=auto SENSOR=ok TYPE=3 FAULT=0"
        )
        self.assertIn("Перевіряємо канали", shell.health_title.text())
        for channel in range(2, 9):
            self.window.handle_line(
                f"CH {channel} FAN=55% RPM=1200 TEMP=450 "
                "MODE=auto SENSOR=ok TYPE=3 FAULT=0"
            )
        self.assertIn("Свіжа телеметрія", shell.health_title.text())
        self.window.handle_line(
            "CH 1 FAN=100% RPM=1200 TEMP=980 MODE=auto SENSOR=ok TYPE=3 FAULT=1"
        )
        self.assertEqual(shell.system_banner.property("state"), "critical")
        self.assertIn("Потрібна увага", shell.health_title.text())
        shell.show_sources.setChecked(False)
        self.assertTrue(shell.fan_cards[1]["source"].isHidden())
        shell.show_sources.setChecked(True)
        self.assertFalse(shell.fan_cards[1]["source"].isHidden())
        shell.show_sources.setChecked(False)
        shell.set_connected(False)
        self.assertEqual(shell.system_banner.property("state"), "idle")

    def test_esp32_tabs_preserve_safe_readback_and_password_masking(self):
        panel = self.window.dashboard.device_settings
        self.assertEqual(panel.tabs.count(), 7)
        self.assertFalse(panel.tabs.tabBar().drawBase())
        self.assertTrue(panel.select_tab("mqtt"))
        self.assertFalse(panel.select_tab("unsupported"))
        self.assertFalse(panel.mqtt_host.isEnabled())
        panel.set_connected(True)
        panel.set_version(8, 7)
        self.window.handle_line(
            "WIFI_CONFIG ENABLED=0 CONNECTED=0 SSID_HEX=- PASSWORD_SET=0 IP=-"
        )
        self.assertTrue(panel.wifi_ssid.isEnabled())
        self.assertFalse(panel.mqtt_host.isEnabled())
        self.window.handle_line(
            "MQTT_CONFIG ENABLED=0 CONNECTED=0 HOST_HEX=- PORT=1883 "
            "USER_HEX=- AUTH=0 DISCOVERY=1 TEMP_ALLOW=0 TOPIC=esp32fan/demo"
        )
        self.assertTrue(panel.mqtt_host.isEnabled())
        self.assertIn("зчитано", panel.result.text())
        panel.mqtt_reveal.setChecked(True)
        from PySide6.QtWidgets import QLineEdit
        self.assertEqual(panel.mqtt_password.echoMode(), QLineEdit.EchoMode.Normal)
        panel.mqtt_reveal.setChecked(False)
        self.assertEqual(panel.mqtt_password.echoMode(), QLineEdit.EchoMode.Password)
        panel.mqtt_host.textEdited.emit("new.local")
        self.assertIn("•", panel.tabs.tabText(panel._tab_keys.index("mqtt")))
        panel.set_connected(False)
        self.assertNotIn("•", panel.tabs.tabText(panel._tab_keys.index("mqtt")))
        self.assertFalse(panel.mqtt_host.isEnabled())
        self.assertEqual(panel.mqtt_host.text(), "")

    def test_esp32_config_readback_and_acknowledged_save(self):
        panel = self.window.dashboard.device_settings
        sent = []
        self.window.send = lambda command: sent.append(command) or True
        panel.set_connected(True)
        panel.set_version(8)
        self.assertIn("WIFI CONFIG?", sent)
        self.assertIn("MQTT CONFIG?", sent)
        self.window.handle_line("WIFI_CONFIG ENABLED=0 CONNECTED=0 SSID_HEX=- PASSWORD_SET=0 IP=-")
        self.window.handle_line(
            "MQTT_CONFIG ENABLED=0 CONNECTED=0 HOST_HEX=- PORT=1883 "
            "USER_HEX=- AUTH=0 DISCOVERY=1 TOPIC=esp32fan/demo"
        )
        self.assertTrue(panel.wifi_save.isEnabled())
        self.assertTrue(panel.mqtt_save.isEnabled())
        self.assertEqual(panel.mqtt_host.text(), "")

        panel.wifi_ssid.setText("My home 5G")
        panel.wifi_password.setText("my strong password")
        panel.save_wifi()
        self.assertTrue(sent[-1].startswith("WIFI SETHEX "))
        self.assertNotIn("my strong password", sent[-1])
        self.assertEqual(panel.wifi_password.text(), "")
        self.assertFalse(panel.mqtt_save.isEnabled())  # busy, awaiting ESP ack
        self.window.handle_line("OK WIFI_SET")
        self.assertEqual(sent[-1], "WIFI CONFIG?")
        from device_config_protocol import encode_value
        self.window.handle_line(
            "WIFI_CONFIG ENABLED=1 CONNECTED=0 SSID_HEX="
            + encode_value("My home 5G", 32) + " PASSWORD_SET=1 IP=-"
        )
        self.assertIn("підтвердив", panel.result.text())
        self.assertTrue(panel.mqtt_save.isEnabled())

        panel.mqtt_host.setText("broker.local")
        panel.mqtt_user.setText("home assistant")
        panel.mqtt_password.setText("secret with spaces")
        panel.mqtt_enabled.setChecked(True)
        panel.save_mqtt()
        self.assertTrue(sent[-1].startswith("MQTT BROKER "))
        self.window.handle_line("OK MQTT_SAVED")
        self.assertTrue(sent[-1].startswith("MQTT AUTHHEX "))
        self.assertNotIn("secret with spaces", sent[-1])
        self.window.handle_line("OK MQTT_SAVED")
        self.assertEqual(sent[-1], "MQTT ON")
        self.window.handle_line("OK MQTT_SAVED")
        self.assertEqual(sent[-1], "MQTT CONFIG?")
        self.window.handle_line(
            "MQTT_CONFIG ENABLED=1 CONNECTED=0 HOST_HEX="
            + encode_value("broker.local", 63) + " PORT=1883 USER_HEX="
            + encode_value("home assistant", 31)
            + " AUTH=1 DISCOVERY=1 TOPIC=esp32fan/demo"
        )
        self.assertIn("підтвердив", panel.result.text())
        self.assertEqual(panel.mqtt_password.text(), "")

    def _connected_fan_pwm(self, hz=1000, minimum=250, maximum=2000):
        sent = []
        self.window.send = lambda command: sent.append(command) or True
        self.window.dashboard.set_connected(True, "COM7")
        self.window.handle_line(
            f"FW VERSION=13 SERIAL=8 DC_READY=1 PWM_HZ={hz} FAN_PWM_NVS=1")
        self.assertIn("FANPWM?", sent)
        self.window.handle_line(
            f"FANPWM HZ={hz} MIN={minimum} MAX={maximum} DEFAULT=1000")
        sent.clear()
        return self.window.dashboard.device_settings, sent

    def test_global_fan_pwm_is_on_cooling_page_and_requires_capability(self):
        shell = self.window.dashboard
        panel = shell.device_settings
        self.assertTrue(shell.stack.widget(shell.page_index["fans"])
                        .isAncestorOf(panel.fan_pwm_box))
        self.assertTrue(shell.fan_control_tabs.widget(2).isAncestorOf(panel.fan_pwm_box))
        self.assertEqual(shell.fan_control_tabs.tabText(2), "Канали FAN")
        self.assertTrue(shell.fan_control_tabs.widget(2).isAncestorOf(panel.fan_pwm_box))
        self.assertFalse(shell.fan_control_tabs.widget(0).isAncestorOf(panel.fan_pwm_box))
        self.assertTrue(shell.fan_control_tabs.widget(2).isAncestorOf(panel.fan_ppr))
        self.assertTrue(shell.fan_control_tabs.widget(2).isAncestorOf(self.window.type_box))
        self.assertIn("всіх вентиляторів",panel.fan_pwm_frequency.accessibleName())
        self.assertTrue(panel.channel_tables["FAN"].isAncestorOf(panel.fan_pwm_frequency))
        for row in panel.channel_rows["FAN"].values():
            self.assertTrue(panel.channel_tables["FAN"].isAncestorOf(row["fallback"]))
            self.assertEqual((row["fallback"].minimum(),row["fallback"].maximum()),(0,100))
        self.assertEqual(panel.tabs.count(), 7)
        sent = []
        self.window.send = lambda command: sent.append(command) or True
        shell.set_connected(True, "COM7")
        self.window.handle_line("FW VERSION=13 SERIAL=8 DC_READY=1 PWM_HZ=1000")
        self.assertNotIn("FANPWM?", sent)
        self.assertFalse(panel.fan_pwm_frequency.isEnabled())
        self.assertFalse(panel.fan_pwm_save.isEnabled())
        self.assertIn("онов", panel.fan_pwm_status.text().lower())
        panel.fan_pwm_frequency.setValue(750)
        panel.save_fan_pwm()
        self.assertFalse(any(c.startswith("FANPWM ") for c in sent))

    def test_fan_pwm_edits_are_local_and_success_needs_ack_then_readback(self):
        from copy import deepcopy
        from unittest.mock import patch
        panel, sent = self._connected_fan_pwm()
        self.assertEqual(panel.fan_pwm_frequency.value(), 1000)
        self.assertEqual((panel.fan_pwm_frequency.minimum(),
                          panel.fan_pwm_frequency.maximum()), (250, 2000))
        self.assertIn("1000", panel.fan_pwm_current.text())
        curves = deepcopy(self.window.curves)
        for ch in range(1, 9):
            self.window.cal_points[ch] = {50: 1200}
            self.window.fan_pid_enabled[ch] = True
        with patch.object(self.window.settings, "setValue") as persisted:
            panel.fan_pwm_frequency.setValue(750)
            self.assertEqual(sent, [])
            panel.save_fan_pwm()
            self.assertEqual(sent, ["FANPWM 750"])
            self.assertFalse(panel.fan_pwm_save.isEnabled())
            self.assertFalse(panel.fan_pwm_frequency.isEnabled())
            # An old/unsolicited readback must not satisfy the write before ACK.
            self.window.handle_line("FANPWM HZ=750 MIN=250 MAX=2000 DEFAULT=1000")
            self.assertEqual(panel._verify, "fan_pwm")
            self.assertTrue(self.window.cal_points[1])
            self.window.handle_line("OK FANPWM")
            self.assertEqual(sent[-1], "FANPWM?")
            self.assertEqual(panel._verify, "pending_fan_pwm")
            self.assertNotIn("збережено", panel.fan_pwm_status.text().lower())
            self.window.handle_line("FANPWM HZ=750 MIN=250 MAX=2000 DEFAULT=1000")
            self.assertIn("підтвердив", panel.fan_pwm_status.text())
            self.assertIsNone(panel._verify)
            self.assertTrue(panel.fan_pwm_frequency.isEnabled())
            persisted.assert_not_called()
        for ch in range(1, 9):
            self.assertEqual(self.window.cal_points[ch], {})
            self.assertFalse(self.window.fan_pid_enabled[ch])
            self.assertIn(f"CAL GET {ch}", sent)
            self.assertIn(f"CONFIG {ch}", sent)
        self.assertEqual(self.window.curves, curves)
        sent.clear()
        panel.save_fan_pwm()
        self.assertEqual(sent, [])

    def test_fan_pwm_readback_preserves_draft_and_channel_selection(self):
        panel, sent = self._connected_fan_pwm()
        panel.fan_pwm_frequency.setValue(1500)
        self.window.dashboard.fan_channel_buttons[4].click()
        self.assertEqual(panel.fan_pwm_frequency.value(), 1500)
        panel.refresh_all()
        self.assertIn("FANPWM?", sent)
        self.window.handle_line("FANPWM HZ=1000 MIN=250 MAX=2000 DEFAULT=1000")
        self.window.handle_line("CONFIG 4 TYPE=3 PPR=2 CRIT=90 STALL=0 PID=0")
        self.assertEqual(panel.fan_pwm_frequency.value(), 1500)
        self.assertTrue(panel.fan_pwm_save.isEnabled())
        self.window.handle_line("FANPWM HZ=2000 MIN=250 MAX=2000 DEFAULT=1000")
        self.assertEqual(panel.fan_pwm_frequency.value(), 1500)
        self.assertIn("1000", panel.fan_pwm_current.text())

    def test_fan_pwm_errors_require_readback_before_retry(self):
        panel, sent = self._connected_fan_pwm()
        for failure in ("ERR FANPWM calibration busy", "timeout", "mismatch", "malformed"):
            with self.subTest(failure=failure):
                panel.fan_pwm_frequency.setValue(750)
                panel.save_fan_pwm()
                if failure.startswith("ERR"):
                    self.window.handle_line(failure)
                    self.assertIn("калібрування", panel.fan_pwm_status.text().lower())
                elif failure == "timeout":
                    panel._timeout()
                else:
                    self.window.handle_line("OK FANPWM")
                    self.window.handle_line(
                        "FANPWM HZ=1000 MIN=250 MAX=2000 DEFAULT=1000"
                        if failure == "mismatch" else
                        "FANPWM HZ=wrong MIN=250 MAX=2000 DEFAULT=1000")
                self.assertFalse(panel.fan_pwm_save.isEnabled())
                self.assertFalse(panel.fan_pwm_frequency.isEnabled())
                sent.clear()
                panel.save_fan_pwm()
                self.assertEqual(sent, [])
                # Late replies cannot convert a failed transaction to success.
                self.window.handle_line("OK FANPWM")
                self.window.handle_line("FANPWM HZ=750 MIN=250 MAX=2000 DEFAULT=1000")
                self.assertFalse(panel.fan_pwm_save.isEnabled())
                panel.refresh_fan_pwm()
                self.assertEqual(sent, ["FANPWM?"])
                self.window.handle_line("FANPWM HZ=1000 MIN=250 MAX=2000 DEFAULT=1000")
                self.assertTrue(panel.fan_pwm_save.isEnabled())
                sent.clear()

    def test_fan_pwm_failed_writes_and_readback_requests_require_refresh(self):
        panel, sent = self._connected_fan_pwm()
        panel.fan_pwm_frequency.setValue(500)
        self.window.send = lambda _command: False
        panel.save_fan_pwm()
        self.assertFalse(panel.fan_pwm_save.isEnabled())
        self.assertFalse(panel.fan_pwm_frequency.isEnabled())
        self.window.send = lambda command: sent.append(command) or True
        panel.refresh_fan_pwm()
        self.window.handle_line("FANPWM HZ=1000 MIN=250 MAX=2000 DEFAULT=1000")
        panel.save_fan_pwm()
        self.window.send = lambda _command: False
        self.window.handle_line("OK FANPWM")
        self.assertFalse(panel.fan_pwm_save.isEnabled())
        self.assertIsNone(panel._verify)

    def test_fan_pwm_disconnect_discards_pending_confirmation_and_reloads_device(self):
        panel, sent = self._connected_fan_pwm()
        panel.fan_pwm_frequency.setValue(500)
        panel.save_fan_pwm()
        self.window.handle_line("OK FANPWM")
        self.window.dashboard.set_connected(False)
        self.window.handle_line("FANPWM HZ=500 MIN=250 MAX=2000 DEFAULT=1000")
        self.window.handle_line("OK FANPWM")
        self.assertFalse(panel.fan_pwm_frequency.isEnabled())
        self.assertFalse(panel.fan_pwm_save.isEnabled())
        self.assertFalse(panel.ack_timer.isActive())
        sent.clear()
        self.window.dashboard.set_connected(True, "COM7")
        self.window.handle_line("FANPWM HZ=500 MIN=250 MAX=2000 DEFAULT=1000")
        self.assertFalse(panel.fan_pwm_frequency.isEnabled())
        self.window.handle_line("FW VERSION=13 SERIAL=8 FAN_PWM_NVS=1 PWM_HZ=1250")
        self.assertIn("FANPWM?", sent)
        self.window.handle_line("FANPWM HZ=1250 MIN=250 MAX=2000 DEFAULT=1000")
        self.assertEqual(panel.fan_pwm_frequency.value(), 1250)
        self.assertFalse(panel.fan_pwm_save.isEnabled())

    def test_fan_pwm_unavailable_hardware_and_initial_timeout_stay_read_only(self):
        panel, sent = self._connected_fan_pwm(250)
        self.assertEqual(panel.fan_pwm_frequency.value(), 250)
        self.assertIn("250", panel.fan_pwm_frequency.text())
        panel.refresh_fan_pwm()
        self.window.handle_line("ERR FANPWM hardware unavailable")
        self.assertFalse(panel.fan_pwm_frequency.isEnabled())
        self.assertFalse(panel.fan_pwm_save.isEnabled())
        self.assertTrue(panel.fan_pwm_refresh.isEnabled())
        sent.clear()
        panel.refresh_fan_pwm()
        panel._timeout()
        self.window.handle_line("FANPWM HZ=1000 MIN=250 MAX=2000 DEFAULT=1000")
        self.assertFalse(panel.fan_pwm_frequency.isEnabled())
        self.assertEqual(sent, ["FANPWM?"])

    def test_fan_pwm_calibration_errors_cannot_fail_the_next_settings_write(self):
        panel, sent = self._connected_fan_pwm()
        panel.fan_pwm_frequency.setValue(500)
        panel.save_fan_pwm()
        self.window.handle_line("OK FANPWM")
        self.window.handle_line("FANPWM HZ=500 MIN=250 MAX=2000 DEFAULT=1000")
        self.assertIn("CAL GET 1", sent)
        panel.fan_pwm_frequency.setValue(750)
        panel.save_fan_pwm()
        # CAL GET is asynchronous and missing calibration is expected after
        # changing frequency. It is unrelated to this new FANPWM transaction.
        self.window.handle_line("ERR calibration missing")
        self.assertEqual(panel._verify, "fan_pwm")
        self.window.handle_line("OK FANPWM")
        self.window.handle_line("FANPWM HZ=750 MIN=250 MAX=2000 DEFAULT=1000")
        self.assertIn("підтвердив", panel.fan_pwm_status.text())

    def test_fan_pwm_busy_rejection_preserves_running_calibration(self):
        panel, sent = self._connected_fan_pwm()
        self.window.cal_points[1] = {0: 0, 5: 500}
        self.window.cal_progress.setValue(2)
        self.window.fan_pid_enabled[2] = True
        panel.fan_pwm_frequency.setValue(750)
        panel.save_fan_pwm()
        self.window.handle_line("ERR FANPWM calibration busy")
        self.assertEqual(self.window.cal_points[1], {0: 0, 5: 500})
        self.assertEqual(self.window.cal_progress.value(), 2)
        self.assertTrue(self.window.fan_pid_enabled[2])
        self.assertEqual(sent, ["FANPWM 750"])
        self.assertFalse(panel.fan_pwm_save.isEnabled())
        self.window.handle_line("CAL_POINT 1 10 700")
        self.assertEqual(self.window.cal_progress.value(), 3)

    def test_fan_pwm_nvs_failure_invalidates_possible_obsolete_calibration(self):
        panel, sent = self._connected_fan_pwm()
        self.window.cal_points[1] = {50: 1200}
        self.window.fan_pid_enabled[1] = True
        panel.fan_pwm_frequency.setValue(750)
        panel.save_fan_pwm()
        self.window.handle_line("ERR FANPWM hardware or NVS write failed; read settings")
        self.assertEqual(self.window.cal_points[1], {})
        self.assertFalse(self.window.fan_pid_enabled[1])
        self.assertIn("CONFIG 1", sent)
        self.assertIn("CAL GET 1", sent)
        self.assertFalse(panel.fan_pwm_save.isEnabled())

    def test_fan_pwm_range_and_commands_follow_device_capability(self):
        panel, sent = self._connected_fan_pwm(minimum=153, maximum=156555)
        self.assertEqual((panel.fan_pwm_frequency.minimum(),
                          panel.fan_pwm_frequency.maximum()), (153, 156555))
        self.assertIn("153–156555", panel.fan_pwm_current.text())
        for hz in (200, 25000, 156250, 156555):
            with self.subTest(hz=hz):
                sent.clear()
                panel.fan_pwm_frequency.setValue(hz)
                self.assertEqual(panel.fan_pwm_frequency.value(), hz)
                self.assertEqual(sent, [])
                panel.save_fan_pwm()
                self.assertEqual(sent, [f"FANPWM {hz}"])
                self.window.handle_line("OK FANPWM")
                self.window.handle_line(
                    f"FANPWM HZ={hz} MIN=153 MAX=156555 DEFAULT=1000")
                self.assertIn("підтвердив", panel.fan_pwm_status.text())

    def test_fan_pwm_changed_limits_preserve_valid_draft_and_explain_reset(self):
        panel, sent = self._connected_fan_pwm(minimum=153, maximum=156555)
        panel.fan_pwm_frequency.setValue(25000)
        panel.refresh_fan_pwm()
        self.window.handle_line("FANPWM HZ=1000 MIN=153 MAX=156555 DEFAULT=1000")
        self.assertEqual(panel.fan_pwm_frequency.value(), 25000)
        self.assertTrue(panel.fan_pwm_save.isEnabled())
        panel.refresh_fan_pwm()
        self.window.handle_line("FANPWM HZ=1000 MIN=250 MAX=2000 DEFAULT=1000")
        self.assertEqual((panel.fan_pwm_frequency.minimum(),
                          panel.fan_pwm_frequency.maximum()), (250, 2000))
        self.assertEqual(panel.fan_pwm_frequency.value(), 1000)
        self.assertFalse(panel.fan_pwm_save.isEnabled())
        self.assertIn("25000", panel.fan_pwm_status.text())
        self.assertIn("діапазон", panel.fan_pwm_status.text())
        self.assertFalse(any(c.startswith("FANPWM ") for c in sent))

    def test_fan_pwm_inconsistent_advertised_limits_leave_editor_disabled(self):
        panel, sent = self._connected_fan_pwm(minimum=153, maximum=156555)
        panel.refresh_fan_pwm()
        self.window.handle_line("FANPWM HZ=1000 MIN=2000 MAX=250 DEFAULT=1000")
        self.assertFalse(panel.fan_pwm_frequency.isEnabled())
        self.assertFalse(panel.fan_pwm_save.isEnabled())
        sent.clear()
        panel.save_fan_pwm()
        self.assertEqual(sent, [])

    def test_fan_pwm_unsupported_frequency_preserves_calibration(self):
        panel, sent = self._connected_fan_pwm(minimum=153, maximum=156555)
        self.window.cal_points[1] = {50: 1200}
        self.window.cal_progress.setValue(1)
        self.window.fan_pid_enabled[1] = True
        panel.fan_pwm_frequency.setValue(25000)
        panel.save_fan_pwm()
        self.window.handle_line("ERR FANPWM unsupported frequency")
        self.assertEqual(self.window.cal_points[1], {50: 1200})
        self.assertEqual(self.window.cal_progress.value(), 1)
        self.assertTrue(self.window.fan_pid_enabled[1])
        self.assertEqual(sent, ["FANPWM 25000"])
        self.assertFalse(panel.fan_pwm_save.isEnabled())

    def test_v7_atomic_mqtt_uses_one_commit_and_verified_readback(self):
        panel = self.window.dashboard.device_settings
        sent = []
        self.window.send = lambda command: sent.append(command) or True
        panel.set_connected(True)
        panel.set_version(8, 7)
        self.window.handle_line("WIFI_CONFIG ENABLED=0 CONNECTED=0 SSID_HEX=- PASSWORD_SET=0 IP=-")
        self.window.handle_line(
            "MQTT_CONFIG ENABLED=0 CONNECTED=0 HOST_HEX=- PORT=1883 "
            "USER_HEX=- AUTH=0 DISCOVERY=1 TEMP_ALLOW=0 STORAGE_OK=1 TOPIC=esp32fan/demo"
        )
        panel.mqtt_host.setText("broker.local")
        panel.mqtt_enabled.setChecked(True)
        panel.mqtt_temperature.setChecked(True)
        panel.save_mqtt()
        self.assertEqual(sent[-1], "MQTT TX START")
        self.window.handle_line("OK MQTT_TX")
        self.assertEqual(sent[-1], "MQTT TX BROKER broker.local 1883")
        self.window.handle_line("OK MQTT_TX")
        self.assertEqual(sent[-1], "MQTT TX FLAGS 1 1 1")
        self.window.handle_line("OK MQTT_TX")
        self.assertEqual(sent[-1], "MQTT TX COMMIT")
        self.window.handle_line("OK MQTT_TX")
        self.assertEqual(sent[-1], "MQTT CONFIG?")
        from device_config_protocol import encode_value
        self.window.handle_line(
            "MQTT_CONFIG ENABLED=1 CONNECTED=0 HOST_HEX="
            + encode_value("broker.local", 63)
            + " PORT=1883 USER_HEX=- AUTH=0 DISCOVERY=1 TEMP_ALLOW=1 "
              "STORAGE_OK=1 TOPIC=esp32fan/demo"
        )
        self.assertIn("підтвердив", panel.result.text())
        self.assertTrue(panel.mqtt_save.isEnabled())
        # Repeating identical settings must not begin a new NVS transaction.
        sent.clear()
        panel.save_mqtt()
        self.assertNotIn("MQTT TX START", sent)

    def test_unresponsive_usb_port_is_closed_for_identity_based_recovery(self):
        from time import monotonic

        class SilentPort:
            closed = False
            def close(self):
                self.closed = True

        port = SilentPort()
        self.window.port = port
        self.window._reconnect_armed = True
        self.window.heartbeat.ping(monotonic() - 25)
        self.window.refresh_aux_status()
        self.assertIsNone(self.window.port)
        self.assertTrue(port.closed)
        self.assertTrue(self.window._reconnect_armed)
        self.assertFalse(self.window.heartbeat.expired(monotonic()))

    def test_old_firmware_disables_unavailable_configuration(self):
        panel = self.window.dashboard.device_settings
        panel.set_connected(True)
        panel.set_version(7)
        self.assertFalse(panel.wifi_save.isEnabled())
        self.assertFalse(panel.mqtt_save.isEnabled())
        self.assertIn("v8+", panel.header.text())

    def test_navigation_and_existing_controls(self):
        shell = self.window.dashboard
        self.assertEqual(shell.stack.count(), 4)
        self.assertEqual(len(shell.fan_cards), 8)
        self.assertEqual(shell.page_index["fans"], shell.stack.currentIndex())
        shell.open_fan(6)
        self.assertEqual(self.window.current_fan, 6)
        self.assertEqual(shell.page_index["fans"], shell.stack.currentIndex())
        self.assertEqual(self.window.fan_box.currentIndex(), 5)
        shell.show_page("service")
        service = shell.stack.widget(shell.page_index["service"]).widget()
        self.assertTrue(shell.fan_control_tabs.widget(0).isAncestorOf(self.window.cal_progress))
        self.assertFalse(service.isAncestorOf(self.window.cal_progress))
        shell.show_page("sensors")
        sensors = shell.stack.widget(shell.page_index["sensors"]).widget()
        self.assertTrue(sensors.isAncestorOf(self.window.sensor_table))
        self.assertTrue(sensors.isAncestorOf(self.window.metric_table))
        self.assertEqual(shell.stack.currentIndex(), shell.page_index["sensors"])
        shell.show_page("logs")
        logs = shell.stack.widget(shell.page_index["logs"]).widget()
        self.assertTrue(logs.isAncestorOf(self.window.log_text))

    def test_temperature_workspaces_preserve_readings_mapping_and_graphs(self):
        from unittest.mock import patch
        shell=self.window.dashboard
        self.window.show()
        self.window.resize(1080,760)
        with patch.object(self.window,"send") as send:
            shell.show_page("service")
            tabs=shell.service_workspace_tabs
            self.assertEqual([tabs.tabText(i) for i in range(tabs.count())],
                ["Windows","Прошивка","Wi-Fi","MQTT / HA","GPIO",
                 "Консоль","Графіки"])
            self.assertEqual(self.window.sensor_tabs.count(),2)
            self.assertNotIn("sensors",shell.nav)
            self.assertTrue(shell.device_settings.select_tab("windows"))
            self.app.processEvents()
            self.assertTrue(self.window.sensor_table.isVisible())
            self.assertTrue(shell.sensor_manager.isVisible())
            self.assertTrue(shell.device_settings.select_tab("charts"))
            self.app.processEvents()
            self.assertTrue(self.window.sensor_charts.isVisible())
            shell.show_page("esp32")
            self.assertTrue(shell.device_settings.select_tab("gpio"))
            self.app.processEvents()
            self.assertTrue(shell.hardware_sensor.isVisible())
            self.assertTrue(shell.device_settings.gpio_dialog.isAncestorOf(shell.hardware_sensor))
            send.assert_not_called()

    def test_nwinfo_local_sensors_reach_gui_and_fan_choices(self):
        from concurrent.futures import Future
        from nwinfo_sensors import parse_nwinfo_temperatures
        from monitor import MAX_ALL
        report = {"Sensors": {
            "CPU": {"Intel Core": {"Package Temperature": 54}},
            "GPU": {"AMD Radeon": {"Temperature": 66}},
            "SMART": {"SSD": {"Temperature": 38}},
        }}
        completed = Future()
        completed.set_result(parse_nwinfo_temperatures(report))
        self.window.temperature_future = completed
        self.window.apply_temperature_result()
        self.assertEqual(self.window.sensor_table.rowCount(), 3)
        self.assertIn("3 температур", self.window.sensor_status.text())
        self.assertEqual(self.window.source_boxes[0].currentData(), MAX_ALL)
        names = [
            self.window.source_boxes[0].itemText(i)
            for i in range(self.window.source_boxes[0].count())
        ]
        self.assertTrue(any("Intel Core" in x for x in names))
        self.assertTrue(any("AMD Radeon" in x for x in names))

    def test_additional_metrics_are_display_only_and_searchable(self):
        from concurrent.futures import Future
        from monitor import TemperatureSensor
        from nwinfo_sensors import HardwareMetric
        metric = HardwareMetric(
            "nwinfo/gpu/radeon/fan%20speed",
            "GPU / Radeon / Fan Speed", 1450, "RPM", "fan",
        )
        sampler = self.window.sensor_sampler
        sampler._initialized = True
        sampler._last_poll_at = 100.0
        sampler._metric_latest = {"GPU": (100.0, [metric])}
        future = Future()
        future.set_result([
            TemperatureSensor("nwinfo/gpu/radeon/temperature", "GPU / Radeon / Temperature", 61.4),
        ])
        self.window.temperature_future = future
        self.window.apply_temperature_result()
        self.assertEqual(self.window.sensor_table.rowCount(), 1)
        self.assertEqual(self.window.metric_table.rowCount(), 1)
        self.assertEqual(self.window.metric_table.item(0, 2).text(), "RPM")
        self.assertIn("1 інших", self.window.dashboard.summary_temp.text())
        source_labels = [
            self.window.source_boxes[0].itemText(i)
            for i in range(self.window.source_boxes[0].count())
        ]
        self.assertTrue(any("Temperature" in item for item in source_labels))
        self.assertFalse(any("Fan Speed" in item for item in source_labels))
        self.window.sensor_search.setText("Fan Speed")
        self.assertTrue(self.window.sensor_table.isRowHidden(0))
        self.assertFalse(self.window.metric_table.isRowHidden(0))
        self.window.sensor_search.clear()
        self.assertFalse(self.window.sensor_table.isRowHidden(0))

    def test_nwinfo_timeout_does_not_discard_valid_gpu_telemetry(self):
        from concurrent.futures import Future
        from monitor import TemperatureSensor
        self.window.sensor_sampler.problems["CPU"] = "тайм-аут 7 с"
        result = Future()
        result.set_result([
            TemperatureSensor("nwinfo/gpu/amd/temperature", "GPU / AMD / Temperature", 65.4)
        ])
        self.window.temperature_future = result
        self.window.apply_temperature_result()
        self.assertEqual(self.window.sensor_table.rowCount(), 1)
        self.assertIn("частково", self.window.sensor_status.text())
        self.assertIn("CPU", self.window.sensor_status.toolTip())

    def test_hardware_temperature_source_lives_in_selected_fan_curve_editor(self):
        from PySide6.QtWidgets import QComboBox

        shell = self.window.dashboard
        self.window.resize(1080, 760)
        shell.set_connected(True, "TEST")
        self.window.show()
        shell.show_page("esp32")
        self.assertTrue(shell.device_settings.select_tab("gpio"))
        self.window.handle_line("HTEMP ENABLED=1 VALID=0")
        self.app.processEvents()
        # Global sensor hardware may expose an ADC GPIO selector, but
        # per-FAN mode and probe mapping must remain in the FAN editor.
        panel = shell.hardware_sensor
        gpio = shell.device_settings.gpio_dialog
        self.assertFalse(panel.findChildren(QComboBox))
        self.assertTrue(gpio.isAncestorOf(panel.ds_gpio))
        self.assertTrue(gpio.isAncestorOf(panel.ntc_gpio))
        self.assertTrue(panel.ntc_box.isAncestorOf(panel.ntc_gpio))
        self.assertTrue(panel.ntc_gpio.isVisible())
        self.assertFalse(panel.ntc_gpio.isEnabled())
        self.assertTrue(panel.rescan.isVisible())

        # New firmware exposes the global NTC editor; the per-FAN controls
        # must still belong to the dedicated source dialog, not this panel.
        self.window.handle_line(
            "FW VERSION=13 SERIAL=8 DC_READY=1 NTC_NVS=1 DS18B20=1"
        )
        self.app.processEvents()
        self.assertTrue(shell.device_settings.select_tab("gpio"))
        self.app.processEvents()
        self.assertTrue(panel.ntc_box.isVisible())
        self.assertTrue(panel.ntc_gpio.isVisible())
        self.assertTrue(panel.ntc_card.isEnabled())
        self.assertFalse(panel.findChildren(QComboBox))
        dialog = shell.temperature_source_dialog
        self.assertTrue(dialog.isAncestorOf(dialog.mode))
        self.assertTrue(dialog.isAncestorOf(dialog.probe_box))
        self.assertFalse(panel.isAncestorOf(dialog.mode))
        self.assertFalse(panel.isAncestorOf(dialog.probe_box))

        shell.show_page("fans")
        self.app.processEvents()
        button = shell.temperature_source_button
        curve_page = shell.fan_curve_editor
        self.assertTrue(curve_page.isAncestorOf(button))
        self.assertTrue(button.isVisible())
        self.assertIn("Джерело температури", button.text())
        shell.stack.currentWidget().ensureWidgetVisible(button)
        self.assertTrue(button.visibleRegion().contains(button.rect()))
        self.assertTrue(shell.fan_curve_source.text().startswith("Датчик Windows · крива 1:"))
        self.window.secondary_checkbox.setChecked(True)
        self.assertTrue(shell.fan_curve_source.text().startswith("Датчик Windows · крива 2:"))

    def test_hardware_source_readback_and_writes_are_scoped_to_selected_fan(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QLabel, QMessageBox

        shell = self.window.dashboard
        shell.set_connected(True, "TEST")
        shell.show_page("fans")
        self.window.show()
        rom, missing = "2800010203040506", "2800060504030201"
        self.window.handle_line("HTEMP ENABLED=1 VALID=0")
        self.window.handle_line(f"HTSENSOR 1 ROM={rom} VALID=1 TEMP=365")
        self.window.handle_line("HTSENSOR_END COUNT=1")
        dialog = shell.temperature_source_dialog
        with patch.object(self.window, "send", return_value=True) as send:
            shell.fan_channel_buttons[4].click()
            shell.temperature_source_button.click()
            self.assertIn("FAN 04", dialog.windowTitle())
            self.assertEqual([c.args[0] for c in send.call_args_list], ["HTMODE? 4", "HTMAP? 4"])
            self.window.handle_line("HTMODE 1 LOCAL")
            self.assertFalse(dialog.save_mode.isEnabled())
            self.window.handle_line("HTMODE 4 PC")
            self.assertTrue(dialog.mapping.isHidden())
            self.window.handle_line(f"HTMAP 4 ROM={missing}")
            dialog.mode.setCurrentIndex(dialog.mode.findData("BACKUP"))
            self.assertFalse(dialog.mapping.isHidden())
            self.app.processEvents()
            note = next(label for label in dialog.findChildren(QLabel) if label.wordWrap())
            self.assertGreaterEqual(note.height(), note.heightForWidth(note.width()))
            self.assertEqual(dialog.probe_box.currentData(), missing)
            self.assertIn("датчик відсутній", dialog.probe_box.currentText())
            send.reset_mock()
            with patch.object(QMessageBox, "warning", return_value=QMessageBox.StandardButton.No):
                dialog.save_mode.click()
            send.assert_not_called()
            with patch.object(QMessageBox, "warning", return_value=QMessageBox.StandardButton.Yes):
                dialog.save_mode.click()
            self.assertEqual([c.args[0] for c in send.call_args_list], ["HTMODE 4 BACKUP", "HTMODE? 4"])
            self.window.handle_line("HTMODE 4 BACKUP")

            for address in (rom, "AUTO"):
                send.reset_mock()
                dialog.probe_box.setCurrentIndex(dialog.probe_box.findData(address))
                with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
                    dialog.save_map.click()
                send.assert_not_called()
                with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                    dialog.save_map.click()
                self.assertEqual([c.args[0] for c in send.call_args_list], [f"HTMAP 4 {address}", "HTMAP? 4"])
                self.window.handle_line(f"HTMAP 4 ROM={address}")
                self.assertEqual(dialog.probe_box.currentData(), address)

            self.window.fan_box.setCurrentIndex(6)
            self.assertFalse(dialog.isVisible())
            send.reset_mock()
            shell.temperature_source_button.click()
            self.assertIn("FAN 07", dialog.windowTitle())
            self.assertEqual([c.args[0] for c in send.call_args_list], ["HTMODE? 7", "HTMAP? 7"])
            self.window.handle_line("HTMODE 4 BACKUP")
            self.window.handle_line(f"HTMAP 4 ROM={rom}")
            self.assertFalse(dialog.save_mode.isEnabled())
            self.window.handle_line("HTMODE 7 LOCAL")
            self.assertFalse(dialog.save_map.isEnabled())
            self.window.handle_line("HTMAP 7 ROM=AUTO")
            self.assertEqual(dialog.mode.currentData(), "LOCAL")
            self.assertEqual(dialog.probe_box.currentData(), "AUTO")
            self.assertTrue(dialog.save_map.isEnabled())

    def test_v6_hardware_sensor_diagnostics_and_maintenance_panels(self):
        shell = self.window.dashboard
        self.assertIsNotNone(shell.hardware_sensor)
        self.assertIsNotNone(shell.settings_panel)
        self.assertIsNotNone(shell.maintenance_panel)
        self.assertIsNotNone(shell.diagnostics)
        self.assertIsNotNone(shell.sensor_manager)
        self.assertIsNotNone(shell.studio)
        self.assertIn("power", self.window.history_plots)
        self.window.handle_line("HTEMP ENABLED=1 VALID=1 TEMP=365 AGE_MS=4")
        self.assertIn("36.5", shell.hardware_sensor.status.text())
        self.window.handle_line("FW VERSION=6 SERIAL=4 DC_READY=0 DS18B20=1")
        self.assertIn("v6", shell.firmware_status.text())
        self.window.handle_line(
            "HEALTH 1 TYPE=3 DETECTED=255 PWM=100 RPM=900 "
            "TACH=seen TACH_VALID=1 SENSOR=ok FAULT=0 DC_READY=0 MODE=auto"
        )
        self.assertIn("заблоковано", shell.diagnostics.table.item(0, 7).text())

    def test_ntc_configuration_and_sensor_mapping(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        shell = self.window.dashboard
        panel = shell.hardware_sensor
        shell.set_connected(True, "COM7")
        with patch.object(self.window, "send", return_value=True) as sent:
            self.window.handle_line("FW VERSION=13 SERIAL=8 NTC_NVS=1 DS18B20=0")
            sent.assert_any_call("NTC?")
            self.window.handle_line("NTC PIN=0 R25=10000 BETA=3950 RPULL=10000 MV=3300")
            self.assertTrue(panel.ntc_save.isEnabled())
            panel.ntc_gpio.setCurrentIndex(panel.ntc_gpio.findData(18))
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                panel.save_ntc()
            sent.assert_any_call("NTC 18 10000 3950 10000 3300")
            self.assertFalse(panel.ntc_save.isEnabled())
            self.window.handle_line("OK NTC_SAVED")
            self.window.handle_line("NTC PIN=18 R25=10000 BETA=3950 RPULL=10000 MV=3300")
            self.assertTrue(panel.ntc_save.isEnabled())
        self.window.handle_line("HTEMP ENABLED=1 VALID=1 TEMP=250 AGE_MS=0")
        self.window.handle_line("HTSENSOR 1 ROM=FE4E544300000001 VALID=1 KIND=NTC TEMP=250")
        self.window.handle_line("HTSENSOR_END COUNT=1")
        self.assertIn("NTC", panel.probes["FE4E544300000001"])
        self.assertTrue(shell.temperature_source_button.isEnabled())
        # A disabled NTC must not lock an existing LOCAL fan into an
        # unchangeable source. PC remains selectable to recover that fan.
        self.window.handle_line("HTEMP ENABLED=0 VALID=0")
        self.assertTrue(shell.temperature_source_button.isEnabled())
        dialog = shell.temperature_source_dialog
        dialog.open_for_channel(1)
        self.window.handle_line("HTMODE 1 LOCAL")
        self.assertFalse(dialog.save_mode.isEnabled())
        dialog.mode.setCurrentIndex(dialog.mode.findData("PC"))
        self.assertTrue(dialog.save_mode.isEnabled())

    def test_disconnect_clears_previous_controller_hardware_sensor_support(self):
        shell = self.window.dashboard
        panel = shell.hardware_sensor
        button = shell.temperature_source_button
        dialog = shell.temperature_source_dialog
        shell.set_connected(True, "TEST")
        self.assertFalse(button.isEnabled())
        self.window.handle_line("HTEMP ENABLED=0 VALID=0")
        self.assertFalse(button.isEnabled())
        self.window.fan_box.setCurrentIndex(1)
        self.window.handle_line("FW VERSION=8 SERIAL=7 N16R8=1 CHMASK=253 DC_READY=1")
        self.window.handle_line("HTEMP ENABLED=1 VALID=0")
        self.assertFalse(button.isEnabled())
        shell.fan_channel_buttons[1].click()
        self.assertTrue(button.isEnabled())
        self.window.show()
        shell.show_page("fans")
        button.click()
        self.window.handle_line("HTMODE 1 BACKUP")
        self.window.handle_line("HTMAP 1 ROM=2800010203040506")
        self.assertTrue(panel.available)
        self.assertTrue(dialog.save_map.isEnabled())

        self.window.disconnect()

        self.assertFalse(panel.available)
        self.assertIn("Не опитано", panel.status.text())
        self.assertFalse(button.isEnabled())
        self.assertFalse(dialog.isVisible())
        shell.set_connected(True, "TEST")
        self.window.handle_line("HTEMP ENABLED=1 VALID=0")
        button.click()
        self.assertFalse(dialog.save_mode.isEnabled())
        self.assertIsNone(dialog.probe_box.currentData())

    def test_manual_curve_edits_disable_automatic_profiles(self):
        box = self.window.dashboard.settings_panel.auto_profiles
        box.blockSignals(True)
        box.setChecked(True)
        box.blockSignals(False)
        self.window._disable_auto_for_manual_change()
        self.assertFalse(box.isChecked())
        self.assertEqual(
            str(self.window.settings.value("autoProfiles", "")).lower(),
            "false",
        )

    def test_short_serial_write_is_not_reported_as_success(self):
        class ShortSerial:
            def __init__(self):
                self.closed = False
            def write(self, data):
                return len(data) - 1
            def close(self):
                self.closed = True
        port = ShortSerial()
        from serial_tx import SerialTransmitter
        self.window.port = port
        self.window.tx = SerialTransmitter(port)
        self.assertFalse(self.window.send("PING"))
        self.assertTrue(port.closed)
        self.assertIsNone(self.window.port)

    def test_telemetry_updates_overview_and_pc_gates(self):
        self.window.handle_line(
            "CH 3 FAN=55% RPM=1200 TEMP=430 MODE=auto SENSOR=ok TYPE=3 FAULT=0"
        )
        card = self.window.dashboard.fan_cards[3]
        self.assertEqual(card["rpm"].text(), "1 200 RPM")
        self.assertIn("PWM  55%", card["metrics"].text())
        self.assertIn("43.0", card["metrics"].text())
        self.window.dashboard.set_connected(True, "COM7")
        self.window.handle_line("PC off BUSY=0")
        self.assertTrue(self.window.dashboard.pc_buttons["on"].isEnabled())
        self.assertFalse(self.window.dashboard.pc_buttons["off"].isEnabled())
        self.window.handle_line("PC on BUSY=1")
        self.assertFalse(self.window.dashboard.pc_buttons["force"].isEnabled())
        self.window.handle_line("PC on BUSY=0")
        self.assertTrue(self.window.dashboard.pc_buttons["force"].isEnabled())
        self.window.dashboard.set_connected(False)
        self.assertFalse(self.window.dashboard.pc_buttons["on"].isEnabled())
        self.assertFalse(self.window.dashboard.pc_buttons["force"].isEnabled())


if __name__ == "__main__":
    unittest.main()
