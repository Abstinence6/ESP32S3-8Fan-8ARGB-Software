"""Explicit authenticated OTA, without manual credential entry."""
from __future__ import annotations
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory
from PySide6.QtCore import QSettings, QThread, QTimer, Signal, Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QPushButton,
    QMessageBox, QFileDialog, QHBoxLayout, QVBoxLayout, QGridLayout, QWidget,
)
try:
    from .lan_ota import PORT, address, perform, probe_ota, inspect_ota
    from .github_updates import latest_release, download_release
    from .ota_credentials import SETTING, protect, unprotect
    from .responsive_layout import ActionFlowLayout
except ImportError:
    from lan_ota import PORT, address, perform, probe_ota, inspect_ota
    from github_updates import latest_release, download_release
    from ota_credentials import SETTING, protect, unprotect
    from responsive_layout import ActionFlowLayout


class OtaWorker(QThread):
    outcome = Signal(bool, str)

    def __init__(self, ip, key, path, parent=None, *, expected_sha256=None):
        super().__init__(parent)
        self.ip, self.key, self.path = ip, key, path
        self.expected_sha256=expected_sha256
        self.result=None

    def run(self):
        try:
            message = (perform(self.ip,self.key,self.path,expected_sha256=self.expected_sha256)
                       if self.expected_sha256 is not None else perform(self.ip,self.key,self.path))
            self.result=(True,message)
        except Exception as exc:
            self.result=(False,str(exc))
        finally:
            self.key=""
        # The UI consumes result only on QThread.finished, not this signal.
        self.outcome.emit(*self.result)


class OtaPrepareWorker(QThread):
    outcome = Signal(bool, str, str)

    def __init__(self, ip, destination, parent=None):
        super().__init__(parent)
        self.ip, self.destination = ip, destination
        self.result=None

    def run(self):
        try:
            _,target,limit=probe_ota(self.ip)
            if not self.destination:
                self.result=(True,f"OTA доступне · {target} · {limit//1024} КБ","")
            else:
                release=latest_release(component="firmware")
                download_release(release,"firmware",self.destination,application=True)
                image,_=inspect_ota(self.destination,target)
                if len(image)>limit:raise ValueError("Образ не поміщається в OTA-слот")
                self.result=(True,f"{release.tag}: OTA BIN перевірено",self.destination)
        except Exception as exc:
            self.result=(False,str(exc),"")
        self.outcome.emit(*self.result)


