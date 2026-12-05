"""Read-only canonical ESP32 view, separate from legacy HEALTH diagnostics."""
from time import monotonic

from PySide6.QtWidgets import QGroupBox, QHeaderView, QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout

try:
    from .device_readback import ReadbackSession
except ImportError:
    from device_readback import ReadbackSession


_STATUS = {
    'disconnected': 'ESP32 відключено.',
    'probing': 'Очікуємо VERSION? від ESP32.',
    'unsupported': 'Прошивка не оголосила READBACK=1. Доступна звичайна діагностика HEALTH.',
    'waiting': 'Очікуємо повний знімок READBACK.',
    'live': 'Актуальний знімок ESP32. «—» означає відсутнє значення або незафіксований захисний стан.',
    'stale': 'Знімок READBACK застарів.',
    'timeout': 'Знімок не підтверджено. Очікуємо READBACK_END або перепідключення.',
    'invalid': 'Знімок READBACK неповний або некоректний.',
    'reset': 'Годинник ESP32 скинуто або переповнено; перевіряємо VERSION? повторно.',
    'paused': 'Зчитування призупинено на час обслуговування прошивки.',
}


def _value(value, suffix=''):
    return '—' if value is None else f'{value}{suffix}'


class DeviceReadbackPanel(QGroupBox):
    def __init__(self, controller):
        super().__init__('ESP32 · запит і застосований стан FAN')
        self.controller = controller
        self.model = ReadbackSession()
        self._shown = None
        layout = QVBoxLayout(self)
        self.label = QLabel(_STATUS[self.model.status])
        self.label.setWordWrap(True)
        layout.addWidget(self.label)
        self.table = QTableWidget(8, 5)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setHorizontalHeaderLabels(
            ['Канал', 'Режим', 'PWM: запит / вихід', 'RPM: ціль / TACH', 'Стан / захист'])
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        for row in range(8):
            for column in range(5):
                self.table.setItem(row, column, QTableWidgetItem(str(row + 1) if column == 0 else '—'))
        self.table.setToolTip('PWM — вихід драйвера; RPM — вимір TACH. Стан захисту не вказує джерело команди.')
        self.table.hide()
        layout.addWidget(self.table)
        self.set_mask(255)

    def set_mask(self, mask):
        for row in range(8):
            self.table.setRowHidden(row, not bool(mask & (1 << row)))
        height = self.table.horizontalHeader().sizeHint().height() + self.table.verticalHeader().length()
        self.table.setFixedHeight(height + 2 * self.table.frameWidth())

    def _paused(self):
        return self.controller.port is not None and self.controller.dashboard.maintenance_panel.busy()

    def _render(self):
        text = _STATUS[self.model.status]
        if self.label.text() != text:
            self.label.setText(text)
        snapshot = self.model.snapshot
        if self._shown is snapshot:
            return
        self._shown = snapshot
        records = {row.channel: row for row in snapshot.rows} if snapshot else {}
        for channel in range(1, 9):
            row = records.get(channel)
            values = (_value(row.mode), f'{_value(row.duty_request, "%")} / {_value(row.pwm, "%")}',
                      f'{_value(row.rpm_request)} / {_value(row.rpm)}', _value(row.reason)) if row else ('—',) * 4
            for column, value in enumerate(values, 1):
                self.table.item(channel - 1, column).setText(value)
        self.table.setVisible(snapshot is not None)

    def reset_session(self):
        self.model.reset(self.controller.port)
        self._render()

    def set_version(self, capability):
        self.model.set_version(self.controller.port, capability)
        self.refresh()

    def refresh(self):
        self.model.advance(self.controller.port, monotonic(), paused=self._paused())
        self._render()

    def poll(self):
        if self.model.status != 'reset':
            self.request()
        elif not self._paused() and self.controller._version_received:
            # The main heartbeat already probes if initial discovery is pending.
            self.controller.send('VERSION?')

    def request(self, channel=None):
        if self._paused():
            self.refresh()
            return False
        command = self.model.begin(self.controller.port, monotonic(), channel)
        self._render()
        return command is not None and self.controller.send(command)

    def handle_line(self, line):
        if line.startswith('8Fan/8ARGB ready | protocol ') and self.controller.port is not None:
            self.model.reset(self.controller.port, device_reset=True)
            self._render()
            return False  # Keep the firmware banner in the console.
        if line not in ('READBACK', 'READBACK_END') and not line.startswith('READBACK '):
            return False
        self.model.observe(self.controller.port, line, monotonic(), paused=self._paused())
        self._render()
        return True
