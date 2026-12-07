"""Run one Light server behind the native Windows notification-area icon."""
from __future__ import annotations

from threading import Thread
import webbrowser


def run_event_loop(app, server, poll_interval, *, timer_factory, tick=lambda: None):
    worker = Thread(target=server.serve_forever, kwargs={'poll_interval': poll_interval}, name='LightHTTP')
    worker.start()
    timer = timer_factory()

    def refresh():
        if worker.is_alive():
            tick()
        else:
            app.quit()  # Includes staged updater shutdown; don't retain the old EXE.

    timer.timeout.connect(refresh)
    timer.start(500)
    try:
        return app.exec()
    finally:
        timer.stop()
        server.shutdown()
        worker.join()


def open_browser(origin):
    Thread(target=webbrowser.open, args=(origin,), name='LightBrowser', daemon=True).start()


class Tray:
    def __init__(self, app, server):
        from PySide6.QtWidgets import QMenu, QStyle, QSystemTrayIcon

        self.icon = self.menu = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.icon = QSystemTrayIcon(app.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon), app)
        self.menu = QMenu()
        self.state = self.menu.addAction('FanARGB Light')
        self.state.setEnabled(False)
        self.menu.addSeparator()
        self.menu.addAction('Відкрити FanARGB Light', lambda: open_browser(server.origin))
        self.menu.addAction('Вийти з FanARGB Light', app.quit)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(lambda reason: open_browser(server.origin)
                                    if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.refresh(server)
        self.icon.show()

    def refresh(self, server):
        if self.icon is not None:
            state = server.tray_state()
            if state is not None:
                self.state.setText(state)
                self.icon.setToolTip(f'FanARGB Light · {state}')
