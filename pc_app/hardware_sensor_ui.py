"""Local ESP32-S3 DS18B20 and NTC temperature inputs."""
from __future__ import annotations
import re
import time
from collections import deque
import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QSpinBox,
    QMessageBox, QPushButton, QTabWidget, QVBoxLayout, QWidget,
)


try:
    from .responsive_layout import ResponsiveCardPair
except ImportError:
    from responsive_layout import ResponsiveCardPair


_UNCHECKED = "Не опитано — підключіть ESP32-S3 і перевірте підтримку локальних датчиків."


class HardwareSensorPanel(QGroupBox):
    support_changed = Signal(bool)
    probes_changed = Signal()
    gpio_pin_confirmed = Signal(str, int)

    def __init__(self, controller):
        super().__init__("Датчики ESP32-S3 · DS18B20 / NTC")
        self.controller = controller
        self.available = False
        self.probes: dict[str, str] = {}
        self._pending_probes: dict[str, str] = {}
        self._pending_samples: dict[str, tuple[str, float]] = {}
        self._history = {}
        self._curves = {}
        layout = QVBoxLayout(self)
        self.status = QLabel(_UNCHECKED)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        query = QPushButton("Перевірити датчик")
        query.clicked.connect(self.refresh)
        actions.addWidget(query)
        self.rescan = QPushButton("Сканувати датчики")
        self.rescan.clicked.connect(self.scan)
        self.rescan.hide()
        actions.addWidget(self.rescan)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.readings = QLabel()
        self.readings.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.readings.setWordWrap(True)
        self.readings.hide()
        layout.addWidget(self.readings)
        hint = QLabel("Призначення: Охолодження → вибраний FAN → Джерело температури.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.ds_supported = False
        self.ds_pending = None
        self.ds_confirmed = None
        self._ds_timer = QTimer(self)
        self._ds_timer.setSingleShot(True)
        self._ds_timer.timeout.connect(self._ds_timeout)
        self.ds_box = QWidget()
        ds_form = QFormLayout(self.ds_box)
        self.ds_gpio = QComboBox()
        self.ds_gpio.addItem("Вимкнено", 0)
        self.ds_gpio.setEnabled(False)
        ds_form.addRow("GPIO · 1-Wire:", self.ds_gpio)
        ds_note = QLabel(
            "DQ → вибраний GPIO; підтягування 4,7 кОм до 3,3 В. "
            "VDD → 3,3 В, GND → GND. До 8 локальних датчиків загалом. "
            "Перевір додаткові з'єднання плати (зокрема LED на GPIO38)."
        )
        ds_note.setWordWrap(True)
        ds_form.addRow(ds_note)
        ds_actions = QHBoxLayout()
        self.ds_save = QPushButton("Зберегти GPIO")
        self.ds_save.clicked.connect(self.save_ds)
        self.ds_save.setEnabled(False)
        ds_actions.addWidget(self.ds_save)
        self.ds_read = QPushButton("Прочитати GPIO")
        self.ds_read.clicked.connect(lambda: self.controller.send("DS18B20?"))
        self.ds_read.setEnabled(False)
        ds_actions.addWidget(self.ds_read)
        ds_actions.addStretch()
        ds_form.addRow(ds_actions)
        self.ds_status = QLabel("Вибір GPIO потребує оновленої прошивки ESP32.")
        self.ds_status.setWordWrap(True)
        ds_form.addRow(self.ds_status)
        self.tabs.addTab(self.ds_box, "DS18B20 · цифрові")

        self.ntc_supported = False
        self.ntc_pending = None
        self.ntc_box = QWidget()
        form = QFormLayout(self.ntc_box)
        self.ntc_gpio = QComboBox()
        self.ntc_gpio.addItem("Вимкнено", 0)
        for gpio in range(1, 19):
            if gpio != 3:
                self.ntc_gpio.addItem(f"GPIO{gpio} · ADC{'1' if gpio <= 10 else '2'}", gpio)
        form.addRow("GPIO:", self.ntc_gpio)
        self.ntc_fields = []
        for title, minimum, maximum, default, suffix in (
            ("R25", 100, 1000000, 10000, " Ом"),
            ("Beta", 1000, 10000, 3950, " K"),
            ("Резистор дільника", 100, 1000000, 10000, " Ом"),
            ("Напруга дільника", 1800, 3300, 3300, " мВ"),
        ):
            field = QSpinBox()
            field.setRange(minimum, maximum)
            field.setValue(default)
            field.setSuffix(suffix)
            form.addRow(title + ":", field)
            self.ntc_fields.append(field)
        wiring = QLabel(
            "Схема: VCC → резистор → ADC → NTC → GND. ADC1 бажаний; "
            "ADC2 може втрачати виміри при Wi-Fi. Перевір вимоги ESP32-S3 "
            "до напруги ADC під час RESET перед підключенням дільника."
        )
        wiring.setWordWrap(True)
        form.addRow(wiring)
        self.ntc_save = QPushButton("Зберегти NTC в ESP32")
        self.ntc_save.clicked.connect(self.save_ntc)
        self.ntc_read = QPushButton("Прочитати NTC")
        self.ntc_read.clicked.connect(lambda: self.controller.send("NTC?"))
        self.ntc_save.setEnabled(False)
        self.ntc_read.setEnabled(False)
        ntc_actions = QHBoxLayout()
        ntc_actions.addWidget(self.ntc_save)
        ntc_actions.addWidget(self.ntc_read)
        ntc_actions.addStretch()
        form.addRow(ntc_actions)
        self.ntc_status = QLabel("Очікуємо підтримку NTC")
        self.ntc_status.setWordWrap(True)
        form.addRow(self.ntc_status)
        self.ntc_tab = self.tabs.addTab(self.ntc_box, "NTC · аналоговий")
        self.tabs.setTabVisible(self.ntc_tab, False)
        self.graph_box = QWidget()
        graph_layout = QVBoxLayout(self.graph_box)
        graph_hint = QLabel("Температура локальних датчиків · останні 5 хв · прогалини = немає достовірних даних")
        graph_hint.setWordWrap(True)
        graph_layout.addWidget(graph_hint)
        self.graph = pg.PlotWidget()
        self.graph.setMinimumHeight(210)
        palette = self.palette()
        self.graph.setBackground(palette.color(QPalette.ColorRole.Base))
        for axis in ("left", "bottom"):
            self.graph.getAxis(axis).setTextPen(palette.color(QPalette.ColorRole.Text))
        self.graph.setLabel("left", "Температура", units="°C")
        self.graph.setLabel("bottom", "Час до останнього опитування", units="с")
        self.graph.showGrid(x=True, y=True, alpha=0.2)
        self.graph.setXRange(-300, 0, padding=0)
        self.graph.addLegend()
        graph_layout.addWidget(self.graph)
        self.tabs.addTab(self.graph_box, "Графіки")

    def take_gpio_cards(self, enabled: bool) -> QGroupBox:
        """Move the original DS18B20/NTC editors into the GPIO workspace."""
        if hasattr(self, "gpio_card"):
            return self.gpio_card
        self.gpio_card = QGroupBox("Датчики температури · GPIO")
        root = QVBoxLayout(self.gpio_card)
        self.ds_card = QGroupBox("DS18B20 · 1-Wire")
        self.ntc_card = QGroupBox("NTC · ADC")
        for card, box in ((self.ds_card,self.ds_box),(self.ntc_card,self.ntc_box)):
            self.tabs.removeTab(self.tabs.indexOf(box))
            target = QVBoxLayout(card)
            target.addWidget(box)
            box.show()
        root.addWidget(ResponsiveCardPair(self.ds_card,self.ntc_card))
        self.ntc_card.setEnabled(enabled and self.ntc_supported)
        if not enabled:
            note = QLabel("Локальні датчики вимкнено в поточній конфігурації проєкту.")
            note.setWordWrap(True)
            root.insertWidget(0,note)
            self.gpio_card.setEnabled(False)
        return self.gpio_card

    def present_disabled_cards(self) -> None:
        """Present the real dormant inputs without the active discovery UI."""
        if hasattr(self, "disabled_cards"):
            return
        self.setTitle("Локальні датчики · вимкнено в main")
        root = self.layout()
        self.ds_card = QGroupBox("DS18B20 · 1-Wire")
        self.ntc_card = QGroupBox("NTC · ADC")
        # Reparent the original editors; their validated ranges and signals
        # remain available in the enabled-peripheral build.
        for card, box in ((self.ds_card,self.ds_box),(self.ntc_card,self.ntc_box)):
            self.tabs.removeTab(self.tabs.indexOf(box))
            target=QVBoxLayout(card)
            target.addWidget(box)
            box.show()
            form=box.layout()
            # Only the GPIO and parameter fields are needed in this
            # disabled workspace; other actions and notes stay dormant.
            keep={self.ds_gpio} if box is self.ds_box else {self.ntc_gpio,*self.ntc_fields}
            for row in range(form.rowCount()-1,-1,-1):
                item=form.itemAt(row,QFormLayout.ItemRole.FieldRole)
                field=item.widget() if item is not None else None
                if field not in keep:
                    form.setRowVisible(row,False)
        for index in range(root.count()):
            item=root.itemAt(index)
            if item.widget() is not None:
                item.widget().hide()
            elif item.layout() is not None:
                for sub in range(item.layout().count()):
                    widget=item.layout().itemAt(sub).widget()
                    if widget is not None:widget.hide()
        self.disabled_cards=ResponsiveCardPair(self.ds_card,self.ntc_card)
        root.addWidget(self.disabled_cards)
        self.disabled_cards.show()
        self.setEnabled(False)

    def set_ds_supported(self, supported: bool, legacy_enabled: bool = False) -> None:
        if self.ds_supported == supported:
            if not supported and legacy_enabled:
                self.ds_status.setText("DS18B20 активний; GPIO задано в старій прошивці.")
            return
        self.ds_supported = supported
        self.ds_confirmed = self.ds_pending = None
        self._ds_timer.stop()
        self.ds_gpio.setEnabled(False)
        self.ds_save.setEnabled(False)
        self.ds_read.setEnabled(supported)
        self.ds_status.setText("Очікуємо карту вільних GPIO від ESP32…" if supported
                               else "Вибір GPIO потребує оновленої прошивки ESP32.")
        if supported:
            self.controller.send("DS18B20?")

    def _ds_timeout(self) -> None:
        self.ds_pending = None
        self.ds_status.setText("Немає підтвердження ESP32 — прочитай GPIO ще раз.")
        self.ds_save.setEnabled(self.ds_supported and self.ds_confirmed is not None)

    def save_ds(self) -> None:
        pin = self.ds_gpio.currentData()
        if not self.ds_supported or self.ds_pending is not None or pin is None:
            return
        if QMessageBox.question(
            self, "Зберегти GPIO DS18B20",
            "Переконайся, що GPIO фізично вільний, а DQ підтягнутий до 3,3 В. "
            "Змінити GPIO та повторно просканувати датчики?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        if self.controller.send(f"DS18B20 {pin}"):
            self.ds_pending = pin
            self.ds_save.setEnabled(False)
            self.ds_status.setText("Очікуємо підтвердження ESP32…")
            self._ds_timer.start(5000)

    @staticmethod
    def _fill_gpio(combo, pins, selected, adc=False) -> None:
        combo.clear()
        for pin in sorted(set(pins)):
            label = "Вимкнено" if pin == 0 else f"GPIO{pin}"
            if adc and pin:
                label += f" · ADC{'1' if pin <= 10 else '2'}"
            combo.addItem(label, pin)
        combo.setCurrentIndex(combo.findData(selected))
        if combo.currentIndex() < 0:
            combo.setCurrentIndex(combo.findData(0))

    def handle_ds_line(self, line: str) -> bool:
        if line == "OK DS18B20_SAVED":
            if self.ds_supported:
                self.controller.send("DS18B20?")
                self.controller.send("HTEMP?")
                self.controller.send("HTLIST?")
            return True
        if line.startswith("ERR DS18B20"):
            self._ds_timer.stop()
            self.ds_pending = None
            self.ds_status.setText("ESP32 відхилив GPIO: " + line)
            self.ds_save.setEnabled(self.ds_supported and self.ds_confirmed is not None)
            return True
        if not line.startswith("DS18B20 "):
            return False
        try:
            fields = dict(x.split("=", 1) for x in line.split()[1:])
            pin = int(fields["PIN"])
            allowed = [int(x) for x in fields["PINS"].split(",")]
            adc = [int(x) for x in fields["ADC"].split(",")]
            if pin not in allowed or 0 not in allowed or 0 not in adc:
                return True
            if any(not 0 <= p <= 48 for p in allowed) or any(not 0 <= p <= 18 for p in adc):
                return True
        except (KeyError, ValueError):
            return True
        if not self.ds_supported:
            return True
        # Only a matching readback confirms a pending write. Keep the draft
        # while waiting, even if another delayed query reports the old pin.
        pending = self.ds_pending
        selected = pending if pending is not None else pin
        self._fill_gpio(self.ds_gpio, allowed, selected)
        self._fill_gpio(self.ntc_gpio, adc, self.ntc_gpio.currentData(), adc=True)
        self.ds_confirmed = pin
        self.gpio_pin_confirmed.emit("DS18B20", pin)
        self.ds_gpio.setEnabled(True)
        if pending is not None and pin != pending:
            return True
        self.ds_pending = None
        self._ds_timer.stop()
        self.ds_save.setEnabled(True)
        label = f"GPIO{pin} · 1-Wire активний" if pin else "Вимкнено"
        self.ds_status.setText(label + " · підтверджено ESP32")
        if len(allowed) == 1:
            self.ds_status.setText("Немає вільних дозволених GPIO. " + self.ds_status.text())
        return True

    def set_ntc_supported(self, supported: bool) -> None:
        if self.ntc_supported == supported:
            return
        self.ntc_supported = supported
        if hasattr(self, "gpio_card"):
            self.ntc_card.setEnabled(supported)
        else:
            self.tabs.setTabVisible(self.ntc_tab, supported)
        self.ntc_read.setEnabled(supported)
        self.ntc_save.setEnabled(False)
        self.ntc_pending = None
        self.support_changed.emit(self.available or self.ntc_supported)
        if supported:
            self.controller.send("NTC?")

    def save_ntc(self) -> None:
        if not self.ntc_supported or self.ntc_pending is not None:
            return
        values = (self.ntc_gpio.currentData(), *(field.value() for field in self.ntc_fields))
        if QMessageBox.question(
            self, "Зберегти NTC",
            "Підтвердь, що GPIO вільний, дільник відповідає схемі й перевірено запуск ESP32. "
            "Зберегти налаштування датчика?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        if self.controller.send("NTC " + " ".join(map(str, values))):
            self.ntc_pending = values
            self.ntc_save.setEnabled(False)
            self.ntc_status.setText("Очікуємо підтвердження ESP32")

    def handle_ntc_line(self, line: str) -> bool:
        if line == "OK NTC_SAVED":
            if self.ntc_supported:
                self.controller.send("NTC?")
                self.refresh()
            return True
        if line.startswith("ERR NTC"):
            self.ntc_pending = None
            self.ntc_status.setText("ESP32 відхилив NTC: " + line)
            self.ntc_save.setEnabled(self.ntc_supported)
            return True
        if not line.startswith("NTC "):
            return False
        try:
            fields = dict(x.split("=", 1) for x in line.split()[1:])
            values = tuple(int(fields[k]) for k in ("PIN", "R25", "BETA", "RPULL", "MV"))
        except (KeyError, ValueError):
            return True
        if not self.ntc_supported or self.ntc_gpio.findData(values[0]) < 0:
            return True
        self.ntc_gpio.setCurrentIndex(self.ntc_gpio.findData(values[0]))
        self.gpio_pin_confirmed.emit("NTC", values[0])
        for field, value in zip(self.ntc_fields, values[1:]):
            field.setValue(value)
        expected, self.ntc_pending = self.ntc_pending, None
        self.ntc_status.setText(
            "Підтверджено ESP32" if expected is None or expected == values
            else "Налаштування не підтверджені — перевір значення"
        )
        self.ntc_save.setEnabled(True)
        return True

    def _set_available(self, available: bool) -> None:
        if self.available == available:
            return
        self.available = available
        self.rescan.setVisible(available)
        self.readings.setVisible(available and bool(self.probes))
        self.support_changed.emit(available)

    def reset_status(self) -> None:
        self.set_ntc_supported(False)
        self.set_ds_supported(False)
        self._fill_gpio(self.ds_gpio, [0], 0)
        self._fill_gpio(self.ntc_gpio, [0, *[gpio for gpio in range(1, 19) if gpio != 3]], 0, adc=True)
        self.ds_status.setText("Вибір GPIO потребує оновленої прошивки ESP32.")
        self._set_available(False)
        self.probes.clear()
        self._pending_probes.clear()
        self._pending_samples.clear()
        self._history.clear()
        for curve in self._curves.values():
            self.graph.removeItem(curve)
        self._curves.clear()
        self.readings.clear()
        self.probes_changed.emit()
        self.status.setText(_UNCHECKED)

    def refresh(self) -> None:
        self.controller.send("HTEMP?")
        self.controller.send("HTLIST?")
        if self.ds_supported:
            self.controller.send("DS18B20?")

    def scan(self) -> None:
        if self.available:
            self.controller.send("HTSCAN")
            self.refresh()

    def _update_graph(self) -> None:
        now = time.monotonic()
        for rom in set(self._history) | set(self._pending_samples):
            sample = self._pending_samples.get(rom)
            if rom not in self._history:
                self._history[rom] = deque(maxlen=600)
                name = sample[0]
                color = pg.intColor(sum(ord(ch) for ch in rom) % 12, hues=12)
                self._curves[rom] = self.graph.plot(
                    name=f"{name} · {rom[-6:]}", pen=pg.mkPen(color, width=2),
                    symbol="o", symbolSize=3, symbolPen=None, symbolBrush=color,
                )
            history = self._history[rom]
            history.append((now, sample[1] if sample else float("nan")))
            while history and now - history[0][0] > 300:
                history.popleft()
            # Do not retain a permanently missing sensor forever.
            if rom not in self._pending_samples and not any(v == v for _, v in history):
                self.graph.removeItem(self._curves.pop(rom))
                del self._history[rom]
                continue
            self._curves[rom].setData(
                [t - now for t, _ in history], [v for _, v in history], connect="finite")
        self.graph.setXRange(-300, 0, padding=0)
        self._pending_samples.clear()

    def handle_sensor_line(self, text: str) -> None:
        if text.startswith("HTSENSOR_END"):
            self._update_graph()
            self.probes = self._pending_probes
            self._pending_probes = {}
            self.readings.setText("\n".join(self.probes.values()))
            self.readings.setVisible(self.available and bool(self.probes))
            self.probes_changed.emit()
            return
        match = re.match(r"^\d+ ROM=([0-9A-Fa-f]{16}) VALID=([01])", text.strip())
        if not match:
            return
        rom = match.group(1).upper()
        fields = dict(x.split("=", 1) for x in text.split() if "=" in x)
        reading = "немає свіжого значення"
        value = float("nan")
        if match.group(2) == "1":
            try:
                value = int(fields["TEMP"]) / 10
                if not 0 <= value <= 125:
                    value = float("nan")
                else:
                    reading = f"{value:.1f} °C"
            except (KeyError, ValueError):
                pass
        name = "NTC" if fields.get("KIND") == "NTC" else "DS18B20"
        self._pending_probes[rom] = f"{name} · {rom} · {reading}"
        self._pending_samples[rom] = (name, value)

    def handle_status(self, text: str) -> None:
        flags = dict(x.split("=", 1) for x in text.split() if "=" in x)
        self._set_available(flags.get("ENABLED") == "1")
        if flags.get("ENABLED") == "0":
            self.status.setText("Локальні датчики не активовані — налаштуй DS18B20 або NTC.")
        elif not self.available:
            self.status.setText("Не вдалося перевірити підтримку локальних датчиків.")
        elif flags.get("VALID") != "1":
            self.status.setText("Локальний датчик відсутній або показання недійсні")
        else:
            try:
                temp = int(flags["TEMP"]) / 10
            except (KeyError, ValueError):
                self.status.setText("Некоректна відповідь датчика")
                return
            self.status.setText(f"Локальний датчик: {temp:.1f} °C · свіжий вимір")


class FanTemperatureSourceDialog(QDialog):
    def __init__(self, sensor: HardwareSensorPanel, parent: QWidget):
        super().__init__(parent)
        self.sensor = sensor
        self.channel: int | None = None
        self._mapped_rom: str | None = None
        self._draft_mode: str | None = None
        self._draft_rom: str | None = None
        self._pending_mode: str | None = None
        self._pending_rom: str | None = None
        layout = QVBoxLayout(self)
        note = QLabel(
            "Налаштування основної кривої ESP32. Датчик Windows вибирається окремо; "
            "друга крива (DUAL) не змінюється.\n"
            "Основний локальний датчик працює без Windows; резервний — після 6 с без даних ПК."
        )
        note.setWordWrap(True)
        note.setMinimumWidth(410)
        note.setMinimumHeight(note.heightForWidth(note.minimumWidth()))
        layout.addWidget(note)
        self.mode = QComboBox()
        self.mode.setPlaceholderText("Очікуємо режим з ESP32…")
        self.mode.setAccessibleName("Джерело температури для основної кривої")
        self.mode.addItem("Температура Windows", "PC")
        self.mode.addItem("DS18B20 / NTC · основне джерело", "LOCAL")
        self.mode.addItem("DS18B20 / NTC · резервне джерело", "BACKUP")
        layout.addWidget(self.mode)
        self.save_mode = QPushButton("Зберегти джерело в ESP32")
        self.save_mode.clicked.connect(self._apply_mode)
        layout.addWidget(self.save_mode, alignment=Qt.AlignmentFlag.AlignLeft)

        self.mapping = QGroupBox("Прив’язка локального датчика")
        mapping_layout = QVBoxLayout(self.mapping)
        self.probe_box = QComboBox()
        self.probe_box.setPlaceholderText("Очікуємо прив’язку з ESP32…")
        self.probe_box.setAccessibleName("ID локального датчика")
        mapping_layout.addWidget(self.probe_box)
        self.save_map = QPushButton("Зберегти прив’язку в ESP32")
        self.save_map.clicked.connect(self._apply_map)
        mapping_layout.addWidget(self.save_map, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.mapping)
        footer = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        footer.button(QDialogButtonBox.StandardButton.Close).setText("Закрити")
        footer.rejected.connect(self.reject)
        layout.addWidget(footer)
        self.mode.currentIndexChanged.connect(self._update_controls)
        self.mode.activated.connect(self._edit_mode)
        self.probe_box.activated.connect(self._edit_rom)
        self.sensor.probes_changed.connect(self._populate_probe_box)
        self.sensor.support_changed.connect(lambda _available: self._update_controls())
        self.finished.connect(self._clear)
        self.resize(450, self.sizeHint().height())
        self._clear()

    def _clear(self) -> None:
        self.channel = None
        self._mapped_rom = None
        self._draft_mode = self._draft_rom = None
        self._pending_mode = self._pending_rom = None
        self.mode.setCurrentIndex(-1)
        self._populate_probe_box()

    def open_for_channel(self, channel: int) -> None:
        self.channel = channel
        self.setWindowTitle(f"Джерело температури · FAN {channel:02d}")
        self.open()
        self.sensor.controller.send(f"HTMODE? {channel}")
        self.sensor.controller.send(f"HTMAP? {channel}")

    def _edit_mode(self) -> None:
        self._draft_mode = self.mode.currentData()
        self._pending_mode = None

    def _edit_rom(self) -> None:
        self._draft_rom = self.probe_box.currentData()
        self._pending_rom = None

    def _update_controls(self) -> None:
        has_mode = self.mode.currentIndex() >= 0
        self.mode.setEnabled(has_mode)
        self.save_mode.setEnabled(has_mode and (self.sensor.available or self.mode.currentData() == "PC"))
        self.mapping.setVisible(self.mode.currentData() in ("LOCAL", "BACKUP"))
        self.mapping.setEnabled(self._mapped_rom is not None)

    def _populate_probe_box(self) -> None:
        self.probe_box.clear()
        self.probe_box.addItem("AUTO · лише один локальний датчик", "AUTO")
        for rom, label in sorted(self.sensor.probes.items()):
            self.probe_box.addItem(label, rom)
        for rom in (self._mapped_rom, self._draft_rom):
            if rom is not None and self.probe_box.findData(rom) < 0:
                self.probe_box.addItem(f"{rom} · датчик відсутній", rom)
        self.probe_box.setCurrentIndex(self.probe_box.findData(self._draft_rom or self._mapped_rom))
        self._update_controls()

    def _apply_mode(self) -> None:
        channel = self.channel
        mode = self.mode.currentData()
        if channel is None or mode is None or (not self.sensor.available and not (self.sensor.ntc_supported and mode == "PC")):
            return
        if mode in ("LOCAL", "BACKUP") and QMessageBox.warning(
            self, "Змінити температурне джерело",
            "Якщо крива охолодження не отримує свіжої температури, спрацьовує захисний режим. "
            "У режимі LOCAL для повністю автономної роботи відключіть DUAL. "
            "Зберегти режим в ESP32 NVS?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        if self.channel != channel or (not self.sensor.available and not (self.sensor.ntc_supported and mode == "PC")):
            return
        if self.sensor.controller.send(f"HTMODE {channel} {mode}"):
            self._pending_mode = mode
            self.sensor.controller.send(f"HTMODE? {channel}")

    def _apply_map(self) -> None:
        channel = self.channel
        address = self.probe_box.currentData()
        if (channel is None or not self.sensor.available or not address
                or self.mode.currentData() not in ("LOCAL", "BACKUP")):
            return
        if QMessageBox.question(
            self, "Призначення локального датчика",
            "Зберегти прив’язку локального датчика для цього вентилятора? "
            "AUTO працює лише з одним локальним датчиком. Вказаний ROM не підміняється іншим датчиком.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        if self.channel != channel or not self.sensor.available:
            return
        if self.sensor.controller.send(f"HTMAP {channel} {address}"):
            self._pending_rom = address
            self.sensor.controller.send(f"HTMAP? {channel}")

    def handle_mode(self, text: str) -> None:
        match = re.fullmatch(r"(\d+) (PC|LOCAL|BACKUP)", text.strip())
        if not match or int(match.group(1)) != self.channel:
            return
        mode = match.group(2)
        # Only a matching readback after Save can release the draft.
        if mode == self._pending_mode:
            self._draft_mode = self._pending_mode = None
        if self._draft_mode is None:
            self.mode.setCurrentIndex(self.mode.findData(mode))

    def handle_map(self, text: str) -> None:
        match = re.fullmatch(r"(\d+) ROM=(AUTO|[0-9A-Fa-f]{16})", text.strip())
        if not match or int(match.group(1)) != self.channel:
            return
        self._mapped_rom = match.group(2).upper()
        if self._mapped_rom == self._pending_rom:
            self._draft_rom = self._pending_rom = None
        self._populate_probe_box()
