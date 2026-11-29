"""Local NWinfo provider controls: no fake sensors, safe stale-data semantics."""
from __future__ import annotations
import os
import sys
from PySide6.QtWidgets import QCheckBox, QGroupBox, QHBoxLayout, QGridLayout, QLabel, QPushButton, QVBoxLayout, QMessageBox
try:
    from .autostart import is_elevated, launch_elevated
except ImportError:
    from autostart import is_elevated, launch_elevated


PROVIDERS = {
    "CPU": "CPU · ядра/пакет",
    "GPU": "GPU · відеокарта",
    "SMART": "SMART · SSD/HDD",
    "DIMM": "DIMM · пам'ять",
    "INTEL": "Intel · PCH/GT",
    "ZEN": "AMD Zen · Tdie/CCD",
    "DISK": "Диски · IOPS/Latency",
}


class SensorManagerPanel(QGroupBox):
    def __init__(self, controller):
        super().__init__("Менеджер джерел NWinfo")
        self.controller = controller
        sampler = controller.sensor_sampler
        stored = str(controller.settings.value("nwinfoProviders", ""))
        enabled = set(stored.split(",")) if stored else set(PROVIDERS)
        root = QVBoxLayout(self)
        note = QLabel(
            "Окреме опитування джерел. Проблемні драйвери отримують "
            "збільшені інтервали повторних спроб; дані старші 7 с не керують вентиляторами."
        )
        note.setWordWrap(True)
        note.setMinimumWidth(0)
        root.addWidget(note)
        row = QGridLayout()
        self.checkboxes = {}
        for index, (name, label) in enumerate(PROVIDERS.items()):
            checkbox = QCheckBox(label)
            checkbox.setChecked(name in enabled)
            checkbox.setEnabled(name in sampler.permitted_providers)
            checkbox.toggled.connect(self._changed)
            row.addWidget(checkbox, index // 2, index % 2)
            self.checkboxes[name] = checkbox
        root.addLayout(row)
        second = QHBoxLayout()
        scan = QPushButton("Повторити опитування всіх")
        scan.clicked.connect(self.force_scan)
        second.addWidget(scan)
        if os.name == "nt" and getattr(sys, "frozen", False) and not is_elevated():
            elevate = QPushButton("Запустити від адміністратора…")
            elevate.setToolTip("CPU/MSR, DIMM і частина SMART потребують доступу до драйвера. GPU може читатися без підвищення.")
            elevate.clicked.connect(self._elevate)
            second.addWidget(elevate)
            note.setText("Без прав адміністратора CPU/MSR та частина SMART/DIMM можуть бути недоступними. GPU опитується окремо.")
        second.addStretch()
        root.addLayout(second)
        self.status = QLabel("Активні джерела: —")
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(0)
        root.addWidget(self.status)
        self._changed()

    def _changed(self, *_args) -> None:
        selected = {
            name for name, checkbox in self.checkboxes.items()
            if checkbox.isChecked() and checkbox.isEnabled()
        }
        self.controller.settings.setValue("nwinfoProviders", ",".join(sorted(selected)))
        self.controller.sensor_sampler.set_enabled(selected)
        self.status.setText("Активні: " + (", ".join(sorted(selected)) if selected else "жодного"))
        self.controller.sensor_sampler.refresh_all()

    def _elevate(self) -> None:
        panel = self.controller.dashboard.maintenance_panel
        updater = getattr(self.controller, "startup_updater", None)
        if any(w is not None and w.isRunning() for w in (panel.worker, panel.github_updates.worker)) or (updater and updater.busy()):
            QMessageBox.warning(self, "NWinfo", "Спочатку заверши оновлення.")
            return
        if QMessageBox.question(self, "NWinfo", "Перезапустити FanARGBControl з правами адміністратора через стандартний UAC?") != QMessageBox.StandardButton.Yes:
            return
        try:
            launch_elevated()
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "NWinfo", str(exc))
            return
        self.controller._quit_requested = True
        self.controller.close()

    def force_scan(self) -> None:
        self.controller.sensor_sampler.refresh_all()
        self.controller.refresh_temperatures()
