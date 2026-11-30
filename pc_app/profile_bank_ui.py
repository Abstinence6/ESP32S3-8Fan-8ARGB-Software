"""Independent global v28 profiles, with fresh ESP32 capture and verified restore."""
from __future__ import annotations
from collections import deque
import copy
import json
from PySide6.QtCore import QObject,QTimer
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QLabel,QComboBox,
    QInputDialog,QMessageBox,QDialog,QListWidget,QPushButton)
try:
    from .profiles import PRESETS
    from .profile_state import (Readbacks,validate_snapshot,snapshot_fan,snapshot_rgb,
        fan_plan,rgb_plan,profile_matches,curve,color,integer)
    from .case_layout import default_group
    from .reactive_argb import MAPPING_KEY,dump_slots
    from .temperature_argb import ZoneTemperatureConfig,OFF
    from .monitor import MAX_ALL
    from .cooling_assist import CoolingAssistConfig
except ImportError:
    from profiles import PRESETS
    from profile_state import (Readbacks,validate_snapshot,snapshot_fan,snapshot_rgb,
        fan_plan,rgb_plan,profile_matches,curve,color,integer)
    from case_layout import default_group
    from reactive_argb import MAPPING_KEY,dump_slots
    from temperature_argb import ZoneTemperatureConfig,OFF
    from monitor import MAX_ALL
    from cooling_assist import CoolingAssistConfig

FAN_LABELS={"Silent":"Тиша","Quiet":"Тихий","Balanced":"Баланс","Performance":"Продуктивність","Maximum":"Максимум"}
RGB_LABELS={"Zones":"Кольори зон","Rainbow":"Rainbow","Static white":"Білий","Off":"Без підсвітки"}
ZONE_COLORS=((112,201,255),(112,201,255),(155,139,255),(155,139,255),
             (155,139,255),(98,225,181),(98,225,181),(227,170,97))


def legacy_snapshot(kind, data):
    if not isinstance(data,list) or len(data)!=8:raise ValueError("Некоректний старий профіль")
    if kind=="fan":return [curve(x) for x in data]
    result=[]
    for row in data:
        if row is None:result.append(None);continue
        mode=row["mode"]
        if mode not in ("off","solid","rainbow"):raise ValueError("Некоректний старий RGB профіль")
        v={"mode":mode,"brightness":integer(row.get("brightness",0),0,255)}
        if mode=="solid":v["rgb"]=color(row["rgb"])
        result.append(v)
    return result


