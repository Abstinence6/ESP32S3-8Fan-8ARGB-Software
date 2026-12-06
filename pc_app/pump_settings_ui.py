"""Pump diagnostics and explicit, readback-verified direct USB commissioning."""
from dataclasses import dataclass
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QHBoxLayout, QLabel, QMessageBox, QPushButton, QSpinBox,
                               QVBoxLayout)

from device_readback import SNAPSHOT_TTL
from network_diagnostics import device_id
from pump_protocol import CHANNELS, PumpFrame, valid_settings

TIMEOUT = 3.0
STALE = 15.0
STATES = {
    'off': 'Не призначено · звичайний FAN',
    'starting': 'Пуск на 100% · очікуємо новий зразок TACH',
    'running': 'TACH перевірено · не є підтвердженням потоку',
    'fault': 'Зафіксована помилка TACH · перевір помпу перед скиданням',
    'paused': 'Призупинено глобальним захистом / режимом очікування',
    'config_fault': 'Помилка конфігурації · звичайне керування заблоковано',
}


def fields(line):
    pairs = [part.split('=', 1) for part in line.split() if '=' in part]
    data = dict(pairs)
    return data if len(data) == len(pairs) else {}


def number(data, key, low, high):
    value = data[key]
    if not (value.isascii() and value.isdecimal() and len(value) <= 10):
        raise ValueError(key)
    value = int(value)
    if not low <= value <= high:
        raise ValueError(key)
    return value


@dataclass(frozen=True)
class Target:
    board: str
    hz: int
    dc_ready: bool
    ppr: int
    pwm_pin: int
    tach_pin: int
    available: bool
    pump: tuple[int, int, bool]


