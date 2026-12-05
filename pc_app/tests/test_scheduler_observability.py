import json
import sys
import unittest
from unittest.mock import Mock, patch

from pc_app import autostart


EXE = r"C:\Users\Fan\Desktop\FanARGBControl.exe"


def registration(name="FanARGBControl GUI", *, state="Ready", args="--start-in-tray --fanargb-skip-update"):
    return {"Name": name, "State": state, "Result": 267009, "Xml": f'''<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
      <Triggers><LogonTrigger><Delay>PT10S</Delay></LogonTrigger></Triggers>
      <Principals><Principal><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
      <Actions><Exec><Command>{EXE}</Command><Arguments>{args}</Arguments></Exec></Actions></Task>'''}


class SchedulerObservabilityTests(unittest.TestCase):
    def test_custom_gui_reports_actual_task_definition_and_result(self):
        task, = autostart.parse_scheduler_tasks(json.dumps([registration()]))
        summary = task.summary()
        for value in ('FanARGBControl GUI', 'GUI · у треї', 'Limited', EXE, 'PT10S', '0x00041301'):
            self.assertIn(value, summary)
        self.assertTrue(task.can_test_gui(EXE.lower()))
        self.assertFalse(task.can_test_gui(r'C:\Other\FanARGBControl.exe'))

    def test_running_or_headless_task_is_not_a_gui_test_candidate(self):
        for entry in (registration(state="Running"), registration(args="--headless"),
                      registration(args="--headless --start-in-tray")):
            with self.subTest(entry=entry):
                task, = autostart.parse_scheduler_tasks(json.dumps([entry]))
                self.assertFalse(task.can_test_gui(EXE))

    def test_test_script_revalidates_and_runs_only_through_scheduler(self):
        task, = autostart.parse_scheduler_tasks(json.dumps([registration()]))
        script = autostart.build_test_script(task, EXE)
        for guard in ("$task.State -ne 'Ready'", "$action.Execute -ine $exe", 'Interactive',
                      'IgnoreNew', '[Security.Principal.WindowsIdentity]::GetCurrent()',
                      'Export-ScheduledTask', 'Start-ScheduledTask -InputObject $task'):
            self.assertIn(guard, script)
        self.assertNotIn('Register-ScheduledTask', script)
        self.assertNotIn('Stop-ScheduledTask', script)
        self.assertNotIn('Start-Process', script)

    def test_limited_registration_does_not_replace_an_existing_task(self):
        script = autostart.build_install_script(EXE, 'gui-limited')
        self.assertIn('-LogonType Interactive -RunLevel Limited', script)
        self.assertIn('FanARGBControl GUI', script)
        self.assertNotIn('-Force', script)


class SchedulerSettingsTests(unittest.TestCase):
    def test_refresh_reads_status_via_async_process(self):
        from PySide6.QtCore import QEventLoop, QTimer
        from PySide6.QtWidgets import QApplication
        from pc_app import settings_widgets

        app = QApplication.instance() or QApplication([])
        panel = settings_widgets.DesktopSettingsPanel(Mock())
        self.addCleanup(panel.close)
        result = json.dumps([registration(), {"Name": "FanARGBControl Elevated"}])
        code = f"print({result!r})"
        with patch.object(settings_widgets, "scheduler_command", return_value=(sys.executable, ["-c", code])) as command, \
                patch.object(settings_widgets, "packaged_executable", return_value=EXE):
            panel.check_start_button.click()
            self.assertFalse(panel.check_start_button.isEnabled())
            loop = QEventLoop()
            process = panel._scheduler_process
            assert process is not None, panel.start_status.text()
            process.finished.connect(loop.quit)
            # The watchdog must outlast the production process timeout (10 s).
            QTimer.singleShot(15000, loop, loop.quit)
            loop.exec()
            self.assertIsNone(panel._scheduler_process, "Scheduler process did not finish")
        self.assertTrue(panel.check_start_button.isEnabled())
        self.assertIn("0x00041301", panel.start_status.text())
        self.assertIn("FanARGBControl Elevated", panel.start_status.text())
        self.assertEqual([a.text() for a in panel.test_start_menu.actions()], ["FanARGBControl GUI"])
        self.assertNotIn("Start-ScheduledTask", command.call_args.args[0])
        app.processEvents()

    def test_status_read_does_not_run_and_confirmation_controls_test(self):
        from PySide6.QtWidgets import QApplication, QMessageBox
        from pc_app import settings_widgets

        app = QApplication.instance() or QApplication([])
        with patch.object(settings_widgets, "packaged_executable", return_value=EXE):
            panel = settings_widgets.DesktopSettingsPanel(Mock())
            self.addCleanup(panel.close)
            task, = autostart.parse_scheduler_tasks(json.dumps([registration()]))
            panel._show_scheduler_status(json.dumps([registration()]))
            self.assertIn("PT10S", panel.start_status.text())
            with patch.object(panel, "_run_scheduler") as run, patch.object(QMessageBox, "question") as confirm:
                confirm.return_value = QMessageBox.StandardButton.No
                panel._test_task(task)
                run.assert_not_called()
                confirm.return_value = QMessageBox.StandardButton.Yes
                panel._test_task(task)
                self.assertIn("Start-ScheduledTask", run.call_args.args[0])
            app.processEvents()

    def test_destroying_panel_with_active_scheduler_does_not_touch_deleted_controls(self):
        from PySide6.QtWidgets import QApplication
        from shiboken6 import delete
        from pc_app import settings_widgets

        app = QApplication.instance() or QApplication([])
        panel = settings_widgets.DesktopSettingsPanel(Mock())
        # Keep the child alive until the panel shuts down, without calling Scheduler.
        code = "import sys; sys.stdin.read()"
        with patch.object(settings_widgets, "scheduler_command", return_value=(sys.executable, ["-c", code])), \
                patch.object(sys, "excepthook") as unhandled:
            panel._refresh()
            process = panel._scheduler_process
            try:
                assert process is not None, panel.start_status.text()
                self.assertTrue(process.waitForStarted(5000), process.errorString())
            finally:
                delete(panel)
            app.processEvents()
        unhandled.assert_not_called()
