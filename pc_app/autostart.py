"""Explicit opt-in elevated Windows logon task, with no stored credentials.

Never bypasses UAC on registration/removal. The task uses current-user
Interactive logon and Highest run level; no SYSTEM account or password.
"""
from __future__ import annotations
import base64
import ctypes
import hashlib
import ntpath
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile
import xml.etree.ElementTree as ET

TASK_NAME = "FanARGBControl Elevated"
SENSOR_HELPER_TASK_NAME = "FanARGB Sensor Helper"
START_IN_TRAY_FLAG = "--start-in-tray"


def ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def build_install_script(exe_path: str, mode: str) -> str:
    if mode not in {"gui", "agent"}:
        raise ValueError("Only gui and agent modes are valid")
    path = Path(exe_path)
    if not (path.is_absolute() or ntpath.isabs(exe_path)) or path.suffix.lower() != ".exe":
        raise ValueError("Autostart requires an absolute path to a packaged EXE")
    executable = ps_quote(str(path))
    name = ps_quote(TASK_NAME)
    argument = ps_quote("--headless" if mode == "agent" else START_IN_TRAY_FLAG)
    return (
        "$ErrorActionPreference='Stop';$env:PSModulePath=Join-Path $PSHOME 'Modules';"
        f"$p={executable};"
        "if (!(Test-Path -LiteralPath $p -PathType Leaf)) {throw 'EXE missing'};"
        "$user=[Security.Principal.WindowsIdentity]::GetCurrent().Name;"
        "$principal=New-ScheduledTaskPrincipal -UserId $user "
        "-LogonType Interactive -RunLevel Highest;"
        f"$action=New-ScheduledTaskAction -Execute $p -Argument {argument} "
        "-WorkingDirectory (Split-Path -Parent $p);"
        "$trigger=New-ScheduledTaskTrigger -AtLogOn -User $user;"
        "$settings=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries "
        "-DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0) "
        "-MultipleInstances IgnoreNew -StartWhenAvailable;"
        f"Register-ScheduledTask -TaskName {name} -Action $action "
        "-Trigger $trigger -Principal $principal -Settings $settings -Force "
        "-ErrorAction Stop | Out-Null;"
    )


