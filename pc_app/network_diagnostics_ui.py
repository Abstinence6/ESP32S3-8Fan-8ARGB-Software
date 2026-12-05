"""Read-only layered connection journal with explicit stale radio observations."""
from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QGroupBox, QVBoxLayout, QFormLayout, QLabel,
                               QTableWidget, QTableWidgetItem, QHeaderView,
                               QAbstractItemView)


class NetworkDiagnosticPanel(QGroupBox):
    def __init__(self, model):
        super().__init__("Зв’язок із контролером")
        self.model = model
        self._revision = -1
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.transport = QLabel()
        self.protocol = QLabel()
        self.telemetry = QLabel()
        self.wifi = QLabel()
        self.controller = QLabel()
        for caption, widget in (("Канал ПК → ESP32", self.transport),
                                ("Відповідь ESP32", self.protocol),
                                ("Остання телеметрія FAN", self.telemetry),
                                ("Wi-Fi на ESP32", self.wifi),
                                ("Деталі контролера", self.controller)):
            widget.setWordWrap(True)
            form.addRow(caption, widget)
        layout.addLayout(form)
        self.events = QTableWidget(0, 3)
        self.events.setHorizontalHeaderLabels(["Час", "Рівень", "Подія"])
        self.events.verticalHeader().setVisible(False)
        self.events.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.events.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.events.setMaximumHeight(190)
        layout.addWidget(self.events)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.refresh()

    def refresh(self):
        model = self.model
        self.transport.setText(model.transport_summary())
        self.protocol.setText(model.protocol_summary())
        self.telemetry.setText(model.telemetry_summary())
        self.wifi.setText(model.wifi_summary())
        self.controller.setText(model.controller_summary())
        if model.revision == self._revision:
            return
        self._revision = model.revision
        events = list(model.events)[-50:]
        self.events.setRowCount(len(events))
        for row, event in enumerate(events):
            for column, value in enumerate((event.time, event.layer, event.message)):
                self.events.setItem(row, column, QTableWidgetItem(value))
        self.events.scrollToBottom()
