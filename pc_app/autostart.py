"""Explicit opt-in Windows logon tasks, with no stored credentials.

Never bypasses UAC on registration/removal. The task uses current-user
Interactive logon; no SYSTEM account or password.
"""
from __future__ import annotations
import base64
import ctypes
from dataclasses import dataclass
import hashlib
import json
import ntpath
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile
import xml.etree.ElementTree as ET

TASK_NAME = "FanARGBControl Elevated"
GUI_TASK_NAME = "FanARGBControl GUI"
GUI_TASK_NAMES = (GUI_TASK_NAME, TASK_NAME)
SENSOR_HELPER_TASK_NAME = "FanARGB Sensor Helper"
START_IN_TRAY_FLAG = "--start-in-tray"
_SCHEDULER_PREAMBLE = "$ErrorActionPreference='Stop';$env:PSModulePath=Join-Path $PSHOME 'Modules';"


def ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def build_install_script(exe_path: str, mode: str) -> str:
    if mode not in {"gui", "agent", "gui-limited"}:
        raise ValueError("Only gui, agent and gui-limited modes are valid")
    path = Path(exe_path)
    if not (path.is_absolute() or ntpath.isabs(exe_path)) or path.suffix.lower() != ".exe":
        raise ValueError("Autostart requires an absolute path to a packaged EXE")
    executable = ps_quote(str(path))
    limited = mode == "gui-limited"
    name = ps_quote(GUI_TASK_NAME if limited else TASK_NAME)
    run_level = "Limited" if limited else "Highest"
    replace = "" if limited else "-Force "
    guard = (f"if (Get-ScheduledTask -TaskPath '\\' -TaskName {name} -ErrorAction SilentlyContinue) "
             "{throw 'Existing GUI task was not changed'};" if limited else "")
    argument = ps_quote("--headless" if mode == "agent" else START_IN_TRAY_FLAG)
    return (
        _SCHEDULER_PREAMBLE +
        f"$p={executable};"
        f"{guard}"
        "if (!(Test-Path -LiteralPath $p -PathType Leaf)) {throw 'EXE missing'};"
        "$user=[Security.Principal.WindowsIdentity]::GetCurrent().Name;"
        "$principal=New-ScheduledTaskPrincipal -UserId $user "
        f"-LogonType Interactive -RunLevel {run_level};"
        f"$action=New-ScheduledTaskAction -Execute $p -Argument {argument} "
        "-WorkingDirectory (Split-Path -Parent $p);"
        "$trigger=New-ScheduledTaskTrigger -AtLogOn -User $user;"
        "$settings=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries "
        "-DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0) "
        "-MultipleInstances IgnoreNew -StartWhenAvailable;"
        f"Register-ScheduledTask -TaskPath '\\' -TaskName {name} -Action $action "
        f"-Trigger $trigger -Principal $principal -Settings $settings {replace}"
        "-ErrorAction Stop | Out-Null;"
    )


def build_remove_script() -> str:
    return (
        "$ErrorActionPreference='Stop';$env:PSModulePath=Join-Path $PSHOME 'Modules';"
        f"$task=Get-ScheduledTask -TaskPath '\\' -TaskName {ps_quote(TASK_NAME)} "
        "-ErrorAction SilentlyContinue;"
        "if ($task) { Unregister-ScheduledTask -InputObject $task -Confirm:$false "
        "-ErrorAction Stop; }"
    )


def invoke_uac(script: str) -> None:
    """Ask Windows to elevate PowerShell; user must approve the UAC dialog.

    ShellExecute does not report script completion; the GUI must re-query the
    task status and must not claim that registration succeeded immediately.
    """
    if os.name != "nt":
        raise OSError("Windows Task Scheduler is only supported on Windows")
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    args = "-NoLogo -NoProfile -NonInteractive -EncodedCommand " + encoded
    powershell = _powershell_path()
    if not powershell.is_file():
        raise FileNotFoundError("Windows PowerShell не знайдено у системній папці")
    shell = ctypes.windll.shell32
    shell.ShellExecuteW.restype = ctypes.c_void_p
    rc = shell.ShellExecuteW(
        None, "runas", str(powershell), args, None, 1
    )
    if not rc or int(rc) <= 32:
        raise OSError(f"UAC cancelled or PowerShell launch failed ({rc})")


