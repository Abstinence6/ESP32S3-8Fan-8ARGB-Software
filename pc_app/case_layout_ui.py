"""Schematic PC layout and autonomous ARGB group editor."""
from __future__ import annotations
import math
import time
from PySide6.QtCore import QPointF,QRectF,Qt,QTimer
from PySide6.QtGui import QColor,QBrush,QPen,QPainter,QFont,QPolygonF
from PySide6.QtWidgets import (QWidget,QHBoxLayout,QVBoxLayout,QFormLayout,QGraphicsView,
    QGraphicsScene,QGraphicsObject,QGraphicsItem,QLabel,QComboBox,QSpinBox,QCheckBox,
    QPushButton,QListWidget,QListWidgetItem,QAbstractItemView,QColorDialog)
try:
    from .case_layout import (KEY,LAYOUTS,MODES,loads,dumps,group_command,parse_group,preview_group)
except ImportError:
    from case_layout import (KEY,LAYOUTS,MODES,loads,dumps,group_command,parse_group,preview_group)

class FanItem(QGraphicsObject):
    def __init__(self,owner,ch):
        super().__init__()
        self.owner=owner
        self.channel=ch
        self.angle=0
        self.preview=[]
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable|
                      QGraphicsItem.GraphicsItemFlag.ItemIsSelectable|
                      QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setZValue(2)
        self.setToolTip(f"FAN / ARGB {ch} · перетягни, Shift+колесо — обертання")

    def boundingRect(self):
        return QRectF(-45,-45,90,90)

    def itemChange(self,change,value):
        if change==QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            return QPointF(max(48,min(592,value.x())),max(48,min(352,value.y())))
        if change==QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.owner.fan_moved(self)
        return super().itemChange(change,value)

    def mouseReleaseEvent(self,event):
        super().mouseReleaseEvent(event)
        self.owner.save_local()

    def wheelEvent(self,event):
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.angle=(self.angle+(15 if event.delta()>0 else -15))%360
            self.owner.select_fan(self.channel)
            self.owner.angle.setValue(self.angle)
            event.accept()
        else: event.ignore()

    def paint(self,painter,option,widget=None):
        p=painter
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        outline=QColor("#7ab8ff" if self.isSelected() else "#52687d")
        p.setPen(QPen(outline,3 if self.isSelected() else 1.5))
        p.setBrush(QColor("#151e2b"))
        p.drawRoundedRect(QRectF(-43,-43,86,86),9,9)
        p.setPen(QPen(QColor("#354659"),1))
        p.setBrush(QColor("#101720"))
        p.drawEllipse(QRectF(-34,-34,68,68))
        p.save()
        p.rotate(self.angle)
        p.setBrush(QColor("#324255"))
        p.setPen(Qt.PenStyle.NoPen)
        for _ in range(5):
            p.drawPolygon(QPolygonF([QPointF(0,-6),QPointF(4,-27),QPointF(19,-22),QPointF(16,-10)]))
            p.rotate(72)
        p.restore()
        for i in range(12):
            a=(i*math.tau/12)-math.pi/2
            color=QColor(*self.preview[i]) if len(self.preview)==12 else QColor("#3e576d")
            p.setPen(Qt.PenStyle.NoPen);p.setBrush(color)
            p.drawEllipse(QPointF(math.cos(a)*35,math.sin(a)*35),3.5,3.5)
        a=math.radians(self.angle-90)
        p.setPen(QPen(QColor("#f4c577"),2.5))
        p.drawLine(QPointF(math.cos(a)*29,math.sin(a)*29),QPointF(math.cos(a)*42,math.sin(a)*42))
        p.setBrush(QColor("#172333"));p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(-13,-13,26,26))
        p.setPen(QColor("#e8eff9"))
        p.setFont(QFont("Sans Serif",10,QFont.Weight.Bold))
        p.drawText(QRectF(-14,-14,28,28),Qt.AlignmentFlag.AlignCenter,str(self.channel))
        p.setFont(QFont("Sans Serif",8))
        p.drawText(QRectF(-40,25,80,13),Qt.AlignmentFlag.AlignCenter,f"{self.angle}°")

