"""Exercise the Windows lifecycle without touching a live task or COM port."""
import errno
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
import subprocess
from threading import Event, Thread
from unittest.mock import Mock, patch

from pc_app.light import __main__ as cli
from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial


class WindowsLifecycleTest(unittest.TestCase):
    def test_start_in_tray_is_a_verified_relaunch_flag(self):
        from pc_app import windows_updater
        args = [windows_updater.INSTALL_FLAG, 'fixture']
        with patch.object(windows_updater, 'run_helper', return_value=0) as helper:
            self.assertEqual(cli.main(args), 0)
        self.assertIn('--start-in-tray', helper.call_args.kwargs['allowed_restart_args'])

    def test_tray_state_reads_no_ports_and_sends_no_commands(self):
        ports, opener = Mock(), Mock()
        controller = LightSerial(ports, opener)
        with create_server(controller, port=0) as server:
            self.assertEqual(server.tray_state(), 'Waiting for controller')
        ports.assert_not_called()
        opener.assert_not_called()

    def test_logon_task_uses_current_sid_limited_interactive_and_no_implicit_start(self):
        from pc_app.light.windows_host import task_script
        script = task_script('enable', r"C:\Apps\Fan'RGB\FanARGBLight.exe", openrgb=True)
        for required in ('-RunLevel Limited', '-LogonType Interactive', '-MultipleInstances IgnoreNew',
                         '-AtLogOn -User $user', '$identity.User.Value', "Fan''RGB", '--start-in-tray --openrgb'):
            self.assertIn(required, script)
        for forbidden in ('-Force', 'Start-ScheduledTask', 'Stop-ScheduledTask', 'Highest'):
            self.assertNotIn(forbidden, script)
        remove = task_script('remove', r'C:\Apps\FanARGBLight.exe')
        self.assertIn('if ($owned)', remove)
        self.assertNotIn('Stop-ScheduledTask', remove)

    def test_logon_ownership_resolves_principal_and_trigger_accounts_by_sid(self):
        from pc_app.light.windows_host import task_script
        for action in ('status', 'enable', 'remove', 'test'):
            script = task_script(action, r'C:\Apps\FanARGBLight.exe')
            self.assertIn('NTAccount', script)
            self.assertIn('SecurityIdentifier', script)
            self.assertIn('(Test-LightTaskUser $task.Principal.UserId)', script)
            self.assertIn('(Test-LightTaskUser $task.Triggers[0].UserId)', script)
            self.assertNotIn('$task.Principal.UserId -in @($user,$sid)', script)

    def test_logon_task_preserves_sdk_only_and_combined_launch_flags(self):
        from pc_app.light.windows_host import LogonTask
        with patch('pc_app.light.windows_host.run_scheduler') as run:
            for e131, sdk, arguments in ((False, False, ''), (True, False, ' --openrgb'),
                                        (False, True, ' --openrgb-sdk'),
                                        (True, True, ' --openrgb --openrgb-sdk')):
                with self.subTest(e131=e131, sdk=sdk):
                    task = LogonTask(openrgb=e131, openrgb_sdk=sdk)
                    task.executable = r'C:\Apps\FanARGBLight.exe'
                    task.change('enable')
                    self.assertIn(f"$arguments='--start-in-tray{arguments}';", run.call_args.args[0])

    def test_enable_reconciles_owned_arguments_and_test_requires_exact_arguments(self):
        from pc_app.light.windows_host import task_script
        exe = r'C:\Apps\FanARGBLight.exe'
        enable = task_script('enable', exe)
        self.assertIn("if ($task -and !$owned) {throw", enable)
        self.assertIn('if (!$matchesLaunch) {Set-ScheduledTask -TaskPath $task.TaskPath -TaskName $task.TaskName -Action $run', enable)
        self.assertIn("if ($task.State -eq 'Disabled') {Enable-ScheduledTask -InputObject $task", enable)
        self.assertIn("elseif (!$matchesLaunch) {'arguments_changed'}", task_script('status', exe))
        self.assertIn("-or !$matchesLaunch", task_script('test', exe))
        self.assertNotIn('Set-ScheduledTask', task_script('remove', exe))

    def test_generated_powershell_runs_all_flag_transitions_with_stub_scheduler(self):
        from pc_app.light.windows_host import task_script
        powershell = shutil.which('pwsh') or shutil.which('powershell')
        if powershell is None:
            self.skipTest('PowerShell is required for the in-memory scheduler fixture')
        modes = [(False, False), (True, False), (False, True), (True, True)]
        arguments = ['--start-in-tray', '--start-in-tray --openrgb', '--start-in-tray --openrgb-sdk',
                     '--start-in-tray --openrgb --openrgb-sdk']
        scripts = [{action: task_script(action, r'C:\Apps\FanARGBLight.exe', openrgb=e131, openrgb_sdk=sdk)
                    for action in ('enable', 'status', 'test', 'remove')} for e131, sdk in modes]
        reply = subprocess.run([powershell, '-NoProfile', '-NonInteractive', '-File',
                                str(Path(__file__).with_name('light_logon_stub.ps1'))],
                               input=json.dumps(dict(scripts=scripts, args=arguments)), capture_output=True,
                               encoding='utf-8', timeout=15)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertIn('Autostart transitions passed with stub Task Scheduler.', reply.stdout)

    def test_logon_test_run_rechecks_task_and_requires_ready(self):
        from pc_app.light.windows_host import task_script
        script = task_script('test', r'C:\Apps\FanARGBLight.exe')
        self.assertIn("!$owned -or $task.State -ne 'Ready'", script)
        self.assertIn('Start-ScheduledTask -InputObject $task', script)
        self.assertNotIn('Register-ScheduledTask', script)

    def test_windows_share_one_server_even_when_loopback_is_already_owned(self):
        controller = LightSerial(Mock(return_value=[]), Mock())
        with create_server(controller, port=0) as server:
            with self.assertRaises(OSError) as error:
                create_server(controller, port=server.server_port)
            if not getattr(error.exception, 'winerror', None):
                self.assertEqual(error.exception.errno, errno.EADDRINUSE)
        controller._open.assert_not_called()

    def test_tray_stop_releases_the_single_owner_after_server_shutdown(self):
        from pc_app.light.tray import run_event_loop
        events = []
        serving, stopped = Event(), Event()
        def serve_forever(**_):
            events.append('serving')
            serving.set()
            self.assertTrue(stopped.wait(3))
            events.append('served')
        server = Mock(serve_forever=serve_forever, shutdown=stopped.set)
        def exec_loop():
            self.assertTrue(serving.wait(3))
            events.append('exit')
            return 0
        app = Mock(exec=exec_loop)
        self.assertEqual(run_event_loop(app, server, 0.5, timer_factory=Mock()), 0)
        self.assertEqual(events, ['serving', 'exit', 'served'])

    def test_native_qt_loop_releases_real_loopback_listener(self):
        try:
            from PySide6.QtCore import QTimer
            from PySide6.QtWidgets import QApplication
        except ImportError as exc:
            self.skipTest(str(exc))
        from pc_app.light.tray import run_event_loop
        if QApplication.instance() is None and not os.environ.get('QT_QPA_PLATFORM'):
            os.environ['QT_QPA_PLATFORM'] = 'offscreen'
        app = QApplication.instance() or QApplication([])
        controller = LightSerial(Mock(return_value=[]), Mock())
        with create_server(controller, port=0) as server:
            port = server.server_port
            QTimer.singleShot(50, app.quit)
            self.assertEqual(run_event_loop(app, server, 0.01, timer_factory=QTimer), 0)
        with create_server(controller, port=port):
            controller._open.assert_not_called()

    @patch('pc_app.autostart.is_elevated', return_value=False)
    def test_helper_lifecycle_requires_confirmation_and_does_not_claim_completion(self, _elevated):
        from pc_app.light.windows_host import WindowsHost
        entered = Event()
        task = Mock(status=Mock(return_value='Ready'))
        install = Mock(side_effect=lambda _: entered.set())
        remove = Mock()
        with TemporaryDirectory() as directory:
            bundle = Path(directory)
            (bundle / 'SensorHelper.exe').touch()
            with WindowsHost(task, bundle=bundle, install=install, remove=remove,
                             helper_status=lambda: 'not_configured') as host:
                host.wait()
                with self.assertRaisesRegex(ValueError, 'confirmation'):
                    host.submit('helper_install', False)
                install.assert_not_called()
                host.submit('helper_install', True)
                self.assertTrue(entered.wait(3))
                host.wait()
                state = host.snapshot()
                self.assertEqual(state['helper_task'], 'not_configured')
                self.assertEqual(state['receipt'], 'uac_requested')
                install.assert_called_once_with(bundle)
                host.submit('helper_remove', True)
                host.wait()
                remove.assert_called_once_with()

    def test_helper_actions_refuse_to_skip_the_uac_prompt_from_elevated_light(self):
        from pc_app.light.windows_host import WindowsHost
        remove = Mock()
        with patch('pc_app.autostart.is_elevated', return_value=True):
            with WindowsHost(Mock(), remove=remove, helper_status=lambda: 'Ready') as host:
                host.wait()
                with self.assertRaisesRegex(OSError, 'without elevation'):
                    host.submit('helper_remove', True)
        remove.assert_not_called()

    def test_elevated_helper_scripts_recheck_exact_root_task_and_only_restart_a_stopped_helper(self):
        from pc_app import autostart
        with TemporaryDirectory() as directory:
            script = autostart.build_sensor_helper_install_script(str(Path(directory) / 'p.zip'), 'a' * 64, r'PC\User')
        remove = autostart.build_sensor_helper_remove_script(r'PC\User')
        for operation in (script, remove):
            self.assertIn("-TaskPath '\\' -TaskName 'FanARGB Sensor Helper'", operation)
            self.assertIn('$identity.User.Value', operation)
            self.assertIn('@($task.Actions).Count -ne 1', operation)
        self.assertIn('if ($stoppedTask -and ', script)

    @unittest.skipUnless(os.name == 'nt', 'requires Windows account-to-SID lookup')
    def test_helper_task_sid_equivalence_preserves_status_and_elevated_ownership(self):
        from pc_app import autostart
        from pc_app.light.windows_host import helper_task_status
        with patch('pc_app.light.windows_host.run_scheduler') as run:
            helper_task_status()
        scripts = dict(status=run.call_args.args[0], guard=autostart._sensor_helper_task_guard(),
                       remove=autostart.build_sensor_helper_remove_script(r'WrongPC\WrongUser'))
        command, args = autostart.scheduler_command(
            '[Console]::In.ReadToEnd() | & ' +
            autostart.ps_quote(str(Path(__file__).with_name('light_helper_stub.ps1'))))
        reply = subprocess.run([command, *args], input=json.dumps(scripts), capture_output=True,
                               encoding='utf-8', timeout=20)
        self.assertEqual(reply.returncode, 0, reply.stdout + reply.stderr)
        self.assertIn('Helper task ownership cases passed with stub Task Scheduler.', reply.stdout)

    @unittest.skipUnless(os.name == 'nt', 'requires Windows PowerShell (syntax only; no task operations)')
    def test_windows_powershell_parses_lifecycle_scripts_without_running_them(self):
        from pc_app import autostart
        from pc_app.light.windows_host import task_script
        with TemporaryDirectory() as directory:
            scripts = [task_script(action, r"C:\Apps\Fan'RGB\FanARGBLight.exe")
                       for action in ('status', 'enable', 'test', 'remove')]
            scripts += [autostart.build_sensor_helper_install_script(str(Path(directory) / 'h.zip'), 'a' * 64, r'PC\User'),
                        autostart.build_sensor_helper_remove_script(r'PC\User')]
            command, args = autostart.scheduler_command(
                '$ErrorActionPreference="Stop"; foreach ($script in (ConvertFrom-Json ([Console]::In.ReadToEnd()))) '
                '{[scriptblock]::Create($script) | Out-Null}; "Parsed"')
            reply = subprocess.run([command, *args], input=json.dumps(scripts), capture_output=True,
                                   encoding='utf-8', timeout=10)
            self.assertEqual(reply.returncode, 0, reply.stderr)
            self.assertEqual(reply.stdout.strip(), 'Parsed')

    def test_host_action_requires_same_origin_and_does_not_touch_usb(self):
        host = Mock()
        controller = LightSerial(Mock(return_value=[]), Mock())
        with create_server(controller, port=0) as server:
            server.windows_host = host
            worker = Thread(target=server.serve_forever)
            worker.start()
            client = HTTPConnection('127.0.0.1', server.server_port, timeout=3)
            try:
                def post(origin, confirm):
                    client.request('POST', '/api/windows-host', json.dumps(dict(action='helper_install', confirm=confirm)),
                                   {'Origin': origin, 'Content-Type': 'application/json', 'X-Light-USB-Session': 'wrong'})
                    response = client.getresponse()
                    response.read()
                    return response.status
                self.assertEqual(post('http://example.invalid', True), 403)
                host.submit.assert_not_called()
                self.assertEqual(post(server.origin, True), 202)
                host.submit.assert_called_once_with('helper_install', True)
            finally:
                client.close()
                server.shutdown()
                worker.join()
        controller._open.assert_not_called()
