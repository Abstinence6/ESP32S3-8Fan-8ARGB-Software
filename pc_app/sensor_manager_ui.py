"""Windows sensor polling and read-only privileged helper controls."""
from __future__ import annotations
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QComboBox, QGroupBox, QHBoxLayout, QLabel,
                               QMessageBox, QPushButton, QVBoxLayout)
try:
    from .nwinfo_sensors import SENSOR_POLL_MS_OPTIONS
except ImportError:
    from nwinfo_sensors import SENSOR_POLL_MS_OPTIONS
try:
    from .autostart import (install_sensor_helper, remove_sensor_helper,
                            sensor_helper_task_status)
except ImportError:
    from autostart import (install_sensor_helper, remove_sensor_helper,
                           sensor_helper_task_status)


try:
    from .responsive_layout import ActionFlowLayout
except ImportError:
    from responsive_layout import ActionFlowLayout


class SensorManagerPanel(QGroupBox):
    def __init__(self, controller):
        super().__init__("Датчики ПК")
        self.controller = controller
        root = QVBoxLayout(self)
        row = QHBoxLayout()
        label = QLabel("Частота опитування")
        self.poll_interval = QComboBox()
        self.poll_interval.setAccessibleName("Інтервал опитування датчиків ПК")
        labels = {500: "2 Гц · 0,5 с", 1000: "1 Гц · 1 с",
                  1500: "0,67 Гц · 1,5 с", 2000: "0,5 Гц · 2 с",
                  3000: "0,33 Гц · 3 с"}
        for interval in SENSOR_POLL_MS_OPTIONS:
            self.poll_interval.addItem(labels[interval], interval)
        self.poll_interval.setCurrentIndex(self.poll_interval.findData(controller.sensor_poll_ms))
        self.poll_interval.setToolTip(
            "Інтервал опитування в GUI / агенті. Повільні джерела й помічник "
            "мають власну частоту, а повторні спроби — захисні затримки.")
        self.poll_interval.currentIndexChanged.connect(
            lambda _: controller.set_sensor_poll_interval(self.poll_interval.currentData()))
        row.addWidget(label)
        row.addWidget(self.poll_interval)
        row.addStretch(1)
        root.addLayout(row)
        self.force_scan_button = QPushButton("Повторити опитування всіх")
        self.force_scan_button.clicked.connect(self.force_scan)
        self.helper_status = QLabel("Привілейований помічник: перевірка…")
        self.helper_status.setWordWrap(True)
        self.helper_status.setMinimumWidth(0)
        helper_row = ActionFlowLayout()
        helper_row.addWidget(self.force_scan_button)
        self.install_helper_button = QPushButton("Встановити / оновити помічник (UAC)")
        self.install_helper_button.clicked.connect(self.install_helper)
        helper_row.addWidget(self.install_helper_button)
        self.remove_helper_button = QPushButton("Видалити помічник")
        self.remove_helper_button.clicked.connect(self.remove_helper)
        helper_row.addWidget(self.remove_helper_button)
        root.addLayout(helper_row)
        root.addWidget(self.helper_status)
        self.helper_timer = QTimer(self)
        self.helper_timer.setInterval(5000)
        self.helper_timer.timeout.connect(self.refresh_helper_status)
        self.refresh_helper_status()
        self.helper_timer.start()

    def refresh_helper_status(self) -> None:
        task = sensor_helper_task_status()
        connected = bool(getattr(self.controller.sensor_sampler, "helper_connected", False))
        if task == "Налаштовано":
            state = "підключений" if connected else "немає зв'язку"
            self.helper_status.setText(f"Привілейований помічник: завдання є; {state}.")
            self.remove_helper_button.setEnabled(True)
            self.install_helper_button.setText("Оновити помічник (UAC)")
        else:
            self.helper_status.setText("Привілейований помічник не встановлено. Доступні лише сенсори без нього.")
            self.remove_helper_button.setEnabled(False)
            self.install_helper_button.setText("Встановити помічник (UAC)")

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

    def force_scan(self) -> None:
        self.controller.sensor_sampler.refresh_all()
        self.controller.refresh_temperatures()
