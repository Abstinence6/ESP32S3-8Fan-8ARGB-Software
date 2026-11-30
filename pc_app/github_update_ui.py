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
        PACKAGES, Release, download_release, latest_release, update_status, FIRMWARE_TARGET,
    )
    from .lan_ota import probe_ota
except ImportError:
    from github_updates import (
        PACKAGES, Release, download_release, latest_release, update_status, FIRMWARE_TARGET,
    )
    from lan_ota import probe_ota


class ReleaseCheckWorker(QThread):
    outcome = Signal(object, str)

    def run(self) -> None:
        try:
            release = latest_release(component="firmware")
        except (ValueError, TypeError, KeyError) as exc:
            self.outcome.emit(None, str(exc))
        else:
            self.outcome.emit(release, "")


class LatestApplicationWorker(QThread):
    """Resolve one stable release and extract a verified application, never FULL."""
    outcome=Signal(object,str,str,int)

    def __init__(self,current,destination,parent=None,*,allow_unknown=False,ota_ip=None):
        super().__init__(parent)
        self.current=current;self.destination=destination
        self.allow_unknown=allow_unknown
        self.ota_ip=ota_ip

    def run(self):
        try:
            release=latest_release(component="firmware")
            state=update_status(self.current,release.tag)
            if state in ("current","installed_newer"):
                self.outcome.emit(release,"","",0)
                return
            if state!="newer" and not (state=="unknown" and self.allow_unknown):
                raise ValueError("Версію ESP32 не підтверджено; потрібна явна згода на заміну прошивки")
            limit=None
            if self.ota_ip is not None:
                _,target,limit=probe_ota(self.ota_ip)
                if target!=FIRMWARE_TARGET:
                    raise ValueError("Несумісна OTA-ціль: "+target+"; очікується "+FIRMWARE_TARGET)
            digest,size=download_release(release,"firmware",self.destination,application=True)
            if limit is not None and size>limit:
                raise ValueError(f"Application BIN ({size} Б) не поміщається в OTA-слот ({limit} Б)")
            self.outcome.emit(release,"",digest,size)
        except (OSError,ValueError,TypeError,KeyError) as exc:
            self.outcome.emit(None,str(exc),"",0)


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
        super().__init__("Оновлення ESP32 · GitHub Releases")
        self.maintenance = maintenance
        self.release: Release | None = None
        self.worker: QThread | None = None
        self._last_destination = ""
        layout = QVBoxLayout(self)
        self.status = QLabel("Прошивка GitHub: не перевірено")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = self.action_row = ActionFlowLayout(spacing=8)
        self.check_button = QPushButton("Перевірити оновлення")
        self.check_button.setProperty("role","primary")
        self.check_button.clicked.connect(self.check)
        buttons.addWidget(self.check_button)
        self.latest_ota_button=QPushButton("Оновити OTA")
        self.latest_ota_button.setProperty("role","primary")
        self.latest_ota_button.clicked.connect(lambda:self.maintenance.start_latest("ota"))
        buttons.addWidget(self.latest_ota_button)
        self.latest_usb_button=QPushButton("Оновити USB")
        self.latest_usb_button.clicked.connect(lambda:self.maintenance.start_latest("usb"))
        buttons.addWidget(self.latest_usb_button)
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
        idle = not self.maintenance.busy()
        self.check_button.setEnabled(idle)
        self.latest_ota_button.setEnabled(idle)
        self.latest_usb_button.setEnabled(idle)
        ready = idle and self.release is not None
        self.firmware_button.setEnabled(ready)
        self.ota_download.setEnabled(ready)
        self.page_button.setEnabled(ready)

    def set_advanced(self,visible):
        for button in (self.firmware_button,self.ota_download,self.page_button):
            button.setVisible(visible)

    def check(self) -> None:
        if self.maintenance.busy():
            return
        self.release = None
        self.status.setText("Перевіряю стабільний реліз на GitHub…")
        self.worker = ReleaseCheckWorker(self)
        self.worker.outcome.connect(self._checked)
        self.worker.finished.connect(self._update_buttons)
        self.worker.start()
        self._update_buttons()

    def _checked(self, release: object, error: str) -> None:
        if error or not isinstance(release, Release):
            self.status.setText("GitHub: " + (error or "Некоректний реліз"))
            return
        self.release = release
        current=self.maintenance.device_release
        state=update_status(current,release.tag)
        unknown_detail=("реліз не повідомлено; заміна можлива після явного підтвердження" if self.maintenance.device_api_version>0
                        else "підключи ESP32 і дочекайся VERSION?")
        detail={"newer":"доступне оновлення","current":"актуальна версія","installed_newer":"встановлена новіша версія","unknown":unknown_detail}.get(state,"некоректна версія")
        self.status.setText(f"ESP32: {current or 'невідомо'} · GitHub: {release.tag} · {detail}")
        self._update_buttons()

    def open_release_page(self) -> None:
        if self.release:
            QDesktopServices.openUrl(QUrl(self.release.page))

    def download(self, component: str) -> None:
        if component not in ("firmware", "ota") or self.release is None or self.maintenance.busy():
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
        self.worker.start()
        self._update_buttons()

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
