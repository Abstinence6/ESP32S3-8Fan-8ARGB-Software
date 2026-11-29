"""Game synchronization controller and opt-in settings dialog."""
from __future__ import annotations
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from PySide6.QtCore import QObject,QTimer,Signal
from PySide6.QtWidgets import QDialog,QVBoxLayout,QFormLayout,QLabel,QLineEdit,QCheckBox,QComboBox,QPushButton,QFileDialog,QDialogButtonBox,QMessageBox,QApplication
try:
    from .game_sync import KEY,THEMES,loads,default_config,command,token,config_text,EventReceiver
    from .application_profiles import scan_processes
except ImportError:
    from game_sync import KEY,THEMES,loads,default_config,command,token,config_text,EventReceiver
    from application_profiles import scan_processes

class GameSync(QObject):
    changed=Signal(str)
    def __init__(self,controller):
        super().__init__(controller)
        self.controller=controller;self.supported=False;self.receiver=None
        self.executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix="GameSyncProcess")
        self.future=None;self.running=frozenset();self.scan_at=0.;self.scan_next=0.
        self.active=None;self.last_send=0.;self.last_attempt=0.;self.status="Вимкнено"
        try:self.config=loads(str(controller.settings.value(KEY,"")))
        except (ValueError,TypeError):self.config=default_config()
        self.timer=QTimer(self);self.timer.setInterval(500);self.timer.timeout.connect(self.tick);self.timer.start()
        if self.config["enabled"]:self.start_receiver()
    def message(self,value):
        if self.status!=value:self.status=value;self.changed.emit(value)
    def start_receiver(self):
        if self.config["adapter"]=="process":return
        try:self.receiver=EventReceiver(token(self.controller.settings),self.config["adapter"])
        except OSError:self.message("Локальний порт 8767 зайнятий")
    def stop_receiver(self):
        if self.receiver:self.receiver.close();self.receiver=None
    def configure(self,value):
        c=loads(json.dumps(value))
        self.clear();self.stop_receiver()
        self.config=c;self.controller.settings.setValue(KEY,json.dumps(c))
        self.running=frozenset();self.scan_at=0;self.scan_next=0
        if c["enabled"]:
            self.message("Очікуємо гру");self.start_receiver()
        else:self.message("Вимкнено")
    def set_supported(self,value):
        self.supported=value
        if not value:self.active=None
    def clear(self):
        if self.active is not None and self.controller.port and self.supported:
            self.controller.send(f"FXGAME CLEAR {self.active[0]}")
        self.active=None
    def handle_line(self,line):
        if line.startswith("ERR FXGAME"):
            self.active=None;self.last_attempt=time.monotonic()
            self.message("Група неактивна або команда відхилена; запусти групу в Макеті ПК")
            return True
        if line.startswith("OK FXGAME "):
            if self.active:self.message("Ігрова сцена підтверджена · "+self.active[1])
            return True
        return False
    def tick(self):
        if not self.config["enabled"]:return
        now=time.monotonic()
        if self.future is not None and self.future.done():
            try:self.running=self.future.result();self.scan_at=now
            except (OSError,ImportError,ValueError):self.running=frozenset();self.scan_at=0.
            self.future=None
        if self.future is None and now>=self.scan_next:
            self.future=self.executor.submit(scan_processes);self.scan_next=now+2
        if not self.supported or not self.controller.port:
            self.active=None;self.message("Потрібен ESP32 з FXGAME");return
        shell=self.controller.dashboard
        if shell.studio.active or shell.temperature_argb.active or shell.native_checkbox.isChecked() or self.controller.bridge_checkbox.isChecked():
            self.clear();self.message("Призупинено: інше джерело ARGB");return
        if now-self.scan_at>6 or self.config["executable"] not in self.running:
            self.clear();self.message("Очікуємо гру");return
        theme=self.config["theme"] if self.config["adapter"]=="process" else self.receiver.latest(now) if self.receiver else None
        if theme is None:
            self.clear();self.message("Очікуємо свіжі ігрові події");return
        target=(self.config["slot"],theme)
        if target!=self.active and now-self.last_attempt>=2:
            if self.active and self.active[0]!=target[0]:self.clear()
            self.last_attempt=now
            if self.controller.send(command(*target)):
                self.active=target;self.last_send=now;self.message("Надіслано ігрову сцену · "+theme)
        elif self.active==target and now-self.last_send>=3:
            if self.controller.send(f"FXGAME KEEPALIVE {target[0]}"):self.last_send=now
    def close(self):
        self.timer.stop();self.clear();self.stop_receiver()
        self.executor.shutdown(wait=False,cancel_futures=True)

