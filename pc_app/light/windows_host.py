"""A separate limited, per-user logon task for the one Light server."""
from __future__ import annotations

import ntpath
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

from .. import autostart

START_IN_TRAY = '--start-in-tray'
LOGON_ARGUMENTS = (START_IN_TRAY, START_IN_TRAY + ' --openrgb', START_IN_TRAY + ' --openrgb-sdk',
                   START_IN_TRAY + ' --openrgb --openrgb-sdk')


def task_script(action, executable, *, openrgb=False, openrgb_sdk=False):
    if action not in ('status', 'enable', 'remove', 'test'):
        raise ValueError('Unknown Light logon task action.')
    if not ntpath.isabs(executable) or ntpath.basename(executable).casefold() != 'fanargblight.exe':
        raise ValueError('The logon task requires a packaged FanARGBLight.exe.')
    args = START_IN_TRAY + (' --openrgb' if openrgb else '') + (' --openrgb-sdk' if openrgb_sdk else '')
    known = ','.join(map(autostart.ps_quote, LOGON_ARGUMENTS))
    script = (
        autostart._SCHEDULER_PREAMBLE +
        f'$exe={autostart.ps_quote(executable)};$arguments={autostart.ps_quote(args)};'
        '$identity=[Security.Principal.WindowsIdentity]::GetCurrent();'
        '$user=$identity.Name;$sid=$identity.User.Value;$name="FanARGB Light - $sid";'
        # Task Scheduler can return a bare account name even if registration
        # used DOMAIN\user. Resolve aliases to the current SID, not a name suffix.
        'function Test-LightTaskUser([string]$account) {'
        'if ([string]::IsNullOrWhiteSpace($account) -or !$sid) {return $false};'
        'if ($account -eq $sid -or $account -eq $user) {return $true};'
        'try {return [Security.Principal.NTAccount]::new($account).Translate('
        '[Security.Principal.SecurityIdentifier]).Value -eq $sid} catch {return $false}'
        '};'
        "$task=Get-ScheduledTask -ErrorAction Stop | Where-Object {$_.TaskPath -eq '\\' -and $_.TaskName -eq $name};"
        '$owned=$task -and @($task.Actions).Count -eq 1 -and $task.Actions[0].Execute -ieq $exe '
        '-and $task.Actions[0].WorkingDirectory -ieq (Split-Path -Parent $exe) '
        f'-and $task.Actions[0].Arguments -cin @({known}) '
        '-and (Test-LightTaskUser $task.Principal.UserId) -and $task.Principal.LogonType -eq \'Interactive\' '
        "-and $task.Principal.RunLevel -eq 'Limited' -and $task.Settings.MultipleInstances -eq 'IgnoreNew' "
        "-and @($task.Triggers).Count -eq 1 -and $task.Triggers[0].CimClass.CimClassName -eq 'MSFT_TaskLogonTrigger' "
        '-and (Test-LightTaskUser $task.Triggers[0].UserId);'
        '$matchesLaunch=$owned -and $task.Actions[0].Arguments -ceq $arguments;'
    )
    if action == 'enable':
        script += (
            "if ($task -and !$owned) {throw 'An existing task does not match this Light installation'};"
            "if (!(Test-Path -LiteralPath $exe -PathType Leaf)) {throw 'FanARGBLight.exe is missing'};"
            'if (!$matchesLaunch) {$run=New-ScheduledTaskAction -Execute $exe -Argument $arguments '
            '-WorkingDirectory (Split-Path -Parent $exe)};'
            'if (!$task) {'
            '$principal=New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited;'
            '$trigger=New-ScheduledTaskTrigger -AtLogOn -User $user;'
            '$settings=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries '
            '-ExecutionTimeLimit (New-TimeSpan -Seconds 0) -MultipleInstances IgnoreNew -StartWhenAvailable;'
            "Register-ScheduledTask -TaskPath '\\' -TaskName $name -Action $run -Trigger $trigger "
            '-Principal $principal -Settings $settings | Out-Null;'
            '} else {'
            'if (!$matchesLaunch) {Set-ScheduledTask -TaskPath $task.TaskPath -TaskName $task.TaskName -Action $run | Out-Null};'
            "if ($task.State -eq 'Disabled') {Enable-ScheduledTask -InputObject $task | Out-Null}};"
        )
    elif action == 'remove':
        script += (
            "if ($task -and !$owned) {throw 'An existing task does not match this Light installation'};"
            'if ($owned) {Unregister-ScheduledTask -InputObject $task -Confirm:$false};'
        )
    elif action == 'test':
        script += ("if (!$owned -or $task.State -ne 'Ready' -or !$matchesLaunch -or !(Test-Path -LiteralPath $exe -PathType Leaf)) "
                   "{throw 'The exact current-user Light task is not ready'};"
                   'Start-ScheduledTask -InputObject $task -ErrorAction Stop;')
    else:
        script += ("if (!$task) {'not_configured'} elseif (!$owned) {'mismatch'} elseif (!$matchesLaunch) {'arguments_changed'} "
                   "elseif ($task.State -eq 'Disabled') {'disabled'} else {[string]$task.State}")
    return script


