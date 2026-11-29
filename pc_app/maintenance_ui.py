"""Maintenance UI: portable settings backup and guarded firmware upgrade."""
from __future__ import annotations
import os
import time
from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QFileDialog, QGroupBox, QHBoxLayout, QLabel,
    QMessageBox, QProgressBar, QPushButton, QVBoxLayout, QSizePolicy,QGridLayout,
)

try:
    from .config_backup import to_json, from_json, restore_settings
    from .firmware_update import inspect_flash_image, flash_firmware, flash_preflight
    from .serial_owner import SerialProxyClient
    from .github_update_ui import GitHubUpdatePanel
    from .lan_ota_ui import OtaDialog
except ImportError:
    from config_backup import to_json, from_json, restore_settings
    from firmware_update import inspect_flash_image, flash_firmware, flash_preflight
    from serial_owner import SerialProxyClient
    from github_update_ui import GitHubUpdatePanel
    from lan_ota_ui import OtaDialog


class FlashWorker(QThread):
    outcome = Signal(bool, str)

    def __init__(self, port: str, firmware_path: str, image_sha256: str, parent=None):
        super().__init__(parent)
        self.port = port
        self.firmware_path = firmware_path
        self.image_sha256 = image_sha256

    def run(self) -> None:
        try:
            flash_firmware(self.port, self.firmware_path, expected_sha256=self.image_sha256)
        except (Exception, SystemExit) as exc:
            # An explicit esptool zero SystemExit is success.
            if isinstance(exc, SystemExit) and exc.code in (0, None):
                self.outcome.emit(True, "Прошивку записано")
            else:
                self.outcome.emit(False, f"Помилка прошивання: {exc}")
        else:
            self.outcome.emit(True, "Прошивку записано")


