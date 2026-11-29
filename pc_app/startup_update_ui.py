"""Nonblocking startup update check, one explicit install confirmation."""
from __future__ import annotations

from pathlib import Path
import sys

from PySide6.QtCore import QObject, QThread, Qt, Slot
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog

try:
    from .github_updates import APP_VERSION, is_newer_release, latest_release
    from . import windows_updater as updater
except ImportError:
    from github_updates import APP_VERSION, is_newer_release, latest_release
    import windows_updater as updater


class UpdateWorker(QThread):
    def __init__(self, operation, parent=None):
        super().__init__(parent)
        self.operation = operation
        self.result = None
        self.error = ""

    def run(self):
        try:
            self.result = self.operation()
        except Exception as exc:
            self.error = str(exc)


class StartupUpdater(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.worker = None
        self.progress = None
        self.checked = False
        self._callback = None

    def busy(self):
        return self.worker is not None and self.worker.isRunning()

    def _start(self, operation, callback):
        self._callback = callback
        self.worker = UpdateWorker(operation, self)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    @Slot()
    def _finished(self):
        # A QObject slot runs on the GUI thread, not the downloading thread.
        worker, callback = self.worker, self._callback
        self.worker = None
        self._callback = None
        result, error = worker.result, worker.error
        worker.deleteLater()
        callback(result, error)

    def _maintenance_busy(self):
        panel = self.window.dashboard.maintenance_panel
        return any(w is not None and w.isRunning()
                   for w in (panel.worker, panel.github_updates.worker))

    def check(self):
        if self.checked or not updater.supported():
            return
        self.checked = True
        self._start(lambda: latest_release(component="windows"), self._checked)

    def _checked(self, release, error):
        if error:
            self.window.log("Оновлення програми: " + error)
            return
        if not is_newer_release(APP_VERSION, release.tag) or self._maintenance_busy():
            return
        self.window._restore_from_tray()
        answer = QMessageBox.question(
            self.window, "Оновлення FanARGBControl",
            f"Доступна нова версія {release.tag}.\n"
            f"Поточна версія: {APP_VERSION}.\n\n"
            "Завантажити, встановити та перезапустити програму?",
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Ok)
        if answer != QMessageBox.StandardButton.Ok or self._maintenance_busy():
            return
        self.progress = QProgressDialog(
            f"Завантаження {release.tag}…", "", 0, 0, self.window)
        self.progress.setCancelButton(None)
        self.progress.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.progress.setMinimumDuration(0)
        self.progress.setAutoClose(False)
        self.progress.setAutoReset(False)
        self.progress.show()
        target = Path(sys.executable).resolve()
        self._start(lambda: updater.prepare_update(release, target), self._downloaded)

    def _downloaded(self, result, error):
        if self.progress is not None:
            self.progress.hide()
            self.progress.deleteLater()
            self.progress = None
        if error:
            QMessageBox.warning(self.window, "Оновлення", error)
            return
        stage, digest = result
        target = Path(sys.executable).resolve()
        if self._maintenance_busy():
            updater.cleanup_stage(stage, target)
            self.window.log("Оновлення відкладено: триває робота з прошивкою")
            return
        try:
            updater.launch_helper(stage, target, digest)
        except (OSError, ValueError) as exc:
            updater.cleanup_stage(stage, target)
            QMessageBox.warning(self.window, "Оновлення", str(exc))
            return
        # Real exit, even if close normally minimizes the GUI to the tray.
        self.window._quit_requested = True
        if self.window.close():
            QApplication.instance().quit()
