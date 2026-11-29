"""Local ESP32-S3 DS18B20 and NTC temperature inputs."""
from __future__ import annotations
import re
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QSpinBox,
    QMessageBox, QPushButton, QVBoxLayout, QWidget,
)


_UNCHECKED = "Не опитано — підключіть ESP32-S3 і перевірте підтримку локальних датчиків."


class HardwareSensorPanel(QGroupBox):
    support_changed = Signal(bool)
    probes_changed = Signal()

    def __init__(self, controller):
        super().__init__("Датчики ESP32-S3 · DS18B20 / NTC")
        self.controller = controller
        self.available = False
        self.probes: dict[str, str] = {}
        self._pending_probes: dict[str, str] = {}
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
        self.ntc_supported = False
        self.ntc_pending = None
        self.ntc_box = QGroupBox("Терморезистор NTC · один аналоговий вхід")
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
        form.addRow(self.ntc_save, self.ntc_read)
        self.ntc_status = QLabel("Очікуємо підтримку NTC")
        self.ntc_status.setWordWrap(True)
        form.addRow(self.ntc_status)
        layout.addWidget(self.ntc_box)
        self.ntc_box.hide()

    def set_ntc_supported(self, supported: bool) -> None:
        if self.ntc_supported == supported:
            return
        self.ntc_supported = supported
        self.ntc_box.setVisible(supported)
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
        self._set_available(False)
        self.probes.clear()
        self._pending_probes.clear()
        self.readings.clear()
        self.probes_changed.emit()
        self.status.setText(_UNCHECKED)

    def refresh(self) -> None:
        self.controller.send("HTEMP?")
        self.controller.send("HTLIST?")

    def scan(self) -> None:
        if self.available:
            self.controller.send("HTSCAN")
            self.refresh()

    def handle_sensor_line(self, text: str) -> None:
        if text.startswith("HTSENSOR_END"):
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
        if match.group(2) == "1":
            try:
                reading = f"{int(fields['TEMP']) / 10:.1f} °C"
            except (KeyError, ValueError):
                pass
        name = "NTC" if fields.get("KIND") == "NTC" else "DS18B20"
        self._pending_probes[rom] = f"{name} · {rom} · {reading}"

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
