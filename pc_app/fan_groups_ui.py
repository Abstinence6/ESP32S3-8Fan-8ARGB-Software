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
try:
    from .curve_readout import CurveReadout, curve_target, curve_x_range, constrain_curve_point, configure_curve_plot
except ImportError:
    from curve_readout import CurveReadout, curve_target, curve_x_range, constrain_curve_point, configure_curve_plot
from PySide6.QtCore import Qt, QTimer, Signal
try:
    from .v28_widgets import FanChannelTile
    from .fan_animation import FanRotor
    from .channel_names_ui import plain_tooltip
except ImportError:
    from v28_widgets import FanChannelTile
    from fan_animation import FanRotor
    from channel_names_ui import plain_tooltip
try:
    from .monitor import MAX_ALL, MAX_CPU_GPU, GROUP_AVG, GROUP_MAX, GROUP_WEIGHTED
    from .protocol import DEFAULT_CURVE, validate_curve, make_curve_command
except ImportError:
    from monitor import MAX_ALL, MAX_CPU_GPU, GROUP_AVG, GROUP_MAX, GROUP_WEIGHTED
    from protocol import DEFAULT_CURVE, validate_curve, make_curve_command
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QGridLayout,
    QListWidget, QLineEdit, QCheckBox, QPushButton, QLabel, QMessageBox, QInputDialog,
    QComboBox, QSpinBox, QDialogButtonBox, QWidget, QFrame, QSlider, QSizePolicy, QGroupBox, QBoxLayout)

class FanGroupsDialog(QDialog):
    groups_changed = Signal()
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
        self.groups_changed.emit()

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
        self.groups_changed.emit()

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


GROUP_COLORS = ("#64b8fc", "#b69bfa", "#60d8a5", "#efb765",
                "#f18db5", "#84d9dc", "#e5d474", "#a9b8ca")


