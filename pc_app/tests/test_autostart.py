import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from pc_app.autostart import build_install_script, build_remove_script, current_task, ps_quote


class AutostartTests(unittest.TestCase):
    def test_highest_interactive_task_no_password_or_system(self):
        script = build_install_script(r"C:\Program Files\FanARGB\FanARGBControl.exe", "gui")
        self.assertIn("-RunLevel Highest", script)
        self.assertIn("-LogonType Interactive", script)
        self.assertIn("New-ScheduledTaskTrigger -AtLogOn", script)
        self.assertIn("Register-ScheduledTask", script)
        self.assertNotIn("-Password", script)
        self.assertNotIn("-User SYSTEM", script)
        self.assertNotIn("Bypass", script)
        self.assertIn("-Argument '--start-in-tray'", script)

    def test_headless_and_quoted_paths(self):
        script = build_install_script(r"C:\App O'Brien\FanARGBControl.exe", "agent")
        self.assertIn("O''Brien", script)
        self.assertIn("--headless", script)
        self.assertNotIn("--start-in-tray", script)
        self.assertEqual(ps_quote("x'y"), "'x''y'")
        self.assertIn("Unregister-ScheduledTask", build_remove_script())

    def test_bad_paths_or_modes(self):
        for path, mode in [
            ("FanARGBControl.exe", "gui"), ("C:/f/config.ini", "gui"),
            ("C:/f/a.exe", "admin-now"), ("C:/f/a.exe", ""),
        ]:
            with self.assertRaises(ValueError):
                build_install_script(path, mode)

    def test_task_status_reports_the_registered_mode_instead_of_the_selected_mode(self):
        for arguments, enabled, expected in (
            ("--start-in-tray", "true", "GUI · у треї"),
            ("--headless", "true", "Фоновий агент · без вікна й трея"),
            ("", "true", "GUI · відкрите вікно"),
            ("--something-else", "true", "невідомий режим"),
            ("--start-in-tray", "false", "вимкнено"),
        ):
            with self.subTest(arguments=arguments, enabled=enabled), \
                    patch("pc_app.autostart.os", SimpleNamespace(name="nt")):
                result = Mock(returncode=0, stdout=(
                    '<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
                    f'<Settings><Enabled>{enabled}</Enabled></Settings>'
                    f'<Actions><Exec><Arguments>{arguments}</Arguments></Exec></Actions></Task>'
                ))
                with patch("pc_app.autostart.subprocess.run", return_value=result) as run:
                    self.assertIn(expected, current_task())
                self.assertIn("/XML", run.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
