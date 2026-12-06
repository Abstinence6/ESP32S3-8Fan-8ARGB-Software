"""Cooling benchmark workspace: live diagnostics only, executable offline demo."""
from __future__ import annotations

from collections.abc import Callable
from time import monotonic

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QGroupBox, QHBoxLayout, QLabel, QListWidget, QPushButton, QVBoxLayout,
)

if __package__:
    from .benchmark_cooling import Phase, TrialKind
    from .benchmark_workflow import BenchmarkWorkflow, SimulatedBenchmarkTransport, demo_plan
    from .device_readback import ReadbackSnapshot, SNAPSHOT_TTL
else:
    from benchmark_cooling import Phase, TrialKind
    from benchmark_workflow import BenchmarkWorkflow, SimulatedBenchmarkTransport, demo_plan
    from device_readback import ReadbackSnapshot, SNAPSHOT_TTL


_KINDS = {TrialKind.BASELINE: 'База', TrialKind.CANDIDATE: 'Кандидат',
          TrialKind.CONFIRMATION: 'Підтвердження'}


def _wrapped(text=''):
    label = QLabel(text)
    label.setWordWrap(True)
    return label


class BenchmarkCoolingDialog(QDialog):
    def __init__(self, readback: Callable[[], ReadbackSnapshot | None], parent=None):
        super().__init__(parent)
        self.setWindowTitle('Бенчмарк охолодження')
        self.resize(630, 480)
        self._readback = readback
        self.workflow: BenchmarkWorkflow | None = None
        root = QVBoxLayout(self)
        live = QGroupBox('Реальний ПК та ESP32 · лише діагностика')
        live_layout = QVBoxLayout(live)
        self.live_evidence = _wrapped()
        live_layout.addWidget(self.live_evidence)
        self.live_blockers = _wrapped(
            'Для запуску потрібні: свіжі температура, навантаження, потужність і явний стан '
            'теплового тротлінгу CPU та GPU; час вимірювання й підтверджена справність TACH '
            'кожного каналу; ексклюзивне керування ESP32 з автоматичним відновленням після втрати зв’язку.'
        )
        live_layout.addWidget(self.live_blockers)
        # No signal and no live transport adapter: diagnostic evidence is not authorization.
        self.live_start = QPushButton('Почати реальний бенчмарк')
        self.live_start.setEnabled(False)
        live_layout.addWidget(self.live_start)
        root.addWidget(live)

        demo = QGroupBox('Демонстрація · лише симульовані дані')
        demo_layout = QVBoxLayout(demo)
        demo_layout.addWidget(_wrapped(
            'Дві тестові групи: впуск FAN 1–2, випуск FAN 3. База → кандидат → повтор переможця. '
            'Запускати зовнішній бенчмарк не потрібно. Для кожного прогону зачекай щонайменше '
            '5 секунд, тоді познач його завершеним.'
        ))
        actions = QHBoxLayout()
        self.demo_start = QPushButton('Почати демо')
        self.demo_start.setProperty('role', 'primary')
        self.demo_finish = QPushButton('Позначити завершеним')
        self.demo_cancel = QPushButton('Скасувати демо')
        self.demo_start.clicked.connect(self._start)
        self.demo_finish.clicked.connect(self._finish)
        self.demo_cancel.clicked.connect(self._cancel)
        for button in (self.demo_start, self.demo_finish, self.demo_cancel):
            actions.addWidget(button)
        demo_layout.addLayout(actions)
        self.demo_status = _wrapped()
        demo_layout.addWidget(self.demo_status)
        self.results = QListWidget()
        self.results.setAccessibleName('Результати симульованих прогонів')
        self.results.setMinimumHeight(92)
        demo_layout.addWidget(self.results)
        root.addWidget(demo, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self._poll)
        self._render()

    def showEvent(self, event):
        super().showEvent(event)
        self._render()
        self.timer.start()

    def done(self, result):
        self.timer.stop()
        self._cancel()
        super().done(result)

    def _start(self):
        if self.workflow is None or self.workflow.plan.progress.phase not in (Phase.READY, Phase.RUNNING):
            self.workflow = BenchmarkWorkflow(demo_plan(), SimulatedBenchmarkTransport(), clock=monotonic)
            self.results.clear()
        self.workflow.start()
        self._render()

    def _finish(self):
        if self.workflow is not None:
            self.workflow.finish()
        self._render()

    def _cancel(self):
        if self.workflow is not None:
            self.workflow.cancel()
        self._render()

    def _poll(self):
        if self.workflow is not None:
            self.workflow.poll()
        self._render()

    @staticmethod
    def _duties(plan, duties):
        return ' · '.join(f'{group.name} {duty}%' for group, duty in zip(plan.groups, duties))

    def _render(self):
        snapshot = self._readback()
        if snapshot is not None and 0 <= monotonic() - snapshot.received_at < SNAPSHOT_TTL:
            text = f'ESP32 READBACK: {len(snapshot.rows)}/8 рядків. Це не підтвердження свіжості TACH або права керування.'
        else:
            text = 'Повного актуального ESP32 READBACK немає.'
        self.live_evidence.setText(text)
        workflow = self.workflow
        plan = workflow.plan if workflow else None
        progress = plan.progress if plan else None
        trial = progress.active_trial if progress else None
        pending = plan.next_trial if plan else None
        self.demo_start.setEnabled(trial is None)
        self.demo_start.setText('Наступний прогін' if pending else 'Почати демо')
        self.demo_finish.setEnabled(trial is not None)
        self.demo_cancel.setEnabled(trial is not None or pending is not None)
        if workflow is None or plan is None or progress is None:
            self.demo_status.setText('Готово до демонстрації. Реальні вентилятори не змінюються.')
            return
        for result in plan.results[self.results.count():]:
            detail = (str(result.rejection) if result.rejection else
                      f'мін. запас {result.metrics.score_c:.1f} °C' if result.metrics else '—')
            self.results.addItem(f'{_KINDS[result.trial.kind]} · {self._duties(plan, result.trial.group_duties)} · {detail}')
        restored = ' Початкові режими підтверджено через READBACK.' if workflow.restored else ''
        if workflow.error:
            status = f'Зупинено: {workflow.error}.'
        elif trial:
            status = (f'{_KINDS[trial.kind]} {trial.number}/{progress.total_runs} · '
                      f'{self._duties(plan, trial.group_duties)}. PWM підтверджено; '
                      f'зразків після прогріву: {progress.measurement_samples}.')
        elif workflow.recommendation is not None:
            status = (f'Результат демо: {self._duties(plan, workflow.recommendation)}. '
                      'Нічого не застосовано й не збережено.')
        elif pending:
            status = f'Далі: {_KINDS[pending.kind]} · {self._duties(plan, pending.group_duties)}.'
        elif progress.phase is Phase.CANCELLED:
            status = 'Скасовано. Рекомендації немає.'
        else:
            status = f'Рекомендації немає: {progress.reason}.'
        self.demo_status.setText(status + restored)
