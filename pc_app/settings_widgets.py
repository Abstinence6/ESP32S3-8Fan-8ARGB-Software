"""Desktop preferences for opt-in Windows autostart and cooling automation."""
from __future__ import annotations

from PySide6.QtCore import QProcess, QTimer, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
    QMenu, QMessageBox, QPushButton, QVBoxLayout, QFrame,
)

try:
    from .responsive_layout import ActionFlowLayout
    from .autostart import (
        GUI_TASK_NAME, build_install_script, build_remove_script, build_status_script,
        build_test_script, invoke_uac, packaged_executable, parse_scheduler_tasks, scheduler_command,
    )
except ImportError:
    from responsive_layout import ActionFlowLayout
    from autostart import (
        GUI_TASK_NAME, build_install_script, build_remove_script, build_status_script,
        build_test_script, invoke_uac, packaged_executable, parse_scheduler_tasks, scheduler_command,
    )


def _enabled(value) -> bool:
    return str(value).lower() in ("true", "1", "yes")


class DesktopSettingsPanel(QGroupBox):
    def __init__(self, controller):
        super().__init__("Автоматизація Windows")
        self.controller = controller
        self._scheduler_process: QProcess | None = None
        self._scheduler_shown = False
        layout = QVBoxLayout(self)
        self.check_updates = QPushButton("Перевірити оновлення")
        self.check_updates.setToolTip("Перевірити нову версію FanARGBControl для Windows на GitHub Releases")
        self.check_updates.clicked.connect(self._check_updates)
        update_row=ActionFlowLayout()
        update_row.addWidget(self.check_updates)
        layout.addLayout(update_row)
        self.smoothing = QCheckBox("Згладжувати зниження температури (підвищення — негайно)")
        self.smoothing.setChecked(_enabled(controller.settings.value("smoothTemperatures", "true")))
        self.smoothing.toggled.connect(
            lambda v: controller.settings.setValue("smoothTemperatures", v))
        layout.addWidget(self.smoothing)

        self.auto_profiles = QCheckBox("Автоматичні профілі: Gaming / Work / Night")
        self.auto_profiles.setChecked(_enabled(controller.settings.value("autoProfiles", "false")))
        self.auto_profiles.toggled.connect(self._toggle_profiles)
        self.auto_profiles.setToolTip(
            "GPU ≥70% → Performance; звичайна робота → Balanced; 23:00–07:00 → Silent. "
            "Профіль записується в ESP NVS лише після 40 секунд стабільності "
            "та не частіше ніж раз на 15 хвилин.")
        layout.addWidget(self.auto_profiles)

        self.minimize_tray = QCheckBox("Під час закриття згортати в трей замість виходу")
        self.minimize_tray.setChecked(_enabled(controller.settings.value("minimizeToTray", "false")))
        self.minimize_tray.toggled.connect(
            lambda v: controller.settings.setValue("minimizeToTray", v))
        layout.addWidget(self.minimize_tray)
        # Windows notification balloons have been removed. Faults remain in
        # diagnostics, telemetry and journal instead of interrupting the user.

        note = QLabel(
            "Автозапуск через Windows Task Scheduler. Для режимів адміністратора потрібен UAC; "
            "пароль не зберігається. Для звичайного GUI можна вибрати Limited."
        )
        note.setWordWrap(True)
        note.setMinimumWidth(0)
        line=QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(line)
        form=QFormLayout()
        self.start_mode = QComboBox()
        self.start_mode.addItem("GUI · у треї (Limited)", "gui-limited")
        self.start_mode.addItem("GUI · у треї (адмін)", "gui")
        self.start_mode.addItem("Фоновий агент (адмін)", "agent")
        self.start_mode.setToolTip(note.text())
        note.deleteLater()
        form.addRow("Режим автозапуску",self.start_mode)
        layout.addLayout(form)
        self.autostart_actions=ActionFlowLayout()
        self.install_start_button = QPushButton("Увімкнути автозапуск…")
        self.install_start_button.clicked.connect(self._install)
        self.remove_start_button = QPushButton("Вимкнути адмін-завдання…")
        self.remove_start_button.clicked.connect(self._remove)
        self.check_start_button = QPushButton("Перевірити")
        self.check_start_button.clicked.connect(self._refresh)
        self.test_start_button = QPushButton("Тест запуску GUI…")
        self.test_start_menu = QMenu(self.test_start_button)
        self.test_start_button.setMenu(self.test_start_menu)
        self.test_start_button.setEnabled(False)
        self.test_start_button.setToolTip("Лише готове GUI-завдання з тим самим встановленим EXE")
        for button in (self.install_start_button,self.remove_start_button,self.check_start_button,self.test_start_button):
            self.autostart_actions.addWidget(button)
        layout.addLayout(self.autostart_actions)
        self.start_status = QLabel("Статус не перевірено")
        self.start_status.setProperty("role","minor")
        self.start_status.setWordWrap(True)
        self.start_status.setMinimumWidth(0)
        self.start_status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.start_status)
        self.scheduler_feedback = QLabel()
        self.scheduler_feedback.setWordWrap(True)
        self.scheduler_feedback.setMinimumWidth(0)
        self.scheduler_feedback.setTextFormat(Qt.TextFormat.PlainText)
        self.scheduler_feedback.hide()
        layout.addWidget(self.scheduler_feedback)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._scheduler_shown:
            self._scheduler_shown = True
            self._refresh()

    def _check_updates(self) -> None:
        updater = getattr(self.controller, "startup_updater", None)
        if updater is None:
            QMessageBox.information(self, "Оновлення", "Механізм оновлення ще не готовий.")
            return
        updater.check_manual()

    def _toggle_profiles(self, enabled: bool) -> None:
        if enabled:
            answer = QMessageBox.warning(
                self, "Автоматичне охолодження",
                "Автоматичні профілі можуть змінювати криві 8 вентиляторів "
                "і записувати їх в ESP32 NVS. Програмний захист PWM залишається. "
                "Увімкнути цю функцію?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self.auto_profiles.blockSignals(True)
                self.auto_profiles.setChecked(False)
                self.auto_profiles.blockSignals(False)
                return
        self.controller.settings.setValue("autoProfiles", enabled)

    def _install(self) -> None:
        try:
            exe = packaged_executable()
            mode = self.start_mode.currentData()
            limited = mode == "gui-limited"
            prompt = (
                f"Створити завдання «{GUI_TASK_NAME}» для поточного користувача без підвищення прав? "
                "Наявне однойменне завдання не замінюється. Вимкнути його можна у Task Scheduler."
                if limited else
                "Створити завдання для поточного користувача з найвищими правами при вході у Windows?\n\n"
                "Шлях EXE має бути постійним і захищеним від заміни. На екрані з'явиться запит UAC."
            )
            if QMessageBox.question(
                self, "Автозапуск", prompt,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
            script = build_install_script(exe, mode)
            if limited:
                self._run_scheduler(script, self._after_scheduler_install)
                return
            invoke_uac(script)
            self._scheduler_note("Запит UAC відкрито; перевір статус після підтвердження")
            QTimer.singleShot(4500, self._refresh)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Автозапуск", str(exc))

    def _remove(self) -> None:
        if QMessageBox.question(
            self, "Вимкнути автозапуск",
            "Видалити лише завдання «FanARGBControl Elevated»? «FanARGBControl GUI» не зміниться.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            invoke_uac(build_remove_script())
            self._scheduler_note("Запит UAC відкрито; перевір статус після підтвердження")
            QTimer.singleShot(4500, self._refresh)
        except OSError as exc:
            QMessageBox.warning(self, "Автозапуск", str(exc))

    def _refresh(self) -> None:
        self._run_scheduler(build_status_script(), self._show_scheduler_status, querying=True)

    def _show_scheduler_status(self, output: str) -> None:
        tasks = parse_scheduler_tasks(output)
        self.start_status.setText("\n\n".join(task.summary() for task in tasks) or "Немає даних про завдання")
        self.test_start_menu.clear()
        try:
            exe = packaged_executable()
        except ValueError:
            return
        for task in tasks:
            if task.can_test_gui(exe):
                action = self.test_start_menu.addAction(task.name)
                action.triggered.connect(lambda _checked=False, selected=task: self._test_task(selected))
        self.test_start_button.setEnabled(not self.test_start_menu.isEmpty())

    def _test_task(self, task) -> None:
        if self._scheduler_process is not None:
            return
        try:
            script = build_test_script(task, packaged_executable())
        except (OSError, ValueError) as exc:
            self._scheduler_note(str(exc))
            return
        if QMessageBox.question(
            self, "Тест через Task Scheduler",
            f"Запустити «{task.name}» через Task Scheduler зараз?\n{task.executable}\n\n"
            "Це не змінить завдання й не перевіряє тригер входу або його затримку. "
            "Відкритий GUI не закриватиметься; другий екземпляр не відкриється.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self._run_scheduler(script, self._after_scheduler_test)

    def _after_scheduler_test(self, _output: str) -> None:
        self._scheduler_note("Scheduler прийняв запит запуску. Це не підтверджує відкриття вікна або запуск при вході.")
        QTimer.singleShot(1000, self, self._refresh)

    def _after_scheduler_install(self, _output: str) -> None:
        self._scheduler_note("Запит реєстрації Limited виконано; зчитуємо завдання зі Scheduler.")
        self._refresh()

    def _scheduler_note(self, message: str) -> None:
        self.scheduler_feedback.setText(message)
        self.scheduler_feedback.show()

    def _run_scheduler(self, script, on_success, *, querying=False) -> None:
        if self._scheduler_process is not None:
            return
        try:
            program, args = scheduler_command(script)
        except OSError as exc:
            (self.start_status.setText if querying else self._scheduler_note)(str(exc))
            return
        self.test_start_button.setEnabled(False)
        if querying:
            self.test_start_menu.clear()
            self.start_status.setText("Зчитуємо стан Task Scheduler…")
        else:
            self._scheduler_note("Очікуємо відповідь Task Scheduler…")
        buttons = (self.check_start_button, self.install_start_button, self.remove_start_button)
        for button in buttons:
            button.setEnabled(False)
        process = self._scheduler_process = QProcess(self)
        timeout = QTimer(process)
        timeout.setSingleShot(True)
        timeout.timeout.connect(process.kill)

        def close_on_destroy():
            # Closing can emit finished; don't update controls during teardown.
            process.blockSignals(True)
            process.close()

        self.destroyed.connect(close_on_destroy)

        def finish(ok, failure=""):
            if self._scheduler_process is not process:
                return
            self.destroyed.disconnect(close_on_destroy)
            timeout.stop()
            self._scheduler_process = None
            for button in buttons:
                button.setEnabled(True)
            output = bytes(process.readAllStandardOutput()).decode("utf-8-sig", errors="replace")
            process.deleteLater()
            try:
                if not ok:
                    raise ValueError(failure or "Scheduler не підтвердив запит (права, стан завдання або час очікування)")
                on_success(output)
            except ValueError as exc:
                (self.start_status.setText if querying else self._scheduler_note)(str(exc))
                if not querying:
                    self._refresh()

        process.finished.connect(lambda code, status: finish(code == 0 and status == QProcess.ExitStatus.NormalExit))
        process.errorOccurred.connect(lambda error: finish(False, "Не вдалося запустити Windows PowerShell")
                                      if error == QProcess.ProcessError.FailedToStart else None)
        timeout.start(10000)
        process.start(program, args)
