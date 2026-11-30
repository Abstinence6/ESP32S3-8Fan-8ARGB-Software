"""Interactive ESP32-S3 GPIO mapping; changes live only after reboot."""
from __future__ import annotations
from collections import deque

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

try:
    from .pinmap_config import TYPES, DEFAULTS, default_map, validate_map, allowed_for_slot, allowed_pc_pin
except ImportError:
    from pinmap_config import TYPES, DEFAULTS, default_map, validate_map, allowed_for_slot, allowed_pc_pin


class GpioSettingsDialog(QDialog):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.setWindowTitle("ESP32-S3 · GPIO PWM / TACH / ARGB")
        self.resize(800, 655)
        self.controller = controller
        self.connected = False
        self.supported = False
        self._n16r8 = False
        self._prototype = False
        self._prototype_revision = 2
        self._roles = False
        self._uart_free = False
        self._pc_defaults = (0, 0)
        self._sensor_pins: dict[str, int] = {}
        self._loaded = False
        self._loading = False
        self._dirty = False
        self._reading = False
        self._reply: dict[str, list[int]] = {}
        self._saved = default_map()
        self._expected: dict[str, list[int]] | None = None
        self._operations: deque[tuple[str, str]] = deque()
        self._waiting_ack: str | None = None
        self._verify = False
        self.reboot_required = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._timeout)
        root = QVBoxLayout(self)
        hint = QLabel(
            "ESP32 зберігає GPIO у NVS. Нове призначення набуває чинності "
            "ЛИШЕ ПІСЛЯ ПЕРЕЗАВАНТАЖЕННЯ. Підтверди фізичну розводку PWM, "
            "TACH, ARGB та апаратний fail-ON вентиляторів. Службові GPIO "
            "заблоковані, а старі винятки PSRAM/bootstrapping збережені "
            "тільки на заводських місцях. GPIO43/44 доступні лише з Native USB. "
            "GPIO43 передає UART TX під час старту; не призначай його на PWR_SW "
            "і перевір відсутність конфлікту з USB-UART та зовнішньою схемою."
        )
        hint.setWordWrap(True)
        root.addWidget(hint)
        scroller = QScrollArea()
        scroller.setWidgetResizable(True)
        holder = QWidget()
        grid = QGridLayout(holder)
        grid.addWidget(QLabel("Канал"), 0, 0)
        for col, kind in enumerate(TYPES, 1):
            grid.addWidget(QLabel(kind), 0, col)
        self.controls: dict[tuple[str, int], QComboBox] = {}
        for ch in range(1, 9):
            grid.addWidget(QLabel(str(ch)), ch, 0)
            for col, kind in enumerate(TYPES, 1):
                box = QComboBox()
                box.addItem("Не використовується", 0)
                box.model().item(0).setEnabled(False)
                for pin in range(49):
                    if allowed_for_slot(pin, kind, ch, uart_free=True):
                        suffix = (" · UART TX (boot)" if pin == 43 else
                                  " · UART RX" if pin == 44 else
                                  " · заводський ризик" if pin in (33, 34, 35, 36, 37, 46) else "")
                        box.addItem(f"GPIO{pin}{suffix}", pin)
                        if pin in (43, 44):
                            box.model().item(box.count()-1).setEnabled(False)
                box.setCurrentIndex(box.findData(DEFAULTS[kind][ch - 1]))
                box.currentIndexChanged.connect(
                    lambda _=0, k=kind, c=ch: self._channel_changed(k, c))
                grid.addWidget(box, ch, col)
                self.controls[(kind, ch)] = box
        scroller.setWidget(holder)
        scroller.setMinimumHeight(holder.sizeHint().height() + 2 * scroller.frameWidth() + 4)
        root.addWidget(scroller)
        actions = QHBoxLayout()
        self.refresh_button = QPushButton("Прочитати з ESP")
        self.refresh_button.clicked.connect(self.refresh)
        actions.addWidget(self.refresh_button)
        self.save_button = QPushButton("Зберегти GPIO в ESP")
        self.save_button.clicked.connect(self.save)
        actions.addWidget(self.save_button)
        self.factory_button = QPushButton("Заводська розкладка")
        self.factory_button.clicked.connect(self.factory)
        actions.addWidget(self.factory_button)
        root.addLayout(actions)
        self.status = QLabel("Налаштування GPIO недоступні до підключення ESP32.")
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.pc_pin_card = QGroupBox("Живлення ПК · GPIO")
        pc_form = QFormLayout(self.pc_pin_card)
        self.pc_pwr_pin = QLabel("—")
        self.pc_sense_pin = QLabel("—")
        pc_form.addRow("PWR_SW · активний вихід", self.pc_pwr_pin)
        pc_form.addRow("PLED / Sense · активний вхід", self.pc_sense_pin)
        self.pc_saved_pins = QLabel("—")
        pc_form.addRow("Збережено у NVS", self.pc_saved_pins)
        self.pc_pin_controls = []
        for i, role in enumerate(("PWR_SW · нове призначення", "PLED · нове призначення")):
            box = QComboBox()
            box.addItem("Не використовується", 0)
            for pin in range(1, 49):
                if allowed_pc_pin(pin, uart_free=True, sense=i == 1):
                    suffix = " · UART TX (boot)" if pin == 43 else " · UART RX" if pin == 44 else ""
                    box.addItem(f"GPIO{pin}{suffix}", pin)
                    if pin in (43, 44):
                        box.model().item(box.count()-1).setEnabled(False)
            box.currentIndexChanged.connect(self._changed)
            self.pc_pin_controls.append(box)
            pc_form.addRow(role, box)
        self.pc_pin_status = QLabel("Очікуємо інформацію від ESP32.")
        self.pc_pin_status.setWordWrap(True)
        pc_form.addRow(self.pc_pin_status)
        self.pc_pin_refresh = QPushButton("Прочитати конфігурацію PC Power")
        self.pc_pin_refresh.clicked.connect(lambda: self.controller.send("VERSION?"))
        self.pc_pin_refresh.setEnabled(False)
        pc_form.addRow(self.pc_pin_refresh)
        root.addWidget(self.pc_pin_card)
        self._update_buttons()

    def mount_sensor_gpio(self, sensor, enabled: bool) -> None:
        self.layout().addWidget(sensor.take_gpio_cards(enabled))
        if enabled:
            sensor.gpio_pin_confirmed.connect(self._observe_sensor_pin)

    def _observe_sensor_pin(self, role: str, pin: int) -> None:
        """Only verified ESP32 sensor readback owns a GPIO, never UI drafts."""
        if not self.connected or role not in ("DS18B20", "NTC"):
            return
        if pin:
            self._sensor_pins[role] = pin
        else:
            self._sensor_pins.pop(role, None)
        self._update_buttons()

    def set_pc_pin_info(self, fields=None) -> None:
        """Display applied assignments from VERSION, not the saved/draft map."""
        fields = fields or {}
        for key, label in (("PC_PWR_GPIO",self.pc_pwr_pin),
                           ("PC_SENSE_GPIO",self.pc_sense_pin)):
            try:
                pin = int(fields[key])
                label.setText(f"GPIO{pin}" if 1 <= pin <= 48 else "Не призначено")
            except (ValueError, KeyError, TypeError):
                label.setText("—")
        capability = fields.get("PC_POWER")
        if capability == "1":
            detail = "PC Power підтримується прошивкою. Підтвердь фактичну розводку та стан ПК."
        elif capability == "0":
            detail = "PC Power вимкнено в прошивці."
        elif fields:
            detail = "Поточна прошивка не повідомляє призначення GPIO PC Power."
        else:
            detail = "Очікуємо інформацію від ESP32."
        if fields.get("GPIO_ROLE_NVS") == "1":
            detail += " Вибери вільні GPIO, збережи карту. Застосування після reboot."
            if fields.get("GPIO_UART_FREE") == "1":
                detail += " GPIO38/43/44 доступні, якщо не зайняті. GPIO43 заборонений для PWR_SW."
        else:
            detail += " У старій прошивці PWR_SW / Sense задаються під час компіляції."
        self.pc_pin_status.setText(detail)

    def _busy(self) -> bool:
        return self._reading or self._waiting_ack is not None or self._verify

    def _update_buttons(self) -> None:
        ready = self.connected and self.supported and not self._busy()
        self.refresh_button.setEnabled(ready)
        self.save_button.setEnabled(ready and self._loaded and self._dirty)
        self.factory_button.setEnabled(ready and self._loaded)
        for box in self.controls.values():
            box.setEnabled(ready and self._loaded)
        for box in self.pc_pin_controls:
            box.setEnabled(ready and self._loaded and self._roles)
        if self._roles and self._loaded:
            self._refresh_pc_candidates()

    def _refresh_pc_candidates(self):
        taken = {box.currentData() for box in self.controls.values()}
        # The selected pin stays visible if a conflicting draft is made,
        # but the user cannot select other occupied pins.
        for i, box in enumerate(self.pc_pin_controls):
            other = self.pc_pin_controls[1 - i].currentData()
            for index in range(box.count()):
                pin = box.itemData(index)
                sensor_owner = next((role for role, used in self._sensor_pins.items()
                                     if used == pin), None)
                usable = not sensor_owner and allowed_pc_pin(pin, self._pc_defaults[i], uart_free=self._uart_free, sense=i == 1) and (
                    not pin or pin == box.currentData() or
                    (pin not in taken and pin != other))
                item = box.model().item(index)
                item.setEnabled(usable)
                item.setToolTip(f"Зайнято: {sensor_owner}" if sensor_owner else "")

    def set_connected(self, value: bool) -> None:
        self.connected = bool(value)
        self.pc_pin_refresh.setEnabled(self.connected)
        if not value:
            self.set_pc_pin_info()
            self._sensor_pins.clear()
            self.pc_saved_pins.setText("—")
            self._timer.stop()
            self._reading = False
            self._waiting_ack = None
            self._operations.clear()
            self._verify = False
            self._loaded = False
            self.supported = False
            self._n16r8 = False
            self._prototype = False
            self._prototype_revision = 2
            self._roles = False
            self._uart_free = False
            self._pc_defaults = (0, 0)
            self._dirty = False
            self.status.setText("ESP32 відключено — GPIO залишились у NVS.")
        self._update_buttons()

    def set_supported(self, value: bool, *, n16r8: bool = False, prototype: bool = False,
                      prototype_revision: int = 2, roles: bool = False, pc_defaults=(0, 0),
                      uart_free: bool = False) -> None:
        self.supported = bool(value)
        self._roles = bool(roles)
        self._uart_free = bool(value and uart_free)
        if not self._roles:
            self.pc_saved_pins.setText("—")
        self._pc_defaults = tuple(pc_defaults)
        for role, (box, default) in enumerate(zip(self.pc_pin_controls, self._pc_defaults)):
            if default and box.findData(default) < 0:
                box.addItem(f"GPIO{default} · заводський", default)
            for i in range(box.count()):
                box.model().item(i).setEnabled(allowed_pc_pin(box.itemData(i), default, uart_free=self._uart_free, sense=role == 1))
        self._n16r8 = bool(n16r8)
        self._prototype = bool(prototype)
        self._prototype_revision = prototype_revision
        for (kind, ch), box in self.controls.items():
            for i in range(box.count()):
                box.model().item(i).setEnabled(allowed_for_slot(box.itemData(i), kind, ch, prototype=self._prototype, roles=self._roles, uart_free=self._uart_free))
        self.setWindowTitle(f"ESP32-S3 · GPIO · макет N16R8 R{self._prototype_revision}" if self._prototype else "ESP32-S3 · GPIO PWM / TACH / ARGB")
        if self.supported and self.connected:
            self.refresh()
        else:
            self.status.setText("Потрібна прошивка із GPIO_NVS=1.")
            self._update_buttons()

    def _channel_changed(self, kind, ch):
        if self._loading:
            return
        # A FAN uses PWM and TACH as one hardware channel. Release both
        # pins at once; restoring requires selecting both real pins.
        if self._roles and kind in ("PWM", "TACH") and self.controls[kind, ch].currentData() == 0:
            other = self.controls["TACH" if kind == "PWM" else "PWM", ch]
            blocked = other.blockSignals(True)
            other.setCurrentIndex(other.findData(0))
            other.blockSignals(blocked)
        self._changed()

    def _changed(self, *_args) -> None:
        if not self._loading:
            self._dirty = True
            self.status.setText("Незбережені зміни; застосування після reboot ESP32.")
            self._update_buttons()

    def _map_from_controls(self) -> dict[str, list[int]]:
        pins = {kind: [int(self.controls[(kind, ch)].currentData())
                       for ch in range(1, 9)] for kind in TYPES}
        if self._roles:
            pins["PC"] = [int(box.currentData()) for box in self.pc_pin_controls]
        return pins

    def _load_controls(self, pins: dict[str, list[int]]) -> None:
        self._loading = True
        try:
            for kind in TYPES:
                for ch in range(1, 9):
                    box = self.controls[(kind, ch)]
                    index = box.findData(pins[kind][ch - 1])
                    if index < 0:
                        raise ValueError("Заборонений GPIO у відповіді ESP")
                    box.setCurrentIndex(index)
            if self._roles:
                for box, pin in zip(self.pc_pin_controls, pins["PC"]):
                    index = box.findData(pin)
                    if index < 0:
                        raise ValueError("Невідоме призначення GPIO PC Power")
                    box.setCurrentIndex(index)
        finally:
            self._loading = False
        self._dirty = False
        self._loaded = True
        self._update_buttons()

    def refresh(self) -> None:
        if self.connected and self.supported and not self._busy():
            self._request_readback()

    def _request_readback(self) -> None:
        self._reply = {}
        self._reading = True
        self._update_buttons()
        if not self.controller.send("GPIO?"):
            self._fail("Не вдалося прочитати GPIO через USB")
            return
        self._timer.start(5000)

    def _timeout(self) -> None:
        self._fail("ESP32 не відповів на GPIO-команду")

    def _fail(self, message: str) -> None:
        self._timer.stop()
        if self._waiting_ack is not None and self.connected:
            self.controller.send("GPIO CANCEL")
        self._reading = False
        self._waiting_ack = None
        self._operations.clear()
        self._verify = False
        self._expected = None
        self.status.setText("Помилка: " + message)
        self._update_buttons()

    def save(self) -> None:
        if not (self.connected and self.supported and self._loaded) or self._busy():
            return
        desired = self._map_from_controls()
        try:
            validate_map(desired, prototype=self._prototype, roles=self._roles, pc_defaults=self._pc_defaults, uart_free=self._uart_free)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if self._roles:
            assigned = {pin for pins in desired.values() for pin in pins if pin}
            for role, pin in self._sensor_pins.items():
                if pin in assigned:
                    self.status.setText(f"GPIO{pin} зайнятий {role}. Спочатку звільни контакт у налаштуваннях датчика.")
                    return
        if desired == self._saved:
            self._dirty = False
            self._update_buttons()
            return
        if QMessageBox.question(
            self, "Підтвердження фізичної GPIO-розводки",
            "Перевір: PWM відповідає розводці плати, драйвер забезпечує "
            "fail-ON, TACH і ARGB не конфліктують. Помилкові GPIO можуть "
            "зупинити вентилятори! Вимкнені канали мають бути фізично відключені. "
            "PWR_SW/PLED підключай через відповідне узгодження/ізоляцію, "
            "перепідключай проводи лише при вимкненому живленні. "
            "Після запису потрібен reboot. Продовжити?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        ) != QMessageBox.StandardButton.Yes:
            return
        commands = [("GPIO BEGIN", "OK GPIO_BEGIN")]
        for kind in TYPES:
            for ch in range(1, 9):
                pin = desired[kind][ch - 1]
                if pin != self._saved[kind][ch - 1]:
                    commands.append((f"GPIO {kind} {ch} {pin}", "OK GPIO_PIN"))
        if self._roles and desired["PC"] != self._saved["PC"]:
            power, sense = desired["PC"]
            commands.append((f"GPIO PC {power} {sense}", "OK GPIO_PIN"))
        commands.append(("GPIO COMMIT", "OK GPIO_SAVED REBOOT_REQUIRED"))
        self._expected = desired
        self._operations = deque(commands)
        self.status.setText("Запис і перевірка GPIO в NVS ESP32…")
        self._send_next()

    def factory(self) -> None:
        if not self.connected or not self.supported or self._busy():
            return
        if QMessageBox.question(
            self, "Заводська розкладка",
            "Відновити заводські GPIO з NVS (потрібне перезавантаження)?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        ) != QMessageBox.StandardButton.Yes:
            return
        # GPIO FACTORY restores firmware defaults, which differ on N16R8.
        self._expected = default_map(n16r8=self._n16r8, prototype=self._prototype, prototype_revision=self._prototype_revision)
        if self._roles:
            self._expected["PC"] = list(self._pc_defaults)
        self._operations = deque([("GPIO FACTORY", "OK GPIO_FACTORY REBOOT_REQUIRED")])
        self._send_next()

    def _send_next(self) -> None:
        self._timer.stop()
        self._waiting_ack = None
        if not self._operations:
            self._verify = True
            self._request_readback()
            return
        command, ack = self._operations.popleft()
        self._waiting_ack = ack
        self._update_buttons()
        if not self.controller.send(command):
            self._fail("USB запис GPIO не вдався")
            return
        self._timer.start(5000)

    def handle_line(self, line: str) -> bool:
        if self._waiting_ack is not None:
            if line == self._waiting_ack:
                self._send_next()
                return True
            if line.startswith("ERR "):
                self._fail("Контролер відхилив GPIO команду: " + line)
                return True
        if line.startswith("GPIO_END "):
            if not self._reading:
                return True
            try:
                keys = set(TYPES) | ({"PC"} if self._roles else set())
                if set(self._reply) != keys:
                    raise ValueError("Неповна відповідь ESP")
                validate_map(self._reply, prototype=self._prototype, roles=self._roles,
                             pc_defaults=self._pc_defaults, uart_free=self._uart_free)
                marker = line.split("REBOOT=", 1)[1].strip()
                if marker not in ("0", "1"):
                    raise ValueError("Некоректний reboot статус")
                self.reboot_required = marker == "1"
                result = {kind: list(self._reply[kind]) for kind in keys}
                if self._verify and result != self._expected:
                    raise ValueError("Прочитані GPIO не збігаються із записаними")
            except (ValueError, IndexError, KeyError) as exc:
                self._fail(str(exc))
                return True
            self._timer.stop()
            self._reading = False
            self._saved = result
            self._verify = False
            self._expected = None
            try:
                self._load_controls(result)
            except ValueError as exc:
                self._fail(str(exc))
                return True
            if self._roles:
                self.pc_saved_pins.setText(" / ".join(
                    f"GPIO{pin}" if pin else "Не призначено" for pin in result["PC"]))
            self.status.setText("GPIO збережено в ESP32. " +
                ("Перезавантаж ESP32 для застосування!" if self.reboot_required
                 else "Застосовано."))
            self._update_buttons()
            # The sensor candidate lists depend on BOTH the live and saved map.
            sensor = getattr(getattr(self.controller, "dashboard", None), "hardware_sensor", None)
            if self._roles and sensor is not None and sensor.ds_supported:
                self.controller.send("DS18B20?")
            return True
        if line.startswith("GPIO "):
            if not self._reading:
                return True
            parts = line.split()
            if not ((len(parts) == 10 and parts[1] in TYPES) or
                    (self._roles and len(parts) == 4 and parts[1] == "PC")):
                self._fail("Некоректна відповідь GPIO")
                return True
            try:
                self._reply[parts[1]] = [int(s) for s in parts[2:]]
            except ValueError:
                self._fail("Неправильне число GPIO")
            return True
        return False
