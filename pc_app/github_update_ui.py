"""Firmware-only GitHub Releases discovery and verified download UI."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Signal, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog, QGroupBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)

try:
    from .github_updates import (
        PACKAGES, Release, download_release, latest_release,
    )
except ImportError:
    from github_updates import (
        PACKAGES, Release, download_release, latest_release,
    )


class ReleaseCheckWorker(QThread):
    outcome = Signal(object, str)

    def run(self) -> None:
        try:
            release = latest_release(component="firmware")
        except (ValueError, TypeError, KeyError) as exc:
            self.outcome.emit(None, str(exc))
        else:
            self.outcome.emit(release, "")


class ReleaseDownloadWorker(QThread):
    outcome = Signal(str, str, str, int)

    def __init__(self, release: Release, component: str, destination: str, parent=None):
        super().__init__(parent)
        self.release = release
        self.component = component
        self.destination = destination

    def run(self) -> None:
        try:
            digest, size = download_release(
                self.release, "firmware" if self.component == "ota" else self.component, self.destination,
                application=self.component == "ota"
            )
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.outcome.emit(self.component, str(exc), "", 0)
        else:
            self.outcome.emit(self.component, "", digest, size)


try:
    from .responsive_layout import ActionFlowLayout
except ImportError:
    from responsive_layout import ActionFlowLayout


class GitHubUpdatePanel(QGroupBox):
    def __init__(self, maintenance):
        super().__init__("GitHub Releases")
        self.maintenance = maintenance
        self.release: Release | None = None
        self.worker: QThread | None = None
        self._last_destination = ""
        layout = QVBoxLayout(self)
        self.status = QLabel("Прошивка GitHub: не перевірено")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = ActionFlowLayout(spacing=8)
        self.check_button = QPushButton("Перевірити оновлення")
        self.check_button.setProperty("role","primary")
        self.check_button.clicked.connect(self.check)
        buttons.addWidget(self.check_button)
        self.firmware_button = QPushButton("FULL BIN…")
        self.firmware_button.clicked.connect(lambda: self.download("firmware"))
        buttons.addWidget(self.firmware_button)
        self.ota_download = QPushButton("OTA BIN…")
        self.ota_download.clicked.connect(lambda: self.download("ota"))
        buttons.addWidget(self.ota_download)
        self.page_button = QPushButton("GitHub")
        self.page_button.clicked.connect(self.open_release_page)
        buttons.addWidget(self.page_button)
        layout.addLayout(buttons)
        self.firmware_button.setToolTip("Повний образ для USB; запис з 0x0 скидає NVS.")
        self.ota_download.setToolTip("Application BIN для оновлення через Wi-Fi; NVS зберігається.")
        self._update_buttons()

    def _update_buttons(self) -> None:
        idle = self.worker is None or not self.worker.isRunning()
        self.check_button.setEnabled(idle)
        ready = idle and self.release is not None
        self.firmware_button.setEnabled(ready)
        self.ota_download.setEnabled(ready)
        self.page_button.setEnabled(ready)

    def check(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            return
        self.release = None
        self.status.setText("Перевіряю стабільний реліз на GitHub…")
        self.worker = ReleaseCheckWorker(self)
        self.worker.outcome.connect(self._checked)
        self.worker.finished.connect(self._update_buttons)
        self._update_buttons()
        self.worker.start()

    def _checked(self, release: object, error: str) -> None:
        if error or not isinstance(release, Release):
            self.status.setText("GitHub: " + (error or "Некоректний реліз"))
            return
        self.release = release
        self.status.setText(f"GitHub: {release.tag} · обери BIN")
        self._update_buttons()

    def open_release_page(self) -> None:
        if self.release:
            QDesktopServices.openUrl(QUrl(self.release.page))

    def download(self, component: str) -> None:
        if component not in ("firmware", "ota") or self.release is None or self.worker is not None and self.worker.isRunning():
            return
        package = "firmware" if component == "ota" else component
        name, filename = PACKAGES[package]
        if component == "ota":
            filename = "firmware.bin"
        try:
            asset = self.release.package(package)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        title = ("Application BIN для OTA" if component == "ota"
                 else "Повна прошивка N16R8 PROTOTYPE-R2 (0x0)")
        # Explicit download click and save-file chooser are sufficient;
        # no extra question/OK dialog, no implicit execution or flashing.
        suffix = "ESP32 firmware (*.bin)"
        path, _ = QFileDialog.getSaveFileName(
            self, f"Зберегти {title}", filename, suffix
        )
        if not path:
            return
        self._last_destination = path
        self.worker = ReleaseDownloadWorker(self.release, component, path, self)
        self.worker.outcome.connect(self._downloaded)
        self.worker.finished.connect(self._update_buttons)
        self.status.setText("Завантажую та перевіряю GitHub Release…")
        self._update_buttons()
        self.worker.start()

    def _downloaded(self, component: str, error: str, sha: str, size: int) -> None:
        if error:
            self.status.setText("Помилка перевірки GitHub Release: " + error)
            return
        name = Path(self._last_destination).name
        self.status.setText(
            f"Перевірено: {name} · {size // 1024} КБ · SHA-256 {sha[:12]}…"
        )
        if component == "ota":
            self.maintenance.firmware_path = self._last_destination
            self.maintenance.selected_sha256 = sha
            self.maintenance.status.setText("OTA BIN · " + name)
            self.maintenance.status.setToolTip(sha)
            self.maintenance.ota_dialog.path = self._last_destination
            self.maintenance.ota_dialog.file.setText(name)
            self.status.setText("OTA BIN завантажено")
        elif component == "firmware":
            self.maintenance.firmware_path = self._last_destination
            self.maintenance.selected_sha256 = sha
            self.maintenance.status.setText(
                f"FULL BIN · {name} · запис скидає NVS"
            )
            self.maintenance.status.setToolTip(sha)
            self.status.setText("FULL BIN завантажено · NVS RESET")
