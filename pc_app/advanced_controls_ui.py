"""Optional feature panels embedded into existing FAN Channels and Wi-Fi tabs."""
from __future__ import annotations
import secrets
from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication,QComboBox,QFormLayout,QGroupBox,QHBoxLayout,
    QLabel,QLineEdit,QPushButton,QSpinBox,QVBoxLayout)
try:
    from .advanced_controls_protocol import resonance_command,parse_resonance,web_key_command,parse_web_status
except ImportError:
    from advanced_controls_protocol import resonance_command,parse_resonance,web_key_command,parse_web_status


class ResonancePanel(QGroupBox):
    def __init__(self,controller,parent=None):
        super().__init__("Резонансні діапазони RPM",parent)
        self.controller=controller
        self.connected=self.supported=False
        self.mask=0
        self.pending=None
        self.confirmed=None
        self.timer=QTimer(self);self.timer.setSingleShot(True)
        self.timer.timeout.connect(lambda:self._finish("Немає підтвердження ESP32; перечитай параметри"))
        form=QFormLayout(self)
        self.channel=QComboBox()
        for ch in range(1,9):self.channel.addItem(f"FAN {ch:02d}",ch)
        self.channel.currentIndexChanged.connect(self._selected)
        form.addRow("Вентилятор",self.channel)
        self.bands=[]
        for n in (1,2):
            row=QHBoxLayout()
            for edge in ("від","до"):
                spin=QSpinBox();spin.setRange(0,20000);spin.setSpecialValueText("Вимкнено")
                spin.setSuffix(" RPM");spin.setAccessibleName(f"Діапазон {n} {edge}")
                spin.valueChanged.connect(self._buttons)
                self.bands.append(spin);row.addWidget(spin)
            form.addRow(f"Діапазон {n}",row)
        note=QLabel("0 / 0 — вимкнути діапазон. Авто та задані RPM, лише 3-pin із калібруванням і достовірним TACH. Захист, ручний PWM та калібрування мають пріоритет.")
        note.setWordWrap(True);form.addRow(note)
        row=QHBoxLayout()
        self.read=QPushButton("Зчитати");self.read.clicked.connect(self.refresh)
        self.apply=QPushButton("Зберегти в ESP32");self.apply.clicked.connect(self.save)
        self.apply.setProperty("role","primary")
        row.addWidget(self.read);row.addWidget(self.apply);form.addRow(row)
        self.status=QLabel("Підключи ESP32");self.status.setWordWrap(True);form.addRow(self.status)
        self._buttons()

    def _available(self):
        ch=self.channel.currentData()
        return self.connected and self.supported and ch is not None and bool(self.mask&(1<<(ch-1)))

    def _buttons(self,*_args):
        ready=self._available() and self.pending is None
        self.channel.setEnabled(self.connected and self.supported and self.pending is None)
        self.read.setEnabled(ready)
        for spin in self.bands:spin.setEnabled(ready and self.confirmed is not None)
        self.apply.setEnabled(ready and self.confirmed is not None)

    def _selected(self,*_args):
        self.confirmed=None
        self.status.setText("Зчитай діапазони вибраного FAN")
        self._buttons()

    def set_mask(self,mask):
        self.mask=mask&255
        for i in range(self.channel.count()):
            self.channel.model().item(i).setEnabled(bool(self.mask&(1<<i)))
        if self.mask and not self.mask&(1<<self.channel.currentIndex()):
            if self.pending:self._finish("Склад доступних FAN змінився; перечитай параметри")
            self.channel.setCurrentIndex((self.mask&-self.mask).bit_length()-1)
        self._buttons()

    def set_connected(self,value):
        self.connected=bool(value)
        if not value:
            self.supported=False;self.mask=0;self.pending=None;self.confirmed=None;self.timer.stop()
            self.status.setText("ESP32 не підключено")
        self._buttons()

    def set_supported(self,value):
        self.supported=bool(value)
        if not value:
            self.pending=None;self.confirmed=None;self.timer.stop()
            self.status.setText("Потрібна прошивка з RESONANCE=1")
        elif self.confirmed is None and self.pending is None:
            self.status.setText("Зчитай діапазони вибраного FAN")
        self._buttons()

    def _finish(self,message):
        self.timer.stop();self.pending=None;self.confirmed=None
        self.status.setText(message);self._buttons()

    def _request(self,stage,ch,wanted,command):
        self.pending=(stage,ch,wanted)
        self._buttons()
        if not self.controller.send(command):
            self._finish("Не вдалося надіслати команду")
            return
        self.timer.start(5000)

    def refresh(self):
        if not self._available() or self.pending:return
        self.confirmed=None
        ch=self.channel.currentData()
        self.status.setText("Зчитування…")
        self._request("read",ch,None,f"RESON? {ch}")

    def save(self):
        if not self._available() or self.pending or self.confirmed is None:return
        ch=self.channel.currentData();values=tuple(s.value() for s in self.bands)
        try:command=resonance_command(ch,values)
        except ValueError as exc:self.status.setText(str(exc));return
        self.status.setText("Очікуємо запис NVS і зчитування…")
        self._request("ack",ch,values,command)

    def handle_line(self,line):
        if line=="OK RESON":
            if self.pending and self.pending[0]=="ack":
                _,ch,wanted=self.pending
                self._request("verify",ch,wanted,f"RESON? {ch}")
            return True
        if line.startswith("ERR RESON"):
            if self.pending:self._finish("ESP32 відхилила запис; перечитай діапазони")
            return True
        if not line.startswith("RESON "):return False
        try:ch,values,ready=parse_resonance(line)
        except ValueError:
            if self.pending:self._finish("Некоректна відповідь ESP32")
            return True
        if not self.pending or self.pending[1]!=ch or self.pending[0]=="ack":return True
        stage,_,wanted=self.pending
        self.pending=None;self.timer.stop()
        self.confirmed=values
        for spin,value in zip(self.bands,values):spin.setValue(value)
        state="Готовий за TACH/калібруванням" if ready else "Неактивний: потрібні калібрування і достовірний TACH"
        text="Збережено і перевірено" if stage=="verify" and wanted==values else "Зчитано з ESP32"
        if stage=="verify" and wanted!=values:text="Readback не збігається — запис не підтверджено"
        self.status.setText(text+" · "+state);self._buttons()
        return True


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
