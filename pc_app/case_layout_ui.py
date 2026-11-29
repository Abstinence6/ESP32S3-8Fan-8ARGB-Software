"""Schematic PC layout and autonomous ARGB group editor."""
from __future__ import annotations
import math
import time
try:
    from .brightness_widgets import BrightnessSlider
except ImportError:
    from brightness_widgets import BrightnessSlider

from PySide6.QtCore import QPointF,QRectF,Qt,QTimer
from PySide6.QtGui import (QColor,QBrush,QPen,QPainter,QFont,QPolygonF,
    QPainterPath,QLinearGradient,QRadialGradient)
from PySide6.QtWidgets import (QWidget,QHBoxLayout,QVBoxLayout,QFormLayout,QGraphicsView,
    QGraphicsScene,QGraphicsObject,QGraphicsItem,QLabel,QComboBox,QSpinBox,QCheckBox,
    QPushButton,QListWidget,QListWidgetItem,QAbstractItemView,QColorDialog,
    QFrame,QGridLayout,QSizePolicy,QDialog,QDialogButtonBox)
try:
    from .case_layout import (KEY,LAYOUTS,MODES,DEFAULT_POSITIONS,loads,dumps,group_command,parse_group,preview_group)
except ImportError:
    from case_layout import (KEY,LAYOUTS,MODES,DEFAULT_POSITIONS,loads,dumps,group_command,parse_group,preview_group)

# The canvas is deliberately dark in either application theme: lit LEDs
# remain readable, while every ordinary control follows the dashboard palette.
ACCENT = "#57c9ed"
GROUP_COLORS = ("#57c9ed","#bfa0ff","#69e2b2","#ffc46b","#ff859c","#8ab6ff","#d8df7b","#b3bdce")

def _pen(color,width=1):
    return QPen(QColor(color),width)

def _gradient(x1,y1,x2,y2,a,b):
    result=QLinearGradient(x1,y1,x2,y2)
    result.setColorAt(0,QColor(a));result.setColorAt(1,QColor(b))
    return QBrush(result)

def _label(text,role="minor"):
    label=QLabel(text)
    label.setProperty("role",role)
    label.setWordWrap(True)
    return label

def _card():
    frame=QFrame()
    frame.setObjectName("quietCard")
    layout=QVBoxLayout(frame)
    layout.setContentsMargins(11,10,11,10)
    layout.setSpacing(7)
    return frame,layout

