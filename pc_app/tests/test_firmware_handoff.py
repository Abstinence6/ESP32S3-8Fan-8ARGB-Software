import socket
import sys
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from pc_app import serial_owner
from pc_app.tests.esp_image_fixture import make_test_image


class SerialFlashHandoffTests(unittest.TestCase):
    def setUp(self):
        self.owner = serial_owner.SerialOwnerServer("COM7", port=0)
        self.endpoint = self.owner.listener.getsockname()[1]
        self.stop = threading.Event()
        self.closed = threading.Event()
        self.serial = Mock()
        self.release = Mock(side_effect=self.closed.set)
        self.thread = threading.Thread(target=self.serve)
        self.thread.start()
        self.addCleanup(self.owner.close)
        self.addCleanup(self.thread.join, 2)
        self.addCleanup(self.stop.set)

    def serve(self):
        while not self.stop.is_set():
            self.owner.poll(self.serial, release_for_flash=self.release)
            self.stop.wait(0.002)

    def test_lease_ack_closes_com_and_excludes_other_proxies_and_flashers(self):
        proxy = serial_owner.SerialProxyClient("COM7", port=self.endpoint)
        self.addCleanup(proxy.close)
        lease = serial_owner.SerialFlashLease.acquire("COM7", required=True, port=self.endpoint)
        self.addCleanup(lease.close)
        self.assertTrue(self.closed.is_set())
        self.assertTrue(self.owner.flash_leased)
        self.assertFalse(self.owner.has_client)
        with self.assertRaises(serial_owner.SerialPortLeasedError):
            serial_owner.SerialProxyClient("COM7", port=self.endpoint)
        with self.assertRaises(serial_owner.SerialPortLeasedError):
            serial_owner.SerialFlashLease.acquire("COM7", required=True, port=self.endpoint)
        self.assertTrue(self.owner.flash_leased)
        self.release.assert_called_once()
        lease.close()
        restored = serial_owner.SerialProxyClient("COM7", port=self.endpoint)
        self.addCleanup(restored.close)
        self.assertFalse(self.owner.flash_leased)
        self.assertTrue(self.owner.has_client)

    def test_silent_agent_with_active_lease_never_opens_direct_com(self):
        import importlib
        from functools import partial
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
            main = importlib.import_module("main")
        gui = next(c for c in vars(main).values() if isinstance(c, type)
                   and "connect_to_port" in c.__dict__)
        lease = serial_owner.SerialFlashLease.acquire("COM7", required=True, port=self.endpoint)
        assert lease is not None
        self.addCleanup(lease.close)
        self.stop.set()
        self.thread.join(1)
        self.assertFalse(self.thread.is_alive())
        self.assertTrue(self.owner.flash_leased)
        # The listener stays open and TCP connects, but no handshake is serviced.
        port = SimpleNamespace(device="COM7", vid=0x303a, pid=0x1001, serial_number="ESP")
        recovery = main.PortRecovery()
        self.assertTrue(recovery.remember([port], "COM7"))
        controller = SimpleNamespace(
            dashboard=SimpleNamespace(maintenance_panel=SimpleNamespace(usb_flash_active=False)),
            _lan_request=None, port=None, recovery=recovery,
            _usb_ports=lambda: [port],
            _wait_for_usb=Mock(),
        )
        with patch.object(main, "SerialProxyClient", partial(main.SerialProxyClient, port=self.endpoint)), \
                patch.object(main.serial, "Serial") as physical:
            self.assertFalse(gui.connect_to_port(controller, "COM7", quiet=True))
            physical.assert_not_called()
        controller._wait_for_usb.assert_called_once_with("COM7", "агент не підтвердив доступ до COM", leased=False)
        self.assertTrue(self.owner.flash_leased)

    def test_proxy_gets_explicit_nonownership_for_different_com(self):
        with self.assertRaises(serial_owner.SerialPortUnownedError):
            serial_owner.SerialProxyClient("COM8", port=self.endpoint)

    def test_release_error_keeps_proxy_and_does_not_grant_lease(self):
        proxy = serial_owner.SerialProxyClient("COM7", port=self.endpoint)
        self.addCleanup(proxy.close)
        self.release.side_effect = OSError("close failed")
        with self.assertRaises(ConnectionError):
            serial_owner.SerialFlashLease.acquire("COM7", required=True, port=self.endpoint)
        self.assertFalse(self.owner.flash_leased)
        self.assertTrue(self.owner.has_client)
        proxy.write(b"STATUS\n")
        deadline = time.monotonic() + 1
        while not self.serial.write.called and time.monotonic() < deadline:
            self.stop.wait(0.002)
        self.serial.write.assert_called_once_with(b"STATUS\n")

    def test_direct_usb_accepts_other_com_but_proxy_must_not(self):
        self.assertIsNone(serial_owner.SerialFlashLease.acquire("COM8", required=False, port=self.endpoint))
        with self.assertRaises(ConnectionError):
            serial_owner.SerialFlashLease.acquire("COM8", required=True, port=self.endpoint)
        self.release.assert_not_called()

    def test_direct_usb_can_proceed_without_agent_but_proxy_must_not(self):
        with patch.object(socket, "create_connection", side_effect=ConnectionRefusedError):
            self.assertIsNone(serial_owner.SerialFlashLease.acquire("COM7", required=False, port=self.endpoint))
            with self.assertRaises(ConnectionError):
                serial_owner.SerialFlashLease.acquire("COM7", required=True, port=self.endpoint)

    def test_connect_timeout_does_not_authorize_direct_flash(self):
        with patch.object(socket, "create_connection", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                serial_owner.SerialFlashLease.acquire("COM7", required=False, port=self.endpoint)

    def test_direct_usb_does_not_bypass_refused_release_from_running_agent(self):
        self.release.side_effect = OSError("close failed")
        with self.assertRaisesRegex(ConnectionError, "не підтвердив"):
            serial_owner.SerialFlashLease.acquire("com7", required=False, port=self.endpoint)
        self.assertFalse(self.owner.flash_leased)
        self.release.assert_called_once()


class AgentFlashHandoffTests(unittest.TestCase):
    def test_agent_closes_com_before_yielding_and_only_reopens_after_lease(self):
        from pc_app import agent

        settings = Mock()
        settings.value.side_effect = lambda key, default=None: "COM7" if key == "port" else default
        owner = Mock(has_client=False, flash_leased=False)
        opened = [Mock(in_waiting=0), Mock(in_waiting=0)]
        for port in opened:
            port.read.return_value = b""
        ticks = iter((1.0, 2.0, 20.0, 21.0, 22.0))
        phases = iter(("normal", "grant", "held", "released", "restored"))

        def poll(output, *, release_for_flash):
            phase = next(phases)
            if phase == "grant":
                self.assertIs(output.port, opened[0])
                release_for_flash()
                opened[0].close.assert_called_once()
                owner.flash_leased = True
            if phase in ("held", "released"):
                self.assertIsNone(output)
                self.assertEqual(serial_open.call_count, 1)
            if phase == "released":
                owner.flash_leased = False
            if phase == "restored":
                self.assertIs(output.port, opened[1])
                raise KeyboardInterrupt

        owner.poll.side_effect = poll
        listener = Mock(sock=None, error="")
        with (
            patch("PySide6.QtCore.QSettings", return_value=settings),
            patch("serial.Serial", side_effect=opened) as serial_open,
            patch.object(agent, "SerialOwnerServer", return_value=owner),
            patch.object(agent, "AgentE131Listener", return_value=listener),
            patch.object(agent, "NwinfoSensorSampler"), patch.object(agent, "ThreadPoolExecutor"),
            patch.object(agent, "LoopbackAudioCapture"), patch.object(agent, "TelemetryStore"),
            patch.object(agent, "setup_logging"),
            patch.object(agent, "time", Mock(monotonic=lambda: next(ticks))),
        ):
            self.assertEqual(agent.run_agent(), 0)
        self.assertEqual(serial_open.call_count, 2)
        opened[0].read.assert_called_once()
        opened[1].close.assert_called_once()


class DesktopFlashHandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from pc_app import maintenance_ui as ui
        self.ui = ui
        self.port = object.__new__(serial_owner.SerialProxyClient)
        self.port.port = "COM7"
        self.controller = SimpleNamespace(
            port=self.port, port_box=Mock(), settings=Mock(), log=Mock(), send=Mock(return_value=True),
            connect_to_port=Mock(return_value=True),
            recovery=SimpleNamespace(identity=object()),
            resolve_usb_restore_port=Mock(return_value="COM7"),
            dashboard=SimpleNamespace(current_pc_state="off", pc_state_updated_at=time.monotonic()),
        )
        self.controller.port_box.currentData.return_value = "COM99"
        self.controller.disconnect = Mock(side_effect=lambda **_: setattr(self.controller, "port", None))
        self.panel = ui.MaintenancePanel(self.controller)
        self.addCleanup(self.panel.close)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.image = Path(directory.name) / "firmware.bin"
        self.image.write_bytes(make_test_image())
        self.panel.firmware_path = str(self.image)
        self.panel.selected_sha256 = ui.inspect_flash_image(str(self.image))[0]

    def test_declining_latest_usb_confirmation_on_proxy_never_releases_or_writes(self):
        self.panel.set_device_version({"VERSION": "13", "RELEASE": "v1.0.1"})
        with (
            patch.object(self.ui.QMessageBox, "warning", return_value=self.ui.QMessageBox.StandardButton.No) as consent,
            patch.object(self.ui, "LatestApplicationWorker") as download,
            patch.object(serial_owner.SerialFlashLease, "acquire") as lease,
        ):
            self.panel.start_latest("usb")
            self.controller.send.assert_called_once_with("OTA?")
            consent.assert_not_called()
            self.panel.handle_ota_line(f"OTA TARGET={self.ui.FIRMWARE_TARGET} READY=1 ENABLED=1 ACTIVE=65536")
            self.app.processEvents()
            self.assertIn("COM7", consent.call_args.args[2])
        download.assert_not_called()
        lease.assert_not_called()
        self.controller.disconnect.assert_not_called()

    def test_confirmed_latest_usb_writes_only_verified_active_slot_then_restores(self):
        from pc_app import github_update_ui
        from pc_app.tests.test_firmware_update import make_partition_table

        self.panel.set_device_version({"VERSION": "13", "RELEASE": "v1.0.1"})
        payload = self.image.read_bytes()
        release = github_update_ui.Release("v1.0.2", "", {})
        lease = Mock()
        writes = []

        def download(_release, component, path, *, application):
            self.assertEqual(component, "firmware")
            self.assertTrue(application)
            self.assertIs(self.controller.port, self.port)
            Path(path).write_bytes(payload)
            return self.panel.selected_sha256, len(payload)

        def esptool_main(args):
            lease.close.assert_not_called()
            writes.append(args)
            if "read_flash" in args:
                Path(args[-1]).write_bytes(make_partition_table())

        with (
            patch.object(self.ui.QMessageBox, "warning", return_value=self.ui.QMessageBox.StandardButton.Yes) as consent,
            patch.object(github_update_ui, "latest_release", return_value=release),
            patch.object(github_update_ui, "download_release", side_effect=download),
            patch.object(serial_owner.SerialFlashLease, "acquire", return_value=lease) as acquire,
            patch.dict(sys.modules, {"esptool": SimpleNamespace(main=esptool_main)}),
        ):
            self.panel.start_latest("usb")
            self.panel.handle_ota_line(f"OTA TARGET={self.ui.FIRMWARE_TARGET} READY=1 ENABLED=1 ACTIVE=4259840")
            self.app.processEvents()
            download_worker = self.panel.github_updates.worker
            assert download_worker is not None
            self.assertTrue(download_worker.wait(2000))
            self.app.processEvents()
            worker = self.panel.worker
            self.assertIsNotNone(worker, self.panel.status.text())
            assert worker is not None
            self.assertTrue(worker.wait(2000))
            self.app.processEvents()
        consent.assert_called_once()
        acquire.assert_called_once_with("COM7", required=True)
        lease.close.assert_called_once()
        self.assertEqual(writes[0][-4:-1], ["read_flash", "0x8000", "0x1000"])
        self.assertEqual(writes[1][-3:-1], ["write_flash", "0x410000"])
        self.assertEqual(len(writes), 2)
        self.controller.connect_to_port.assert_called_once_with("COM7", quiet=True)
        self.assertEqual(self.panel._expected_version, release.tag)
        self.assertFalse(self.panel.busy())

    def test_refused_lease_cannot_reach_esptool_but_original_port_is_restored(self):
        with (
            patch.object(serial_owner.SerialFlashLease, "acquire", side_effect=ConnectionError("agent declined")),
            patch.dict(sys.modules, {"esptool": SimpleNamespace(main=Mock())}),
        ):
            self.assertTrue(self.panel.flash())
            worker = self.panel.worker
            assert worker is not None
            self.assertTrue(worker.wait(2000))
            self.app.processEvents()
            sys.modules["esptool"].main.assert_not_called()
        self.controller.connect_to_port.assert_called_once_with("COM7", quiet=True)
        self.assertIn("agent declined", self.panel.status.text())

    def test_power_on_and_changed_image_never_start_handoff(self):
        with patch.object(serial_owner.SerialFlashLease, "acquire") as acquire:
            self.controller.dashboard.current_pc_state = "on"
            self.assertFalse(self.panel.flash())
            self.assertIn("ПК увімкнений", self.panel.status.text())

            self.controller.dashboard.current_pc_state = "off"
            self.image.write_bytes(make_test_image(content=bytes.fromhex("3254cdab") + bytes(2300)))
            self.assertFalse(self.panel.flash())
            self.assertIn("Файл прошивки змінився", self.panel.status.text())
        acquire.assert_not_called()
        self.controller.disconnect.assert_not_called()

    def test_restore_rebinds_version_confirmation_to_renumbered_com(self):
        self.controller.port = None
        identity = self.panel._usb_restore_identity = self.controller.recovery.identity
        self.controller.resolve_usb_restore_port.return_value = "COM9"
        self.panel._usb_version_check = self.ui.VersionCheck("v1.0.46", "COM7", "aabbccddeeff")
        target = self.panel._usb_restore_target = ("COM7", "written")
        with patch.object(self.panel, "_wait_for_version") as wait:
            self.panel._restore_usb_connection(target)
        self.controller.resolve_usb_restore_port.assert_called_once_with(identity)
        self.controller.connect_to_port.assert_called_once_with("COM9", quiet=True)
        self.assertEqual(wait.call_args.args[0].com, "COM9")
        self.assertEqual(wait.call_args.args[0].identifier, "aabbccddeeff")

    def test_restore_never_opens_unresolved_old_com(self):
        self.controller.port = None
        self.controller.resolve_usb_restore_port.return_value = None
        target = self.panel._usb_restore_target = ("COM7", "written")
        self.panel._restore_usb_connection(target, attempts=1)
        self.controller.connect_to_port.assert_not_called()

    def test_retry_reconnects_same_port_when_it_reappears(self):
        self.controller.port = None
        self.panel.status.setText("result")
        target = self.panel._usb_restore_target = ("COM7", "result")
        self.controller.connect_to_port.side_effect = [False, True]
        with patch.object(self.ui.QTimer, "singleShot") as schedule:
            self.panel._restore_usb_connection(target)
            self.assertIn("відновлюємо COM7", self.panel.status.text())
            schedule.assert_called_once()
            delay, context, callback = schedule.call_args.args
            self.assertEqual(delay, 1000)
            self.assertIs(context, self.panel)
            callback()
        self.assertEqual(self.controller.connect_to_port.call_args_list, [call("COM7", quiet=True)] * 2)
        self.assertEqual(self.panel.status.text(), "result")
        self.assertIsNone(self.panel._usb_restore_target)

    def test_worker_returns_selected_port_on_success_and_esptool_failure(self):
        for failure in (None, RuntimeError("simulated USB failure")):
            with self.subTest(failure=failure):
                self.controller.port = self.port
                lease = Mock()
                writes = []

                def write_flash(args):
                    self.assertTrue(self.panel.usb_flash_active)
                    self.assertIsNone(self.controller.port)
                    lease.close.assert_not_called()
                    writes.append(args)
                    if failure:
                        raise failure

                def reconnect(port, *, quiet):
                    lease.close.assert_called_once()
                    self.assertFalse(self.panel.usb_flash_active)
                    self.assertTrue(quiet)
                    self.assertEqual(port, "COM7")
                    return True

                self.controller.connect_to_port.side_effect = reconnect
                self.controller.connect_to_port.reset_mock()
                with (
                    patch.object(serial_owner.SerialFlashLease, "acquire", return_value=lease) as acquire,
                    patch.dict(sys.modules, {"esptool": SimpleNamespace(main=write_flash)}),
                ):
                    self.assertTrue(self.panel.flash())
                    worker = self.panel.worker
                    assert worker is not None
                    self.assertTrue(worker.wait(2000))
                    self.app.processEvents()
                acquire.assert_called_once_with("COM7", required=True)
                self.assertEqual(len(writes), 1)
                self.assertEqual(writes[0][-3:-1], ["write_flash", "0x10000"])
                self.controller.connect_to_port.assert_called_once_with("COM7", quiet=True)
                self.assertIn(str(failure) if failure else "Прошивку записано", self.panel.status.text())
