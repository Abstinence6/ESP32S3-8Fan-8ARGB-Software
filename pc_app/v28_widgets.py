"""Native v28 channel artwork and selectable cooling tiles.

No widget in this module sends a controller command or manufactures telemetry.
"""
from __future__ import annotations

import math
from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QSizePolicy,
    QStyle, QStyleOptionButton, QStylePainter, QVBoxLayout,
)
try:
    from .fan_animation import FanRotor
except ImportError:
    from fan_animation import FanRotor


def _text(value, role):
    label = QLabel(value)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setProperty("role", role)
    label.setMinimumWidth(0)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


class FanChannelTile(QPushButton):
    """A real checkable/focusable button, with independently rendered telemetry."""
    def __init__(self, channel):
        super().__init__()
        self.setObjectName("coolingChannel")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumSize(125, 76)
        self.setFixedHeight(82)
        root = QVBoxLayout(self)
        root.setContentsMargins(9, 6, 7, 6)
        root.setSpacing(3)
        row = QHBoxLayout()
        row.setSpacing(7)
        self.rotor = FanRotor(self)
        self.rotor.setFixedSize(34, 34)
        row.addWidget(self.rotor)
        stack = QVBoxLayout()
        stack.setSpacing(1)
        self.channel_label = _text(f"FAN {channel:02d} · —", "minor")
        self.name_label = _text(f"FAN {channel:02d}", "labelTitle")
        self.rpm_label = _text("— RPM", "tileRpm")
        for label in (self.channel_label, self.name_label, self.rpm_label):
            stack.addWidget(label)
        row.addLayout(stack, 1)
        root.addLayout(row, 1)
        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self.duty = QProgressBar()
        self.duty.setObjectName("fanDuty")
        self.duty.setRange(0, 100)
        self.duty.setValue(0)
        self.duty.setTextVisible(False)
        self.duty.setMinimumWidth(16)
        self.metrics = _text("—% · —°C", "minor")
        self.metrics.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        bottom.addWidget(self.duty, 2)
        bottom.addWidget(self.metrics, 3)
        root.addLayout(bottom)
        # Children never intercept the button's click, keyboard, or group-selection state.
        for widget in (self.rotor, self.channel_label, self.name_label, self.rpm_label,
                       self.duty, self.metrics):
            widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def sizeHint(self):
        return QSize(172, 82)

    def minimumSizeHint(self):
        return QSize(125, 76)

    def set_snapshot(self, channel, name, mode, rpm_text, pwm, temperature, rpm, state):
        self.channel_label.setText(f"FAN {channel:02d} · {mode}")
        self.name_label.setText(name or f"FAN {channel:02d}")
        self.rpm_label.setText(rpm_text)
        self.metrics.setText((f"{pwm}%" if pwm is not None else "—%") +
                             " · " + (f"{temperature:.1f}°C" if temperature is not None else "—°C"))
        self.duty.setValue(0 if pwm is None else pwm)
        self.duty.setToolTip("PWM: немає даних" if pwm is None else f"PWM: {pwm}%")
        self.rotor.set_rpm(rpm)
        role = {"critical": "negative", "warning": "caution"}.get(state, "minor")
        if self.channel_label.property("role") != role:
            self.channel_label.setProperty("role", role)
            self.channel_label.style().unpolish(self.channel_label)
            self.channel_label.style().polish(self.channel_label)
        if self.duty.property("state") != state:
            self.duty.setProperty("state", state)
            self.duty.style().unpolish(self.duty)
            self.duty.style().polish(self.duty)

    def set_group_color(self, color):
        palette = self.rotor.palette()
        palette.setColor(QPalette.ColorRole.Highlight, QColor(color))
        self.rotor.setPalette(palette)

    def paintEvent(self, event):
        # Native button background, hover, focus, disabled and checked visuals.
        # Labels and rotor paint over this background; text() remains available
        # for accessibility and compatibility with existing regression tests.
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = ""
        option.icon = QIcon()
        painter = QStylePainter(self)
        painter.drawControl(QStyle.ControlElement.CE_PushButton, option)


def paint_ring(painter, rect, colors=(), count=24, phase=0.0, angle=0.0, leds=True):
    """Draw v28's 110-unit ring. Samples are previews, never optical measurements."""
    p = painter
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(rect.center())
    scale = min(rect.width(), rect.height()) / 110.0
    p.scale(scale, scale)
    p.setPen(QPen(QColor("#455265"), 1.3))
    p.setBrush(QColor("#0d141e"))
    p.drawEllipse(QPointF(), 49, 49)
    p.setPen(QPen(QColor("#263343"), 10))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(), 42, 42)
    p.setPen(QPen(QColor("#354153"), 1))
    p.setBrush(QColor("#131c28"))
    p.drawEllipse(QPointF(), 33, 33)
    p.save()
    p.rotate(angle)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(100, 116, 137, 104))
    blade = QPainterPath(QPointF(-2, -4))
    blade.cubicTo(QPointF(-7,-15), QPointF(-3,-26), QPointF(7,-26))
    blade.cubicTo(QPointF(14,-26), QPointF(16,-21), QPointF(13,-16))
    blade.cubicTo(QPointF(9,-10), QPointF(4,-9), QPointF(-2,-4))
    for _ in range(6):
        p.drawPath(blade)
        p.rotate(60)
    p.restore()
    p.setPen(QPen(QColor("#556377"), 1))
    p.setBrush(QColor("#1e2938"))
    p.drawEllipse(QPointF(), 8, 8)
    if leds:
        n = max(1, min(32, int(count)))
        radius = min(4.2, 107 / n)
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(n):
            a = math.tau * i / n - math.pi / 2
            center = QPointF(42 * math.cos(a), 42 * math.sin(a))
            index = int(((i / n + phase) % 1.0) * len(colors))
            color = QColor(*colors[index]) if colors else QColor("#293647")
            if colors and max(color.red(), color.green(), color.blue()) > 20:
                glow = QColor(color)
                glow.setAlpha(42)
                p.setBrush(glow)
                p.drawEllipse(center, radius + 1.8, radius + 1.8)
            p.setBrush(color)
            p.drawEllipse(center, radius, radius)
    p.restore()


class LedRing(QFrame):
    def __init__(self, parent=None, *, height=88):
        super().__init__(parent)
        self.setFixedHeight(height)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.pixels = 24
        self._colors = ()
        self._phase = 0.0
        self._angle = 0
        self._leds = True
        self.setToolTip("Кольороіндикатор · останні відомі команди/кадри або локальна чернетка, не вимір LED")

    def set_colors(self, colors):
        colors = tuple(tuple(c) for c in colors)
        if self._colors != colors:
            self._colors = colors
            self.update()

    def set_led_count(self, count):
        n = max(1, min(32, int(count))) if count is not None else 24
        if self.pixels != n:
            self.pixels = n
            self.update()

    def set_phase(self, phase):
        if self._phase != phase:
            self._phase = phase
            self.update()

    def set_geometry_preview(self, angle, leds=True):
        if (self._angle, self._leds) != (angle, bool(leds)):
            self._angle, self._leds = angle, bool(leds)
            self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        paint_ring(p, QRectF(self.rect()), self._colors, self.pixels,
                   self._phase, self._angle, self._leds)
        p.end()