class OtaDialog(QDialog):
    def __init__(self, panel, *, embedded=False):
        super().__init__(panel)
        self.embedded = embedded
        if embedded:
            self.setWindowFlags(Qt.WindowType.Widget)
        self.panel = panel
        self.controller = panel.controller
        self.setWindowTitle("ESP32 · OTA через Wi-Fi")
        self.path = ""
        self._download_dir = None
        self._pending = None
        self._active_worker=None
        self._worker_kind=None
        self._pair_timer = QTimer(self)
        self._pair_timer.setSingleShot(True)
        self._pair_timer.timeout.connect(self._pair_timeout)
        layout = QVBoxLayout(self)
        # Preserve the real preflight information; keep the single OTA card
        # compact and the warning accessible without duplicating a form.
        note = QLabel("Лише application BIN · NVS зберігається · перша підготовка через USB.")
        note.setWordWrap(True)
        note.setProperty("role", "minor")
        note.setToolTip("N16R8 Native USB: не використовуй FULL BIN. "
                        "Після скидання NVS або зміни контролера повтори підготовку OTA. "
                        "Автоматичний bootloader rollback не гарантований.")
        layout.addWidget(note)
        form = QGridLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(10)
        self.ip = QLineEdit(str(self.controller.settings.value("otaLanIp", self.controller.settings.value("lanIp", ""))))
        self.ip.setPlaceholderText("IPv4 ESP32")
        ip_label = QLabel("IP / Host")
        ip_label.setBuddy(self.ip)
        form.addWidget(ip_label, 0, 0)
        form.addWidget(self.ip, 0, 1)
        self.port_label = QLabel(str(PORT))
        self.port_label.setObjectName("otaPort")
        self.port_label.setToolTip("Фіксований порт автентифікованого OTA у прошивці ESP32.")
        form.addWidget(QLabel("Порт"), 0, 2)
        form.addWidget(self.port_label, 0, 3)
        form.setColumnStretch(1, 1)
        form.setColumnStretch(3, 1)
        layout.addLayout(form)

        self.file = QLabel("OTA BIN не вибрано")
        self.file.setWordWrap(True)
        self.file.setMinimumWidth(0)
        self.file_controls=QWidget()
        file_row=QHBoxLayout(self.file_controls);file_row.setContentsMargins(0,0,0,0)
        self.choose_button = QPushButton("Вибрати application BIN…")
        self.choose_button.clicked.connect(self.choose)
        file_row.addWidget(self.choose_button)
        file_row.addWidget(self.file, 1)
        layout.addWidget(self.file_controls)

        self.action_row = ActionFlowLayout(spacing=8)
        self.pair_button = QPushButton("Підготувати OTA через USB")
        self.pair_button.clicked.connect(self.provision)
        self.disable_button = QPushButton("Вимкнути OTA (USB)")
        self.disable_button.clicked.connect(self.disable)
        self.probe_button = QPushButton("Перевірити OTA")
        self.probe_button.clicked.connect(lambda: self.prepare(False))
        self.download_button = QPushButton("OTA BIN з GitHub")
        self.download_button.clicked.connect(lambda: self.prepare(True))
        self.rollback = QPushButton("Відкат до попереднього BIN")
        self.rollback.clicked.connect(lambda: self.start(True))
        self.upload = QPushButton("Оновити через Wi-Fi")
        self.upload.setProperty("role", "primary")
        self.upload.clicked.connect(lambda: self.start(False))
        for button in (self.pair_button, self.disable_button, self.probe_button,
                       self.download_button, self.rollback, self.upload):
            self.action_row.addWidget(button)
        layout.addLayout(self.action_row)
        self.status = QLabel(
            "OTA підготовлено на цьому ПК." if self.controller.settings.value(SETTING, "")
            else "Для першого OTA підключи ESP32 через USB і натисни «Підготувати OTA через USB»."
        )
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        if not self.embedded:
            footer = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            footer.rejected.connect(self.reject)
            layout.addWidget(footer)
            self.resize(640, self.sizeHint().height())
        self.choose_current()

    def set_advanced(self,visible):
        self.file_controls.setVisible(visible)
        for button in (self.probe_button,self.download_button,self.rollback,self.upload,self.disable_button):
            button.setVisible(visible)

    def choose_current(self):
        port = self.controller.port
        if port and getattr(port, "is_lan", False):
            self.ip.setText(port.ip)
        if not self.path and self.panel.firmware_path:
            self.path = self.panel.firmware_path
            self.file.setText(self.path)

    def prepare(self, download=False):
        if self._pending is not None or any(w is not None and w.isRunning()
                for w in (self.panel.worker, self.panel.github_updates.worker)):
            return
        try:
            ip = address(self.ip.text())
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        destination = ""
        if download:
            self._download_dir = TemporaryDirectory(prefix="fanargb-ota-")
            destination = str(Path(self._download_dir.name) / "firmware.bin")
        self.status.setText("Перевірка OTA" + (" і GitHub…" if download else "…"))
        for button in (self.probe_button, self.download_button, self.upload, self.rollback, self.pair_button, self.disable_button, self.panel.flash_button):
            button.setEnabled(False)
        self._start_worker(OtaPrepareWorker(ip,destination,self.panel),"prepare")

    def _start_worker(self,worker,kind):
        self.panel.worker=self._active_worker=worker
        self._worker_kind=kind
        worker.finished.connect(self._worker_finished)
        worker.start()
        self.panel.github_updates._update_buttons()

    def _worker_finished(self):
        worker=self._active_worker
        if worker is None:return
        # Never release a busy guard while an upload is still executing.
        if worker.isRunning():return
        kind=self._worker_kind
        self._active_worker=None;self._worker_kind=None
        if self.panel.worker is worker:self.panel.worker=None
        result=getattr(worker,"result",None)
        try:
            if kind=="prepare":
                self._prepared(*(result or (False,"Перевірка завершилася без результату","")))
            else:
                ok,message=result or (False,"Потік OTA завершився без підтвердження ESP32")
                if not ok:message+=" · Перевір VERSION? та стан контролера перед повторним записом."
                self._ota_finished(ok,message)
        finally:
            self.panel.github_updates._update_buttons()
            worker.deleteLater()

    def _prepared(self, ok, message, path):
        for button in (self.probe_button, self.download_button, self.upload, self.rollback, self.pair_button, self.disable_button, self.panel.flash_button):
            button.setEnabled(True)
        self.status.setText(message)
        if ok and path:
            self.path = path
            self.file.setText(message)
        self.controller.log("OTA: " + message)

    def _usb_ready(self):
        port = self.controller.port
        if not port or getattr(port, "is_lan", False):
            self.status.setText("Для підготовки або вимкнення OTA потрібне USB-підключення.")
            return False
        if self._pending is not None or any(w is not None and w.isRunning()
                for w in (self.panel.worker, self.panel.github_updates.worker)):
            return False
        return True

    def _pair_busy(self, busy):
        for button in (self.pair_button, self.disable_button, self.upload, self.rollback,
                       self.probe_button, self.download_button, self.panel.flash_button):
            button.setEnabled(not busy)
        if busy:
            self._pair_timer.start(5000)
        else:
            self._pair_timer.stop()
        self.panel.github_updates._update_buttons()

    def _pair_timeout(self):
        self._pending = None
        self._pair_busy(False)
        self.status.setText("ESP32 не підтвердив зміни. Перевір USB і повтори підготовку OTA.")

    def provision(self):
        if not self._usb_ready():
            return
        try:
            key = secrets.token_hex(32)
            protected = protect(key)
        except (ValueError, OSError):
            self.status.setText("Не вдалося захистити дані OTA у Windows. Налаштування ESP32 не змінено.")
            return
        # Generate and protect before sending, persist only after ESP32 ACK.
        self._pending = ("pair", protected)
        self._pair_busy(True)
        self.status.setText("Підготовка OTA через USB…")
        if not self.controller.send("OTA KEY " + key):
            self._pair_timeout()

    def disable(self):
        if not self._usb_ready():
            return
        self._pending = ("off", "")
        self._pair_busy(True)
        self.status.setText("Вимкнення OTA через USB…")
        if not self.controller.send("OTA KEY OFF"):
            self._pair_timeout()

    def handle_line(self, line):
        if line == "OK OTA_KEY":
            if self._pending is None:
                return
            operation, protected = self._pending
            self._pending = None
            self._pair_busy(False)
            settings = self.controller.settings
            if operation == "pair":
                settings.setValue(SETTING, protected)
            else:
                settings.remove(SETTING)
            settings.sync()
            if settings.status() != QSettings.Status.NoError:
                self.status.setText("Windows не зберіг стан OTA. Повтори підготовку через USB.")
            else:
                self.status.setText(
                    "OTA підготовлено. Тепер USB не потрібен." if operation == "pair"
                    else "OTA вимкнено."
                )
                self.controller.send("OTA?")
            return
        if line.startswith("ERR OTA"):
            if self._pending is not None:
                self._pending = None
                self._pair_busy(False)
            self.status.setText("ESP32 відхилив налаштування OTA.")
            return
        if line.startswith("OTA "):
            fields = dict(x.split("=", 1) for x in line.split() if "=" in x)
            if fields.get("IP") not in (None, "-"):
                self.ip.setText(fields["IP"])
            if self._pending is not None or self._active_worker is not None:
                return
            if fields.get("READY") != "1":
                self.status.setText("OTA недоступне у поточній прошивці.")
            elif fields.get("ENABLED") == "1" and self.controller.settings.value(SETTING, ""):
                self.status.setText("OTA активне · дані доступу збережено у Windows.")
            elif fields.get("ENABLED") == "1":
                self.status.setText("OTA активне · підготуй доступ на цьому ПК через USB.")
            else:
                self.status.setText("OTA вимкнено · підготуй через USB.")

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(self, "OTA application BIN", "", "ESP application (*.bin)")
        if path:
            self.path = path
            self.file.setText(path)

    def start(self, rollback: bool, *, confirmed=False, expected_sha256=None):
        if self._pending is not None or any(w is not None and w.isRunning()
                for w in (self.panel.worker, self.panel.github_updates.worker)):
            return
        try:
            ip = address(self.ip.text())
            key = unprotect(str(self.controller.settings.value(SETTING, "")))
            if not rollback and not self.path:
                raise ValueError("Вибери application BIN")
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if not confirmed and QMessageBox.warning(
            self, "Безпечне OTA",
            "Підтвердь, що ПК вимкнено або тестується ізольований контролер, "
            "живлення та fail-ON вентиляторів незалежно перевірено, PWR_SW ізольовано. "
            "ESP32 перезавантажиться. NVS не стирається. Продовжити?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self.controller.settings.setValue("otaLanIp", ip)
        for button in (self.upload, self.rollback, self.pair_button, self.disable_button,
                       self.probe_button, self.download_button, self.panel.flash_button):
            button.setEnabled(False)
        self.status.setText("OTA: перевірка і передавання…")
        args=(ip,key,None if rollback else self.path,self.panel)
        worker=(OtaWorker(*args,expected_sha256=expected_sha256)
                if expected_sha256 is not None else OtaWorker(*args))
        self._start_worker(worker,"write")
        return True

    def _ota_finished(self, ok, message):
        for button in (self.upload, self.rollback, self.pair_button, self.disable_button,
                       self.probe_button, self.download_button, self.panel.flash_button):
            button.setEnabled(True)
        self.status.setText(message)
        self.controller.log("OTA: " + message)
        if self.panel._auto_context is not None:self.panel._latest_written(ok,message)

    def reject(self):
        if self.panel.worker is not None and self.panel.worker.isRunning():
            self.status.setText("Оновлення триває.")
            return
        if self._pending is not None:
            self.status.setText("Очікуємо підтвердження ESP32.")
            return
        if not self.embedded:
            super().reject()