class CaseBackdrop(QGraphicsItem):
    """Vector chassis illustration. No assets, fixed coordinate system or 3-D engine."""
    def __init__(self):
        super().__init__()
        self.setZValue(-10)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def boundingRect(self):
        return QRectF(0,0,640,400)

    def paint(self,p,option,widget=None):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.boundingRect(),_gradient(0,0,640,400,"#111a27","#080f19"))
        # Soft case shadow and brushed, bevelled outer frame.
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0,0,0,110));p.drawRoundedRect(QRectF(26,25,594,359),17,17)
        p.setPen(_pen("#405269",1.5));p.setBrush(_gradient(28,22,610,378,"#344356","#17222e"))
        p.drawRoundedRect(QRectF(23,18,594,357),15,15)
        p.setPen(_pen("#0b1119",2));p.setBrush(_gradient(31,33,609,359,"#101d29","#142130"))
        p.drawRoundedRect(QRectF(34,31,572,331),10,10)
        # Mesh mounting rails, shown underneath the freely movable fans.
        p.setPen(_pen("#26374b"));p.setBrush(QColor("#101a25"))
        for rect in (QRectF(49,45,518,85),QRectF(459,133,128,215),QRectF(48,138,99,169)):
            p.drawRoundedRect(rect,5,5)
            for y in range(int(rect.top())+8,int(rect.bottom())-3,9):
                for x in range(int(rect.left())+8,int(rect.right())-3,9):
                    p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor("#263647"))
                    p.drawEllipse(QPointF(x,y),1.35,1.35)
            p.setPen(_pen("#26374b"));p.setBrush(QColor("#101a25"))
        # Mainboard, VRM, processor socket, memory, GPU, PSU cover.
        p.setPen(_pen("#3a5366"));p.setBrush(_gradient(169,137,430,322,"#243b45","#172b37"))
        p.drawRoundedRect(QRectF(166,135,269,177),6,6)
        p.setPen(_pen("#38545d",.65))
        for i in range(8):
            y=152+i*12
            p.drawLine(QPointF(180,y),QPointF(205,y))
            p.drawLine(QPointF(205,y),QPointF(215,y+9))
            p.drawLine(QPointF(215,y+9),QPointF(250,y+9))
        p.setPen(_pen("#60758c"));p.setBrush(_gradient(214,161,300,230,"#536578","#273445"))
        p.drawRoundedRect(QRectF(218,156,78,70),7,7)
        p.setPen(_pen("#132231"));p.setBrush(QColor("#172431"))
        p.drawRoundedRect(QRectF(229,167,56,48),4,4)
        p.setPen(QColor("#a0b7c9"));p.setFont(QFont("Sans Serif",9,QFont.Weight.Bold))
        p.drawText(QRectF(229,167,56,48),Qt.AlignmentFlag.AlignCenter,"CPU")
        for i in range(4):
            x=319+i*16
            p.setPen(_pen("#46596d"));p.setBrush(_gradient(x,150,x+10,220,"#526779","#273a4c"))
            p.drawRoundedRect(QRectF(x,151,11,81),2,2)
            p.setPen(_pen("#8fa1b5"));p.drawLine(QPointF(x+2,154),QPointF(x+9,154))
        p.setPen(_pen("#43596c"));p.setBrush(_gradient(172,248,441,295,"#405365","#172631"))
        p.drawRoundedRect(QRectF(159,246,282,48),6,6)
        p.setPen(_pen("#607388"));p.drawLine(QPointF(171,252),QPointF(429,252))
        p.setPen(QColor("#c1cedc"));p.setFont(QFont("Sans Serif",8,QFont.Weight.Bold))
        p.drawText(QRectF(178,259,245,25),Qt.AlignmentFlag.AlignCenter,"GRAPHICS CARD")
        p.setPen(_pen("#34475b"));p.setBrush(_gradient(42,316,453,356,"#26384a","#121e2b"))
        p.drawRoundedRect(QRectF(43,316,404,38),4,4)
        p.setPen(QColor("#8197ad"));p.setFont(QFont("Sans Serif",7))
        p.drawText(QRectF(58,324,180,18),Qt.AlignmentFlag.AlignVCenter,"PSU / CABLE COVER")
        # Captive screws and chassis feet.
        p.setPen(_pen("#64788a"));p.setBrush(QColor("#182431"))
        for x,y in ((31,27),(609,27),(31,366),(609,366)):
            p.drawEllipse(QPointF(x,y),3,3);p.drawLine(QPointF(x-1.5,y),QPointF(x+1.5,y))
        p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor("#4a5a69"))
        for x in (63,506):p.drawRoundedRect(QRectF(x,375,68,6),2,2)

