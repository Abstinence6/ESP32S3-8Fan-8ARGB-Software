"""Small GUI for named fan groups; actual outputs remain ESP safety-gated."""
from __future__ import annotations
try:
    from .fan_groups import FanGroup, command, dumps, loads, validate
except ImportError:
    from fan_groups import FanGroup, command, dumps, loads, validate
try:
    from .fan_groups import profile_commands
    from .profiles import PRESETS
except ImportError:
    from fan_groups import profile_commands
    from profiles import PRESETS
import time
import pyqtgraph as pg
from PySide6.QtCore import Qt
try:
    from .monitor import MAX_ALL, MAX_CPU_GPU
    from .protocol import DEFAULT_CURVE, validate_curve, make_curve_command
except ImportError:
    from monitor import MAX_ALL, MAX_CPU_GPU
    from protocol import DEFAULT_CURVE, validate_curve, make_curve_command
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QGridLayout,
    QListWidget, QLineEdit, QCheckBox, QPushButton, QLabel, QMessageBox, QInputDialog,
    QComboBox, QSpinBox, QDialogButtonBox)

class FanGroupsDialog(QDialog):
    def __init__(self, settings, send, parent=None, manual_changed=None, *, embedded=False):
        super().__init__(parent)
        self.setWindowTitle("Групи вентиляторів")
        self.embedded = embedded
        if embedded:
            self.setWindowFlags(Qt.WindowType.Widget)
        else:
            self.setMinimumWidth(460)
        self.settings = settings
        self.controller = parent
        self._last_plot = 0.0
        self.send = send
        self.manual_changed = manual_changed
        self.installed_mask = getattr(getattr(parent, "dashboard", None), "installed_channel_mask", 255)
        self.available_mask = self.installed_mask
        self.names = None
        error = ""
        try:
            self.groups = list(loads(str(settings.value("fanGroupsV1", ""))))
        except ValueError:
            self.groups = []
            error = "Помилкова конфігурація груп; її не перезаписано."
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        note = QLabel("Групи охолодження: спільний режим, PWM або профіль. Один FAN — одна група.")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.notice = QLabel(error)
        self.notice.setWordWrap(True)
        self.notice.setVisible(bool(error))
        layout.addWidget(self.notice)
        new = QPushButton("+ Нова група")
        new.clicked.connect(self._new)
        layout.addWidget(new, alignment=Qt.AlignmentFlag.AlignLeft)
        self.items = QListWidget()
        self.items.currentRowChanged.connect(self._selected)
        self.items.setMinimumHeight(85)
        self.items.setMaximumHeight(150)
        layout.addWidget(self.items)
        self.name = QLineEdit()
        self.name.setMaxLength(48)
        self.name.setPlaceholderText("Назва групи")
        layout.addWidget(self.name)
        check_row = QGridLayout()
        self.boxes = []
        for ch in range(1, 9):
            box = QCheckBox(f"FAN {ch:02d}")
            self.boxes.append(box)
            check_row.addWidget(box, (ch-1)//2, (ch-1)%2)
            box.setVisible(bool(self.installed_mask & (1 << (ch-1))))
        layout.addLayout(check_row)
        edit = QHBoxLayout()
        for title, callback in (("Зберегти групу", self._save), ("Видалити", self._delete)):
            button = QPushButton(title)
            button.clicked.connect(callback)
            edit.addWidget(button)
        layout.addLayout(edit)
        control = QHBoxLayout()
        for title, callback in (("→ Авто", self._auto), ("PWM вручну…", self._manual),
                                ("Профіль групи…", self._profile)):
            button = QPushButton(title)
            button.clicked.connect(callback)
            control.addWidget(button)
        layout.addLayout(control)
        route = QHBoxLayout()
        source = QPushButton("Спільне джерело температури…")
        source.clicked.connect(self._apply_source)
        route.addWidget(source)
        curve = QPushButton("Спільна крива PWM…")
        curve.clicked.connect(self._edit_curve)
        route.addWidget(curve)
        layout.addLayout(route)
        self.live = QLabel("RPM / PWM: —")
        self.live.setWordWrap(True)
        layout.addWidget(self.live)
        self.rpm_plot = pg.PlotWidget()
        self.rpm_plot.setMinimumHeight(140)
        self.rpm_plot.setMaximumHeight(190)
        self.rpm_plot.setLabel("left", "RPM")
        self.rpm_plot.setLabel("bottom", "Час", units="с")
        self.rpm_plot.setXRange(-300, 0)
        self.rpm_plot.showGrid(x=True, y=True, alpha=0.2)
        self.rpm_plot.addLegend()
        layout.addWidget(self.rpm_plot)
        self._rpm_lines = {}
        layout.addStretch(1)
        self._refresh(0 if self.groups else -1)

    def reject(self):
        if not self.embedded:
            super().reject()

    def _new(self):
        self.items.setCurrentRow(-1)
        self._selected(-1)
        self.name.setFocus()

    def sync_channels(self, installed, hardware, names):
        self.installed_mask = installed
        self.available_mask = installed & hardware
        self.names = names
        for ch, box in enumerate(self.boxes, 1):
            box.setText(names.title("FAN", ch).replace("&", "&&"))
            box.setVisible(bool(installed & (1 << (ch-1))))
        for i, group in enumerate(self.groups):
            item = self.items.item(i)
            if item is not None:
                item.setText(self._caption(group))
        self._update_membership_options(self.items.currentRow())

    def _caption(self, group):
        visible = [ch for ch in group.channels if self.installed_mask & (1 << (ch-1))]
        labels = [self.names.title("FAN", ch) if self.names else f"FAN {ch:02d}" for ch in visible]
        return group.name + " · " + (", ".join(labels) if labels else "немає встановлених FAN")

    def _update_membership_options(self, index):
        occupied = {ch for i, group in enumerate(self.groups) if i != index for ch in group.channels}
        for ch, box in enumerate(self.boxes, 1):
            box.setEnabled(ch not in occupied)
            box.setToolTip("Уже в іншій групі" if ch in occupied else "")

    def _refresh(self, index: int = -1):
        self.items.blockSignals(True)
        self.items.clear()
        for group in self.groups:
            self.items.addItem(self._caption(group))
        self.items.blockSignals(False)
        self.items.setCurrentRow(index)
        self._selected(index)

    def _selected(self, index: int):
        group = self.groups[index] if 0 <= index < len(self.groups) else None
        self.name.setText(group.name if group else "")
        for ch, box in enumerate(self.boxes, 1):
            box.setChecked(group is not None and ch in group.channels)
        self._update_membership_options(index)
        if hasattr(self, "rpm_plot"):
            self.refresh_telemetry(force=True)

    def refresh_telemetry(self, force=False):
        if not hasattr(self, "rpm_plot") or not self.controller or (not force and not self.isVisible()):
            return
        now = time.monotonic()
        if not force and now - self._last_plot < 1:
            return
        self._last_plot = now
        index = self.items.currentRow()
        channels = tuple(ch for ch in self.groups[index].channels if self.installed_mask & (1 << (ch-1))) if 0 <= index < len(self.groups) else ()
        wall = time.time()
        if set(channels) != set(self._rpm_lines):
            self.rpm_plot.clear()
            self._rpm_lines = {ch: self.rpm_plot.plot(name=f"FAN {ch:02d}", pen=pg.mkPen(pg.intColor(ch, hues=8), width=2)) for ch in channels}
        values = []
        for ch in channels:
            hist = [p for p in self.controller.history.get(ch, ()) if wall - p[0] <= 300]
            self._rpm_lines[ch].setData([p[0]-wall for p in hist], [p[2] for p in hist])
            status = self.controller.fan_status.get(ch)
            if hist and wall - hist[-1][0] <= 15 and getattr(self.controller, "port", None) and status:
                values.append(f"{ch:02d}: {status.rpm} RPM / {status.pwm}%")
            else:
                values.append(f"{ch:02d}: —")
        self.live.setText(" · ".join(values) if values else "RPM / PWM: —")

    def _apply_source(self):
        group = self._chosen()
        if group is None or not self.controller:
            return
        ids = [(MAX_ALL, "MAX усіх температур"), (MAX_CPU_GPU, "MAX(CPU, GPU)")]
        ids.extend((sensor.sensor_id, sensor.name) for sensor in self.controller.temperatures)
        labels = [f"{label} [{i+1}]" for i, (_, label) in enumerate(ids)]
        label, ok = QInputDialog.getItem(self, "Спільне джерело", "Основна температура групи:", labels, 1, False)
        if not ok:
            return
        source = ids[labels.index(label)][0]
        for ch in group.channels:
            box = self.controller.source_boxes[ch-1]
            index = box.findData(source)
            if index < 0:
                box.addItem("Датчик: " + source, source)
                index = box.findData(source)
            box.setCurrentIndex(index)
            self.controller.source_changed(ch)
        self.settings.sync()
        self.notice.setText("Спільне основне джерело збережено; додаткові датчики й захисти не змінено")
        self.notice.show()

    def _edit_curve(self):
        group = self._chosen()
        if group is None or not self.controller or not self.controller.port:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Спільна крива PWM")
        grid = QGridLayout(dialog)
        grid.addWidget(QLabel("°C"), 0, 0)
        grid.addWidget(QLabel("PWM, %"), 0, 1)
        editors = []
        points = self.controller.curves.get(group.channels[0], DEFAULT_CURVE)
        for row, (temp, pwm) in enumerate(points, 1):
            pair = []
            for col, (value, low) in enumerate(((temp, 15), (pwm, 0))):
                spin = QSpinBox()
                spin.setRange(low, 100)
                spin.setValue(value)
                grid.addWidget(spin, row, col)
                pair.append(spin)
            editors.append(pair)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        grid.addWidget(buttons, 6, 0, 1, 2)
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.accept)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        points = [(a.value(), b.value()) for a,b in editors]
        if not validate_curve(points):
            QMessageBox.warning(self, "Крива", "Температура має зростати, PWM не може спадати.")
            return
        if QMessageBox.question(self, "Крива групи", "Записати однакову криву для всіх вибраних FAN у NVS?") != QMessageBox.StandardButton.Yes:
            return
        if self.manual_changed:
            self.manual_changed()
        sent = []
        for ch in group.channels:
            if not self.send(make_curve_command(ch, points)):
                break
            self.controller.curves[ch] = list(points)
            self.controller._curve_dirty.add((ch, False))
            self.controller._request_curve_readback((ch, False), points)
            sent.append(ch)
        self.notice.setText(f"Запис запитано для {len(sent)}/{len(group.channels)} FAN. Результат підтверджується зчитуванням у редакторі кривої.")
        self.notice.show()
        self.controller._update_targets()

    def _save(self):
        index = self.items.currentRow()
        group = FanGroup(self.name.text(), tuple(ch for ch, box in enumerate(self.boxes, 1) if box.isChecked()))
        candidate = self.groups.copy()
        if 0 <= index < len(candidate):
            candidate[index] = group
        else:
            candidate.append(group)
        try:
            payload = dumps(candidate)
            clean = list(validate(candidate))
        except ValueError as exc:
            QMessageBox.warning(self, "Групи", str(exc))
            return
        self.settings.setValue("fanGroupsV1", payload)
        self.settings.sync()
        self.notice.setText("Групу збережено")
        self.notice.show()
        self.groups = clean
        self._refresh(len(clean) - 1 if index < 0 else index)

    def _delete(self):
        index = self.items.currentRow()
        if not 0 <= index < len(self.groups):
            return
        candidate = self.groups.copy()
        candidate.pop(index)
        self.settings.setValue("fanGroupsV1", dumps(candidate))
        self.settings.sync()
        self.groups = candidate
        self._refresh()

    def _chosen(self):
        index = self.items.currentRow()
        if not 0 <= index < len(self.groups):
            QMessageBox.warning(self, "Групи", "Вибери збережену групу.")
            return None
        group = self.groups[index]
        visible = tuple(ch for ch in group.channels if self.available_mask & (1 << (ch-1)))
        if not visible:
            QMessageBox.warning(self, "Групи", "У групі немає встановлених вентиляторів.")
            return None
        return FanGroup(group.name, visible)

    def _send(self, group, action, duty=None):
        if not self.send(command(group, action, duty)):
            QMessageBox.warning(self, "Групи", "ESP32 недоступний. Команду не підтверджено.")

    def _auto(self):
        group = self._chosen()
        if group is not None:
            self._send(group, "auto")

    def _manual(self):
        group = self._chosen()
        if group is None:
            return
        value, ok = QInputDialog.getInt(self, "Груповий PWM", "PWM, %:", 100, 0, 100)
        if ok:
            self._send(group, "manual", value)

    def _profile(self):
        group = self._chosen()
        if group is None: return
        name,ok = QInputDialog.getItem(self,"Профіль групи","Крива:",list(PRESETS),
            list(PRESETS).index("Balanced"),False)
        if not ok: return
        answer = QMessageBox.question(
            self, "Збереження кривих",
            f"Записати криву {name} у NVS для FAN {', '.join(map(str,group.channels))}? "
            "Кожен канал зберігається окремо; при втраті з’єднання можливе часткове застосування.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes: return
        if self.manual_changed is not None:
            self.manual_changed()
        for command_text in profile_commands(group,name):
            if not self.send(command_text):
                QMessageBox.warning(self,"Групи","Передачу перервано; перечитай поточні криві.")
                return
