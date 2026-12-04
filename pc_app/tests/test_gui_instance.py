"""Exercise real GUI startup and local IPC across offscreen processes, without hardware."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

try:
    import PySide6.QtWidgets
    import pyqtgraph
    import serial
except ImportError:
    HAS_GUI = False
else:
    HAS_GUI = True


def launch_probe():
    from PySide6.QtCore import QStandardPaths, QTimer
    from PySide6.QtWidgets import QApplication, QMainWindow

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import agent
    import main
    import startup_update_ui
    import windows_updater

    root, label, *args = sys.argv[2:]
    root = Path(root)

    def mark(event, content=""):
        (root / f"{label}-{event}").write_text(content, encoding="ascii")

    class Window(QMainWindow):
        def __init__(self):
            mark("constructed")
            super().__init__()
            self.tray_icon = Mock(isVisible=lambda: True)  # Offscreen has no system tray.
            self.commands = QTimer(self, interval=10)
            self.commands.timeout.connect(self.poll_commands)
            self.commands.start()

        def restore_last_connection(self):
            mark("restore-connection")  # Do not attempt a real connection.

        def _restore_from_tray(self):
            main_restore(self)
            with (root / f"{label}-activated").open("a", encoding="ascii") as output:
                output.write(f"{int(self.isVisible())} {int(self.isMinimized())}\n")

        def poll_commands(self):
            for command in ("minimize", "quit", "tray-quit"):
                request = root / f"{label}-{command}"
                if not request.exists():
                    continue
                request.unlink()
                if command == "minimize":
                    self.showMinimized()
                    mark("minimized", str(int(self.isMinimized())))
                elif command == "tray-quit":
                    main_tray_exit(self)
                else:
                    QApplication.instance().quit()

    def create_application(argv):
        mark("qapplication")
        return QApplication(argv)

    def forbidden(*args, **kwargs):
        raise AssertionError("probe must not open real telemetry or COM")

    main_restore = main.FanArgbWindow._restore_from_tray
    main_tray_exit = main.FanArgbWindow._exit_from_tray
    sys.argv = ["FanARGBControl", *args, windows_updater.SKIP_FLAG]
    application_factory = Mock(side_effect=create_application)
    application_factory.instance.side_effect = QApplication.instance
    with (patch.object(QStandardPaths, "writableLocation", return_value=str(root)),
          patch.object(main, "QApplication", application_factory),
          patch.object(main, "FanArgbWindow", Window),
          patch.object(main, "TelemetryStore", side_effect=forbidden),
          patch.object(main.serial, "Serial", side_effect=forbidden),
          patch.object(agent, "run_agent", side_effect=lambda: mark("headless") or 17),
          patch.object(windows_updater, "run_helper", side_effect=lambda _: mark("installer") or 18),
          patch.object(windows_updater, "supported", return_value=True),
          patch.object(windows_updater, "acknowledge_startup", side_effect=lambda *_: mark("attested")),
          patch.object(startup_update_ui.StartupUpdater, "check", side_effect=forbidden)):
        mark("prepared")
        deadline = time.monotonic() + 12
        while not (root / "go").exists():
            if time.monotonic() > deadline:
                raise TimeoutError("probe never released from launch barrier")
            time.sleep(.01)
        main.main()


@unittest.skipUnless(HAS_GUI, "GUI dependencies not yet installed")
class GuiInstanceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="fg-")))

    def spawn(self, label, *args):
        log = self.enterContext((self.root / f"{label}.log").open("w", encoding="utf-8"))
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--probe", str(self.root), label, *args],
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
            stdout=log, stderr=subprocess.STDOUT,
        )
        self.addCleanup(self.stop, process)
        return process

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)

    def logs(self):
        return "\n".join(f"{p.name}: {p.read_text(encoding='utf-8', errors='replace')}"
                         for p in self.root.glob("*.log"))

    def until(self, predicate, message):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.02)
        self.fail(f"{message}\n{self.logs()}")

    def marker(self, label, event):
        return self.root / f"{label}-{event}"

    def wait_marker(self, label, event):
        marker = self.marker(label, event)
        self.until(marker.exists, f"missing {marker.name}")
        return marker

    def assert_exit(self, process, code):
        self.until(lambda: process.poll() is not None, "launch did not exit")
        self.assertEqual(process.returncode, code, self.logs())

    def test_duplicate_launch_restores_tray_then_minimized_window_without_constructing_gui(self):
        primary = self.spawn("primary", "--start-in-tray")
        (self.root / "go").touch()
        self.wait_marker("primary", "constructed")

        first = self.spawn("first")
        self.assert_exit(first, 0)
        activation = self.wait_marker("primary", "activated")
        self.assertEqual(activation.read_text().splitlines(), ["1 0"])
        self.assertFalse(self.marker("first", "qapplication").exists())
        self.assertFalse(self.marker("first", "constructed").exists())
        self.assertFalse(self.marker("first", "restore-connection").exists())

        self.marker("primary", "minimize").touch()
        self.until(lambda: self.marker("primary", "minimized").exists()
                   and self.marker("primary", "minimized").read_text() == "1", "could not minimize")
        second = self.spawn("second")
        self.assert_exit(second, 0)
        self.assertEqual(activation.read_text().splitlines(), ["1 0", "1 0"])
        self.assertFalse(self.marker("second", "qapplication").exists())

        self.marker("primary", "quit").touch()
        self.assert_exit(primary, 0)
        replacement = self.spawn("replacement")
        self.wait_marker("replacement", "constructed")
        self.marker("replacement", "quit").touch()
        self.assert_exit(replacement, 0)

    def test_duplicate_verification_launch_cannot_attest_or_activate_existing_gui(self):
        from pc_app.windows_updater import GUI_VERIFY_BLOCKED_EXIT, VERIFY_FLAG

        (self.root / "go").touch()
        primary = self.spawn("primary")
        self.wait_marker("primary", "constructed")
        verifying = self.spawn("verifying", VERIFY_FLAG, str(self.root), "a" * 32)
        self.assert_exit(verifying, GUI_VERIFY_BLOCKED_EXIT)
        self.assertFalse(self.marker("primary", "activated").exists())
        for event in ("attested", "constructed", "qapplication", "restore-connection"):
            self.assertFalse(self.marker("verifying", event).exists())
        self.marker("primary", "quit").touch()
        self.assert_exit(primary, 0)

    def test_verification_can_attest_when_it_owns_the_gui(self):
        from pc_app.windows_updater import VERIFY_FLAG

        (self.root / "go").touch()
        verifying = self.spawn("verifying", VERIFY_FLAG, str(self.root), "a" * 32)
        self.wait_marker("verifying", "attested")
        self.marker("verifying", "quit").touch()
        self.assert_exit(verifying, 0)

    def test_headless_and_installer_modes_bypass_gui_lock(self):
        from pc_app.windows_updater import INSTALL_FLAG

        (self.root / "go").touch()
        primary = self.spawn("primary")
        self.wait_marker("primary", "constructed")
        headless = self.spawn("agent", "--headless")
        installer = self.spawn("helper", INSTALL_FLAG)
        self.assert_exit(headless, 17)
        self.assert_exit(installer, 18)
        self.wait_marker("agent", "headless")
        self.wait_marker("helper", "installer")
        for label in ("agent", "helper"):
            self.assertFalse(self.marker(label, "qapplication").exists())
        self.assertFalse(self.marker("primary", "activated").exists())
        self.marker("primary", "quit").touch()
        self.assert_exit(primary, 0)

    def test_concurrent_initial_launches_construct_one_gui(self):
        launches = {label: self.spawn(label) for label in ("one", "two", "three")}
        for label in launches:
            self.wait_marker(label, "prepared")
        (self.root / "go").touch()
        self.until(lambda: sum(proc.poll() is not None for proc in launches.values()) == 2,
                   "concurrent launches did not leave exactly one GUI")
        owner, = [label for label, proc in launches.items() if proc.poll() is None]
        for label in launches:
            self.assertEqual(self.marker(label, "qapplication").exists(), label == owner)
            self.assertEqual(self.marker(label, "constructed").exists(), label == owner)
            if label != owner:
                self.assert_exit(launches[label], 0)
        self.assertEqual(self.wait_marker(owner, "activated").read_text().splitlines(), ["1 0"] * 2)
        self.marker(owner, "quit").touch()
        self.assert_exit(launches[owner], 0)

    def test_explicit_tray_exit_ends_hidden_gui_and_releases_ownership(self):
        (self.root / "go").touch()
        primary = self.spawn("primary", "--start-in-tray")
        self.wait_marker("primary", "restore-connection")
        self.marker("primary", "tray-quit").touch()
        self.assert_exit(primary, 0)
        replacement = self.spawn("replacement")
        self.wait_marker("replacement", "constructed")
        self.marker("replacement", "quit").touch()
        self.assert_exit(replacement, 0)

    def test_forced_termination_allows_reacquire_and_future_activation(self):
        (self.root / "go").touch()
        primary = self.spawn("primary")
        self.wait_marker("primary", "restore-connection")  # Listener and event loop are active.
        self.stop(primary)
        self.assertNotEqual(primary.returncode, 0)

        replacement = self.spawn("replacement")
        self.wait_marker("replacement", "constructed")
        duplicate = self.spawn("duplicate")
        self.assert_exit(duplicate, 0)
        self.wait_marker("replacement", "activated")
        self.assertFalse(self.marker("duplicate", "qapplication").exists())
        self.marker("replacement", "quit").touch()
        self.assert_exit(replacement, 0)


if __name__ == "__main__" and sys.argv[1:2] == ["--probe"]:
    launch_probe()
