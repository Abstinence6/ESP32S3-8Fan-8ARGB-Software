"""Find a controller on the LAN, with manual IPv4 and USB on/off fallbacks."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel, QLineEdit,
    QPushButton, QDialogButtonBox, QComboBox,
)
try:
    from .lan_ota import address
    from .lan_discovery import discover_controllers, find_identity
except ImportError:
    from lan_ota import address
    from lan_discovery import discover_controllers, find_identity


class LanDialog(QDialog):
    def __init__(self, controller, parent=None, settings_mode=False):
        super().__init__(parent)
        self.controller=controller
        self._discovery_future = None
        self._discovery_cancel = None
        self._discovery_executor = None
        self._discovery_timer = QTimer(self)
        self._discovery_timer.setInterval(75)
        self._discovery_timer.timeout.connect(self._poll_discovery)
        self.finished.connect(self._cancel_discovery)
        self.setWindowTitle("LAN / Wi-Fi · ESP32")
        self.setMinimumWidth(460)
        layout=QVBoxLayout(self)
        note=QLabel(
            "Знайди ESP32 у локальній мережі або вкажи IPv4 вручну. LAN запускається автоматично "
            "після підключення ESP32 до Wi-Fi. Використовуй лише довірену мережу: "
            "будь-який доступний пристрій може керувати контролером. "
            "Не відкривай TCP 8766 в інтернет."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        form=QFormLayout()
        self.devices = QComboBox(self)
        self.devices.addItem("Адреса вручну", None)
        self.devices.currentIndexChanged.connect(self._select_device)
        self.search = QPushButton("Знайти контролери", self)
        self.search.clicked.connect(self.start_discovery)
        if not settings_mode:
            row = QHBoxLayout()
            row.addWidget(self.devices, 1)
            row.addWidget(self.search)
            layout.addLayout(row)
        else:
            self.devices.hide()
            self.search.hide()
        self.ip=QLineEdit(str(controller.settings.value("lanIp","")))
        self.ip.textEdited.connect(lambda: self.devices.setCurrentIndex(0))
        form.addRow("IPv4 ESP32:",self.ip)
        layout.addLayout(form)
        self.status=QLabel(
            "LAN можна ввімкнути або вимкнути через USB." if settings_mode
            else "Пошук працює в одній локальній мережі. Якщо ESP32 не знайдено, введи його IP-адресу."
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

    def _select_device(self):
        candidate = self.devices.currentData()
        if candidate is not None and hasattr(self, "ip"):
            self.ip.setText(candidate.ip)

    def start_discovery(self):
        if self._discovery_future is not None and not self._discovery_future.done():
            return
        self._discovery_cancel = threading.Event()
        self._discovery_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="LANDiscovery")
        self._discovery_future = self._discovery_executor.submit(discover_controllers, self._discovery_cancel)
        self.search.setEnabled(False)
        self.status.setText("Шукаємо контролери…")
        self._discovery_timer.start()

    def _cancel_discovery(self):
        if self._discovery_cancel is not None:
            self._discovery_cancel.set()
        self._discovery_timer.stop()
        if self._discovery_executor is not None:
            self._discovery_executor.shutdown(wait=False, cancel_futures=True)
            self._discovery_executor = None
        self.search.setEnabled(True)

    def _poll_discovery(self):
        future = self._discovery_future
        if future is None or not future.done():
            return
        self._discovery_timer.stop()
        self._discovery_future = None
        if self._discovery_executor is not None:
            self._discovery_executor.shutdown(wait=False)
            self._discovery_executor = None
        self.search.setEnabled(True)
        if self._discovery_cancel is None or self._discovery_cancel.is_set():
            return
        try:
            candidates = future.result()
        except (OSError, ValueError, RuntimeError) as exc:
            self.status.setText("Пошук недоступний: " + str(exc))
            return
        self.devices.clear()
        self.devices.addItem("Адреса вручну", None)
        conflicts = False
        added = set()
        for candidate in candidates:
            try:
                find_identity(candidates, candidate.device_id)
            except OSError:
                conflicts = True
                continue
            if candidate.device_id not in added:
                self.devices.addItem(candidate.label, candidate)
                added.add(candidate.device_id)
        if len(added) == 1:
            self.devices.setCurrentIndex(1)
        self.status.setText(
            f"Знайдено: {len(added)}. ID буде перевірено під час підключення."
            if added else "Сумісні контролери не знайдено. Перевір Wi-Fi ESP32 або введи IP вручну.")
        if conflicts:
            self.status.setText(self.status.text() + " Є неоднозначні ID; їх не можна вибрати автоматично.")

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
        candidate = self.devices.currentData()
        if candidate is not None and candidate.ip == ip:
            connected = self.controller.connect_to_lan(ip, candidate=candidate)
        else:
            connected = self.controller.connect_to_lan(ip)
        if connected:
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
