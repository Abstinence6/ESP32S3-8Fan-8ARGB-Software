"""Bounded, read-only live NWinfo histories; one unit per plot."""
from __future__ import annotations

from collections import deque
import math
import time

import pyqtgraph as pg
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget


class SensorCharts(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.history = {}
        self._series = {}
        self._latest = {}
        self._now = None
        self._filter = ""
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(12)
        controls = QHBoxLayout()
        controls.setSpacing(10)
        self.unit = QComboBox()
        self.unit.addItem("Температура · °C", "°C")
        controls.addWidget(self.unit)
        self.sensor = QComboBox()
        self.sensor.setMinimumWidth(0)
        self.sensor.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.sensor.setMinimumContentsLength(12)
        controls.addWidget(self.sensor, 1)
        self.window = QComboBox()
        for seconds, label in ((60, "1 хв"), (300, "5 хв"), (900, "15 хв")):
            self.window.addItem(label, seconds)
        self.window.setCurrentIndex(1)
        controls.addWidget(self.window)
        root.addLayout(controls)
        self.plot = pg.PlotWidget()
        self.plot.setMinimumHeight(260)
        palette = self.palette()
        self.plot.setBackground(palette.color(QPalette.ColorRole.Base))
        for axis in ("left", "bottom"):
            self.plot.getAxis(axis).setTextPen(palette.color(QPalette.ColorRole.Text))
        self.plot.showGrid(x=True, y=True, alpha=0.2)
        self.plot.setLabel("bottom", "Час до останнього опитування", units="с")
        self.plot.setXRange(-300, 0, padding=0)
        self.curve = self.plot.plot(pen=pg.mkPen("#69b4ff", width=2),
                                    symbol="o", symbolSize=3, symbolPen=None,
                                    symbolBrush="#69b4ff")
        root.addWidget(self.plot)
        self.status = QLabel("Очікуємо реальні показання NWinfo…")
        self.status.setProperty("role","minor")
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.unit.currentIndexChanged.connect(self._populate_sensors)
        self.sensor.currentIndexChanged.connect(self._render)
        self.window.currentIndexChanged.connect(self._render)
        self._render()

    def add_sample(self, temperatures, metrics, *, now=None):
        now = time.monotonic() if now is None else now
        self._now = now
        current = {}
        for item in temperatures:
            value = float(item.celsius)
            if math.isfinite(value):
                key = ("°C", item.sensor_id)
                self._series[key] = item.name
                current[key] = value
        for item in metrics:
            value = float(item.value)
            if math.isfinite(value):
                key = (item.unit, item.sensor_id)
                self._series[key] = item.name
                current[key] = value
        self._latest = current
        for key in set(self.history) | set(current):
            samples = self.history.setdefault(key, deque(maxlen=900))
            samples.append((now, current.get(key, float("nan"))))
            while samples and now - samples[0][0] > 900:
                samples.popleft()
            if key not in current and not any(math.isfinite(v) for _, v in samples):
                del self.history[key]
                self._series.pop(key, None)
        old_unit = self.unit.currentData()
        units = sorted({key[0] for key in self._series if key[0] != "°C"})
        self.unit.blockSignals(True)
        self.unit.clear()
        self.unit.addItem("Температура · °C", "°C")
        labels = {"W": "Потужність", "%": "Навантаження", "MHz": "Частота",
                  "RPM": "Оберти", "V": "Напруга", "ms": "Затримка"}
        for unit in units:
            self.unit.addItem(f"{labels.get(unit, 'Показник')} · {unit}", unit)
        index = self.unit.findData(old_unit)
        self.unit.setCurrentIndex(max(0, index))
        self.unit.blockSignals(False)
        self._populate_sensors()

    def set_filter(self, text):
        text = text.strip().casefold()
        if text != self._filter:
            self._filter = text
            self._populate_sensors()

    def _populate_sensors(self, *_args):
        old = self.sensor.currentData()
        unit = self.unit.currentData()
        self.sensor.blockSignals(True)
        self.sensor.clear()
        candidates = sorted(
            ((key, name) for key, name in self._series.items()
             if key[0] == unit and self._filter in (name + " " + key[1]).casefold()),
            key=lambda row: (not ("package temperature" in row[1].casefold()), row[1].casefold()),
        )
        for key, name in candidates:
            self.sensor.addItem(name, key[1])
        index = self.sensor.findData(old)
        self.sensor.setCurrentIndex(max(0, index) if candidates else -1)
        self.sensor.blockSignals(False)
        self._render()

    def _render(self, *_args):
        unit = self.unit.currentData() or "°C"
        key = (unit, self.sensor.currentData())
        span = self.window.currentData() or 300
        self.plot.setLabel("left", unit)
        self.plot.setXRange(-span, 0, padding=0)
        history = self.history.get(key, ())
        points = [(t - self._now, v) for t, v in history if self._now - t <= span]
        self.curve.setData([t for t, _ in points], [v for _, v in points], connect="finite")
        values = [v for _, v in points if math.isfinite(v)]
        if not values:
            self.status.setText("Немає достовірних показань для вибраного датчика.")
            return
        current = self._latest.get(key)
        current_label = f"{current:.1f} {unit}" if current is not None else "немає свіжих даних"
        self.status.setText(f"Зараз: {current_label}  ·  MIN {min(values):.1f}  ·  MAX {max(values):.1f} {unit}")
