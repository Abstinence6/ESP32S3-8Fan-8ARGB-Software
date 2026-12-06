"""Modern, task-based PySide6 shell for the existing 8Fan/8ARGB controller.

The original controls are *moved*, not recreated. Their signal connections and
the firmware/serial/safety behaviour stay in main.py.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Iterable
import math
import time

from PySide6.QtCore import QByteArray, QPoint, QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPalette, QPen, QPixmap, QPolygonF, QShortcut
from PySide6.QtSvg import QSvgRenderer
from settings_widgets import DesktopSettingsPanel
from hardware_sensor_ui import FanTemperatureSourceDialog, HardwareSensorPanel
import feature_flags as features
from argb_studio_ui import ArgbStudioPanel
from case_layout_ui import CaseLayoutPanel
from case_layout import INSTALLED_KEY, load_installed_mask, validate_installed_mask
ARGB_INSTALLED_KEY = "installedArgbMaskV1"
from argb_effects import render_effect
from config_presets import RGB_SCENES
from profiles import PRESETS
from application_profiles_ui import ApplicationProfilesDialog
from profile_bank_ui import GlobalProfileSelector, ProfileOperation
from fan_groups_ui import FanGroupBoard
from benchmark_cooling_ui import BenchmarkCoolingDialog
from native_effects_ui import NativeEffectsPanel
from brightness_widgets import BrightnessSlider
from native_effects_protocol import MODES as NATIVE_ARGB_MODES
from reactive_argb_ui import ReactiveArgbPanel
from audio_reactive_ui import AudioReactivePanel
from temperature_argb_ui import TemperatureArgbPanel
from maintenance_ui import MaintenancePanel
from device_settings_ui import DeviceSettingsPanel
from diagnostics_ui import DiagnosticPanel
from diagnostics import FanHealth
from sensor_manager_ui import SensorManagerPanel
from responsive_layout import ResponsiveCardPair, ResponsiveCardGrid, ActionFlowLayout
from game_sync_ui import GameSyncDialog
from fan_animation import FanRotor
from v28_widgets import FanChannelTile, LedRing
from channel_names_ui import ChannelNames, ChannelTitle, plain_tooltip
from protocol import FanStatus
from github_updates import APP_VERSION, APP_COMMIT, build_identity, firmware_identity
from PySide6.QtWidgets import (
    QBoxLayout, QButtonGroup, QCheckBox, QComboBox, QFrame, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QLayout, QPushButton, QProgressBar, QRadioButton, QScrollArea, QSplitter, QColorDialog,
    QStackedWidget, QVBoxLayout, QWidget, QDialog, QLineEdit, QListWidget, QMessageBox,
    QListWidgetItem, QSizePolicy, QTabWidget, QToolButton, QStyle, QApplication, QDialogButtonBox,
    QFormLayout, QSpinBox,
)


FAN_TELEMETRY_TTL = 15.0  # > two 5 s STATUS polls, tolerant of USB jitter
ESP_TEMPERATURE_TTL = 10.0  # CoolingController::kSensorTimeoutMs
ARGB_EVIDENCE_TTL = 15.0  # A one-shot ESP32 readback is not a live feed.
ARGB_FRAME_TTL = 3.0  # Firmware releases its USB stream mode after 3 s.
ARGB_RAINBOW = ((255, 0, 0), (255, 170, 0), (0, 255, 80), (0, 120, 255), (190, 0, 255))

# Public navigation follows the approved v33 order. Legacy routes
# remain internal entry points for compatibility with controller callbacks.
PAGES = (
    ("fans", "Охолодження", "Охолодження", ""),
    ("argb", "Підсвітка", "Підсвітка", ""),
    ("esp32", "Налаштування", "Налаштування", ""),
    ("overview", "Головна", "Головна", ""),
    ("logs", "Консоль", "Консоль", ""),
)
VISIBLE_PAGES = frozenset(("fans", "argb", "esp32"))
ADVANCED_PAGES = frozenset(("esp32",))

# Modern Dashboard A8: a coherent palette with native Qt input behavior.
# Theme changes are presentation-only and never write to the controller.
STYLE = """
QFrame#sidebar { background-color: palette(base); border-right: 1px solid palette(mid); }
QFrame#topbar { background-color: palette(base); border-bottom: 1px solid palette(mid); }
QFrame#metricsStrip, QFrame#fanCard, QFrame#quietCard,
QFrame#nativeQuickStart, QFrame#nativeActions {
    background-color: palette(base); border: 1px solid palette(mid); border-radius: 8px;
}
QFrame#metricSlot { border: 1px solid palette(mid); background: palette(base); border-radius: 8px; }
QFrame#systemBanner {
    background-color: palette(base); border: 1px solid palette(mid); border-radius: 9px;
}
QFrame#overviewZone { background: palette(button); border: 1px solid palette(mid); border-radius: 8px; }
QFrame#brandMark { background: palette(midlight); border: 1px solid palette(mid); border-radius: 10px; }
QLabel[role="metricHero"] { font-size: 19pt; font-weight: 650; }
QLabel[role="eyebrow"] { color: palette(placeholder-text); font-size: 8pt; font-weight: 650; }
QPushButton[role="profileShortcut"] { padding: 6px 9px; }
QFrame#fanCard:hover { border: 1px solid palette(highlight); }
QFrame#fanCard[state="warning"] { border-color: #b68745; }
QFrame#fanCard[state="critical"] { border-color: #bb5561; }
QFrame#systemBanner[state="warning"] { border-left: 3px solid #b68745; }
QFrame#systemBanner[state="critical"] { border-left: 3px solid #bb5561; }
QFrame#fanCard[state="disabled"], QFrame#zoneTile[disabled="true"] { background-color: palette(window); }
QLabel#selectedArgbZone { background: palette(base); border: 1px solid palette(highlight); border-radius: 6px; }
QFrame#zoneTile { background-color: palette(base); border: 1px solid palette(mid); border-radius: 8px; }
QFrame#zoneTile[selected="true"] { border-color: palette(highlight); }
QFrame#systemBanner[state="normal"] { border-left: 3px solid #55b890; }
QFrame#zonePixels { background-color: transparent; border: none; border-radius: 3px; }
QFrame#zonePixels[selected="true"] { background-color: transparent; }
QFrame#settingsActionFooter { background-color: palette(base); border: 1px solid palette(mid); }
QLabel[role="brand"] { font-size: 13pt; font-weight: 700; }
QLabel[role="pageTitle"] { font-size: 20pt; font-weight: bold; }
QLabel[role="bannerTitle"] { font-size: 15pt; font-weight: 650; }
QLabel[role="bigNumber"] { font-size: 19pt; font-weight: 650; }
QLabel[role="metricValue"] { font-size: 14pt; font-weight: 650; }
QLabel[role="tileRpm"] { font-size: 11pt; font-weight: 650; }
QLabel[role="tileRpm"], QPushButton#coolingChannel QLabel { background: transparent; border: 0; }
QFrame#inspectorSection { background: transparent; border: 0; border-bottom: 1px solid palette(mid); }
QPushButton[role="zoneHeader"] { background: transparent; border: 1px solid transparent; font-size: 9pt; padding: 3px 2px; text-align: left; color: palette(placeholder-text); }
QPushButton[role="zoneHeader"]:checked { color: palette(highlight); font-weight: 650; }
QPushButton[role="zoneHeader"]:focus { border-color: palette(highlight); }
QFrame#zoneTile:hover { border-color: palette(highlight); }
QListWidget#caseChain { border: none; background: transparent; padding: 0; }
QGroupBox#maintenanceWorkspace { background: transparent; border: 0; margin: 0; padding: 0; }
QFrame#settingsForm, QFrame#channelConfigCard {
    background: palette(base); border: 1px solid palette(mid); border-radius: 9px;
}
QFrame#networkDiagram { background: palette(button); border: 1px solid palette(mid); border-radius: 8px; }
QFrame#networkDiagram QLabel { background: transparent; }
QFrame#groupReading { background: transparent; border: 0; border-bottom: 1px solid palette(mid); }
QTableWidget#applicationRuleTable { border-radius: 7px; }
QTableWidget#applicationRuleTable QLineEdit, QTableWidget#applicationRuleTable QComboBox,
QTableWidget#applicationRuleTable QSpinBox { padding: 4px 6px; }
QFrame#channelConfigCard QScrollArea, QWidget#channelConfigTable {
    background-color: palette(base);
}
QLabel#otaPort {
    background: palette(base); border: 1px solid palette(mid); border-radius: 6px; padding: 5px 10px;
}
QSlider::groove:horizontal { height: 5px; background: palette(mid); border-radius: 2px; }
QSlider::sub-page:horizontal { background: palette(highlight); border-radius: 2px; }
QSlider::handle:horizontal { width: 14px; height: 14px; margin: -5px 0; border: 1px solid palette(highlight); border-radius: 7px; background: palette(base); }
QSlider::handle:horizontal:disabled { border-color: palette(mid); }
QTableWidget, QListWidget { background: palette(base); alternate-background-color: palette(button); border: 1px solid palette(mid); border-radius: 6px; gridline-color: palette(mid); }
QTableWidget::item { padding: 4px; }
QGroupBox::title { font-weight: 600; }
QLabel[role="labelTitle"] { font-weight: bold; }
QLabel[role="sectionLabel"] { font-size: 9pt; font-weight: 600; }
QLabel[role="minor"] { font-size: 9pt; }
QLabel[role="positive"] { color: #259363; font-weight: 600; }
QLabel[role="caution"] { color: #bb863f; font-weight: 600; }
QLabel[role="negative"] { color: #cd6571; font-weight: 600; }
QPushButton[role="nav"] { background: transparent; text-align: left; border: 1px solid transparent; padding: 8px 10px; color: palette(placeholder-text); }
QPushButton[role="nav"]:hover { background-color: palette(midlight); }
QPushButton[role="nav"]:checked { border: 1px solid palette(highlight); border-left: 3px solid palette(highlight); border-radius: 7px; background-color: palette(midlight); color: palette(text); font-weight: 600; }
QPushButton[role="ghost"] { color: palette(highlight); background: transparent; border: none; text-align: left; padding: 3px 1px; }
QPushButton[role="ghost"]:hover { text-decoration: underline; }
QPushButton[role="filter"]:checked { border: 1px solid palette(highlight); }
QPushButton[role="channelSelect"] { min-height: 33px; font-weight: 500; }
QPushButton[role="channelSelect"]:checked {
    background-color: palette(highlight); color: palette(highlighted-text);
    border: 1px solid palette(highlight); font-weight: 700;
}
QPushButton[role="channelSelect"]:disabled { color: palette(mid); }
QPushButton#coolingChannel {
    border: 1px solid palette(mid); border-radius: 8px; padding: 7px 8px;
    text-align: left; background-color: palette(button); color: palette(button-text);
}
QPushButton#coolingChannel:checked {
    background-color: palette(midlight); color: palette(button-text);
    border-color: palette(highlight);
}
QPushButton#coolingChannel:disabled { color: palette(mid); }
QPushButton#coolingChannel[telemetry="warning"]:!checked { border-color: #b68745; }
QPushButton#coolingChannel[telemetry="critical"]:!checked { border-color: #bb5561; }
QPushButton#coolingChannel:focus, QPushButton#coolingChannel:hover:enabled:!checked {
    border-color: palette(highlight);
}
QPushButton#coolingChannel:checked:focus { border-color: palette(highlight); }
QPushButton[role="danger"] { border: 1px solid #bb5561; }
QProgressBar#fanDuty { border: 0; background-color: palette(midlight); min-height: 7px; max-height: 7px; }
QProgressBar#fanDuty::chunk { background-color: palette(highlight); border-radius: 3px; }
QPushButton, QToolButton {
    background: palette(button); color: palette(button-text);
    border: 1px solid palette(mid); border-radius: 7px; padding: 6px 10px;
}
QPushButton:hover:enabled, QToolButton:hover:enabled { border-color: palette(highlight); }
QPushButton:focus, QToolButton:focus { border: 1px solid palette(highlight); }
QPushButton:disabled, QToolButton:disabled { color: palette(mid); }
QPushButton[role="primary"]:enabled {
    background: palette(highlight); color: palette(highlighted-text); font-weight: 600;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background: palette(button); color: palette(text);
    border: 1px solid palette(mid); border-radius: 6px; padding: 5px;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border-color: palette(highlight);
}
QGroupBox {
    border: 1px solid palette(mid); border-radius: 9px;
    background: palette(base); margin-top: 12px; padding: 12px 8px 8px;
}
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 5px; }
QTabWidget::pane { border: 0; border-top: 1px solid palette(mid); background: palette(window); }
QTabBar::tab { background: transparent; border: 0; padding: 9px 12px; margin-right: 3px; color: palette(placeholder-text); }
QTabBar::tab:selected { color: palette(highlight); border-bottom: 2px solid palette(highlight); font-weight: 600; }
QHeaderView::section { background: palette(button); border: 0; border-bottom: 1px solid palette(mid); padding: 7px; font-weight: 600; }
QScrollArea { border: 0; }
QLabel[role="minor"], QLabel[role="sectionLabel"] { color: palette(placeholder-text); }
QProgressBar#fanDuty[state="warning"]::chunk { background-color: #b68745; }
QProgressBar#fanDuty[state="critical"]::chunk { background-color: #bb5561; }
"""


# Stroke icons from the approved A8 prototype, rendered in the current theme.
_NAV_PATHS = {
    "overview": '<path d="M3 10.5 12 3l9 7.5V21h-6v-7H9v7H3Z"/>',
    "fans": '<circle cx="12" cy="12" r="9"/><path d="M12 12c-6-2-5-7-2-7 2 0 3 4 2 7Zm0 0c4-5 8-2 6 1-1 2-5 1-6-1Zm0 0c2 6-3 8-5 5-1-2 2-5 5-5Z"/><circle cx="12" cy="12" r="1.5"/>',
    "sensors": '<path d="M9 14V5a3 3 0 0 1 6 0v9a5 5 0 1 1-6 0Z"/><path d="M12 8v9"/>',
    "argb": '<circle cx="8" cy="8" r="5"/><circle cx="16" cy="8" r="5"/><circle cx="12" cy="15" r="5"/>',
    "pc": '<path d="M12 3v9m-5.5-7a9 9 0 1 0 11 0"/>',
    "esp32": '<rect x="5" y="5" width="14" height="14" rx="2"/><rect x="9" y="9" width="6" height="6" rx="1"/><path d="M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3"/>',
    "service": '<path d="m14 7 3-4 4 1 1 4-4 3-3-1-9 10a2 2 0 1 1-3-3l10-9Z"/>',
    "logs": '<path d="m4 6 5 6-5 6m8 0h8"/>',
    "case": '<rect x="4" y="3" width="16" height="18" rx="2"/><circle cx="12" cy="9" r="3"/><circle cx="12" cy="16" r="3"/>',
    "moon": '<path d="M20.5 14.2A8.8 8.8 0 0 1 9.8 3.5 9 9 0 1 0 20.5 14.2Z"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>',
    "refresh": '<path d="M20 7v5h-5M4 17v-5h5M5 10a7 7 0 0 1 12-4l3 6M19 14a7 7 0 0 1-12 4l-3-6"/>',
    "windows": '<path d="M3 5l8-1v7H3ZM13 4l8-2v9h-8ZM3 13h8v7l-8-1ZM13 13h8v9l-8-2Z"/>',
    "wifi": '<path d="M2 8a16 16 0 0 1 20 0M5 12a11 11 0 0 1 14 0M8 16a6 6 0 0 1 8 0"/><circle cx="12" cy="20" r="0.8"/>',
    "link": '<path d="m10 13 4-4M8 16l-1 1a4 4 0 0 1-6-6l4-4a4 4 0 0 1 6 0m2 10a4 4 0 0 0 6 0l4-4a4 4 0 0 0-6-6l-1 1"/>',
    "chart": '<path d="M3 3v18h18M6 16l5-6 4 4 6-8"/>',
    "layers": '<path d="m12 3 10 6-10 6L2 9Zm-10 11 10 6 10-6"/>',
    "save": '<path d="M4 3h14l3 3v15H3V3Zm3 0v7h10V3M7 21v-7h10v7"/>',
    "check": '<path d="m5 12 4 4L19 6"/>',
    "off": '<path d="M12 2v10m-5.5-7a9 9 0 1 0 11 0"/>',
    "file": '<path d="M5 3h9l5 5v13H5ZM14 3v6h5M8 14h8m-8 3h8"/>',
    "back": '<path d="m8 6-5 5 5 5M3 11h12a5 5 0 0 1 0 10"/>',
    "usb": '<path d="M12 22V3m-3 3 3-3 3 3M12 14 6 8m0 0v-3m6 12 6-5m0 0V9"/><circle cx="6" cy="4" r="1.5"/><rect x="16" y="6" width="4" height="4"/>',
    "trash": '<path d="M4 6h16M9 6V3h6v3m-9 0 1 15h10l1-15M10 10v7m4-7v7"/>',
    "copy": '<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M16 8V3H3v13h5"/>',
    "arrow": '<path d="M3 12h17m-6-6 6 6-6 6"/>',
    "home": '<path d="M3 10.5 12 3l9 7.5V21h-6v-7H9v7H3Z"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "bolt": '<path d="m13 2-9 12h7l-1 8 10-12h-8Z"/>',
    "sliders": '<path d="M5 3v18M12 3v18M19 3v18"/><path d="M2 8h6m1 8h6m1-7h6"/>',
}

def _nav_icon(key,color):
    svg=('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
         f'stroke="{color}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">'
         +_NAV_PATHS[key]+'</svg>')
    pix=QPixmap(36,36)
    pix.fill(Qt.GlobalColor.transparent)
    painter=QPainter(pix)
    renderer=QSvgRenderer(QByteArray(svg.encode("utf-8")))
    renderer.render(painter)
    painter.end()
    pix.setDevicePixelRatio(2.0)
    return QIcon(pix)


class _PixelStrip(QFrame):
    """Only known requested colours; no assertion of physical LED state."""
    def __init__(self, parent=None, *, height=12, pixels=12):
        super().__init__(parent)
        self.setFixedHeight(height)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.pixels = pixels
        self._colors = ()

    def set_colors(self, colors):
        colors = tuple(tuple(c) for c in colors)
        if colors != self._colors:
            self._colors = colors
            self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        colors = self._colors
        step = self.width() / self.pixels
        for i in range(self.pixels):
            color = QColor(*colors[i*len(colors)//self.pixels]) if colors else self.palette().color(QPalette.ColorRole.Mid)
            p.setBrush(color)
            p.drawRoundedRect(QRectF(i*step+1,1,max(1.,step-2),max(1.,self.height()-2)),2,2)


class _RingPreview(LedRing):
    """Selectable LED ring; never a claim of physical LED readback."""
    def __init__(self, parent=None):
        super().__init__(parent, height=88)

    def mousePressEvent(self,event):
        tile=self.parentWidget()
        button=tile.findChild(QPushButton) if tile is not None else None
        if event.button() == Qt.MouseButton.LeftButton and button is not None and button.isEnabled():
            button.click()
            event.accept()
            return
        super().mousePressEvent(event)


class _ArgbZoneTile(QFrame):
    """The whole v28 ring tile selects its existing channel, without a write."""
    def mousePressEvent(self, event):
        button = self.findChild(QPushButton)
        if event.button() == Qt.MouseButton.LeftButton and button is not None and button.isEnabled():
            button.click()
            event.accept()
            return
        super().mousePressEvent(event)


class _TelemetrySpark(QWidget):
    """Tiny graph of real local temperature samples, with no demo values."""
    def __init__(self):
        super().__init__()
        self.values = deque(maxlen=30)
        self.setFixedSize(58,24)
        self.setToolTip("Останні фактичні виміри NWinfo")

    def append(self,value):
        self.values.append(value)
        self.update()

    def clear(self):
        if self.values:
            self.values.clear()
            self.update()

    def paintEvent(self,event):
        if len(self.values)<2:
            return
        p=QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(self.palette().color(QPalette.ColorRole.Highlight),1.5))
        lo,hi=min(self.values),max(self.values)
        points=[QPointF(2+(self.width()-4)*i/(len(self.values)-1),
                        self.height()-3-(self.height()-6)*(v-lo)/max(1.,hi-lo))
                for i,v in enumerate(self.values)]
        p.drawPolyline(QPolygonF(points))


def _move_controls(source: QLayout, destination: QLayout) -> None:
    """Take existing widgets from a nested layout; keep their signal wiring."""
    while source.count():
        item = source.takeAt(0)
        if item.widget() is not None:
            destination.addWidget(item.widget())
        elif item.layout() is not None:
            _move_controls(item.layout(), destination)


def _label(text: str, role: str = "minor", wrap: bool = False) -> QLabel:
    widget = QLabel(text)
    widget.setProperty("role", role)
    widget.setWordWrap(wrap)
    if wrap:
        widget.setMinimumWidth(0)
        widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return widget


def _page_header(title: str, subtitle: str) -> QWidget:
    frame = QWidget()
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(0, 0, 0, 13)
    layout.setSpacing(4)
    layout.addWidget(_label(title, "pageTitle"))
    if subtitle:
        frame.setToolTip(subtitle)
    return frame


class _CoolingScroll(QScrollArea):
    """Scroll to a complete editor rather than a graphics-view focus rectangle."""
    def ensureWidgetVisible(self, childWidget, xmargin=50, ymargin=50):
        body=self.widget()
        if body is None or (childWidget is not body and not body.isAncestorOf(childWidget)):
            return super().ensureWidgetVisible(childWidget,xmargin,ymargin)
        # QGraphicsView can return a small input-method cursor rectangle.
        # For curve editing the whole visible plot (including axes) matters.
        # Work in viewport coordinates so layout margins and scroll offsets
        # are included, and do not require unnecessary scrolling for a
        # widget already wholly in view.
        super().ensureWidgetVisible(childWidget,xmargin,ymargin)
        pos=childWidget.mapTo(self.viewport(),QPoint(0,0))
        for start,length,extent,bar,margin in (
            (pos.x(),childWidget.width(),self.viewport().width(),self.horizontalScrollBar(),xmargin),
            (pos.y(),childWidget.height(),self.viewport().height(),self.verticalScrollBar(),ymargin),
        ):
            if extent<=0 or length<=0 or bar.maximum()==0:
                continue
            if length>=extent:
                bar.setValue(bar.value()+start)
                continue
            pad=min(max(0,margin),(extent-length)//2)
            if start<0:
                bar.setValue(bar.value()+start-pad)
            elif start+length>extent:
                bar.setValue(bar.value()+start+length+pad-extent)


def _wrap_scroll(page: QWidget, *, cooling=False) -> QScrollArea:
    scroller = _CoolingScroll() if cooling else QScrollArea()
    scroller.setWidgetResizable(True)
    scroller.setFrameShape(QFrame.Shape.NoFrame)
    scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroller.setWidget(page)
    return scroller


class _ActiveTabPage(QWidget):
    """Inactive editor pages must not inflate the height of the active page."""

    def __init__(self):
        super().__init__()
        self._active_for_layout = True

    def set_active_for_layout(self, active: bool) -> None:
        self._active_for_layout = active
        self.setSizePolicy(
            QSizePolicy.Policy.Preferred if active else QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Preferred if active else QSizePolicy.Policy.Ignored,
        )
        self.updateGeometry()

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return hint if self._active_for_layout else QSize(0, 0)

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        return hint if self._active_for_layout else QSize(0, 0)


class DashboardShell(QWidget):
    """Layout adapter around existing functionality; no serial side effects."""

    def __init__(
        self,
        controller,
        *,
        refresh_ports: QPushButton,
        all_fans: QWidget,
        selected_controls: QWidget,
        cooling_tools: QWidget,
        choose_row: QLayout,
        curve_box: QGroupBox,
        history_box: QGroupBox,
        sensors_box: QGroupBox,
        calibration_box: QGroupBox,
        rgb_box: QGroupBox,
        pc_box: QGroupBox,
        log_box: QGroupBox,
        hardware_rgb: QLayout,
        config_files: QLayout,
        preset_row: QLayout,
        diagnostic_row: QLayout,
        scenes: Iterable[str],
    ) -> None:
        super().__init__()
        self.controller = controller
        self.channel_names = ChannelNames(controller.settings)
        self.setObjectName("dashboardRoot")
        self.nav: dict[str, QPushButton] = {}
        self.page_index: dict[str, int] = {}
        self.fan_cards: dict[int, dict[str, QWidget]] = {}
        self.fan_preset_buttons: dict[str, QPushButton] = {}
        self.pc_buttons: dict[str, QPushButton] = {}
        self.is_connected = False
        self._connection_port = ""
        self._demo = False
        self._esp_replied = False
        self._dc_ready: bool | None = None
        self._argb_colors: dict[int, tuple[tuple[int, int, int], ...]] = {}
        self._argb_brightness: dict[int, int] = {}
        self._argb_readback: dict[int, tuple[str, float]] = {}
        self._argb_request: dict[int, tuple[str, float, float]] = {}
        self.current_pc_state = "unknown"
        self.current_pc_busy = False
        self.pc_state_updated_at = 0.0
        self._fan_statuses: dict[int, FanStatus] = {}
        self._cooling_sources: dict[int, tuple[FanHealth, float]] = {}
        self.hardware_channel_mask = 0xFF  # unknown firmware -> legacy 8-channel behavior
        self.hardware_argb_mask = 0xFF
        self.installed_channel_mask = load_installed_mask(controller.settings)
        try:
            self.argb_installed_mask=validate_installed_mask(controller.settings.value(ARGB_INSTALLED_KEY,self.installed_channel_mask))
        except (ValueError,TypeError):
            self.argb_installed_mask=self.installed_channel_mask
        self.available_channel_mask = self.hardware_channel_mask & self.installed_channel_mask
        self.available_argb_mask = self.hardware_argb_mask & self.argb_installed_mask
        self._channel_mask_known = False
        self._last_fan_update: dict[int, float] = {}
        self._expired_fan_channels: set[int] = set()
        self._fan_grid_columns = 0
        self._fan_grid_visible: tuple[int, ...] = ()
        self._attention_only = False
        self._fan_frames: dict[int, QFrame] = {}

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.sidebar_scroll = _wrap_scroll(self._sidebar(refresh_ports))
        self.sidebar_scroll.setFixedWidth(238)
        root.addWidget(self.sidebar_scroll)
        workspace = QWidget()
        right = QVBoxLayout(workspace)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        # v28: one contextual banner above the visible workspace, not a second toolbar.
        self.workspace_health = QFrame()
        self.workspace_health.setObjectName("systemBanner")
        self.workspace_health.setProperty("state", "warning")
        health = QHBoxLayout(self.workspace_health)
        health.setContentsMargins(12, 7, 12, 7)
        health.setSpacing(10)
        health_text = QVBoxLayout()
        health_text.setSpacing(2)
        self.workspace_health_title = _label("Контролер не підключено", "labelTitle", True)
        self.workspace_health_detail = _label("", "minor", True)
        health_text.addWidget(self.workspace_health_title)
        health_text.addWidget(self.workspace_health_detail)
        health.addLayout(health_text, 1)
        self.workspace_health_action = QPushButton("Перевірити")
        self.workspace_health_action.clicked.connect(self._open_health_diagnostics)
        health.addWidget(self.workspace_health_action)
        health_slot = QVBoxLayout()
        health_slot.setContentsMargins(15, 12, 15, 0)
        health_slot.addWidget(self.workspace_health)
        right.addLayout(health_slot)
        self._health_state = "idle"
        self._active_page = "fans"
        self.stack = QStackedWidget()
        right.addWidget(self.stack, 1)
        root.addWidget(workspace, 1)

        self.hardware_sensor = HardwareSensorPanel(self.controller)
        self._create_overview()
        self._create_fans(all_fans, selected_controls, cooling_tools, choose_row, curve_box, history_box)
        self._create_sensor_pages(sensors_box)
        self._create_argb(rgb_box, scenes)
        if features.PC_POWER:
            self._retain_hidden_pc_controls(pc_box)
        else:
            pc_box.hide()
        self._create_device_settings()
        self._create_service(
            calibration_box, hardware_rgb, config_files,
            preset_row, diagnostic_row, log_box,
        )
        # Legacy internal route names resolve to the same mounted pages.
        self.page_index['case']=self.page_index['argb']
        self.page_index["sensors"] = self.page_index["esp32"]
        self.profile_operation=ProfileOperation(self)
        self._rotor_last = time.monotonic()
        self._rotor_timer = QTimer(self)
        self._rotor_timer.setInterval(50)
        self._rotor_timer.timeout.connect(self._advance_fan_rotors)
        self.show_page("fans")
        self.set_connected(False)
        self.apply_dashboard_theme(
            str(self.controller.settings.value("dashboardThemeA8", "dark")), persist=False
        )
        self._shortcuts: list[QShortcut] = []
        for index, (key, _caption, _title, _hint) in enumerate(PAGES, 1):
            if key not in VISIBLE_PAGES:
                continue
            shortcut = QShortcut(QKeySequence(f"Ctrl+{index}"), self)
            shortcut.activated.connect(lambda selected=key: self.show_page(selected))
            self._shortcuts.append(shortcut)
        self._telemetry_timer = QTimer(self)
        self._telemetry_timer.timeout.connect(self.refresh_telemetry_freshness)
        self._telemetry_timer.start(1000)
        self._reflow_fan_cards()
        self._rotor_timer.start()

    def create_command_palette(self) -> QDialog:
        """Read-only quick navigation. Commands never write to hardware."""
        dialog = QDialog(self)
        dialog.setWindowTitle("Швидкий перехід · FanARGB")
        dialog.setMinimumWidth(470)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 20, 20, 17)
        layout.setSpacing(12)
        layout.addWidget(_label("Куди перейти?", "bannerTitle"))
        search = QLineEdit()
        search.setPlaceholderText("Введи розділ, номер вентилятора або MQTT…")
        search.setClearButtonEnabled(True)
        search.setAccessibleName("Пошук розділів FanARGB")
        layout.addWidget(search)
        results = QListWidget()
        results.setAlternatingRowColors(True)
        results.setMinimumHeight(260)
        results.setAccessibleName("Результати швидкого переходу")
        layout.addWidget(results)
        layout.addWidget(_label("Enter — перейти  ·  Esc — закрити  ·  Ctrl+1…9 — розділи", "minor"))
        choices = []
        for key, caption, _title, hint in PAGES:
            choices.append((caption, hint, lambda destination=key: self.show_page(destination)))
        for channel in range(1, 9):
            if not self.is_channel_installed(channel):
                continue
            choices.append((
                f"Вентилятор {channel}", "Відкрити криву й керування",
                lambda ch=channel: self.open_fan(ch),
            ))
        for key, caption in (
            ("wifi", "Wi-Fi ESP32"), ("mqtt", "MQTT і Home Assistant"),
            ("channels", "Канали FAN / ARGB"), ("groups", "Групи вентиляторів"),
            ("argb", "ARGB у ESP32"), ("fan", "TACH і пороги"),
            ("windows", "Windows"), ("firmware", "Прошивка"),
            ("gpio", "GPIO · піни та датчики ESP32"),
            ("console", "Консоль"), ("charts", "Графіки"),
        ):
            choices.append((
                caption, "Конфігурація контролера",
                lambda section=key: self._open_device_tab(section),
            ))

        visible_actions: list[object] = []

        def refill(query: str) -> None:
            results.clear()
            visible_actions.clear()
            tokens = query.casefold().split()
            for caption, hint, action in choices:
                haystack = f"{caption} {hint}".casefold()
                if not all(token in haystack for token in tokens):
                    continue
                results.addItem(f"{caption}     ·     {hint}")
                visible_actions.append(action)
            if results.count():
                results.setCurrentRow(0)

        def activate() -> None:
            index = results.currentRow()
            if 0 <= index < len(visible_actions):
                visible_actions[index]()
                dialog.accept()

        search.textChanged.connect(refill)
        search.returnPressed.connect(activate)
        results.itemActivated.connect(lambda _item: activate())
        dialog.search = search
        dialog.results = results
        dialog.activate_selection = activate
        refill("")
        return dialog

    def open_command_palette(self) -> None:
        palette = self.create_command_palette()
        palette.search.setFocus()
        palette.exec()

    def _open_device_tab(self, key: str) -> None:
        if key in ("fan", "channels", "groups", "assist", "apps"):
            self.show_page("fans")
            self.fan_control_tabs.setCurrentIndex(
                {"groups": 0, "fan": 2, "channels": 2, "assist": 0, "apps": 1}[key])
            if key == "groups":
                self.fan_group_board.begin()
            return
        if key == "argb":
            self.show_page("argb")
            self.argb_workspace_tabs.setCurrentIndex(2)
            return
        self.show_page("esp32")
        self.device_settings.select_tab(key)

    def _sidebar(self, refresh_ports: QPushButton) -> QWidget:
        panel = QFrame()
        panel.setObjectName("sidebar")
        panel.setMinimumWidth(0)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 16, 12, 12)
        layout.setSpacing(6)
        brand = QHBoxLayout()
        mark = QFrame()
        mark.setObjectName("brandMark")
        mark.setFixedSize(36, 36)
        ml = QVBoxLayout(mark)
        ml.setContentsMargins(0, 0, 0, 0)
        rotor = FanRotor()
        rotor.setFixedSize(28, 28)
        ml.addWidget(rotor, alignment=Qt.AlignmentFlag.AlignCenter)
        brand.addWidget(mark)
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(_label("FanARGB", "brand"))
        names.addWidget(_label("ESP32-S3 · 8 + 8", "minor"))
        brand.addLayout(names, 1)
        self.theme_button = QPushButton()
        self.theme_button.setFixedSize(32, 32)
        self.theme_button.setIconSize(QSize(18,18))
        self.theme_button.setAccessibleName("Змінити тему")
        self.theme_button.setToolTip("Світла / темна тема")
        self.theme_button.clicked.connect(self._toggle_dashboard_theme)
        brand.addWidget(self.theme_button)
        layout.addLayout(brand)
        layout.addSpacing(12)
        layout.addWidget(_label("ЩОДЕННЕ КЕРУВАННЯ", "eyebrow"))
        self.advanced_container = QWidget()
        advanced = QVBoxLayout(self.advanced_container)
        advanced.setContentsMargins(0, 0, 0, 0)
        advanced.setSpacing(4)
        for index, (key, caption, title, _hint) in enumerate(PAGES, 1):
            if key not in VISIBLE_PAGES:
                continue
            button = QPushButton(caption)
            button.setProperty("role", "nav")
            button.setFlat(True)
            button.setIconSize(QSize(18, 18))
            button.setIcon(_nav_icon(key, "#9baabc"))
            button.setCheckable(True)
            button.setMinimumHeight(36)
            button.setAccessibleName(title)
            button.setToolTip(f"{title} · Ctrl+{index}")
            button.clicked.connect(lambda checked=False, selected=key: self.show_page(selected))
            (advanced if key in ADVANCED_PAGES else layout).addWidget(button)
            self.nav[key] = button
        layout.addWidget(_label("СИСТЕМА", "eyebrow"))
        layout.addWidget(self.advanced_container)
        # Retained only as an internal compatibility property for show_page().
        self.advanced_toggle = QToolButton(panel)
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setChecked(True)
        self.advanced_toggle.hide()

        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(separator)
        layout.addWidget(_label("ПРОФІЛІ", "eyebrow"))
        self.global_fan_profiles = GlobalProfileSelector(self, "fan")
        self.global_rgb_profiles = GlobalProfileSelector(self, "rgb")
        layout.addWidget(self.global_fan_profiles)
        layout.addWidget(self.global_rgb_profiles)
        layout.addStretch(1)
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(line)
        row = QHBoxLayout()
        self.connection_text = _label("ESP32 · не підключено", "caution", True)
        self.sidebar_connection_hint = self.connection_text
        row.addWidget(self.connection_text, 1)
        self.refresh_ports_button=refresh_ports
        refresh_ports.setText("")
        refresh_ports.setAccessibleName("Оновити список портів")
        refresh_ports.setIconSize(QSize(18,18))
        refresh_ports.setFixedWidth(32)
        refresh_ports.setToolTip("Оновити список USB / COM портів")
        row.addWidget(refresh_ports)
        layout.addLayout(row)
        self.sidebar_channel_hint = _label("8 FAN / 8 ARGB", "minor")
        self.sidebar_channel_hint.setParent(panel)
        self.sidebar_channel_hint.hide()
        self.controller.port_box.setMinimumWidth(0)
        self.controller.port_box.setMaximumWidth(16777215)
        self.controller.port_box.setToolTip("Оберіть USB / COM або LAN / Wi-Fi")
        layout.addWidget(self.controller.port_box)
        self.controller.connect_button.setProperty("role", "primary")
        layout.addWidget(self.controller.connect_button)
        self.auto_connect = QCheckBox("Автопідключення")
        self.auto_connect.setChecked(self.controller._auto_connect_enabled)
        self.auto_connect.toggled.connect(self.controller.set_auto_connect)
        layout.addWidget(self.auto_connect)
        versions = QVBoxLayout()
        versions.setSpacing(2)
        self.app_version_label = _label("Програма: " + build_identity(APP_VERSION, APP_COMMIT), "minor", True)
        self.app_version_label.setAccessibleName("Версія програми")
        self.firmware_version_label = _label("ESP32: не підключено", "minor", True)
        self.firmware_version_label.setAccessibleName("Версія прошивки ESP32")
        for label in (self.app_version_label, self.firmware_version_label):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            versions.addWidget(label)
        layout.addLayout(versions)
        return panel

    def apply_dashboard_theme(self, theme: str, *, persist: bool = True) -> None:
        """Use one semantic palette across pages, dialogs and native controls."""
        dark = theme != "light"
        self.dashboard_theme = "dark" if dark else "light"
        colors = (
            ("#101318", "#181e26", "#1e2631", "#303b49", "#edf2f7", "#9baabc", "#82b6ff", "#253041", "#101318")
            if dark else
            ("#eef2f7", "#ffffff", "#f4f7fa", "#d6dee8", "#172536", "#586b80", "#235ec2", "#e2ecfa", "#ffffff")
        )
        bg, panel, control, line, fg, muted, accent, selected, on_accent = colors
        palette = QPalette()
        roles = QPalette.ColorRole
        for role, color in (
            (roles.Window, bg), (roles.Base, panel), (roles.AlternateBase, control),
            (roles.Button, control), (roles.Mid, line), (roles.Midlight, selected),
            (roles.WindowText, fg), (roles.Text, fg), (roles.ButtonText, fg),
            (roles.PlaceholderText, muted), (roles.Highlight, accent),
            (roles.HighlightedText, on_accent), (roles.ToolTipBase, panel),
            (roles.ToolTipText, fg), (roles.Link, accent),
        ):
            palette.setColor(role, QColor(color))
        for role in (roles.WindowText, roles.Text, roles.ButtonText):
            palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(muted))
        app = QApplication.instance()
        if app is not None:
            app.setPalette(palette)
        self.controller.setPalette(palette)
        self.controller.setStyleSheet(STYLE)
        self._refresh_navigation_icons()
        self.theme_button.setIcon(_nav_icon("moon" if dark else "sun",fg))
        self.refresh_ports_button.setIcon(_nav_icon("refresh",fg))
        self.case_layout.set_theme(dark)
        for chart in (self.controller.curve_plot, self.fan_group_board.plot,
                      self.controller.rpm_plot, self.controller.sensor_charts.plot,
                      *self.controller.history_plots.values()):
            chart.setBackground(panel)
            for axis_name in ("left", "bottom"):
                axis = chart.getAxis(axis_name)
                axis.setPen(QPen(QColor(muted)))
                axis.setTextPen(QPen(QColor(muted)))
        if persist:
            self.controller.settings.setValue("dashboardThemeA8", self.dashboard_theme)

    def _refresh_navigation_icons(self):
        dark=getattr(self,"dashboard_theme","dark")=="dark"
        for key,button in self.nav.items():
            color=("#7ab8ff" if dark else "#286abf") if button.isChecked() else ("#8e9db0" if dark else "#66778d")
            button.setIcon(_nav_icon(key,color))
        color = "#8e9db0" if dark else "#66778d"
        if hasattr(self, "service_workspace_tabs"):
            for kind, icon in (("FAN","fans"),("ARGB","argb")):
                channel_icon=_nav_icon(icon,color)
                self.device_settings.channel_icon_labels[kind,0].setPixmap(channel_icon.pixmap(18,18))
                pixmap=channel_icon.pixmap(16,16)
                for ch in range(1,9):
                    self.device_settings.channel_icon_labels[kind,ch].setPixmap(pixmap)
            for index, key in enumerate(self.device_settings._tab_keys):
                icon = {"windows": "windows", "firmware": "esp32", "wifi": "wifi",
                        "mqtt": "link", "gpio": "esp32",
                        "console": "logs", "charts": "chart"}[key]
                self.service_workspace_tabs.setTabIcon(index, _nav_icon(icon, color))
            for tabs, icons in (
                (self.fan_control_tabs, ("chart", "windows", "layers")),
                (self.argb_workspace_tabs, ("argb", "wifi", "layers")),
            ):
                for index, icon in enumerate(icons):
                    tabs.setTabIcon(index, _nav_icon(icon, color))
            panel=self.device_settings
            for diagram in (panel.wifi_diagram,panel.mqtt_diagram):
                for label,key in diagram.icons:
                    label.setPixmap(_nav_icon(key,color).pixmap(18,18))
            app_panel=self.application_profiles_panel
            buttons=[
                (self.case_layout.identify_button,"bolt"),(self.case_layout.calibration_button,"bolt"),
                (app_panel.add_button,"plus"),
                (app_panel.simulate_button,"bolt"),(app_panel.save_button,"save"),
                (panel.refresh_button,"refresh"),(panel.wifi_save,"save"),
                (panel.wifi_disable,"off"),(panel.mqtt_save,"save"),
                (panel.lan_settings_button,"link"),
                (panel.channel_read_buttons["FAN"],"refresh"),(panel.channel_read_buttons["ARGB"],"refresh"),
                (panel.channel_save_buttons["FAN"],"save"),(panel.channel_save_buttons["ARGB"],"save"),
                (panel.argb_names_save,"save"),(panel.fan_pwm_refresh,"refresh"),(panel.fan_pwm_save,"save"),
                (self.sdk_apply,"check"),(self.network_wifi_button,"wifi"),
                (self.network_refresh_button,"refresh"),(self.controller.openrgb_reference_button,"file"),
                (self.settings_panel.check_updates,"refresh"),(self.settings_panel.install_start_button,"check"),
                (self.settings_panel.remove_start_button,"off"),(self.settings_panel.check_start_button,"refresh"),
                (self.sensor_manager.force_scan_button,"refresh"),(self.sensor_manager.install_helper_button,"service"),
                (self.sensor_manager.remove_helper_button,"trash"),(self.console_clear_button,"trash"),
            ]
            buttons.append((panel.gpio_dialog.pc_pin_refresh,"refresh"))
            ota=self.maintenance_panel.ota_dialog
            buttons.extend(((ota.pair_button,"usb"),(ota.disable_button,"off"),(ota.probe_button,"refresh"),
                (ota.download_button,"file"),(ota.rollback,"back"),(ota.upload,"wifi"),(ota.choose_button,"file")))
            if self.game_sync_panel is not None:
                buttons.extend(((self.game_sync_panel.apply_button,"save"),
                    (self.game_sync_panel.export_button,"file"),(self.game_sync_panel.copy_button,"copy")))
            for button,icon in buttons:
                primary=button.property("role")=="primary"
                ink=("#101318" if dark else "#ffffff") if primary else color
                button.setIcon(_nav_icon(icon,ink))
                button.setIconSize(QSize(15,15))

    def _toggle_dashboard_theme(self) -> None:
        self.apply_dashboard_theme("light" if self.dashboard_theme == "dark" else "dark")

    def _toggle_advanced(self, visible: bool) -> None:
        self.advanced_container.setVisible(visible)
        self.controller.settings.setValue("showAdvancedNavigation", visible)

    def _add_page(self, key: str, widget: QWidget) -> None:
        self.page_index[key] = self.stack.addWidget(_wrap_scroll(widget,cooling=key=="fans"))

    @staticmethod
    def _content(title: str, subtitle: str) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        page.setMinimumWidth(0)
        outside = QVBoxLayout(page)
        outside.setContentsMargins(9, 0, 9, 0)
        outside.setSpacing(0)
        # Never stretch a fan card to 700px on ultrawide monitors.
        # All pages share this same centered readable canvas.
        body = QWidget(page)
        body.setObjectName("pageCanvas")
        body.setMinimumWidth(0)
        body.setMaximumWidth(1650)
        body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(6, 18, 6, 24)
        layout.setSpacing(14)
        layout.addWidget(_page_header(title, subtitle))
        center = QHBoxLayout()
        center.setContentsMargins(0, 0, 0, 0)
        center.setSpacing(0)
        center.addStretch(1)
        center.addWidget(body, 100)
        center.addStretch(1)
        outside.addLayout(center)
        outside.addStretch(1)
        return page, layout

    @staticmethod
    def _summary_card(title: str, initial: str, subtitle: str) -> tuple[QWidget, QLabel]:
        slot = QFrame()
        slot.setObjectName("metricSlot")
        lay = QVBoxLayout(slot)
        lay.setContentsMargins(9, 5, 9, 5)
        lay.setSpacing(3)
        lay.addWidget(_label(title.upper(), "sectionLabel"))
        value = _label(initial, "metricValue", True)
        lay.addWidget(value)
        lay.addWidget(_label(subtitle, "minor", True))
        slot.setMinimumWidth(0)
        slot.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return slot, value

    @staticmethod
    def _expandable_panel(layout: QVBoxLayout, title: str, content: QWidget,
                          *, expanded: bool = False) -> QToolButton:
        """Place a pre-existing feature panel in an inline disclosure section."""
        frame = QFrame()
        frame.setObjectName("quietCard")
        section = QVBoxLayout(frame)
        section.setContentsMargins(13, 10, 13, 10)
        section.setSpacing(8)
        toggle = QToolButton(frame)
        toggle.setText(title)
        toggle.setCheckable(True)
        toggle.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        toggle.setAccessibleName(title)
        toggle.setToolTip("Розгорнути або згорнути параметри без зміни стану ESP32")
        section.addWidget(toggle)
        section.addWidget(content)
        toggle.toggled.connect(content.setVisible)
        toggle.toggled.connect(
            lambda checked: toggle.setArrowType(
                Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow
            )
        )
        toggle.setChecked(expanded)
        content.setVisible(expanded)
        layout.addWidget(frame)
        return toggle

    def _create_overview(self) -> None:
        page, layout = self._content(
            "Головна",
            "Стан ESP32 і керування вентиляторами.",
        )
        # A8: independent measurement cards, safety banner and profile actions.
        layout.setContentsMargins(7,12,7,18)
        layout.setSpacing(8)
        header=layout.takeAt(0).widget()
        headline=QHBoxLayout()
        headline.addWidget(header,1)
        self.overview_profile_buttons={}
        for name in ("Silent","Balanced","Performance"):
            button=QPushButton(name)
            button.setProperty("role","profileShortcut")
            button.setToolTip("Застосувати до встановлених доступних FAN після підтвердження")
            button.clicked.connect(lambda _=False,profile=name:self._apply_overview_profile(profile))
            self.overview_profile_buttons[name]=button
            headline.addWidget(button)
        layout.addLayout(headline)

        banner=QFrame()
        banner.setObjectName("systemBanner")
        banner.setProperty("state","idle")
        self.system_banner=banner
        status_layout=QHBoxLayout(banner)
        status_layout.setContentsMargins(12,6,12,6)
        self.health_title=_label("Контролер не підключено","labelTitle",True)
        status_layout.addWidget(self.health_title,1)
        self.summary_esp=_label("USB · —","minor")
        status_layout.addWidget(self.summary_esp)
        self.health_description=_label("","minor",True)
        self.health_description.setParent(banner)
        self.health_description.hide()
        layout.addWidget(banner)

        self._summary_grid=QGridLayout()
        self._summary_grid.setSpacing(8)
        self._summary_grid_columns=4
        self._summary_cards=[]
        self.overview_metrics={}
        self._metric_sparks={}
        self._overview_temp_sample=float("-inf")
        for index,(key,title,hint) in enumerate((
            ("cpu","CPU · максимум","NWinfo · температура"),
            ("gpu","GPU · максимум","NWinfo · температура"),
            ("running","Обертання FAN","TACH · актуальні дані"),
            ("pwm","Середній PWM","Доступні канали"),
        )):
            card=QFrame()
            card.setObjectName("metricSlot")
            card.setMinimumWidth(0)
            card.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
            box=QVBoxLayout(card)
            box.setContentsMargins(10,5,10,5)
            box.setSpacing(2)
            box.addWidget(_label(title,"minor"))
            value=_label("—","metricHero")
            value.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
            read=QHBoxLayout()
            read.setSpacing(3)
            read.addWidget(value,1)
            if key in ("cpu","gpu"):
                spark=_TelemetrySpark()
                self._metric_sparks[key]=spark
                read.addWidget(spark)
            box.addLayout(read)
            box.addWidget(_label(hint,"minor",True))
            self._summary_cards.append(card)
            self.overview_metrics[key]=value
            self._summary_grid.addWidget(card,0,index)
            self._summary_grid.setColumnStretch(index,1)
        layout.addLayout(self._summary_grid)

        heading = QHBoxLayout()
        heading.setSpacing(12)
        heading.addWidget(_label("ВЕНТИЛЯТОРИ", "sectionLabel"))
        self.channel_availability = _label("01–08", "minor")
        heading.addWidget(self.channel_availability)
        heading.addStretch(1)
        details = QCheckBox("Джерела температур")
        details.setToolTip("Показувати джерело температури під RPM")
        self.show_sources = details
        details.setChecked(
            str(self.controller.settings.value("showFanSources", "false")).lower()
            in ("true", "1")
        )
        details.toggled.connect(self._toggle_sources)
        details.setParent(self)  # retained setting without a dashboard control
        details.hide()
        self.attention_filter = QPushButton("Проблемні")
        self.attention_filter.setCheckable(True)
        self.attention_filter.setProperty("role", "filter")
        self.attention_filter.setToolTip(
            "Залишити на екрані канали з аварією, застарілою температурою "
            "або ще не отриманим статусом. Фільтр не змінює керування."
        )
        self.attention_filter.setAccessibleName("Показати тільки проблемні вентилятори")
        self.attention_filter.toggled.connect(self._toggle_attention_filter)
        heading.addWidget(self.attention_filter)
        layout.addLayout(heading)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        self._fan_grid = grid
        for ch in range(1, 9):
            frame = QFrame()
            frame.setObjectName("fanCard")
            frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            frame.setToolTip(f"Вентилятор {ch} · відкрий налаштування для деталей")
            box = QVBoxLayout(frame)
            box.setContentsMargins(10, 7, 10, 7)
            box.setSpacing(4)
            heading_row = QHBoxLayout()
            title = ChannelTitle(number=f"FAN {ch:02d}")
            title.set_title(self.channel_names.title("FAN", ch))
            heading_row.addWidget(title, 1)
            state = _label("Очікування", "minor")
            heading_row.addWidget(state)
            box.addLayout(heading_row)
            readings = QHBoxLayout()
            readings.setSpacing(7)
            rotor = FanRotor()
            readings.addWidget(rotor)
            rpm = _label("— RPM", "metricValue", True)
            readings.addWidget(rpm, 1)
            box.addLayout(readings)
            metrics = _label("— %   ·   — °C", "minor", True)
            box.addWidget(metrics)
            duty = QProgressBar()
            duty.setObjectName("fanDuty")
            duty.setRange(0, 100)
            duty.setValue(0)
            duty.setTextVisible(False)
            duty.setProperty("state", "idle")
            duty.setToolTip("PWM: немає даних")
            duty.setAccessibleName(f"PWM вентилятора {ch}")
            duty.setAccessibleDescription("Поточний відсоток PWM, тільки для перегляду")
            box.addWidget(duty)
            source = _label("Джерело: не вибрано", "minor", True)
            source.setVisible(details.isChecked())
            source.setToolTip("Джерело температури цього вентилятора")
            box.addWidget(source)
            action = QPushButton("Налаштувати")
            action.setProperty("role", "ghost")
            action.setToolTip(f"Крива, TACH і PWM вентилятора {ch}")
            action.clicked.connect(lambda _=False, channel=ch: self.open_fan(channel))
            box.addWidget(action)

            self._fan_frames[ch] = frame
            self.fan_cards[ch] = {
                "rpm": rpm, "metrics": metrics, "source": source, "state": state,
                "bar": duty, "rotor": rotor, "settings_button": action, "title": title,
            }
        layout.addLayout(grid)
        self.attention_empty_card = QFrame()
        self.attention_empty_card.setObjectName("quietCard")
        empty_box = QVBoxLayout(self.attention_empty_card)
        empty_box.setContentsMargins(18, 17, 18, 17)
        empty_box.setSpacing(4)
        empty_box.addWidget(_label("Немає каналів для перегляду", "labelTitle"))
        self.attention_empty_text = _label(
            "Дані ще не отримано. Перевір підключення контролера.", "minor", True
        )
        empty_box.addWidget(self.attention_empty_text)
        self.attention_empty_card.setVisible(False)
        layout.addWidget(self.attention_empty_card)
        self._create_overview_extras(layout)
        layout.addStretch(1)
        self._add_page("overview", page)
        self._reflow_fan_cards()

    def _apply_overview_profile(self,profile):
        if not self.is_connected or self._demo or not self._channel_mask_known:
            return
        channels=[ch for ch in range(1,9) if self.is_channel_available(ch)]
        if channels:
            self.controller.profile_box.setCurrentText(profile)
            self.controller.apply_profile(channels=channels)

    def _create_overview_extras(self,layout):
        extras=QHBoxLayout()
        extras.setSpacing(12)
        rgb=QFrame()
        rgb.setObjectName("quietCard")
        box=QVBoxLayout(rgb)
        box.setContentsMargins(12,10,12,10)
        row=QHBoxLayout()
        row.addWidget(_label("Підсвітка ARGB","labelTitle"),1)
        edit=QPushButton("Редактор")
        edit.clicked.connect(lambda:self.show_page("argb"))
        row.addWidget(edit)
        box.addLayout(row)
        self.overview_rgb_grid=QGridLayout()
        self.overview_rgb_grid.setSpacing(6)
        self.overview_rgb_tiles={}
        self.overview_rgb_buttons={}
        self.overview_rgb_counts={}
        for ch in range(1,9):
            tile=QFrame()
            tile.setObjectName("overviewZone")
            cell=QVBoxLayout(tile)
            cell.setContentsMargins(6,5,6,5)
            cell.setSpacing(3)
            pick=QPushButton(f"ARGB {ch:02d}")
            pick.setProperty("role","ghost")
            pick.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
            pick.clicked.connect(lambda _=False,c=ch:self._open_overview_zone(c))
            cell.addWidget(pick)
            strip=_PixelStrip()
            cell.addWidget(strip)
            count=_label("— LED","minor")
            count.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cell.addWidget(count)
            self.overview_rgb_tiles[ch]=(tile,strip)
            self.overview_rgb_buttons[ch]=pick
            self.overview_rgb_counts[ch]=count
            self.overview_rgb_grid.addWidget(tile,(ch-1)//4,(ch-1)%4)
        for col in range(4):
            self.overview_rgb_grid.setColumnStretch(col,1)
        box.addLayout(self.overview_rgb_grid)
        box.addWidget(_label("Кольори останніх локальних команд · не зчитування фізичних LED","minor",True))
        extras.addWidget(rgb,2)
        integrations=QFrame()
        integrations.setObjectName("quietCard")
        side=QVBoxLayout(integrations)
        side.setContentsMargins(12,10,12,10)
        side.setSpacing(6)
        side.addWidget(_label("Інтеграції та система","labelTitle"))
        for key,title,hint in (
            ("temp","Датчики","NWinfo"),
            ("rgb","OpenRGB","Мережевий міст"),
            ("mqtt","MQTT","Home Assistant"),
            ("pc","Живлення ПК","PWR_SW"),
        ):
            if key == "pc" and not features.PC_POWER:
                continue
            side.addWidget(_label(title,"sectionLabel"))
            value=_label("—","minor",True)
            value.setToolTip(hint)
            side.addWidget(value)
            setattr(self,f"summary_{key}",value)
        side.addStretch(1)
        extras.addWidget(integrations,1)
        layout.addLayout(extras)

    def _open_overview_zone(self,ch):
        if self.is_argb_available(ch):
            self._select_lighting_channel(ch)
            self.argb_workspace_tabs.setCurrentIndex(0)
            self.show_page("argb")

    def _refresh_overview_metrics(self):
        now=time.monotonic()
        stamp=self.controller.last_temperature_sample_at
        fresh=0<=now-stamp<=7.0
        for kind in ("cpu","gpu"):
            samples=[s.celsius for s in self.controller.temperatures
                     if (s.sensor_id.casefold().startswith("nwinfo/"+kind+"/")
                         or s.sensor_id.casefold()==kind)
                     and math.isfinite(s.celsius) and 0<=s.celsius<=125]
            value=max(samples) if fresh and samples else None
            self.overview_metrics[kind].setText("—" if value is None else f"{value:.1f} °C")
            spark=self._metric_sparks[kind]
            if value is None:
                spark.clear()
            elif stamp!=self._overview_temp_sample:
                spark.append(value)
        self._overview_temp_sample=stamp
        active=[s for ch,s in self._fan_statuses.items()
                if self.is_connected and self.is_channel_available(ch)
                and not self._fan_telemetry_stale(ch,now)]
        tach=[s for s in active if s.rpm_feedback]
        self.overview_metrics["running"].setText(
            f"{sum(s.rpm>0 for s in tach)}/{self.available_channel_mask.bit_count()}" if tach else "—")
        self.overview_metrics["running"].setToolTip(f"TACH підтверджено для {len(tach)} каналів")
        self.overview_metrics["pwm"].setText(f"{sum(s.pwm for s in active)/len(active):.0f} %" if active else "—")
        self.overview_metrics["pwm"].setToolTip(f"Актуальні статуси PWM: {len(active)} каналів")

    def _refresh_zone_previews(self):
        if not hasattr(self,"overview_rgb_tiles"):
            return
        counts=self.controller.led_counts
        for ch,(tile,strip) in self.overview_rgb_tiles.items():
            colors=self._argb_colors.get(ch,())
            bright=self._argb_brightness.get(ch,255)
            shown=tuple(tuple(round(v*bright/255) for v in rgb) for rgb in colors)
            strip.set_colors(shown)
            caption=f"{counts[ch-1]} LED" if counts is not None and len(counts)==8 else "— LED"
            self.overview_rgb_counts[ch].setText(caption)
            if hasattr(self,"argb_zone_tiles") and ch in self.argb_zone_tiles:
                ring = self.argb_zone_tiles[ch][1]
                ring.set_colors(shown)
                ring.set_led_count(counts[ch-1] if counts is not None and len(counts)==8 else None)
                self.argb_zone_counts[ch].setText(caption)
                name=self.channel_names.names["ARGB",ch]
                self.argb_tile_names[ch].setText(name or f"ARGB {ch:02d}")
                readback=self._argb_readback.get(ch)
                state=readback[0] if readback and time.monotonic()-readback[1]<=ARGB_EVIDENCE_TTL else "—"
                self.argb_tile_states[ch].setText(state)

    def _reflow_overview_zones(self):
        visible=[ch for ch in range(1,9) if self.is_argb_installed(ch)]
        for grid,tiles in ((self.overview_rgb_grid,self.overview_rgb_tiles),
                           (self.argb_zone_grid,self.argb_zone_tiles)):
            for tile,_ in tiles.values():
                grid.removeWidget(tile)
                tile.hide()
            columns=self._argb_columns if grid is self.argb_zone_grid else 4
            for col in range(8):grid.setColumnStretch(col,1 if col<columns else 0)
            for i,ch in enumerate(visible):
                tile=tiles[ch][0]
                columns=self._argb_columns if grid is self.argb_zone_grid else 4
                grid.addWidget(tile,i//columns,i%columns)
                tile.show()
                if grid is self.overview_rgb_grid:
                    self.overview_rgb_buttons[ch].setEnabled(self.is_argb_available(ch))

    def _edit_channel_names(self) -> None:
        if self.channel_names.edit(self):
            self.refresh_channel_names()

    def refresh_channel_names(self) -> None:
        for channel, card in self.fan_cards.items():
            card["title"].set_title(self.channel_names.title("FAN", channel))
            self._refresh_fan_channel_telemetry(channel)
        self._refresh_fan_name(self.controller.fan_box.currentData())
        self._refresh_argb_names()
        self._refresh_argb_targets()
        self.device_settings.sync_installed_channels(self.installed_channel_mask, self.hardware_channel_mask, self.channel_names, self.argb_installed_mask, argb_hardware=self.hardware_argb_mask)
        self.case_layout.set_channel_names(self.channel_names)

    def _toggle_sources(self, checked: bool) -> None:
        for labels in self.fan_cards.values():
            labels["source"].setVisible(checked)
        self.controller.settings.setValue("showFanSources", checked)

    def _toggle_attention_filter(self, checked: bool) -> None:
        """Local display filter; never sends commands to a fan."""
        self._attention_only = bool(checked)
        self._reflow_fan_cards()

    def _fan_telemetry_stale(self, channel: int, now: float | None = None) -> bool:
        stamp = self._last_fan_update.get(channel)
        if stamp is None:
            return True
        return (time.monotonic() if now is None else now) - stamp > FAN_TELEMETRY_TTL

    def refresh_telemetry_freshness(self) -> None:
        """Expire individual card values even while PONG/USB stays connected."""
        self.controller.refresh_pc_temperature_evidence()
        self._refresh_overview_metrics()
        self._refresh_zone_previews()
        if not self.is_connected:
            return
        now = time.monotonic()
        if features.PC_POWER and self.current_pc_state in ("on", "off") and now-self.pc_state_updated_at > 10:
            self.update_pc_state("unknown")
        self.refresh_cooling_source()
        self._refresh_argb_owner()
        self.temperature_argb.refresh_gradient()
        expired = {
            ch for ch in self._fan_statuses
            if self._fan_telemetry_stale(ch, now)
        }
        new_expired = expired - self._expired_fan_channels
        if not new_expired:
            return
        self._expired_fan_channels.update(new_expired)
        for ch in new_expired:
            self._refresh_fan_channel_telemetry(ch)
            labels = self.fan_cards.get(ch)
            if not labels or not self.is_channel_available(ch):
                continue
            age = max(0, int(now - self._last_fan_update[ch]))
            labels["rpm"].setText("— RPM")
            labels["rotor"].set_rpm(0)
            labels["metrics"].setText("PWM — %  ·  — °C")
            labels["state"].setText("Застарів")
            labels["state"].setProperty("role", "caution")
            labels["state"].style().unpolish(labels["state"])
            labels["state"].style().polish(labels["state"])
            bar = labels["bar"]
            bar.setValue(0)
            bar.setToolTip("Немає актуальної телеметрії PWM")
            bar.setProperty("state", "warning")
            bar.style().unpolish(bar)
            bar.style().polish(bar)
            frame = self._fan_frames[ch]
            frame.setProperty("state", "warning")
            frame.setToolTip(f"FAN {ch:02d}: немає телеметрії {age} с")
            frame.style().unpolish(frame)
            frame.style().polish(frame)
        self._update_cooling_health()
        self._refresh_attention_count()
        self._reflow_fan_cards()
        self._refresh_fan_detail()

    def _refresh_attention_count(self) -> None:
        count = sum(
            bool(status.fault) or not bool(status.fresh)
            or self._fan_telemetry_stale(channel)
            for channel, status in self._fan_statuses.items()
            if self.is_channel_available(channel)
        )
        self.attention_filter.setText(
            f"Проблемні · {count}" if count else "Проблемні · 0"
        )
        self.attention_filter.setToolTip(
            f"Зафіксовано {count} проблемних каналів. "
            "Непрочитані канали також відображаються у фільтрі."
        )

    def _reflow_fan_cards(self) -> None:
        if not hasattr(self, "_fan_grid"):
            return
        available = max(0, self.width() - 252)
        columns = 4 if available >= 805 else 3 if available >= 630 else 2
        visible = tuple(
            ch for ch in self._fan_frames
            if self.is_channel_installed(ch) and (not self._attention_only or (
                self.is_channel_available(ch) and (
                    not self.is_connected
                    or ch not in self._fan_statuses
                    or bool(self._fan_statuses[ch].fault)
                    or not bool(self._fan_statuses[ch].fresh)
                    or self._fan_telemetry_stale(ch)
                )
            ))
        )
        if columns != self._fan_grid_columns or visible != self._fan_grid_visible:
            self._fan_grid_columns = columns
            self._fan_grid_visible = visible
            for frame in self._fan_frames.values():
                self._fan_grid.removeWidget(frame)
                frame.hide()
            for index, ch in enumerate(visible):
                frame = self._fan_frames[ch]
                self._fan_grid.addWidget(frame, index // columns, index % columns)
                frame.show()
            for col in range(4):
                self._fan_grid.setColumnStretch(col, 1 if col < columns else 0)
        self.attention_empty_card.setVisible(not visible)
        if not self.installed_channel_mask:
            self.attention_empty_text.setText("Усі вентилятори приховано. Поверни потрібні у Налаштування ESP32 → Канали.")
        elif self._attention_only and not visible:
            self.attention_empty_text.setText(
                f"Усі {self.available_channel_mask.bit_count()} доступних вентиляторів передають актуальний стан без аварій. "
                "Повернись до «Усі канали», щоб побачити їхні параметри."
            )

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._reflow_fan_cards()
        self._reflow_cooling_tiles()
        self._arrange_cooling_editor()
        self._arrange_argb_workspace()

    def _update_cooling_health(self) -> None:
        if not self.installed_channel_mask:
            title = "Немає встановлених вентиляторів"
            detail = "Поверни потрібні канали у Налаштування ESP32 → Канали. Захисти ESP32 працюють незалежно від відображення."
            state = "idle"
        elif not self.is_connected:
            title = "Контролер не підключено"
            detail = "Підключи ESP32 через USB. Без температур ПК контролер використовує захисний режим."
            state = "idle"
        elif not self._esp_replied:
            title = "Очікуємо ESP32"
            detail = "USB-порт відкрито, але відповіді ESP32 ще немає."
            state = "idle"
        elif not self._fan_statuses:
            title = "Читаємо стан охолодження…"
            detail = "З'єднання встановлено. Очікуємо перші дані від вентилятора."
            state = "idle"
        else:
            active = {
                ch: status for ch, status in self._fan_statuses.items()
                if self.is_channel_available(ch)
            }
            faults = sum(bool(s.fault) for s in active.values())
            hot = sum(s.failsafe == "overheat" for s in active.values())
            stale = sum(not bool(s.fresh) for s in active.values())
            expired = sum(self._fan_telemetry_stale(ch) for ch in active)
            count = len(active)
            expected = self.available_channel_mask.bit_count()
            if faults:
                title = f"Потрібна увага · {faults} каналів"
                detail = "Виявлено аварійні стани. Відкрий Інструменти → Діагностика для перевірки."
                state = "critical"
            elif hot:
                title = f"Перегрів · {hot} каналів"
                detail = "ESP32 примусово застосовує 100% PWM через критичну температуру."
                state = "critical"
            elif expired:
                title = f"Телеметрія застаріла · {expired} каналів"
                detail = "ESP32 підключена, але немає свіжих статусів вентиляторів. Значення RPM/PWM приховано."
                state = "warning"
            elif stale:
                title = f"Захисне охолодження · {stale} каналів"
                detail = "Немає свіжої температури. ESP32 застосовує резервне або аварійне охолодження; фактичний PWM показано на картках."
                state = "warning"
            elif count < expected:
                title = f"Перевіряємо канали · {count}/{expected}"
                detail = "Стан решти вентиляторів ще не отримано. Оцінка охолодження неповна."
                state = "idle"
            else:
                title = f"Свіжа телеметрія · {count}/{expected}"
                detail = "ESP32 передає актуальні статуси без повідомлень про аварії."
                state = "normal"
        if self.is_connected and self._dc_ready is False:
            detail += " Силовий DC PWM заблоковано апаратним захистом; це не вимір швидкості."
        if self._demo:
            title = "DEMO · тестові дані"
            detail = "Локальна демонстрація; ці дані не підтверджують стан контролера."
        self._refresh_overview_metrics()
        self.health_title.setText(title)
        self.health_description.setText(detail)
        self.system_banner.setToolTip(detail)
        self.health_title.setToolTip(detail)
        # The overview is not in navigation. Preserve critical evidence in the visible shell.
        self.connection_text.setToolTip(detail)
        self._health_state = state
        self.workspace_health_title.setText(title)
        self.workspace_health_detail.setText(detail)
        banner_state = "critical" if not self.is_connected else state if state != "idle" else "warning"
        if self.workspace_health.property("state") != banner_state:
            self.workspace_health.setProperty("state", banner_state)
            self.workspace_health.style().unpolish(self.workspace_health)
            self.workspace_health.style().polish(self.workspace_health)
        self._refresh_workspace_health()
        self.controller.statusBar().showMessage(title + " · " + detail)
        if self.system_banner.property("state") != state:
            self.system_banner.setProperty("state", state)
            self.system_banner.style().unpolish(self.system_banner)
            self.system_banner.style().polish(self.system_banner)

    def _refresh_workspace_health(self):
        # Healthy operation does not occupy space. Always retain safety
        # evidence for missing temperature/telemetry, overheat and disconnect.
        normal = self._health_state == "normal" and self._dc_ready is not False and not self._demo
        self.workspace_health.setVisible(self._active_page != "overview" and not normal)
        self.workspace_health_action.setVisible(not self._demo
                                                and (not self.is_connected or self._health_state in ("warning", "critical")
                                                     or self._dc_ready is False))

    def _open_health_diagnostics(self):
        # The safety banner still provides diagnostics without cluttering
        # the console workspace.
        self.diagnostics_dialog.open()

    def _open_cooling_benchmark(self):
        if self.benchmark_dialog is None:
            self.benchmark_dialog = BenchmarkCoolingDialog(
                lambda: self.diagnostics.readback.model.snapshot, self)
        self.benchmark_dialog.open()

    def _reflow_cooling_tiles(self):
        if not hasattr(self, "_fan_tile_layout") or not hasattr(self, "fan_channel_buttons"):
            return
        board=getattr(self,"fan_group_board",None)
        visible=(board.display_tiles() if board is not None else
                 tuple(("fan",ch) for ch in self.fan_channel_buttons if self.is_channel_installed(ch)))
        widgets={("fan",ch):button for ch,button in self.fan_channel_buttons.items()}
        if board is not None:
            widgets.update({("group",i):tile for i,tile in board.group_tiles.items()})
        width=max(0,min(1650,self.width()-238)-42)
        columns=min(max(1,len(visible)),8 if width>=1280 else 4 if width>=620 else 2)
        state=(visible,columns)
        if state==getattr(self,"_cooling_tile_state",None):
            return
        self._cooling_tile_state=state
        grid=self._fan_tile_layout
        for key,button in widgets.items():
            grid.removeWidget(button)
            button.hide()
        for index,key in enumerate(visible):
            button=widgets[key]
            grid.addWidget(button,index//columns,index%columns)
            button.show()
        for col in range(8):
            grid.setColumnStretch(col,1 if col<columns else 0)

    def _create_fans(self, all_fans, selected_controls, cooling_tools, choose_row, curve_box, history_box) -> None:
        page, layout = self._content(
            "Охолодження",
            "",
        )
        page_layout = layout
        self.fan_control_tabs = QTabWidget()
        self.fan_control_tabs.setObjectName("fanWorkspaceTabs")
        self.fan_control_tabs.setDocumentMode(True)
        control_page = _ActiveTabPage()
        layout = QVBoxLayout(control_page)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(10)
        self.fan_control_tabs.addTab(control_page, "Керування")
        page_layout.addWidget(self.fan_control_tabs)
        toolbar = QFrame()
        toolbar.setObjectName("quietCard")
        board_layout = QVBoxLayout(toolbar)
        board_layout.setContentsMargins(8, 8, 8, 8)
        board_layout.setSpacing(6)
        self._fan_board_layout=board_layout
        bar = QGridLayout()
        board_layout.addLayout(bar)
        self._fan_tile_layout=bar
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(5)
        original_controls=QHBoxLayout()
        _move_controls(choose_row, original_controls)
        board_layout.addLayout(original_controls)
        # Keep the original combo as the single protocol/state model. Replace
        # its visible editor with eight one-click, mutually exclusive buttons.
        original_controls.removeWidget(self.controller.fan_box)
        self.controller.fan_box.setParent(toolbar)
        self.controller.fan_box.hide()

        self.fan_channel_group = QButtonGroup(self)
        self.fan_channel_group.setExclusive(True)
        self.fan_channel_buttons: dict[int, QPushButton] = {}
        for ch in range(1, 9):
            button = FanChannelTile(ch)
            self.fan_channel_group.addButton(button, ch)
            button.clicked.connect(
                lambda _checked=False, channel=ch:self._fan_tile_clicked(channel)
            )
            self.fan_channel_buttons[ch] = button
            self._refresh_fan_channel_telemetry(ch)
            bar.addWidget(button,(ch-1)//4,(ch-1)%4)
        for col in range(4):bar.setColumnStretch(col,1)
        self.controller.fan_box.currentIndexChanged.connect(
            lambda _index: self._refresh_fan_channel_buttons()
        )
        self._refresh_fan_channel_buttons()
        self.controller.type_box.setMaximumWidth(220)
        layout.addWidget(toolbar)
        self._fan_groups_slot = QVBoxLayout()
        layout.addLayout(self._fan_groups_slot)
        self.benchmark_dialog: BenchmarkCoolingDialog | None = None
        self.benchmark_button = QPushButton("Бенчмарк охолодження…")
        self.benchmark_button.clicked.connect(self._open_cooling_benchmark)
        self._fan_groups_slot.addWidget(self.benchmark_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.fan_curve_editor = QWidget()
        curve_layout = QVBoxLayout(self.fan_curve_editor)
        curve_layout.setContentsMargins(0, 0, 0, 0)
        curve_layout.setSpacing(6)

        # Retain all original Qt widgets and signals. Only move their layouts
        # from below the enormous chart into a readable adjacent editor.
        original_layout = curve_box.layout()
        curve_actions = original_layout.takeAt(1).layout()
        regulation_actions = original_layout.takeAt(1).layout()
        if curve_actions is None or regulation_actions is None:
            raise RuntimeError("Fan editor controls were not found")
        curve_box.setTitle("Температурна крива")
        self.controller.curve_plot.setMinimumWidth(190)
        self.controller.curve_plot.setFixedHeight(250)
        curve_box.setMinimumWidth(0)
        self.fan_chart_box=curve_box
        self.controller.curve_line.setPen("#83b6ff",width=2)
        self.controller.curve_line.setFillLevel(0)
        self.controller.curve_line.setBrush(100,150,220,32)
        self.controller.curve_plot.showGrid(x=True,y=True,alpha=.18)
        self.controller.save_button.setProperty("role","primary")
        footer=QHBoxLayout()
        original_layout.addWidget(_label("5 точок · перетягни на графіку","minor",True))
        footer.addStretch(1)
        self.controller.reread_curve_button.setText("Зчитати NVS")
        self.controller.save_button.setText("Зберегти криву")
        footer.addWidget(self.controller.reread_curve_button)
        footer.addWidget(self.controller.save_button)
        original_layout.addLayout(footer)
        curve_box.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )

        self.fan_live_card = QFrame()
        self.fan_live_card.setObjectName("inspectorSection")
        live = QVBoxLayout(self.fan_live_card)
        live.setContentsMargins(0, 0, 0, 9)
        live.setSpacing(6)
        self.fan_live_title = ChannelTitle()
        live.addWidget(self.fan_live_title)
        readings = QHBoxLayout()
        readings.setSpacing(6)
        self.fan_live_rotor = FanRotor()
        self.fan_live_rotor.setFixedSize(34, 34)
        readings.addWidget(self.fan_live_rotor)
        self.fan_live_rpm = _label("— RPM", "tileRpm")
        self.fan_live_pwm = _label("— %", "tileRpm")
        self.fan_live_temp = _label("— °C", "tileRpm")
        for caption, value, stretch in (("Оберти", self.fan_live_rpm, 5),
                                        ("PWM", self.fan_live_pwm, 3),
                                        ("Температура", self.fan_live_temp, 4)):
            column = QVBoxLayout()
            column.setSpacing(2)
            column.addWidget(_label(caption, "minor", True))
            value.setMinimumWidth(0)
            value.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
            column.addWidget(value)
            readings.addLayout(column, stretch)
        live.addLayout(readings)
        self.fan_live_bar = QProgressBar()
        self.fan_live_bar.setObjectName("fanDuty")
        self.fan_live_bar.setRange(0,100)
        self.fan_live_bar.setValue(0)
        self.fan_live_bar.setTextVisible(False)
        live.addWidget(self.fan_live_bar)
        # Compatibility summary retained for accessibility and status consumers.
        self.fan_live_metrics = _label("PWM — %   ·   — °C", "minor")
        self.fan_live_metrics.setParent(self.fan_live_card)
        self.fan_live_metrics.hide()
        self.fan_live_state = _label("Очікуємо дані контролера", "minor", True)
        live.addWidget(self.fan_live_state)
        self.fan_live_card.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )

        editor = QFrame()
        editor.setObjectName("inspectorSection")
        editor_layout = QVBoxLayout(editor)
        editor_layout.setContentsMargins(0, 0, 0, 9)
        editor_layout.setSpacing(6)
        editor_layout.addWidget(selected_controls)
        self.fan_curve_source = _label("Джерело: —", "minor", True)
        self.fan_curve_source.setTextFormat(Qt.TextFormat.PlainText)
        self.fan_curve_pc_evidence = _label("ПК (локально): немає вимірів", "minor", True)
        self.fan_curve_pc_evidence.setTextFormat(Qt.TextFormat.PlainText)
        self.fan_curve_esp_source = _label("Джерело ESP32: невідоме", "minor", True)
        self.fan_curve_status = _label("Локальна крива", "minor", True)
        editor_layout.addWidget(self.fan_curve_esp_source)
        editor_layout.addWidget(self.fan_curve_source)
        editor_layout.addWidget(self.fan_curve_pc_evidence)
        self.temperature_source_dialog = FanTemperatureSourceDialog(self.hardware_sensor, self)
        self.temperature_source_button = QPushButton("Джерело температури…")
        self.temperature_source_button.clicked.connect(self._open_temperature_source)
        self.hardware_sensor.support_changed.connect(self._update_temperature_source)
        editor_layout.addWidget(self.temperature_source_button)
        self.temperature_source_button.setVisible(features.LOCAL_ESP_SENSORS)
        editor_layout.addWidget(self.fan_curve_status)
        editor_layout.addWidget(self.controller.pid_checkbox)
        preset_panel=QWidget()
        presets_layout=QVBoxLayout(preset_panel)
        presets_layout.setContentsMargins(0,0,0,0)
        presets_layout.addWidget(_label("Профіль вибраного FAN", "sectionLabel"))

        preset_row = QGridLayout()
        for index, name in enumerate((*PRESETS, "Default", "Custom")):
            button = QPushButton(name)
            button.setToolTip("Застосувати до вибраного FAN. Потрібне підтвердження запису в NVS.")
            button.clicked.connect(
                lambda _checked=False, preset=name: self.controller.apply_fan_quick_preset(
                    self.controller.current_fan, preset
                )
            )
            preset_row.addWidget(button, index // 2, index % 2)
            self.fan_preset_buttons[name] = button
        presets_layout.addLayout(preset_row)

        editor.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)

        tuning = QFrame()
        tuning.setObjectName("inspectorSection")
        tuning_layout = QVBoxLayout(tuning)
        tuning_layout.setContentsMargins(0, 0, 0, 8)
        tuning_layout.setSpacing(8)
        tuning_layout.addWidget(_label("ДОДАТКОВЕ КЕРУВАННЯ", "sectionLabel"))
        tuning_layout.addWidget(_label(
            "Змінюй ці параметри лише якщо знаєш тип підключення "
            "вентилятора та маєш датчик RPM.",
            "minor", True,
        ))
        regulation_actions.removeWidget(self.controller.pid_checkbox)
        _move_controls(regulation_actions, tuning_layout)
        # The desktop exposes only the primary temperature curve. Retain the
        # underlying widgets and protocol handlers for old firmware/readback.
        # Never disable an existing safety configuration as a side effect of
        # opening this page or connecting a controller.
        for legacy in (self.controller.secondary_checkbox,
                       self.controller.dual_checkbox,
                       self.controller.secondary_source_box):
            tuning_layout.removeWidget(legacy)
            legacy.setParent(self)
            legacy.hide()
        self.single_curve_button = QPushButton("Перейти на одну криву")
        self.single_curve_button.setToolTip("Лише для FAN зі старим активним режимом DUAL.")
        self.single_curve_button.clicked.connect(self._disable_legacy_dual)
        self.single_curve_button.hide()
        editor_layout.addWidget(self.single_curve_button)
        tuning_layout.addWidget(preset_panel)
        type_apply = next(
            (button for button in toolbar.findChildren(QPushButton)
             if button.text() == "Встановити тип"), None
        )
        pid_actions = original_layout.takeAt(1)
        if pid_actions is not None and pid_actions.layout() is not None:
            _move_controls(pid_actions.layout(), tuning_layout)

        tuning.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)

        self.fan_control_panel = QFrame()
        self.fan_control_panel.setObjectName("quietCard")
        side = QVBoxLayout(self.fan_control_panel)
        side.setContentsMargins(12, 12, 12, 12)
        side.setSpacing(9)
        side.addWidget(self.fan_live_card)
        side.addWidget(editor)
        self.advanced_fan_toggle = QToolButton()
        self.advanced_fan_toggle.setText("Розширене керування  ▸")
        self.advanced_fan_toggle.setCheckable(True)
        self.advanced_fan_toggle.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextOnly
        )
        self.advanced_fan_toggle.setToolTip(
            "PID, профілі та RPM"
        )
        side.addWidget(self.advanced_fan_toggle)
        side.addWidget(tuning)
        self._fan_hardware_slot = QVBoxLayout()
        self._fan_hardware_slot.setContentsMargins(0, 0, 0, 0)
        self._fan_hardware_slot.setSpacing(0)
        hardware_page = _ActiveTabPage()
        hardware_page.setLayout(self._fan_hardware_slot)
        self._fan_hardware_slot.setContentsMargins(0, 10, 0, 0)
        self._fan_hardware_slot.setSpacing(10)
        # The per-channel table is the primary hardware editor.
        self._fan_hardware_slot.addWidget(self.controller.type_box)
        self.controller.type_box.hide()
        if type_apply is not None:
            self._fan_hardware_slot.addWidget(type_apply)
            type_apply.hide()
        self.fan_control_tabs.addTab(hardware_page, "Канали FAN")
        tuning.setVisible(False)
        self.advanced_fan_toggle.toggled.connect(tuning.setVisible)
        self.advanced_fan_toggle.toggled.connect(
            lambda active: self.advanced_fan_toggle.setText(
                "Розширене керування  ▾" if active
                else "Розширене керування  ▸"
            )
        )
        side.addStretch(1)
        self.fan_control_panel.setMinimumWidth(270)
        self.fan_control_panel.setMaximumWidth(360)
        self.fan_control_panel.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
        )

        # Compact windows use one column. Do not let a previously wide
        # chart/inspector split impose a minimum width on the scroll page.
        self._fan_split=QBoxLayout(QBoxLayout.Direction.TopToBottom)
        split=self._fan_split
        split.setContentsMargins(0,0,0,0)
        split.setSpacing(13)
        self._fan_editor_stacked=True
        self._fan_chart_column=QWidget()
        self._fan_chart_column.setMinimumWidth(0)
        self._fan_chart_column.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Maximum)
        chart=QVBoxLayout(self._fan_chart_column)
        chart.setContentsMargins(0,0,0,0)
        chart.setSpacing(6)
        chart.addWidget(curve_box)
        self.curve_footer = QHBoxLayout()
        self.curve_footer.setSpacing(10)
        self.fan_curve_operating = _label("Робоча точка: —", "minor", True)
        self.fan_curve_operating.setMinimumWidth(0)
        self.curve_footer.addWidget(self.fan_curve_operating,1)
        chart.addLayout(self.curve_footer)
        split.addWidget(self._fan_chart_column)
        split.addWidget(self.fan_control_panel)
        self.fan_control_panel.setMaximumWidth(16777215)
        # Channel-specific actions and the Windows temperature selector are
        # always accessible, even when the taller FAN / TACH tab is selected.
        self.fan_selected_controls = selected_controls
        curve_layout.addLayout(split)
        layout.addWidget(self.fan_curve_editor)
        self._fan_editor_layout=layout

        self._calibration_slot = QVBoxLayout()
        layout.addLayout(self._calibration_slot)
        layout.addStretch(1)
        # Keep dormant protocol consumers, not an extra visible workspace.
        self._assist_page = _ActiveTabPage()
        self._assist_page.setParent(self)
        self._assist_page.hide()
        self._assist_slot = QVBoxLayout(self._assist_page)
        apps_page = _ActiveTabPage()
        apps_layout = QVBoxLayout(apps_page)
        apps_layout.setContentsMargins(0, 10, 0, 0)
        self.application_profiles_panel = ApplicationProfilesDialog(
            self.controller.settings, self.controller._application_rules_changed, embedded=True
        )
        apps_layout.addWidget(self.application_profiles_panel)
        apps_layout.addStretch(1)
        self.fan_control_tabs.insertTab(1, apps_page, "За програмами")
        history_page = _ActiveTabPage()
        history_layout = QVBoxLayout(history_page)
        history_layout.setContentsMargins(0, 10, 0, 0)
        history_box.setMinimumHeight(390)
        history_box.setMaximumHeight(520)
        self.fan_history_panel = history_box
        history_layout.addWidget(history_box)
        history_layout.addStretch(1)
        history_page.setParent(self)
        history_page.hide()
        self._fit_workspace(self.fan_control_tabs)
        self.fan_global_panel = all_fans
        all_fans.setParent(self)
        all_fans.hide()
        self.fan_global_toggle = QToolButton(all_fans)
        self.fan_global_toggle.hide()
        self.cooling_tools_panel = cooling_tools
        cooling_tools.setParent(self)
        cooling_tools.hide()
        page_layout.addStretch(1)
        self.controller.fan_box.currentIndexChanged.connect(
            lambda _index: self._refresh_fan_detail()
        )
        self._refresh_fan_detail()
        self._add_page("fans", page)
        self._arrange_cooling_editor()

    def _arrange_cooling_editor(self):
        if not hasattr(self,'_fan_split') or 'fans' not in self.page_index:
            return
        # The shell width is authoritative during resize, even if the child
        # page still has its old geometry. Reserve margins and a scrollbar.
        width=max(0,min(1650,self.width()-self.sidebar_scroll.width()-48))
        stacked=width<850
        if stacked==self._fan_editor_stacked:
            return
        self._fan_editor_stacked=stacked
        self.fan_control_panel.setMaximumWidth(16777215 if stacked else 360)
        self._fan_split.setDirection(QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight)
        self._fan_split.setStretch(0,0 if stacked else 7)
        self._fan_split.setStretch(1,0 if stacked else 4)
        self._fan_split.setAlignment(self._fan_chart_column,Qt.AlignmentFlag(0) if stacked else Qt.AlignmentFlag.AlignTop)
        self._fan_split.setAlignment(self.fan_control_panel,Qt.AlignmentFlag(0) if stacked else Qt.AlignmentFlag.AlignTop)
        self.controller.curve_plot.setFixedHeight(250 if stacked else 275)
        if hasattr(self,"fan_group_board"):self.fan_group_board.set_stacked(stacked)
        self.fan_curve_editor.updateGeometry()
        self.fan_control_tabs.updateGeometry()

    def _all_visible_auto(self):
        if not self.is_connected or self._demo or not self._channel_mask_known or not self.available_channel_mask:
            return
        self.controller.send(f"FANMASK AUTO {self.available_channel_mask}")

    @staticmethod
    def _fit_workspace(tabs):
        def fit(index):
            for i in range(tabs.count()):
                page = tabs.widget(i)
                if isinstance(page, _ActiveTabPage):
                    page.set_active_for_layout(i == index)
            tabs.updateGeometry()
        tabs.currentChanged.connect(fit)
        fit(tabs.currentIndex())

    def _fan_tile_clicked(self,channel):
        if hasattr(self,"fan_group_board"):
            self.fan_group_board.tile_clicked(channel)
        else:
            self.controller.fan_box.setCurrentIndex(channel-1)

    def _refresh_fan_channel_buttons(self) -> None:
        if hasattr(self,"fan_group_board"):
            self.fan_group_board.refresh_tiles()
            return
        selected = self.controller.fan_box.currentData()
        for channel, button in self.fan_channel_buttons.items():
            button.setChecked(selected == channel)

    def _refresh_fan_channel_telemetry(self, channel: int) -> None:
        button = self.fan_channel_buttons[channel]
        title = f"FAN {channel:02d}"
        rpm, pwm, state = "— RPM", "PWM —", "idle"
        status = self._fan_statuses.get(channel)
        if not self.is_channel_available(channel):
            detail = "Канал недоступний на цій платі"
        elif not self.is_connected or status is None:
            detail = "Немає актуальної телеметрії"
        elif self._fan_telemetry_stale(channel):
            detail, state = "Статус вентилятора застарів", "warning"
        else:
            if status.rpm_feedback:
                rpm = f"{status.rpm:,} RPM".replace(",", " ")
            pwm = f"PWM {status.pwm}%"
            if status.fault:
                detail, state = "Аварія вентилятора · перевір TACH", "critical"
            elif not status.fresh:
                detail, state = "Немає температури · захисне охолодження", "warning"
            else:
                mode = "Авто" if status.mode.lower() == "auto" else "Вручну"
                detail = f"{mode} · {status.deci_c / 10:.1f} °C"
        title = self.channel_names.title("FAN",channel)
        current = bool(status and self.is_connected and self.is_channel_available(channel)
                       and not self._fan_telemetry_stale(channel))
        mode = {"auto":"Авто","manual":"Ручний","rpm":"RPM","cal":"Калібрування"}.get(status.mode,"—") if current else "—"
        if current and status.fault:
            mode = "Увага"
        elif current and not status.fresh:
            mode = "Захист"
        button.setText(f"{title} · {mode}\n{rpm} · {pwm}")
        button.set_snapshot(channel, self.channel_names.names["FAN",channel], mode, rpm,
                            status.pwm if current else None,
                            status.deci_c / 10 if current and status.fresh else None,
                            status.rpm if current and status.rpm_feedback and not status.fault else 0, state)
        name = self.channel_names.title("FAN", channel)
        button.setAccessibleName(f"Вибрати {name}")
        button.setToolTip(plain_tooltip(f"{name} · {rpm} · {pwm}\n{detail}"))
        button.setAccessibleDescription(f"{rpm}, {pwm}. {detail}")
        if button.property("telemetry") != state:
            button.setProperty("telemetry", state)
            button.style().unpolish(button)
            button.style().polish(button)

    def _open_temperature_source(self) -> None:
        if self.temperature_source_button.isEnabled():
            self.temperature_source_dialog.open_for_channel(self.controller.current_fan)

    def _update_temperature_source(self) -> None:
        channel = self.controller.current_fan
        enabled = (features.LOCAL_ESP_SENSORS and self.is_connected and not self._demo and
                   (self.hardware_sensor.available or self.hardware_sensor.ntc_supported)
                   and self.is_channel_available(channel))
        self.temperature_source_button.setEnabled(enabled)
        self.temperature_source_button.setToolTip(
            "Джерело основної кривої ESP32: Windows, DS18B20 або NTC (основний або резервний)."
            if enabled else "Потрібні доступний FAN і підтримка локальних датчиків на підключеному ESP32."
        )
        dialog = self.temperature_source_dialog
        if dialog.channel is not None and (not enabled or dialog.channel != channel):
            dialog.reject()

    def _refresh_fan_name(self, channel: int) -> None:
        name = self.channel_names.title("FAN", channel)
        self.fan_live_title.set_title(name)
        history_title = f"Історія вибраного вентилятора · {name}"
        # Group box titles treat a single ampersand as a mnemonic.
        self.fan_history_panel.setTitle(history_title.replace("&", "&&"))

    def _disable_legacy_dual(self) -> None:
        controller = self.controller
        channel = controller.current_fan
        if (not self.is_connected or self._demo or not self.is_channel_available(channel)
                or not controller.fan_dual_enabled[channel]):
            return
        if QMessageBox.warning(
            self, "Одна температурна крива",
            f"FAN {channel:02d}: ESP32 більше не враховуватиме другу температурну криву. "
            "Перевір, що основне джерело та його крива достатні для охолодження під навантаженням.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        controller.toggle_dual(False)

    def _refresh_curve_operating_point(self) -> None:
        controller = self.controller
        channel, secondary = controller._active_curve_key()
        if hasattr(self, "single_curve_button"):
            self.single_curve_button.setVisible(bool(
                self.is_connected and not self._demo and self.is_channel_available(channel)
                and controller.fan_dual_enabled[channel]
            ))
        status = self._fan_statuses.get(channel)
        live, model = controller.curve_live_point, controller.curve_model_point
        live.hide()
        model.hide()
        controller.curve_live_line.hide()
        controller.curve_critical_region.hide()
        settings = getattr(self, "device_settings", None)
        critical = settings._fan_snapshot.get(channel, {}).get("crit") if settings is not None else None
        if self.is_connected and not self._demo and self.is_channel_available(channel) and critical is not None:
            left, right = controller.curve_plot.viewRange()[0]
            if critical < right:
                controller.curve_critical_region.setRegion((max(left, critical), right))
                controller.curve_critical_region.show()
        note = ""
        if not self.is_connected or self._demo or not self.is_channel_available(channel) or status is None:
            text = "Робоча точка: немає даних ESP32"
        elif self._fan_telemetry_stale(channel):
            text = "Робоча точка: статус ESP32 застарів"
        elif secondary:
            text = "Робоча точка: STATUS не містить температури кривої 2"
        elif not status.fresh:
            text = "Робоча точка: температура ESP32 застаріла"
        elif not (0 <= status.deci_c <= 1250 and 0 <= status.pwm <= 100):
            text = "Робоча точка: некоректний статус ESP32"
        else:
            celsius = status.deci_c / 10
            live.setData([celsius], [status.pwm])
            live.show()
            controller.curve_live_line.setValue(celsius)
            controller.curve_live_line.show()
            text = f"◆ ESP32: {celsius:.1f} °C · PWM {status.pwm}%"
            note = "PWM зі STATUS — значення контролера, не фізичний вимір."
            if (status.mode == "auto" and not status.fault
                    and not controller.fan_dual_enabled[channel]
                    and not controller.fan_pid_enabled[channel]):
                points = controller._active_curve()
                pwm = points[-1][1]
                if celsius <= points[0][0]:
                    pwm = points[0][1]
                else:
                    for (t0, p0), (t1, p1) in zip(points, points[1:]):
                        if celsius <= t1:
                            span = (t1 - t0) * 10
                            pwm = p0 + ((status.deci_c - t0 * 10) * (p1 - p0) + span // 2) // span
                            break
                model.setData([celsius], [pwm])
                model.show()
                kind = "чернетка" if (channel, secondary) in controller._curve_dirty else "крива в редакторі"
                text += f"  ▪ Модель: {pwm}% ({kind})"
                note += " Модель використовує показану криву та температуру STATUS, без фільтрів і захистів ESP32."
            else:
                text += "  · Модель не застосовується"
        self.fan_curve_operating.setText(text)
        self.fan_curve_operating.setToolTip(note)

    def observe_cooling_source(self, health: FanHealth) -> None:
        if not self.is_connected or self._demo or not self.is_channel_available(health.channel):
            return
        self._cooling_sources[health.channel] = (health, time.monotonic())
        if health.channel == self.controller.current_fan:
            self.refresh_cooling_source()

    def refresh_cooling_source(self) -> None:
        channel, secondary = self.controller._active_curve_key()
        text = "Джерело ESP32: невідоме"
        note = "Джерело основної кривої з останньої відповіді HEALTH, не налаштування Windows."
        report = self._cooling_sources.get(channel)
        if secondary:
            note = "HEALTH не повідомляє джерело кривої 2."
        elif self.is_connected and not self._demo and self.is_channel_available(channel) and report:
            health, received = report
            elapsed = time.monotonic() - received
            source = {"usb": "USB", "ds18b20": "DS18B20", "ntc": "NTC", "mqtt": "MQTT"}.get(health.source)
            if elapsed > FAN_TELEMETRY_TTL or (health.age_ms is not None and (
                    not health.fresh or elapsed + health.age_ms / 1000 > ESP_TEMPERATURE_TTL)):
                text = "Джерело ESP32: дані застаріли"
            elif source and health.age_ms is not None:
                text = f"Джерело ESP32: {source}"
            elif health.source == "none":
                text = "Джерело ESP32: немає даних датчика"
        self.fan_curve_esp_source.setText(text)
        self.fan_curve_esp_source.setToolTip(note)

    def _refresh_fan_detail(self) -> None:
        self._update_preset_availability()
        self._update_temperature_source()
        self._refresh_curve_operating_point()
        self.refresh_cooling_source()
        channel = self.controller.fan_box.currentData()
        if channel is None:
            return
        self.fan_selected_controls.setEnabled(self.is_channel_available(channel))
        self.controller.manual_pwm_apply.setEnabled(self.is_connected and not self._demo and self.is_channel_available(channel))
        self.controller.sync_inline_source()
        self._refresh_fan_name(channel)
        status = self._fan_statuses.get(channel)
        current = bool(self.is_channel_available(channel) and self.is_connected and status
                       and not self._fan_telemetry_stale(channel))
        self.fan_live_pwm.setText(f"{status.pwm}%" if current else "— %")
        self.fan_live_temp.setText(f"{status.deci_c / 10:.1f}°C" if current and status.fresh else "— °C")
        self.fan_live_bar.setValue(status.pwm if current else 0)
        self.fan_live_bar.setToolTip(f"PWM: {status.pwm}%" if current else "PWM: немає даних")
        bar_state = ("critical" if status.fault else "warning" if not status.fresh else "normal") if current else "idle"
        if self.fan_live_bar.property("state") != bar_state:
            self.fan_live_bar.setProperty("state", bar_state)
            self.fan_live_bar.style().unpolish(self.fan_live_bar)
            self.fan_live_bar.style().polish(self.fan_live_bar)
        self.fan_live_rotor.set_rpm(status.rpm if current and status.rpm_feedback and not status.fault else 0)
        if not self.is_channel_available(channel):
            self.fan_live_rpm.setText("— RPM")
            self.fan_live_metrics.setText("Фізичний канал вимкнено")
            self.fan_live_state.setText("Недоступний на цій платі")
            self.fan_live_state.setProperty("role", "minor")
            self.fan_live_state.style().unpolish(self.fan_live_state)
            self.fan_live_state.style().polish(self.fan_live_state)
            return
        status = self._fan_statuses.get(channel)
        if not self.is_connected or status is None or self._fan_telemetry_stale(channel):
            self.fan_live_rpm.setText("— RPM")
            self.fan_live_metrics.setText("PWM — %   ·   — °C")
            self.fan_live_state.setText(
                "Статус вентилятора застарів"
                if self.is_connected and status is not None else "Немає актуальної телеметрії"
            )
            self.fan_live_state.setProperty("role", "caution" if status is not None else "minor")
        else:
            self.fan_live_rpm.setText(
                f"{status.rpm:,} RPM".replace(",", " ") if status.rpm_feedback else "— RPM"
            )
            temp = f"{status.deci_c / 10:.1f} °C" if status.fresh else "— °C"
            self.fan_live_metrics.setText(f"PWM {status.pwm}%   ·   {temp}")
            if status.fault:
                message, role = "Аварія вентилятора · перевір TACH", "negative"
            elif not status.fresh:
                message, role = "Немає температури · захисне охолодження", "caution"
            else:
                message, role = (
                    "Автоматичне регулювання" if status.mode.lower() == "auto"
                    else "Ручне керування"
                ), "positive"
            self.fan_live_state.setText(message)
            self.fan_live_state.setProperty("role", role)
        self.fan_live_state.style().unpolish(self.fan_live_state)
        self.fan_live_state.style().polish(self.fan_live_state)

    def _create_argb(self, rgb_box, scenes: Iterable[str]) -> None:
        page, layout = self._content(
            "Підсвітка",
            "",
        )
        page_layout = layout
        self.argb_workspace_tabs = QTabWidget()
        self.argb_workspace_tabs.setObjectName("argbWorkspaceTabs")
        self.argb_workspace_tabs.setDocumentMode(True)
        effects_page = _ActiveTabPage()
        layout = QVBoxLayout(effects_page)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(8)
        self.argb_workspace_tabs.addTab(effects_page, "Керування")
        page_layout.addWidget(self.argb_workspace_tabs)
        self._argb_left=QWidget()
        self._argb_right=QWidget()
        left=QVBoxLayout(self._argb_left)
        right=QVBoxLayout(self._argb_right)
        for column in (left,right):
            column.setContentsMargins(0,0,0,0)
            column.setSpacing(8)
        self._argb_wide=None
        # The old ring grid is retained as a hidden compatibility view only.
        self._argb_left.setParent(effects_page)
        self._argb_left.hide()
        self._argb_columns=4

        # The hidden QComboBox keeps the shared quick-command and scene target.
        # Automatic effect panels retain their own zone controls.
        zone_map = QFrame()
        zone_map.setObjectName("quietCard")
        map_layout = QGridLayout(zone_map)
        map_layout.setContentsMargins(9,8,9,8)
        map_layout.setSpacing(6)
        self.argb_zone_grid=map_layout
        self.argb_zone_counts={}
        self.argb_tile_names={}
        self.argb_tile_states={}
        self.argb_zone_tiles: dict[int, tuple[QFrame, QFrame]] = {}
        self.argb_channel_buttons: dict[int, QPushButton] = {}
        self.argb_channel_group = QButtonGroup(self)
        self.argb_channel_group.setExclusive(True)
        for ch in range(1, 9):
            tile = _ArgbZoneTile()
            tile.setObjectName("zoneTile")
            tile.setProperty("selected", False)
            cell = QVBoxLayout(tile)
            cell.setContentsMargins(7, 6, 7, 7)
            cell.setSpacing(4)
            pick = QPushButton(f"ARGB {ch:02d}")
            pick.setProperty("role", "zoneHeader")
            pick.setCheckable(True)
            pick.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            self.argb_channel_group.addButton(pick, ch)
            pick.clicked.connect(
                lambda _checked=False, channel=ch:
                    self._select_lighting_channel(channel)
            )
            zone_header = QHBoxLayout()
            zone_header.setSpacing(3)
            zone_header.addWidget(pick, 1)
            count = _label("— LED", "minor")
            count.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            count.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            zone_header.addWidget(count)
            cell.addLayout(zone_header)
            strip = _RingPreview()
            strip.setObjectName("zonePixels")
            strip.setProperty("selected", False)
            cell.addWidget(strip)
            name=_label("", "labelTitle",True)
            name.setAlignment(Qt.AlignmentFlag.AlignCenter)
            name.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
            state=_label("—", "minor", True)
            state.setAlignment(Qt.AlignmentFlag.AlignCenter)
            state.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
            for label in (name, state):
                label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                cell.addWidget(label)
            self.argb_tile_names[ch]=name
            self.argb_tile_states[ch]=state
            self.argb_zone_counts[ch]=count
            self.argb_channel_buttons[ch] = pick
            self.argb_zone_tiles[ch] = (tile, strip)
            map_layout.addWidget(tile,(ch-1)//4,(ch-1)%4)
        for col in range(4):map_layout.setColumnStretch(col,1)
        self.argb_zone_map = zone_map
        target_heading = QHBoxLayout()
        target_heading.addWidget(_label("Вибір ARGB-зони", "labelTitle"),1)
        target_heading.addWidget(_label("Вибір не змінює підсвітку", "minor"))
        left.addLayout(target_heading)
        left.addWidget(zone_map)
        left.addWidget(_label("Кільця: кольори останніх команд / кадрів, не вимір LED.", "minor", True))
        self.argb_owner = _label("", "labelTitle", True)
        self.argb_owner.setObjectName("selectedArgbZone")
        self.argb_owner.setMargin(8)
        self.argb_owner.setParent(self._argb_left)
        self.argb_preview_card=QFrame()
        self.argb_preview_card.setObjectName("quietCard")
        preview=QVBoxLayout(self.argb_preview_card)
        preview.setContentsMargins(12,10,12,10)
        preview.addWidget(_label("Попередній перегляд","labelTitle"))
        self.argb_draft_strip=_PixelStrip(height=24,pixels=30)
        preview.addWidget(self.argb_draft_strip)
        preview.addWidget(_label("Локальна чернетка · не стан фізичних LED","minor",True))
        self.argb_preview_card.setParent(self)
        self.argb_preview_card.hide()
        left.addStretch(1)

        select = QFrame()
        select.setObjectName("quietCard")
        control = QVBoxLayout(select)
        control.setContentsMargins(12, 8, 12, 8)
        control.setSpacing(5)
        control.addWidget(_label("Налаштування ефекту", "labelTitle"))
        control.addWidget(self.argb_owner)
        self.zone_box = QComboBox(select)
        for ch in range(1, 9):
            self.zone_box.addItem(f"ARGB {ch}", ch)
        self.zone_box.currentIndexChanged.connect(self._zone_changed)
        self.zone_box.hide()  # internal state model, replaced by eight buttons
        control.addWidget(_label("Ефект", "labelTitle"))
        self.scene_box = QComboBox()
        self.scene_box.addItem("Статичний", "static")
        for scene in scenes:
            if scene != "OpenRGB":
                self.scene_box.addItem(scene, f"preset:{scene}")
        self.scene_box.setMinimumWidth(170)
        editor = QHBoxLayout()
        editor.addWidget(self.scene_box, 1)
        self.argb_draft_rotor = FanRotor(draft=True)
        self.argb_draft_rotor.setFixedSize(78,78)
        self.argb_draft_caption = _label("", "minor", True)
        self.argb_draft_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        control.addLayout(editor)
        self._static_drafts={}
        self._static_channel=1
        self.static_color=(112,201,255)
        self.static_panel=QWidget()
        static_form=QGridLayout(self.static_panel)
        static_form.setContentsMargins(0,8,0,6)
        static_form.addWidget(_label("Колір","minor"),0,0)
        self.static_color_button=QPushButton("#70C9FF")
        self.static_color_button.setAccessibleName("Колір статичного ефекту")
        self.static_color_button.clicked.connect(self._pick_static_color)
        static_form.addWidget(self.static_color_button,0,1)
        static_form.addWidget(_label("Яскравість","minor"),1,0)
        self.static_brightness=BrightnessSlider()
        self.static_brightness.setValue(153)
        static_form.addWidget(self.static_brightness,1,1)
        static_form.setColumnStretch(1,1)
        control.addWidget(self.static_panel)
        self._refresh_static_swatch()
        self.scope_one = QRadioButton("Ця зона")
        self.scope_all = QRadioButton("Усі зони")
        self.scope_one.setChecked(True)
        scope_row = QHBoxLayout()
        scope_row.addWidget(self.scope_one)
        scope_row.addWidget(self.scope_all)
        scope_row.addStretch(1)
        control.addLayout(scope_row)
        self.argb_scene_target = _label("", "minor", True)
        self.argb_scene_target.setTextFormat(Qt.TextFormat.PlainText)
        control.addWidget(self.argb_scene_target)
        self.argb_apply_button = QPushButton("Застосувати ефект")
        self.argb_apply_button.setProperty("role", "primary")
        self.argb_apply_button.clicked.connect(self._apply_scene)
        control.addWidget(self.argb_apply_button)

        # All original manual controls remain wired to the controller;
        # move only their widgets out of the formerly sprawling rgb_box.
        rgb_layout = rgb_box.layout()
        manual_row = rgb_layout.takeAt(0).layout()
        if manual_row is None:
            raise RuntimeError("Manual ARGB controls were not found")
        quick = QFrame()
        quick.setObjectName("effectManualControls")
        quick_layout = QVBoxLayout(quick)
        quick_layout.setContentsMargins(0, 6, 0, 0)
        quick_layout.setSpacing(9)
        self.argb_quick_target = ChannelTitle("sectionLabel")
        quick_layout.addWidget(self.argb_quick_target)
        quick_actions = QHBoxLayout()
        quick_actions.setSpacing(9)
        _move_controls(manual_row, quick_actions)
        quick_layout.addLayout(quick_actions)
        self.argb_quick_buttons = quick.findChildren(QPushButton)
        self.argb_scene_editor = select
        self.argb_quick_card = quick
        right.addWidget(select)
        self._argb_hardware_slot = QVBoxLayout()
        self._argb_hardware_slot.setContentsMargins(0, 0, 0, 0)
        self._argb_hardware_slot.setSpacing(0)
        self.native_effects = NativeEffectsPanel(self.controller)
        self.temperature_argb = TemperatureArgbPanel(self.controller)
        self.reactive_argb = ReactiveArgbPanel(self.controller)
        self.audio_reactive = AudioReactivePanel(self.controller)
        self._switching_argb_zone = False
        self.argb_effect_panels: dict[str, QWidget] = {}
        self.argb_effect_target_hint = _label("", "minor", True)
        self.argb_effect_target_hint.setTextFormat(Qt.TextFormat.PlainText)
        control.addWidget(self.argb_effect_target_hint)
        self.scene_box.insertSeparator(self.scene_box.count())
        # All native patterns are choices in the same effect selector.
        for mode, title in enumerate(NATIVE_ARGB_MODES):
            self.scene_box.addItem(title, f"native:{mode}")
        self.argb_effect_panels["native"] = self.native_effects
        self.native_effects.mode.hide()
        self.native_effects.setTitle("")
        control.addWidget(self.native_effects)
        for key, title, panel in (
            ("temperature", "За температурою", self.temperature_argb),
            ("sensors", "За показниками датчиків", self.reactive_argb),
            ("audio", "За звуком", self.audio_reactive),
        ):
            self.scene_box.addItem(title, key)
            self.argb_effect_panels[key] = panel
            control.addWidget(panel)
        self.studio = ArgbStudioPanel(self.controller)
        self.studio.scope_all.hide()
        self.scope_all.toggled.connect(self.studio.scope_all.setChecked)
        self.studio.scope_all.toggled.connect(self.scope_all.setChecked)
        self.scene_box.addItem("Власний ефект (Studio)", "studio")
        self.argb_effect_panels["studio"] = self.studio
        control.addWidget(self.studio)
        self.scene_box.currentIndexChanged.connect(self._argb_effect_changed)
        self.native_effects.mode.currentIndexChanged.connect(self._native_effect_changed)
        right.addStretch(1)
        self.argb_unavailable=QFrame()
        self.argb_unavailable.setObjectName('quietCard')
        unavailable_layout=QVBoxLayout(self.argb_unavailable)
        unavailable_layout.addWidget(_label('ARGB недоступний','labelTitle'))
        self.argb_unavailable_hint=_label('', 'minor', True)
        unavailable_layout.addWidget(self.argb_unavailable_hint)
        self.argb_unavailable_channels=QPushButton('Канали ARGB')
        self.argb_unavailable_channels.clicked.connect(lambda:self.argb_workspace_tabs.setCurrentIndex(2))
        unavailable_layout.addWidget(self.argb_unavailable_channels,alignment=Qt.AlignmentFlag.AlignLeft)
        right.insertWidget(0,self.argb_unavailable)
        self.argb_unavailable.hide()
        self.case_layout=CaseLayoutPanel(self.controller)
        self.case_layout.mount_individual_editor(self._argb_right)
        self.case_layout.mount_individual_preview(self.argb_draft_rotor,self.argb_draft_caption)
        layout.addWidget(self.case_layout)
        self._arrange_argb_workspace()

        # Put the active effect immediately under its selector. Hardware
        # setup and quick commands remain available further down the page.
        # Compatibility actions stay available to internal callers, but
        # the one visible effect editor replaces the duplicate quick card.
        quick.setParent(self)
        quick.hide()

        # v57 network workspace: real SDK listener, host bridge, and the
        # Wi-Fi receiver that is configured by the existing ESP32 protocol.
        openrgb = QWidget()
        openrgb_layout = QVBoxLayout(openrgb)
        openrgb_layout.setContentsMargins(0, 0, 0, 0)
        openrgb_layout.setSpacing(12)
        self.sdk_card = QGroupBox("OpenRGB → ESP32")
        native_layout = QVBoxLayout(self.sdk_card)
        native_layout.setSpacing(8)
        self.native_checkbox = QCheckBox("Підключити OpenRGB")
        self.native_checkbox.toggled.connect(self.controller.toggle_native_openrgb)
        native_layout.addWidget(self.native_checkbox)
        form = QFormLayout()
        self.sdk_host = QLineEdit(self.controller.openrgb_native.host)
        self.sdk_host.setReadOnly(True)
        self.sdk_host.setToolTip("OpenRGB SDK є локальним сервером без автентифікації; доступ із LAN не дозволено.")
        self.sdk_port = QSpinBox()
        self.sdk_port.setRange(1,65535)
        self.sdk_port.setValue(self.controller.openrgb_native.port)
        form.addRow("Сервер",self.sdk_host)
        form.addRow("Порт SDK",self.sdk_port)
        native_layout.addLayout(form)
        flow = QHBoxLayout()
        flow.addWidget(_label("OpenRGB","labelTitle"))
        flow.addWidget(_label("→","minor"))
        flow.addWidget(_label("USB / LAN · 8 зон","labelTitle"),1)
        native_layout.addLayout(flow)
        self.sdk_status = _label("Вимкнено","minor",True)
        native_layout.addWidget(self.sdk_status)
        self.sdk_apply = QPushButton("Підключити / застосувати")
        self.sdk_apply.setProperty("role","primary")
        self.sdk_apply.clicked.connect(self.controller.apply_openrgb_settings)
        native_layout.addWidget(self.sdk_apply,alignment=Qt.AlignmentFlag.AlignLeft)
        native_layout.addStretch(1)

        self.network_card=QGroupBox("Мережеві кадри")
        network_layout=QVBoxLayout(self.network_card)
        self.controller.bridge_checkbox.setText("E1.31 → USB / LAN")
        network_layout.addWidget(self.controller.bridge_checkbox)
        network_layout.addWidget(self.controller.bridge_status)
        self.ddp_indicator=QCheckBox("DDP / LAN")
        self.ddp_indicator.setEnabled(False)
        self.ddp_indicator.setToolTip("Індикатор Wi-Fi: прошивка запускає DDP і прямий E1.31 разом; окремої команди вмикання DDP немає.")
        network_layout.addWidget(self.ddp_indicator)
        self.ddp_status=_label("Стан Wi-Fi ESP32 ще не зчитано","minor",True)
        network_layout.addWidget(self.ddp_status)
        detail=_label("DDP · UDP 4048; E1.31 · UDP 5568. Зовнішні кадри мають таймаут; аварійний захист і ліміт струму залишаються активними.","minor",True)
        network_layout.addWidget(detail)
        network_actions=ActionFlowLayout()
        self.network_wifi_button=self.controller.network_wifi_button
        self.network_wifi_button.setText("Налаштувати Wi-Fi…")
        self.network_refresh_button=QPushButton("Оновити стан")
        self.network_refresh_button.clicked.connect(self.refresh_network_state)
        self.network_diagnostics_button=QPushButton("Діагностика зв’язку")
        self.network_diagnostics_button.clicked.connect(self._open_health_diagnostics)
        network_actions.addWidget(self.network_wifi_button)
        network_actions.addWidget(self.network_refresh_button)
        network_actions.addWidget(self.network_diagnostics_button)
        network_actions.addWidget(self.controller.openrgb_reference_button)
        network_layout.addLayout(network_actions)
        network_layout.addStretch(1)
        self.game_sync_card=QGroupBox("Ігрова синхронізація")
        self.game_sync_layout=QVBoxLayout(self.game_sync_card)
        self.rgb_network_grid=ResponsiveCardGrid((self.sdk_card,self.network_card,self.game_sync_card))
        openrgb_layout.addWidget(self.rgb_network_grid)
        self.game_sync_panel=None
        # Keep the old container owned; its real controls are now mounted
        # in these cards and its other legacy actions are detached below.
        rgb_box.setParent(self)
        rgb_box.hide()
        sync_page = _ActiveTabPage()
        sync_layout = QVBoxLayout(sync_page)
        sync_layout.setContentsMargins(0, 10, 0, 0)
        sync_layout.addWidget(openrgb)
        sync_layout.addStretch(1)
        self.argb_workspace_tabs.addTab(sync_page, "OpenRGB / мережа")
        channels_page = _ActiveTabPage()
        channels_page.setLayout(self._argb_hardware_slot)
        self._argb_hardware_slot.setContentsMargins(0, 10, 0, 0)
        self.argb_workspace_tabs.addTab(channels_page, "Канали ARGB")
        layout.addStretch(1)
        page_layout.addStretch(1)
        self._fit_workspace(self.argb_workspace_tabs)
        self.scope_all.toggled.connect(self._refresh_argb_targets)
        self.case_layout.channel_selected.connect(self._case_channel_selected)
        self.case_layout.editor_changed.connect(self._refresh_lighting_context)
        self._refresh_argb_names()
        self._refresh_argb_zone_tiles()
        self._refresh_lighting_context()
        self._add_page("argb", page)

    def _arrange_argb_workspace(self):
        if not hasattr(self,"case_layout"):
            return
        self.argb_preview_card.hide()
        width=max(0,min(1650,self.width()-238)-42)
        self.case_layout._arrange_workspace(width)
        # Legacy ring widgets remain available for compatibility, not as a
        # second visible selector. Their internal grid still follows masks.
        columns=8 if width>=990 else 4 if width>=620 else 2
        if columns!=self._argb_columns:
            self._argb_columns=columns
            self._reflow_overview_zones()

    def _refresh_lighting_context(self, *_args):
        if not hasattr(self,"case_layout"):return
        individual=not self.case_layout.group_editor_active
        ch=self.zone_box.currentData()
        available=self.is_argb_available(ch)
        visible=individual and available
        self.argb_scene_editor.setVisible(visible)
        self.argb_owner.setVisible(visible)
        self.argb_unavailable.setVisible(individual and not available)
        if individual and not available:
            caption=(f'Канал {ch:02d} не має доступного ARGB.' if ch in range(1,9) else 'Немає доступних ARGB-каналів.')
            self.argb_unavailable_hint.setText(caption+' Вибери інший канал на корпусі або відкрий налаштування каналів.')
        self._argb_left.hide()
        self.case_layout._arrange_workspace()
        self.case_layout._preview()

    def _case_channel_selected(self,ch):
        # The case can also contain FAN-only positions. Never leave the
        # editor pointing at a different ARGB channel than the selected icon.
        if 1<=ch<=8:
            if self.zone_box.currentIndex()!=ch-1:
                self.zone_box.setCurrentIndex(ch-1)
            else:
                self._refresh_argb_zone_tiles()

    def _select_lighting_channel(self,ch):
        if hasattr(self,"case_layout") and (self.is_channel_installed(ch) or self.is_argb_installed(ch)):
            self.case_layout.select_fan(ch)
        elif self.is_argb_available(ch):
            self.zone_box.setCurrentIndex(ch-1)

    def mount_game_sync(self, service):
        if self.game_sync_panel is not None:
            return
        self.game_sync_panel=GameSyncDialog(service,self.game_sync_card,embedded=True)
        self.game_sync_layout.addWidget(self.game_sync_panel)
        self.game_sync_panel.show()
        self._refresh_navigation_icons()

    def refresh_network_state(self):
        panel=self.device_settings
        if not self.controller.port or not panel.connected:
            self.set_network_wifi_state(None)
            return
        if (panel._active is not None or panel._verify is not None
                or panel._row_batch_kind is not None or panel._power_pending is not None
                or self.profile_operation.busy):
            self.ddp_status.setText("Дочекайся завершення поточної операції ESP32.")
            return
        if self.controller.send("WIFI CONFIG?"):
            self.ddp_indicator.setChecked(False)
            self.ddp_status.setText("Очікуємо стан Wi-Fi від ESP32…")

    def set_network_wifi_state(self, state):
        # This is verified Wi-Fi configuration, not proof of incoming UDP.
        online=bool(state and state.get("enabled") and state.get("connected"))
        self.ddp_indicator.setChecked(online)
        if not state:
            text="Стан Wi-Fi ESP32 невідомий"
        elif online:
            text=f"Wi-Fi підключено · {state.get('ip','—')} · останнє зчитування ESP32"
        elif state.get("enabled"):
            text="Wi-Fi налаштовано, очікує підключення"
        else:
            text="Wi-Fi вимкнено · прямі мережеві кадри недоступні"
        self.ddp_status.setText(text)

    def _refresh_argb_zone_tiles(self) -> None:
        selected = self.zone_box.currentData()
        if hasattr(self,'case_layout') and selected is not None:
            self.case_layout.select_fan(selected,activate=False)
        for ch, (tile, strip) in self.argb_zone_tiles.items():
            active = selected == ch
            self.argb_channel_buttons[ch].setChecked(active)
            active = active and self.is_argb_available(ch)
            for widget in (tile, strip):
                if widget.property("selected") != active:
                    widget.setProperty("selected", active)
                    widget.style().unpolish(widget)
                    widget.style().polish(widget)

        available = self.is_argb_available(selected)
        self._switching_argb_zone = True
        try:
            for panel in (self.native_effects, self.reactive_argb, self.audio_reactive):
                panel.set_channel(selected, available)
            self.temperature_argb.set_channel(selected, self.available_argb_mask)
            if selected!=self._static_channel:
                self._static_drafts[self._static_channel]=(self.static_color,self.static_brightness.value())
                self._static_channel=selected
                self.static_color,brightness=self._static_drafts.get(selected,((112,201,255),153))
                self.static_brightness.setValue(brightness)
                self._refresh_static_swatch()
            key = self.controller.settings.value(f"argb/editor/{selected}", "static")
            if key == "native":  # Migrate the earlier family selector without a write.
                key = f"native:{self.native_effects.mode.currentIndex()}"
            index = self.scene_box.findData(key)
            blocked = self.scene_box.blockSignals(True)
            self.scene_box.setCurrentIndex(max(0, index))
            self.scene_box.blockSignals(blocked)
            self._select_native_mode()
        finally:
            self._switching_argb_zone = False
        self._show_argb_effect_panel()
        self._refresh_argb_targets()
        self._refresh_argb_owner()
        self._refresh_lighting_context()

    def argb_targets(self, all_zones: bool) -> list[int]:
        selected = self.zone_box.currentData()
        return [ch for ch in range(1, 9)
                if (all_zones or ch == selected) and self.is_argb_available(ch)]

    def _refresh_argb_names(self) -> None:
        for channel, button in self.argb_channel_buttons.items():
            name = self.channel_names.title("ARGB", channel)
            caption=self.channel_names.names["ARGB",channel] or f"ARGB {channel:02d}"
            button.setText(f"ARGB {channel:02d}")
            self.argb_tile_names[channel].setText(caption)
            self.overview_rgb_buttons[channel].setText(caption)
            self.overview_rgb_buttons[channel].setToolTip(plain_tooltip(name))
            self.overview_rgb_buttons[channel].setAccessibleName(f"Відкрити {name}")
            button.setAccessibleName(f"Вибрати {name}")
            button.setToolTip(plain_tooltip(f"{name} · вибір каналу без відправлення команд"))

    def effect_targets(self,family,selected):
        """Only an explicit all-zones selection in the active family widens writes."""
        key=self.scene_box.currentData() or ""
        active="native" if key.startswith("native:") else key
        if active==family and self.scope_all.isChecked():
            return self.argb_targets(True)
        return [selected] if self.is_argb_available(selected) else []

    def _refresh_static_swatch(self):
        color=QColor(*self.static_color)
        self.static_color_button.setText(color.name().upper())
        self.static_color_button.setStyleSheet(f"background:{color.name()};color:{'#101318' if color.lightness()>120 else '#ffffff'}")

    def _pick_static_color(self):
        color=QColorDialog.getColor(QColor(*self.static_color),self,"Колір ARGB")
        if color.isValid():
            self.static_color=(color.red(),color.green(),color.blue())
            self._refresh_static_swatch()

    def _refresh_argb_targets(self) -> None:
        targets = self.argb_targets(self.scope_all.isChecked())
        selected = self.zone_box.currentData()
        name = self.channel_names.title("ARGB", selected)
        target = ("ARGB " + ", ".join(f"{ch:02d}" for ch in targets)
                  if self.scope_all.isChecked() else name)
        self.argb_scene_target.setText(f"Ціль сцени: {target}" if targets else "Ціль сцени недоступна")
        available = self.is_argb_available(selected)
        self.argb_effect_target_hint.setText(
            f"Налаштування вибраного каналу · {name}" if available
            else f"{name} · канал недоступний на цій платі"
        )
        self.argb_quick_target.set_title(
            f"Колір та яскравість · {name}" if available
            else f"{name} · недоступна"
        )
        online = self.is_connected and not self._demo
        self.argb_apply_button.setEnabled(online and bool(targets))
        for button in self.argb_quick_buttons:
            button.setEnabled(online and available)
        self.temperature_argb._update_buttons()

    def clear_argb_preview(self, channel: int | None = None) -> None:
        channels = (channel,) if channel is not None else tuple(self._argb_colors)
        for ch in channels:
            if self._argb_colors.pop(ch, None) is not None:
                self.fan_cards[ch]["rotor"].set_strip_preview(None)
        self._refresh_zone_previews()

    def note_argb_state(self, channel: int, mode: int, brightness: int) -> None:
        if not self.is_connected or self._demo:
            return
        labels = ("Вимкнено", "Статичний колір", "Веселка", "Зовнішній потік",
                  "Ефект ESP32", "Датчики", "Звук")
        if hasattr(self,"device_settings"):
            self.device_settings.rgb_output_status[channel].setText(labels[mode]+f" · {round(brightness*100/255)}%")
        if not self.is_argb_available(channel):return
        self._argb_readback[channel] = (f"{labels[mode]} · {round(brightness*100/255)}%", time.monotonic())
        self._argb_request.pop(channel, None)
        self._argb_brightness[channel] = brightness
        self._refresh_zone_previews()
        if channel == self.zone_box.currentData():
            self._refresh_argb_owner()

    def note_argb_readback(self, channel: int, source: str, active: bool) -> None:
        if not self.is_connected or self._demo or not self.is_argb_available(channel):
            return
        if active:
            self._argb_readback[channel] = (source, time.monotonic())
            self._argb_request.pop(channel, None)
            self.clear_argb_preview(channel)
        elif self._argb_readback.get(channel, (None, 0))[0] == source:
            self._argb_readback.pop(channel)
        if channel == self.zone_box.currentData():
            self._refresh_argb_owner()

    def note_argb_request(self, channel: int, text: str, ttl: float = ARGB_EVIDENCE_TTL) -> None:
        if not self.is_connected or self._demo or not self.is_argb_available(channel):
            return
        self._argb_readback.pop(channel, None)
        self._argb_request[channel] = (text, time.monotonic(), ttl)
        if channel == self.zone_box.currentData():
            self._refresh_argb_owner()

    def note_argb_frame(self, channel: int, source: str) -> None:
        self.note_argb_request(channel, f"{source} · кадр у черзі", ARGB_FRAME_TTL)

    def _argb_draft_sample(self, now: float, *, count=5, channel=None, on_case=False):
        """Render unsent editor settings. Never touch transport/readback caches."""
        if channel is None:
            channel=self.zone_box.currentData()
        key = self.scene_box.currentData() or ""
        colors, brightness, animated = (), 255, False
        caption = "Чернетка · локально"
        if not self.is_argb_available(channel):
            caption = "Чернетка · зона недоступна"
        elif key=="static":
            colors=(self.static_color,)
            brightness=self.static_brightness.value()
        elif key.startswith("preset:"):
            preset = RGB_SCENES.get(key.removeprefix("preset:"), {})
            brightness = preset.get("brightness", 255)
            if preset.get("mode") == "solid":
                colors = (tuple(preset["rgb"]),)
            elif preset.get("mode") == "rainbow":
                if on_case:
                    frame=render_effect("Rainbow drift",count,now,(255,0,0),(0,0,255),brightness,1.0)
                    colors=tuple(tuple(frame[i:i+3]) for i in range(0,len(frame),3))
                    brightness=255
                else:
                    colors, animated = ARGB_RAINBOW, True
            elif preset.get("mode") == "off":
                colors = ((0, 0, 0),)
        elif key.startswith("native:"):
            panel = self.native_effects
            # The inspector samples five blades; the case samples the
            # configured number of LEDs, still a desktop approximation.
            primary, secondary = panel.colors
            frame = render_effect(panel.mode.currentText(), count, now, primary, secondary,
                                  panel.brightness.value(), panel.speed.value() / 5)
            colors = tuple(tuple(frame[i:i + 3]) for i in range(0, len(frame), 3))
            if panel.direction.isChecked():
                colors = colors[::-1]
        elif key == "temperature":
            color = (self.temperature_argb.preview_color(channel,now) if on_case
                     else self.temperature_argb.draft_color)
            if color is not None:
                colors = (color,)
            elif on_case:
                caption="Чернетка · немає температури"
        elif key in ("sensors", "audio"):
            panel = self.argb_effect_panels[key]
            colors, brightness = panel.colors, panel.brightness.value()
            caption = "Чернетка · зразок палітри"
        elif key=="studio":
            panel=self.studio
            frame=render_effect(panel.mode.currentText(),count,now,*panel.colors,
                                panel.brightness.value(),panel.speed.value()/50.0)
            colors=tuple(tuple(frame[i:i+3]) for i in range(0,len(frame),3))
        shown = [tuple(round(value * brightness / 255) for value in rgb) for rgb in colors]
        return shown,animated,caption

    def _refresh_argb_draft(self, now: float) -> None:
        shown,animated,caption=self._argb_draft_sample(now)
        if self.argb_draft_caption.text()!=caption:
            self.argb_draft_caption.setText(caption)
        self.argb_draft_rotor.set_strip_preview(shown,animated=animated)
        self.argb_draft_strip.set_colors(shown)

    def case_argb_draft_frames(self, now: float, counts):
        """Local ring colors for the current effect and its explicit target."""
        channel=self.zone_box.currentData()
        if not self.is_argb_available(channel):
            return {}, "Чернетка · зона недоступна"
        frames={}
        caption="Чернетка · локально"
        for ch in self.argb_targets(self.scope_all.isChecked()):
            count=max(1,min(170,int(counts[ch-1])))
            try:
                colors,_,note=self._argb_draft_sample(now,count=count,channel=ch,on_case=True)
            except (ValueError,IndexError):
                colors,note=[], "Чернетка · некоректні параметри"
            frames[ch]=colors
            if ch==channel:
                caption=note
        return frames,caption

    def _refresh_argb_owner(self) -> None:
        channel = self.zone_box.currentData()
        owner = "невідомий"
        detail = ""
        now = time.monotonic()
        if not self.is_argb_available(channel):
            detail = "канал недоступний"
        elif not self.is_connected or self._demo:
            detail = "немає зв’язку з ESP32"
        else:
            readback = self._argb_readback.get(channel)
            request = self._argb_request.get(channel)
            if readback and now - readback[1] <= ARGB_EVIDENCE_TTL:
                owner = f"{readback[0]} · відповідь ESP32"
            elif request and now - request[1] <= request[2]:
                detail = request[0]
            elif readback or request:
                detail = "дані застаріли"
        counts=self.controller.led_counts
        count=f"{counts[channel-1]} LED" if counts and len(counts)==8 else "— LED"
        name=self.channel_names.title("ARGB",channel)
        text = f"{name}  ·  {count}  ·  {owner}" + (f" · {detail}" if detail else "")
        if self.argb_owner.text() != text:
            self.argb_owner.setText(text)
        enabled = [label for active, label in (
            (self.native_checkbox.isChecked(), "OpenRGB SDK"),
            (self.controller.bridge_checkbox.isChecked(), "Міст E1.31"),
            (self.controller.audio_capture.running, "Захоплення звуку"),
        ) if active]
        tooltip = (
            "Відповідь ESP32 показує режим на момент зчитування, а не фактичне світло. "
            "Команди, кадри в черзі та ввімкнені служби не підтверджують керування зоною."
            + ("\nСлужби ПК: " + ", ".join(enabled) if enabled else "")
        )
        if tooltip != self.argb_owner.toolTip():
            self.argb_owner.setToolTip(tooltip)

    def note_argb_command(self, message: str) -> None:
        """Preview supported local requests, never infer lighting from fan telemetry."""
        tokens = message.upper().split()
        if not tokens:
            return
        mode = tokens[0]
        if mode in ("FX", "RFX", "AUDIOCFG"):
            if len(tokens) >= 3 and tokens[1] in ("SET", "STOP"):
                try:
                    channel = int(tokens[2])
                except ValueError:
                    return
                self.clear_argb_preview(channel)
                self.note_argb_request(channel, f"{mode} {tokens[1]} · команду надіслано")
            return
        if len(tokens) != {"LED": 5, "BRIGHT": 3, "RAINBOW": 2, "OFF": 2}.get(mode):
            return
        try:
            channel, *values = map(int, tokens[1:])
        except ValueError:
            return
        if not self.is_argb_available(channel) or not all(0 <= value <= 255 for value in values):
            return
        if mode == "BRIGHT":
            self._argb_brightness[channel] = values[0]
        elif self.controller.bridge_checkbox.isChecked() or self.native_checkbox.isChecked():
            return
        elif mode == "LED":
            self._argb_colors[channel] = ((values[0], values[1], values[2]),)
        elif mode == "RAINBOW":
            self._argb_colors[channel] = ARGB_RAINBOW
        elif mode == "OFF":
            self._argb_colors[channel] = ((0, 0, 0),)
        if mode != "BRIGHT":
            self.note_argb_request(channel, f"{mode} · команду надіслано")
        colors = self._argb_colors.get(channel)
        if colors:
            brightness = self._argb_brightness.get(channel, 255)
            shown = [tuple(round(value * brightness / 255) for value in rgb) for rgb in colors]
            self.fan_cards[channel]["rotor"].set_strip_preview(shown, animated=len(colors) > 1)
        self._refresh_zone_previews()

    def _retain_hidden_pc_controls(self, pc_box: QGroupBox) -> None:
        """Retain internal serial compatibility; daily power control is MQTT."""
        pc_box.setParent(self)
        pc_box.hide()
        for i in range(pc_box.layout().count()):
            control = pc_box.layout().itemAt(i).widget()
            if isinstance(control, QPushButton):
                command = {
                    "Увімкнути ПК": "on",
                    "Вимкнути ПК": "off",
                    "Утримати Power 6 с": "force",
                }.get(control.text())
                if command:
                    self.pc_buttons[command] = control
                elif control.text() == "Оновити стан":
                    self.pc_refresh_button = control

    def _service_group(self, title: str, *rows: QLayout) -> QGroupBox:
        group = QGroupBox(title)
        box = QVBoxLayout(group)
        box.setContentsMargins(15, 23, 15, 12)
        box.setSpacing(10)
        for row in rows:
            grid = QGridLayout()
            grid.setSpacing(9)
            column = 0
            while row.count():
                item = row.takeAt(0)
                widget = item.widget()
                if widget is None:
                    continue
                widget.setMinimumWidth(0)
                grid.addWidget(widget, column // 2, column % 2)
                column += 1
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(1, 1)
            box.addLayout(grid)
        return group

    def _create_sensor_pages(self, sensors_box: QGroupBox) -> None:
        # Reuse the existing widgets in the controller and tools workspaces.
        self._sensor_service_pages=[]
        sensors_box.setTitle("Каталог показників · NWinfo")
        for table in (self.controller.sensor_table, self.controller.metric_table):
            table.setAlternatingRowColors(True)
            table.verticalHeader().setDefaultSectionSize(30)
        sensors_box.setMinimumHeight(360)
        tools = QHBoxLayout()
        tools.addWidget(_label("CPU · GPU · SSD · RAM", "minor"), 1)
        scan = QPushButton("Оновити")
        scan.clicked.connect(self.controller.refresh_temperatures)
        tools.addWidget(scan)
        tools.addWidget(self.controller.sensor_status)
        sensors_box.layout().insertLayout(0, tools)
        readings = _ActiveTabPage()
        rl = QVBoxLayout(readings)
        rl.setContentsMargins(0, 10, 0, 0)
        summary=QHBoxLayout()
        self.sensor_summary_cards={}
        for category,caption in (("cpu","CPU"),("gpu","GPU")):
            card=QFrame()
            card.setObjectName("quietCard")
            card_layout=QVBoxLayout(card)
            card_layout.addWidget(_label(caption,"labelTitle"))
            value=_label("— °C","bigNumber")
            provenance=_label("Немає актуальних даних","minor",True)
            card_layout.addWidget(value)
            card_layout.addWidget(provenance)
            summary.addWidget(card,1)
            self.sensor_summary_cards[category]=(value,provenance)
        rl.addLayout(summary)
        rl.addWidget(sensors_box)
        rl.addStretch(1)
        chart = self.controller.sensor_charts
        self.controller.sensor_tabs.removeTab(self.controller.sensor_tabs.indexOf(chart))
        self.controller.sensor_tabs.setCurrentIndex(0)
        self._sensor_service_pages.append((readings,"Показники ПК"))
        self.sensor_manager = SensorManagerPanel(self.controller)
        graphs = _ActiveTabPage()
        gl = QVBoxLayout(graphs)
        gl.setContentsMargins(0,10,0,0)
        self.sensor_chart_card=QGroupBox("Графіки датчиків")
        chart_card_layout=QVBoxLayout(self.sensor_chart_card)
        chart_card_layout.setContentsMargins(8,8,8,8)
        chart_card_layout.addWidget(chart)
        gl.addWidget(self.sensor_chart_card)
        gl.addStretch(1)
        chart.show()
        self._sensor_service_pages.append((graphs,"Графіки"))
    def _refresh_sensor_summary_cards(self):
        if not hasattr(self,"sensor_summary_cards"):return
        c=self.controller
        fresh=time.monotonic()-c.last_temperature_sample_at<=7.0
        for category,(value,provenance) in self.sensor_summary_cards.items():
            candidates=[s for s in c.temperatures if s.sensor_id.casefold().startswith("nwinfo/"+category+"/")]
            preferred=[s for s in candidates if ("package" if category=="cpu" else "core") in s.name.casefold()]
            sensor=max(preferred or candidates,key=lambda s:s.celsius,default=None) if fresh else None
            value.setText(f"{sensor.celsius:.1f} °C" if sensor else "— °C")
            provenance.setText(sensor.name if sensor else "Немає актуальних даних")

    def _create_device_settings(self) -> None:
        page, layout = self._content(
            "Налаштування",
            "",
        )
        self.device_settings = DeviceSettingsPanel(self.controller)
        self.device_settings.setMinimumWidth(0)
        self.device_settings.setMaximumWidth(16777215)
        self.device_settings.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        layout.addWidget(self.device_settings)
        self.device_settings.detach_operational_tabs()
        self.device_settings.gpio_dialog.mount_sensor_gpio(
            self.hardware_sensor, features.LOCAL_ESP_SENSORS)
        if features.LOCAL_ESP_SENSORS:
            self.device_settings.gpio_dialog.layout().addWidget(self.hardware_sensor)
        else:
            self.hardware_sensor.setParent(self)
            self.hardware_sensor.hide()
            self.hardware_sensor.setEnabled(False)
        self.device_settings.fan_groups.setParent(self)
        self.device_settings.fan_groups.hide()
        # Board is the single visible group editor; the original dialog retains
        # the canonical validated group model for settings compatibility.
        self.fan_group_board=FanGroupBoard(self,self.device_settings.fan_groups,
            self._fan_tile_layout,self._fan_board_layout,self._fan_editor_layout)
        self.fan_group_board.refresh()
        self._fan_editor_layout.removeWidget(self.fan_group_board.editor)
        self._fan_editor_layout.removeWidget(self.fan_group_board.edit_notice)
        self._fan_editor_layout.insertWidget(2,self.fan_group_board.editor)
        self._fan_editor_layout.insertWidget(3,self.fan_group_board.edit_notice)
        self._assist_slot.addWidget(self.device_settings.assist_dialog)
        self.device_settings.assist_dialog.show()
        self._assist_slot.addStretch(1)
        self._fan_hardware_slot.insertWidget(0, self.device_settings.channel_page)
        self.device_settings.channel_page.show()
        self._argb_hardware_slot.addWidget(self.device_settings.rgb_channel_page)
        # The FAN grid is now the only visible hardware editor. Retain
        # the legacy per-channel form for protocol/backwards compatibility,
        # but do not present duplicate controls or a disclosure panel.
        self.device_settings.fan_box.setParent(self.device_settings.channel_page)
        self.device_settings.fan_box.hide()
        self.device_settings.rgb_box.setParent(self.device_settings.rgb_channel_page)
        self.device_settings.rgb_box.hide()
        self.controller.fan_box.currentIndexChanged.connect(
            self.device_settings.fan_zone.setCurrentIndex
        )
        self.zone_box.currentIndexChanged.connect(
            self.device_settings.rgb_zone.setCurrentIndex
        )
        self.device_settings.fan_zone.setCurrentIndex(
            self.controller.fan_box.currentIndex()
        )
        self.device_settings.rgb_zone.setCurrentIndex(
            self.zone_box.currentIndex()
        )
        layout.addStretch(1)
        self._add_page("esp32", page)

    def _create_service(self, calibration_box, hardware_rgb, config_files,
                        preset_row, diagnostic_row, log_box) -> None:
        calibration_toggle = self._expandable_panel(
            self._calibration_slot, "Калібрування", calibration_box)
        self._calibration_content = calibration_toggle.parentWidget()

        console = _ActiveTabPage()
        console_layout = QVBoxLayout(console)
        console_layout.setContentsMargins(0, 12, 0, 0)
        log_box.setTitle("Консоль · Serial / LAN")
        self.controller.log_text.setMaximumHeight(16777215)
        self.controller.log_text.setMinimumHeight(340)
        console_tools = QHBoxLayout()
        console_tools.addStretch(1)
        self.console_clear_button = QPushButton("Очистити")
        self.console_clear_button.clicked.connect(self.controller.log_text.clear)
        console_tools.addWidget(self.console_clear_button)
        log_box.layout().insertLayout(0, console_tools)
        console_layout.addWidget(log_box)
        console_layout.addStretch(1)

        # Preserve diagnostics and all its protocol consumers; no separate
        # diagnostic blocks in the regular console workspace.
        self.diagnostics_dialog = QDialog(self)
        self.diagnostics_dialog.setWindowTitle("Діагностика · вентилятори та зв’язок")
        self.diagnostics_dialog.resize(980, 720)
        dl = QVBoxLayout(self.diagnostics_dialog)
        self._legacy_diagnostic_commands = self._service_group(
            "Команди діагностики", diagnostic_row)
        self._legacy_diagnostic_commands.setParent(self)
        self._legacy_diagnostic_commands.hide()
        self.diagnostics = DiagnosticPanel(self.controller)
        self.diagnostics.health_observed.connect(self.observe_cooling_source)
        self.diagnostics_scroll = QScrollArea()
        self.diagnostics_scroll.setWidgetResizable(True)
        self.diagnostics_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.diagnostics_scroll.setWidget(self.diagnostics)
        dl.addWidget(self.diagnostics_scroll)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.diagnostics_dialog.reject)
        dl.addWidget(close)

        firmware = _ActiveTabPage()
        fl = QVBoxLayout(firmware)
        fl.setContentsMargins(0, 12, 0, 0)
        self.firmware_status = _label("Прошивка: версію ще не прочитано", "minor", True)
        fl.addWidget(self.firmware_status)
        self.maintenance_panel = MaintenancePanel(self.controller)
        fl.addWidget(self.maintenance_panel)
        fl.addStretch(1)

        desktop = _ActiveTabPage()
        wl = QVBoxLayout(desktop)
        wl.setContentsMargins(0, 12, 0, 0)
        self.settings_panel = DesktopSettingsPanel(self.controller)
        wl.addWidget(self.settings_panel)
        wl.addWidget(self.sensor_manager)
        readings, graphs = (page for page, _caption in self._sensor_service_pages)
        wl.addWidget(readings)
        wl.addStretch(1)

        # Old actions stay owned but are not duplicate visible editors.
        self._legacy_backup = self._service_group(
            "Імпорт / експорт конфігурації", preset_row, config_files)
        self._legacy_backup.setParent(self)
        self._legacy_backup.hide()
        self._legacy_argb = self._service_group("Параметри ARGB", hardware_rgb)
        self._legacy_argb.setParent(self)
        self._legacy_argb.hide()

        self.device_settings.merge_workspace_tabs((
            ("windows", "Windows", desktop),
            ("firmware", "Прошивка", firmware),
            ("console", "Консоль", console),
            ("charts", "Графіки", graphs),
        ))
        self.service_workspace_tabs = self.device_settings.tabs
        self.page_index["service"] = self.page_index["esp32"]
        self.page_index["logs"] = self.page_index["esp32"]

    def _create_logs(self, log_box: QGroupBox) -> None:
        page, layout = self._content(
            "Журнал та консоль",
            "Події Serial. Ручні команди призначені для діагностики.",
        )
        log_box.setTitle("Обмін із ESP32")
        self.controller.log_text.setMaximumHeight(16777215)
        self.controller.log_text.setMinimumHeight(410)
        layout.addWidget(log_box, 1)
        clear = QPushButton("Очистити журнал")
        clear.clicked.connect(self.controller.log_text.clear)
        tools = QHBoxLayout()
        tools.addWidget(clear)
        tools.addStretch(1)
        layout.addLayout(tools)
        self._add_page("logs", page)

    def show_page(self, key: str) -> None:
        if key == "pc":
            # Old callers can still reach the GPIO setup, not power actions.
            key = "esp32"
            self.device_settings.select_tab("gpio")
        elif key == "logs":
            key = "esp32"
            self.device_settings.select_tab("console")
        elif key in ("service", "sensors"):
            key = "esp32"
            self.device_settings.select_tab("windows")
        elif key == "case":
            key = "argb"
            self.argb_workspace_tabs.setCurrentIndex(0)
            self.case_layout.set_group_editor(True)
        if key not in self.page_index:
            raise KeyError(f"Unknown page: {key}")
        if key in ADVANCED_PAGES and not self.advanced_toggle.isChecked():
            self.advanced_toggle.setChecked(True)
        self.stack.setCurrentIndex(self.page_index[key])
        self._active_page = key
        self._refresh_workspace_health()
        if key=="fans":
            self._reflow_cooling_tiles()
            self._arrange_cooling_editor()
        if key=="argb":self._arrange_argb_workspace()
        self.setAccessibleDescription(f"Активний розділ: {key}")
        self.stack.widget(self.page_index[key]).verticalScrollBar().setValue(0)
        for name, button in self.nav.items():
            button.setChecked(name == key)
        self._refresh_navigation_icons()

    def open_fan(self, channel: int) -> None:
        if not self.is_channel_available(channel):
            return
        if hasattr(self,"fan_group_board"):
            self.fan_group_board.select_channel(channel)
        else:
            self.controller.fan_box.setCurrentIndex(channel - 1)
        self.fan_control_tabs.setCurrentIndex(0)
        self.show_page("fans")

    def sync_zone(self, index: int) -> None:
        if self.zone_box.currentIndex() != index and 0 <= index < 8:
            self.zone_box.blockSignals(True)
            self.zone_box.setCurrentIndex(index)
            self.zone_box.blockSignals(False)
            if hasattr(self, "device_settings"):
                self.device_settings.rgb_zone.setCurrentIndex(index)
            self._refresh_argb_zone_tiles()

    def _zone_changed(self, index: int) -> None:
        if 0 <= index < 8:
            self._refresh_argb_zone_tiles()
            if hasattr(self,'case_layout'):
                self.case_layout.set_group_editor(False)

    def _select_native_mode(self) -> None:
        key = self.scene_box.currentData() or ""
        if key.startswith("native:"):
            index = int(key.split(":", 1)[1])
            previous = self.native_effects.mode.blockSignals(True)
            self.native_effects.mode.setCurrentIndex(index)
            self.native_effects.mode.blockSignals(previous)

    def _native_effect_changed(self, index: int) -> None:
        if self._switching_argb_zone or index < 0:
            return
        if not (self.scene_box.currentData() or "").startswith("native:"):
            return
        # Native readback may replace the mode; keep the one visible picker in sync.
        key = f"native:{index}"
        target = self.scene_box.findData(key)
        if target >= 0 and target != self.scene_box.currentIndex():
            blocked = self.scene_box.blockSignals(True)
            self.scene_box.setCurrentIndex(target)
            self.scene_box.blockSignals(blocked)
            self.controller.settings.setValue(f"argb/editor/{self.zone_box.currentData()}", key)
            self._refresh_argb_draft(time.monotonic())

    def _argb_effect_changed(self) -> None:
        self._select_native_mode()
        key = self.scene_box.currentData()
        if key is not None:
            self.controller.settings.setValue(f"argb/editor/{self.zone_box.currentData()}", key)
        self._show_argb_effect_panel()
        # Changing an effect is an explicit navigation within the editor,
        # so return to the selector and the newly visible panel.
        if self.stack.currentIndex() == self.page_index.get("argb", -1):
            self.stack.currentWidget().ensureWidgetVisible(self.argb_scene_editor,0,8)

    def _show_argb_effect_panel(self) -> None:
        family = self.scene_box.currentData() or ""
        if family.startswith("native:"):
            family = "native"
        self.argb_effect_target_hint.setVisible(bool(self.argb_installed_mask) and family in self.argb_effect_panels)
        for key, panel in self.argb_effect_panels.items():
            panel.setVisible(bool(self.argb_installed_mask) and family == key)
        self.static_panel.setVisible(family=="static")
        basic=family=="static" or family.startswith("preset:")
        scoped=basic or family in ("native","sensors","audio","temperature","studio")
        for control in (self.scope_one,self.scope_all,self.argb_scene_target):
            control.setVisible(bool(scoped))
        self.argb_apply_button.setVisible(bool(basic))
        self.temperature_argb._update_buttons()
        self._refresh_argb_draft(time.monotonic())
        self._arrange_argb_workspace()
        if hasattr(self,"case_layout"):self.case_layout._preview()

    def _apply_scene(self) -> None:
        key = self.scene_box.currentData()
        if key=="static":
            if not self.is_connected or self._demo:return
            targets=self.argb_targets(self.scope_all.isChecked())
            if not targets:return
            self.controller.stop_host_argb()
            for ch in targets:
                if not self.controller.send(f"BRIGHT {ch} {self.static_brightness.value()}"):return
                if not self.controller.send(f"LED {ch} "+" ".join(map(str,self.static_color))):return
            return
        if not key or not key.startswith("preset:"):
            return
        self.controller.apply_argb_scene(
            key.removeprefix("preset:"), self.scope_all.isChecked()
        )

    def note_esp_response(self, dc_ready: bool | None = None) -> None:
        if not self.is_connected or self._demo:
            return
        if dc_ready is not None:
            self._dc_ready = dc_ready
            if not dc_ready:
                self.summary_esp.setText("DC PWM заблоковано")
            else:
                self.summary_esp.setText((self._connection_port if self._connection_port.startswith("LAN ") else f"USB · {self._connection_port}"))
        if not self._esp_replied or dc_ready is not None:
            if not self._esp_replied:
                transport = self._connection_port if self._connection_port.startswith("LAN ") else f"USB · {self._connection_port}"
                self.controller.statusBar().showMessage(
                    f"{transport} · відповідь ESP32 отримано"
                )
            self._esp_replied = True
            self._refresh_connection_text()
            self._update_cooling_health()

    def _refresh_connection_text(self) -> None:
        port = self._connection_port
        if self._demo:
            text, role = "DEMO · тестові дані", "caution"
        elif not self.is_connected:
            request = self.controller._lan_request
            if request is not None:
                text = f"LAN {request[0]} · підключення…"
            elif self.controller._reconnect_armed and self.controller._auto_connect_enabled:
                target = self.controller._lan_target
                identity = self.controller.recovery.identity
                name = f"LAN {target[0]}" if target else f"USB {identity.device}" if identity else "ESP32"
                text = f"{name} · очікуємо підключення"
            else:
                text = "ESP32 · не підключено"
            role = "caution"
        elif self._esp_replied:
            text, role = f"{port} · ESP32 відповіла", "positive"
        else:
            text, role = f"{port} · відкрито, очікуємо ESP32", "caution"
        self.connection_text.setText(text)
        self.connection_text.setProperty("role", role)
        self.connection_text.style().unpolish(self.connection_text)
        self.connection_text.style().polish(self.connection_text)
        self.sidebar_connection_hint.setText(text)

    def set_firmware_version(self, version: int, serial_version: int, fields: dict) -> None:
        identity = firmware_identity(fields)
        label = f"ESP32: {identity} · API v{version}"
        self.firmware_version_label.setText(label)
        self.firmware_version_label.setToolTip(f"{label} · Serial API {serial_version}")
        self.firmware_status.setText(
            f"{label} · Serial API {serial_version} · "
            + ("сумісна" if version >= 8 else "оновлення потрібне для налаштувань ESP32")
            + f" · DC PWM {'дозволено' if fields.get('DC_READY') == '1' else 'заблоковано'}"
            + f" · DS18B20 {'так' if fields.get('DS18B20') == '1' else 'ні'}"
        )

    def set_connected(self, connected: bool, port_name: str = "", *, demo: bool = False) -> None:
        version_text = ("ESP32: очікуємо версію" if connected and not demo
                        else "ESP32: демонстраційний режим" if demo else "ESP32: не підключено")
        self.firmware_version_label.setText(version_text)
        self.firmware_version_label.setToolTip("")
        self.firmware_status.setText(version_text)
        self.is_connected = bool(connected)
        self._connection_port = port_name
        self._demo = connected and demo
        self._esp_replied = False
        self._dc_ready = None
        self.clear_argb_preview()
        self._argb_brightness.clear()
        self._argb_readback.clear()
        self._argb_request.clear()
        self.temperature_argb.set_connected(connected)
        if connected:
            self.summary_esp.setText("Не підключено до обладнання" if demo else (port_name if port_name.startswith("LAN ") else f"USB · {port_name}"))
        else:
            self._fan_statuses.clear()
            self._cooling_sources.clear()
            self._last_fan_update.clear()
            self._expired_fan_channels.clear()
            self.summary_esp.setText("USB · —")
            self.update_pc_state("unknown")
            self.summary_mqtt.setText("Не підключено")
            self._channel_mask_known = False
            self.hardware_channel_mask = 0xFF
            self.hardware_argb_mask = 0xFF
            self.available_channel_mask = self.installed_channel_mask
            self.available_argb_mask = self.argb_installed_mask
            for labels in self.fan_cards.values():
                labels["settings_button"].setEnabled(True)
                labels["rpm"].setText("— RPM")
                labels["metrics"].setText("— %  ·  — °C")
                frame = self._fan_frames[next(ch for ch, card in self.fan_cards.items() if card is labels)]
                frame.setProperty("state", "idle")
                frame.style().unpolish(frame)
                frame.style().polish(frame)
                labels["bar"].setValue(0)
                labels["rotor"].set_rpm(0)
                labels["bar"].setProperty("state", "idle")
                labels["bar"].setToolTip("PWM: немає даних")
                labels["bar"].style().unpolish(labels["bar"])
                labels["bar"].style().polish(labels["bar"])
                labels["state"].setText("Немає даних")
                labels["state"].setProperty("role", "minor")
                labels["state"].style().unpolish(labels["state"])
                labels["state"].style().polish(labels["state"])
        self._refresh_connection_text()
        self._update_preset_availability()
        self.global_fan_profiles.refresh()
        self.global_rgb_profiles.refresh()
        self._refresh_argb_targets()
        self._refresh_argb_owner()
        self._refresh_argb_draft(time.monotonic())
        self._update_cooling_health()
        self._refresh_attention_count()
        self._reflow_fan_cards()
        for channel in self.fan_channel_buttons:
            self._refresh_fan_channel_telemetry(channel)
        self._refresh_fan_detail()
        if hasattr(self.controller, "dashboard"):
            self.controller.refresh_curve_feedback()
        self._update_pc_buttons()
        self.device_settings.set_connected(connected)
        self._apply_channel_masks()

    def _update_preset_availability(self) -> None:
        enabled = (self.is_connected and not self._demo and self._channel_mask_known
                   and self.is_channel_available(self.controller.current_fan))
        for button in self.fan_preset_buttons.values():
            button.setEnabled(enabled)
        for button in self.overview_profile_buttons.values():
            button.setEnabled(self.is_connected and not self._demo and self._channel_mask_known and bool(self.available_channel_mask))

    def _advance_fan_rotors(self) -> None:
        now = time.monotonic()
        delta = min(.1, max(0.0, now - self._rotor_last))
        self._rotor_last = now
        if not self.isVisible() or self.window().isMinimized():
            return
        if self.stack.currentIndex() == self.page_index["argb"]:
            self._refresh_argb_draft(now)
            # Motion is a labelled illustration of a recent rainbow command,
            # not live optical data; stale/unknown zones never animate.
            for ch, (_, ring) in self.argb_zone_tiles.items():
                readback = self._argb_readback.get(ch)
                request = self._argb_request.get(ch)
                known = ((readback and now-readback[1]<=ARGB_EVIDENCE_TTL)
                         or (request and now-request[1]<=request[2]))
                moving = (self.is_connected and not self._demo and self.is_argb_available(ch)
                          and known and self._argb_colors.get(ch) == ARGB_RAINBOW)
                ring.set_phase((now/3.6)%1.0 if moving else 0.0)
            return
        if not self.is_connected:
            return
        if self.stack.currentIndex() == self.page_index["fans"]:
            for ch, tile in self.fan_channel_buttons.items():
                if not tile.isVisible():
                    continue
                if self.is_channel_available(ch) and not self._fan_telemetry_stale(ch):
                    tile.rotor.advance(delta)
                elif tile.rotor.rpm:
                    tile.rotor.set_rpm(0)
            if hasattr(self,"fan_group_board"):
                for tile in self.fan_group_board.group_tiles.values():
                    if tile.isVisible():
                        tile.rotor.advance(delta)
                for ch,(row,rotor,_,_) in self.fan_group_board.reading_rows.items():
                    if row.isVisible():
                        if self.is_channel_available(ch) and not self._fan_telemetry_stale(ch):
                            rotor.advance(delta)
                        elif rotor.rpm:
                            rotor.set_rpm(0)
            if self.fan_live_rotor.isVisible():
                self.fan_live_rotor.advance(delta)
            return
        if self.stack.currentIndex() != self.page_index["overview"]:
            return
        for channel, data in self.fan_cards.items():
            rotor = data["rotor"]
            if self.is_channel_available(channel) and not self._fan_telemetry_stale(channel):
                rotor.advance(delta)
            elif rotor.rpm:
                rotor.set_rpm(0)

    def is_channel_installed(self, channel: int) -> bool:
        return isinstance(channel, int) and 1 <= channel <= 8 and bool(self.installed_channel_mask & (1 << (channel - 1)))

    def is_channel_available(self, channel: int) -> bool:
        return isinstance(channel, int) and 1 <= channel <= 8 and bool(self.available_channel_mask & (1 << (channel - 1)))

    def open_installed_channels(self) -> None:
        self._open_device_tab("channels")

    def is_argb_installed(self, channel: int) -> bool:
        return isinstance(channel,int) and 1<=channel<=8 and bool(self.argb_installed_mask & (1 << (channel-1)))

    def is_argb_available(self, channel: int) -> bool:
        return isinstance(channel,int) and 1<=channel<=8 and bool(self.available_argb_mask & (1 << (channel-1)))

    def set_installed_mask(self, mask: int) -> None:
        """Compatibility for previous combined visibility callers."""
        mask=validate_installed_mask(mask)
        self.installed_channel_mask=self.argb_installed_mask=mask
        self._save_installed_masks()

    def set_fan_installed_mask(self, mask: int) -> None:
        self.installed_channel_mask=validate_installed_mask(mask)&~self.device_settings._power_hidden["FAN"]
        self._save_installed_masks()

    def set_argb_installed_mask(self, mask: int) -> None:
        self.argb_installed_mask=validate_installed_mask(mask)&~self.device_settings._power_hidden["ARGB"]
        self._save_installed_masks()

    def _save_installed_masks(self):
        self.controller.settings.setValue(INSTALLED_KEY,self.installed_channel_mask)
        self.controller.settings.setValue(ARGB_INSTALLED_KEY,self.argb_installed_mask)
        self.controller.settings.sync()
        self._apply_channel_masks()
        if getattr(self.controller,"tray_icon",None) is not None:
            self.controller._update_tray_tooltip()

    def set_channel_mask(self, mask: int, argb_mask: int | None = None) -> None:
        """Independent FAN and ARGB availability; old firmware uses one mask."""
        argb_mask = mask if argb_mask is None else argb_mask
        if not all(isinstance(value, int) and 0 <= value <= 0xFF for value in (mask, argb_mask)):
            return
        self._channel_mask_known = True
        self.hardware_channel_mask = mask
        self.hardware_argb_mask = argb_mask
        self._apply_channel_masks()

    def _apply_channel_masks(self) -> None:
        self.available_channel_mask = self.hardware_channel_mask & self.installed_channel_mask
        self.available_argb_mask = self.hardware_argb_mask & self.argb_installed_mask
        self.device_settings.sync_installed_channels(self.installed_channel_mask, self.hardware_channel_mask, self.channel_names, self.argb_installed_mask, argb_hardware=self.hardware_argb_mask)
        active = self.available_channel_mask.bit_count()
        self.sidebar_channel_hint.setText(f"{self.installed_channel_mask.bit_count()} FAN / {self.argb_installed_mask.bit_count()} ARGB")
        self.channel_availability.setText(f"Доступно {active}/8 каналів" if self.installed_channel_mask == 255 else f"Встановлено {self.installed_channel_mask.bit_count()}/8")
        self.channel_availability.setToolTip(
            "Локально встановлені канали; доступність GPIO визначає ESP32. Приховування не змінює роботу контролера."
        )
        for channel in range(1, 9):
            installed = self.is_channel_installed(channel)
            enabled = self.is_channel_available(channel)
            rgb_installed=self.is_argb_installed(channel)
            rgb_enabled=self.is_argb_available(channel)
            self.argb_zone_tiles[channel][0].setVisible(rgb_installed)
            for combo, visible, usable in (
                (self.controller.fan_box,installed,enabled),
                (self.device_settings.fan_zone,installed,enabled),
                (self.zone_box,rgb_installed,rgb_enabled),
                (self.device_settings.rgb_zone,rgb_installed,rgb_enabled)):
                combo.view().setRowHidden(channel-1,not visible)
                combo_item=combo.model().item(channel-1)
                if combo_item is not None:
                    combo_item.setEnabled(usable)
            self._fan_frames[channel].setProperty("state", "idle" if enabled else "disabled")
            self._fan_frames[channel].setToolTip(
                f"Вентилятор {channel}" if enabled
                else f"Канал {channel} недоступний на поточній платі"
            )
            self.fan_cards[channel]["settings_button"].setEnabled(enabled)
            self.fan_channel_buttons[channel].setEnabled(enabled)
            self._refresh_fan_channel_telemetry(channel)
            self.argb_channel_buttons[channel].setEnabled(rgb_enabled)
            if not enabled:
                if not installed:
                    self._fan_statuses.pop(channel, None)
                    self._last_fan_update.pop(channel, None)
                    self._expired_fan_channels.discard(channel)
                self._cooling_sources.pop(channel, None)
                labels = self.fan_cards[channel]
                labels["rpm"].setText("— RPM")
                labels["metrics"].setText("Фізичний вихід вимкнено")
                labels["state"].setText("Недоступний")
                labels["state"].setProperty("role", "minor")
                labels["bar"].setValue(0)
                labels["rotor"].set_rpm(0)
                labels["bar"].setProperty("state", "idle")
            if not rgb_enabled:
                self.clear_argb_preview(channel)
                self._argb_brightness.pop(channel,None)
                self._argb_readback.pop(channel,None)
                self._argb_request.pop(channel,None)
            for widget in (self._fan_frames[channel], self.fan_cards[channel]["state"]):
                widget.style().unpolish(widget)
                widget.style().polish(widget)
            row = self.controller.fan_box.model().item(channel - 1)
            if row is not None:
                row.setEnabled(enabled)
            zone = self.zone_box.model().item(channel - 1)
            if zone is not None:
                zone.setEnabled(rgb_enabled)
            tile=self.argb_zone_tiles[channel][0]
            tile.setProperty("disabled",not rgb_enabled)
            for button in tile.findChildren(QPushButton):
                button.setEnabled(rgb_enabled)
            tile.style().unpolish(tile)
            tile.style().polish(tile)
        self._reflow_overview_zones()
        self._reflow_cooling_tiles()
        self._refresh_zone_previews()
        self.case_layout.set_channel_names(self.channel_names)
        self.case_layout.set_installed_masks(self.installed_channel_mask,self.argb_installed_mask)
        self.case_layout.set_mask(self.available_argb_mask)
        self.diagnostics.set_installed_mask(self.installed_channel_mask)
        # Keep fixed protocol indices. Select only a present slot after the
        # complete dashboard is attached to the controller.
        if self.installed_channel_mask and not self.is_channel_installed(self.controller.fan_box.currentData()):
            choices = self.available_channel_mask or self.installed_channel_mask
            index = next(i for i in range(8) if choices & (1 << i))
            if getattr(self.controller, "dashboard", None) is self:
                self.controller.fan_box.setCurrentIndex(index)
        # A FAN-only icon is a valid selection on the combined case map.
        # Only fall back if the selected position has neither kind installed.
        selected=self.zone_box.currentData()
        present_mask=self.installed_channel_mask|self.argb_installed_mask
        if present_mask and (selected not in range(1,9) or not present_mask&(1<<(selected-1))):
            choices=self.available_argb_mask or self.argb_installed_mask or self.available_channel_mask or present_mask
            self.sync_zone(next(i for i in range(8) if choices & (1 << i)))
        present=bool(self.installed_channel_mask)
        self.fan_history_panel.setVisible(present)
        if hasattr(self,"fan_group_board"):
            self.fan_group_board.refresh()
        else:self.fan_curve_editor.setVisible(present)
        self._refresh_argb_zone_tiles()
        self._refresh_lighting_context()
        self._update_cooling_health()
        self._refresh_attention_count()
        self._reflow_fan_cards()
        self._refresh_fan_detail()
        if getattr(self.controller, "dashboard", None) is self:
            self.controller.refresh_curve_feedback()

    def set_sensor_count(self, count: int, available: bool = True, metric_count: int = 0) -> None:
        self.summary_temp.setText(
            f"{count} температур · {metric_count} інших" if count else
            f"0 температур · {metric_count} інших" if available else "Датчики недоступні"
        )
        self._refresh_overview_metrics()
        self._refresh_sensor_summary_cards()

    def set_bridge_state(self, enabled: bool, frames: int = 0) -> None:
        if enabled:
            self.clear_argb_preview()
            self.summary_rgb.setText(f"E1.31 · {frames} кадрів")
        else:
            self.summary_rgb.setText("Міст вимкнений")

    def set_mqtt_state(self, response: str) -> None:
        tokens = dict(
            item.split("=", 1) for item in response.split()
            if "=" in item
        )
        enabled = tokens.get("ENABLED") == "1"
        online = tokens.get("CONNECTED") == "1"
        self.summary_mqtt.setText(
            "Підключено" if online else "Налаштовано" if enabled else "Вимкнено"
        )

    def update_fan(self, channel: int, status: FanStatus) -> None:
        labels = self.fan_cards.get(channel)
        if labels is None:
            return
        if not self.is_channel_available(channel):
            return
        self.note_esp_response()
        self._fan_statuses[channel] = status
        if not status.fresh:
            self._cooling_sources.pop(channel, None)
        self._last_fan_update[channel] = time.monotonic()
        self._expired_fan_channels.discard(channel)
        self._refresh_fan_channel_telemetry(channel)
        self._fan_frames[channel].setToolTip(
            f"FAN {channel:02d} · {status.pwm}% PWM · "
            + (f"{status.rpm} RPM" if status.rpm_feedback else "TACH недоступний")
        )
        labels["rpm"].setText(
            f"{status.rpm:,} RPM".replace(",", " ") if status.rpm_feedback else "— RPM"
        )
        labels["rotor"].set_rpm(
            status.rpm if status.rpm_feedback and not status.fault else 0
        )
        temp = f"{status.deci_c / 10:.1f} °C" if status.fresh else "— °C"
        labels["metrics"].setText(f"PWM {status.pwm:3d}%  ·  {temp}")
        bar = labels["bar"]
        bar.setValue(max(0, min(100, int(status.pwm))))
        bar.setToolTip(f"PWM вентилятора {channel}: {status.pwm}%")
        bar.setAccessibleDescription(
            f"Канал {channel}, PWM {status.pwm} відсотків, "
            + ("аварія" if status.fault else "захист" if not status.fresh else "норма")
        )
        bar_state = "critical" if status.fault else "warning" if not status.fresh else "normal"
        if bar.property("state") != bar_state:
            bar.setProperty("state", bar_state)
            bar.style().unpolish(bar)
            bar.style().polish(bar)
        frame = self._fan_frames[channel]
        if frame.property("state") != bar_state:
            frame.setProperty("state", bar_state)
            frame.style().unpolish(frame)
            frame.style().polish(frame)
        if status.fault:
            labels["state"].setText("Аварія")
            labels["state"].setProperty("role", "negative")
        elif not status.fresh:
            labels["state"].setText("Захист")
            labels["state"].setProperty("role", "caution")
        else:
            labels["state"].setText("Авто" if status.mode.lower() == "auto" else "Вручну")
            labels["state"].setProperty("role", "positive")
        state = labels["state"]
        state.style().unpolish(state)
        state.style().polish(state)
        self._update_cooling_health()
        self._refresh_attention_count()
        if self._attention_only:
            self._reflow_fan_cards()
        if channel == self.controller.fan_box.currentData():
            self._refresh_fan_detail()

    def set_fan_source(self, channel: int, source_name: str) -> None:
        labels = self.fan_cards.get(channel)
        if labels:
            labels["source"].setText(f"Джерело: {source_name}")
            labels["source"].setToolTip(source_name)
            self._fan_frames[channel].setToolTip(
                f"Вентилятор {channel} · {source_name}"
            )
            if channel == self.controller.current_fan:
                self.controller.refresh_curve_feedback()

    def update_pc_state(self, status: str) -> None:
        if not features.PC_POWER:
            return
        self.pc_state_updated_at = time.monotonic()
        tokens = status.lower().split()
        self.current_pc_state = tokens[0] if tokens else "unknown"
        self.current_pc_busy = "busy=1" in tokens
        name = {
            "on": "Комп'ютер увімкнений",
            "off": "Комп'ютер вимкнений",
            "unknown": "Стан невідомий",
            "disabled": "Функцію вимкнено",
        }.get(self.current_pc_state, "Стан невідомий")
        self.controller.pc_power_status.setText(name + (" · натискання" if self.current_pc_busy else ""))
        self.summary_pc.setText(name)
        self._update_pc_buttons()

    def _update_pc_buttons(self) -> None:
        for action, button in self.pc_buttons.items():
            allowed = self.is_connected and not self._demo and not self.current_pc_busy and (
                time.monotonic() - self.pc_state_updated_at <= 10
            ) and (
                (action == "on" and self.current_pc_state == "off") or
                (action in ("off", "force") and self.current_pc_state == "on")
            )
            button.setEnabled(allowed)
        if hasattr(self, "pc_refresh_button"):
            self.pc_refresh_button.setEnabled(self.is_connected)
