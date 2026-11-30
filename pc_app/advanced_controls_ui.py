"""Optional web control panel embedded in the existing Wi-Fi tab."""
from __future__ import annotations
import secrets
from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication,QFormLayout,QGroupBox,QHBoxLayout,
    QLabel,QLineEdit,QPushButton)
try:
    from .advanced_controls_protocol import web_key_command,parse_web_status
except ImportError:
    from advanced_controls_protocol import web_key_command,parse_web_status


class WebControlPanel(QGroupBox):
    def __init__(self,controller,parent=None):
        super().__init__("Вебінтерфейс ESP32",parent)
        self.controller=controller
        self.connected=self.supported=False
        self.pending=None
        self.state=None
        self.timer=QTimer(self);self.timer.setSingleShot(True)
        self.timer.timeout.connect(lambda:self._finish("Немає підтвердження; перечитай стан"))
        form=QFormLayout(self)
        self.address=QLabel("Адреса: —");self.address.setWordWrap(True);form.addRow(self.address)
        self.key=QLineEdit();self.key.setMaxLength(32);self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText("Створи або введи 32 hex-символи")
        self.key.textChanged.connect(self._buttons);form.addRow("Новий ключ",self.key)
        row=QHBoxLayout()
        self.generate=QPushButton("Створити ключ");self.generate.clicked.connect(self._generate)
        self.copy=QPushButton("Копіювати");self.copy.clicked.connect(self._copy)
        row.addWidget(self.generate);row.addWidget(self.copy);form.addRow(row)
        note=QLabel("Ключ не зчитується з ESP32 і не зберігається на ПК. Скопіюй його перед відключенням. Налаштування лише через USB. HTTP без TLS — тільки довірена LAN; не відкривай порт в інтернет.")
        note.setWordWrap(True);form.addRow(note)
        row=QHBoxLayout()
        self.read=QPushButton("Зчитати");self.read.clicked.connect(self.refresh)
        self.enable=QPushButton("Увімкнути / змінити ключ");self.enable.clicked.connect(self.save)
        self.disable=QPushButton("Вимкнути");self.disable.clicked.connect(self.stop)
        row.addWidget(self.read);row.addWidget(self.enable);row.addWidget(self.disable);form.addRow(row)
        self.open=QPushButton("Відкрити в браузері");self.open.clicked.connect(self.open_browser);form.addRow(self.open)
        self.status=QLabel("Підключи ESP32");self.status.setWordWrap(True);form.addRow(self.status)
        self._buttons()

    def _usb(self):
        return bool(self.controller.port) and not getattr(self.controller.port,"is_lan",False)

    def _buttons(self,*_args):
        ready=self.connected and self.supported and self.pending is None
        writable=ready and self._usb() and self.state is not None and self.state[0]
        self.read.setEnabled(ready);self.key.setEnabled(writable);self.generate.setEnabled(writable)
        try:web_key_command(self.key.text());valid=True
        except ValueError:valid=False
        self.copy.setEnabled(valid)
        self.enable.setEnabled(writable and valid)
        self.disable.setEnabled(writable and self.state[1])
        self.open.setEnabled(bool(ready and self.state and self.state[1] and self.state[2]))

    def set_connected(self,value):
        self.connected=bool(value)
        if not value:
            self.supported=False;self.pending=None;self.state=None;self.timer.stop()
            self.key.clear();self.address.setText("Адреса: —");self.status.setText("ESP32 не підключено")
        self._buttons()

    def set_supported(self,value):
        self.supported=bool(value)
        if self.supported and self.connected and self.state is None and not self.pending:self.refresh()
        elif not self.supported:
            self.pending=None;self.state=None;self.timer.stop();self.key.clear()
            self.status.setText("Потрібна прошивка з WEB_CONTROL=1")
        self._buttons()

    def _generate(self):
        if self.generate.isEnabled():self.key.setText(secrets.token_hex(16))

    def _copy(self):
        if self.copy.isEnabled():QApplication.clipboard().setText(self.key.text());self.status.setText("Ключ скопійовано. Збережи в безпечному місці.")

    def _finish(self,message):
        self.timer.stop();self.pending=None;self.state=None
        self.address.setText("Адреса: —");self.status.setText(message);self._buttons()

    def _request(self,stage,expected,command):
        self.pending=(stage,expected);self._buttons()
        if not self.controller.send(command):self._finish("Не вдалося надіслати команду");return
        self.timer.start(5000)

    def refresh(self):
        if self.connected and self.supported and not self.pending:
            self.status.setText("Зчитування…");self._request("read",None,"WEB?")

    def save(self):
        if not self.enable.isEnabled():return
        self.status.setText("Запис ключа…");self._request("ack",True,web_key_command(self.key.text()))

    def stop(self):
        if not self.disable.isEnabled():return
        self.status.setText("Вимкнення…");self._request("ack",False,"WEB OFF")

    def open_browser(self):
        if self.open.isEnabled():QDesktopServices.openUrl(QUrl("http://"+self.state[2]+":8080/"))

    def handle_line(self,line):
        if line=="OK WEB":
            if self.pending and self.pending[0]=="ack":
                self._request("verify",self.pending[1],"WEB?")
            return True
        if line.startswith("ERR WEB"):
            if self.pending:self._finish("ESP32 відхилила налаштування вебдоступу")
            return True
        if not line.startswith("WEB "):return False
        if not self.pending or self.pending[0]=="ack":return True
        try:state=parse_web_status(line)
        except ValueError:self._finish("Некоректна відповідь ESP32");return True
        stage,expected=self.pending;self.pending=None;self.timer.stop();self.state=state
        ready,enabled,ip=state
        self.address.setText("Адреса: "+("http://"+ip+":8080/" if ip and enabled else "—"))
        message="Увімкнено" if enabled else "Вимкнено"
        if stage=="verify":
            message=("Збережено і перевірено · "+message if expected==enabled and ready else "Readback не збігається")
            if not enabled:self.key.clear()
        if not ready:message="NVS недоступна"
        self.status.setText(message);self._buttons()
        return True