class CaseView(QGraphicsView):
    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.fitInView(self.sceneRect(),Qt.AspectRatioMode.KeepAspectRatio)

class CaseLayoutPanel(QWidget):
    def __init__(self,controller):
        super().__init__()
        self.controller=controller
        self.supported=False
        self.mask=255
        self.pending=None
        self.active_masks={}
        self.loading=True
        self.slot=1
        self.selected=1
        self.links=[]
        try: self.data=loads(str(controller.settings.value(KEY,"")))
        except (ValueError,TypeError): self.data=loads("")
        outer=QVBoxLayout(self)
        bar=QHBoxLayout()
        self.group=QComboBox()
        for i in range(1,9): self.group.addItem(f"Група {i}",i)
        self.group.currentIndexChanged.connect(self._switch)
        bar.addWidget(self.group)
        self.selection=QComboBox()
        for i in range(1,9): self.selection.addItem(f"FAN {i} / ARGB {i}",i)
        self.selection.currentIndexChanged.connect(lambda: self.select_fan(self.selection.currentData()))
        bar.addWidget(self.selection)
        bar.addStretch()
        outer.addLayout(bar)
        self.scene=QGraphicsScene(0,0,640,400,self)
        self.scene.setBackgroundBrush(QBrush(QColor("#101720")))
        self.scene.addRect(QRectF(28,24,584,352),QPen(QColor("#425469"),2),QBrush(QColor("#192431")))
        self.scene.addRect(QRectF(185,137,225,143),QPen(QColor("#354659"),1),QBrush(QColor("#243140")))
        cpu=self.scene.addText("Материнська плата");cpu.setDefaultTextColor(QColor("#8d9fb2"));cpu.setPos(215,150)
        gpu=self.scene.addRect(QRectF(160,255,280,34),QPen(QColor("#40566c")),QBrush(QColor("#2c4050")))
        self.scene.addText("GPU").setPos(265,253)
        self.view=CaseView(self.scene)
        self.view.setMinimumHeight(310)
        self.view.setMinimumWidth(300)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self.view)
        self.fans={}
        for ch,p in enumerate(self.data["positions"],1):
            item=FanItem(self,ch)
            self.fans[ch]=item;self.scene.addItem(item)
            item.angle=p[2];item.setPos(p[0],p[1])
        self.scene.selectionChanged.connect(self._selected_item)
        row=QHBoxLayout()
        row.addWidget(QLabel("Кут:"))
        self.angle=QSpinBox();self.angle.setRange(0,359);self.angle.setSuffix("°");self.angle.setWrapping(True)
        self.angle.valueChanged.connect(self._rotate)
        row.addWidget(self.angle)
        for name,delta in (("−90°",-90),("+90°",90)):
            btn=QPushButton(name);btn.clicked.connect(lambda _=False,d=delta:self.angle.setValue((self.angle.value()+d)%360));row.addWidget(btn)
        self.reverse=QCheckBox("Реверс LED");self.reverse.toggled.connect(self._reverse);row.addWidget(self.reverse)
        self.membership=QPushButton("Додати / вилучити з групи")
        self.membership.clicked.connect(self._toggle_member);row.addWidget(self.membership)
        outer.addLayout(row)
        hint=QLabel("Перетягуй FAN по корпусу. Кут задає зсув LED по кільцю; бурштинова риска — початок. Порядок у списку визначає маршрут ефекту.")
        hint.setWordWrap(True);outer.addWidget(hint)
        controls=QHBoxLayout()
        left=QVBoxLayout();left.addWidget(QLabel("Порядок групи · перетягуй рядки"))
        self.order=QListWidget();self.order.setMaximumHeight(148)
        self.order.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.order.model().rowsMoved.connect(lambda *args:self._changed())
        left.addWidget(self.order)
        order_buttons=QHBoxLayout()
        for title,axis in (("Ліворуч → праворуч",0),("Згори → донизу",1)):
            btn=QPushButton(title);btn.clicked.connect(lambda _=False,a=axis:self._sort(a));order_buttons.addWidget(btn)
        left.addLayout(order_buttons)
        controls.addLayout(left,1)
        form=QFormLayout()
        self.layout=QComboBox();self.layout.addItems(LAYOUTS);form.addRow("Синхронізація:",self.layout)
        self.effect=QComboBox();self.effect.addItems(MODES);form.addRow("Ефект:",self.effect)
        self.gap=QSpinBox();self.gap.setRange(0,64);form.addRow("Проміжок LED:",self.gap)
        self.speed=QSpinBox();self.speed.setRange(1,10);form.addRow("Швидкість:",self.speed)
        self.bright=QSpinBox();self.bright.setRange(0,255);form.addRow("Яскравість:",self.bright)
        self.fade=QSpinBox();self.fade.setRange(0,10000);self.fade.setSuffix(" мс");form.addRow("Перехід:",self.fade)
        self.direction=QCheckBox("Зворотний напрям групи");form.addRow(self.direction)
        self.boot=QCheckBox("Автозапуск з NVS");form.addRow(self.boot)
        self.colors=[[20,160,255],[255,50,140]]
        color_row=QHBoxLayout()
        for i in range(2):
            b=QPushButton(f"Колір {i+1}…");b.clicked.connect(lambda _=False,j=i:self._pick(j));color_row.addWidget(b)
        form.addRow(color_row)
        controls.addLayout(form,1);outer.addLayout(controls)
        actions=QHBoxLayout()
        self.apply=QPushButton("Застосувати групу");self.apply.clicked.connect(lambda:self._apply(False))
        self.save=QPushButton("Зберегти в ESP32");self.save.clicked.connect(lambda:self._apply(True))
        self.read=QPushButton("Зчитати ESP32");self.read.clicked.connect(self._read)
        self.stop=QPushButton("Зупинити групу");self.stop.clicked.connect(self._stop)
        for btn in (self.apply,self.save,self.read,self.stop): actions.addWidget(btn)
        outer.addLayout(actions)
        self.status=QLabel("Локальний макет · для запуску потрібна прошивка FXGROUP")
        self.status.setWordWrap(True);outer.addWidget(self.status)
        for field in (self.layout,self.effect): field.currentIndexChanged.connect(self._changed)
        for field in (self.gap,self.speed,self.bright,self.fade): field.valueChanged.connect(self._changed)
        for field in (self.direction,self.boot): field.toggled.connect(self._changed)
        self.loading=False
        self._load()
        self.select_fan(1)
        self.set_supported(False)
        self.timer=QTimer(self);self.timer.setInterval(120);self.timer.timeout.connect(self._preview);self.timer.start()
        self.deadline=QTimer(self);self.deadline.setSingleShot(True);self.deadline.timeout.connect(self._timeout)

    def _current(self): return self.data["groups"][self.slot-1]
    def _channels(self):
        return [self.order.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.order.count())]
    def _order(self,channels):
        self.order.clear()
        for c in channels:
            item=QListWidgetItem(f"FAN {c}");item.setData(Qt.ItemDataRole.UserRole,c);self.order.addItem(item)

    def _switch(self):
        if self.loading or not hasattr(self,"order"):return
        self._changed()
        self.slot=self.group.currentData()
        self._load()

    def _load(self):
        self.loading=True
        g=self._current()
        self._order(g["channels"])
        for w,v in ((self.layout,g["layout"]),(self.effect,g["mode"]-1)):w.setCurrentIndex(v)
        for w,key in ((self.gap,"gap"),(self.speed,"speed"),(self.bright,"bright"),(self.fade,"fade")):w.setValue(g[key])
        self.direction.setChecked(bool(g["direction"]));self.boot.setChecked(g["boot"])
        self.colors=[list(g["primary"]),list(g["secondary"])]
        self.reverse.setChecked(bool(g["reverse"]&(1<<(self.selected-1))))
        self.loading=False
        self._draw_links()

    def _selected_item(self):
        if self.loading:return
        selected=self.scene.selectedItems()
        if selected and isinstance(selected[0],FanItem):
            self.select_fan(selected[0].channel)

    def select_fan(self,ch):
        if self.loading or not ch or not hasattr(self,"fans") or ch not in self.fans or not hasattr(self,"angle"):return
        self.loading=True
        self.selected=ch
        self.selection.setCurrentIndex(ch-1)
        for c,item in self.fans.items(): item.setSelected(c==ch)
        self.angle.setValue(self.fans[ch].angle)
        self.reverse.setChecked(bool(self._current()["reverse"]&(1<<(ch-1))))
        self.loading=False

    def fan_moved(self,item):
        if self.loading:return
        p=item.pos()
        self.data["positions"][item.channel-1][:2]=[round(p.x()),round(p.y())]
        self._draw_links()

    def _rotate(self,value):
        if self.loading:return
        fan=self.fans[self.selected];fan.angle=value;fan.update()
        self.data["positions"][self.selected-1][2]=value
        self.save_local()

    def _reverse(self,checked):
        if self.loading:return
        g=self._current();bit=1<<(self.selected-1)
        if self.selected not in self._channels():
            self.reverse.blockSignals(True);self.reverse.setChecked(False);self.reverse.blockSignals(False);return
        g["reverse"]=(g["reverse"]|bit) if checked else (g["reverse"]&~bit)
        self.save_local()

    def _toggle_member(self):
        ch=self.selected;channels=self._channels()
        if ch in channels:channels.remove(ch)
        else:
            if not self.mask&(1<<(ch-1)):
                self.status.setText("Канал недоступний");return
            channels.append(ch)
        self._order(channels);self._changed();self.select_fan(ch)

    def _sort(self,axis):
        self._order(sorted(self._channels(),key=lambda c:(self.data["positions"][c-1][axis],c)))
        self._changed()

    def _pick(self,i):
        color=QColorDialog.getColor(QColor(*self.colors[i]),self)
        if color.isValid():self.colors[i]=[color.red(),color.green(),color.blue()];self._changed()

    def _changed(self,*args):
        if self.loading or not hasattr(self,"colors"):return
        g=self._current();channels=self._channels()
        g.update(channels=channels,layout=self.layout.currentIndex(),mode=self.effect.currentIndex()+1,
                 gap=self.gap.value(),speed=self.speed.value(),bright=self.bright.value(),
                 fade=self.fade.value(),direction=int(self.direction.isChecked()),boot=self.boot.isChecked(),
                 primary=list(self.colors[0]),secondary=list(self.colors[1]))
        g["reverse"] &= sum(1<<(c-1) for c in channels)
        self.save_local();self._draw_links()

    def save_local(self):
        if not self.loading:
            self.controller.settings.setValue(KEY,dumps(self.data))

    def _draw_links(self):
        if self.loading or not hasattr(self,"order"):return
        for link in self.links:self.scene.removeItem(link)
        self.links=[]
        ch=self._channels()
        for a,b in zip(ch,ch[1:]):
            p,q=self.fans[a].pos(),self.fans[b].pos()
            line=self.scene.addLine(p.x(),p.y(),q.x(),q.y(),QPen(QColor("#4ca5e7"),3,Qt.PenStyle.DashLine))
            line.setZValue(1);self.links.append(line)

    def _preview(self):
        if not self.isVisible():return
        counts=self.controller.led_counts or [12]*8
        try: frames=preview_group(self._current(),self.data["positions"],counts,time.monotonic())
        except (ValueError,IndexError):frames={}
        for ch,fan in self.fans.items():
            fan.preview=frames.get(ch,[])
            fan.update()

    def set_mask(self,mask):
        self.mask=mask
        for ch,fan in self.fans.items():fan.setOpacity(1.0 if mask&(1<<(ch-1)) else .35)

    def set_supported(self,value):
        self.supported=value
        if not value:
            self.pending=None
            self.active_masks.clear()
        self._buttons()

    def _buttons(self):
        ready=self.supported and self.pending is None and bool(self.controller.port)
        for b in (self.apply,self.save,self.read,self.stop):b.setEnabled(ready)
        self.group.setEnabled(self.pending is None)

    def _apply(self,persist):
        if not self.supported or self.pending is not None or not self.controller.port:return
        self._changed()
        try: cmd=group_command(self.slot,self._current(),self.data["positions"],self.mask)
        except ValueError as exc:self.status.setText(str(exc));return
        shell=self.controller.dashboard
        if shell.studio.active:shell.studio.stop()
        if shell.temperature_argb.active:shell.temperature_argb.stop()
        if shell.native_checkbox.isChecked():shell.native_checkbox.setChecked(False)
        if self.controller.bridge_checkbox.isChecked():self.controller.bridge_checkbox.setChecked(False)
        expected=loads(dumps(self.data))
        self.pending=("set",self.slot,persist,expected)
        self._buttons()
        if not self.controller.send(cmd):self._timeout();return
        self.deadline.start(6000)
        self.status.setText("Очікуємо підтвердження групи ESP32")

    def _read(self):
        if not self.supported or self.pending is not None:return
        self.pending=("read",self.slot,False,None);self._buttons()
        if self.controller.send(f"FXGROUP? {self.slot}"):self.deadline.start(6000)
        else:self._timeout()

    def _stop(self):
        if self.supported and self.pending is None and self.controller.send(f"FXGROUP STOP {self.slot}"):
            self.status.setText("Команда STOP надіслана; зчитай стан")

    def _timeout(self):
        self.pending=None;self._buttons();self.status.setText("Немає підтвердження ESP32; зчитай стан перед повтором")

    def handle_line(self,line):
        if line.startswith("ERR FXGROUP"):
            self.deadline.stop();self.pending=None;self._buttons();self.status.setText(line);return True
        if line=="OK FXGROUP":
            if self.pending and self.pending[0] in ("set","save"):
                phase,slot,persist,expected=self.pending
                self.pending=("verify" if phase=="set" else "saved",slot,persist,expected)
                self.controller.send(f"FXGROUP? {slot}")
            return True
        if not line.startswith("FXGROUP ID="):return False
        try: slot,g,angles,active=parse_group(line)
        except (ValueError,KeyError,TypeError):return True
        self.active_masks[slot]=active
        if not self.pending or self.pending[1]!=slot:return True
        phase,_,persist,expected=self.pending
        self.deadline.stop()
        if phase in ("verify","saved"):
            wanted=expected["groups"][slot-1]
            matches=all(g[k]==wanted[k] for k in g if k not in ("fade","boot"))
            matches=matches and all(angles[c-1]==expected["positions"][c-1][2] for c in wanted["channels"])
            matches=matches and active==sum(1<<(c-1) for c in wanted["channels"])
            if not matches or (phase=="saved" and g["boot"]!=wanted["boot"]):
                self._timeout();self.status.setText("Readback не збігається з чернеткою");return True
            if phase=="verify" and persist:
                self.pending=("save",slot,True,expected)
                self.deadline.start(6000)
                self.controller.send(f"FXGROUP SAVE {slot} {int(wanted['boot'])}")
                return True
            self.status.setText("Збережено в NVS" if phase=="saved" else "Група активна · ESP32 підтвердив")
        elif phase=="read":
            if slot==self.slot:
                g["fade"]=self._current()["fade"]
                self.data["groups"][slot-1]=g
                for c in g["channels"]:
                    self.data["positions"][c-1][2]=angles[c-1]
                    self.fans[c].angle=angles[c-1];self.fans[c].update()
                self._load();self.select_fan(self.selected);self.save_local()
            self.status.setText(f"ESP32: група {slot} · активна маска {active}")
        self.pending=None;self._buttons()
        return True