def _task_mode(arguments: str) -> str:
    flags = arguments.split()
    if flags == ["--headless"]:
        return "Фоновий агент · без вікна й трея"
    gui_flags = {START_IN_TRAY_FLAG, "--fanargb-skip-update"}
    if len(flags) != len(set(flags)) or not set(flags) <= gui_flags:
        return "невідомий режим"
    if START_IN_TRAY_FLAG in flags:
        return "GUI · у треї (або вікно, якщо трей недоступний)"
    return "GUI · відкрите вікно"


def current_task() -> str:
    """Return a short status without reading passwords or task secrets."""
    if os.name != "nt":
        return "Недоступно (потрібен Windows)"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(
            ["schtasks.exe", "/Query", "/TN", TASK_NAME, "/XML"],
            timeout=4.0, capture_output=True, text=True,
            errors="replace", creationflags=flags,
        )
        if result.returncode != 0:
            return "Завдання не знайдено або недоступне"
        xml = ET.fromstring(result.stdout)
    except (OSError, subprocess.TimeoutExpired, ET.ParseError):
        return "Не вдалося перевірити завдання"
    if xml.findtext("{*}Settings/{*}Enabled", "true").strip().lower() == "false":
        return "Завдання вимкнено"
    actions = xml.find("{*}Actions")
    if actions is None or len(actions) != 1 or actions.find("{*}Exec") is None:
        return "Налаштовано · невідомий режим"
    arguments = actions[0].findtext("{*}Arguments", "").strip()
    return f"Налаштовано · {_task_mode(arguments)}"


@dataclass(frozen=True)
class SchedulerTask:
    name: str
    state: str
    executable: str = ""
    mode: str = "невідомий режим"
    run_level: str = ""
    delays: tuple[str, ...] = ()
    result: int | None = None
    definition_digest: str = ""

    def summary(self) -> str:
        if not self.definition_digest:
            return f"{self.name} · {self.state}"
        result = f"0x{self.result & 0xffffffff:08X}" if self.result is not None else "недоступний"
        delay = ", ".join(self.delays) or "немає тригера входу"
        return (f"{self.name} · {self.state} · {self.mode} · {self.run_level or 'невідомі права'}\n"
                f"{self.executable or 'не одна EXE-дія'}\n"
                f"Затримка після входу: {delay} · Останній результат Scheduler: {result}")

    def can_test_gui(self, exe_path: str) -> bool:
        return (self.name in GUI_TASK_NAMES and self.state == "Ready" and self.mode.startswith("GUI ·")
                and bool(self.definition_digest) and bool(exe_path)
                and ntpath.normcase(self.executable) == ntpath.normcase(exe_path))


def build_status_script() -> str:
    names = ",".join(map(ps_quote, GUI_TASK_NAMES))
    return (
        _SCHEDULER_PREAMBLE +
        f"$rows=@(foreach($name in {names}) {{"
        "try {$task=Get-ScheduledTask -TaskPath '\\' -TaskName $name -ErrorAction Stop;"
        "$xml=Export-ScheduledTask -InputObject $task -ErrorAction Stop;"
        "$info=Get-ScheduledTaskInfo -InputObject $task -ErrorAction SilentlyContinue;"
        "[pscustomobject]@{Name=$name;State=[string]$task.State;Xml=[string]$xml;Result=$info.LastTaskResult}"
        "} catch {[pscustomobject]@{Name=$name}}});"
        "ConvertTo-Json -InputObject $rows -Compress"
    )