def build_remove_script() -> str:
    return (
        "$ErrorActionPreference='Stop';$env:PSModulePath=Join-Path $PSHOME 'Modules';"
        f"$task=Get-ScheduledTask -TaskName {ps_quote(TASK_NAME)} "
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
    powershell = Path(_windows_directory()) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if not powershell.is_file():
        raise FileNotFoundError("Windows PowerShell не знайдено у системній папці")
    shell = ctypes.windll.shell32
    shell.ShellExecuteW.restype = ctypes.c_void_p
    rc = shell.ShellExecuteW(
        None, "runas", str(powershell), args, None, 1
    )
    if not rc or int(rc) <= 32:
        raise OSError(f"UAC cancelled or PowerShell launch failed ({rc})")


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
    mode = {
        START_IN_TRAY_FLAG: "GUI · у треї (або вікно, якщо трей недоступний)",
        "--headless": "Фоновий агент · без вікна й трея",
        "": "GUI · відкрите вікно (старе завдання)",
    }.get(arguments, "невідомий режим")
    return f"Налаштовано · {mode}"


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
        "$ErrorActionPreference='Stop';"
        f"$archive={ps_quote(str(archive))};$expected={ps_quote(archive_sha256.upper())};"
        "trap {$ErrorActionPreference='Continue';if ($stage -and (Test-Path -LiteralPath $stage)) {Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue};if ($secureArchive) {Remove-Item -LiteralPath $secureArchive -Force -ErrorAction SilentlyContinue};Remove-Item -LiteralPath $archive -Force -ErrorAction SilentlyContinue;if ($target -and (Test-Path -LiteralPath $target) -and (Get-ScheduledTask -TaskName 'FanARGB Sensor Helper' -ErrorAction SilentlyContinue)) {Start-ScheduledTask -TaskName 'FanARGB Sensor Helper' -ErrorAction SilentlyContinue};Write-Error $_;exit 1};"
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
        "$task=Get-ScheduledTask -TaskName 'FanARGB Sensor Helper' -ErrorAction SilentlyContinue;"
        "if ($task) {$oldAction=$task.Actions | Select-Object -First 1;if ([IO.Path]::GetFullPath($oldAction.Execute) -ne [IO.Path]::GetFullPath((Join-Path $target 'SensorHelper.exe')) -or $task.Principal.UserId -ne $expectedUser) {throw 'Існує однойменне завдання з іншим шляхом або користувачем'};"
        "Stop-ScheduledTask -TaskName 'FanARGB Sensor Helper' -ErrorAction SilentlyContinue;for($i=0;$i -lt 20;$i++){Start-Sleep -Milliseconds 250;$state=(Get-ScheduledTask -TaskName 'FanARGB Sensor Helper').State;if($state -eq 'Ready'){break}};if($state -eq 'Running') {throw 'Сенсорний помічник не зупинився'};};"
        "if (Test-Path -LiteralPath $target) {if ([IO.Path]::GetFullPath($target) -ne [IO.Path]::GetFullPath((Join-Path $base 'SensorHelper'))) {throw 'Відмова: шлях не збігається'};Move-Item -LiteralPath $target -Destination $backup};"
        "try {Move-Item -LiteralPath $stage -Destination $target;"
        "$principal=New-ScheduledTaskPrincipal -UserId $expectedUser -LogonType Interactive -RunLevel Highest;"
        "$action=New-ScheduledTaskAction -Execute (Join-Path $target 'SensorHelper.exe') -WorkingDirectory $target;"
        "$trigger=New-ScheduledTaskTrigger -AtLogOn -User $expectedUser;"
        "$settings=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -MultipleInstances IgnoreNew -StartWhenAvailable;"
        "Register-ScheduledTask -TaskName 'FanARGB Sensor Helper' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force -ErrorAction Stop | Out-Null;"
        "Start-ScheduledTask -TaskName 'FanARGB Sensor Helper';if (Test-Path -LiteralPath $backup) {Remove-Item -LiteralPath $backup -Recurse -Force -ErrorAction SilentlyContinue};"
        "} catch {if (Test-Path -LiteralPath $target) {Remove-Item -LiteralPath $target -Recurse -Force};if (Test-Path -LiteralPath $backup) {Move-Item -LiteralPath $backup -Destination $target} else {Unregister-ScheduledTask -TaskName 'FanARGB Sensor Helper' -Confirm:$false -ErrorAction SilentlyContinue};throw};"
        "Remove-Item -LiteralPath $secureArchive -Force -ErrorAction SilentlyContinue;Remove-Item -LiteralPath $archive -Force -ErrorAction SilentlyContinue;"
    )


def re_full_sha256(value: str) -> bool:
    return len(value) == 64 and all(char in "0123456789abcdefABCDEF" for char in value)


def build_sensor_helper_remove_script(user_name: str) -> str:
    return (
        "$ErrorActionPreference='Stop';$env:PSModulePath=Join-Path $PSHOME 'Modules';"
        f"$expectedUser={ps_quote(user_name)};"
        "if ([Security.Principal.WindowsIdentity]::GetCurrent().Name -ne $expectedUser) {throw 'UAC має бути підтверджений для того самого Windows-користувача'};"
        "$base=[IO.Path]::GetFullPath((Join-Path ([Environment]::GetFolderPath([Environment+SpecialFolder]::ProgramFiles)) 'FanARGBControl'));"
        "$target=[IO.Path]::GetFullPath((Join-Path $base 'SensorHelper'));"
        "if (!$target.StartsWith($base + [IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)) {throw 'Некоректний шлях видалення'};"
        "$task=Get-ScheduledTask -TaskName 'FanARGB Sensor Helper' -ErrorAction SilentlyContinue;"
        "if ($task) {$action=$task.Actions | Select-Object -First 1;if ([IO.Path]::GetFullPath($action.Execute) -ne [IO.Path]::GetFullPath((Join-Path $target 'SensorHelper.exe')) -or $task.Principal.UserId -ne $expectedUser) {throw 'Існує однойменне завдання з іншим шляхом або користувачем'};"
        "Stop-ScheduledTask -TaskName 'FanARGB Sensor Helper' -ErrorAction SilentlyContinue;for($i=0;$i -lt 20;$i++){Start-Sleep -Milliseconds 250;$state=(Get-ScheduledTask -TaskName 'FanARGB Sensor Helper').State;if($state -eq 'Ready'){break}};if($state -eq 'Running') {throw 'Сенсорний помічник не зупинився'};Unregister-ScheduledTask -TaskName 'FanARGB Sensor Helper' -Confirm:$false};"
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
