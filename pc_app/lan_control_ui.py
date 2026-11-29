"""USB pairing and explicit LAN connection."""
from __future__ import annotations
import secrets
from PySide6.QtWidgets import QDialog,QVBoxLayout,QHBoxLayout,QFormLayout,QLabel,QLineEdit,QPushButton,QDialogButtonBox,QApplication
try:
    from .lan_ota import address,key_bytes
except ImportError:
    from lan_ota import address,key_bytes

class LanDialog(QDialog):
    def __init__(self,controller,parent=None,pairing=False):
        super().__init__(parent)
        self.controller=controller
        self.setWindowTitle("LAN · ESP32")
        self.setMinimumWidth(460)
        layout=QVBoxLayout(self)
        note=QLabel("Один раз встанови окремий LAN ключ через USB. Далі підключайся через локальну мережу. Ключ не записується в налаштування Windows. HMAC захищає команди від підміни, але трафік не шифрується. Не відкривай порт в інтернет.")
        note.setWordWrap(True);layout.addWidget(note)
        form=QFormLayout()
        self.ip=QLineEdit(str(controller.settings.value("lanIp","")))
        self.key=QLineEdit();self.key.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("IPv4:",self.ip);form.addRow("LAN ключ:",self.key);layout.addLayout(form)
        self.status=QLabel("Парування доступне лише через USB." if pairing else "Підключися за збереженим ключем.")
        self.status.setWordWrap(True)
        if pairing:
            row=QHBoxLayout()
            for caption,fn in (("Новий ключ",lambda:self.key.setText(secrets.token_hex(32))),("Копіювати",self.copy),("Зберегти через USB",self.provision)):
                b=QPushButton(caption);b.clicked.connect(fn);row.addWidget(b)
            layout.addLayout(row)
            off=QPushButton("Вимкнути LAN через USB");off.clicked.connect(self.disable);layout.addWidget(off)
        else:
            b=QPushButton("Підключити LAN");b.clicked.connect(self.connect_lan);layout.addWidget(b)
        layout.addWidget(self.status)
        footer=QDialogButtonBox(QDialogButtonBox.StandardButton.Close);footer.rejected.connect(self.reject);layout.addWidget(footer)
    def copy(self):
        try:key_bytes(self.key.text().strip())
        except ValueError as exc:self.status.setText(str(exc));return
        QApplication.clipboard().setText(self.key.text().strip());self.status.setText("Збережи ключ у менеджері паролів.")
    def provision(self):
        key=self.key.text().strip().lower()
        try:key_bytes(key)
        except ValueError as exc:self.status.setText(str(exc));return
        if not self.controller.port or getattr(self.controller.port,"is_lan",False):self.status.setText("Потрібен USB");return
        if self.controller.send("LAN KEY "+key):self.controller.send("LAN?");self.status.setText("Ключ надіслано; очікуємо readback.")
    def disable(self):
        if self.controller.port and not getattr(self.controller.port,"is_lan",False):
            self.controller.send("LAN KEY OFF");self.controller.send("LAN?")
    def connect_lan(self):
        try:ip=address(self.ip.text());key=self.key.text().strip();key_bytes(key)
        except ValueError as exc:self.status.setText(str(exc));return
        if self.controller.connect_to_lan(ip,key):
            self.key.clear();self.accept()
    def handle_line(self,line):
        self.status.setText(line)
        if line.startswith("LAN "):
            fields=dict(x.split("=",1) for x in line.split() if "=" in x)
            if fields.get("IP") not in (None,"-"):self.ip.setText(fields["IP"])
    def reject(self):
        self.key.clear();super().reject()
