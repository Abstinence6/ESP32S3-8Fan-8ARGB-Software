"""Maintenance UI: portable settings backup and guarded firmware upgrade."""
from __future__ import annotations
from dataclasses import dataclass, replace
import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from PySide6.QtCore import QThread, Signal, QTimer, Qt
from PySide6.QtWidgets import (
    QFileDialog, QGroupBox, QHBoxLayout, QLabel,
    QMessageBox, QProgressBar, QPushButton, QVBoxLayout, QSizePolicy, QWidget, QMenu,
)

try:
    from .config_backup import to_json, from_json, restore_settings
    from .firmware_update import inspect_flash_image, flash_firmware, flash_preflight
    from .serial_owner import SerialProxyClient
    from .network_diagnostics import device_id
    from .github_update_ui import GitHubUpdatePanel, LatestApplicationWorker
    from .lan_ota_ui import OtaDialog
    from .github_updates import FIRMWARE_TARGET, stable_version, update_status
    from .lan_ota import address
    from .ota_credentials import SETTING, unprotect

except ImportError:
    from config_backup import to_json, from_json, restore_settings
    from firmware_update import inspect_flash_image, flash_firmware, flash_preflight
    from serial_owner import SerialProxyClient
    from network_diagnostics import device_id
    from github_update_ui import GitHubUpdatePanel, LatestApplicationWorker
    from lan_ota_ui import OtaDialog
    from github_updates import FIRMWARE_TARGET, stable_version, update_status
    from lan_ota import address
    from ota_credentials import SETTING, unprotect



@dataclass(frozen=True)
class VersionCheck:
    expected: str | None
    com: str | None
    identifier: str | None
    ip: str | None = None
    previous_connection: object | None = None


class FlashWorker(QThread):
    outcome = Signal(bool, str)
    phase = Signal(str)

    def __init__(self, port: str, firmware_path: str, image_sha256: str, parent=None, *,
                 active_offset=None, agent_required=None):
        super().__init__(parent)
        self.port = port
        self.firmware_path = firmware_path
        self.image_sha256 = image_sha256
        self.active_offset=active_offset
        self.agent_required = agent_required
        self.result: tuple[bool, str] | None = None
        self.last_phase = ""
        self.last_detail = ""

    def _on_phase(self, phase: str, detail: str) -> None:
        self.last_phase = phase
        self.last_detail = detail
        self.phase.emit(detail)

    def run(self) -> None:
        try:
            flash_firmware(self.port, self.firmware_path, self.image_sha256,
                           active_offset=self.active_offset, agent_required=self.agent_required,
                           on_phase=self._on_phase)
        except (Exception, SystemExit) as exc:
            # Only a zero exit from the actual write can mark it complete.
            if isinstance(exc, SystemExit) and exc.code in (0, None) and self.last_phase == "write":
                self.result = (True, "Прошивку записано")
            else:
                self.result = (False, f"Помилка прошивання: {exc}")
        else:
            self.result = (True, "Прошивку записано")
        self.outcome.emit(*self.result)


