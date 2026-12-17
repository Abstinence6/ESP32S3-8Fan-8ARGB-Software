"""Run Light without importing or starting the legacy GUI or agent."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import errno
from pathlib import Path
import re
import socket
import sys
from threading import Thread
import time

from ..sacn_bridge import SACN_PORT
from ..openrgb_native import PORT as SDK_PORT
from .. import windows_updater
from .connection import settings_path
from .history import SensorHistory
from .icons import configure_application
from .openrgb import RGB_POLL_SECONDS
from .sensors import LightSensors
from .server import ASSETS, HOST, PORT, STATIC, create_server
from .tray import Tray, open_browser, run_event_loop
from .update_flow import Updates, finish_startup, prove_startup
from .windows_host import LogonTask, START_IN_TRAY, WindowsHost
from .windows_power import WindowsPowerNotifications


class ListenerOccupied(OSError):
    """A live listener (not just TIME_WAIT) already owns the Light port."""


def start_server(*, restarting, **options):
    deadline = time.monotonic() + 20
    while True:
        try:
            return create_server(**options)
        except OSError as exc:
            if not restarting or (exc.errno != errno.EADDRINUSE and getattr(exc, 'winerror', 0) not in (10013, 10048)):
                raise
            # Windows exclusive bind can fail while the closed server's sockets
            # drain. A responding listener means a different launch owns it.
            try:
                with socket.create_connection((HOST, PORT), timeout=.25):
                    raise ListenerOccupied('Another process owns the Light listener.') from exc
            except (ConnectionRefusedError, TimeoutError):
                pass
            if time.monotonic() >= deadline:
                raise
            time.sleep(.25)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    verify, no_update = None, False
    allowed_restart_args = ('--no-browser', '--openrgb', '--openrgb-sdk', START_IN_TRAY)
    if argv[:1] == [windows_updater.INSTALL_FLAG]:
        return windows_updater.run_helper(argv[1:], app_name='FanARGB Light',
                                          allowed_restart_args=allowed_restart_args)
    if argv[:1] == [windows_updater.VERIFY_FLAG]:
        if (not windows_updater.supported() or len(argv) < 3 or not re.fullmatch('[0-9a-f]{32}', argv[2])
                or any(arg not in allowed_restart_args for arg in argv[3:])):
            return 2
        stage = Path(argv[1])
        target = Path(sys.executable).resolve()
        try:
            windows_updater.validate_stage(stage, target)
            expected = {route: (STATIC / name).read_bytes() for route, (name, _) in ASSETS.items()}
            if not all(expected.values()):
                raise ValueError('Empty bundled browser asset.')
        except (OSError, ValueError) as exc:
            windows_updater.record_startup_error(stage, target, f'Startup preflight: {type(exc).__name__}: {exc}')
            return 2
        verify, argv = (stage, argv[2], expected), argv[3:]
    elif argv[:1] == [windows_updater.SKIP_FLAG] and windows_updater.supported():
        no_update, argv = True, argv[1:]
    parser = argparse.ArgumentParser(description="Run the PC-local FanARGB Light browser UI.")
    parser.add_argument("--no-browser", action="store_true", help="Start without opening a browser.")
    parser.add_argument(START_IN_TRAY, action="store_true", help="Start in the Windows notification area.")
    parser.add_argument("--openrgb", action="store_true", help="Legacy E1.31 opt-in (127.0.0.1:5568/UDP); saved GUI permissions take precedence.")
    parser.add_argument("--openrgb-sdk", action="store_true",
                        help="Legacy SDK opt-in (127.0.0.1:6743/TCP); saved GUI permissions take precedence.")
    args = parser.parse_args(argv)
    try:
        restart_args = tuple(flag for flag in allowed_restart_args if flag in argv)
        updates = Updates(restart_args=restart_args, **({'current': lambda: None} if no_update else {}))
        server = start_server(restarting=verify is not None or no_update,
                              openrgb_port=SACN_PORT if args.openrgb else None,
                              openrgb_native_port=SDK_PORT if args.openrgb_sdk else None, updates=updates)
    except OSError as exc:
        print(f"Could not start FanARGB Light (HTTP {HOST}:{PORT}): {exc}", file=sys.stderr)
        if verify is not None:
            windows_updater.record_startup_error(verify[0], Path(sys.executable).resolve(),
                                                 f'HTTP server initialization: {type(exc).__name__}: {exc}')
            if isinstance(exc, ListenerOccupied):
                return windows_updater.GUI_VERIFY_BLOCKED_EXIT  # Another Light already won the loopback socket.
        return 1
    try:
        with server:
            return run(server, args, verify)
    except Exception as exc:
        if verify is None:
            raise
        windows_updater.record_startup_error(verify[0], Path(sys.executable).resolve(),
                                             f'Application initialization: {type(exc).__name__}: {exc}')
        return 1


def run(server, args, verify):
    server.verifying_startup = verify is not None
    app, tray, timer_factory = None, None, None
    if sys.platform == 'win32':
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication

        app = QApplication(['FanARGB Light'])
        configure_application(app)
        app.setQuitOnLastWindowClosed(False)
        tray = Tray(app, server)
        timer_factory = QTimer
    show_browser = not args.no_browser and (not args.start_in_tray or tray is None or tray.icon is None)
    poll_interval = RGB_POLL_SECONDS  # Studio and audio can start without an OpenRGB flag.
    with ExitStack() as stack:
        if app is not None:
            stack.enter_context(WindowsPowerNotifications(server.queue_host_event))
            bundle = getattr(sys, '_MEIPASS', None)
            server.windows_host = stack.enter_context(WindowsHost(LogonTask(openrgb=args.openrgb, openrgb_sdk=args.openrgb_sdk),
                bundle=Path(bundle) / 'SensorHelper' if bundle else None))
            server.history = stack.enter_context(SensorHistory(settings_path().with_name('sensor-history.sqlite3')))
        sensors = stack.enter_context(LightSensors(settings=settings_path().with_name('pc-sensors.json'), history=server.history))
        server.sensors = sensors
        server.reactive_sensors = sensors.reactive_snapshot
        print(f"FanARGB Light: {server.origin}", flush=True)
        if server.openrgb is not None:
            print(f"OpenRGB E1.31: {HOST}:{SACN_PORT}/UDP (connect USB or paired LAN in Light)", flush=True)
        if server.rgb_settings.sdk:
            print(f"OpenRGB SDK: {HOST}:{SDK_PORT}/TCP (start in Light after connecting USB or paired LAN)", flush=True)
        try:
            if verify is not None:
                def verify_and_open():
                    if not prove_startup(server.origin, *verify, server.shutdown):
                        return
                    server.verifying_startup = False
                    try:
                        if show_browser:
                            open_browser(server.origin)
                    finally:
                        finish_startup(verify[0], Path(sys.executable).resolve(), verify[1])
                Thread(target=verify_and_open, name='light-verified-startup', daemon=True).start()
            elif show_browser:
                open_browser(server.origin)
            if app is not None and tray is not None and timer_factory is not None:
                result = run_event_loop(app, server, poll_interval, timer_factory=timer_factory,
                                        tick=lambda: tray.refresh(server))
                return 1 if server.verifying_startup else result
            server.serve_forever(poll_interval=poll_interval)
        except KeyboardInterrupt:
            pass
        finally:
            server.lighting_inputs.reset()
            server.stop_rgb()
            server.controller.wait_for_firmware()
            server.controller.disconnect()
    return 1 if server.verifying_startup else 0


if __name__ == "__main__":
    raise SystemExit(main())