class GameSyncDialog(QDialog):
    def __init__(self,service,parent=None):
        super().__init__(parent);self.service=service
        self.setWindowTitle("Ігрова синхронізація")
        self.setMinimumWidth(490)
        outer=QVBoxLayout(self)
        note=QLabel("Потрібна активна ARGB-група з вкладки «Макет ПК». Ефект тимчасовий, без запису NVS; після виходу з гри або втрати подій ESP32 повертає базову сцену. Без ін'єкцій у процес гри.")
        note.setWordWrap(True);outer.addWidget(note)
        cfg=service.config
        self.enabled=QCheckBox("Увімкнути ігрову синхронізацію");self.enabled.setChecked(cfg["enabled"]);outer.addWidget(self.enabled)
        form=QFormLayout()
        self.exe=QLineEdit(cfg["executable"]);form.addRow("EXE гри:",self.exe)
        self.adapter=QComboBox()
        for name,value in (("Запущений процес","process"),("Counter-Strike 2 · GSI","cs2"),("Локальні події HTTP","events")):self.adapter.addItem(name,value)
        self.adapter.setCurrentIndex(self.adapter.findData(cfg["adapter"]));form.addRow("Джерело:",self.adapter)
        self.group=QComboBox()
        for i in range(1,9):self.group.addItem(f"Група {i}",i)
        self.group.setCurrentIndex(cfg["slot"]-1);form.addRow("ARGB:",self.group)
        self.theme=QComboBox();self.theme.addItems(list(THEMES));self.theme.setCurrentText(cfg["theme"]);form.addRow("Профіль процесу:",self.theme)
        outer.addLayout(form)
        self.adapter.currentIndexChanged.connect(self._adapter_changed)
        self._adapter_changed()
        export=QPushButton("Експорт конфігурації CS2 GSI…");export.clicked.connect(self.export_cfg);outer.addWidget(export)
        copy=QPushButton("Скопіювати токен локальних подій");copy.clicked.connect(lambda:QApplication.clipboard().setText(token(service.controller.settings)));outer.addWidget(copy)
        self.status=QLabel(service.status);self.status.setWordWrap(True);outer.addWidget(self.status)
        service.changed.connect(self.status.setText)
        footer=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        footer.accepted.connect(self.save);footer.rejected.connect(self.reject);outer.addWidget(footer)
    def _adapter_changed(self):
        self.theme.setEnabled(self.adapter.currentData()=="process")
        if self.adapter.currentData()=="cs2":self.exe.setText("cs2.exe")
    def export_cfg(self):
        path,_=QFileDialog.getSaveFileName(self,"Збережи у game/csgo/cfg","gamestate_integration_fanargb.cfg","Valve config (*.cfg)")
        if not path:return
        try:Path(path).write_text(config_text(token(self.service.controller.settings)),encoding="utf-8")
        except (OSError,ValueError) as exc:QMessageBox.warning(self,"CS2 GSI",str(exc))
        else:self.status.setText("CFG збережено. Перезапусти CS2 після встановлення.")
    def save(self):
        value=dict(version=1,enabled=self.enabled.isChecked(),executable=self.exe.text().strip(),
                   adapter=self.adapter.currentData(),slot=self.group.currentData(),theme=self.theme.currentText())
        try:self.service.configure(value)
        except (ValueError,TypeError) as exc:QMessageBox.warning(self,"Ігрова синхронізація",str(exc));return
        self.accept()
