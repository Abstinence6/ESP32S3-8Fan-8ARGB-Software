"""Entry point for the minimal elevated sensor helper package."""
from __future__ import annotations

import logging
import ctypes
import os
from pathlib import Path
import sys
from logging.handlers import RotatingFileHandler

# Do not let the unelevated user's environment redirect Python/Qt imports or
# the NWinfo child process to user-writable code while this task is elevated.
if os.name == "nt":
    for _name in ("FANARGB_NWINFO_EXE", "PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE",
                  "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH", "QT_QPA_PLATFORM"):
        os.environ.pop(_name, None)
    _windows_buffer = ctypes.create_unicode_buffer(260)
    from ctypes import wintypes
    _get_windows_directory = ctypes.windll.kernel32.GetWindowsDirectoryW
    _get_windows_directory.argtypes = [wintypes.LPWSTR, wintypes.UINT]
    _get_windows_directory.restype = wintypes.UINT
    _windows_length = _get_windows_directory(_windows_buffer, len(_windows_buffer))
    if not _windows_length or _windows_length >= len(_windows_buffer):
        raise OSError("Не вдалося визначити системну папку Windows")
    _windows = Path(_windows_buffer.value)
    os.environ["PATH"] = os.pathsep.join((str(_windows / "System32"), str(_windows)))
    _protected_runtime = str(Path(sys.executable).resolve().parent)
    os.environ["TEMP"] = _protected_runtime
    os.environ["TMP"] = _protected_runtime

from PySide6.QtCore import QCoreApplication

try:
    from .sensor_helper import SensorHelperServer
    from .autostart import is_elevated
except ImportError:
    from sensor_helper import SensorHelperServer
    from autostart import is_elevated


def _log_path() -> Path:
    return Path(sys.executable).resolve().parent / "SensorHelper.log"


def main() -> int:
    if os.name != "nt" or not is_elevated():
        return 3
    handler = RotatingFileHandler(_log_path(), maxBytes=1024 * 1024, backupCount=1,
                                  encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler],
                        format="%(asctime)s %(levelname)s %(message)s")
    app = QCoreApplication(sys.argv)
    app.setApplicationName("FanARGB Sensor Helper")
    server = SensorHelperServer()
    if not server.start():
        logging.error("Could not listen on current-user sensor socket: %s",
                      server.server.errorString())
        server.stop()
        return 2
    app.aboutToQuit.connect(server.stop)
    logging.info("Sensor helper started for current interactive user")
    result = app.exec()
    logging.info("Sensor helper stopped")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
