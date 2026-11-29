"""Local NWinfo provider controls: no fake sensors, safe stale-data semantics."""
from __future__ import annotations
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QCheckBox, QGroupBox, QHBoxLayout, QGridLayout, QLabel,
                               QMessageBox, QPushButton, QVBoxLayout)
try:
    from .autostart import (install_sensor_helper, remove_sensor_helper,
                            sensor_helper_task_status)
except ImportError:
    from autostart import (install_sensor_helper, remove_sensor_helper,
                           sensor_helper_task_status)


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
        self.sensor_note = note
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
        if getattr(sampler, "unprivileged", False):
            note.setText("Звичайний режим Windows: GPU, доступні диски та системні показники без UAC. "
                         "CPU/MSR і температури DIMM недоступні без дозволеного драйвера. "
                         "Криві MAX не підміняють відсутню CPU-температуру показанням GPU.")
        second.addStretch()
        root.addLayout(second)
        self.status = QLabel("Активні джерела: —")
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(0)
        root.addWidget(self.status)
        helper_row = QHBoxLayout()
        self.helper_status = QLabel("Привілейований помічник: перевірка…")
        self.helper_status.setWordWrap(True)
        helper_row.addWidget(self.helper_status, 1)
        self.install_helper_button = QPushButton("Встановити / оновити помічник (UAC)")
        self.install_helper_button.clicked.connect(self.install_helper)
        helper_row.addWidget(self.install_helper_button)
        self.remove_helper_button = QPushButton("Видалити помічник")
        self.remove_helper_button.clicked.connect(self.remove_helper)
        helper_row.addWidget(self.remove_helper_button)
        root.addLayout(helper_row)
        helper_help = QLabel(
            "UAC потрібен для встановлення, оновлення й видалення. Підтверджуй його для того самого Windows-облікового запису; GUI надалі працює без підвищення прав."
        )
        helper_help.setWordWrap(True)
        root.addWidget(helper_help)
        self.helper_timer = QTimer(self)
        self.helper_timer.setInterval(5000)
        self.helper_timer.timeout.connect(self.refresh_helper_status)
        self.refresh_helper_status()
        self.helper_timer.start()
        self._changed()

    def refresh_helper_status(self) -> None:
        task = sensor_helper_task_status()
        connected = bool(getattr(self.controller.sensor_sampler, "helper_connected", False))
        if task == "Налаштовано":
            state = "підключений" if connected else "немає зв'язку"
            self.helper_status.setText(f"Привілейований помічник: завдання є; {state}.")
            self.remove_helper_button.setEnabled(True)
            self.install_helper_button.setText("Оновити помічник (UAC)")
            if getattr(self.controller.sensor_sampler, "unprivileged", False):
                if connected:
                    self.sensor_note.setText(
                        "GUI працює без адмінправ; сенсорний помічник підключений окремо. "
                        "CPU/MSR, DIMM та платформи показують лише датчики, доступні драйверу й обладнанню."
                    )
                else:
                    self.sensor_note.setText(
                        "GUI працює без адмінправ; завдання помічника налаштоване, але з'єднання ще немає. "
                        "Перевір запуск завдання або перезайди в обліковий запис."
                    )
        else:
            self.helper_status.setText("Привілейований помічник не встановлено. Доступні лише сенсори без нього.")
            self.remove_helper_button.setEnabled(False)
            self.install_helper_button.setText("Встановити помічник (UAC)")
            if getattr(self.controller.sensor_sampler, "unprivileged", False):
                self.sensor_note.setText(
                    "Звичайний режим Windows: GPU, доступні диски та системні показники без UAC. "
                    "Щоб спробувати читання CPU/MSR і DIMM, встанови окремий сенсорний помічник із UAC. "
                    "GUI залишатиметься без підвищених прав; відсутню температуру не підміняємо іншою."
                )

    def install_helper(self) -> None:
        try:
            self.helper_status.setText("Перевіряю пакет і запитую UAC…")
            install_sensor_helper()
            self.helper_status.setText("Очікую завершення встановлення після підтвердження UAC…")
            QTimer.singleShot(1500, self.refresh_helper_status)
        except (OSError, ValueError, FileNotFoundError) as exc:
            QMessageBox.warning(self, "Сенсорний помічник", str(exc))
            self.refresh_helper_status()

    def remove_helper(self) -> None:
        answer = QMessageBox.question(
            self, "Видалити сенсорний помічник",
            "Буде видалено окреме завдання автозапуску та захищений пакет помічника. Продовжити?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            remove_sensor_helper()
            self.helper_status.setText("Очікую завершення видалення після підтвердження UAC…")
            QTimer.singleShot(1500, self.refresh_helper_status)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Сенсорний помічник", str(exc))
            self.refresh_helper_status()

    def _changed(self, *_args) -> None:
        selected = {
            name for name, checkbox in self.checkboxes.items()
            if checkbox.isChecked() and checkbox.isEnabled()
        }
        self.controller.settings.setValue("nwinfoProviders", ",".join(sorted(selected)))
        self.controller.sensor_sampler.set_enabled(selected)
        self.status.setText("Активні: " + (", ".join(sorted(selected)) if selected else "жодного"))
        self.controller.sensor_sampler.refresh_all()

    def force_scan(self) -> None:
        self.controller.sensor_sampler.refresh_all()
        self.controller.refresh_temperatures()