class PumpSettings(QDialog):
    def __init__(self, controller):
        super().__init__(controller)
        self.controller = controller
        self.setWindowTitle('Помпа · налаштування та діагностика')
        self.resize(620, 440)
        layout = QVBoxLayout(self)
        self.connection = QLabel()
        self.live = QLabel()
        self.target_label = QLabel()
        self.result = QLabel()
        self.result.setProperty('role', 'minor')
        self.notice = QLabel(
            'Контролер перевіряє TACH, а не потік рідини. Загальне вимкнення FAN або очікування ПК '
            'можуть зупинити помпу. Перед налаштуванням увімкни загальний FAN, від’єднай LAN Control '
            'і підключи плату напряму через USB (без агента).')
        for label in (self.connection, self.live, self.target_label, self.result, self.notice):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.connection)
        form = QFormLayout()
        self.channel = QComboBox()
        for ch in sorted(CHANNELS):
            self.channel.addItem(f'FAN {ch:02d}', ch)
        form.addRow('Вихід', self.channel)
        form.addRow('Стан помпи', self.live)
        form.addRow('Перевірений канал', self.target_label)
        self.min_rpm = QSpinBox()
        self.min_rpm.setRange(0, 25000)
        self.min_rpm.setSpecialValueText('Вкажи 60–25000')
        self.min_rpm.setSuffix(' RPM')
        form.addRow('Мінімальні оберти TACH', self.min_rpm)
        self.run_pwm = QSpinBox()
        self.run_pwm.setRange(1, 100)
        self.run_pwm.setSuffix(' %')
        self.run_pwm.setValue(100)
        form.addRow('Кваліфікований робочий PWM', self.run_pwm)
        layout.addLayout(form)
        layout.addWidget(self.notice)
        buttons = QHBoxLayout()
        self.check = QPushButton('Перевірити канал')
        self.save = QPushButton('Призначити / оновити роль…')
        self.save.setProperty('role', 'primary')
        self.remove = QPushButton('Прибрати роль…')
        for btn in (self.check, self.save, self.remove):
            buttons.addWidget(btn)
        layout.addLayout(buttons)
        layout.addWidget(self.result)
        layout.addStretch()
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        self.channel.currentIndexChanged.connect(self._selection_changed)
        self.min_rpm.valueChanged.connect(self._render)
        self.run_pwm.valueChanged.connect(self._render)
        self.check.clicked.connect(self._check)
        self.save.clicked.connect(lambda: self._confirm(False))
        self.remove.clicked.connect(lambda: self._confirm(True))
        self.reset()

    def reset(self, message=''):
        self.port = self.controller.port
        self.probing = self.port is not None
        self.supported = False
        self.board = None
        self.records = {}
        self.received_at = float('-inf')
        self.quarantined = False
        self.target = None
        self._target_checked_at = float('-inf')
        self._consent_open = False
        self.message = message
        self._idle()
        self._notify()

    def _idle(self):
        self.phase = None
        self.deadline = None
        self.frame = None
        self.expected = None
        self.context = None
        self.evidence = {}

    @property
    def busy(self):
        return self.phase is not None and self.phase != 'scan'

    @property
    def fresh(self):
        return bool(self.records and time.monotonic() - self.received_at < STALE)

    def set_version(self, data):
        if self.port is not self.controller.port:
            self.reset()
        supported = data.get('PUMP_NVS') == '1'
        board = device_id(data.get('DEVICE_ID'))
        if self.supported and (not supported or board != self.board):
            self.reset('Ідентичність контролера змінилася. Перепідключи USB перед змінами.')
            self.quarantined = True
        self.supported, self.board = supported, board
        self.probing = False
        self._notify()
        if supported and not self.records:
            self.poll()

    def _paused(self):
        dashboard = self.controller.dashboard
        return bool(dashboard.maintenance_panel.busy() or dashboard.profile_operation.busy)

    def poll(self):
        if self.port is not self.controller.port:
            self.reset()
        self._advance()
        self._notify()  # also expire the displayed diagnostics and ordinary-write permission
        if self.supported and not (self.phase or self._consent_open or self.quarantined or self._paused()):
            self._query('scan')

    def _advance(self):
        if self.deadline is not None and (time.monotonic() >= self.deadline or self._paused()):
            self.records = {}
            self.target = None
            # No request IDs: on timeout only a new transport can prove no late response remains.
            self.quarantined = True
            self._finish('Немає повної свіжої відповіді. Перепідключи контролер; запис не підтверджено.')

    def _finish(self, message):
        self._idle()
        self.message = message
        self._notify()

    def _send(self, *commands):
        for command in commands:
            if self.port is not self.controller.port or not self.controller.send(command, pump_session=self):
                if self.port is not None:
                    self.records = {}
                    self.target = None
                    self.quarantined = True
                    self._finish('Передавання перервано. Перепідключи контролер; запис не підтверджено.')
                return False
        return True

    def _query(self, phase, channel=None):
        self.phase = phase
        self.frame = PumpFrame(CHANNELS if channel is None else frozenset({channel}))
        self.deadline = time.monotonic() + TIMEOUT
        self._send('PUMP?' if channel is None else f'PUMP? {channel}')
        self._render()

    def show_for_channel(self, ch):
        if not self.busy and not self._consent_open:
            self.channel.setCurrentIndex(self.channel.findData(ch))
        self.open()
        self._render()

    def _selection_changed(self):
        self.target = None
        self.min_rpm.setValue(0)
        self.run_pwm.setValue(100)
        self.message = ''
        self._render()

    def _check(self):
        self._begin_check()

    def _begin_check(self, expected=None):
        self._advance()
        identity = self.controller.pump_usb_identity()
        if (not self.supported or self.phase or self.quarantined or self._paused()
                or not self.board or identity is None):
            self.message = 'Потрібен підтверджений прямий USB; зачекай завершення інших запитів.'
            self._render()
            return
        self.expected = expected
        self.context = (self.channel.currentData(), identity, self.board)
        self.message = 'Читаємо плату, канал та стан ESP32…'
        # The selected, terminated PUMP response fences earlier untracked TYPE/CONFIG/STATUS replies.
        self._query('barrier', self.context[0])

    def _confirm(self, removing):
        target = self.target
        ch = self.channel.currentData()
        if not (self.remove if removing else self.save).isEnabled() or target is None:
            return
        action = ('Від’єднай або знеструм помпу перед видаленням ролі. '
                  'Це НЕ вимикає живлення: після зняття ролі ESP32 поверне вихід до звичайного FAN Auto.'
                  if removing else
                  f'Мінімум {self.min_rpm.value()} RPM · робочий PWM {self.run_pwm.value()}%.\n\n'
                  'Підтверди, що на цій платі перевірено напругу, сталий і пусковий струм, '
                  'нагрів ключа, перехідні процеси, TACH/PPR та поведінку при скиданні, '
                  'а помпа й ключ придатні для цієї частоти й робочого PWM (також при 100%). '
                  'Не використовуй цей режим для 4-pin PWM-помпи чи для помпи, яка не допускає PWM живлення.')
        limits = (0, 0) if removing else (self.min_rpm.value(), self.run_pwm.value())
        port = self.port
        self._consent_open = True
        try:
            answer = QMessageBox.warning(
                self, 'Підтвердити налаштування помпи',
                f'ESP32 {target.board} · FAN {ch:02d} · {target.hz} Гц · PPR {target.ppr}\n\n{action}',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
        finally:
            self._consent_open = False
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self.controller.port is not port or self.target is not target or self.channel.currentData() != ch:
            return
        self._begin_check((target, *limits))

    def observe(self, line):
        self._advance()
        if self.port is not self.controller.port:
            return False
        if line == 'OK PUMP' or line.startswith('ERR PUMP '):
            if self.phase == 'ack':
                if line == 'OK PUMP':
                    self._query('verify', self.context[0])
                else:
                    self.target = None
                    self._finish(f'ESP32 відхилив запис: {line}')
            return True
        if line == 'PUMP_END':
            if self.frame is not None:
                rows = self.frame.finish()
                self.frame = None
                self._complete_frame(rows)
            return True
        if line == 'PUMP' or line.startswith('PUMP '):
            if self.frame is not None:
                self.frame.add(line)
            return True
        if self.phase == 'preflight':
            words = line.split(maxsplit=2)
            ch = str(self.context[0])
            if len(words) >= 2:
                if words[0] == 'FW' and words[1].startswith('VERSION='):
                    self._evidence('version', line)
                elif words[:2] in (['TYPE', ch], ['CONFIG', ch]):
                    self._evidence(words[0], line)
                elif words[:2] in (['GPIO', 'PWM'], ['GPIO', 'TACH']):
                    self._evidence(words[1], line)
                elif words[0] in {'GPIO_END', 'PCSTBY'}:
                    self._evidence(words[0], line)
                elif words[0] == 'CH' and words[1] in '12345678' and len(words[1]) == 1:
                    self._evidence('CH' + words[1], line)
        return False

    def _evidence(self, key, line):
        self.evidence[key] = '' if key in self.evidence else line

    def _complete_frame(self, rows):
        phase = self.phase
        if rows is None:
            self.records = {}
            self.target = None
            self._finish('Неповна або некоректна відповідь PUMP_END; запис не підтверджено.')
            return
        if phase == 'barrier':
            ch = self.context[0]
            self.phase = 'preflight'
            self.frame = PumpFrame(CHANNELS)
            self.deadline = time.monotonic() + TIMEOUT
            self._send('VERSION?', f'TYPE? {ch}', f'CONFIG {ch}', 'GPIO?', 'PCSTBY?', 'STATUS', 'PUMP?')
            return
        if phase in {'scan', 'preflight'}:
            self.records = rows
            self.received_at = time.monotonic()
        if phase == 'scan':
            self._finish(self.message)
        elif phase == 'preflight':
            self._complete_check()
        elif phase == 'verify':
            ch = self.context[0]
            _, rpm, pwm = self.expected
            self.records = {**self.records, **rows}
            self.target = None
            if not self._same_connection() or not rows[ch].confirms(rpm, pwm):
                self._finish('Readback не збігається: запис не підтверджено. Перевір фактичний стан ESP32.')
            elif rpm:
                self._finish('Налаштування підтверджено через ESP32. Стан пуску / TACH наведено окремо.')
            else:
                self._finish('Роль прибрано (підтверджено). Це не команда вимкнення живлення.')
            # Update the ordinary-control presentation promptly after a role change.
            self.controller.send('STATUS')

    def _same_connection(self):
        if self.context is None:
            return False
        _, usb, board = self.context
        return (usb is not None and self.port is self.controller.port and self.board == board
                and self.controller.pump_usb_identity() == usb)

    def _read_target(self):
        ch, _, board = self.context
        raw = self.evidence
        version, cfg, fan_type = (fields(raw[key]) for key in ('version', 'CONFIG', 'TYPE'))
        status = [fields(raw[f'CH{n}']) for n in sorted(CHANNELS)]
        if (not self._same_connection() or version.get('PUMP_NVS') != '1'
                or device_id(version.get('DEVICE_ID')) != board):
            raise ValueError('Змінилася плата або можливості прошивки.')
        if any(row.get('MODE') not in {'auto', 'manual', 'rpm', 'pump'} for row in status):
            raise ValueError('Калібрування активне або STATUS неповний.')
        if fields(raw['PCSTBY']).get('FAN') != '0' or self.records[ch].state == 'paused':
            raise ValueError('Виходи FAN у режимі очікування; спочатку віднови живлення.')
        hz = number(version, 'PWM_HZ', 1, 156555)
        ready = number(version, 'DC_READY', 0, 1)
        if ready != number(fan_type, 'DC_HW', 0, 1):
            raise ValueError('Стан DC-захисту не збігається.')
        type3 = number(fan_type, 'SET', 2, 3) == number(cfg, 'TYPE', 2, 3) == 3
        tach = number(fan_type, 'RPM_OK', 0, 1)
        ppr = number(cfg, 'PPR', 1, 12)
        pwm_pin, tach_pin = (self._pin(raw[key], ch) for key in ('PWM', 'TACH'))
        pins_applied = fields(raw['GPIO_END']).get('REBOOT') == '0'
        record = self.records[ch]
        available = (record.available and type3 and tach and pwm_pin and tach_pin and pins_applied
                     and status[ch - 1].get('AVAILABLE') == '1'
                     and status[ch - 1].get('FAULT') == '0' and record.state != 'config_fault')
        return Target(board, hz, bool(ready), ppr, pwm_pin, tach_pin, bool(available),
                      (record.min_rpm, record.run_pwm, record.provisioned))

    @staticmethod
    def _pin(line, ch):
        pins = line.split()[2:]
        if len(pins) != 8:
            raise ValueError('Неповна конфігурація GPIO.')
        return number({'GPIO': pins[ch - 1]}, 'GPIO', 0, 48)

    def _complete_check(self):
        try:
            target = self._read_target()
        except (KeyError, ValueError) as exc:
            self.target = None
            self._finish(f'Канал не перевірено: {exc}')
            return
        if self.expected is None:
            self.target = target
            self._target_checked_at = time.monotonic()
            self.min_rpm.setValue(target.pump[0])
            self.run_pwm.setValue(target.pump[1] if target.dc_ready and target.pump[1] else 100)
            self._finish('Канал прочитано.' if target.available else
                         'Призначення заблоковано: перевір GPIO, TYPE 3, TACH і аварії.')
            return
        reviewed, rpm, pwm = self.expected
        if (target != reviewed or (rpm and (not target.available or not valid_settings(rpm, pwm)
                                            or not target.dc_ready and pwm != 100))
                or not rpm and not target.pump[2]):
            self.target = None
            self._finish('Канал або умови змінилися після підтвердження. Запис не надіслано.')
            return
        ch = self.context[0]
        self.phase = 'ack'
        self.deadline = time.monotonic() + TIMEOUT
        self.message = 'Очікуємо підтвердження ESP32 і незалежний readback…'
        self._send(f'PUMP SET {ch} {rpm} {pwm} CONFIRM' if rpm else f'PUMP OFF {ch} CONFIRM')
        self._render()

    def permits_write(self, command):
        if (self.phase != 'ack' or self.context is None or self.expected is None
                or not self._same_connection() or self._paused()):
            return False
        _, rpm, pwm = self.expected
        ch = self.context[0]
        return command == (f'PUMP SET {ch} {rpm} {pwm} CONFIRM' if rpm else f'PUMP OFF {ch} CONFIRM')

    def _notify(self):
        self._render()
        self.controller.refresh_pump_controls()

    def _render(self):
        direct = self.board and self.controller.pump_usb_identity() if self.isVisible() else None
        if direct:
            connection = f'ESP32 {self.board} · прямий USB'
        elif getattr(self.port, 'is_proxy', False):
            connection = 'Лише читання через агент. Для змін зупини агент FanARGB і підключись через COM напряму.'
        else:
            connection = 'Діагностика · зміни лише через підтверджений прямий USB'
        self.connection.setText(connection)
        row = self.records.get(self.channel.currentData()) if self.fresh else None
        if row:
            live = STATES[row.state] if row.available else 'Немає фізичного виходу · ' + STATES[row.state]
            if row.min_rpm or row.run_pwm:
                live += f'\nЗбережено: {row.min_rpm} RPM / {row.run_pwm}% PWM'
            live += self._live_readback(row)
        else:
            live = 'Немає свіжої повної відповіді ESP32'
        self.live.setText(live)
        self.result.setText(self.message)
        target = self.target
        self.target_label.setText(
            f'{target.hz} Гц · PPR {target.ppr} · GPIO PWM {target.pwm_pin}, TACH {target.tach_pin}'
            + ('' if target.dc_ready else ' · DC-захист: тільки 100%') if target else '—')
        can_check = bool(self.supported and direct and not (self.quarantined or self.phase or self._paused()))
        self.check.setEnabled(can_check)
        reviewed = bool(can_check and target and row and time.monotonic() - self._target_checked_at < STALE)
        can_edit = bool(reviewed and target.available)
        self.min_rpm.setEnabled(can_edit)
        self.run_pwm.setEnabled(can_edit and target.dc_ready)
        self.save.setEnabled(can_edit and valid_settings(self.min_rpm.value(), self.run_pwm.value())
                             and (target.dc_ready or self.run_pwm.value() == 100))
        self.remove.setEnabled(bool(reviewed and row.provisioned))
        self.channel.setEnabled(not self.busy)

    def refresh_live(self):
        if self.isVisible():
            self._render()

    def _live_readback(self, expected):
        snapshot = self.controller.dashboard.diagnostics.readback.model.snapshot
        if snapshot is None or time.monotonic() - snapshot.received_at >= SNAPSHOT_TTL:
            return ''
        row = next((r for r in snapshot.rows if r.channel == self.channel.currentData() and r.mode == 'pump'), None)
        if (row is None or row.pump_state != expected.state
                or row.pump_min_rpm != (expected.min_rpm or None)
                or row.pump_run_pwm != (expected.run_pwm or None)):
            return ''
        pwm = '—' if row.pwm is None else f'{row.pwm}%'
        rpm = '—' if row.rpm is None else str(row.rpm)
        return f'\nЗастосовано: {pwm} PWM · дійсний TACH: {rpm} RPM'
