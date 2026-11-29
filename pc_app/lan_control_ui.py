"""Connect to LAN by IPv4 only; optional USB on/off control."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel, QLineEdit,
    QPushButton, QDialogButtonBox,
)
try:
    from .lan_ota import address
except ImportError:
    from lan_ota import address


class LanDialog(QDialog):
    def __init__(self, controller, parent=None, settings_mode=False):
        super().__init__(parent)
        self.controller=controller
        self.setWindowTitle("LAN / Wi-Fi · ESP32")
        self.setMinimumWidth(460)
        layout=QVBoxLayout(self)
        note=QLabel(
            "Вкажи IPv4 ESP32 і підключайся без ключа. LAN запускається автоматично "
            "після підключення ESP32 до Wi-Fi. Використовуй лише довірену мережу: "
            "будь-який доступний пристрій може керувати контролером. "
            "Не відкривай TCP 8766 в інтернет."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        form=QFormLayout()
        self.ip=QLineEdit(str(controller.settings.value("lanIp","")))
        form.addRow("IPv4 ESP32:",self.ip)
        layout.addLayout(form)
        self.status=QLabel(
            "LAN можна ввімкнути або вимкнути через USB." if settings_mode
            else "Введи IP-адресу ESP32."
        )
        self.status.setWordWrap(True)
        if settings_mode:
            row=QHBoxLayout()
            for caption, enabled in (("Увімкнути LAN", True), ("Вимкнути LAN", False)):
                button=QPushButton(caption)
                button.clicked.connect(lambda checked=False, value=enabled: self.set_enabled(value))
                row.addWidget(button)
            layout.addLayout(row)
            refresh=QPushButton("Прочитати стан LAN")
            refresh.clicked.connect(lambda: self.controller.send("LAN?"))
            layout.addWidget(refresh)
        else:
            button=QPushButton("Підключити LAN / Wi-Fi")
            button.clicked.connect(self.connect_lan)
            button.setDefault(True)
            self.ip.returnPressed.connect(self.connect_lan)
            layout.addWidget(button)
        layout.addWidget(self.status)
        footer=QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        footer.rejected.connect(self.reject)
        layout.addWidget(footer)

    def set_enabled(self, enabled):
        port=self.controller.port
        if not port or getattr(port,"is_lan",False):
            self.status.setText("Відключи LAN і підключи ESP32 через USB.")
            return
        if self.controller.send("LAN ON" if enabled else "LAN OFF"):
            self.controller.send("LAN?")
            self.status.setText("Очікуємо підтвердження ESP32.")

    def connect_lan(self):
        try:
            ip=address(self.ip.text())
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if self.controller.connect_to_lan(ip):
            self.accept()

    def handle_line(self,line):
        if line.startswith("LAN "):
            fields=dict(x.split("=",1) for x in line.split() if "=" in x)
            if fields.get("IP") not in (None,"-"):
                self.ip.setText(fields["IP"])
                if fields.get("API")=="2":
                    self.controller.settings.setValue("lanIp",fields["IP"])
            if fields.get("API")!="2":
                self.status.setText("Потрібна прошивка з LAN API 2 без ключа.")
            elif fields.get("READY")!="1":
                self.status.setText("LAN недоступний.")
            elif fields.get("ENABLED")=="1":
                self.status.setText("LAN увімкнено без ключа · IP: "+fields.get("IP","-"))
            else:
                self.status.setText("LAN вимкнено.")
        elif line.startswith("ERR LAN"):
            self.status.setText("ESP32 відхилив налаштування LAN.")
        elif line=="OK LAN_SAVED":
            self.status.setText("Збережено ESP32 · очікуємо стан LAN.")
