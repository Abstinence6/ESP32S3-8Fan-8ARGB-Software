"""Observe native Windows power/session notifications without doing device I/O.

Windows does not distinguish sleep from hibernation in WM_POWERBROADCAST,
or shutdown from restart in WM_ENDSESSION. Keep that uncertainty explicit.
"""
from __future__ import annotations

import sys

WM_POWERBROADCAST = 0x0218
WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016
PBT_APMSUSPEND = 4
PBT_APMRESUMECRITICAL = 6
PBT_APMRESUMESUSPEND = 7
PBT_APMRESUMEAUTOMATIC = 18
ENDSESSION_CLOSEAPP = 1
ENDSESSION_LOGOFF = 0x80000000


def observed_event(message, wparam, lparam):
    flags = int(lparam) & 0xffffffff
    if message == WM_POWERBROADCAST:
        if wparam == PBT_APMSUSPEND:
            return 'SUSPEND', dict(source='windows', event='suspend', native_flags=flags)
        if wparam in (PBT_APMRESUMECRITICAL, PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC):
            return 'AWAKE', dict(source='windows', event='resume', native_flags=flags)
    if message == WM_ENDSESSION and wparam:
        if flags & ENDSESSION_CLOSEAPP:
            return 'UNKNOWN', dict(source='windows', event='application_end', native_flags=flags)
        event = 'logoff' if flags & ENDSESSION_LOGOFF else 'shutdown_or_restart'
        return 'SESSION_END', dict(source='windows', event=event, native_flags=flags)
    return None


class _NativePowerWindow:
    """An invisible top-level HWND receives power broadcasts and session end."""
    def __init__(self, callback):
        import ctypes
        from ctypes import wintypes
        from PySide6.QtCore import QAbstractNativeEventFilter, Qt
        from PySide6.QtWidgets import QApplication, QWidget

        app = QApplication.instance()
        if sys.platform != 'win32' or app is None or app.platformName().lower() != 'windows':
            raise OSError('Native Windows notification window is unavailable.')
        self.app, self.window, self.handle, self.filter = app, None, None, None
        self.user32 = ctypes.WinDLL('user32', use_last_error=True)
        self.user32.RegisterSuspendResumeNotification.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.user32.RegisterSuspendResumeNotification.restype = wintypes.HANDLE
        self.user32.UnregisterSuspendResumeNotification.argtypes = [wintypes.HANDLE]
        self.user32.UnregisterSuspendResumeNotification.restype = wintypes.BOOL
        window = self.window = QWidget(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        hwnd = int(window.winId())
        self.hwnd = hwnd

        class NativeFilter(QAbstractNativeEventFilter):
            def nativeEventFilter(self, event_type, pointer):
                if bytes(event_type) not in (b'windows_generic_MSG', b'windows_dispatcher_MSG'):
                    return False, 0
                msg = ctypes.cast(int(pointer), ctypes.POINTER(wintypes.MSG)).contents
                if int(msg.hwnd or 0) != hwnd:
                    return False, 0
                return callback(int(msg.message), int(msg.wParam), int(msg.lParam))

        self.filter = NativeFilter()
        app.installNativeEventFilter(self.filter)
        self.handle = self.user32.RegisterSuspendResumeNotification(hwnd, 0)
        if not self.handle:
            error = ctypes.get_last_error()
            self.close()
            raise OSError(error, 'Could not register Windows suspend/resume notifications.')

    def close(self):
        if self.handle:
            self.user32.UnregisterSuspendResumeNotification(self.handle)
            self.handle = None
        if self.filter is not None:
            self.app.removeNativeEventFilter(self.filter)
            self.filter = None
        if self.window is not None:
            self.window.close()
            self.window.deleteLater()
            self.window = None


class WindowsPowerNotifications:
    """Pass observed facts to the server's bounded owner queue, never to USB."""
    def __init__(self, queue_host_event, *, backend_factory=_NativePowerWindow):
        self.queue_host_event = queue_host_event
        self.backend_factory = backend_factory
        self.backend = None
        self.last = None

    def _emit(self, state, flags):
        key = state, flags['event'], flags['native_flags']
        if key != self.last:
            self.last = key
            self.queue_host_event(state, dict(flags))

    def notify(self, message, wparam, lparam):
        if message == WM_QUERYENDSESSION:
            return True, 1  # A query is not an observed session end; never veto it.
        event = observed_event(message, wparam, lparam)
        if event is not None:
            self._emit(*event)
        return False, 0

    def __enter__(self):
        try:
            self.backend = self.backend_factory(self.notify)
        except OSError:
            self._emit('UNKNOWN', dict(source='windows', event='listener_unavailable', native_flags=0))
        else:
            self._emit('AWAKE', dict(source='windows', event='process_start', native_flags=0))
        return self

    def close(self):
        if self.backend is not None:
            self.backend.close()
            self.backend = None
        # Listener teardown is not a new host state. In particular, do not
        # overwrite an observed SESSION_END before the owner drains its queue.

    def __exit__(self, *_):
        self.close()