class ProfileOperation(QObject):
    """Single, nonblocking transaction.

    Capture requests are read-only. Restore serializes ACKs, then performs a
    fresh independent readback of every affected setting. A timeout/error/
    mismatch stops the operation; it never labels a partial write as success.
    Temperature samples, PING and firmware fail-safe remain operational.
    """
    def __init__(self,shell):
        super().__init__(shell)
        self.shell=shell;self.controller=shell.controller
        self.cache=Readbacks()
        self.busy=False;self.waiting=None;self.tasks=deque();self.ops=deque()
        self.timer=QTimer(self);self.timer.setSingleShot(True)
        self._command=""
        self.timer.timeout.connect(lambda:self.fail("Час очікування ESP32 вичерпано: "+self._command))
        self.reader=None
        self.selector=None
        self.generation=0
        self._targb_open=False

    def schedule(self,delay,callback):
        token=self.generation
        QTimer.singleShot(delay,self,lambda:callback() if self.busy and self.generation==token else None)

    def capabilities(self):
        s=self.shell;c=self.controller
        return dict(gains=c.pid_tune_supported,assist=c.cooling_assist_supported,
                    groups=s.case_layout.supported,group_layout_max=s.case_layout.max_layout,fx=s.native_effects.supported,
                    fxmax=s.native_effects.max_mode,rfx=s.reactive_argb.supported,
                    audio=s.audio_reactive.supported,temperature=s.temperature_argb.supported,
                    palette=s.temperature_argb.palette_supported,temp_full=c.targb_full_supported)

    def host(self,wire=None):
        s=self.shell
        if s.studio.active and s.studio.active_config:
            return copy.deepcopy(s.studio.active_config)
        if s.temperature_argb.active:return {"kind":"temperature","channels":list(s.temperature_argb._stream_targets)}
        if s.native_checkbox.isChecked():return {"kind":"sdk"}
        if self.controller.bridge_checkbox.isChecked():return {"kind":"e131"}
        if wire and any(k[0]=="rgb" and v["mode"]==3 for k,v in wire.values.items()):
            return {"kind":"unmanaged"}
        return {"kind":"none"}

    def local_fan(self,targets):
        c=self.controller;s=self.shell
        data={ch:dict(source=str(c.source_boxes[ch-1].currentData()),
            source2=str(c.settings.value(f"source2{ch}",MAX_ALL)),
            group_ids=list(c.sensor_groups[ch]),weights=dict(c.sensor_weights[ch])) for ch in targets}
        data["smoothing"]=s.settings_panel.smoothing.isChecked()
        return data

    def capture(self,kind,wire,targets,with_temp=False):
        s=self.shell;cap=self.capabilities()
        if kind=="fan":
            return snapshot_fan(wire,targets,self.local_fan(targets),cap["gains"],cap["assist"])
        return snapshot_rgb(wire,targets,self.host(wire),s.reactive_argb.host_slots,
            s.audio_reactive.capture.isChecked(),s.case_layout.group_names,
            cap["groups"],with_temp,cap["palette"] and with_temp)

    def ready(self,selector):
        c=self.controller;s=self.shell
        if self.busy or not c.port or not s.is_connected or s._demo or not s._channel_mask_known or not selector._targets():
            return False
        panel=s.device_settings
        if panel._active is not None or panel._verify is not None or panel._row_batch_kind is not None or panel._power_pending is not None:
            return False
        if s.case_layout.pending or s.temperature_argb._busy() or panel.assist_dialog._busy:
            return False
        if c._curve_pending or any(x.mode=="cal" for x in c.fan_status.values()):
            return False
        pid=getattr(c,"pid_tune_dialog",None)
        if pid is not None and (pid.phase or pid.isVisible()):return False
        updater=getattr(c,"startup_updater",None)
        if updater is not None and updater.busy():return False
        return True

    def start(self,selector,action,name,category="user"):
        if not self.ready(selector):
            QMessageBox.information(selector,"Профілі","Підключи ESP32, дочекайся стану каналів і заверши інші операції запису / калібрування.")
            return
        if selector.kind=="rgb" and not getattr(self.controller,"argb_rgb_supported",False):
            QMessageBox.information(selector,"Профілі","Онови прошивку ESP32 до версії з ARGB_RGB=1 для повного зчитування кольорів та груп.")
            return
        self.selector=selector;self.action=action;self.name=name;self.category=category
        self.kind=selector.kind;self.targets=tuple(selector._targets())
        self.requested=selector._profiles.get(name) if action=="apply" and category=="user" else None
        if action=="apply":
            warning=("Профіль може змінити режим, джерела температури, PID і криві. "
                     "Апаратні захисти та калібрування не змінюються." if self.kind=="fan" else
                     "Профіль змінить активні ефекти, групи і, за потреби, джерело RGB-потоку.")
            if QMessageBox.question(selector,"Застосувати профіль",
                f"{name}: {', '.join(map(str,self.targets))}.\n{warning}\nЗастосувати до доступних каналів?",
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:
                selector.refresh();return
        self.generation+=1
        self._targb_open=False
        self.busy=True
        self.shell.stack.setEnabled(False)
        for x in (self.shell.global_fan_profiles,self.shell.global_rgb_profiles):x.combo.setEnabled(False)
        self.selector.message.setText("Зчитую актуальний стан ESP32…")
        self.read_snapshot("initial")

    def read_snapshot(self,phase):
        self.phase=phase;self.reader=Readbacks();self.waiting=None
        self.tasks=deque();self.read_stage=0
        cap=self.capabilities()
        if self.kind=="fan":
            self.tasks.append(("STATUS",{("status",ch) for ch in self.targets}))
            for ch in self.targets:
                for key,cmd in (("curve",f"CURVE? {ch}"),("curve2",f"CURVE2? {ch}"),("config",f"CONFIG {ch}")):
                    self.tasks.append((cmd,{(key,ch)}))
                if cap["gains"]:self.tasks.append((f"PIDGAINS? {ch}",{("gains",ch)}))
            if cap["assist"]:self.tasks.append(("ASSIST?",{("assist",0)}))
            self.with_temp=False;self.read_stage=1
        else:
            # Read the whole physical mask, including hidden zones, to detect
            # a group or host stream that would otherwise affect hidden output.
            hardware=self.shell.hardware_argb_mask
            keys={("rgb",ch) for ch in range(1,9) if hardware&(1<<(ch-1))}
            self.tasks.append(("ARGBSTATE?",keys|{("rgb_end",0)}))
            self.with_temp=cap["temperature"]
        self.next_read()

    def next_read(self):
        if not self.busy:return
        if not self.controller.port:
            self.fail("З'єднання втрачено");return
        if self.tasks:
            cmd,keys=self.tasks.popleft()
            for key in keys:self.reader.values.pop(key,None)
            self.waiting=("read",keys)
            self._command=cmd
            label="Зчитую ESP32" if self.phase=="initial" else "Перевіряю запис ESP32"
            self.selector.message.setText(f"{label} · {cmd}")
            self.timer.start(6500)
            if not self.controller.send(cmd):self.fail("Не вдалося надіслати "+cmd)
            return
        if self.kind=="rgb" and self.read_stage==0:
            self.read_stage=1
            cap=self.capabilities()
            for ch in self.targets:
                state=self.reader.values["rgb",ch]
                if state["mode"] in (4,5,6) and not state["group"]:
                    key,cmd={4:("fx","FX?"),5:("rfx","RFX?"),6:("audio","AUDIOCFG?")}[state["mode"]]
                    if not cap[key]:self.fail("Ефект не підтримується цією версією програми");return
                    self.tasks.append((f"{cmd} {ch}",{(key,ch)}))
                if self.with_temp:
                    self.tasks.append((f"TARGB? {ch}",{("temperature",ch)}))
                    if cap["palette"]:self.tasks.append((f"TPAL? {ch}",{("palette",ch)}))
            if cap["groups"]:
                for slot in range(1,9):self.tasks.append((f"FXGROUP? {slot}",{("group",slot)}))
            self.next_read();return
        self.waiting=None
        self.got_snapshot()

    def observe(self,line):
        self.cache.feed(line)
        if not self.busy or self.waiting is None:return
        phase,expected=self.waiting
        if phase=="read":
            self.reader.feed(line)
            if not expected.issubset(self.reader.values):return
            callback=self.next_read
        else:
            if line.startswith("ERR "):
                self.fail("ESP32 відхилив запис: "+line);return
            if line!=expected:return
            if line=="OK TARGB_SAVED":self._targb_open=False
            callback=self.next_write
        self.timer.stop();self.waiting=None
        self.schedule(0,callback)

    def desired(self,current):
        result=copy.deepcopy(current)
        if self.category=="user" and isinstance(self.requested,dict):
            return validate_snapshot(self.kind,self.requested)
        if self.kind=="fan":
            for ch in self.targets:
                row=result["channels"][ch-1]
                row["curve"]=copy.deepcopy(self.requested[ch-1] if self.category=="user" else [list(p) for p in PRESETS[self.name]])
                if self.category=="builtin":row.update(mode="auto",manual_pwm=None,target=None)
        else:
            mask=sum(1<<(ch-1) for ch in self.targets)
            for ch in self.targets:
                row=result["channels"][ch-1]
                if self.category=="user":
                    saved=self.requested[ch-1]
                    if saved is None:raise ValueError(f"У профілі немає ARGB {ch}")
                    v=copy.deepcopy(saved)
                elif self.name=="Off":v={"mode":"off","brightness":0}
                elif self.name=="Rainbow":v={"mode":"rainbow","brightness":153}
                elif self.name=="Static white":v={"mode":"solid","brightness":153,"rgb":[255,255,255]}
                else:v={"mode":"solid","brightness":153,"rgb":list(ZONE_COLORS[ch-1])}
                if "temperature" in row:v["temperature"]=copy.deepcopy(row["temperature"])
                result["channels"][ch-1]=v
            for group in result["groups"]:
                if group:group["active"] &= ~mask
            result["host"]={"kind":"none"}
        return validate_snapshot(self.kind,result)

    def got_snapshot(self):
        try:
            current=self.capture(self.kind,self.reader,self.targets,self.with_temp)
            if self.phase=="verify":
                if not profile_matches(self.kind,self.expected,current,self.targets):
                    # Host streams may not have produced a frame yet. Never
                    # certify a requested external renderer as a physical frame.
                    self.fail("Зчитування не збігається з профілем; перевір поточний стан. Для зовнішнього потоку потрібні кадри.")
                    return
                self.complete(current);return
            if self.action in ("new","update"):
                if self.kind=="rgb" and current["host"]["kind"]=="unmanaged":
                    raise ValueError("Неможливо зберегти невідомий зовнішній RGB-потік. Вибери джерело в програмі.")
                self.complete(current);return
            desired=self.desired(current)
            if self.kind=="fan":
                ops,self.expected=fan_plan(current,desired,self.targets,self.reader)
                self.controller._disable_auto_for_manual_change()
            else:
                # A host renderer may own more channels than the visible
                # editor. Do not silently stop hidden active outputs.
                if current["host"]["kind"]!="none" and any(
                    k[0]=="rgb" and k[1] not in self.targets and v["mode"]==3
                    for k,v in self.reader.values.items()):
                    raise ValueError("Зовнішній потік керує прихованими ARGB. Покажи ці канали перед зміною профілю.")
                ops,self.expected=rgb_plan(current,desired,self.targets,self.capabilities())
                self.controller.stop_host_argb()
            self.ops=deque(ops)
            self.selector.message.setText(f"Застосування · {len(ops)} команд")
            self.next_write()
        except (KeyError,ValueError,TypeError,IndexError,AttributeError) as exc:
            self.fail(str(exc))

    def next_write(self):
        if not self.busy:return
        if not self.controller.port:
            self.fail("З'єднання втрачено");return
        if not self.ops:
            try:self.apply_local(self.expected)
            except (ValueError,TypeError,KeyError,AttributeError) as exc:
                self.fail(str(exc));return
            self.selector.message.setText("Перевіряю запис зворотним зчитуванням…")
            # Give a newly enabled host renderer a frame interval before polling.
            self.schedule(1000,lambda:self.read_snapshot("verify"))
            return
        cmd,ack=self.ops.popleft()
        if cmd.startswith("TARGB BEGIN "):self._targb_open=True
        self.waiting=("write",ack)
        self._command=cmd
        self.selector.message.setText(f"Застосування · {cmd.split()[0]} · залишилось {len(self.ops)+1}")
        self.timer.start(6500)
        if not self.controller.send(cmd):self.fail("Не вдалося надіслати "+cmd.split()[0])

    def apply_local(self,data):
        c=self.controller;s=self.shell
        if self.kind=="fan":
            for ch in self.targets:
                row=data["channels"][ch-1]
                c.sensor_groups[ch]=list(row["group_ids"]);c.sensor_weights[ch]=dict(row["weights"])
                c.settings.setValue(f"groupSensors{ch}",json.dumps(row["group_ids"],ensure_ascii=False))
                c.settings.setValue(f"groupWeights{ch}",json.dumps(row["weights"],ensure_ascii=False))
                c.settings.setValue(f"source2{ch}",row["source2"])
                box=c.source_boxes[ch-1]
                idx=box.findData(row["source"])
                if idx<0:
                    box.addItem("Датчик: "+row["source"],row["source"]);idx=box.count()-1
                c._inline_source_drafts.pop(ch,None)
                box.setCurrentIndex(idx);c.source_changed(ch)
                c.curves[ch]=[tuple(p) for p in row["curve"]]
                c.secondary_curves[ch]=[tuple(p) for p in row["curve2"]]
                c._curve_dirty.discard((ch,False));c._curve_dirty.discard((ch,True))
            c._update_source_boxes();c._update_secondary_box();c._update_targets()
            s.settings_panel.smoothing.setChecked(data["smoothing"])
            if hasattr(s,"fan_group_board"):
                s.fan_group_board.sync_applied_curves(self.targets,force=True)
        else:
            c.stop_host_argb()
            case=s.case_layout
            for slot,entry in enumerate(data["groups"],1):
                if entry is None:continue
                case.group_names[slot-1]=entry["name"]
                case.group.setItemText(slot-1,entry["name"])
                case.data["groups"][slot-1]=copy.deepcopy(entry["config"])
                case.active_masks[slot]=entry["active"]
                for ch in entry["config"]["channels"]:
                    if ch not in self.targets:continue
                    case.data["positions"][ch-1][2]=entry["angles"][ch-1]
                    if "geometry" in entry:
                        xy=entry["geometry"][ch-1]
                        case.data["positions"][ch-1][:2]=xy
                        case.loading=True
                        try:case.fans[ch].setPos(*xy)
                        finally:case.loading=False
                    case.fans[ch].angle=entry["angles"][ch-1]
                    case.fans[ch].update()
            c.settings.setValue("caseGroupNamesV28",json.dumps(case.group_names,ensure_ascii=False))
            case._load();case.save_local()
            s.reactive_argb.host_slots=list(data["reactive_slots"])
            c.settings.setValue(MAPPING_KEY,dump_slots(data["reactive_slots"]))
            s.audio_reactive.capture.setChecked(data["audio_capture"])
            for ch in self.targets:
                row=data["channels"][ch-1]
                if row.get("temperature") is not None:
                    temp=row["temperature"]
                    s.temperature_argb._load_readback(ch,ZoneTemperatureConfig.from_dict(temp["config"]))
                    if temp["palette"] is not None:
                        s.temperature_argb.palettes[ch]=tuple(tuple(p) for p in temp["palette"])
            host=data["host"];kind=host["kind"]
            if kind=="studio":
                panel=s.studio
                panel.mode.setCurrentText(host["mode"]);panel.colors=tuple(tuple(x) for x in host["colors"])
                panel.brightness.setValue(host["brightness"]);panel.speed.setValue(host["speed"])
                panel.scope_all.setChecked(host["all_zones"])
                if host["channel"] in self.targets:s.sync_zone(host["channel"]-1)
                panel.start(channels=host.get("channels") or [ch for ch in self.targets if data["channels"][ch-1]["mode"]=="external"])
            elif kind=="temperature":s.temperature_argb.start(channels=host.get("channels") or [ch for ch in self.targets if data["channels"][ch-1]["mode"]=="external"])
            elif kind=="sdk":s.native_checkbox.setChecked(True)
            elif kind=="e131":c.bridge_checkbox.setChecked(True)
        c.settings.sync()

    def unlock(self):
        self.generation+=1
        self.timer.stop();self.waiting=None;self.busy=False;self.tasks.clear();self.ops.clear();self._command=""
        self._targb_open=False
        self.shell.stack.setEnabled(True)
        for x in (self.shell.global_fan_profiles,self.shell.global_rgb_profiles):x.combo.setEnabled(True)

    def complete(self,snapshot):
        selector=self.selector
        if self.kind=="fan" and snapshot.get("assist") is not None:
            panel=self.shell.device_settings.assist_dialog
            panel._load(CoolingAssistConfig(**snapshot["assist"]))
            panel._update_buttons()
        if self.action in ("new","update"):
            selector._profiles[self.name]=snapshot
            selector._store()
        selector.current=("user" if self.action in ("new","update") else self.category,self.name)
        selector.baseline=copy.deepcopy(snapshot)
        selector._store_selection()
        self.unlock()
        selector.message.setText("Збережено з актуального стану ESP32" if self.action in ("new","update") else "✓ Профіль підтверджено зчитуванням ESP32")
        selector.refresh()

    def fail(self,message):
        if not self.busy:return
        selector=self.selector
        # Abort a possible partially open temperature-config transaction.
        cancel=self._targb_open and bool(self.controller.port)
        self.unlock()
        if cancel:self.controller.send("TARGB CANCEL")
        selector.message.setText("⚠ "+str(message))
        selector.refresh()
        self.controller.log("Профілі: "+str(message)+"; можливе часткове застосування, перечитай стан.")

    def disconnected(self):
        self.cache=Readbacks()
        if self.busy:self.fail("ESP32 відключено; перевір стан після підключення")

    def dirty(self,selector):
        if not selector.baseline:return None
        if not self.shell.is_connected:return None
        targets=selector._targets()
        if not targets:return None
        baseline=selector.baseline
        c=self.controller;s=self.shell
        if any(baseline["channels"][ch-1] is None for ch in targets):return True
        if selector.kind=="fan":
            local=self.local_fan(targets)
            if local["smoothing"]!=baseline["smoothing"]:return True
            for ch in targets:
                row=baseline["channels"][ch-1]
                if any(row[key]!=value for key,value in local[ch].items()):return True
                for secondary,key,curves in ((False,"curve",c.curves),(True,"curve2",c.secondary_curves)):
                    if (ch,secondary) in c._curve_dirty and [list(p) for p in curves[ch]]!=row[key]:return True
                if getattr(c,"_inline_source_drafts",{}).get(ch,row["source"])!=row["source"]:return True
        else:
            if list(s.reactive_argb.host_slots)!=baseline["reactive_slots"]:return True
            if s.audio_reactive.capture.isChecked()!=baseline["audio_capture"]:return True
        try:
            with_temp=selector.kind=="rgb" and any(r and r.get("temperature") is not None for r in selector.baseline["channels"])
            actual=self.capture(selector.kind,self.cache,targets,with_temp)
            return not profile_matches(selector.kind,selector.baseline,actual,targets)
        except (ValueError,KeyError,TypeError,AttributeError,IndexError):
            # No false clean indicator when controller evidence is incomplete.
            return None


class GlobalProfileSelector(QWidget):
    def __init__(self,shell,kind):
        super().__init__()
        self.shell,self.kind=shell,kind
        self.controller=shell.controller
        self.key="globalProfilesV28/"+kind
        self.builtins=FAN_LABELS if kind=="fan" else RGB_LABELS
        self.current=None;self.baseline=None;self._profiles={}
        try:
            raw=json.loads(str(self.controller.settings.value(self.key,"{}")))
            if isinstance(raw,dict):
                for name,value in raw.items():
                    try:
                        if isinstance(name,str) and name.strip() and len(name)<=48:
                            self._profiles[name]=validate_snapshot(kind,value) if isinstance(value,dict) else legacy_snapshot(kind,value)
                    except (ValueError,KeyError,TypeError):continue
            state=json.loads(str(self.controller.settings.value(self.key+"/selected","{}")))
            if state.get("category")=="builtin" and state.get("name") in self.builtins or state.get("category")=="user" and state.get("name") in self._profiles:
                self.current=(state["category"],state["name"])
                self.baseline=validate_snapshot(kind,state["baseline"])
        except (ValueError,KeyError,TypeError,AttributeError):self.current=None;self.baseline=None
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0);layout.setSpacing(4)
        title=QLabel("Охолодження" if kind=="fan" else "Підсвітка")
        title.setProperty("role","labelTitle");layout.addWidget(title)
        self.combo=QComboBox()
        self.combo.setAccessibleName("Профіль "+title.text().lower())
        self.combo.setToolTip("Збереження зі зчитаного стану; застосування після підтвердження")
        layout.addWidget(self.combo)
        self.message=QLabel("");self.message.setWordWrap(True);self.message.setProperty("role","minor")
        layout.addWidget(self.message)
        self.combo.activated.connect(self._choose)
        self.timer=QTimer(self);self.timer.timeout.connect(self.update_dirty);self.timer.start(1500)
        self.refresh()

    def operation(self):
        op=getattr(self.shell,"profile_operation",None)
        if op is None:
            op=self.shell.profile_operation=ProfileOperation(self.shell)
        return op

    def _targets(self):
        pred=self.shell.is_channel_available if self.kind=="fan" else self.shell.is_argb_available
        return [ch for ch in range(1,9) if pred(ch)]

    def refresh(self):
        prev=self.combo.blockSignals(True)
        self.combo.clear();self.combo.addItem("Власні налаштування","")
        for name,caption in self.builtins.items():self.combo.addItem(caption,"builtin:"+name)
        for name in self._profiles:self.combo.addItem(name,"user:"+name)
        self.combo.insertSeparator(self.combo.count())
        for caption,key in (("＋ Зберегти як…","new"),("Оновити поточний","update"),("Керувати профілями…","manage")):
            self.combo.addItem(caption,"action:"+key)
            if key=="update":self.combo.model().item(self.combo.count()-1).setEnabled(bool(self.current and self.current[0]=="user"))
        self.combo.setCurrentIndex(max(0,self.combo.findData(":".join(self.current) if self.current else "")))
        self.combo.blockSignals(prev)
        self.update_dirty()

    def update_dirty(self):
        if not self.current:return
        index=self.combo.findData(":".join(self.current))
        if index<0:return
        base=self.builtins.get(self.current[1],self.current[1]) if self.current[0]=="builtin" else self.current[1]
        op=getattr(self.shell,"profile_operation",None)
        dirty=op.dirty(self) if op is not None and not op.busy else None
        label=base+(" *" if dirty is True else " ?" if dirty is None else "")
        self.combo.setToolTip("Є зміни" if dirty is True else "Стан профілю ще не підтверджено зчитуванням" if dirty is None else "Профіль відповідає зчитаним параметрам")
        if self.combo.itemText(index)!=label:self.combo.setItemText(index,label)

    def _store(self):
        self.controller.settings.setValue(self.key,json.dumps(self._profiles,ensure_ascii=False))
        self.controller.settings.sync()

    def _store_selection(self):
        state=dict(category=self.current[0],name=self.current[1],baseline=self.baseline) if self.current else {}
        self.controller.settings.setValue(self.key+"/selected",json.dumps(state,ensure_ascii=False))
        self.controller.settings.sync()

    def _name(self,old=""):
        name,ok=QInputDialog.getText(self,"Назва профілю","Назва:",text=old)
        name=name.strip()
        occupied={n.casefold() for n in self._profiles if n!=old}|{n.casefold() for n in self.builtins.values()}
        if not ok:return None
        if not name or len(name)>48 or name.casefold() in occupied:
            QMessageBox.warning(self,"Профілі","Введи унікальну назву (1–48 символів).");return None
        return name

    def _choose(self,index):
        data=self.combo.itemData(index)
        self.refresh()
        if not data:return
        category,name=data.split(":",1)
        if category!="action":
            self.operation().start(self,"apply",name,category)
        elif name=="new":
            new=self._name()
            if new:self.operation().start(self,"new",new)
        elif name=="update" and self.current and self.current[0]=="user":
            if QMessageBox.question(self,"Оновити профіль",f"Зберегти актуальний стан у {self.current[1]}?",
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)==QMessageBox.StandardButton.Yes:
                self.operation().start(self,"update",self.current[1])
        elif name=="manage":self.manage()

    def manage(self):
        dialog=QDialog(self);dialog.setWindowTitle("Профілі · "+("Охолодження" if self.kind=="fan" else "Підсвітка"))
        dialog.setMinimumWidth(380)
        layout=QVBoxLayout(dialog);items=QListWidget();layout.addWidget(items)
        entries=[("builtin",n) for n in self.builtins]+[("user",n) for n in self._profiles]
        for category,name in entries:
            caption=self.builtins[name]+" · Вбудований" if category=="builtin" else name+" · Власний"
            if self.current==(category,name):caption+=" · поточний"
            items.addItem(caption)
        row=QHBoxLayout();layout.addLayout(row)
        def choose(action):
            i=items.currentRow()
            if not 0<=i<len(entries):return
            category,name=entries[i]
            if action=="apply":
                dialog.accept();self.operation().start(self,"apply",name,category)
            elif category=="user":
                if action=="rename":
                    new=self._name(name)
                    if new and new!=name:
                        self._profiles[new]=self._profiles.pop(name)
                        if self.current==("user",name):self.current=("user",new)
                    else:return
                else:
                    if QMessageBox.question(dialog,"Видалити профіль",f"Видалити {name}? Виходи не зміняться.",
                        QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return
                    del self._profiles[name]
                    if self.current==("user",name):self.current=None;self.baseline=None
                self._store();self._store_selection();self.refresh();dialog.accept()
        for title,action in (("Застосувати","apply"),("Назва","rename"),("Видалити","delete")):
            button=QPushButton(title);button.clicked.connect(lambda _=False,a=action:choose(a));row.addWidget(button)
        close=QPushButton("Закрити");close.clicked.connect(dialog.reject);row.addWidget(close)
        dialog.exec()