class FanItem(QGraphicsObject):
    def __init__(self,owner,ch):
        super().__init__()
        self.owner=owner
        self.channel=ch
        self.angle=0
        self.preview=[]
        self.order_index=0
        self.group_color=None
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable|
                      QGraphicsItem.GraphicsItemFlag.ItemIsSelectable|
                      QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setZValue(2)
        self.setToolTip(f"FAN / ARGB {ch} · перетягни, Shift+колесо — обертання")

    def boundingRect(self):
        return QRectF(-47,-47,94,94)

    def itemChange(self,change,value):
        if change==QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            return QPointF(max(48,min(592,value.x())),max(48,min(352,value.y())))
        if change==QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.owner.fan_moved(self)
        return super().itemChange(change,value)

    def mousePressEvent(self,event):
        super().mousePressEvent(event)
        if event.button()==Qt.MouseButton.LeftButton:
            self.owner.select_fan(self.channel)

    def mouseReleaseEvent(self,event):
        super().mouseReleaseEvent(event)
        self.owner.save_local()

    def wheelEvent(self,event):
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            angle=(self.angle+(15 if event.delta()>0 else -15))%360
            self.owner.select_fan(self.channel)
            self.owner.angle.setValue(angle)
            event.accept()
        else: event.ignore()

    def paint(self,p,option,widget=None):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        selected=self.isSelected()
        # A rendered fan frame, recessed hub and swept, curved blades.
        p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor(0,0,0,135))
        p.drawRoundedRect(QRectF(-43,-41,87,87),12,12)
        p.setPen(_pen(ACCENT if selected else self.group_color or "#506276",2.2 if selected else 1.25))
        p.setBrush(_gradient(-43,-43,43,43,"#435268","#172332"))
        p.drawRoundedRect(QRectF(-43,-43,86,86),11,11)
        p.setPen(_pen("#152230"));p.setBrush(_gradient(-34,-34,34,34,"#233344","#0c131d"))
        p.drawEllipse(QRectF(-36,-36,72,72))
        for x in (-34,34):
            for y in (-34,34):
                p.setPen(_pen("#6b7e8e",.6));p.setBrush(QColor("#101a26"))
                p.drawEllipse(QPointF(x,y),2.7,2.7)
        p.save();p.rotate(self.angle)
        blade=QPainterPath(QPointF(0,-8))
        blade.cubicTo(QPointF(-8,-17),QPointF(-6,-29),QPointF(10,-29))
        blade.cubicTo(QPointF(24,-27),QPointF(23,-14),QPointF(12,-7))
        blade.quadTo(QPointF(6,-3),QPointF(0,-8))
        for _ in range(7):
            p.setPen(_pen("#65788b",.6))
            p.setBrush(_gradient(0,-29,13,-7,"#68798a","#344454"))
            p.drawPath(blade);p.rotate(360/7)
        p.restore()
        # Render each schematic LED as an illuminated arc instead of dots.
        for i in range(12):
            rgb=self.preview[i] if len(self.preview)==12 else (34,48,64)
            color=QColor(*rgb)
            if max(rgb)>0 and len(self.preview)==12:
                glow=QColor(color);glow.setAlpha(72)
                pen=QPen(glow,9);pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(pen);p.drawArc(QRectF(-36,-36,72,72),round((90-i*30-12)*16),24*16)
            pen=QPen(color,4);pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen);p.drawArc(QRectF(-36,-36,72,72),round((90-i*30-12)*16),24*16)
        # Angular reference is physically meaningful, separate from RPM.
        a=math.radians(self.angle-90)
        p.setPen(_pen("#ffd08a",2.7))
        p.drawLine(QPointF(math.cos(a)*29,math.sin(a)*29),QPointF(math.cos(a)*43,math.sin(a)*43))
        hub=QRadialGradient(-3,-4,19)
        hub.setColorAt(0,QColor("#46586a"));hub.setColorAt(1,QColor("#101a28"))
        p.setPen(_pen("#7a8d9e",.8));p.setBrush(QBrush(hub))
        p.drawEllipse(QRectF(-14,-14,28,28))
        p.setPen(QColor("#f0f5fa"));p.setFont(QFont("Sans Serif",10,QFont.Weight.Bold))
        p.drawText(QRectF(-14,-14,28,28),Qt.AlignmentFlag.AlignCenter,f"{self.channel:02d}")
        if self.order_index:
            p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor(self.group_color or ACCENT))
            p.drawRoundedRect(QRectF(-44,-44,20,15),4,4)
            p.setPen(QColor("#102131"));p.setFont(QFont("Sans Serif",7,QFont.Weight.Bold))
            p.drawText(QRectF(-44,-44,20,15),Qt.AlignmentFlag.AlignCenter,str(self.order_index))
        if selected:
            p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor("#101b28"))
            p.drawRoundedRect(QRectF(-20,28,40,15),4,4)
            p.setPen(QColor("#e4f4ff"));p.setFont(QFont("Sans Serif",8))
            p.drawText(QRectF(-20,28,40,15),Qt.AlignmentFlag.AlignCenter,f"{self.angle}°")

