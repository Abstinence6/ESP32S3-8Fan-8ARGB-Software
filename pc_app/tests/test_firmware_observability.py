import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pc_app import firmware_update, maintenance_ui
from pc_app.tests.esp_image_fixture import make_test_image
from pc_app.tests.test_firmware_update import make_partition_table
from PySide6.QtWidgets import QApplication


class FlashPhaseTests(unittest.TestCase):
    def test_phases_follow_verified_handoff_read_and_one_write(self):
        with TemporaryDirectory() as directory:
            image = Path(directory) / "firmware.bin"
            image.write_bytes(make_test_image())
            observed = []
            lease = SimpleNamespace(close=lambda: observed.append("lease closed"))

            def tool(args):
                command = args[args.index("460800") + 1]
                observed.append(command)
                if command == "read_flash":
                    Path(args[-1]).write_bytes(make_partition_table())
                else:
                    self.assertEqual(args[-2], "0x410000")

            with patch.object(firmware_update.SerialFlashLease, "acquire", return_value=lease), \
                    patch.dict(sys.modules, {"esptool": SimpleNamespace(main=tool)}):
                firmware_update.flash_firmware("COM7", str(image), active_offset=0x410000,
                    agent_required=True, on_phase=lambda phase, _: observed.append(phase))
            self.assertEqual(observed, ["validate_image", "release_port", "validate_slot", "read_flash",
                                        "write", "write_flash", "lease closed"])

    def test_invalid_partition_read_does_not_enter_write_phase(self):
        with TemporaryDirectory() as directory:
            image = Path(directory) / "firmware.bin"
            image.write_bytes(make_test_image())
            phase, lease = Mock(), Mock()
            tool = Mock(side_effect=lambda args: Path(args[-1]).write_bytes(bytes(4096)))
            with patch.object(firmware_update.SerialFlashLease, "acquire", return_value=lease), \
                    patch.dict(sys.modules, {"esptool": SimpleNamespace(main=tool)}):
                with self.assertRaises(ValueError):
                    firmware_update.flash_firmware("COM7", str(image), active_offset=0x410000,
                                                   agent_required=True, on_phase=phase)
            tool.assert_called_once()
            self.assertIn("read_flash", tool.call_args.args[0])
            self.assertEqual(phase.call_args.args[0], "validate_slot")
            lease.close.assert_called_once()


class FirmwareReadbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.connection = SimpleNamespace(port="COM7")
        self.controller = SimpleNamespace(port=self.connection, port_box=Mock(), settings=Mock(), log=Mock(),
                                          dashboard=SimpleNamespace(current_pc_state="off"))
        self.panel = maintenance_ui.MaintenancePanel(self.controller)
        self.addCleanup(self.panel.close)

    def test_wrong_port_cannot_confirm_usb_release(self):
        target = maintenance_ui.VersionCheck("v1.2.3", "COM7", "aabbccddeeff")
        self.panel._wait_for_version(target)
        self.controller.port = SimpleNamespace(port="COM8")
        self.panel.set_device_version({"VERSION": "13", "RELEASE": "v1.2.3", "DEVICE_ID": "aabbccddeeff"})
        self.assertIs(self.panel._version_check, target)
        self.assertIn("VERSION?", self.panel.status.text())

    def test_wrong_device_at_same_port_cannot_confirm_usb_release(self):
        target = maintenance_ui.VersionCheck("v1.2.3", "COM7", "aabbccddeeff")
        self.panel._wait_for_version(target)
        self.panel.set_device_version({"VERSION": "13", "RELEASE": "v1.2.3", "DEVICE_ID": "bbccddeeffaa"})
        self.assertIs(self.panel._version_check, target)

    def test_preflash_connection_cannot_confirm_usb_release(self):
        check = maintenance_ui.VersionCheck("v1.2.3", "COM7", None, previous_connection=self.connection)
        self.panel._wait_for_version(check)
        self.panel.set_device_version({"VERSION": "13", "RELEASE": "v1.2.3"})
        self.assertIs(self.panel._version_check, check)

    def test_same_device_reporting_older_release_never_confirms_update(self):
        check = maintenance_ui.VersionCheck("v1.2.3", "COM7", "aabbccddeeff")
        self.panel._wait_for_version(check)
        self.panel.set_device_version({"VERSION": "13", "RELEASE": "v1.2.2", "DEVICE_ID": "aabbccddeeff"})
        self.assertIsNone(self.panel._version_check)
        self.assertIn("v1.2.2", self.panel.status.text())
        self.assertIn("не підтверджено", self.panel.status.text())

    def test_fresh_matching_device_reports_expected_release(self):
        target = maintenance_ui.VersionCheck("v1.2.3", "COM7", "aabbccddeeff")
        self.panel._wait_for_version(target)
        self.panel.set_device_version({"VERSION": "13", "RELEASE": "v1.2.3", "DEVICE_ID": "aabbccddeeff"})
        self.assertIsNone(self.panel._version_check)
        self.assertIn("VERSION підтвердив", self.panel.status.text())
        self.assertNotIn("завантаження підтверджено", self.panel.status.text())

    def test_timeout_clears_expected_release_and_late_reply_cannot_claim_success(self):
        target = maintenance_ui.VersionCheck("v1.2.3", "COM7", "aabbccddeeff")
        self.panel._wait_for_version(target)
        self.panel._version_timed_out()
        self.panel.set_device_version({"VERSION": "13", "RELEASE": "v1.2.3", "DEVICE_ID": "aabbccddeeff"})
        self.assertIn("не підтверджено", self.panel.status.text())
        self.assertIsNone(self.panel._expected_version)

    def test_local_bin_reports_observed_release_without_verifying_the_image(self):
        self.panel._wait_for_version(maintenance_ui.VersionCheck(None, "COM7", None))
        self.panel.set_device_version({"VERSION": "13", "RELEASE": "v1.2.3"})
        self.assertIn("v1.2.3", self.panel.status.text())
        self.assertIn("невідома", self.panel.status.text())

    def test_ota_ignores_preprobe_version_on_previous_connection(self):
        self.controller.send = Mock(return_value=True)
        target = maintenance_ui.VersionCheck("v1.2.3", "COM7", "aabbccddeeff",
                                             ip="192.168.1.40", previous_connection=self.connection)
        self.panel._wait_for_version(target)
        fields = {"VERSION": "13", "RELEASE": "v1.2.3", "DEVICE_ID": "aabbccddeeff"}
        self.panel.set_device_version(fields)
        self.assertIs(self.panel._version_check, target)
        self.panel._request_ota_version(target)
        self.controller.send.assert_called_once_with("VERSION?")
        self.panel.set_device_version(fields)
        self.assertIsNone(self.panel._version_check)
        self.assertIn("VERSION підтвердив", self.panel.status.text())

    def test_unreleased_direct_com_never_starts_flash_worker(self):
        self.connection.is_open = True
        self.controller.dashboard.pc_state_updated_at = time.monotonic()
        self.controller.disconnect = lambda **_: setattr(self.controller, "port", None)
        with TemporaryDirectory() as directory:
            image = Path(directory) / "firmware.bin"
            image.write_bytes(make_test_image())
            self.panel.firmware_path = str(image)
            self.panel.selected_sha256 = firmware_update.inspect_flash_image(str(image))[0]
            with patch.object(maintenance_ui.FlashWorker, "start") as start:
                self.panel.flash()
                start.assert_not_called()
        self.assertIn("COM не звільнено", self.panel.status.text())
        self.assertIn("запис не розпочато", self.panel.status.text())