def parse_scheduler_tasks(output: str) -> tuple[SchedulerTask, ...]:
    rows = json.loads(output)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Некоректна відповідь Task Scheduler")
    tasks = []
    for row in rows:
        name = row.get("Name")
        if name not in GUI_TASK_NAMES:
            raise ValueError("Неочікуване завдання Task Scheduler")
        definition = row.get("Xml")
        if not definition:
            tasks.append(SchedulerTask(name, "не знайдено або недоступне"))
            continue
        if not isinstance(definition, str):
            raise ValueError("Некоректне визначення завдання")
        try:
            xml = ET.fromstring(definition)
        except ET.ParseError as exc:
            raise ValueError("Некоректне визначення завдання") from exc
        actions = xml.find("{*}Actions")
        action = actions.find("{*}Exec") if actions is not None and len(actions) == 1 else None
        executable = action.findtext("{*}Command", "").strip() if action is not None else ""
        mode = _task_mode(action.findtext("{*}Arguments", "")) if executable and action is not None else "невідомий режим"
        level = xml.findtext("{*}Principals/{*}Principal/{*}RunLevel", "LeastPrivilege")
        levels = {"LeastPrivilege": "Limited", "HighestAvailable": "Highest (адмін)"}
        delays = tuple(node.findtext("{*}Delay") or "без затримки"
                       for node in xml.findall("{*}Triggers/{*}LogonTrigger"))
        result = row.get("Result")
        tasks.append(SchedulerTask(name, str(row.get("State") or "стан невідомий"), executable,
                                   mode, levels.get(level, ""), delays,
                                   result if type(result) is int else None,
                                   hashlib.sha256(definition.encode("utf-8")).hexdigest()))
    return tuple(tasks)


def build_test_script(task: SchedulerTask, exe_path: str) -> str:
    if not task.can_test_gui(exe_path):
        raise ValueError("Безпечний тест доступний лише для готового GUI-завдання з поточним EXE")
    return (
        _SCHEDULER_PREAMBLE +
        f"$exe={ps_quote(exe_path)};$name={ps_quote(task.name)};"
        "$task=Get-ScheduledTask -TaskPath '\\' -TaskName $name;"
        "$action=$task.Actions | Select-Object -First 1;"
        "$identity=[Security.Principal.WindowsIdentity]::GetCurrent();"
        "$hash=[Security.Cryptography.SHA256]::Create();"
        "try {$xml=Export-ScheduledTask -InputObject $task;"
        "$digest=[BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($xml))).Replace('-','')}"
        "finally {$hash.Dispose()};"
        f"if ($digest -ine {ps_quote(task.definition_digest)} -or $task.State -ne 'Ready' "
        "-or @($task.Actions).Count -ne 1 -or $action.Execute -ine $exe "
        "-or $task.Settings.MultipleInstances -ne 'IgnoreNew' -or $task.Principal.LogonType -ne 'Interactive' "
        "-or ($task.Principal.UserId -ine $identity.Name -and $task.Principal.UserId -ne $identity.User.Value) "
        "-or !(Test-Path -LiteralPath $exe -PathType Leaf)) {throw 'Task changed or is not safe to start'};"
        "Start-ScheduledTask -InputObject $task -ErrorAction Stop"
    )


def _powershell_path() -> Path:
    return Path(_windows_directory()) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"