class MaintenancePanel(QGroupBox):
    def __init__(self, controller):
        super().__init__("")
        self.setObjectName("maintenanceWorkspace")
        self.controller = controller
        self.worker = None
        self.firmware_path = ""
        self.selected_sha256 = ""
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        layout = QGridLayout(self)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(10)
        self.github_updates = GitHubUpdatePanel(self)
        self.github_updates.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        layout.addWidget(self.github_updates,0,0,1,2)
        usb = QGroupBox("USB · прошивка ESP32-S3")
        usb_layout = QVBoxLayout(usb)
        ota = QGroupBox("OTA через Wi-Fi")
        ota_layout = QVBoxLayout(ota)
        backup = QGroupBox("Резервні копії ПК")
        backup_layout = QVBoxLayout(backup)
        backup_row = QVBoxLayout()
        export = QPushButton("Експорт налаштувань ПК…")
        export.clicked.connect(self.export_settings)
        backup_row.addWidget(export)
        restore = QPushButton("Імпорт налаштувань ПК…")
        restore.clicked.connect(self.import_settings)
        backup_row.addWidget(restore)
        backup_row.addStretch(1)
        backup_layout.addLayout(backup_row)

        flash_row = QHBoxLayout()
        choose = QPushButton("Вибрати BIN…")
        choose.clicked.connect(self.choose_firmware)
        flash_row.addWidget(choose)
        self.status = QLabel("Прошивка не вибрана")
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(0)
        flash_row.addWidget(self.status, 1)
        usb_layout.addLayout(flash_row)
        self.flash_button = QPushButton("Прошити ESP32 через USB")
        self.flash_button.clicked.connect(self.flash)
        self.flash_button.setProperty("role","primary")
        self.flash_button.setToolTip("Перед записом перевір живлення вентиляторів. FULL BIN стирає NVS.")
        usb_layout.addWidget(self.flash_button)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.ota_dialog = None
        self.ota_active_offset = None
        self.ota_supported = False
        self.ota_button = QPushButton("OTA через Wi-Fi…")
        self.ota_button.clicked.connect(self.open_ota)
        self.ota_button.setProperty("role","primary")
        ota_note=QLabel("Перевір з’єднання та сумісність образу перед OTA.")
        ota_note.setWordWrap(True)
        ota_note.setMinimumWidth(0)
        ota_layout.addWidget(ota_note)
        ota_layout.addWidget(self.ota_button)
        self.lan_button=QPushButton("LAN…")
        self.lan_button.clicked.connect(self.controller.open_lan_settings)
        ota_layout.addWidget(self.lan_button)
        usb_layout.addWidget(self.progress)
        info = QLabel("FULL BIN скидає NVS. Перед записом забезпеч незалежне охолодження ПК.")
        info.setWordWrap(True)
        info.setProperty("role", "minor")
        usb_layout.addWidget(info)
        layout.addWidget(usb,1,0)
        layout.addWidget(ota,1,1)
        layout.addWidget(backup,2,0,1,2)
        layout.setColumnStretch(0,1)
        layout.setColumnStretch(1,1)

    def open_ota(self) -> None:
        if self.ota_dialog is None:
            self.ota_dialog = OtaDialog(self)
        else:
            self.ota_dialog.choose_current()
        self.ota_dialog.choose_current()
        self.ota_dialog.open()
        if self.controller.port:
            self.controller.send("OTA?")
            if getattr(self.controller.port, "is_lan", False):
                self.ota_dialog.prepare(False)

    def handle_ota_line(self, line: str) -> None:
        if line.startswith("OTA "):
            fields = dict(x.split("=", 1) for x in line.split() if "=" in x)
            try:
                self.ota_active_offset = int(fields["ACTIVE"])
            except (KeyError, ValueError):
                self.ota_active_offset = None
        if self.ota_dialog is not None:
            self.ota_dialog.handle_line(line)

    def export_settings(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Експорт налаштувань", "fanargb-settings.json", "JSON (*.json)"
        )
        if not path:
            return
        try:
            target = Path(path)
            temp = target.with_suffix(".tmp")
            temp.write_text(to_json(self.controller.settings), encoding="utf-8")
            os.replace(temp, target)
            self.controller.log(f"Налаштування ПК експортовано: {path} (без паролів)")
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Експорт", str(exc))

    def import_settings(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Імпорт налаштувань", "", "JSON (*.json)"
        )
        if not path:
            return
        try:
            data = from_json(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Імпорт", str(exc))
            return
        if QMessageBox.question(
            self, "Відновити налаштування",
            "Перезаписати вибір датчиків, профілі й налаштування GUI з файлу?\n"
            "Секрети Wi-Fi/MQTT не імпортуються. Після відновлення перезапусти програму.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            count = restore_settings(self.controller.settings, data)
            QMessageBox.information(self, "Налаштування", f"Відновлено {count} параметрів. Перезапусти програму.")
        except ValueError as exc:
            QMessageBox.warning(self, "Імпорт", str(exc))

    def choose_firmware(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Оновлення ESP32-S3", "", "ESP32 firmware (*.bin)"
        )
        if not path:
            return
        self.firmware_path = ""
        self.selected_sha256 = ""
        try:
            digest, length, offset = inspect_flash_image(path)
        except (OSError, ValueError) as exc:
            self.status.setText("Помилка файлу: " + str(exc))
            self.controller.log("Прошивка: " + str(exc))
            return
        self.firmware_path = path
        self.selected_sha256 = digest
        self.status.setText(
            f"{Path(path).name} · {length//1024} КБ · {offset}" +
            (" · повний BIN стирає NVS" if offset == "0x0" else "")
        )
        self.status.setToolTip(digest)

    def flash(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            return
        if not self.firmware_path or not self.controller.port:
            self.status.setText("Вибери BIN і підключи ESP32")
            return
        if getattr(self.controller.port,"is_lan",False):
            self.status.setText("Для LAN використовуй OTA; USB-прошивання потребує COM")
            return
        proxy = isinstance(self.controller.port, SerialProxyClient)
        dashboard = self.controller.dashboard
        state = str(getattr(dashboard, "current_pc_state", "unknown"))
        last_seen = float(getattr(dashboard, "pc_state_updated_at", 0.0))
        # A stale "off" is not evidence that the machine is still off.
        if state == "off" and time.monotonic() - last_seen > 15:
            state = "unknown"
        try:
            flash_preflight(state, is_proxy=proxy)
            actual_digest, _size, offset = inspect_flash_image(self.firmware_path)
            if actual_digest != self.selected_sha256:
                raise ValueError("Файл прошивки змінився після вибору. Вибери його ще раз.")
            if offset == "0x10000" and self.ota_supported and self.ota_active_offset != 0x10000:
                raise ValueError("Активний слот не підтверджено як 0x10000. Використай OTA або перевірений FULL для USB-відновлення (NVS RESET).")
        except (OSError, ValueError) as exc:
            self.status.setText("Прошивання заблоковано: " + str(exc))
            self.controller.log("Прошивання: " + str(exc))
            return

        port = str(self.controller.port_box.currentData())
        if not port or port == "None":
            self.status.setText("Не визначено COM-порт")
            return
        # "Прошити" is the sole explicit action; no modal STEND, checkbox
        # or second confirmation after image/hash/preflight validation.
        if state != "off":
            self.controller.log(
                "Прошивання: стан ПК не підтверджено OFF; "
                "перед записом потрібна фізична ізоляція вентиляторів/PWR_SW"
            )
        self.controller.disconnect(manual=True)
        self.flash_button.setEnabled(False)
        self.progress.setRange(0, 0)
        self.progress.setVisible(True)
        self.status.setText(
            f"Запис {offset}… не відключай USB" +
            (" · повний BIN скидає NVS" if offset == "0x0" else "")
        )
        self.worker = FlashWorker(port, self.firmware_path, actual_digest, self)
        self.worker.outcome.connect(self._finished)
        self.worker.start()

    def _finished(self, success: bool, message: str) -> None:
        self.progress.setVisible(False)
        self.flash_button.setEnabled(True)
        self.status.setText(message)
        self.controller.log(
            ("ESP32-S3: " if success else "Помилка ESP32-S3: ") + message
        )
        if success:
            self.status.setText(message + " · підключися до COM повторно")