class FanGroupBoard(QWidget):
    """v28 unified FAN tile targets. Group membership is local metadata only."""

    def __init__(self, shell, model, tile_layout, toolbar_layout, editor_layout):
        super().__init__()
        self.shell, self.model, self.controller = shell, model, shell.controller
        self.index = -1
        self.editing = False
        self.edit_index = -1
        self.members = set()
        self.drafts = {}
        self._dragging = False
        self._drawn_points = []
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        header = QHBoxLayout()
        self.header_title = QLabel("Вентилятори та групи")
        self.header_title.setProperty("role", "labelTitle")
        header.addWidget(self.header_title, 1)
        self.new_button = QPushButton("Створити групу")
        self.new_button.clicked.connect(lambda: self.begin())
        header.addWidget(self.new_button)
        root.addLayout(header)
        # Groups use the same tile grid as physical channels. Keep the
        # widgets stable through telemetry updates and membership edits.
        self.group_tiles={}
        for i in range(8):
            tile=FanChannelTile(1)
            tile.setParent(shell)
            tile.hide()
            tile.clicked.connect(lambda _=False,j=i:self.select(j))
            self.group_tiles[i]=tile
        self.toolbar_layout = toolbar_layout
        toolbar_layout.insertWidget(0, self)
        self.step = QWidget()
        sl = QHBoxLayout(self.step)
        sl.setContentsMargins(0,0,0,0)
        self.name = QLineEdit()
        self.name.setPlaceholderText("Назва групи")
        self.name.setMaxLength(48)
        sl.addWidget(self.name, 2)
        self.selection_label = QLabel()
        self.selection_label.setWordWrap(True)
        sl.addWidget(self.selection_label, 1)
        self.finish_button = QPushButton("Об’єднати")
        self.finish_button.setProperty("role","primary")
        self.finish_button.clicked.connect(self.finish)
        sl.addWidget(self.finish_button)
        self.cancel_button = QPushButton("Скасувати")
        self.cancel_button.clicked.connect(self.cancel)
        header.addWidget(self.cancel_button)
        self.cancel_button.hide()
        toolbar_layout.addWidget(self.step)
        self.step.hide()

        self.group_actions = QWidget()
        al = QHBoxLayout(self.group_actions)
        al.setContentsMargins(0,0,0,0)
        self.group_hint = QLabel()
        self.group_hint.setWordWrap(True)
        self.group_hint.setParent(self.group_actions)
        self.group_hint.hide()
        edit = QPushButton("Змінити склад")
        edit.clicked.connect(lambda: self.begin(self.index))
        al.addWidget(edit)
        delete = QPushButton("Видалити групу")
        delete.setProperty("role", "danger")
        delete.clicked.connect(self.delete)
        al.addWidget(delete)
        header.addWidget(self.group_actions)
        self.group_actions.hide()

        self.editor = QWidget()
        self.split = split = QHBoxLayout(self.editor)
        split.setContentsMargins(0,0,0,0)
        split.setSpacing(12)
        self.chart = chart = QGroupBox("Температурна крива групи")
        chart.setMinimumWidth(0)
        cl = QVBoxLayout(chart)
        self.plot = pg.PlotWidget()
        self.plot.setFixedHeight(275)
        self.line=configure_curve_plot(self.plot)
        self.curve_readout = CurveReadout(self.plot)
        self.critical_region=pg.LinearRegionItem((0,0),movable=False,
            brush=pg.mkBrush(225,77,93,22),pen=pg.mkPen(None),
            hoverBrush=pg.mkBrush(225,77,93,22),hoverPen=pg.mkPen(None))
        self.critical_region.setZValue(-10)
        self.critical_region.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.plot.addItem(self.critical_region,ignoreBounds=True)
        self.critical_region.hide()
        self.live_points=self.plot.plot([],[],pen=None,symbol="d",symbolSize=15,
            symbolPen="#edf2f7",symbolBrush="#f2bb60")
        self.live_points.setZValue(20)
        self.points = []
        cl.addWidget(self.plot)
        help_label=QLabel("5 точок · перетягни на графіку")
        help_label.setProperty("role","minor")
        cl.addWidget(help_label)
        self.operating=QLabel("Робочі точки: немає даних ESP32")
        self.operating.setProperty("role","minor");self.operating.setWordWrap(True)
        cl.addWidget(self.operating)
        self.feedback = QLabel("Локальна чернетка")
        self.feedback.setWordWrap(True)
        cl.addWidget(self.feedback)
        self.save_button = QPushButton("Зберегти криву")
        self.save_button.setProperty("role","primary")
        self.save_button.clicked.connect(self.save_curve)
        cl.addWidget(self.save_button)
        cl.addStretch(1)
        split.addWidget(chart,7)
        self.inspector = inspector = QFrame()
        inspector.setObjectName("quietCard")
        inspector.setMinimumWidth(190)
        inspector.setMaximumWidth(360)
        ir = QVBoxLayout(inspector)
        self.title = QLabel()
        self.title.setProperty("role","labelTitle")
        ir.addWidget(self.title)
        self.readings = QWidget()
        reading_layout = QVBoxLayout(self.readings)
        reading_layout.setContentsMargins(0, 0, 0, 0)
        reading_layout.setSpacing(3)
        self.reading_rows = {}
        for ch in range(1,9):
            row = QFrame()
            row.setObjectName("groupReading")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0,3,0,4)
            rl.setSpacing(7)
            rotor = FanRotor(row)
            rotor.setFixedSize(26,26)
            rl.addWidget(rotor)
            rl.addWidget(QLabel(f"FAN {ch:02d}"),1)
            rpm = QLabel("— RPM")
            rpm.setProperty("role","labelTitle")
            rl.addWidget(rpm,1)
            pwm = QLabel("—%")
            pwm.setProperty("role","minor")
            rl.addWidget(pwm)
            reading_layout.addWidget(row)
            row.hide()
            self.reading_rows[ch]=(row,rotor,rpm,pwm)
        ir.addWidget(self.readings)
        ir.addWidget(QLabel("Спільне джерело"))
        self.source = QComboBox()
        self.source.currentIndexChanged.connect(self.source_changed)
        ir.addWidget(self.source)
        self.preset = QComboBox()
        self.preset.addItem("Власна крива",None)
        for preset in PRESETS:
            self.preset.addItem(preset,preset)
        self.preset.activated.connect(self.choose_preset)
        ir.addWidget(self.preset)
        self.auto_button = QPushButton("Група → Авто")
        self.auto_button.clicked.connect(lambda: self.apply_mode("auto"))
        ir.addWidget(self.auto_button)
        ir.addWidget(QLabel("Ручний PWM"))
        self.manual = QSlider(Qt.Orientation.Horizontal)
        self.manual.setRange(0,100)
        self.manual.setValue(50)
        self.manual_label = QLabel("50%")
        self.manual.valueChanged.connect(lambda v:self.manual_label.setText(f"{v}%"))
        row = QHBoxLayout()
        row.addWidget(self.manual,1)
        row.addWidget(self.manual_label)
        ir.addLayout(row)
        self.manual_button = QPushButton("Застосувати тимчасово")
        self.manual_button.clicked.connect(lambda: self.apply_mode("manual"))
        ir.addWidget(self.manual_button)
        ir.addStretch(1)
        split.addWidget(inspector,4)
        editor_layout.addWidget(self.editor)
        self.editor.hide()
        self.set_stacked(bool(getattr(shell,"_fan_editor_stacked",False)))
        self.edit_notice = QLabel("Об’єднай вентилятори: вибери плитки та введи назву. Виходи не змінюються.")
        self.edit_notice.setWordWrap(True)
        editor_layout.addWidget(self.edit_notice)
        self.edit_notice.hide()
        model.groups_changed.connect(self.refresh)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_live)
        self.timer.start(500)
        self.refresh()

    def set_stacked(self,stacked):
        self.split.setDirection(QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight)
        self.split.setStretch(0,0 if stacked else 7)
        self.split.setStretch(1,0 if stacked else 4)
        self.inspector.setMaximumWidth(16777215 if stacked else 360)
        self.plot.setFixedHeight(250 if stacked else 275)

    def _reset_draft(self,group):
        ch=group.channels[0]
        points=list(self.controller.curves[ch])
        source=self.controller.source_boxes[ch-1].currentData()
        mixed=any(list(self.controller.curves[n])!=points for n in group.channels)
        self.drafts[group.name]={"points":points,"source":source,"dirty":False,"mixed":mixed}

    def sync_applied_curves(self,channels,*,force=False):
        """Invalidate only affected cached drafts, preserving unrelated edits.
        An explicit profile replacement wins over the affected local draft;
        unsolicited readback must not erase a user's unsaved group edit.
        """
        changed=set(channels)
        for group in self.model.groups:
            if not changed.intersection(group.channels):continue
            cached=self.drafts.get(group.name)
            if force or not cached or not cached.get("dirty",False):
                self.drafts.pop(group.name,None)
        active=self.active_group()
        if active and active.name not in self.drafts:
            self._reset_draft(active)
            self._load_source()
            self.draw_curve()
            self._curve_feedback()
        self.refresh_live()

    def _curve_feedback(self):
        draft=self.draft()
        if not draft:return
        group=self.active_group()
        if draft.get("mixed"):
            self.feedback.setText(f"Різні криві FAN · показано FAN {group.channels[0]:02d}; збереження зробить криву спільною")
        elif any((ch,False) in self.controller._curve_pending for ch in group.channels):
            self.feedback.setText("Очікуємо зчитування кривих ESP32…")
        elif any((ch,False) in self.controller._curve_dirty for ch in group.channels):
            self.feedback.setText("Криві надіслано або змінено · запис не підтверджено")
        else:
            self.feedback.setText("Поточна крива групи")

    def active_group(self):
        if not 0<=self.index<len(self.model.groups):
            return None
        group=self.model.groups[self.index]
        members=tuple(ch for ch in group.channels if self.shell.is_channel_available(ch))
        return FanGroup(group.name,members) if members else None

    def membership(self,ch):
        return next((i for i,g in enumerate(self.model.groups) if ch in g.channels),-1)

    def display_tiles(self):
        """One logical tile per group; expand physical channels while editing."""
        targets=[]
        seen=set()
        for ch in range(1,9):
            if not self.shell.is_channel_installed(ch):
                continue
            index=self.membership(ch)
            if self.editing or index<0:
                targets.append(("fan",ch))
            elif index not in seen:
                seen.add(index)
                targets.append(("group",index))
        return tuple(targets)

    def refresh(self):
        if self.index>=len(self.model.groups) or (self.index>=0 and self.active_group() is None):
            self.index=-1
        if not self.editing and self.index<0:
            # A restored physical selection may now belong to a group.
            current=self.controller.fan_box.currentData()
            member=self.membership(current)
            if member>=0:
                g=self.model.groups[member]
                if any(self.shell.is_channel_available(ch) for ch in g.channels):
                    self.select(member)
                    return
                singles=[ch for ch in range(1,9) if self.shell.is_channel_available(ch)
                         and self.membership(ch)<0]
                if singles:
                    self.controller.fan_box.setCurrentIndex(singles[0]-1)
                else:
                    first=next((i for i,g in enumerate(self.model.groups)
                                if any(self.shell.is_channel_available(ch) for ch in g.channels)),-1)
                    if first>=0:
                        self.select(first)
                        return
        self.new_button.setEnabled(not self.editing and len(self.model.groups)<8)
        self.new_button.setVisible(not self.editing)
        self.cancel_button.setVisible(self.editing)
        self.group_actions.setVisible(not self.editing and self.index>=0)
        self.step.setVisible(self.editing)
        self.edit_notice.setVisible(self.editing)
        self.editor.setVisible(not self.editing and self.index>=0)
        self.shell.fan_curve_editor.setVisible(not self.editing and self.index<0 and bool(self.shell.installed_channel_mask))
        if hasattr(self.shell,"_calibration_content"):
            self.shell._calibration_content.setVisible(not self.editing and self.index<0)
        self.group_hint.setText(f"{len(self.active_group().channels)} FAN · вибір не змінює швидкість" if self.active_group() else "")
        self.selection_label.setText("Вибрано "+str(len(self.members)))
        self.finish_button.setEnabled(len(self.members)>=2)
        self.refresh_tiles()
        self.refresh_live()

    def refresh_tiles(self):
        buttons=self.shell.fan_channel_buttons
        active=self.active_group()
        selected=set(self.members) if self.editing else set() if active else {self.controller.fan_box.currentData()}
        self.shell.fan_channel_group.setExclusive(False)
        for ch,button in buttons.items():
            member_index=self.membership(ch)
            if self.editing and ch in self.members:
                member_index=self.edit_index if self.edit_index>=0 else len(self.model.groups)
            color=GROUP_COLORS[member_index%len(GROUP_COLORS)] if member_index>=0 else "#64b8fc"
            button.setChecked(ch in selected)
            button.set_group_color(color)
            button.setStyleSheet(f"QPushButton {{border-left:3px solid {color};}} QPushButton:checked {{border:1px solid {color};border-left:3px solid {color};}}")
            if self.editing:
                occupied=any(i!=self.edit_index and ch in g.channels for i,g in enumerate(self.model.groups))
                button.setEnabled(self.shell.is_channel_available(ch) and not occupied)
            else:
                button.setEnabled(self.shell.is_channel_available(ch))
        self.shell.fan_channel_group.setExclusive(not self.editing and self.index<0)
        for i,tile in self.group_tiles.items():
            tile.setChecked(not self.editing and self.index==i)
            tile.setEnabled(not self.editing and i<len(self.model.groups) and any(
                self.shell.is_channel_available(ch) for ch in self.model.groups[i].channels))
        self.refresh_group_tiles()
        self.shell._reflow_cooling_tiles()

    def refresh_group_tiles(self):
        for i,group in enumerate(self.model.groups):
            tile=self.group_tiles[i]
            installed=[ch for ch in group.channels if self.shell.is_channel_installed(ch)]
            if not installed:
                tile.rotor.set_rpm(0)
                continue
            available=[ch for ch in installed if self.shell.is_channel_available(ch)]
            current=[self.shell._fan_statuses[ch] for ch in available
                     if self.shell.is_connected and ch in self.shell._fan_statuses
                     and not self.shell._fan_telemetry_stale(ch)]
            rpms=[status.rpm for status in current if status.rpm_feedback]
            duties=[status.pwm for status in current]
            temps=[status.deci_c/10 for status in current if status.fresh]
            modes={status.mode for status in current}
            state="idle"
            mode="—"
            if self.shell.is_connected:
                if any(status.fault for status in current):
                    mode,state="Увага","critical"
                elif len(available)<len(installed) or len(current)<len(installed):
                    mode,state="Частково","warning"
                elif any(not status.fresh for status in current):
                    mode,state="Захист","warning"
                elif current:
                    mode={"auto":"Авто","manual":"Ручний","rpm":"RPM","cal":"Калібрування"}.get(next(iter(modes)),"—") if len(modes)==1 else "Змішано"
                    state="normal"
            # Explicit aggregates, not a fabricated physical tachometer.
            rpm=round(sum(rpms)/len(rpms)) if rpms else None
            pwm=max(duties) if duties else None
            temp=max(temps) if temps else None
            rpm_text="— RPM" if rpm is None else f"{rpm:,} RPM сер.".replace(","," ")
            color=GROUP_COLORS[i%len(GROUP_COLORS)]
            tile.set_snapshot(installed[0],group.name,mode,rpm_text,pwm,temp,
                              max((status.rpm for status in current if status.rpm_feedback and not status.fault),default=0),state)
            tile.channel_label.setText(f"{len(installed)} FAN · {mode}")
            tile.metrics.setText((f"{pwm}% макс." if pwm is not None else "—%")+
                                 (f" · {temp:.1f}°C" if temp is not None else " · —°C"))
            title=f"{group.name} · FAN "+", ".join(f"{ch:02d}" for ch in installed)
            details=f"Телеметрія {len(current)}/{len(installed)}; RPM — середнє з {len(rpms)} TACH; PWM і температура — максимум відомих значень."
            tile.setText(title+"\n"+rpm_text+" · "+tile.metrics.text())
            tile.setAccessibleName("Група "+group.name)
            tile.setAccessibleDescription(details)
            tile.setToolTip(plain_tooltip(title+"\n"+details))
            tile.duty.setToolTip("Максимальний відомий PWM групи")
            style=f"QPushButton {{border-left:3px solid {color};}} QPushButton:checked {{border:1px solid {color};border-left:3px solid {color};}}"
            if tile.styleSheet()!=style:
                tile.setStyleSheet(style)
                tile.set_group_color(color)

    def tile_clicked(self,ch):
        if self.editing:
            if any(i!=self.edit_index and ch in g.channels for i,g in enumerate(self.model.groups)):
                self.refresh_tiles()
                return
            if self.shell.is_channel_available(ch):
                if ch in self.members:self.members.remove(ch)
                else:self.members.add(ch)
            self.selection_label.setText("Вибрано "+str(len(self.members)))
            self.finish_button.setEnabled(len(self.members)>=2)
            self.refresh_tiles()
            return
        self.select_channel(ch)

    def select_channel(self,ch):
        self.editing=False
        if not self.shell.is_channel_available(ch):
            self.refresh()
            return
        index=self.membership(ch)
        if index>=0:
            self.select(index)
            return
        self.index=-1
        self.controller.fan_box.setCurrentIndex(ch-1)
        self.refresh()

    def select(self,index):
        self.editing=False
        self.index=index
        active=self.active_group()
        if active:
            self.model.items.setCurrentRow(index)
            if active.name not in self.drafts:self._reset_draft(active)
            self.title.setText(active.name)
            self._load_source()
            self.draw_curve()
            if not self.draft().get("dirty"):self._curve_feedback()
            self.manual.setValue(round(sum(getattr(self.controller.fan_status.get(c),"pwm",50) for c in active.channels)/len(active.channels)))
        else:
            self.index=-1
        self.refresh()

    def begin(self,index=-1):
        self.editing=True
        self.edit_index=index
        self.members=set(self.model.groups[index].channels) if index>=0 else set()
        self.name.setText(self.model.groups[index].name if index>=0 else "")
        self.finish_button.setText("Готово" if index>=0 else "Об’єднати")
        self.refresh()
        self.name.setFocus()

    def cancel(self):
        self.editing=False
        self.refresh()

    def finish(self):
        if len(self.members)<2:
            return
        candidate=list(self.model.groups)
        group=FanGroup(self.name.text(),tuple(sorted(self.members)))
        index=self.edit_index
        if index>=0:candidate[index]=group
        else:
            index=len(candidate);candidate.append(group)
        try:
            clean=list(validate(candidate))
        except ValueError as exc:
            QMessageBox.warning(self,"Групи FAN",str(exc));return
        self.model.settings.setValue("fanGroupsV1",dumps(clean))
        self.model.settings.sync()
        self.model.groups=clean
        self.model._refresh(index)
        self.editing=False
        self.index=index
        self.model.groups_changed.emit()
        self.select(index)

    def delete(self):
        if self.index<0:return
        if QMessageBox.question(self,"Групи FAN","Видалити групу? Криві та виходи не зміняться.",
                                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return
        candidate=list(self.model.groups)
        candidate.pop(self.index)
        self.model.settings.setValue("fanGroupsV1",dumps(candidate))
        self.model.settings.sync()
        self.model.groups=candidate
        self.model._refresh()
        self.index=-1
        self.model.groups_changed.emit()
        self.refresh()

    def draft(self):
        group=self.active_group()
        return self.drafts.get(group.name) if group else None

    def _load_source(self):
        group=self.active_group()
        draft=self.draft()
        if not group or draft is None:return
        source=self.controller.source_boxes[group.channels[0]-1]
        blocked=self.source.blockSignals(True)
        self.source.clear()
        # Group-based aggregations need an explicit common group definition.
        # Use a single sensor or MAX across all/CPU-GPU; never reuse differing lists.
        for i in range(source.count()):
            value=source.itemData(i)
            if value in (GROUP_AVG,GROUP_MAX,GROUP_WEIGHTED):continue
            self.source.addItem(source.itemText(i),value)
        idx=self.source.findData(draft["source"])
        if idx<0:
            self.source.insertItem(0,"Обери спільне джерело",None)
            idx=0
        self.source.setCurrentIndex(idx)
        self.source.blockSignals(blocked)

    def source_changed(self,index):
        draft=self.draft()
        if draft is not None:
            draft["source"]=self.source.itemData(index)
            draft["dirty"]=True
            self.feedback.setText("Локальна чернетка · не записано")

    def draw_curve(self):
        draft=self.draft()
        if draft is None:return
        self._dragging=True
        self.curve_readout.hide()
        for item in self.points:self.plot.removeItem(item)
        self.points=[]
        for i,(temp,pwm) in enumerate(draft["points"]):
            item=curve_target(self.curve_readout,temp,pwm)
            self.plot.addItem(item)
            item.sigPositionChanged.connect(lambda _item,j=i:self.move_point(j))
            self.points.append(item)
        self.line.setData([p[0] for p in draft["points"]],[p[1] for p in draft["points"]])
        self.plot.setXRange(*curve_x_range(draft["points"]),padding=0)
        self._dragging=False

    def move_point(self,index):
        draft=self.draft()
        if self._dragging or draft is None:return
        self._dragging=True
        pts=draft["points"]
        pos=self.points[index].pos()
        t,p=constrain_curve_point(pts,index,pos.x(),pos.y())
        if pts[index]!=(t,p):draft["dirty"]=True
        pts[index]=(t,p)
        self.points[index].setPos(t,p)
        self.line.setData([a for a,_ in pts],[b for _,b in pts])
        self.plot.setXRange(*curve_x_range(pts),padding=0)
        self.feedback.setText(f"{t} °C · {p}% · чернетка")
        self._dragging=False

    def choose_preset(self,index):
        name=self.preset.itemData(index)
        if name and self.draft() is not None:
            self.draft()["points"]=list(PRESETS[name])
            self.draft()["dirty"]=True
            self.draw_curve()
            self.feedback.setText("Локальна чернетка · не записано")

    def ready(self):
        c=self.controller
        group=self.active_group()
        return bool(group and c.port and self.shell._channel_mask_known and not self.shell._demo
                    and all(not self.shell._fan_telemetry_stale(ch) and
                            getattr(c.fan_status.get(ch),"mode",None) not in (None,"cal") for ch in group.channels))

    def save_curve(self):
        group=self.active_group();draft=self.draft()
        if not self.ready() or draft is None or not draft["source"]:return
        points=list(draft["points"])
        if not validate_curve(points):return
        if any((ch,False) in self.controller._curve_pending for ch in group.channels):return
        if QMessageBox.question(self,"Спільна крива",f"Записати криву і джерело для {group.name}?",
                                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return
        c=self.controller
        c._disable_auto_for_manual_change()
        for ch in group.channels:
            if not c.send(make_curve_command(ch,points)):
                self.feedback.setText("⚠ Передачу перервано; можливе часткове застосування")
                return
            c.curves[ch]=list(points)
            c._curve_dirty.add((ch,False))
            c._request_curve_readback((ch,False),points)
            box=c.source_boxes[ch-1]
            i=box.findData(draft["source"])
            if i<0:
                box.addItem("Датчик: "+str(draft["source"]),draft["source"])
                i=box.count()-1
            box.setCurrentIndex(i)
            c.source_changed(ch)
        c.settings.sync()
        if not c.send(command(group,"auto")):
            self.feedback.setText("⚠ Криві надіслано, режим не підтверджено")
            return
        c._update_targets()
        self.feedback.setText("Очікуємо зчитування кривих ESP32")
        self._pending_group=(tuple(group.channels),points)

    def apply_mode(self,mode):
        if not self.ready():return
        group=self.active_group()
        if mode=="manual" and self.manual.value()==0:
            if QMessageBox.warning(self,"Ручний PWM","Запросити 0% для всієї групи? Захист ESP32 залишається активним.",
                                    QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return
        self.controller._disable_auto_for_manual_change()
        ok=self.controller.send(command(group,mode,self.manual.value() if mode=="manual" else None))
        self.feedback.setText("Команду надіслано · очікуємо телеметрію" if ok else "Команду не надіслано")

    def refresh_live(self):
        self.refresh_group_tiles()
        group=self.active_group()
        if not group:return
        for ch,(row,rotor,rpm,pwm) in self.reading_rows.items():
            member=ch in group.channels
            row.setVisible(member)
            status=self.controller.fan_status.get(ch)
            fresh=bool(member and status and not self.shell._fan_telemetry_stale(ch) and self.shell.is_connected)
            tach=bool(fresh and status.rpm_feedback)
            rpm.setText(f"{status.rpm} RPM" if tach else "— RPM")
            pwm.setText(f"{status.pwm}%" if fresh else "—%")
            rotor.set_rpm(status.rpm if tach and not status.fault else 0)
            rotor.setToolTip("Вимір TACH; за відсутності свіжих даних — без обертання.")
        samples=[]
        for ch in group.channels:
            status=self.controller.fan_status.get(ch)
            if (self.shell.is_connected and not self.shell._demo and status and status.fresh
                    and not self.shell._fan_telemetry_stale(ch)
                    and 0<=status.deci_c<=1250 and 0<=status.pwm<=100):
                samples.append((ch,status.deci_c/10,status.pwm))
        self.live_points.setData([t for _,t,_ in samples],[p for _,_,p in samples])
        self.operating.setText("◆ ESP32: "+" · ".join(f"{ch:02d}: {t:.1f}°C / {p}%" for ch,t,p in samples)
                               if samples else "Робочі точки: немає свіжих даних ESP32")
        self.operating.setToolTip("Окремі точки зі STATUS кожного FAN; PWM — команда ESP32, не фізичний вимір.")
        settings=getattr(self.shell,"device_settings",None)
        critical=[settings._fan_snapshot.get(ch,{}).get("crit") for ch in group.channels] if settings and self.shell.is_connected and not self.shell._demo else []
        known=[v for v in critical if isinstance(v,(int,float))]
        left,right=self.plot.viewRange()[0]
        if known and min(known)<right:
            self.critical_region.setRegion((max(left,min(known)),right));self.critical_region.show()
        else:self.critical_region.hide()
        ready=self.ready()
        self.manual_button.setEnabled(ready)
        self.auto_button.setEnabled(ready)
        self.save_button.setEnabled(ready and bool(self.draft() and self.draft()["source"]) and not any((ch,False) in self.controller._curve_pending for ch in group.channels))
        pending=getattr(self,"_pending_group",None)
        if pending and not any((ch,False) in self.controller._curve_pending for ch in pending[0]):
            ok=all(self.controller.curves[ch]==pending[1] and (ch,False) not in self.controller._curve_dirty for ch in pending[0])
            draft=self.draft()
            if ok and draft and tuple(group.channels)==pending[0] and draft["points"]==pending[1]:
                draft["dirty"]=False;draft["mixed"]=False
            self.feedback.setText("✓ Спільну криву підтверджено ESP32" if ok else "⚠ Не всі криві підтверджені")
            self._pending_group=None
