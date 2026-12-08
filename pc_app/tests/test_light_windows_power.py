"""Observed Windows events and bounded host queue callbacks, never power actions."""
import os
import subprocess
import sys
import textwrap
import unittest

from pc_app.light import windows_power as power


class WindowsPowerTest(unittest.TestCase):
    def test_suspend_resume_are_facts_without_invented_sleep_type(self):
        state, flags = power.observed_event(power.WM_POWERBROADCAST, power.PBT_APMSUSPEND, 0)
        self.assertEqual((state, flags['event']), ('SUSPEND', 'suspend'))
        for reason in (power.PBT_APMRESUMECRITICAL, power.PBT_APMRESUMESUSPEND, power.PBT_APMRESUMEAUTOMATIC):
            self.assertEqual(power.observed_event(power.WM_POWERBROADCAST, reason, 0)[0], 'AWAKE')
        self.assertIsNone(power.observed_event(power.WM_POWERBROADCAST, 123, 0))

    def test_session_end_truthful_flags_query_and_cancellation(self):
        self.assertIsNone(power.observed_event(power.WM_QUERYENDSESSION, 1, 0))
        self.assertIsNone(power.observed_event(power.WM_ENDSESSION, 0, 0))
        self.assertEqual(power.observed_event(power.WM_ENDSESSION, 1, 0),
                         ('SESSION_END', dict(source='windows', event='shutdown_or_restart', native_flags=0)))
        self.assertEqual(power.observed_event(power.WM_ENDSESSION, 1, -2147483648)[1],
                         dict(source='windows', event='logoff', native_flags=0x80000000))
        self.assertEqual(power.observed_event(power.WM_ENDSESSION, 1, power.ENDSESSION_CLOSEAPP)[0], 'UNKNOWN')

    def test_context_queues_observations_and_teardown_preserves_session_end(self):
        events, backends = [], []
        class Backend:
            def __init__(self, callback):
                self.callback, self.closed = callback, False
                backends.append(self)
            def close(self):
                self.closed = True
        with power.WindowsPowerNotifications(lambda *event: events.append(event), backend_factory=Backend):
            callback = backends[0].callback
            self.assertEqual(callback(power.WM_QUERYENDSESSION, 1, 0), (True, 1))
            callback(power.WM_POWERBROADCAST, power.PBT_APMSUSPEND, 0)
            callback(power.WM_POWERBROADCAST, power.PBT_APMSUSPEND, 0)
            callback(power.WM_POWERBROADCAST, power.PBT_APMRESUMEAUTOMATIC, 0)
            callback(power.WM_ENDSESSION, 1, 0)
        self.assertEqual([event[0] for event in events], ['AWAKE', 'SUSPEND', 'AWAKE', 'SESSION_END'])
        self.assertTrue(backends[0].closed)

    def test_unavailable_listener_reports_unknown_once(self):
        events = []
        def unavailable(_):
            raise OSError('Synthetic unavailable host')
        with power.WindowsPowerNotifications(lambda *event: events.append(event), backend_factory=unavailable):
            pass
        self.assertEqual(events, [('UNKNOWN', dict(source='windows', event='listener_unavailable', native_flags=0))])

    def test_other_messages_do_not_change_host_state(self):
        events = []
        listener = power.WindowsPowerNotifications(lambda *event: events.append(event))
        self.assertEqual(listener.notify(0x000f, 0, 0), (False, 0))
        self.assertEqual(listener.notify(power.WM_ENDSESSION, 0, 0), (False, 0))
        self.assertEqual(events, [])

    @unittest.skipUnless(sys.platform == 'win32', 'Native HWND notification smoke requires Windows')
    def test_native_hwnd_dispatches_synthetic_messages_without_os_power_change(self):
        code = textwrap.dedent('''
            import ctypes, time
            from ctypes import wintypes
            from PySide6.QtWidgets import QApplication
            from pc_app.light.windows_power import *
            app = QApplication(['native-notification-test'])
            app.setQuitOnLastWindowClosed(False)
            events = []
            user32 = ctypes.WinDLL('user32', use_last_error=True)
            user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.PostMessageW.restype = wintypes.BOOL
            with WindowsPowerNotifications(lambda state, flags: events.append(state)) as listener:
                assert listener.backend is not None, events
                for reason in (PBT_APMSUSPEND, PBT_APMRESUMEAUTOMATIC):
                    assert user32.PostMessageW(listener.backend.hwnd, WM_POWERBROADCAST, reason, 0)
                    until = time.monotonic() + 2
                    expected = 'SUSPEND' if reason == PBT_APMSUSPEND else 'AWAKE'
                    while events[-1] != expected and time.monotonic() < until:
                        app.processEvents(); time.sleep(.01)
                assert events == ['AWAKE', 'SUSPEND', 'AWAKE'], events
        ''')
        env = dict(os.environ, QT_QPA_PLATFORM='windows')
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=20, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