class MaintenancePanel(QGroupBox):
    def __init__(self, controller):
        super().__init__("")
        self.setObjectName("maintenanceWorkspace")
        self.controller = controller
        self.worker = None
        self.firmware_path = ""
        self.selected_sha256 = ""
        self.device_release=""
        self.device_api_version=0
        self._device_id = None
        self.ota_target=""
        self.ota_ready=self.ota_enabled=False
        self.ota_ip=""
        self._auto_context: dict[str, Any] | None = None
        self._auto_result=None
        self._version_check: VersionCheck | None = None
        self._version_queried_connection = None
        self._version_unconfirmed = ""
        self._version_timer = QTimer(self)
        self._version_timer.setSingleShot(True)
        self._version_timer.timeout.connect(self._version_timed_out)
        self._usb_probe=None
        self._usb_flash_port: str | None = None
        self._usb_version_check: VersionCheck | None = None
        self._usb_restore_target: tuple[str, str] | None = None
        self._usb_restore_identity = None
        self._usb_probe_timer=QTimer(self)
        self._usb_probe_timer.setSingleShot(True)
        self._usb_probe_timer.timeout.connect(lambda:self._cancel_usb_probe("USB: немає відповіді OTA? за 5 с; перевір консоль ESP32"))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(12)
        self.github_updates = GitHubUpdatePanel(self)
        self.github_updates.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        layout.addWidget(self.github_updates)
        unified=self.github_updates.layout()
        self.status=QLabel("Обери спосіб оновлення; BIN буде завантажено автоматично.")
        self.status.setWordWrap(True);self.status.setMinimumWidth(0)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        unified.addWidget(self.status)
        self.progress=QProgressBar();self.progress.setVisible(False)
        unified.addWidget(self.progress)
        self.ota_active_offset=None;self.ota_supported=False
        self.ota_dialog=OtaDialog(self,embedded=True)
        unified.addWidget(self.ota_dialog)
        self.advanced=QPushButton("Додатково…")
        self.advanced_menu=QMenu(self.advanced)
        self.advanced.setMenu(self.advanced_menu)
        self.github_updates.action_row.addWidget(self.advanced)
        self.usb_card=QWidget()
        usb_layout=QVBoxLayout(self.usb_card);usb_layout.setContentsMargins(0,0,0,0)
        row=QHBoxLayout()
        choose=QPushButton("Вибрати локальний BIN…");choose.clicked.connect(self.choose_firmware)
        row.addWidget(choose)
        self.flash_button=QPushButton("Прошити локальний BIN через USB")
        self.flash_button.clicked.connect(self.flash)
        row.addWidget(self.flash_button);usb_layout.addLayout(row)
        info=QLabel("FULL BIN — лише відновлення: запис з 0x0 скидає NVS. Автоматичне оновлення використовує application BIN.")
        info.setWordWrap(True);info.setProperty("role","minor")
        usb_layout.addWidget(info);unified.addWidget(self.usb_card)
        # One visible update row; existing guarded handlers remain the single
        # implementation of each manual/recovery operation.
        self.usb_card.hide()
        self.github_updates.set_advanced(False)
        ota=self.ota_dialog
        ota.set_advanced(False)
        ota.pair_button.hide()
        ota.file_controls.show();ota.choose_button.hide()
        self._advanced_actions=[]
        def add_action(title,button):
            action=self.advanced_menu.addAction(title)
            action.triggered.connect(lambda _=False,b=button:b.click())
            self._advanced_actions.append((action,button))
        self.advanced_menu.addSection("Налаштування OTA")
        add_action("Підготувати OTA через USB",ota.pair_button)
        add_action("Перевірити OTA",ota.probe_button)
        add_action("Вимкнути OTA через USB",ota.disable_button)
        self.advanced_menu.addSection("Локальні BIN та відновлення")
        add_action("Вибрати application BIN для OTA…",ota.choose_button)
        add_action("Прошити вибраний BIN через OTA",ota.upload)
        add_action("Відкат до попереднього BIN",ota.rollback)
        add_action("Вибрати локальний BIN для USB…",choose)
        add_action("Прошити вибраний BIN через USB",self.flash_button)
        self.advanced_menu.addSection("GitHub Releases")
        add_action("Завантажити application BIN…",self.github_updates.ota_download)
        add_action("Завантажити FULL BIN (NVS RESET)…",self.github_updates.firmware_button)
        add_action("Відкрити реліз GitHub",self.github_updates.page_button)
        self.advanced_menu.aboutToShow.connect(self._refresh_advanced_actions)
        self.github_updates._update_buttons()
        self._refresh_advanced_actions()

    def _refresh_advanced_actions(self):
        idle=not self.busy()
        for action,button in self._advanced_actions:
            action.setEnabled(idle and button.isEnabled())

    def busy(self):
        release=getattr(getattr(self,"github_updates",None),"worker",None)
        ota=getattr(self,"ota_dialog",None)
        return bool(self.usb_flash_active or self._usb_restore_target is not None or self._usb_probe is not None or self._auto_context is not None or (ota is not None and ota._pending is not None)
                    or any(w is not None and w.isRunning() for w in (self.worker,release)))

    @property
    def usb_flash_active(self) -> bool:
        return self._usb_flash_port is not None and self.worker is not None

    def _usb_pc_state(self) -> str:
        dashboard = self.controller.dashboard
        state = str(getattr(dashboard, "current_pc_state", "unknown")).lower()
        # A stale "off" is not evidence that the machine is still off.
        if state == "off" and time.monotonic() - float(getattr(dashboard, "pc_state_updated_at", 0.0)) > 15:
            return "unknown"
        return state

    def clear_device(self):
        self.device_release=""
        self.device_api_version=0
        self._device_id = None
        self.ota_target="";self.ota_ip=""
        self.ota_ready=self.ota_enabled=False
        self.ota_active_offset=None;self.ota_supported=False
        if self._usb_probe is not None:
            self._cancel_usb_probe("USB: ESP32 відключено під час зчитування OTA?")

    def set_device_version(self,fields):
        try:self.device_api_version=max(0,int(fields.get("VERSION",0)))
        except (TypeError,ValueError):self.device_api_version=0
        self.device_release=str(fields.get("RELEASE",""))
        self._device_id = device_id(fields.get("DEVICE_ID"))
        self._observe_version()
        if self.github_updates.release and not self.busy():
            self.github_updates._checked(self.github_updates.release,"")

    @property
    def _expected_version(self):
        return self._version_check.expected if self._version_check is not None else None

    def _clear_version_check(self) -> None:
        self._version_timer.stop()
        self._version_check = None
        self._version_queried_connection = None

    def _wait_for_version(self, check: VersionCheck) -> None:
        self._version_check = check
        self._version_unconfirmed = ""
        self._version_timer.start(20000)
        result = "ESP32 прийняв OTA-образ" if check.ip is not None else "Прошивку записано за звітом esptool"
        self._update_phase(f"{result} · Очікуємо відповідь VERSION? від ESP32 ({check.ip or check.com})…")

    def _version_timed_out(self) -> None:
        check = self._version_check
        if check is None:
            return
        self._clear_version_check()
        expected = f" {check.expected}" if check.expected else ""
        detail = self._version_unconfirmed or f"Версію{expected} не підтверджено: немає відповіді VERSION від цільового ESP32."
        self._update_phase(detail + " Перевір підключення та версію вручну; запис не повторювався.")

    def _observe_version(self) -> None:
        check = self._version_check
        port = self.controller.port
        if check is None or port is None or self.device_api_version <= 0 or not self._matches_version_port(check, port):
            return
        if port is check.previous_connection and port is not self._version_queried_connection:
            return
        if check.identifier is not None and self._device_id != check.identifier:
            return
        release = stable_version(self.device_release)
        observed = self.device_release or "відповідь без номера релізу"
        if check.expected is None:
            message = (f"ESP32 відповів VERSION: {observed}. "
                       "Очікувана версія локального BIN невідома; збіг образу не підтверджено.")
        elif release is not None and release == stable_version(check.expected):
            message = f"VERSION підтвердив очікуваний реліз ESP32: {self.device_release}."
        else:
            message = f"Очікувалась {check.expected}; ESP32: {observed}. Очікувану версію не підтверджено."
            # An old OTA reply can arrive before the ESP reboots. Only an
            # expected release is terminal while we wait on an open transport.
            if check.ip is not None:
                if self._version_unconfirmed != message:
                    self._version_unconfirmed = message
                    self._update_phase(message)
                return
        self._clear_version_check()
        self._update_phase(message)

    @staticmethod
    def _matches_version_port(check: VersionCheck, port) -> bool:
        if getattr(port, "is_lan", False):
            return check.ip is not None and getattr(port, "ip", None) == check.ip
        return check.com is not None and str(getattr(port, "port", "")).casefold() == check.com.casefold()

    def _update_phase(self, message: str) -> None:
        self.status.setText(message)
        self.controller.log("Оновлення ESP32: " + message)

    def _latest_preflight(self,method,*,require_slot=True):
        port=self.controller.port
        if not port or self.device_api_version <= 0:
            raise ValueError("Підключи ESP32 і дочекайся відповіді VERSION?")
        state=str(getattr(self.controller.dashboard,"current_pc_state","unknown"))
        if state=="on":raise ValueError("ПК увімкнений: перепрошивання заборонено")
        if method=="usb":
            if getattr(port,"is_lan",False):raise ValueError("Для USB потрібен COM-порт")
            flash_preflight(self._usb_pc_state(), is_proxy=isinstance(port, SerialProxyClient), agent_handoff=True)
            if require_slot:
                if self.ota_target!=FIRMWARE_TARGET:
                    raise ValueError("USB: TARGET="+(self.ota_target or "невідомий")+"; очікується "+FIRMWARE_TARGET)
                if not self.ota_supported or not self.ota_ready:
                    raise ValueError("USB: OTA? не підтвердив READY=1 та сумісну розмітку")
                offset=self.ota_active_offset
                if type(offset) is not int or not 0x10000<=offset<0x1000000 or offset%0x10000:
                    raise ValueError("USB: не підтверджено активний application-слот (ACTIVE="+str(offset)+")")
            com=str(getattr(port,"port",None) or self.controller.port_box.currentData())
            if not com or com=="None" or com=="LAN":raise ValueError("Не визначено COM")
            return com
        if method=="ota":
            ip=address(self.ota_dialog.ip.text())
            if self.ota_target and self.ota_target!=FIRMWARE_TARGET:
                raise ValueError("ESP32 повідомив несумісну OTA-ціль: "+self.ota_target)
            if self.ota_ip not in ("","-") and ip!=self.ota_ip:
                raise ValueError("IP не збігається з відповіддю поточного ESP32")
            if getattr(port,"is_lan",False) and ip!=port.ip:
                raise ValueError("IP не збігається з LAN-підключенням ESP32")
            unprotect(str(self.controller.settings.value(SETTING,"")))
            # The worker must independently probe /ota/challenge before download.
            return ip
        raise ValueError("Невідомий спосіб оновлення")

    def start_latest(self,method):
        if self.busy():return
        if method!="usb":
            self._start_latest_verified(method);return
        try:self._latest_preflight("usb",require_slot=False)
        except (OSError,ValueError) as exc:
            message="Оновлення заблоковано: "+str(exc)
            self.status.setText(message);self.controller.log(message);return
        self._clear_version_check()
        # Never depend on OTA? sent only at connect time. The same explicit
        # click starts a bounded read-only discovery, then the normal dialog.
        probe=self._usb_probe=(self.controller.port,)
        self.status.setText("USB: зчитую активний слот ESP32 (OTA?)…")
        self.github_updates._update_buttons()
        self._usb_probe_timer.start(5000)
        if not self.controller.send("OTA?") and self._usb_probe is probe:
            self._cancel_usb_probe("USB: не вдалося надіслати OTA?")

    def _cancel_usb_probe(self,message):
        if self._usb_probe is None:return
        self._usb_probe_timer.stop();self._usb_probe=None
        self.status.setText(message);self.controller.log(message)
        self.github_updates._update_buttons()

    def _finish_usb_probe(self,probe):
        if self._usb_probe is not probe:return
        if self.controller.port is not probe[0]:
            self._cancel_usb_probe("USB: підключення ESP32 змінилося");return
        self._usb_probe_timer.stop();self._usb_probe=None
        self.github_updates._update_buttons()
        self._start_latest_verified("usb")

    def _start_latest_verified(self,method):
        if self.busy():return
        try:destination=self._latest_preflight(method)
        except (OSError,ValueError) as exc:
            message="Оновлення заблоковано: "+str(exc)
            self.status.setText(message);self.controller.log(message);return
        original_port=self.controller.port
        original_release=self.device_release
        original_api=self.device_api_version
        original_id=self._device_id
        original_offset=self.ota_active_offset
        unknown=stable_version(original_release) is None
        version_warning=("Номер встановленого релізу невідомий: неможливо визначити, це оновлення чи відкат. "
                         "Підтверди заміну поточної прошивки стабільним релізом GitHub.\n\n" if unknown else "")
        agent_notice = (" Фоновий агент тимчасово звільнить COM; програма відновить підключення після запису."
                        if method == "usb" and isinstance(original_port, SerialProxyClient) else "")
        if QMessageBox.warning(self,"Оновлення ESP32",
                version_warning+"Автоматично завантажити останній стабільний application BIN і прошити через "+method.upper()+" ("+destination+")? "
                "Підтвердь, що ПК вимкнено або контролер ізольований, fail-ON вентиляторів перевірено, PWR_SW ізольовано. "
                "NVS зберігається; ESP32 перезапуститься."+agent_notice,
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return
        try:
            if (self.controller.port is not original_port or self.device_release!=original_release
                    or self.device_api_version!=original_api or self._device_id!=original_id
                    or (method=="usb" and self.ota_active_offset!=original_offset) or self._latest_preflight(method)!=destination
                    or self.busy()):
                raise ValueError("Контролер або стан підключення змінилися; повтори дію")
            directory=TemporaryDirectory(prefix="fanargb-update-")
        except (OSError,ValueError) as exc:self.status.setText(str(exc));return
        path=str(Path(directory.name)/"firmware.bin")
        self._auto_context=dict(method=method,destination=destination,port=self.controller.port,
                                release=self.device_release,api=self.device_api_version,offset=self.ota_active_offset,
                                identifier=self._device_id,directory=directory,path=path)
        self._clear_version_check()
        self._auto_result=None
        self.usb_card.setEnabled(False);self.ota_dialog.setEnabled(False);self.advanced.setEnabled(False)
        self.progress.setRange(0,0);self.progress.show()
        self.status.setText("Перевірка OTA-цілі, розміру слота та GitHub…" if method=="ota" else "GitHub: перевірка останньої версії та SHA-256…")
        self.github_updates.worker=LatestApplicationWorker(self.device_release,path,self.github_updates,allow_unknown=unknown,
                                                           ota_ip=destination if method=="ota" else None)
        self.github_updates.worker.outcome.connect(self._store_latest_result)
        self.github_updates.worker.finished.connect(self._latest_download_finished)
        self.github_updates._update_buttons()
        self.github_updates.worker.start()

    def _store_latest_result(self,release,error,digest,size):
        self._auto_result=(release,error,digest,size)

    def _latest_download_finished(self):
        ctx=self._auto_context
        if not ctx:return
        release,error,digest,size=self._auto_result or (None,"Завантаження не підтверджено","",0)
        if error or release is None:
            self._end_latest("GitHub: "+(error or "Немає релізу"));return
        self.github_updates.release=release
        self.github_updates._checked(release,"")
        if not digest:
            self._end_latest("Оновлення не потрібне: "+release.tag);return
        try:
            if (self.controller.port is not ctx["port"] or self.device_release!=ctx["release"]
                    or self.device_api_version!=ctx["api"] or self._device_id!=ctx["identifier"]):
                raise ValueError("Підключення або версія ESP32 змінилися під час завантаження")
            if (self._latest_preflight(ctx["method"])!=ctx["destination"]
                    or (ctx["method"]=="usb" and self.ota_active_offset!=ctx["offset"])):
                raise ValueError("Ціль або активний слот оновлення змінилися")
            actual,length,offset=inspect_flash_image(ctx["path"])
            if actual!=digest or length!=size or offset!="0x10000":
                raise ValueError("Application BIN не збігається з перевіреним GitHub образом")
        except (OSError,ValueError) as exc:
            self._end_latest("Оновлення заблоковано: "+str(exc));return
        ctx["tag"]=release.tag
        self.firmware_path=str(ctx["path"]);self.selected_sha256=digest
        self.ota_dialog.path=ctx["path"];self.ota_dialog.file.setText("Перевірений "+release.tag)
        self._update_phase("Перевірено BIN "+release.tag+" і SHA-256")
        # The existing USB/OTA implementations recheck the safety preflight.
        # The already confirmed single action may proceed without a second dialog.
        started=(self.flash() if ctx["method"]=="usb" else
                 self.ota_dialog.start(False,confirmed=True,expected_sha256=digest))
        if not started:
            detail=self.status.text() if ctx["method"]=="usb" else self.ota_dialog.status.text()
            self._end_latest("Запис не розпочато: "+detail)
        # Each transport owns its terminal cleanup on the GUI thread.

    def _end_latest(self,message):
        ctx=self._auto_context
        self._auto_context=None;self._auto_result=None
        if ctx:
            if self.firmware_path==ctx["path"]:self.firmware_path="";self.selected_sha256=""
            if self.ota_dialog.path==ctx["path"]:
                self.ota_dialog.path="";self.ota_dialog.file.setText("OTA BIN не вибрано")
            ctx["directory"].cleanup()
        self.progress.hide();self.usb_card.setEnabled(True);self.ota_dialog.setEnabled(True);self.advanced.setEnabled(True)
        self.status.setText(message);self.controller.log("Оновлення ESP32: "+message)
        self.github_updates._update_buttons()

    def _latest_written(self,success,message):
        ctx=self._auto_context
        if not ctx:return
        check = None
        if success and ctx["method"] == "ota":
            com = getattr(ctx["port"], "port", None) if not getattr(ctx["port"], "is_lan", False) else None
            check = VersionCheck(ctx["tag"], com, ctx["identifier"], ctx["destination"], ctx["port"])
            message = f"ESP32 прийняв образ {ctx['tag']}; версія ще не підтверджена."
        self._end_latest(message)
        if check is not None:
            self._wait_for_version(check)
            QTimer.singleShot(3000, self, lambda: self._request_ota_version(check))

    def _request_ota_version(self, check: VersionCheck, attempts: int = 3) -> None:
        if self._version_check is not check:
            return
        port = self.controller.port
        if port is not None and self._matches_version_port(check, port) and self.controller.send("VERSION?"):
            self._version_queried_connection = port
        if attempts > 1:
            QTimer.singleShot(3000, self, lambda: self._request_ota_version(check, attempts - 1))

    def open_ota(self) -> None:
        self.ota_dialog.choose_current()
        self.controller.dashboard._open_device_tab("firmware")
        self.ota_dialog.ip.setFocus()
        if self.controller.port:
            self.controller.send("OTA?")
            if getattr(self.controller.port, "is_lan", False):
                self.ota_dialog.prepare(False)

    def handle_ota_line(self, line: str) -> None:
        if line.startswith("OTA "):
            fields = dict(x.split("=", 1) for x in line.split() if "=" in x)
            self.ota_target=fields.get("TARGET","")
            # A valid OTA? reply is capability evidence even for a legacy
            # VERSION response that omitted OTA_LAN.
            if self.ota_target and fields.get("READY") in ("0","1") and fields.get("ENABLED") in ("0","1"):
                self.ota_supported=True
            self.ota_ready=fields.get("READY")=="1"
            self.ota_enabled=fields.get("ENABLED")=="1"
            self.ota_ip=fields.get("IP","")
            try:
                self.ota_active_offset = int(fields["ACTIVE"])
            except (KeyError, ValueError):
                self.ota_active_offset = None
        if self.ota_dialog is not None:
            self.ota_dialog.handle_line(line)
        if self._usb_probe is not None and line.startswith("OTA "):
            probe=self._usb_probe
            # Run the modal confirmation outside the serial receive handler.
            QTimer.singleShot(0,lambda:self._finish_usb_probe(probe))
        elif self._usb_probe is not None and line.startswith("ERR OTA"):
            self._cancel_usb_probe("USB: "+line)

    def export_settings(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Експорт налаштувань", "fanargb-settings.json", "JSON (*.json)"
        )
        if not path:
            return
        try:
            target = Path(path)
            temp = target.with_suffix(".tmp")
            temp.write_text(to_json(self.controller.settings), encoding="utf-8")
            os.replace(temp, target)
            self.controller.log(f"Налаштування ПК експортовано: {path} (без паролів)")
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Експорт", str(exc))

    def import_settings(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Імпорт налаштувань", "", "JSON (*.json)"
        )
        if not path:
            return
        try:
            data = from_json(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Імпорт", str(exc))
            return
        if QMessageBox.question(
            self, "Відновити налаштування",
            "Перезаписати вибір датчиків, профілі й налаштування GUI з файлу?\n"
            "Секрети Wi-Fi/MQTT не імпортуються. Після відновлення перезапусти програму.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            count = restore_settings(self.controller.settings, data)
            QMessageBox.information(self, "Налаштування", f"Відновлено {count} параметрів. Перезапусти програму.")
        except ValueError as exc:
            QMessageBox.warning(self, "Імпорт", str(exc))

    def choose_firmware(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Оновлення ESP32-S3", "", "ESP32 firmware (*.bin)"
        )
        if not path:
            return
        self._clear_version_check()
        self.firmware_path = ""
        self.selected_sha256 = ""
        try:
            digest, length, offset = inspect_flash_image(path)
        except (OSError, ValueError) as exc:
            self.status.setText("Помилка файлу: " + str(exc))
            self.controller.log("Прошивка: " + str(exc))
            return
        self.firmware_path = path
        self.selected_sha256 = digest
        self.status.setText(
            f"{Path(path).name} · {length//1024} КБ · {offset}" +
            (" · повний BIN стирає NVS" if offset == "0x0" else "") +
            "\nПеред записом: вимкни ПК або ізолюй контролер; перевір fail-ON вентиляторів та ізоляцію PWR_SW."
        )
        self.status.setToolTip(digest)

    def flash(self) -> bool | None:
        if self.usb_flash_active or self._usb_restore_target is not None or self._usb_probe is not None or self.ota_dialog._pending is not None or any(w is not None and w.isRunning()
                for w in (self.worker, self.github_updates.worker)):
            self.status.setText("Дочекайся завершення операції OTA / GitHub.")
            return
        connection = self.controller.port
        path = self.firmware_path
        if not path or not connection:
            self.status.setText("Вибери BIN і підключи ESP32")
            return
        if getattr(connection,"is_lan",False):
            self.status.setText("Для LAN використовуй OTA; USB-прошивання потребує COM")
            return
        proxy = isinstance(connection, SerialProxyClient)
        active_offset=None
        try:
            flash_preflight(self._usb_pc_state(), is_proxy=proxy, agent_handoff=True)
            actual_digest, _size, offset = inspect_flash_image(path)
            if actual_digest != self.selected_sha256:
                raise ValueError("Файл прошивки змінився після вибору. Вибери його ще раз.")
            if self._auto_context is not None:
                if self._auto_context["method"]!="usb" or offset!="0x10000":
                    raise ValueError("Автоматичний USB-запис вимагає application BIN")
                self._latest_preflight("usb")
                active_offset=self.ota_active_offset
                if active_offset!=self._auto_context["offset"]:
                    raise ValueError("Активний слот змінився")
            elif offset == "0x10000" and self.ota_supported and self.ota_active_offset != 0x10000:
                raise ValueError("Для другого слота використовуй автоматичне перевірене USB-оновлення або OTA.")
        except (OSError, ValueError) as exc:
            self.status.setText("Прошивання заблоковано: " + str(exc))
            self.controller.log("Прошивання: " + str(exc))
            return

        port = str(getattr(connection,"port",None) or self.controller.port_box.currentData())
        if not port or port == "None":
            self.status.setText("Не визначено COM-порт")
            return
        if offset=="0x0" and QMessageBox.warning(self,"FULL BIN · NVS RESET",
                "Повний образ скине GPIO, Wi-Fi, профілі та інші налаштування NVS. "
                "Підтвердь, що ПК вимкнено або контролер ізольований, fail-ON вентиляторів перевірено, PWR_SW ізольовано. Записати?",
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return
        state = self._usb_pc_state()
        # The FULL BIN dialog runs a nested event loop; verify the connection
        # and power state again before giving up the normal control channel.
        if (self.controller.port is not connection or self.firmware_path != path or
                self.selected_sha256 != actual_digest or self.usb_flash_active):
            self.status.setText("Прошивання заблоковано: підключення або образ змінилися")
            return
        if state == "on":
            self.status.setText("Прошивання заблоковано: ПК увімкнений")
            return
        if state != "off":
            self.controller.log(
                "Прошивання: стан ПК не підтверджено OFF; "
                "перед записом потрібна фізична ізоляція вентиляторів/PWR_SW"
            )
        self._clear_version_check()
        expected = self._auto_context["tag"] if self._auto_context is not None else None
        self._usb_restore_identity = getattr(getattr(self.controller, "recovery", None), "identity", None)
        self._usb_version_check = VersionCheck(expected, port, self._device_id, previous_connection=connection)
        self.worker = FlashWorker(port, path, actual_digest, self,
                                  active_offset=active_offset, agent_required=proxy)
        self.worker.phase.connect(self._update_phase)
        self.worker.finished.connect(self._usb_worker_finished)
        self._usb_flash_port = port
        self.flash_button.setEnabled(False)
        self.progress.setRange(0, 0)
        self.progress.setVisible(True)
        self._update_phase(f"Закриваємо поточне підключення до {port}…")
        try:
            self.controller.disconnect(manual=True)
            if self.controller.port is not None or (not proxy and getattr(connection, "is_open", False)):
                raise OSError("COM не звільнено")
        except (OSError, RuntimeError) as exc:
            worker, self.worker = self.worker, None
            self._usb_flash_port = None
            self._usb_version_check = None
            self._usb_restore_identity = None
            worker.deleteLater()
            self._finished(False, f"Не вдалося закрити {port}: {exc}; запис не розпочато")
            self.github_updates._update_buttons()
            return True  # Terminal status and automatic-download cleanup are already owned here.
        try:
            self.worker.start()
        except RuntimeError as exc:
            self.worker.result = (False, f"Не вдалося запустити прошивання: {exc}")
            self._usb_worker_finished()
        self.github_updates._update_buttons()
        return True

    def _usb_worker_finished(self) -> None:
        port = self._usb_flash_port
        worker = self.worker
        if port is None or worker is None:
            return
        self.worker = None
        self._usb_flash_port = None
        success, message = worker.result or (False, "Результат USB-запису не підтверджено")
        if success:
            message += " за звітом esptool; версія ще не підтверджена"
        elif worker.last_detail:
            message += f" · етап: {worker.last_detail}"
        if not success:
            self._usb_version_check = None
        target = self._usb_restore_target = (port, message)
        self._finished(success, message)
        worker.deleteLater()
        self.github_updates._update_buttons()
        self._restore_usb_connection(target)

    def _restore_usb_connection(self, target: tuple[str, str], attempts: int = 7) -> None:
        if self._usb_restore_target is not target:
            return
        port, message = target
        resolved = self.controller.resolve_usb_restore_port(self._usb_restore_identity)
        if resolved is not None:
            port = resolved
        retry_text = f"{message} · відновлюємо {port}…"
        first_attempt = attempts == 7
        if first_attempt:
            self._update_phase(retry_text)
        connection = self.controller.port
        if (connection is not None or getattr(self.controller, "_lan_request", None)
                or (resolved is not None and self.controller.connect_to_port(port, quiet=True))):
            self._usb_restore_target = None
            self._usb_restore_identity = None
            check, self._usb_version_check = self._usb_version_check, None
            elsewhere = ((connection is not None and
                          (resolved is None or getattr(connection, "is_lan", False) or
                           str(getattr(connection, "port", "")).casefold() != port.casefold()))
                         or getattr(self.controller, "_lan_request", None))
            if elsewhere:
                self._update_phase(f"{message} · {port} не відновлено: вибрано інше підключення")
            elif check is not None:
                self._wait_for_version(replace(check, com=port))
            else:
                self.status.setText(message)
            self.github_updates._update_buttons()
            return
        if attempts > 1:
            QTimer.singleShot(1000, self, lambda: self._restore_usb_connection(target, attempts - 1))
            return
        self._usb_restore_target = None
        self._usb_version_check = None
        self._usb_restore_identity = None
        detail = f"Не вдалося відновити {port}; підключи ESP32 вручну"
        if self.status.text() in (message, retry_text):
            self.status.setText(f"{message} · {detail}")
        self.controller.log(detail)
        self.github_updates._update_buttons()

    def _finished(self, success: bool, message: str) -> None:
        self.progress.setVisible(False)
        self.flash_button.setEnabled(True)
        if self._auto_context is not None:
            self._latest_written(success,message);return
        self.status.setText(message)
        self.controller.log(
            ("ESP32-S3: " if success else "Помилка ESP32-S3: ") + message
        )