class CaseView(QGraphicsView):
    def __init__(self,scene):
        super().__init__(scene)
        self.setObjectName("caseCanvas")
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setBackgroundBrush(QBrush(QColor("#101925")))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Expanding)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.fitInView(self.sceneRect(),Qt.AspectRatioMode.KeepAspectRatio)

    def showEvent(self,event):
        super().showEvent(event)
        self.fitInView(self.sceneRect(),Qt.AspectRatioMode.KeepAspectRatio)

class CaseLayoutPanel(QWidget):
    def __init__(self,controller):
        super().__init__()
        self.controller=controller
        self.supported=False
        self.identify_supported=False
        self.mask=255
        self.pending=None
        self.active_masks={}
        self.loading=True
        self.slot=1
        self.selected=1
        self.links=[]
        try: self.data=loads(str(controller.settings.value(KEY,"")))
        except (ValueError,TypeError): self.data=loads("")
        self.installed_mask=255
        self._display_order=[]
        outer=QVBoxLayout(self)
        outer.setContentsMargins(0,0,0,0)
        outer.setSpacing(9)

        top,bar_box=_card()
        bar=QHBoxLayout();bar.setSpacing(8)
        self.group=QComboBox()
        self.group.setAccessibleName("ARGB група")
        for i in range(1,9): self.group.addItem(f"Група {i:02d}",i)
        self.group.currentIndexChanged.connect(self._switch)
        bar.addWidget(self.group)
        self.group_summary=_label("0 каналів · локальна чернетка")
        bar.addWidget(self.group_summary,1)
        self.manage_channels=QPushButton("Канали…")
        self.manage_channels.setToolTip("Позначити встановлені вентилятори та повернути приховані")
        self.manage_channels.clicked.connect(self._manage_channels)
        bar.addWidget(self.manage_channels)
        game=QPushButton("Ігри…");game.clicked.connect(lambda:self.controller.open_game_sync())
        bar.addWidget(game)
        bar_box.addLayout(bar)
        outer.addWidget(top)

        self.workspace=QHBoxLayout()
        self.workspace.setSpacing(10)
        canvas,canvas_box=_card()
        heading=QHBoxLayout()
        heading.addWidget(_label("КОРПУС · ВИГЛЯД ЗБОКУ","sectionLabel"),1)
        self.reset_layout=QPushButton("Скинути позиції")
        self.reset_layout.setToolTip("Тільки координати макета; кути, групи та ESP32 без змін")
        self.reset_layout.clicked.connect(self._reset_positions)
        heading.addWidget(self.reset_layout)
        canvas_box.addLayout(heading)
        self.scene=QGraphicsScene(0,0,640,400,self)
        self.scene.addItem(CaseBackdrop())
        self.view=CaseView(self.scene)
        self.view.setMinimumHeight(320)
        self.view.setMaximumHeight(520)
        self.view.setMinimumWidth(260)
        canvas_box.addWidget(self.view,1)
        self.fans={}
        for ch,pos in enumerate(self.data["positions"],1):
            item=FanItem(self,ch)
            self.fans[ch]=item;self.scene.addItem(item)
            item.angle=pos[2];item.setPos(pos[0],pos[1])
        self.scene.selectionChanged.connect(self._selected_item)
        self.canvas_hint=_label("Перетягни FAN · Shift + колесо — поворот · стрілки показують напрям проходження ефекту.")
        canvas_box.addWidget(self.canvas_hint)
        canvas_box.addWidget(_label("МАРШРУТ ЕФЕКТУ","sectionLabel"))
        self.order=QListWidget();self.order.setMinimumHeight(86);self.order.setMaximumHeight(108)
        self.order.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.order.model().rowsMoved.connect(lambda *args:self._changed())
        self.order.setToolTip("Перетягни рядки, щоб змінити порядок LED-каналів")
        canvas_box.addWidget(self.order)
        buttons=QHBoxLayout()
        for title,axis in (("Зліва направо",0),("Згори вниз",1)):
            btn=QPushButton(title);btn.clicked.connect(lambda _=False,a=axis:self._sort(a));buttons.addWidget(btn)
        canvas_box.addLayout(buttons)
        self.workspace.addWidget(canvas,3)

        inspector=QWidget()
        inspector.setMinimumWidth(255)
        inspector.setMaximumWidth(340)
        side=QVBoxLayout(inspector);side.setContentsMargins(0,0,0,0);side.setSpacing(8)
        fan_card,fan_box=_card()
        fan_box.addWidget(_label("ВИБРАНИЙ ВЕНТИЛЯТОР","sectionLabel"))
        self.selection=QComboBox()
        self.selection.setAccessibleName("Вентилятор на макеті")
        for i in range(1,9):self.selection.addItem(f"FAN {i:02d} / ARGB {i:02d}",i)
        self.selection.currentIndexChanged.connect(lambda: self.select_fan(self.selection.currentData()))
        fan_box.addWidget(self.selection)
        self.identify_button=QPushButton("Індикація · блимнути")
        self.identify_button.setToolTip("Вибраний ARGB тричі блимає білим; поточний ефект і NVS не змінюються.")
        self.identify_button.clicked.connect(self._identify)
        self.identify_button.setEnabled(False)
        fan_box.addWidget(self.identify_button)
        self.fan_summary=_label("Позиція / група")
        fan_box.addWidget(self.fan_summary)
        row=QHBoxLayout()
        self.angle=QSpinBox();self.angle.setRange(0,359);self.angle.setSuffix("°");self.angle.setWrapping(True)
        self.angle.setAccessibleName("Кут повороту LED")
        self.angle.valueChanged.connect(self._rotate)
        self.rotate_buttons=[]
        for name,delta in (("−90°",-90),("+90°",90)):
            btn=QPushButton(name);btn.clicked.connect(lambda _=False,d=delta:self.angle.setValue((self.angle.value()+d)%360))
            self.rotate_buttons.append(btn)
        row.addWidget(self.rotate_buttons[0]);row.addWidget(self.angle,1);row.addWidget(self.rotate_buttons[1])
        fan_box.addLayout(row)
        self.reverse=QCheckBox("Реверс LED");self.reverse.toggled.connect(self._reverse);fan_box.addWidget(self.reverse)
        self.membership=QPushButton("Додати до групи");self.membership.clicked.connect(self._toggle_member);fan_box.addWidget(self.membership)
        self.hide_fan=QPushButton("Приховати FAN");self.hide_fan.setToolTip("Локально позначити як невстановлений; не змінює PWM або прошивку.")
        self.hide_fan.clicked.connect(self._hide_selected);fan_box.addWidget(self.hide_fan)
        side.addWidget(fan_card)

        effects_card,effect_box=_card()
        effect_box.addWidget(_label("ГРУПОВИЙ ЕФЕКТ","sectionLabel"))
        form=QFormLayout();form.setSpacing(5)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.layout=QComboBox();self.layout.addItems(LAYOUTS);form.addRow("Режим",self.layout)
        self.effect=QComboBox();self.effect.addItems(MODES);form.addRow("Ефект",self.effect)
        self.gap=QSpinBox();self.gap.setRange(0,64);form.addRow("Проміжок",self.gap)
        self.speed=QSpinBox();self.speed.setRange(1,10);form.addRow("Швидкість",self.speed)
        self.bright=BrightnessSlider();form.addRow("Яскравість",self.bright)
        self.fade=QSpinBox();self.fade.setRange(0,10000);self.fade.setSuffix(" мс");form.addRow("Перехід",self.fade)
        self.direction=QCheckBox("Зворотний напрям групи");form.addRow(self.direction)
        self.boot=QCheckBox("Автозапуск з NVS");form.addRow(self.boot)
        self.colors=[[20,160,255],[255,50,140]]
        color_row=QHBoxLayout();self.swatches=[]
        for i in range(2):
            b=QPushButton(f"Колір {i+1}…");b.clicked.connect(lambda _=False,j=i:self._pick(j))
            self.swatches.append(b);color_row.addWidget(b)
        effect_box.addLayout(form);effect_box.addLayout(color_row)
        side.addWidget(effects_card)
        side.addStretch(1)
        self.workspace.addWidget(inspector,2)
        outer.addLayout(self.workspace,1)
        footer,footer_box=_card()
        actions=QHBoxLayout();actions.setSpacing(6)
        self.apply=QPushButton("Застосувати");self.apply.setProperty("role","primary");self.apply.clicked.connect(lambda:self._apply(False))
        self.save=QPushButton("Зберегти в ESP32");self.save.clicked.connect(lambda:self._apply(True))
        self.read=QPushButton("Зчитати");self.read.clicked.connect(self._read)
        self.stop=QPushButton("Зупинити");self.stop.clicked.connect(self._stop)
        for btn in (self.apply,self.save,self.read,self.stop):actions.addWidget(btn)
        footer_box.addLayout(actions)
        self.status=_label("Локальна чернетка · ESP32 ще не підтвердив групу")
        footer_box.addWidget(self.status)
        outer.addWidget(footer)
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
    def _visible_channels(self):
        return [ch for ch in self._channels() if self.installed_mask & (1 << (ch-1))]

    def _effective_group(self):
        # Hidden channels are omitted only from the requested scene; the local
        # draft keeps membership/order and positions until explicitly edited.
        g=dict(self._current())
        g["channels"]=self._visible_channels()
        g["reverse"] &= sum(1<<(c-1) for c in g["channels"])
        return g

    def _channels(self):
        return [self.order.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.order.count())]
    def _order(self,channels):
        self.order.clear()
        for index,c in enumerate(channels,1):
            item=QListWidgetItem(f"FAN {c:02d}");item.setData(Qt.ItemDataRole.UserRole,c);self.order.addItem(item)
            item.setHidden(not bool(self.installed_mask&(1<<(c-1))))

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
        self._update_swatches()
        self._draw_links()
        self._update_inspector()

    def _selected_item(self):
        if self.loading:return
        selected=self.scene.selectedItems()
        if selected and isinstance(selected[0],FanItem):
            self.select_fan(selected[0].channel)

    def select_fan(self,ch):
        if self.loading or not ch or not hasattr(self,"fans") or ch not in self.fans or not hasattr(self,"angle") or not self.installed_mask&(1<<(ch-1)):return
        self.loading=True
        self.selected=ch
        self.selection.setCurrentIndex(ch-1)
        for c,item in self.fans.items(): item.setSelected(c==ch)
        self.angle.setValue(self.fans[ch].angle)
        self.reverse.setChecked(bool(self._current()["reverse"]&(1<<(ch-1))))
        self.loading=False
        self._update_inspector()

    def fan_moved(self,item):
        if self.loading:return
        p=item.pos()
        self.data["positions"][item.channel-1][:2]=[round(p.x()),round(p.y())]
        self._draw_links()
        if item.channel==self.selected:self._update_inspector()

    def _rotate(self,value):
        if self.loading:return
        fan=self.fans[self.selected];fan.angle=value;fan.update()
        self.data["positions"][self.selected-1][2]=value
        self.save_local()
        self._update_inspector()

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
        if color.isValid():self.colors[i]=[color.red(),color.green(),color.blue()];self._changed();self._update_swatches()

    def _changed(self,*args):
        if self.loading or not hasattr(self,"colors"):return
        g=self._current();channels=self._channels()
        g.update(channels=channels,layout=self.layout.currentIndex(),mode=self.effect.currentIndex()+1,
                 gap=self.gap.value(),speed=self.speed.value(),bright=self.bright.value(),
                 fade=self.fade.value(),direction=int(self.direction.isChecked()),boot=self.boot.isChecked(),
                 primary=list(self.colors[0]),secondary=list(self.colors[1]))
        g["reverse"] &= sum(1<<(c-1) for c in channels)
        self.save_local();self._draw_links();self._update_inspector()

    def save_local(self):
        if not self.loading:
            self.controller.settings.setValue(KEY,dumps(self.data))

    def _update_swatches(self):
        for i,button in enumerate(self.swatches):
            color=QColor(*self.colors[i]);fg="#0c1821" if color.lightness()>135 else "#ffffff"
            button.setText(f"{i+1} · {color.name().upper()}")
            button.setStyleSheet(f"QPushButton {{background:{color.name()};color:{fg};font-weight:600;}}")

    def _manage_channels(self):
        shell=getattr(self.controller,"dashboard",None)
        if shell:shell.open_installed_channels()

    def _hide_selected(self):
        shell=getattr(self.controller,"dashboard",None)
        if shell and self.installed_mask&(1<<(self.selected-1)):
            ch=self.selected
            shell.set_installed_mask(self.installed_mask&~(1<<(ch-1)))
            self.status.setText(f"FAN {ch:02d} приховано · поверни через «Канали…»")

    def _reset_positions(self):
        for ch,(x,y,_) in enumerate(DEFAULT_POSITIONS,1):
            self.fans[ch].setPos(x,y)
        self.save_local()

    def _update_inspector(self):
        if self.loading or not hasattr(self,"hide_fan"):return
        present=bool(self.installed_mask&(1<<(self.selected-1)))
        member=self.selected in self._visible_channels()
        available=present and bool(self.mask&(1<<(self.selected-1)))
        for w in (self.angle,*self.rotate_buttons,self.hide_fan):w.setEnabled(present)
        self.membership.setEnabled(available or member)
        self.reverse.setEnabled(member)
        self.membership.setText("Вилучити з групи" if member else "Додати до групи")
        self.hide_fan.setText(f"Приховати FAN {self.selected:02d}" if present else "Немає FAN")
        if present:
            p=self.fans[self.selected].pos()
            self.fan_summary.setText(f"X {round(p.x())} · Y {round(p.y())} · "+("у цій групі" if member else "поза групою"))
        else:self.fan_summary.setText("Усі вентилятори приховано. Відкрий «Канали…».")
        self.selection.setEnabled(bool(self.installed_mask))
        self.group_summary.setText(f"{len(self._visible_channels())} у групі · {self.installed_mask.bit_count()} встановлено")
        self._buttons()

    def _draw_links(self):
        if self.loading or not hasattr(self,"order"):return
        for link in self.links:self.scene.removeItem(link)
        self.links=[]
        ch=self._visible_channels()
        color=GROUP_COLORS[self.slot-1]
        for fan in self.fans.values():
            fan.order_index=ch.index(fan.channel)+1 if fan.channel in ch else 0
            others=[i for i,g in enumerate(self.data["groups"]) if fan.channel in g["channels"]]
            fan.group_color=color if fan.order_index else GROUP_COLORS[others[0]] if others else None
            fan.update()
        # Route uses arrowheads outside the fan frames. A short or overlapping
        # segment is omitted instead of drawing a backwards arrow.
        route=list(reversed(ch)) if self.direction.isChecked() else ch
        for a,b in zip(route,route[1:]):
            p,q=self.fans[a].pos(),self.fans[b].pos()
            dx,dy=q.x()-p.x(),q.y()-p.y()
            length=math.hypot(dx,dy)
            if length<4:continue
            ux,uy=dx/length,dy/length
            # Stop at the frame rather than drawing over the LED ring.
            inset=min(43/max(abs(ux),abs(uy)),length*.40)
            start=QPointF(p.x()+ux*inset,p.y()+uy*inset)
            finish=QPointF(q.x()-ux*inset,q.y()-uy*inset)
            glow=QColor(color);glow.setAlpha(65)
            line=self.scene.addLine(start.x(),start.y(),finish.x(),finish.y(),QPen(glow,6))
            line.setZValue(0);line.setAcceptedMouseButtons(Qt.MouseButton.NoButton);self.links.append(line)
            line=self.scene.addLine(start.x(),start.y(),finish.x(),finish.y(),_pen(color,2.4))
            line.setZValue(1);line.setAcceptedMouseButtons(Qt.MouseButton.NoButton);self.links.append(line)
            tip=QPointF(finish.x(),finish.y())
            arrow=QPolygonF([tip,QPointF(tip.x()-ux*8-uy*4,tip.y()-uy*8+ux*4),
                            QPointF(tip.x()-ux*8+uy*4,tip.y()-uy*8-ux*4)])
            item=self.scene.addPolygon(arrow,QPen(Qt.PenStyle.NoPen),QBrush(QColor(color)))
            item.setZValue(1);item.setAcceptedMouseButtons(Qt.MouseButton.NoButton);self.links.append(item)
        self._display_order=ch

    def _preview(self):
        if not self.isVisible():return
        counts=self.controller.led_counts or [12]*8
        try:frames=preview_group(self._effective_group(),self.data["positions"],counts,time.monotonic())
        except (ValueError,IndexError):frames={}
        for ch,fan in self.fans.items():
            if fan.isVisible():
                fan.preview=frames.get(ch,[])
                fan.update()

    def set_installed_mask(self,mask):
        self.installed_mask=mask
        self.loading=True
        for ch,fan in self.fans.items():
            present=bool(mask&(1<<(ch-1)))
            fan.setVisible(present)
            if not present:fan.setSelected(False)
            self.selection.view().setRowHidden(ch-1,not present)
            item=self.selection.model().item(ch-1)
            if item:item.setEnabled(present)
        for i in range(self.order.count()):
            item=self.order.item(i)
            item.setHidden(not bool(mask&(1<<(item.data(Qt.ItemDataRole.UserRole)-1))))
        self.loading=False
        if mask:
            ch=self.selected if mask&(1<<(self.selected-1)) else next(c for c in range(1,9) if mask&(1<<(c-1)))
            self.select_fan(ch)
        else:
            self.selection.blockSignals(True);self.selection.setCurrentIndex(-1);self.selection.blockSignals(False)
        self._draw_links()
        self._update_inspector()

    def set_mask(self,mask):
        self.mask=mask
        for ch,fan in self.fans.items():fan.setOpacity(1.0 if mask&(1<<(ch-1)) else .35)
        self._update_inspector()

    def set_supported(self,value):
        self.supported=value
        if not value:
            self.pending=None
            self.active_masks.clear()
            self.identify_supported=False
        self._buttons()

    def set_identify_supported(self, value):
        self.identify_supported=bool(value)
        self._buttons()

    def _can_identify(self):
        return (self.identify_supported and bool(self.controller.port) and
                self.pending is None and bool(self.mask & self.installed_mask & (1 << (self.selected-1))))

    def _identify(self):
        if not self._can_identify():return
        ch=self.selected
        if self.controller.send(f"IDENTIFY {ch}"):
            self.status.setText(f"ARGB {ch:02d} · запит індикації надіслано")

    def _buttons(self):
        ready=self.supported and self.pending is None and bool(self.controller.port)
        for b in (self.apply,self.save):b.setEnabled(ready and bool(self._visible_channels()))
        for b in (self.read,self.stop):b.setEnabled(ready)
        self.group.setEnabled(self.pending is None)
        self.identify_button.setEnabled(self._can_identify())

    def _apply(self,persist):
        if not self.supported or self.pending is not None or not self.controller.port:return
        self._changed()
        try: cmd=group_command(self.slot,self._effective_group(),self.data["positions"],self.mask)
        except ValueError as exc:self.status.setText(str(exc));return
        shell=self.controller.dashboard
        if shell.studio.active:shell.studio.stop()
        if shell.temperature_argb.active:shell.temperature_argb.stop()
        if shell.native_checkbox.isChecked():shell.native_checkbox.setChecked(False)
        if self.controller.bridge_checkbox.isChecked():self.controller.bridge_checkbox.setChecked(False)
        expected=loads(dumps(self.data))
        expected["groups"][self.slot-1]=self._effective_group()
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
        if line.startswith("OK IDENTIFY CH="):
            self.status.setText("ESP32 підтвердив індикацію ARGB " + line.split("=")[-1] + " · три спалахи")
            return True
        if line.startswith("ERR IDENTIFY"):
            self.status.setText("Індикація недоступна: " + line)
            return True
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
