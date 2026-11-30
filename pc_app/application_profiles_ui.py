"""Opt-in Windows process -> temporary fan profile rules, edited in place."""
from __future__ import annotations
from pathlib import PureWindowsPath
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QTableWidget, QHeaderView,
    QLineEdit, QComboBox, QSpinBox, QPushButton, QCheckBox, QWidget,
    QGroupBox, QSizePolicy, QFileDialog, QMessageBox, QAbstractItemView,
)
try:
    from .application_profiles import AppRule, ApplicationProfilePolicy, dumps, loads
    from .profiles import PRESETS
    from .responsive_layout import ActionFlowLayout
except ImportError:
    from application_profiles import AppRule, ApplicationProfilePolicy, dumps, loads
    from profiles import PRESETS
    from responsive_layout import ActionFlowLayout


class ApplicationProfilesDialog(QDialog):
    MAX_RULES = 24

    def __init__(self, settings, changed, parent=None, *, embedded=False):
        super().__init__(parent)
        self.embedded = embedded
        if embedded:
            self.setWindowFlags(Qt.WindowType.Widget)
        self.setWindowTitle("Профілі за застосунками")
        self.settings, self.changed = settings, changed
        try:
            self.rules = list(loads(str(settings.value("appProfileRulesV1", ""))))
        except ValueError:
            self.rules = []
            QMessageBox.warning(self, "Правила", "Збережені правила некоректні; резервну копію не змінено.")
        self.rows = []
        root = QVBoxLayout(self)
        if embedded:
            root.setContentsMargins(0, 0, 0, 0)
        self.card = QGroupBox("Автоматичні профілі за процесами")
        root.addWidget(self.card)
        box = QVBoxLayout(self.card)
        box.setSpacing(10)
        self.enabled = QCheckBox("Увімкнути профілі за запущеними програмами")
        self.enabled.setChecked(str(settings.value("appProfilesEnabled", "false")).lower() in ("true", "1"))
        box.addWidget(self.enabled)
        self.table = QTableWidget(0, 4)
        self.table.setObjectName("applicationRuleTable")
        self.table.setHorizontalHeaderLabels(["EXE", "Профіль", "Пріоритет", ""])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumWidth(0)
        self.table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setMinimumSectionSize(55)
        box.addWidget(self.table)

        actions = ActionFlowLayout()
        self.add_button = QPushButton("Додати правило")
        self.add_button.clicked.connect(lambda: self.add_rule())
        actions.addWidget(self.add_button)
        self.simulate_button = QPushButton("Симулювати запуск процесу")
        self.simulate_button.clicked.connect(self.simulate)
        actions.addWidget(self.simulate_button)
        box.addLayout(actions)
        note = QLabel("Тимчасові профілі RTCURVE. Без запису кривої в NVS; за втрати оновлень ESP32 повертається до базової кривої.")
        note.setWordWrap(True)
        note.setProperty("role", "minor")
        box.addWidget(note)
        footer = QHBoxLayout()
        self.status = QLabel("Зміни зберігаються на ПК")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setProperty("role", "minor")
        footer.addWidget(self.status, 1)
        self.save_button = QPushButton("Зберегти правила")
        self.save_button.setProperty("role", "primary")
        self.save_button.clicked.connect(self._save)
        footer.addWidget(self.save_button)
        box.addLayout(footer)
        for rule in self.rules:
            self.add_rule(rule)
        self._fit_table()

    def add_rule(self, rule=None):
        if len(self.rows) >= self.MAX_RULES:
            return
        row = self.table.rowCount()
        self.table.insertRow(row)
        executable = QLineEdit(rule.executable if rule else "")
        executable.setPlaceholderText("application.exe")
        executable.setAccessibleName("EXE")
        executable.setMaxLength(128)
        exe_cell = QWidget()
        exe_layout = QHBoxLayout(exe_cell)
        exe_layout.setContentsMargins(3, 2, 3, 2)
        exe_layout.setSpacing(4)
        exe_layout.addWidget(executable, 1)
        browse = QPushButton("…")
        browse.setToolTip("Обрати EXE")
        browse.setAccessibleName("Обрати EXE")
        browse.clicked.connect(lambda _=False, field=executable: self._browse(field))
        exe_layout.addWidget(browse)
        profile = QComboBox()
        profile.setAccessibleName("Профіль")
        profile.addItems(list(PRESETS))
        profile.setCurrentText(rule.profile if rule else "Performance")
        priority = QSpinBox()
        priority.setAccessibleName("Пріоритет")
        priority.setRange(0, 100)
        priority.setValue(rule.priority if rule else 5)
        remove = QPushButton("Видалити")
        remove.setToolTip("Видалити правило")
        remove.clicked.connect(lambda _=False, field=executable: self._remove(field))
        for col, widget in enumerate((exe_cell, profile, priority, remove)):
            self.table.setCellWidget(row, col, widget)
        self.rows.append((executable, profile, priority))
        self._fit_table()
        if rule is None:
            self.status.setText("Локальна чернетка")
            executable.setFocus()

    def _fit_table(self):
        count = self.table.rowCount()
        self.table.setFixedHeight(self.table.horizontalHeader().sizeHint().height() +
                                  max(1, min(count, 8)) * 40 + 8)
        self.add_button.setEnabled(count < self.MAX_RULES)
        self.table.resizeColumnToContents(1)
        self.table.resizeColumnToContents(2)
        self.table.resizeColumnToContents(3)

    def _browse(self, field):
        path, _ = QFileDialog.getOpenFileName(self, "Оберіть програму", "", "Windows EXE (*.exe)")
        if path:
            field.setText(PureWindowsPath(path).name)

    def _remove(self, field):
        row = next((i for i, fields in enumerate(self.rows) if fields[0] is field), -1)
        if row >= 0:
            self.rows.pop(row)
            self.table.removeRow(row)
            self._fit_table()
            self.status.setText("Локальна чернетка")

    def _draft(self):
        for _, _, priority in self.rows:
            priority.interpretText()
        return [AppRule(exe.text(), profile.currentText(), priority.value())
                for exe, profile, priority in self.rows]

    def simulate(self):
        # A local hypothetical evaluation of the exact production policy.
        # Do not launch a process, change a profile, send a command or save.
        if not self.enabled.isChecked():
            self.status.setText("Спочатку увімкни профілі")
            return
        try:
            rules = loads(dumps(self._draft()))
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if not rules:
            self.status.setText("Немає правил")
            return
        running = {r.executable for r in rules}
        policy = ApplicationProfilePolicy(dwell_seconds=0)
        policy.consider(rules, running, now=0)
        result = policy.consider(rules, running, now=0)
        self.status.setText(f"Симуляція всіх EXE: {result.executable} → {result.profile} · без команд ESP32")

    def _save(self):
        try:
            payload = dumps(self._draft())
            rules = loads(payload)
        except ValueError as exc:
            self.status.setText("Перевір EXE та дублікати: " + str(exc))
            return
        self.settings.setValue("appProfileRulesV1", payload)
        self.settings.setValue("appProfilesEnabled", self.enabled.isChecked())
        self.rules = list(rules)
        for rule, (exe, _, _) in zip(rules, self.rows):
            exe.setText(rule.executable)
        self.changed()
        self.status.setText("Правила збережено на ПК")
        if not self.embedded:
            self.accept()

    def reject(self):
        if not self.embedded:
            super().reject()
