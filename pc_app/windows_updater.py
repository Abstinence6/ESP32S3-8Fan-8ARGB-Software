"""Explicitly accepted portable Windows EXE update; no firmware writes.

The existing trusted EXE is copied to a private sibling staging folder as
the helper. It waits for the GUI to exit, verifies the downloaded image
again, atomically replaces the original, and starts it. A failed replacement
never deletes the original. No elevation, shell commands or policy bypass.
"""
from __future__ import annotations

import hashlib
from importlib import import_module
import os
from pathlib import Path
import re
import shutil
import secrets
import subprocess
import sys
import tempfile
import time

PREFIX = ".fanargb-update-"
INSTALL_FLAG = "--fanargb-install-update"
CLEANUP_FLAG = "--fanargb-cleanup-update"
VERIFY_FLAG = "--fanargb-verify-update"
GUI_VERIFY_BLOCKED_EXIT = 3  # A different GUI launch won ownership; do not roll back over it.
STARTUP_ERROR_FILE = "startup-error.txt"
STARTUP_ERROR_LIMIT = 1024

class UpdateUnconfirmed(TimeoutError):
    """A still-running new process cannot safely be replaced."""
SKIP_FLAG = "--fanargb-skip-update"


def supported() -> bool:
    return os.name == "nt" and bool(getattr(sys, "frozen", False))


def validate_stage(stage: Path, target: Path) -> None:
    if (stage.is_symlink() or not stage.is_dir() or
            stage.resolve().parent != target.resolve().parent or
            not re.fullmatch(r"\.fanargb-update-[a-z0-9_]{8,32}", stage.name) or
            target.suffix.lower() != ".exe" or target.parent == stage):
        raise ValueError("Некоректний каталог оновлення")


def cleanup_stage(stage: Path, target: Path) -> bool:
    """Remove only the known files from the verified, private staging folder."""
    try:
        validate_stage(stage, target)
        for name in ("new.exe", "helper.exe", "rollback.exe", "ready", "ready.tmp", "confirmed", STARTUP_ERROR_FILE):
            (stage / name).unlink(missing_ok=True)
        stage.rmdir()
        return True
    except (ValueError, OSError):
        return False


def file_digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as source:
        if source.read(2) != b"MZ":
            raise ValueError("Оновлення не є Windows EXE")
        source.seek(0)
        while block := source.read(1024 * 1024):
            h.update(block)
    return h.hexdigest()


def prepare_update(release, target: Path) -> tuple[Path, str]:
    # Legacy S3 discovery is not needed by the shared installer itself.
    legacy = import_module('.github_updates', __package__) if __package__ else import_module('github_updates')
    return prepare_staged(target, lambda path: legacy.download_release(release, "windows", path)[0])


def prepare_staged(target: Path, stage_verified) -> tuple[Path, str]:
    target = target.resolve()
    if not target.is_file() or target.suffix.lower() != ".exe":
        raise ValueError("Не визначено поточний EXE")
    stage = Path(tempfile.mkdtemp(prefix=PREFIX, dir=target.parent))
    try:
        digest = stage_verified(stage / "new.exe")
        if file_digest(stage / "new.exe") != digest:
            raise ValueError("Контрольна сума EXE не збігається")
        # Copy the already-running local binary, not an untrusted helper.
        shutil.copy2(target, stage / "helper.exe")
        return stage, digest
    except Exception:
        cleanup_stage(stage, target)
        raise


def _launch(executable: Path, *args: str):
    env = os.environ.copy()
    # PyInstaller onefile needs an independent bootloader/extraction for
    # the copied helper and for the next version of the GUI.
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    for key in tuple(env):
        if key.startswith("_PYI_") or key == "_MEIPASS2":
            env.pop(key, None)
    return subprocess.Popen([str(executable), *args], cwd=str(executable.parent),
                            env=env, close_fds=True)


def launch_helper(stage: Path, target: Path, digest: str, *, restart_args=()) -> None:
    validate_stage(stage, target)
    _launch(stage / "helper.exe", INSTALL_FLAG, str(target.resolve()), digest,
            str(os.getpid()), *restart_args)


def wait_parent(pid: int, timeout_ms: int = 60000) -> None:
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:  # process already exited
            return
        raise OSError(error, "Не вдалося дочекатися завершення програми")
    try:
        if kernel.WaitForSingleObject(handle, timeout_ms) != 0:
            raise TimeoutError("Попередній процес FanARGBControl не завершився")
    finally:
        kernel.CloseHandle(handle)


def replace_after_exit(source: Path, target: Path, *, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError:
            # The onefile bootloader (or another instance) can still lock
            # the EXE after its GUI child has exited.
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)


