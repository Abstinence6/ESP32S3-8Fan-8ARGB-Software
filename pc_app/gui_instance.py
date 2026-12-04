"""Exclusive desktop ownership and one-command local window activation."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import errno
import hashlib
import os
from pathlib import Path
import sys
import time

from PySide6.QtCore import QStandardPaths, QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


ACTIVATE = b"A"
ACTIVATED = b"K"
ACTIVATION_TIMEOUT = 8.0
WIN_GENERIC_READ_WRITE = 0xC0000000
WIN_OPEN_EXISTING = 3
WIN_FILE_FLAG_OVERLAPPED = 0x40000000
WIN_SECURITY_SQOS_PRESENT = 0x00100000  # With no impersonation level bits: SECURITY_ANONYMOUS.


def _instance_paths() -> tuple[Path, str]:
    location = QStandardPaths.StandardLocation
    root = QStandardPaths.writableLocation(
        location.GenericDataLocation if sys.platform == "win32" else location.RuntimeLocation)
    if not root:
        raise OSError("No per-user directory for the FanARGBControl GUI lock")
    directory = Path(root).resolve() / "fanargb-gui"
    directory.mkdir(mode=0o700, exist_ok=True, parents=True)
    if sys.platform != "win32":
        return directory / "lock", str(directory / "local")

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    session = wintypes.DWORD()
    if not kernel.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
        raise ctypes.WinError(ctypes.get_last_error())
    lock = directory / f"{session.value}.lock"
    digest = hashlib.sha256(os.path.normcase(str(lock)).encode("utf-8")).hexdigest()
    return lock, "FanARGBControl-" + digest


def _try_lock(file) -> bool:
    # Never unlink this file: two launches could then lock different inodes.
    # The kernel releases the lock on close, even after a forced termination.
    try:
        if sys.platform == "win32":
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EAGAIN):
            raise
        return False


def _connect(socket: QLocalSocket, endpoint: str, timeout_ms: int) -> bool:
    if sys.platform != "win32":
        socket.connectToServer(endpoint)
        return socket.waitForConnected(timeout_ms)

    # Open the pipe with anonymous security QoS. Qt's default client open
    # does not set this, so an elevated launcher must not use it.
    kernel = ctypes.WinDLL("kernel32")
    open_pipe = kernel.CreateFileW
    open_pipe.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                          wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    open_pipe.restype = wintypes.HANDLE
    handle = open_pipe(r"\\.\pipe\%s" % endpoint, WIN_GENERIC_READ_WRITE, 0, None, WIN_OPEN_EXISTING,
                       WIN_FILE_FLAG_OVERLAPPED | WIN_SECURITY_SQOS_PRESENT, None)
    if handle == ctypes.c_void_p(-1).value:
        return False
    if not socket.setSocketDescriptor(handle):
        kernel.CloseHandle(wintypes.HANDLE(handle))
        return False

    pid = wintypes.DWORD()
    if kernel.GetNamedPipeServerProcessId(wintypes.HANDLE(handle), ctypes.byref(pid)):
        # Best effort: Windows only allows this if the launcher has foreground rights.
        ctypes.windll.user32.AllowSetForegroundWindow(pid)
    return True


class GuiInstance:
    def __init__(self) -> None:
        path, self._endpoint = _instance_paths()
        self._lock = path.open("a+b", buffering=0)
        self._server = None

    def acquire_or_activate(self, *, activate: bool = True) -> bool:
        """Return True only to the lock owner; otherwise activate it or fail closed."""
        deadline = time.monotonic() + ACTIVATION_TIMEOUT
        while True:
            if _try_lock(self._lock):
                return True
            if not activate:
                return False
            remaining = int((deadline - time.monotonic()) * 1000)
            if remaining <= 0:
                raise TimeoutError("FanARGBControl is already running but did not respond")
            socket = QLocalSocket()
            try:
                socket.setReadBufferSize(1)
                if _connect(socket, self._endpoint, min(remaining, 100)) and socket.write(ACTIVATE) == len(ACTIVATE):
                    remaining = max(0, int((deadline - time.monotonic()) * 1000))
                    if socket.bytesAvailable() or socket.waitForReadyRead(remaining):
                        if socket.read(1) == ACTIVATED:
                            return False
            finally:
                socket.abort()
            # The owner may still be starting, or may have just exited.
            time.sleep(0.05)

    def listen(self, activate_window) -> None:
        server = self._server = QLocalServer()
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        # On Unix a crash can leave a socket file. Only the lock owner may
        # remove it, and the endpoint lives in this user's runtime directory.
        QLocalServer.removeServer(self._endpoint)

        def accept():
            while server.hasPendingConnections():
                client = server.nextPendingConnection()
                client.setReadBufferSize(1)
                self._receive_activation(client, activate_window)

        server.newConnection.connect(accept)
        if not server.listen(self._endpoint):
            raise OSError(server.errorString())

    @staticmethod
    def _receive_activation(client, activate_window) -> None:
        def respond():
            client.readyRead.disconnect(respond)
            if client.read(1) != ACTIVATE:
                client.abort()
                return
            activate_window()
            # Windows discards unread bytes when the server disconnects.
            # Let the client read the ACK and close its end first.
            client.write(ACTIVATED)

        client.disconnected.connect(client.deleteLater)
        client.readyRead.connect(respond)
        timer = QTimer(client)
        timer.setSingleShot(True)
        timer.timeout.connect(client.abort)
        timer.start(int(ACTIVATION_TIMEOUT * 1000))
        if client.bytesAvailable():
            respond()

    def close(self) -> None:
        try:
            if self._server is not None:
                self._server.close()
                for client in self._server.findChildren(QLocalSocket):
                    client.abort()
        finally:
            self._lock.close()
