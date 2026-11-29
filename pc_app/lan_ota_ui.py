"""Explicit OTA pairing and update dialog; key is kept only in memory."""
from __future__ import annotations
import secrets
from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QPushButton,
    QMessageBox, QFileDialog, QHBoxLayout, QVBoxLayout, QApplication,
)
try:
    from .lan_ota import address, key_bytes, perform
except ImportError:
    from lan_ota import address, key_bytes, perform


class OtaWorker(QThread):
    outcome = Signal(bool, str)

    def __init__(self, ip, key, path, parent=None):
        super().__init__(parent)
        self.ip, self.key, self.path = ip, key, path

    def run(self):
        try:
            result = perform(self.ip, self.key, self.path)
        except Exception as exc:
            self.outcome.emit(False, str(exc))
        else:
            self.outcome.emit(True, result)
        finally:
            self.key = ""


class OtaDialog(QDialog):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.controller = panel.controller
        self.setWindowTitle("ESP32 · OTA через Wi-Fi")
        self.path = ""
        layout = QVBoxLayout(self)
        note = QLabel("N16R8 Native USB: тільки application firmware.bin, не FULL. "
                      "Один раз встанови випадковий ключ через USB, збережи його у своєму менеджері паролів. "
                      "Подальші оновлення — через локальну мережу, USB не потрібен. "
                      "Автоматичний bootloader rollback не гарантований.")
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.ip = QLineEdit(str(self.controller.settings.value("otaLanIp", "")))
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("IPv4 ESP32:", self.ip)
        form.addRow("Ключ (64 hex):", self.key)
        layout.addLayout(form)
        row = QHBoxLayout()
        for label, fn in (("Новий ключ", self.generate), ("Копіювати ключ", self.copy_key),
                          ("Зберегти ключ через USB", self.provision), ("Вимкнути OTA (USB)", self.disable)):
            button = QPushButton(label)
            button.clicked.connect(fn)
            row.addWidget(button)
        layout.addLayout(row)
        self.file = QLabel("OTA BIN не вибрано")
        self.file.setWordWrap(True)
        choose = QPushButton("Вибрати application BIN…")
        choose.clicked.connect(self.choose)
        layout.addWidget(choose)
        layout.addWidget(self.file)
        row2 = QHBoxLayout()
        self.upload = QPushButton("Оновити через Wi-Fi")
        self.upload.clicked.connect(lambda: self.start(False))
        self.rollback = QPushButton("Відкат до попереднього BIN")
        self.rollback.clicked.connect(lambda: self.start(True))
        row2.addWidget(self.upload)
        row2.addWidget(self.rollback)
        layout.addLayout(row2)
        self.status = QLabel("Для USB-парування спочатку підключи ESP32.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        footer = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        footer.rejected.connect(self.reject)
        layout.addWidget(footer)
        self.resize(640, self.sizeHint().height())
        self.choose_current()

    def choose_current(self):
        if self.panel.firmware_path:
            self.path = self.panel.firmware_path
            self.file.setText(self.path)

    def generate(self):
        self.key.setText(secrets.token_hex(32))

    def copy_key(self):
        try:
            key_bytes(self.key.text().strip())
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        QApplication.clipboard().setText(self.key.text().strip())
        self.status.setText("Ключ скопійовано. Збережи його в безпечному місці.")

    def provision(self):
        if getattr(self.controller.port,"is_lan",False):
            self.status.setText("Парування OTA потребує USB");return
        key = self.key.text().strip().lower()
        try:
            key_bytes(key)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if self.controller.send("OTA KEY " + key):
            self.controller.send("OTA?")
            self.status.setText("Ключ надіслано через USB; перевір підтвердження ESP32.")
        else:
            self.status.setText("Потрібне підключення USB.")

    def disable(self):
        if self.controller.send("OTA KEY OFF"):
            self.controller.send("OTA?")
            self.status.setText("Команду вимкнення надіслано; перевір підтвердження ESP32.")

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(self, "OTA application BIN", "", "ESP application (*.bin)")
        if path:
            self.path = path
            self.file.setText(path)

    def start(self, rollback: bool):
        if self.panel.worker is not None and self.panel.worker.isRunning():
            return
        try:
            ip = address(self.ip.text())
            key = self.key.text().strip()
            key_bytes(key)
            if not rollback and not self.path:
                raise ValueError("Вибери application BIN")
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if QMessageBox.warning(
            self, "Безпечне OTA",
            "Підтвердь, що ПК вимкнено або тестується ізольований контролер, "
            "живлення та fail-ON вентиляторів незалежно перевірено, PWR_SW ізольовано. "
            "ESP32 перезавантажиться. NVS не стирається. Продовжити?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self.controller.settings.setValue("otaLanIp", ip)
        self.upload.setEnabled(False)
        self.rollback.setEnabled(False)
        self.panel.flash_button.setEnabled(False)
        self.status.setText("OTA: перевірка і передавання…")
        self.panel.worker = OtaWorker(ip, key, None if rollback else self.path, self.panel)
        self.panel.worker.outcome.connect(self._ota_finished)
        self.panel.worker.start()

    def _ota_finished(self, ok, message):
        self.upload.setEnabled(True)
        self.rollback.setEnabled(True)
        self.panel.flash_button.setEnabled(True)
        self.status.setText(message)
        self.controller.log("OTA: " + message)

    def reject(self):
        if self.panel.worker is not None and self.panel.worker.isRunning():
            self.status.setText("Оновлення триває.")
            return
        self.key.clear()
        super().reject()
