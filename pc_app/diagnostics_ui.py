"""Read-only, periodic hardware diagnostic dashboard."""
from __future__ import annotations
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QFileDialog, QGroupBox, QHBoxLayout, QLabel, QPushButton, QTableWidget, QCheckBox,
    QTableWidgetItem, QVBoxLayout, QHeaderView,
)
try:
    from .diagnostics import parse_health, export_support_bundle
    from .network_diagnostics_ui import NetworkDiagnosticPanel
except ImportError:
    from diagnostics import parse_health, export_support_bundle
    from network_diagnostics_ui import NetworkDiagnosticPanel


class DiagnosticPanel(QGroupBox):
    health_observed = Signal(object)

    def __init__(self, controller):
        super().__init__("Автодіагностика · тільки читання")
        self.controller = controller
        self.records = {}
        self.installed_mask = 255
        root = QVBoxLayout(self)
        line = QHBoxLayout()
        self.label = QLabel("Перевірка не виконувалася")
        line.addWidget(self.label, 1)
        refresh = QPushButton("Перевірити 8 каналів")
        refresh.clicked.connect(self.refresh)
        line.addWidget(refresh)
        save = QPushButton("Експорт діагностики")
        save.clicked.connect(self.export)
        line.addWidget(save)
        bundle = QPushButton("Звіт для підтримки ZIP…")
        bundle.setToolTip("Тільки стан вентиляторів, без паролів і журналів команд")
        bundle.clicked.connect(self.export_bundle)
        line.addWidget(bundle)
        root.addLayout(line)
        self.show_all = QCheckBox("Усі фізичні канали · сервіс")
        self.show_all.setToolTip("Діагностика завжди читає всі канали; ця опція показує також приховані.")
        self.show_all.toggled.connect(lambda _: self._refresh_rows())
        root.addWidget(self.show_all)
        self.table = QTableWidget(8, 9)
        self.table.setHorizontalHeaderLabels(
            ["Канал", "PWM", "RPM", "TACH", "Джерело", "Вік, мс", "Fail-safe", "Оцінка", "Fan Health"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        for i in range(8):
            self.table.setItem(i, 0, QTableWidgetItem(str(i + 1)))
            for col in range(1, 9):
                self.table.setItem(i, col, QTableWidgetItem("—"))
        self.table.setMaximumHeight(300)
        root.addWidget(self.table)
        health = QHBoxLayout()
        save_ref = QPushButton("Зберегти RPM-еталон вибраного FAN")
        save_ref.clicked.connect(self.controller.capture_fan_reference)
        health.addWidget(save_ref)
        clear_ref = QPushButton("Скинути RPM-еталон")
        clear_ref.clicked.connect(self.controller.forget_fan_reference)
        health.addWidget(clear_ref)
        root.addLayout(health)
        self.network = NetworkDiagnosticPanel(controller.network_diagnostics)
        root.addWidget(self.network)
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.refresh)
        self.poll_timer.start(15000)

    def set_installed_mask(self, mask):
        self.installed_mask = mask
        self.show_all.setVisible(mask != 255)
        self._refresh_rows()

    def _refresh_rows(self):
        mask = 255 if self.show_all.isChecked() else self.installed_mask
        for i in range(8):
            self.table.setRowHidden(i, not bool(mask & (1 << i)))
        if self.records:
            self._summary()

    def _summary(self):
        mask = 255 if self.show_all.isChecked() else self.installed_mask
        records = [r for ch, r in self.records.items() if mask & (1 << (ch-1))]
        count = sum(bool(r.fault or not r.fresh) for r in records)
        self.label.setText(f"Перевірено {len(records)}/{mask.bit_count()} · проблемні канали: {count}")

    def refresh(self) -> None:
        if self.controller.port:
            self.records.clear()
            self.controller.send("HEALTH")

    def handle_line(self, line: str) -> bool:
        health = parse_health(line)
        if health is None:
            if line == "HEALTH_END":
                self._summary()
                return True
            return False
        self.records[health.channel] = health
        self.health_observed.emit(health)
        row = health.channel - 1
        for col, value in enumerate((
            f"{health.pwm}%", str(health.rpm), health.tach,
            health.source, str(health.age_ms) if health.age_ms is not None else "—",
            health.failsafe, health.assessment,
        ), 1):
            self.table.setItem(row, col, QTableWidgetItem(value))
        return True

    def update_fan_health(self, channel: int, label: str) -> None:
        if 1 <= channel <= 8:
            self.table.setItem(channel - 1, 8, QTableWidgetItem(label))

    def export_bundle(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Діагностика FanARGB для підтримки",
            "fanargb-support.zip", "ZIP (*.zip)",
        )
        if not path:
            return
        try:
            export_support_bundle(path, self.records)
            self.label.setText("Діагностику ZIP збережено (без паролів)")
        except (OSError, ValueError) as exc:
            self.label.setText(f"Не вдалося зберегти ZIP: {exc}")

    def export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Експорт стану ESP32",
                                              "fanargb-diagnostics.json", "JSON (*.json)")
        if not path:
            return
        try:
            data = {
                "schema": 1, "generated_utc": datetime.now(timezone.utc).isoformat(),
                "fans": [asdict(self.records[i]) for i in sorted(self.records)],
                "hardware_temp": getattr(self.controller, "_last_hwtemp_line", ""),
            }
            Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            self.label.setText("Діагностику збережено")
        except OSError as exc:
            self.label.setText(f"Не вдалося зберегти: {exc}")