def run_scheduler(script):
    command, args = autostart.scheduler_command(script)
    try:
        result = subprocess.run([command, *args], timeout=7, capture_output=True, encoding='utf-8',
                                errors='replace', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired as exc:
        raise OSError('Task Scheduler did not respond in time; refresh its status.') from exc
    if result.returncode:
        raise OSError('Task Scheduler refused the operation; check for a conflicting task or Windows policy.')
    return result.stdout.strip()


class LogonTask:
    def __init__(self, *, openrgb=False, openrgb_sdk=False):
        self.executable = str(Path(sys.executable).resolve()) if getattr(sys, 'frozen', False) else None
        self.openrgb = openrgb
        self.openrgb_sdk = openrgb_sdk

    def _run(self, action):
        if self.executable is None:
            raise OSError('The logon task requires a packaged FanARGBLight.exe.')
        script = task_script(action, self.executable, openrgb=self.openrgb, openrgb_sdk=self.openrgb_sdk)
        return run_scheduler(script)

    def status(self):
        if self.executable is None:
            return 'source_only'
        return self._run('status')

    def change(self, action):
        self._run(action)


def helper_task_status():
    # Shared main-app task; inspect its actual principal, executable and trigger.
    return run_scheduler(autostart._SCHEDULER_PREAMBLE +
        "$task=Get-ScheduledTask -ErrorAction Stop | Where-Object {$_.TaskPath -eq '\\' "
        f'-and $_.TaskName -eq {autostart.ps_quote(autostart.SENSOR_HELPER_TASK_NAME)}}};'
        "if (!$task) {'not_configured';return};"
        '$identity=[Security.Principal.WindowsIdentity]::GetCurrent();' +
        autostart._SENSOR_HELPER_USER_MATCH +
        "$exe=Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'FanARGBControl\\SensorHelper\\SensorHelper.exe';"
        'if (@($task.Actions).Count -ne 1 -or $task.Actions[0].Execute -ine $exe '
        '-or $task.Actions[0].Arguments -or $task.Actions[0].WorkingDirectory -ine (Split-Path -Parent $exe) '
        '-or !(Test-HelperTaskUser $task.Principal.UserId) '
        "-or $task.Principal.LogonType -ne 'Interactive' -or $task.Principal.RunLevel -ne 'Highest' "
        "-or $task.Settings.MultipleInstances -ne 'IgnoreNew' "
        "-or @($task.Triggers).Count -ne 1 -or $task.Triggers[0].CimClass.CimClassName -ne 'MSFT_TaskLogonTrigger' "
        "-or !(Test-HelperTaskUser $task.Triggers[0].UserId)) {'mismatch';return};"
        "if (!(Test-Path -LiteralPath $exe -PathType Leaf)) {'missing_exe';return};"
        '[string]$task.State')


class WindowsHost:
    def __init__(self, logon, *, bundle=None, install=autostart.install_sensor_helper,
                 remove=autostart.remove_sensor_helper, helper_status=helper_task_status):
        self.bundle = bundle if bundle is not None and (bundle / 'SensorHelper.exe').is_file() else None
        self.logon, self.install, self.remove, self.helper_status = logon, install, remove, helper_status
        self.lock = Lock()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='LightWindowsHost')
        self.future = None
        self.state = dict(supported=True, helper_bundle=self.bundle is not None,
                          logon='unknown', helper_task='unknown', receipt=None, error=None)

    def __enter__(self):
        self.submit('refresh', False)
        return self

    def __exit__(self, *exc):
        self.executor.shutdown(wait=True)

    def wait(self):
        if self.future is not None:
            self.future.result()

    def snapshot(self):
        with self.lock:
            return dict(self.state, pending=self.future is not None and not self.future.done())

    def submit(self, action, confirm):
        if action not in ('refresh', 'enable', 'remove', 'test', 'helper_install', 'helper_remove'):
            raise ValueError('Unknown Windows host action.')
        if type(confirm) is not bool or (action != 'refresh' and not confirm):
            raise ValueError('Explicit confirmation is required.')
        if action in ('helper_install', 'helper_remove') and autostart.is_elevated():
            raise OSError('Restart Light without elevation to use the Windows consent prompt.')
        if action == 'helper_install' and self.bundle is None:
            raise OSError('The packaged sensor helper is unavailable.')
        with self.lock:
            if self.future is not None and not self.future.done():
                raise OSError('A Windows host operation is already pending.')
            self.future = self.executor.submit(self._perform, action)

    def _perform(self, action):
        next_state: dict[str, str | None] = dict(receipt=None, error=None)
        try:
            if action in ('enable', 'remove', 'test'):
                self.logon.change(action)
                if action == 'test':
                    next_state['receipt'] = 'test_requested'
            elif action in ('helper_install', 'helper_remove'):
                current = self.helper_status()
                if current not in ('not_configured', 'Ready', 'Running', 'Disabled', 'missing_exe'):
                    raise OSError('Sensor helper task does not match the protected current-user installation.')
                if action == 'helper_install':
                    self.install(self.bundle)
                else:
                    self.remove()
                # An accepted ShellExecute is not a completed elevated action.
                next_state['receipt'] = 'uac_requested'
        except (ValueError, OSError, RuntimeError) as exc:
            next_state['error'] = str(exc)
        for field, read in (('logon', self.logon.status), ('helper_task', self.helper_status)):
            try:
                next_state[field] = read()
            except (ValueError, OSError, RuntimeError) as exc:
                next_state[field] = 'unknown'
                next_state['error'] = next_state['error'] or str(exc)
        with self.lock:
            self.state.update(next_state)
