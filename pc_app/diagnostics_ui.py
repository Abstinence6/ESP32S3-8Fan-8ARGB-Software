"""Periodic hardware diagnostics and a guarded single-fan fault reset."""
from __future__ import annotations
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
from time import monotonic

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFileDialog, QGroupBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QTableWidget, QCheckBox,
    QTableWidgetItem, QVBoxLayout, QHeaderView,
)
try:
    from .diagnostics import parse_health, export_support_bundle
    from .device_readback_ui import DeviceReadbackPanel
    from .network_diagnostics_ui import NetworkDiagnosticPanel
except ImportError:
    from diagnostics import parse_health, export_support_bundle
    from device_readback_ui import DeviceReadbackPanel
    from network_diagnostics_ui import NetworkDiagnosticPanel


HEALTH_POLL_MS = 15000
HEALTH_TIMEOUT_MS = 3000
RESET_HINT = "Для скидання потрібна актуальна аварія FAN від ESP32."


@dataclass
class _HealthRequest:
    port: object
    channel: int | None
    purpose: str
    deadline: float
    rows: dict[int, tuple[bool, bool]] = field(default_factory=dict)  # fault, available
    malformed: bool = False
    expired: bool = False


class DiagnosticPanel(QGroupBox):
    health_observed = Signal(object)

    def __init__(self, controller):
        super().__init__("Автодіагностика")
        self.controller = controller
        self.records = {}
        self.installed_mask = 255
        self._health_request: _HealthRequest | None = None
        self._fault_evidence: tuple[object, float, set[int]] | None = None
        self._confirming = False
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
        self.reset_fault_button = QPushButton()
        self.reset_fault_button.clicked.connect(self._confirm_fault_reset)
        root.addWidget(self.reset_fault_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.fault_reset_status = QLabel(RESET_HINT)
        self.fault_reset_status.setWordWrap(True)
        root.addWidget(self.fault_reset_status)
        self._health_timer = QTimer(self)
        self._health_timer.setSingleShot(True)
        self._health_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._health_timer.timeout.connect(self._health_timeout)
        self._evidence_timer = QTimer(self)
        self._evidence_timer.setSingleShot(True)
        self._evidence_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._evidence_timer.timeout.connect(self.update_fault_reset)
        self.update_fault_reset()
        self.readback = DeviceReadbackPanel(controller)
        root.addWidget(self.readback)
        self.network = NetworkDiagnosticPanel(controller.network_diagnostics)
        root.addWidget(self.network)
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.refresh)
        self.poll_timer.start(HEALTH_POLL_MS)

    def set_installed_mask(self, mask):
        self.installed_mask = mask
        self.show_all.setVisible(mask != 255)
        self._refresh_rows()
        self.update_fault_reset()

    def _refresh_rows(self):
        mask = 255 if self.show_all.isChecked() else self.installed_mask
        self.readback.set_mask(mask)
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
        self.request_health("HEALTH")

    def request_health(self, command: str) -> bool:
        # The log console uses the same single-flight reader as the timer and
        # reset: HEALTH has no request id, only a shared HEALTH_END delimiter.
        words = command.split()
        if len(command) > 256 or not words or words[0].upper() != "HEALTH":
            return False
        if len(words) == 1:
            return self._request_health(command, None, "poll")
        if len(words) == 2 and words[1].isascii() and words[1].isdigit():
            channel = int(words[1])
            if 1 <= channel <= 8:
                return self._request_health(command, channel, "poll")
        return False

    def _request_health(self, command: str, channel: int | None, purpose: str) -> bool:
        port = self.controller.port
        if port is None or self._health_request is not None or self._confirming:
            return False
        self._fault_evidence = None
        if channel is None:
            self.records.clear()
        else:
            self.records.pop(channel, None)
        self._health_request = _HealthRequest(port, channel, purpose,
                                              monotonic() + HEALTH_TIMEOUT_MS / 1000)
        self.update_fault_reset()
        if self.controller.send(command):
            self._health_timer.start(HEALTH_TIMEOUT_MS)
            return True
        self._health_request = None
        self.update_fault_reset()
        return False

    def _verified_target(self, port: object, channel: int) -> bool:
        dashboard = self.controller.dashboard
        return (port is not None and self.controller.port is port and dashboard.is_connected
                and not dashboard._demo and self.controller._version_received
                and 1 <= channel <= 8 and bool(self.installed_mask & (1 << (channel - 1)))
                and dashboard.is_channel_available(channel))

    def update_fault_reset(self) -> None:
        channel = self.controller.current_fan
        self.reset_fault_button.setText(f"Скинути аварію FAN {channel:02d}…")
        evidence = self._fault_evidence
        enabled = (not self._confirming and self._health_request is None and evidence is not None
                   and channel in evidence[2] and monotonic() < evidence[1]
                   and self._verified_target(evidence[0], channel))
        self.reset_fault_button.setEnabled(enabled)
        self.reset_fault_button.setToolTip(
            "Скидає аварію лише цього FAN після підтвердження та перевірки ESP32."
            if enabled else "Потрібна актуальна аварія вибраного встановленого FAN від ESP32.")

    def _confirm_fault_reset(self) -> None:
        self.update_fault_reset()
        if not self.reset_fault_button.isEnabled():
            return
        port, channel = self.controller.port, self.controller.current_fan
        self._confirming = True
        self.update_fault_reset()
        try:
            answer = QMessageBox.question(
                self, "Скидання аварії вентилятора",
                f"Скинути аварію лише FAN {channel:02d}? ESP32 подасть 100% PWM для повторного "
                "запуску. Спочатку перевір причину аварії. "
                "Температурний та апаратний захист залишаться активними.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
        finally:
            self._confirming = False
            self.update_fault_reset()
        if answer != QMessageBox.StandardButton.Yes:
            return
        if (self.controller.current_fan != channel or not self._verified_target(port, channel)
                or not self._request_health(f"HEALTH {channel}", channel, "precheck")):
            self.fault_reset_status.setText(f"FAN {channel:02d}: команду скидання не надіслано.")
            return
        self.fault_reset_status.setText(f"FAN {channel:02d}: перевіряємо актуальну аварію в ESP32…")

    def _show_unverified(self, request: _HealthRequest, reason: str) -> None:
        if request.purpose == "precheck":
            self.fault_reset_status.setText(f"FAN {request.channel:02d}: {reason} Скидання не надіслано.")
        elif request.purpose == "readback":
            self.fault_reset_status.setText(f"FAN {request.channel:02d}: результат невідомий. {reason}")
        else:
            self.label.setText(reason)

    def _health_timeout(self) -> None:
        if (request := self._health_request) is not None and not request.expired:
            # Drain a late reply before accepting another request on this port.
            request.expired = True
            self._show_unverified(request, "ESP32 не завершив HEALTH. Дочекайся відповіді або перепідключись.")

    def reset_session(self) -> None:
        self.readback.reset_session()
        if self._health_request is not None and self._health_request.purpose != "poll":
            self._show_unverified(self._health_request, "Зв’язок з ESP32 розірвано.")
        elif self.controller.port is not None:
            self.fault_reset_status.setText(RESET_HINT)
        self._health_request = None
        self._fault_evidence = None
        self._health_timer.stop()
        self._evidence_timer.stop()
        self.records.clear()
        self.label.setText("Немає актуальних даних ESP32")
        for row in range(8):
            for col in range(1, 9):
                self.table.item(row, col).setText("—")
        self.update_fault_reset()

    def _finish_health(self) -> None:
        request = self._health_request
        if request is None:
            return
        if monotonic() >= request.deadline:
            self._health_timeout()
        self._health_request = None
        self._health_timer.stop()
        self.update_fault_reset()
        if request.expired or request.port is not self.controller.port:
            return
        channel = request.channel
        expected = set(range(1, 9)) if channel is None else {channel}
        if request.malformed or request.rows.keys() != expected:
            self._show_unverified(request, "Відповідь HEALTH неповна або некоректна.")
            return
        self._summary()
        faulted = {ch for ch, (fault, available) in request.rows.items() if fault and available}
        self._fault_evidence = (request.port, monotonic() + HEALTH_POLL_MS / 1000, faulted)
        self._evidence_timer.start(HEALTH_POLL_MS)
        self.update_fault_reset()
        if channel is None or request.purpose == "poll":
            return
        if (not self._verified_target(request.port, channel) or not request.rows[channel][1]
                or (request.purpose == "precheck" and self.controller.current_fan != channel)):
            self._show_unverified(request, "Канал або підключення змінилися.")
            return
        if request.purpose == "readback":
            outcome = ("аварія залишається (FAULT=1)." if channel in faulted else
                       "ESP32 підтвердив FAULT=0. Це не підтверджує усунення причини аварії.")
            self.fault_reset_status.setText(f"FAN {channel:02d}: {outcome}")
            return
        if channel not in faulted:
            self._show_unverified(request, "Актуальної аварії немає.")
            return
        self._fault_evidence = None
        self.update_fault_reset()
        if (self.controller.send(f"CLEARFAULT {channel}")
                and self._request_health(f"HEALTH {channel}", channel, "readback")):
            self.fault_reset_status.setText(f"FAN {channel:02d}: очікуємо стан HEALTH від ESP32…")
        else:
            self.fault_reset_status.setText(f"FAN {channel:02d}: результат невідомий — немає зчитування HEALTH.")

    def handle_line(self, line: str) -> bool:
        if self.readback.handle_line(line):
            return True
        if line == "HEALTH_END":
            self._finish_health()
            return True
        health = parse_health(line)
        request = self._health_request
        words = line.split()
        if request is not None and words[:1] == ["HEALTH"]:
            fault = [item for item in words[2:] if item.startswith("FAULT=")]
            available = [item for item in words[2:] if item.startswith("AVAILABLE=")]
            if (health is None or fault not in (["FAULT=0"], ["FAULT=1"])
                    or available not in ([], ["AVAILABLE=0"], ["AVAILABLE=1"])
                    or health.channel in request.rows):
                request.malformed = True
                return True
            known = self.controller.dashboard._channel_mask_known
            request.rows[health.channel] = (health.fault, available == ["AVAILABLE=1"] or (not available and known))
        if health is None:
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