def scheduler_command(script: str) -> tuple[str, list[str]]:
    if os.name != "nt":
        raise OSError("Task Scheduler доступний лише у Windows")
    script = "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);" + script
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    return str(_powershell_path()), ["-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]


def helper_package_directory() -> Path:
    """Locate the bundled protected-helper payload in dev or frozen builds."""
    roots = []
    if getattr(sys, "_MEIPASS", None):
        roots.append(Path(sys._MEIPASS))
    roots.append(Path(sys.executable).resolve().parent)
    roots.append(Path(__file__).resolve().parent / "dist")
    for root in roots:
        candidate = root / "SensorHelper"
        if (candidate / "SensorHelper.exe").is_file():
            return candidate
    raise FileNotFoundError("Пакет SensorHelper не знайдено; встанови повну збірку FanARGBControl.")


def _zip_helper_package(package_dir: Path) -> tuple[Path, str]:
    package_dir = package_dir.resolve()
    if not package_dir.is_dir() or not (package_dir / "SensorHelper.exe").is_file():
        raise ValueError("Потрібна повна папка SensorHelper з SensorHelper.exe")
    temp_dir = Path(tempfile.gettempdir()) / "FanARGBControl"
    temp_dir.mkdir(parents=True, exist_ok=True)
    archive = temp_dir / f"sensor-helper-{os.getpid()}-{os.urandom(4).hex()}.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted(package_dir.rglob("*")):
            if path.is_file():
                bundle.write(path, path.relative_to(package_dir).as_posix())
    digest = hashlib.sha256(archive.read_bytes()).hexdigest().upper()
    return archive, digest


def build_sensor_helper_install_script(archive_path: str, archive_sha256: str,
                                      user_name: str) -> str:
    """Copy a hash-pinned onedir payload to Program Files and register its task."""
    archive = Path(archive_path)
    if not archive.is_absolute() or archive.suffix.lower() != ".zip":
        raise ValueError("Пакет помічника має бути абсолютним ZIP-файлом")
    if not re_full_sha256(archive_sha256):
        raise ValueError("Некоректний SHA-256 пакета помічника")
    return (
        _SCHEDULER_PREAMBLE +
        f"$archive={ps_quote(str(archive))};$expected={ps_quote(archive_sha256.upper())};"
        "trap {$ErrorActionPreference='Continue';if ($stage -and (Test-Path -LiteralPath $stage)) {Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue};if ($secureArchive) {Remove-Item -LiteralPath $secureArchive -Force -ErrorAction SilentlyContinue};Remove-Item -LiteralPath $archive -Force -ErrorAction SilentlyContinue;if ($stoppedTask -and (Test-Path -LiteralPath $target)) {Start-ScheduledTask -InputObject $stoppedTask -ErrorAction SilentlyContinue};Write-Error $_;exit 1};"
        f"$expectedUser={ps_quote(user_name)};"
        "$identity=[Security.Principal.WindowsIdentity]::GetCurrent();"
        "if ($identity.Name -ne $expectedUser) {throw 'UAC має бути підтверджений для того самого Windows-користувача'};"
        "$programFiles=[IO.Path]::GetFullPath([Environment]::GetFolderPath([Environment+SpecialFolder]::ProgramFiles));"
        "$base=[IO.Path]::GetFullPath((Join-Path $programFiles 'FanARGBControl'));"
        "$target=[IO.Path]::GetFullPath((Join-Path $base 'SensorHelper'));"
        "if (!$target.StartsWith($base + [IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)) {throw 'Некоректний шлях встановлення'};"
        "$stage=$target+'.stage-'+[guid]::NewGuid().ToString('N');$backup=$target+'.backup-'+[guid]::NewGuid().ToString('N');$secureArchive=Join-Path $base ('.SensorHelperInstaller-'+[guid]::NewGuid().ToString('N')+'.zip');"
        "New-Item -ItemType Directory -Path $base -Force | Out-Null;"
        "$sourceStream=[IO.File]::Open($archive,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read);$secureStream=[IO.File]::Open($secureArchive,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None);try {$sourceStream.CopyTo($secureStream)} finally {$secureStream.Dispose();$sourceStream.Dispose()};"
        "if ((Get-FileHash -LiteralPath $secureArchive -Algorithm SHA256).Hash -ne $expected) {throw 'SHA-256 пакета змінився'};"
        "New-Item -ItemType Directory -Path $stage -Force | Out-Null;"
        "$acl=New-Object Security.AccessControl.DirectorySecurity;$acl.SetAccessRuleProtection($true,$false);"
        "$acl.SetOwner([Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'));"
        "foreach($spec in @(@('S-1-5-18','F'),@('S-1-5-32-544','F'),@('S-1-5-32-545','RX'))) {"
        "$sid=[Security.Principal.SecurityIdentifier]::new($spec[0]);$rights=if($spec[1] -eq 'F'){[Security.AccessControl.FileSystemRights]::FullControl}else{[Security.AccessControl.FileSystemRights]::ReadAndExecute};"
        "$rule=[Security.AccessControl.FileSystemAccessRule]::new($sid,$rights,([Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [Security.AccessControl.InheritanceFlags]::ObjectInherit),[Security.AccessControl.PropagationFlags]::None,[Security.AccessControl.AccessControlType]::Allow);$acl.AddAccessRule($rule)};"
        "Set-Acl -LiteralPath $stage -AclObject $acl;"
        "Add-Type -AssemblyName System.IO.Compression.FileSystem;$zip=[IO.Compression.ZipFile]::OpenRead($secureArchive);$root=[IO.Path]::GetFullPath($stage)+[IO.Path]::DirectorySeparatorChar;"
        "try { foreach($entry in $zip.Entries) { if ([string]::IsNullOrEmpty($entry.Name)) {continue};$relative=$entry.FullName.Replace('/',[IO.Path]::DirectorySeparatorChar);"
        "if ([IO.Path]::IsPathRooted($relative) -or $relative.Split([IO.Path]::DirectorySeparatorChar) -contains '..') {throw 'ZIP містить небезпечний шлях'};"
        "$dest=[IO.Path]::GetFullPath((Join-Path $stage $relative));if (!$dest.StartsWith($root,[StringComparison]::OrdinalIgnoreCase)) {throw 'ZIP виходить за межі каталогу'};"
        "New-Item -ItemType Directory -Path (Split-Path -Parent $dest) -Force | Out-Null;"
        "$sha=[Security.Cryptography.SHA256]::Create();$check=$entry.Open();try {$archiveHash=([BitConverter]::ToString($sha.ComputeHash($check))).Replace('-','')} finally {$check.Dispose()};"
        "$fileInput=$entry.Open();$fileOutput=[IO.File]::Open($dest,[IO.FileMode]::CreateNew);try {$fileInput.CopyTo($fileOutput)} finally {$fileOutput.Dispose();$fileInput.Dispose()};"
        "$installedHash=(Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash;if ($installedHash -ne $archiveHash) {throw 'SHA-256 розпакованого файла не збігається'} }; } finally {$zip.Dispose()};"
        "$helper=Join-Path $stage 'SensorHelper.exe';if (!(Test-Path -LiteralPath $helper -PathType Leaf)) {throw 'SensorHelper.exe відсутній'};"
        "if (!(Get-ChildItem -LiteralPath $stage -Recurse -File -Filter nwinfo.exe | Select-Object -First 1)) {throw 'NWinfo відсутній у пакеті'};"
        + _sensor_helper_task_guard() +
        "if ($task -and $task.State -eq 'Running') {Stop-ScheduledTask -InputObject $task;"
        "for($i=0;$i -lt 20;$i++){Start-Sleep -Milliseconds 250;$state=(Get-ScheduledTask -TaskPath '\\' -TaskName 'FanARGB Sensor Helper').State;if($state -ne 'Running'){break}};"
        "if($state -eq 'Running') {throw 'Сенсорний помічник не зупинився'};$stoppedTask=$task;};"
        "if (Test-Path -LiteralPath $target) {if ([IO.Path]::GetFullPath($target) -ne [IO.Path]::GetFullPath((Join-Path $base 'SensorHelper'))) {throw 'Відмова: шлях не збігається'};Move-Item -LiteralPath $target -Destination $backup};"
        "try {Move-Item -LiteralPath $stage -Destination $target;"
        "$principal=New-ScheduledTaskPrincipal -UserId $expectedUser -LogonType Interactive -RunLevel Highest;"
        "$action=New-ScheduledTaskAction -Execute (Join-Path $target 'SensorHelper.exe') -WorkingDirectory $target;"
        "$trigger=New-ScheduledTaskTrigger -AtLogOn -User $expectedUser;"
        "$settings=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -MultipleInstances IgnoreNew -StartWhenAvailable;"
        "$register=@{TaskPath='\\';TaskName='FanARGB Sensor Helper';Action=$action;Trigger=$trigger;Principal=$principal;Settings=$settings};"
        "if ($task) {$register.Force=$true};$registered=Register-ScheduledTask @register;"
        "Start-ScheduledTask -InputObject $registered;if (Test-Path -LiteralPath $backup) {Remove-Item -LiteralPath $backup -Recurse -Force -ErrorAction SilentlyContinue};"
        "} catch {if ($registered -and !$task) {Unregister-ScheduledTask -InputObject $registered -Confirm:$false -ErrorAction SilentlyContinue};if (Test-Path -LiteralPath $target) {Remove-Item -LiteralPath $target -Recurse -Force};if (Test-Path -LiteralPath $backup) {Move-Item -LiteralPath $backup -Destination $target};throw};"
        "Remove-Item -LiteralPath $secureArchive -Force -ErrorAction SilentlyContinue;Remove-Item -LiteralPath $archive -Force -ErrorAction SilentlyContinue;"
    )


def re_full_sha256(value: str) -> bool:
    return len(value) == 64 and all(char in "0123456789abcdefABCDEF" for char in value)


# Scheduler can return a bare account name even for tasks registered with a qualified name.
_SENSOR_HELPER_USER_MATCH = (
    'function Test-HelperTaskUser([string]$account) {'
    'if ([string]::IsNullOrWhiteSpace($account) -or !$identity.User) {return $false};'
    'if ($account -eq $identity.User.Value) {return $true};'
    'try {return [Security.Principal.NTAccount]::new($account).Translate('
    '[Security.Principal.SecurityIdentifier]).Value -eq $identity.User.Value} catch {return $false}'
    '};'
)


def _sensor_helper_task_guard() -> str:
    return (
        _SENSOR_HELPER_USER_MATCH +
        "$task=Get-ScheduledTask -ErrorAction Stop | Where-Object {$_.TaskPath -eq '\\' -and $_.TaskName -eq 'FanARGB Sensor Helper'};"
        "if ($task -and (@($task.Actions).Count -ne 1 -or $task.Actions[0].Execute -ine (Join-Path $target 'SensorHelper.exe') "
        '-or $task.Actions[0].Arguments -or $task.Actions[0].WorkingDirectory -ine $target '
        "-or !(Test-HelperTaskUser $task.Principal.UserId) -or $task.Principal.LogonType -ne 'Interactive' "
        "-or $task.Principal.RunLevel -ne 'Highest' -or $task.Settings.MultipleInstances -ne 'IgnoreNew' "
        "-or @($task.Triggers).Count -ne 1 -or $task.Triggers[0].CimClass.CimClassName -ne 'MSFT_TaskLogonTrigger' "
        "-or !(Test-HelperTaskUser $task.Triggers[0].UserId))) {throw 'Existing helper task does not match this user and installation'};"
    )


def build_sensor_helper_remove_script(user_name: str) -> str:
    return (
        "$ErrorActionPreference='Stop';$env:PSModulePath=Join-Path $PSHOME 'Modules';"
        f"$expectedUser={ps_quote(user_name)};"
        "$identity=[Security.Principal.WindowsIdentity]::GetCurrent();"
        "if ($identity.Name -ne $expectedUser) {throw 'UAC має бути підтверджений для того самого Windows-користувача'};"
        "$base=[IO.Path]::GetFullPath((Join-Path ([Environment]::GetFolderPath([Environment+SpecialFolder]::ProgramFiles)) 'FanARGBControl'));"
        "$target=[IO.Path]::GetFullPath((Join-Path $base 'SensorHelper'));"
        "if (!$target.StartsWith($base + [IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)) {throw 'Некоректний шлях видалення'};"
        + _sensor_helper_task_guard() +
        "if (!$task) {return};"
        "if ($task.State -eq 'Running') {Stop-ScheduledTask -InputObject $task;for($i=0;$i -lt 20;$i++){Start-Sleep -Milliseconds 250;$state=(Get-ScheduledTask -TaskPath '\\' -TaskName 'FanARGB Sensor Helper').State;if($state -ne 'Running'){break}};if($state -eq 'Running') {throw 'Сенсорний помічник не зупинився'};};"
        'Unregister-ScheduledTask -InputObject $task -Confirm:$false;'
        "if (Test-Path -LiteralPath $target) {Remove-Item -LiteralPath $target -Recurse -Force};"
    )


def sensor_helper_task_status() -> str:
    if os.name != "nt":
        return "Недоступно (потрібен Windows)"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        schtasks = Path(_windows_directory()) / "System32" / "schtasks.exe"
        result = subprocess.run(
            [str(schtasks), "/Query", "/TN", SENSOR_HELPER_TASK_NAME, "/XML"],
            timeout=4.0, capture_output=True, text=True, errors="replace", creationflags=flags,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "Не вдалося перевірити завдання"
    if result.returncode != 0:
        return "Не налаштовано"
    try:
        xml = ET.fromstring(result.stdout)
        fields = {node.tag.rsplit("}", 1)[-1]: (node.text or "") for node in xml.iter()}
        command = fields.get("Command", "")
        expected = str(_program_files_directory() /
                       "FanARGBControl" / "SensorHelper" / "SensorHelper.exe")
        user_name = _current_windows_user()
        valid = (os.path.normcase(os.path.normpath(command)) == os.path.normcase(os.path.normpath(expected))
                 and fields.get("UserId", "").casefold() == user_name.casefold()
                 and fields.get("RunLevel", "").casefold() == "highest"
                 and fields.get("LogonType", "").casefold() == "interactivetoken"
                 and any(node.tag.rsplit("}", 1)[-1] == "LogonTrigger" for node in xml.iter()))
        return "Налаштовано" if valid else "Завдання з іншим шляхом або користувачем"
    except (ET.ParseError, OSError, ValueError, RuntimeError):
        return "Не вдалося перевірити завдання"


def _current_windows_user() -> str:
    import ctypes
    from ctypes import wintypes
    name = ctypes.create_unicode_buffer(256)
    size = wintypes.ULONG(len(name))
    get_user_name = ctypes.windll.secur32.GetUserNameExW
    get_user_name.argtypes = [ctypes.c_int, wintypes.LPWSTR, ctypes.POINTER(wintypes.ULONG)]
    get_user_name.restype = wintypes.BOOL
    if not get_user_name(2, name, ctypes.byref(size)):
        raise OSError("Не вдалося визначити поточного Windows-користувача")
    return name.value


def _windows_directory() -> str:
    import ctypes
    from ctypes import wintypes
    buffer = ctypes.create_unicode_buffer(260)
    get_windows_directory = ctypes.windll.kernel32.GetWindowsDirectoryW
    get_windows_directory.argtypes = [wintypes.LPWSTR, wintypes.UINT]
    get_windows_directory.restype = wintypes.UINT
    length = get_windows_directory(buffer, len(buffer))
    if not length or length >= len(buffer):
        raise OSError("Не вдалося визначити системну папку Windows")
    return buffer.value


def _program_files_directory() -> Path:
    import ctypes
    from ctypes import wintypes
    buffer = ctypes.create_unicode_buffer(260)
    get_folder_path = ctypes.windll.shell32.SHGetFolderPathW
    get_folder_path.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.HANDLE,
                                wintypes.DWORD, wintypes.LPWSTR]
    get_folder_path.restype = ctypes.c_long
    result = get_folder_path(None, 0x26, None, 0, buffer)
    if result != 0 or not buffer.value:
        raise OSError("Не вдалося визначити захищену папку Program Files")
    return Path(buffer.value)


def install_sensor_helper(package_dir: Path | None = None) -> None:
    if os.name != "nt":
        raise OSError("Сенсорний помічник підтримується лише у Windows")
    package_dir = package_dir or helper_package_directory()
    archive, digest = _zip_helper_package(package_dir)
    try:
        invoke_uac(build_sensor_helper_install_script(str(archive), digest, _current_windows_user()))
    except Exception:
        archive.unlink(missing_ok=True)
        raise


def remove_sensor_helper() -> None:
    if os.name != "nt":
        raise OSError("Сенсорний помічник підтримується лише у Windows")
    invoke_uac(build_sensor_helper_remove_script(_current_windows_user()))


def is_elevated() -> bool:
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (OSError, AttributeError):
        return False


def launch_elevated() -> None:
    """Request standard UAC; never bypass Windows privilege checks."""
    exe = packaged_executable()
    shell = ctypes.windll.shell32
    shell.ShellExecuteW.restype = ctypes.c_void_p
    result = shell.ShellExecuteW(None, "runas", exe, None, str(Path(exe).parent), 1)
    if not result or int(result) <= 32:
        raise OSError("UAC скасовано або запуск не вдався")


def packaged_executable() -> str:
    if not getattr(sys, "frozen", False):
        raise ValueError("Автозапуск доступний для встановленого FanARGBControl.exe")
    return str(Path(sys.executable).resolve())
