"""Shared percent-based ARGB editor, preserving the exact wire/NVS byte.

The percentage is relative to the permitted maximum of the mode. Legacy
studio/TARGB modes retain their existing conservative 128-byte ceiling.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QSlider, QWidget


class BrightnessSlider(QWidget):
    valueChanged = Signal(int)

    def __init__(self, maximum: int = 255, parent=None):
        super().__init__(parent)
        if not 1 <= maximum <= 255:
            raise ValueError("Invalid brightness maximum")
        self._maximum = maximum
        self._value = 0
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setSingleStep(1)
        self.slider.setPageStep(10)
        self.slider.setMinimumWidth(48)
        self.slider.setAccessibleName("Яскравість, %")
        self.readout = QLabel("0%")
        self.readout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.readout.setMinimumWidth(38)
        row.addWidget(self.slider, 1)
        row.addWidget(self.readout)
        self.slider.valueChanged.connect(self._percent_changed)
        if maximum == 255:
            self.setToolTip("Яскравість 0–100%. Глобальний ліміт струму ESP32 діє незалежно.")
        else:
            self.setToolTip(
                f"0–100% дозволеної яскравості цього режиму. "
                f"100% = приблизно {(100 * maximum + 127) // 255}% повної шкали ARGB. "
                "Ліміт струму ESP32 залишається активним."
            )
        self.slider.setToolTip(self.toolTip())
        self.readout.setToolTip(self.toolTip())

    def value(self) -> int:
        """Unmodified raw byte, for existing commands and NVS readback."""
        return self._value

    def percent(self) -> int:
        return (self._value * 100 + self._maximum // 2) // self._maximum

    def setValue(self, raw: int) -> None:
        raw = max(0, min(self._maximum, int(raw)))
        changed = raw != self._value
        self._value = raw
        # Never round-trip an exact readback through a 101-step control.
        blocked = self.slider.blockSignals(True)
        self.slider.setValue(self.percent())
        self.slider.blockSignals(blocked)
        self.readout.setText(f"{self.percent()}%")
        if changed:
            self.valueChanged.emit(raw)

    def _percent_changed(self, percent: int) -> None:
        raw = (percent * self._maximum + 50) // 100
        changed = raw != self._value
        self._value = raw
        self.readout.setText(f"{percent}%")
        if changed:
            self.valueChanged.emit(raw)