def acknowledge_startup(stage: Path, target: Path, token: str) -> None:
    validate_stage(stage, target)
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise ValueError("Invalid update startup token")
    temp = stage / "ready.tmp"
    temp.write_text(token, encoding="ascii")
    os.replace(temp, stage / "ready")


def startup_confirmed(stage: Path, token: str) -> bool:
    try:
        return (stage / "confirmed").read_text(encoding="ascii") == token
    except (OSError, UnicodeError):
        return False


def record_startup_error(stage: Path, target: Path, detail: str) -> None:
    """Retain the first startup failure beside the backup, without preventing rollback."""
    try:
        validate_stage(stage, target)
        # Exclusive creation: never overwrite a pre-existing file or follow a symlink.
        with (stage / STARTUP_ERROR_FILE).open("x", encoding="utf-8") as stream:
            stream.write(detail[:STARTUP_ERROR_LIMIT] + "\n")
    except (OSError, ValueError):
        pass


def _startup_error_detail(stage: Path) -> str:
    try:
        path = stage / STARTUP_ERROR_FILE
        if path.is_symlink() or not path.is_file():
            return ""
        with path.open(encoding="utf-8", errors="replace") as stream:
            detail = stream.read(STARTUP_ERROR_LIMIT).strip()
        return f"\n{detail}" if detail else ""
    except OSError:
        return ""


def wait_startup(process, stage: Path, token: str, *, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        exit_code = process.poll()
        if exit_code == GUI_VERIFY_BLOCKED_EXIT:
            raise UpdateUnconfirmed(
                "Інший запуск програми випередив перевірку нової версії. Резервну копію збережено."
                + _startup_error_detail(stage))
        if exit_code is not None:
            raise OSError(f"Нова версія завершилася до підтвердження запуску (код {exit_code})."
                          + _startup_error_detail(stage))
        if time.monotonic() >= deadline:
            raise UpdateUnconfirmed("Запуск нової версії не підтверджено. Резервну копію збережено; активний EXE не замінено повторно."
                                    + _startup_error_detail(stage))
        try:
            ready = (stage / "ready").read_text(encoding="ascii") == token
        except (OSError, UnicodeError):
            ready = False
        if ready:
            # The new event loop has run; leave the old binary in staging
            # until the helper explicitly confirms successful startup.
            (stage / "confirmed").write_text(token, encoding="ascii")
            return
        time.sleep(0.25)


def install_staged(stage: Path, target: Path, digest: str, *,
                   replace=replace_after_exit, launch=_launch, confirm=wait_startup, restart_args=()) -> None:
    validate_stage(stage, target)
    if not re.fullmatch(r"[0-9a-f]{64}", digest) or file_digest(stage / "new.exe") != digest:
        raise ValueError("Контрольна сума оновлення не збігається")
    if not target.is_file() or not (stage / "helper.exe").is_file():
        raise ValueError("Поточний EXE або резервна копія відсутні")
    # This is the only operation that changes the installed EXE.
    replace(stage / "new.exe", target)
    try:
        token = secrets.token_hex(16)
        process = launch(target, VERIFY_FLAG, str(stage), token, *restart_args)
        confirm(process, stage, token)
    except UpdateUnconfirmed:
        # The EXE may still be running (including a GUI that won the race).
        # Preserve the recoverable old binary without replacing or relaunching.
        raise
    except OSError:
        # helper.exe is a byte-for-byte copy of the original application.
        shutil.copy2(stage / "helper.exe", stage / "rollback.exe")
        replace(stage / "rollback.exe", target)
        raise


def run_helper(args: list[str], *, app_name="FanARGBControl", allowed_restart_args=()) -> int:
    restart_args = args[3:]
    if (not supported() or len(args) < 3 or len(restart_args) != len(set(restart_args))
            or any(arg not in allowed_restart_args for arg in restart_args)):
        return 2
    stage = Path(sys.executable).resolve().parent
    target = Path(args[0]).resolve()
    waited = False
    try:
        validate_stage(stage, target)
        if Path(sys.executable).name.lower() != "helper.exe":
            raise ValueError("Некоректний процес оновлення")
        pid = int(args[2])
        if pid <= 0 or pid == os.getpid():
            raise ValueError("Некоректний PID")
        wait_parent(pid)
        waited = True
        install_staged(stage, target, args[1], restart_args=restart_args)
        return 0
    except (OSError, ValueError) as exc:
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            None, f"Не вдалося оновити {app_name}:\n{exc}\n"
                  f"Резервна копія: {stage / 'helper.exe'}"
                  + (f"\nДіагностика: {stage / STARTUP_ERROR_FILE}" if (stage / STARTUP_ERROR_FILE).is_file() else ""),
            app_name, 0x10)
        if waited and target.is_file() and not isinstance(exc, UpdateUnconfirmed):
            try:
                _launch(target, SKIP_FLAG, *restart_args)
            except OSError:
                pass
        return 1
