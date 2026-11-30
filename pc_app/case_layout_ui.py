"""Schematic PC layout and autonomous ARGB group editor."""
from __future__ import annotations
import math
import time
import json
try:
    from .brightness_widgets import BrightnessSlider
    from .v28_widgets import LedRing, paint_ring
except ImportError:
    from brightness_widgets import BrightnessSlider
    from v28_widgets import LedRing, paint_ring

from PySide6.QtCore import QEvent,QPointF,QRect,QRectF,QSize,Qt,QTimer,Signal
from PySide6.QtGui import (QColor,QBrush,QPen,QPainter,QFont,QPolygonF,
    QPainterPath,QLinearGradient,QRadialGradient,QPalette,QKeySequence,QShortcut)
from PySide6.QtWidgets import (QWidget,QHBoxLayout,QVBoxLayout,QFormLayout,QGraphicsView,
    QGraphicsScene,QGraphicsObject,QGraphicsItem,QLabel,QComboBox,QSpinBox,QCheckBox,
    QPushButton,QListWidget,QListWidgetItem,QAbstractItemView,QColorDialog,
    QFrame,QGridLayout,QSizePolicy,QDialog,QDialogButtonBox,QLineEdit,QInputDialog,QSlider,
    QBoxLayout,QStyledItemDelegate,QStyle,QStackedWidget,QMessageBox)
try:
    from .case_layout import (KEY,LAYOUTS,FIRST_SPATIAL,MAX_LAYOUT,GROUP_PRESETS,MODES,DEFAULT_POSITIONS,LEGACY_DEFAULT_POSITIONS,CASE_W,CASE_H,FAN_SIZE,FAN_SIZES_MM,FAN_VIEW_MARGIN,load_fan_sizes,GRID,clamp_position,loads,dumps,group_command,parse_group,parse_group_geometry,preview_group)
except ImportError:
    from case_layout import (KEY,LAYOUTS,FIRST_SPATIAL,MAX_LAYOUT,GROUP_PRESETS,MODES,DEFAULT_POSITIONS,LEGACY_DEFAULT_POSITIONS,CASE_W,CASE_H,FAN_SIZE,FAN_SIZES_MM,FAN_VIEW_MARGIN,load_fan_sizes,GRID,clamp_position,loads,dumps,group_command,parse_group,parse_group_geometry,preview_group)

try:
    from .case_geometry import CaseGeometry, KEY as PHYSICAL_KEY, VIEWS, VIEW_LABELS
    from .case_geometry_ui import CaseProjectionCanvas, CasePlacementControls, edit_case_dimensions
except ImportError:
    from case_geometry import CaseGeometry, KEY as PHYSICAL_KEY, VIEWS, VIEW_LABELS
    from case_geometry_ui import CaseProjectionCanvas, CasePlacementControls, edit_case_dimensions

# Chassis follows the current theme; ring artwork retains its contrast.
ACCENT = "#6bbdff"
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
    label.setTextFormat(Qt.TextFormat.PlainText)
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
    """Vinga Elegant v28 side elevation (front right, rear left, mATX PCB).

    All coordinates follow the approved reference art. The chassis/PCB/GPU
    drawing is illustrative, not a physical clearance or pinout drawing.
    """
    def __init__(self):
        super().__init__()
        self.appearance=0
        self.dark=True
        self.grid=True
        self.setZValue(-10)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setCacheMode(QGraphicsItem.CacheMode.DeviceCoordinateCache)

    def boundingRect(self):
        return QRectF(0,0,CASE_W,CASE_H)

    def paint(self,p,option,widget=None):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg,panel,control,border,muted = (
            ("#101318","#181e26","#1e2631","#303b49","#9baabc") if self.dark else
            ("#eef2f7","#ffffff","#f4f7fa","#d6dee8","#586b80")
        )
        p.fillRect(self.boundingRect(),_gradient(0,0,CASE_W,CASE_H,control,bg))
        if self.grid:
            p.setPen(_pen(border,.65))
            for x in range(0,CASE_W,GRID):p.drawLine(QPointF(x,0),QPointF(x,CASE_H))
            for y in range(0,CASE_H,GRID):p.drawLine(QPointF(0,y),QPointF(CASE_W,y))
        simple=self.appearance==2
        frame=self.appearance==1
        # Coordinates match v28 source: translate(485,70) scale(-1,1).
        def R(x,y,w,h):return QRectF(485-x-w,70+y,w,h)
        def point(x,y):return QPointF(485-x,70+y)
        def rect(x,y,w,h,r=2,fill=panel,stroke=border,width=.8):
            p.setPen(_pen(stroke,width) if stroke else Qt.PenStyle.NoPen)
            p.setBrush(QColor(fill) if fill else Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(R(x,y,w,h),r,r)
        def text(x,y,value,size=6.6,bold=False,angle=0,align=Qt.AlignmentFlag.AlignCenter):
            p.save();p.translate(point(x,y));p.rotate(angle)
            font=QFont("Segoe UI")
            font.setPixelSize(max(5,round(size)))
            font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
            p.setFont(font);p.setPen(QColor(muted))
            p.drawText(QRectF(-68,-8,136,16),align,value);p.restore()
        def line(x1,y1,x2,y2,color=border,width=.8):
            p.setPen(_pen(color,width));p.drawLine(point(x1,y1),point(x2,y2))
        def bolt(x,y):
            p.setPen(_pen(border,.6));p.setBrush(QColor(control));p.drawEllipse(point(x,y),1.5,1.5)
        def mesh(x,y,w,h):
            rect(x,y,w,h,1,control)
            if simple:return
            p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor("#3c4856" if self.dark else "#b4c0cf"))
            for i in range(round(x)+2,round(x+w)-1,4):
                for j in range(round(y)+2,round(y+h)-1,4):
                    p.drawEllipse(point(i,j),.65,.65)
        def fins(x,y,w,h):
            rect(x,y,w,h,1,control)
            if not simple:
                for i in range(round(x)+2,round(x+w)-1,3):line(i,y+1,i,y+h-1,"#394654" if self.dark else "#b4c0cf",.5)
        def slots(x,y,n,step,w,h):
            for i in range(n):rect(x,y+i*step,w,h,.6,bg)
        rect(12,12,391,325,3,control,"#677584",1.5)
        rect(19,19,377,305,2,bg)
        mesh(19,19,7,305)
        rect(26,19,370,5,1,control)
        rect(391,24,5,300,1,control)
        rect(26,319,365,5,1,control)
        for x,w in ((29,38),(350,36)):rect(x,324,w,10,1.5,control)
        for x,y in ((22,22),(392,22),(22,320),(392,320)):bolt(x,y)
        text(208,6,"ВЕРХ",6.6,True)
        text(208,347,"НИЗ",6.6,True)
        text(17,175,"ПЕРЕД",6,False,90)
        text(399,175,"ЗАД",6,False,-90)
        for x in (30,150,270):mesh(x,26,116,15)
        mesh(376,45,13,116);mesh(28,199,13,116)
        # Rear I/O and mATX board are left of the front-mounted PSU.
        rect(130,65,244,244,2,panel,"#586573",.9)
        for x,y in ((135,70),(369,70),(135,187),(369,187),(135,304),(369,304)):bolt(x,y)
        text(170,303,"mATX · 244 × 244",6.5)
        rect(351,75,19,110,1.5,control)
        slots(355,79,6,16,11,10)
        fins(268,74,78,14);fins(331,94,15,67)
        rect(268,99,56,56,3,control,"#64717e")
        rect(277,108,38,38,2,panel)
        text(296,128,"CPU",7,True)
        for x,y in ((271,102),(321,102),(271,152),(321,152)):bolt(x,y)
        for i,x in enumerate((220,231,242,253)):
            rect(x,89,8,132,1,bg)
            rect(x+1.5,94,5,121,1,"#273340" if i%2 else "#566374",None)
        text(240,229,"RAM",6.5)
        fins(139,75,63,27);rect(139,115,8,53,1,bg)
        rect(279,177,66,12,1,control);text(312,183,"M.2",6)
        for y,w in ((198,133),(264,82),(280,82)):rect(224,y,w,5,1,bg)
        fins(151,254,50,42)
        if not simple:
            for i in range(6):
                x=152+i*6
                line(x,176,x,153,"#303b49",.45)
                line(x,153,x+15+i*3,138,"#303b49",.45)
                line(x+15+i*3,138,x+42+i,138,"#303b49",.45)
        rect(41,45,80,137,3,control,"#657382")
        mesh(47,51,68,125)
        rect(55,92,52,28,2,panel);text(81,106,"БЖ",7,True)
        if not simple:
            line(81,45,81,37,"#637181",1.5);line(81,37,387,37,"#637181",1.5)
            line(94,182,94,193,"#637181",1.5);line(94,193,129,199,"#637181",1.5)
        rect(74,204,300,50,3,control,"#64717e",1)
        fins(79,208,290,42)
        rect(83,216,282,24,2,control);text(224,228,"G P U",7,True)
        rect(374,201,15,56,1,control);slots(379,205,5,10,6,4)
        rect(20,265,6,35,1,control)
        for y in (271,278,285):rect(21,y,4,2,.4,muted,None)
        bolt(23,293);slots(378,260,5,11,10,6)
        if frame:
            p.setPen(QPen(QColor(ACCENT),.7,Qt.PenStyle.DashLine));p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(R(124,59,255,256));p.drawRect(R(38,42,86,143))
            p.drawLine(point(25,43),point(390,43));p.drawLine(point(25,316),point(390,316))
            text(205,37,"3 × 120 / 2 × 140",6.2)
            text(382,101,"120",6,False,90);text(34,258,"120",6,False,-90)
            text(80,191,"КРІПЛЕННЯ",6)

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

    @property
    def diameter(self):
        return self.owner.fan_sizes[self.channel-1]

    def boundingRect(self):
        # Includes the selection stroke, number label and route badge.
        half=52*self.diameter/86
        return QRectF(-half,-half,2*half,2*half)

    def itemChange(self,change,value):
        if change==QGraphicsItem.GraphicsItemChange.ItemPositionChange and self.scene():
            x,y=clamp_position(value.x(),value.y(),getattr(self.owner,"snap_enabled",False) and not self.owner.loading)
            return QPointF(x,y)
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
        selected=self.isSelected() and not self.owner.group_editor_active
        p.save()
        p.scale(self.diameter/86,self.diameter/86)
        p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor(0,0,0,85))
        p.drawRoundedRect(QRectF(-43,-41,86,86),10,10)
        p.setPen(_pen(ACCENT if selected else self.group_color or "#506276",1.7 if selected else 1))
        p.setBrush(QColor("#181e26" if self.owner.backdrop.dark else "#ffffff"));p.drawRoundedRect(QRectF(-43,-43,86,86),9,9)
        if selected:
            p.setPen(_pen(ACCENT,1.4));p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(-46,-46,92,92),11,11)
        counts = self.owner.controller.led_counts
        count = counts[self.channel-1] if counts and len(counts)==8 else 24
        colors=self.preview
        if (self.owner._identify_channel == self.channel and self.owner._identify_on
                and self.owner._identify_mode=="calibration"):
            # Only the physical start LED in the ring preview. Angle locates DIN.
            n=max(1,min(32,int(count)))
            colors=[(0,0,0)]*n
            colors[round(self.angle*n/360)%n]=(255,255,255)
        paint_ring(p, QRectF(-42,-42,84,84), colors, count=count,
                   angle=self.angle, leds=bool(self.owner.installed_mask & (1 << (self.channel-1))))
        # ACK-triggered identification illustration is separate from the
        # effect draft. It must never alter the stored or requested colors.
        if self.owner._identify_channel == self.channel and self.owner._identify_on and self.owner._identify_mode=="blink":
            p.setPen(_pen("#ffffff",3.5));p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(-35,-35,70,70))
            p.setPen(_pen("#ffffff",1.7))
            p.drawRoundedRect(QRectF(-46,-46,92,92),10,10)
        # A real RPM / PWM status marker, never generated demo telemetry.
        shell=getattr(self.owner.controller,"dashboard",None)
        status=shell._fan_statuses.get(self.channel) if shell else None
        fresh=bool(shell and shell.is_connected and not shell._demo and status
                   and shell.is_channel_available(self.channel)
                   and not shell._fan_telemetry_stale(self.channel))
        state="#ff8189" if fresh and status.fault else "#72d6ad" if fresh and status.pwm else "#9baabc"
        if self.owner.fan_installed_mask & (1 << (self.channel-1)):
            p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor(state));p.drawEllipse(QPointF(-34,-34),3.1,3.1)
        p.setPen(_pen("#303b49",.6));p.setBrush(QColor("#1e2631"))
        p.drawRoundedRect(QRectF(-12,35,24,16),3,3)
        p.setPen(QColor("#edf2f7"));p.setFont(QFont("Segoe UI",8,QFont.Weight.Bold))
        p.drawText(QRectF(-12,35,24,16),Qt.AlignmentFlag.AlignCenter,f"{self.channel:02d}")
        if self.order_index:
            p.setPen(_pen("#101318",1));p.setBrush(QColor(self.group_color or ACCENT))
            p.drawEllipse(QPointF(39,-39),10,10)
            p.setPen(QColor("#101820"));p.setFont(QFont("Segoe UI",8,QFont.Weight.Bold))
            p.drawText(QRectF(29,-49,20,20),Qt.AlignmentFlag.AlignCenter,str(self.order_index))
        p.restore()

class CaseView(QGraphicsView):
    def __init__(self,scene):
        super().__init__(scene)
        self.setObjectName("caseCanvas")
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setBackgroundBrush(QBrush(QColor("#101925")))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        policy=QSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def sizeHint(self):
        return QSize(610,round(610*CASE_H/CASE_W))

    def heightForWidth(self,width):
        return round(min(width,610)*CASE_H/CASE_W)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.fitInView(self.sceneRect(),Qt.AspectRatioMode.KeepAspectRatio)

    def showEvent(self,event):
        super().showEvent(event)
        self.fitInView(self.sceneRect(),Qt.AspectRatioMode.KeepAspectRatio)

class CaseOrderList(QListWidget):
    """Use native internal drag/drop, then restore the hidden membership slots."""
    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    def dropEvent(self, event):
        previous = self.owner._channels()
        super().dropEvent(event)
        self.owner._finish_order_drop(previous)


class CaseOrderDelegate(QStyledItemDelegate):
    """A v28 chain row with drag grip, number, swatch and three row actions."""
    def __init__(self, owner):
        super().__init__(owner.order)
        self.owner = owner

    def sizeHint(self, option, index):
        return QSize(230, 46)

    @staticmethod
    def action_rects(rect):
        # Identical hit testing and artwork, including after a resize.
        return [QRect(rect.right()-84+i*27, rect.center().y()-12, 24, 24)
                for i in range(3)]

    def paint(self, p, option, index):
        channel = index.data(Qt.ItemDataRole.UserRole)
        visible = self.owner._visible_channels()
        if channel not in visible:
            return
        row = visible.index(channel)
        rect = option.rect.adjusted(1, 2, -1, -2)
        palette = option.palette
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        foreground = palette.color(QPalette.ColorRole.Text)
        muted = palette.color(QPalette.ColorRole.PlaceholderText)
        border = palette.color(QPalette.ColorRole.Highlight if selected else QPalette.ColorRole.Mid)
        group_color = QColor(GROUP_COLORS[self.owner.slot-1])
        p.save()
        p.setClipRect(option.rect)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(border, 1))
        p.setBrush(palette.color(QPalette.ColorRole.Midlight if selected else QPalette.ColorRole.Button))
        p.drawRoundedRect(QRectF(rect), 6, 6)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(muted)
        for x in (rect.left()+7, rect.left()+11):
            for dy in (-6, 0, 6):
                p.drawEllipse(QPointF(x, rect.center().y()+dy), 1.2, 1.2)
        number = QRect(rect.left()+18, rect.center().y()-11, 22, 22)
        p.setBrush(group_color)
        p.drawRoundedRect(QRectF(number), 5, 5)
        p.setPen(QColor("#101820"))
        font = p.font()
        font.setBold(True)
        p.setFont(font)
        p.drawText(number, Qt.AlignmentFlag.AlignCenter, str(row+1))
        fan = self.owner.fans.get(channel)
        sample = QColor(*fan.preview[0]) if fan and fan.preview else palette.color(QPalette.ColorRole.Mid)
        p.setPen(QPen(palette.color(QPalette.ColorRole.Mid), 1))
        p.setBrush(sample)
        p.drawRoundedRect(QRectF(rect.left()+47, rect.center().y()-7, 13, 13), 3, 3)
        actions = self.action_rects(option.rect)
        label_x = rect.left()+68
        width = max(1, actions[0].left()-label_x-6)
        title = self.owner.channel_names.title("ARGB", channel) if self.owner.channel_names else f"ARGB {channel:02d}"
        p.setPen(foreground)
        title_rect = QRect(label_x, rect.top()+2, width, 19)
        p.drawText(title_rect, Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, width))
        font.setBold(False)
        p.setFont(font)
        counts = self.owner.controller.led_counts
        count = f"{counts[channel-1]} LED" if counts and len(counts)==8 else "— LED"
        p.setPen(muted)
        p.drawText(QRect(label_x, rect.top()+20, width, 18),
                   Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter, count)
        for target, glyph, enabled in zip(actions, ("↑", "↓", "×"),
                                           (row>0, row<len(visible)-1, True)):
            p.setPen(QPen(palette.color(QPalette.ColorRole.Mid), 1))
            p.setBrush(palette.color(QPalette.ColorRole.Base))
            p.drawRoundedRect(QRectF(target), 4, 4)
            p.setPen(QColor("#cd6571") if glyph=="×" else foreground if enabled else muted)
            p.drawText(target, Qt.AlignmentFlag.AlignCenter, glyph)
        p.restore()

    def editorEvent(self, event, model, option, index):
        if event.type()==QEvent.Type.MouseButtonRelease and event.button()==Qt.MouseButton.LeftButton:
            for rect, delta in zip(self.action_rects(option.rect), (-1, 1, 0)):
                if rect.contains(event.position().toPoint()):
                    channel = index.data(Qt.ItemDataRole.UserRole)
                    slot = self.owner.slot
                    # Do not reset the item model from inside its paint/editor callback.
                    QTimer.singleShot(0, lambda c=channel,d=delta,s=slot: self.owner._order_action(c,d,s))
                    return True
        return super().editorEvent(event, model, option, index)


class CaseLayoutPanel(QWidget):
    channel_selected = Signal(int)
    editor_changed = Signal(bool)

    def __init__(self,controller):
        super().__init__()
        self.controller=controller
        self.supported=False
        self.max_layout=7
        self.max_pattern=4
        self.identify_supported=False
        self.calibration_supported=False
        self._identify_mode=None
        self._identify_stopping=False
        self._identify_channel=None
        self._identify_started=None
        self._identify_requested=0.0
        self._identify_on=False
        self.identify_timer=QTimer(self)
        self.identify_timer.setInterval(40)
        self.identify_timer.timeout.connect(self._tick_identify)
        self.mask=255
        self.pending=None
        self.active_masks={}
        self.loading=True
        self.slot=1
        self.selected=1
        self.group_editor_active=False
        self.individual_editor=None
        self.links=[]
        self.snap_enabled=str(controller.settings.value("caseSnapV28",True)).lower() in ("true","1")
        self.show_route=True
        try:
            names=json.loads(str(controller.settings.value("caseGroupNamesV28","[]")))
            if not isinstance(names,list) or len(names)!=8 or any(not isinstance(n,str) or len(n)>48 for n in names):
                raise ValueError("group names")
            self.group_names=names
        except (ValueError,TypeError):
            self.group_names=[f"Група {i:02d}" for i in range(1,9)]
        try: self.data=loads(str(controller.settings.value(KEY,"")))
        except (ValueError,TypeError): self.data=loads("")
        self.fan_sizes=load_fan_sizes(controller.settings)
        # Migrate only the untouched legacy default positions, preserving angles
        # and all manually arranged layouts. The scene is purely local until Apply.
        if [p[:2] for p in self.data["positions"]]==[list(p[:2]) for p in LEGACY_DEFAULT_POSITIONS]:
            for p,new in zip(self.data["positions"],DEFAULT_POSITIONS):p[:2]=new[:2]
            controller.settings.setValue(KEY,dumps(self.data))
        self.physical_geometry=CaseGeometry.load(str(controller.settings.value(PHYSICAL_KEY,"")),
                                                 self.data["positions"],self.fan_sizes)
        # Save the migrated physical layout once, independently of later FXGROUP readbacks.
        controller.settings.setValue(PHYSICAL_KEY,self.physical_geometry.dumps())
        self.installed_mask=255
        self.fan_installed_mask=255
        self.channel_names=None
        self._display_order=[]
        outer=QVBoxLayout(self)
        outer.setContentsMargins(0,0,0,0)
        outer.setSpacing(9)

        self.group=QComboBox()
        self.group.setAccessibleName("ARGB група")
        for i in range(1,9):self.group.addItem(self.group_names[i-1],i)
        self.group.currentIndexChanged.connect(self._switch)
        self.group_summary=_label("0 каналів")

        self.workspace=QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self.workspace.setSpacing(12)
        self._stacked = True
        self._workspace_width_limit=None
        canvas,canvas_box=_card()
        heading=QHBoxLayout()
        heading.addWidget(_label("Корпус · 2.5D","labelTitle"),1)
        canvas_box.addLayout(heading)
        view_row=QHBoxLayout()
        self.projection_choice=QComboBox()
        self.projection_choice.setAccessibleName("Проєкція корпусу")
        for mode in VIEWS:self.projection_choice.addItem(VIEW_LABELS[mode],mode)
        self.projection_choice.addItem("ARGB XY","xy")
        view_row.addWidget(self.projection_choice,1)
        self.case_dimensions=QPushButton("Розміри…")
        self.case_dimensions.clicked.connect(lambda:edit_case_dimensions(self))
        view_row.addWidget(self.case_dimensions)
        self.copy_physical_xy=QPushButton("XY з макета")
        self.copy_physical_xy.clicked.connect(self._copy_physical_to_xy)
        view_row.addWidget(self.copy_physical_xy)
        canvas_box.addLayout(view_row)
        self.geometry_note=_label("")
        canvas_box.addWidget(self.geometry_note)
        self.meta_status=_label("Макет: локальний кеш")
        self.meta_status.setWordWrap(True)
        canvas_box.addWidget(self.meta_status)
        meta_row=QHBoxLayout()
        self.meta_read=QPushButton("Зчитати ESP")
        self.meta_save=QPushButton("Зберегти в ESP")
        self.meta_previous=QPushButton("Попередній")
        for button in (self.meta_read,self.meta_save,self.meta_previous):
            button.setEnabled(False);meta_row.addWidget(button)
        self.meta_read.setToolTip("Завантажити переносну конфігурацію з пам'яті ESP32")
        self.meta_save.setToolTip("Зберегти макет, назви, групи, маски, шаблони і RPM-еталони в NVS")
        self.meta_previous.setToolTip("Відновити попередню локальну копію перед зчитуванням ESP")
        canvas_box.addLayout(meta_row)
        # v34: the case itself is the selector. Keep local view-state
        # controls for existing settings/handlers, not as a visible toolbar.
        self.appearance=QComboBox(self);self.appearance.addItems(("Vinga Elegant","Каркас","Схема"))
        self.snap=QCheckBox("Прив’язка до сітки",self);self.snap.setChecked(self.snap_enabled)
        self.route=QCheckBox("Порядок LED",self);self.route.setChecked(True)
        for control in (self.appearance,self.snap,self.route):control.hide()
        self._draft_preview_widget=None
        self.scene=QGraphicsScene(-FAN_VIEW_MARGIN,-FAN_VIEW_MARGIN,
                                  CASE_W+2*FAN_VIEW_MARGIN,CASE_H+2*FAN_VIEW_MARGIN,self)
        self.backdrop=CaseBackdrop();self.backdrop.grid=self.snap_enabled;self.scene.addItem(self.backdrop)
        self.appearance.currentIndexChanged.connect(self._appearance_changed)
        self.snap.toggled.connect(self._snap_changed)
        self.route.toggled.connect(self._route_changed)
        self.view=CaseView(self.scene)
        self.view.setMinimumHeight(300)
        self.view.setMaximumHeight(round(610*CASE_H/CASE_W))
        self.view.setMinimumWidth(260)
        self.view.setMaximumWidth(610)
        self.physical_canvas=CaseProjectionCanvas(self)
        self.view_stack=QStackedWidget()
        self.view_stack.setMinimumSize(260,300)
        self.view_stack.setMaximumSize(610,542)
        self.view_stack.addWidget(self.physical_canvas)
        self.view_stack.addWidget(self.view)
        canvas_box.addWidget(self.view_stack,alignment=Qt.AlignmentFlag.AlignHCenter)
        self.fans={}
        for ch,pos in enumerate(self.data["positions"],1):
            item=FanItem(self,ch)
            self.fans[ch]=item;self.scene.addItem(item)
            item.angle=pos[2];item.setPos(pos[0],pos[1])
        self.scene.selectionChanged.connect(self._selected_item)
        legend=QHBoxLayout()
        status_legend = QHBoxLayout()
        status_legend.setSpacing(7)
        self.route_legend=[]
        for dot, caption, color in (("●","FAN працює","#72d6ad"),("●","Зупинено / немає даних","#9baabc"),("→","Порядок LED",ACCENT)):
            marker = _label(dot)
            marker.setStyleSheet(f"color:{color};")
            status_legend.addWidget(marker)
            caption_label=_label(caption)
            status_legend.addWidget(caption_label)
            if dot=='→':self.route_legend=[marker,caption_label]
        status_legend.addStretch(1)
        canvas_box.addLayout(status_legend)
        self.identify_button=QPushButton("Блимнути ARGB 01")
        self.identify_button.setToolTip("Три спалахи вибраного каналу; ефект і NVS не змінюються.")
        self.identify_button.clicked.connect(self._identify)
        self.identify_button.setEnabled(False)
        legend.addWidget(self.identify_button)
        self.calibration_button=QPushButton("Калібрування")
        self.calibration_button.setToolTip("Перший фізичний LED білий, решта вимкнені · до 60 с · без запису в NVS")
        self.calibration_button.clicked.connect(self._calibrate_first)
        self.calibration_button.setEnabled(False)
        legend.addWidget(self.calibration_button)
        canvas_box.addLayout(legend)
        self.identify_status=_label('')
        self.identify_status.hide()
        canvas_box.addWidget(self.identify_status)
        left=QWidget()
        self.map_column=left
        left_layout=QVBoxLayout(left);left_layout.setContentsMargins(0,0,0,0);left_layout.setSpacing(10)
        left_layout.addWidget(canvas)
        order_card,order_box=_card()
        self.order_card=order_card
        order_box.addWidget(_label("Порядок LED у групі","labelTitle"))
        order_box.addWidget(self.group_summary)
        self.order=CaseOrderList(self)
        self.order.setObjectName("caseChain")
        self.order.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.order.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.order.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.order.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.order.setAccessibleName("Порядок LED у групі")
        self.order.setAccessibleDescription("Alt+стрілка вгору/вниз — перемістити, Delete — виключити")
        self.order_delegate=CaseOrderDelegate(self)
        self.order.setItemDelegate(self.order_delegate)
        self.order.itemClicked.connect(lambda item:self.select_fan(item.data(Qt.ItemDataRole.UserRole)))
        self.order.setToolTip("Перетягни рядок або натисни ↑ ↓ ×. Alt+↑/↓ та Delete — клавіатура.")
        order_box.addWidget(self.order)
        self.empty_order=_label("У групі немає доступних каналів")
        order_box.addWidget(self.empty_order)
        self._order_shortcuts=[]
        for key, action in (("Alt+Up",lambda:self._move_order(-1)),
                            ("Alt+Down",lambda:self._move_order(1)),("Delete",self._remove_order)):
            shortcut=QShortcut(QKeySequence(key),self.order)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(action)
            self._order_shortcuts.append(shortcut)
        add_row=QHBoxLayout();self.add_channel=QComboBox()
        add_row.addWidget(self.add_channel,1)
        self.add_button=QPushButton("+ Додати");self.add_button.clicked.connect(self._add_order);add_row.addWidget(self.add_button)
        order_box.addLayout(add_row)
        order_box.addWidget(_label("Перетягни рядок або скористайся ↑ ↓. Схема оновлюється одразу."))
        left_layout.addWidget(order_card);left_layout.addStretch(1)
        self.workspace.addWidget(left)

        inspector=QWidget()
        self.inspector=inspector
        inspector.setMinimumWidth(270)
        inspector.setMaximumWidth(16777215)
        side=QVBoxLayout(inspector);side.setContentsMargins(0,0,0,0);side.setSpacing(8)
        fan_card,fan_box=_card()
        self.inspector_title=_label("FAN / ARGB 01","labelTitle")
        fan_box.addWidget(self.inspector_title)
        self.selection=QComboBox()
        self.selection.setAccessibleName("Вентилятор на макеті")
        for i in range(1,9):self.selection.addItem(f"FAN {i:02d} / ARGB {i:02d}",i)
        self.selection.currentIndexChanged.connect(lambda: self.select_fan(self.selection.currentData()))
        self.selection.setParent(fan_card)
        fan_box.addWidget(self.selection)
        self.selection.hide()
        selected_info=QHBoxLayout()
        self.selected_info=selected_info
        self.selected_ring=LedRing(height=78)
        self.selected_ring.setFixedWidth(78)
        selected_info.addWidget(self.selected_ring)
        self.fan_summary=_label("Позиція / група")
        selected_info.addWidget(self.fan_summary,1)
        fan_box.addLayout(selected_info)
        angle_label=_label("Поворот LED","sectionLabel")
        self.angle=QSpinBox();self.angle.setRange(0,359);self.angle.setSuffix("°");self.angle.setWrapping(True)
        self.angle.setAccessibleName("Кут повороту LED")
        self.angle.valueChanged.connect(self._rotate)
        self.angle_slider=QSlider(Qt.Orientation.Horizontal)
        self.angle_slider.setRange(0,359)
        self.angle_slider.setAccessibleName("Поворот на макеті, градуси")
        self.angle_slider.valueChanged.connect(self.angle.setValue)
        self.angle.valueChanged.connect(self.angle_slider.setValue)
        angle_row=QHBoxLayout()
        angle_row.addWidget(angle_label)
        angle_row.addWidget(self.angle_slider,1)
        angle_row.addWidget(self.angle)
        fan_box.addLayout(angle_row)
        size_row=QHBoxLayout();size_row.addWidget(_label("Розмір вентилятора"))
        self.fan_size=QComboBox();self.fan_size.setAccessibleName("Фізичний розмір вентилятора")
        for size in FAN_SIZES_MM:self.fan_size.addItem(f"{size} мм",size)
        self.fan_size.setCurrentIndex(self.fan_size.findData(self.fan_sizes[self.selected-1]))
        self.fan_size.currentIndexChanged.connect(self._fan_size_changed)
        size_row.addWidget(self.fan_size,1);fan_box.addLayout(size_row)
        self.geometry_controls=CasePlacementControls(self)
        fan_box.addWidget(self.geometry_controls)
        # A single angle control matches the approved layout. Shift+wheel
        # and the numeric spinbox remain available for exact adjustment.
        self.rotate_buttons=[]
        group_member_row=QHBoxLayout()
        self.reverse=QCheckBox("Реверс LED");self.reverse.toggled.connect(self._reverse);group_member_row.addWidget(self.reverse)
        group_member_row.addStretch(1)
        self.membership=QPushButton("Додати до групи");self.membership.clicked.connect(self._toggle_member);group_member_row.addWidget(self.membership)
        fan_box.addLayout(group_member_row)
        side.addWidget(fan_card)

        effects_card,effect_box=_card()
        self.group_editor=effects_card
        effect_box.addWidget(_label("Груповий світловий ефект","labelTitle"))
        # Keep the original slot combo as the canonical state (profiles/readback).
        self.group.setParent(effects_card)
        self.group.hide()
        self.group_chip_panel=QWidget()
        self.group_chips=QGridLayout(self.group_chip_panel)
        self.group_chips.setContentsMargins(0,0,0,0)
        self.group_chips.setSpacing(6)
        self.group_chips.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.group_buttons={}
        for slot in range(1,9):
            button=QPushButton(self.group_names[slot-1],self.group_chip_panel)
            button.setCheckable(True)
            button.setSizePolicy(QSizePolicy.Policy.Maximum,QSizePolicy.Policy.Fixed)
            button.setMaximumWidth(215)
            button.setStyleSheet(f"QPushButton {{border-left:3px solid {GROUP_COLORS[slot-1]};}} "
                                 f"QPushButton:checked {{border:1px solid {GROUP_COLORS[slot-1]};border-left:3px solid {GROUP_COLORS[slot-1]};}}")
            button.clicked.connect(lambda _=False,s=slot:self.edit_group(s))
            self.group_buttons[slot]=button
        self.new_group_button=QPushButton("+ Група",self.group_chip_panel)
        self.new_group_button.setSizePolicy(QSizePolicy.Policy.Maximum,QSizePolicy.Policy.Fixed)
        self.new_group_button.clicked.connect(self._new_group)
        self.return_to_channel=QPushButton("Повернутись до каналу")
        self.return_to_channel.clicked.connect(lambda:self.select_fan(self.selected))
        self.group_bar=QGridLayout()
        self.group_bar.setSpacing(8)
        self.target_title=_label("ARGB 01","labelTitle")
        self.target_title.setMinimumWidth(0)
        self.target_title.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Preferred)
        self.group_bar.addWidget(self.target_title,0,0)
        self.group_bar.addWidget(self.group_chip_panel,1,0,1,2)
        self.group_bar.addWidget(self.return_to_channel,0,1)
        self.group_bar.setColumnStretch(0,1)
        outer.addLayout(self.group_bar)
        form=QFormLayout();form.setSpacing(5)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.group_name=QLineEdit();self.group_name.setMaxLength(48);self.group_name.editingFinished.connect(self._rename_group)
        form.addRow("Назва",self.group_name)
        # A single full-width catalog. Headers are not selectable; the
        # preset identity is itemData, independent of header/row ordering.
        self.effect_preset=QComboBox()
        self.effect_preset.setAccessibleName("Ефект групи")
        self.effect_preset.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.effect_preset.setMinimumContentsLength(12)
        self._manual_effect=False
        for spatial,title in ((False,"Групові ефекти"),(True,"Просторові ефекти")):
            self.effect_preset.addItem(title)
            header=self.effect_preset.model().item(self.effect_preset.count()-1)
            header.setEnabled(False)
            font=header.font();font.setBold(True);header.setFont(font)
            for i,(name,layout,_) in enumerate(GROUP_PRESETS,1):
                if (layout>=FIRST_SPATIAL)==spatial:
                    self.effect_preset.addItem(name.split(" · ",1)[-1].capitalize(),i)
        self.effect_preset.insertSeparator(self.effect_preset.count())
        self.effect_preset.addItem("Власний ефект…",0)
        self.effect_preset.activated.connect(self._activate_effect_choice)
        form.addRow(_label("Ефект","labelTitle"))
        form.addRow(self.effect_preset)
        self.manual_effect_panel=QWidget()
        manual=QVBoxLayout(self.manual_effect_panel);manual.setContentsMargins(0,2,0,2);manual.setSpacing(4)
        self.layout=QComboBox();self.layout.addItems(LAYOUTS)
        self.layout.setAccessibleName("Розподіл LED")
        self.layout.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.layout.setMinimumContentsLength(12)
        manual.addWidget(_label("Розподіл LED"));manual.addWidget(self.layout)
        self.effect=QComboBox();self.effect.addItems(MODES)
        self.effect.setAccessibleName("Алгоритм")
        manual.addWidget(_label("Алгоритм"));manual.addWidget(self.effect)
        self.manual_effect_panel.hide()
        form.addRow(self.manual_effect_panel)
        self.geometry_hint=_label("")
        self.geometry_hint.setWordWrap(True)
        form.addRow(self.geometry_hint)
        self.gap=QSpinBox();self.gap.setRange(0,64);form.addRow("Проміжок",self.gap)
        self.gap_label=form.labelForField(self.gap)
        speed_row=QHBoxLayout()
        self.speed=QSlider(Qt.Orientation.Horizontal);self.speed.setRange(1,10)
        self.speed.setAccessibleName("Швидкість групового ефекту")
        self.speed_value=_label("1 / 10")
        self.speed.valueChanged.connect(lambda value:self.speed_value.setText(f"{value} / 10"))
        speed_row.addWidget(self.speed,1);speed_row.addWidget(self.speed_value)
        form.addRow("Швидкість",speed_row)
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
        self.workspace.addWidget(inspector)
        outer.addLayout(self.workspace)
        footer_box=effect_box
        actions=QHBoxLayout();actions.setSpacing(6)
        self.apply=QPushButton("Застосувати зараз");self.apply.setProperty("role","primary");self.apply.clicked.connect(lambda:self._apply(False))
        self.save=QPushButton("Зберегти в ESP32");self.save.clicked.connect(lambda:self._apply(True))
        self.read=QPushButton("Зчитати");self.read.clicked.connect(self._read)
        self.stop=QPushButton("Зупинити");self.stop.clicked.connect(self._stop)
        for btn in (self.apply,self.save):actions.addWidget(btn,1)
        footer_box.addLayout(actions)
        self.action_hint=_label("")
        self.action_hint.setWordWrap(True)
        footer_box.addWidget(self.action_hint)
        secondary=QHBoxLayout()
        self.stop.setProperty("role","danger")
        for btn in (self.read,self.stop):secondary.addWidget(btn,1)
        footer_box.addLayout(secondary)
        self.status=_label("Локальна чернетка · ESP32 ще не підтвердив групу")
        footer_box.addWidget(self.status)
        side.addStretch(1)
        for field in (self.layout,self.effect): field.currentIndexChanged.connect(self._changed)
        for field in (self.gap,self.speed,self.bright,self.fade): field.valueChanged.connect(self._changed)
        for field in (self.direction,self.boot): field.toggled.connect(self._changed)
        self.loading=False
        self.projection_choice.currentIndexChanged.connect(self._projection_changed)
        view=str(controller.settings.value("caseProjectionV1","iso"))
        self.projection_choice.setCurrentIndex(max(0,self.projection_choice.findData(view)))
        self._projection_changed()
        self._load()
        self.select_fan(1,activate=False)
        self.set_group_editor(False)
        self.set_supported(False)
        self.timer=QTimer(self);self.timer.setInterval(60);self.timer.timeout.connect(self._preview);self.timer.start()
        self.deadline=QTimer(self);self.deadline.setSingleShot(True);self.deadline.timeout.connect(self._timeout)

    def _projection_changed(self):
        mode=self.projection_choice.currentData()
        physical=mode!="xy"
        if physical:self.physical_canvas.set_mode(mode)
        self.view_stack.setCurrentWidget(self.physical_canvas if physical else self.view)
        self.case_dimensions.setVisible(physical)
        self.copy_physical_xy.setVisible(not physical)
        self.selection.setVisible(physical)
        self.geometry_controls.setVisible(physical)
        self.geometry_note.setText(("Обери FAN / ARGB · ізометрія для огляду; перетягування в ортогональних видах." if mode=="iso" else
                                   "Перетягуй FAN або ARGB-планку. Настінні FAN обмежені своєю площиною. IN — вдув, OUT — видув." if physical else
                                   "Окрема XY-геометрія просторових ARGB-ефектів. XY з макета змінює лише локальну чернетку."))
        self.controller.settings.setValue("caseProjectionV1",mode)
        self.geometry_controls.refresh(force=True)
        self.physical_canvas.update()

    def restore_portable_layout(self,values):
        """Rehydrate only editor state. Applied FXGROUP slots are untouched."""
        sizes=json.loads(values["caseFanSizesV1"])
        data=loads(values[KEY])
        geometry=CaseGeometry.loads(values[PHYSICAL_KEY],sizes)
        names=json.loads(values["caseGroupNamesV28"])
        self.loading=True
        try:
            for fan in self.fans.values():fan.prepareGeometryChange()
            self.fan_sizes=sizes;self.data=data
            self.physical_geometry=geometry;self.group_names=names
            for ch,item in self.fans.items():
                x,y,angle=data["positions"][ch-1]
                item.angle=angle;item.setPos(x,y);item.update()
            for i,name in enumerate(names):self.group.setItemText(i,name)
        finally:self.loading=False
        self._load()
        self.select_fan(self.selected,activate=False)
        self._physical_changed(save=False)

    def _physical_changed(self,save=True):
        if save:self.controller.settings.setValue(PHYSICAL_KEY,self.physical_geometry.dumps())
        if hasattr(self,"geometry_controls"):self.geometry_controls.refresh(force=True)
        self.physical_canvas.update()

    def _copy_physical_to_xy(self):
        if self.pending is not None:return
        if QMessageBox.question(self,"Геометрія ARGB XY",
                "Замінити локальні XY-позиції всіх 8 каналів проєкцією фізичного макета збоку? Для окремої ARGB-планки використовується її центр. "
                "Дані ESP32 не зміняться до застосування групи.",
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return
        self.loading=True
        try:
            for ch in range(1,9):
                xy=self.physical_geometry.legacy_xy(ch)
                self.data["positions"][ch-1][:2]=xy
                self.fans[ch].setPos(*xy)
        finally:self.loading=False
        self.save_local();self._draw_links();self._update_inspector()
        self.status.setText("XY-чернетка оновлена з фізичного макета · ESP32 не змінено")

    def mount_individual_editor(self, editor):
        """Reparent the existing zone controls; retain all protocol handlers."""
        self.individual_editor=editor
        self.inspector.layout().insertWidget(1,editor)
        self.set_group_editor(False)

    def mount_individual_preview(self,rotor,caption):
        """One preview in the geometry card; the effect editor has no copy."""
        self._draft_preview_widget=QWidget()
        self._draft_preview_widget.setFixedWidth(100)
        layout=QVBoxLayout(self._draft_preview_widget)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(2)
        layout.addWidget(rotor,alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(caption)
        self.selected_info.insertWidget(0,self._draft_preview_widget)
        self._update_inspector()

    def edit_group(self,slot):
        if self.pending is not None or not 1<=slot<=8:return
        self.group.setCurrentIndex(slot-1)
        self.set_group_editor(True)

    def set_group_editor(self,active):
        self.group_editor_active=bool(active)
        self.group_editor.setVisible(self.group_editor_active)
        self.order_card.setVisible(self.group_editor_active)
        self.return_to_channel.setVisible(self.group_editor_active)
        self.route.hide()
        for widget in self.route_legend:
            widget.setVisible(self.group_editor_active)
        self.reverse.setVisible(self.group_editor_active)
        self.membership.setVisible(self.group_editor_active)
        if self.individual_editor is not None:
            self.individual_editor.setVisible(not self.group_editor_active)
        self._draw_links()
        self._update_inspector()
        self._arrange_workspace()
        self.editor_changed.emit(self.group_editor_active)

    def _arrange_workspace(self,available_width=None):
        if available_width is not None:self._workspace_width_limit=available_width
        if not hasattr(self,"inspector"):return
        required=max(1040,self.map_column.minimumSizeHint().width()
                     +self.inspector.minimumSizeHint().width()+self.workspace.spacing())
        # Use the outer viewport constraint as well as the widget width:
        # a previously horizontal layout must not force itself too wide.
        width=self.width()
        if self._workspace_width_limit is not None:
            width=min(width,self._workspace_width_limit)
        stacked=width<required
        if stacked!=self._stacked:
            self._stacked=stacked
            self.workspace.setDirection(QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight)
            self.workspace.setStretch(0,0 if stacked else 7)
            self.workspace.setStretch(1,0 if stacked else 4)
            self.inspector.setMaximumWidth(16777215 if stacked else 560)
        self._refresh_group_buttons()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self._arrange_workspace()

    def set_theme(self, dark):
        self.backdrop.dark = bool(dark)
        self.view.setBackgroundBrush(QBrush(QColor("#101318" if dark else "#eef2f7")))
        self.backdrop.update()
        self.physical_canvas.update()
        for fan in self.fans.values():fan.update()
        self.order.viewport().update()

    def _current(self): return self.data["groups"][self.slot-1]
    def _visible_channels(self):
        return [ch for ch in self._channels() if (self.installed_mask & self.mask) & (1 << (ch-1))]

    def _effective_group(self):
        # Hidden channels are omitted only from the requested scene; the local
        # draft keeps membership/order and positions until explicitly edited.
        g=dict(self._current())
        g["channels"]=self._visible_channels()
        g["reverse"] &= sum(1<<(c-1) for c in g["channels"])
        return g

    def set_channel_names(self, names):
        self.channel_names = names
        for ch, fan in self.fans.items():
            name = names.title("FAN", ch)
            argb = names.title("ARGB", ch)
            self.selection.setItemText(ch-1, name if self.fan_installed_mask & (1 << (ch-1)) else argb)
            # Escape arbitrary local names in Qt rich-text tooltips.
            from html import escape
            fan.setToolTip("<span>" + escape(name + " / " + argb) + "</span>")
        self._refresh_order_labels()
        self._update_inspector()

    def _channels(self):
        return [self.order.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.order.count())]
    def _order(self,channels):
        self.order.clear()
        for index,c in enumerate(channels,1):
            title=self.channel_names.title("ARGB",c) if self.channel_names else f"ARGB {c:02d}"
            item=QListWidgetItem(title);item.setData(Qt.ItemDataRole.UserRole,c);self.order.addItem(item)
            item.setHidden(not bool((self.installed_mask & self.mask)&(1<<(c-1))))
        self.order.setCurrentRow(channels.index(self.selected) if self.selected in self._visible_channels() else -1)

    def _switch(self):
        if self.loading or not hasattr(self,"order"):return
        self._changed()
        self.slot=self.group.currentData()
        self._load()

    def _load(self):
        self.loading=True
        g=self._current()
        self.group_name.setText(self.group_names[self.slot-1])
        self._order(g["channels"])
        for w,v in ((self.layout,g["layout"]),(self.effect,g["mode"]-1)):w.setCurrentIndex(v)
        for w,key in ((self.gap,"gap"),(self.speed,"speed"),(self.bright,"bright"),(self.fade,"fade")):w.setValue(g[key])
        self.direction.setChecked(bool(g["direction"]));self.boot.setChecked(g["boot"])
        self.colors=[list(g["primary"]),list(g["secondary"])]
        self.reverse.setChecked(bool(g["reverse"]&(1<<(self.selected-1))))
        self.loading=False
        self._sync_preset(reset_manual=True)
        self._update_swatches()
        self._draw_links()
        self._update_inspector()

    def _selected_item(self):
        if self.loading:return
        selected=self.scene.selectedItems()
        if selected and isinstance(selected[0],FanItem):
            self.select_fan(selected[0].channel)

    def select_fan(self,ch,*,activate=True):
        if self.loading or not ch or not hasattr(self,"fans") or ch not in self.fans or not hasattr(self,"angle") or not (self.installed_mask|self.fan_installed_mask)&(1<<(ch-1)):return
        self.loading=True
        self.selected=ch
        self.selection.setCurrentIndex(ch-1)
        for c,item in self.fans.items(): item.setSelected(c==ch)
        self.angle.setValue(self.fans[ch].angle)
        channels = self._channels()
        self.order.setCurrentRow(channels.index(ch) if ch in self._visible_channels() else -1)
        self.reverse.setChecked(bool(self._current()["reverse"]&(1<<(ch-1))))
        self.loading=False
        if activate:
            self.channel_selected.emit(ch)
            self.set_group_editor(False)
        else:self._update_inspector()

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
            if not self.mask&self.installed_mask&(1<<(ch-1)):
                self.status.setText("Канал недоступний");return
            channels.append(ch)
        self._order(channels);self._changed();self.select_fan(ch,activate=False)

    def _appearance_changed(self,index):
        self.backdrop.appearance=index;self.backdrop.update()

    def _snap_changed(self,value):
        self.snap_enabled=bool(value)
        self.backdrop.grid=self.snap_enabled;self.backdrop.update()
        self.controller.settings.setValue("caseSnapV28",self.snap_enabled)

    def _route_changed(self,value):
        self.show_route=bool(value);self._draw_links()

    def _free_slots(self):
        return [slot for slot,g in enumerate(self.data["groups"],1)
                if not g["channels"] and not self.active_masks.get(slot)
                and self.group_names[slot-1]==f"Група {slot:02d}"]

    def _refresh_group_buttons(self):
        slots = tuple(slot for slot,g in enumerate(self.data["groups"],1)
                      if slot==self.slot or g["channels"] or self.active_masks.get(slot)
                      or self.group_names[slot-1]!=f"Група {slot:02d}")
        width=self.width() if self._workspace_width_limit is None else min(self.width(),self._workspace_width_limit)
        inline=width>=1040 and len(slots)<=3
        columns=4 if width>=1040 else 3 if width>=740 else 2
        key=(slots,inline,columns)
        if key!=getattr(self,"_group_bar_layout_key",None):
            self._group_bar_layout_key=key
            self._shown_group_slots=slots
            self.group_bar.removeWidget(self.group_chip_panel)
            self.group_bar.removeWidget(self.return_to_channel)
            if inline:
                self.group_bar.addWidget(self.group_chip_panel,0,1,alignment=Qt.AlignmentFlag.AlignRight)
                self.group_bar.addWidget(self.return_to_channel,0,2)
            else:
                self.group_bar.addWidget(self.group_chip_panel,1,0,1,2,Qt.AlignmentFlag.AlignLeft)
                self.group_bar.addWidget(self.return_to_channel,0,1)
            for button in (*self.group_buttons.values(),self.new_group_button):
                self.group_chips.removeWidget(button)
                button.hide()
            for i,slot in enumerate(slots):
                button=self.group_buttons[slot]
                self.group_chips.addWidget(button,i//columns,i%columns)
                button.show()
            self.group_chips.addWidget(self.new_group_button,len(slots)//columns,len(slots)%columns)
            self.new_group_button.show()
        for slot,button in self.group_buttons.items():
            name=self.group_names[slot-1]
            display=button.fontMetrics().elidedText(name,Qt.TextElideMode.ElideRight,185).replace("&","&&")
            if button.text()!=display:button.setText(display)
            button.setToolTip(name)
            button.setAccessibleName(name)
            button.setChecked(self.group_editor_active and slot==self.slot)
            button.setEnabled(self.pending is None)
        self.new_group_button.setEnabled(self.pending is None and bool(self._free_slots()))

    def _new_group(self):
        if self.pending is not None:return
        free=self._free_slots()
        if free:
            slot=next((s for s in free if s!=self.slot),free[0])
            self.edit_group(slot)
            self.group_name.setFocus();self.group_name.selectAll()
        else:self.status.setText("Усі 8 слотів груп зайняті")

    def _rename_group(self):
        name=self.group_name.text().strip() or f"Група {self.slot:02d}"
        self.group_names[self.slot-1]=name
        self.group.setItemText(self.slot-1,name)
        self.group_name.setText(name)
        self.controller.settings.setValue("caseGroupNamesV28",json.dumps(self.group_names,ensure_ascii=False))
        self._update_inspector()

    def _refresh_order_labels(self):
        counts=self.controller.led_counts
        visible=self._visible_channels()
        for i in range(self.order.count()):
            item=self.order.item(i);ch=item.data(Qt.ItemDataRole.UserRole)
            name=self.channel_names.title("ARGB",ch) if self.channel_names else f"ARGB {ch:02d}"
            number=f"{visible.index(ch)+1:02d}" if ch in visible else "—"
            n=f"{counts[ch-1]} LED" if counts and len(counts)==8 else "— LED"
            label=f"{number}    {name}    ·    {n}"
            if item.text()!=label:item.setText(label)
            item.setToolTip(f"{name} · {n} · позиція {number}")
        height=max(46,len(visible)*46+4)
        if self.order.height()!=height:self.order.setFixedHeight(height)
        self.order.setVisible(bool(visible))
        self.empty_order.setVisible(not visible)
        self.order.viewport().update()
        entries=[]
        for ch in range(1,9):
            if self.mask&(1<<(ch-1)) and self.installed_mask&(1<<(ch-1)) and ch not in self._channels():
                name=self.channel_names.title("ARGB",ch) if self.channel_names else f"ARGB {ch:02d}"
                entries.append((name,ch))
        if entries!=[(self.add_channel.itemText(i),self.add_channel.itemData(i)) for i in range(self.add_channel.count())]:
            previous=self.add_channel.currentData()
            self.add_channel.clear()
            for name,ch in entries:self.add_channel.addItem(name,ch)
            if previous is not None:self.add_channel.setCurrentIndex(max(0,self.add_channel.findData(previous)))
        self.add_channel.setEnabled(bool(entries))
        self.add_button.setEnabled(bool(entries))

    def _order_action(self,ch,delta,slot):
        if self.slot!=slot or ch not in self._visible_channels():return
        self.select_fan(ch,activate=False)
        if delta:self._move_order(delta)
        else:self._remove_order()

    def _finish_order_drop(self,previous):
        moved=self._channels()
        if len(moved)!=len(previous) or set(moved)!=set(previous):
            self._order(previous)
            return
        visible=set(ch for ch in previous if self.mask & self.installed_mask & (1 << (ch-1)))
        sequence=iter(ch for ch in moved if ch in visible)
        normalized=[next(sequence) if ch in visible else ch for ch in previous]
        if moved!=normalized:self._order(normalized)
        self._changed()
        self.select_fan(self.selected,activate=False)

    def _move_order(self,delta):
        row=self.order.currentRow()
        if row<0:return
        ch=self.order.item(row).data(Qt.ItemDataRole.UserRole)
        visible=self._visible_channels()
        if ch not in visible:return
        index=visible.index(ch)
        if not 0<=index+delta<len(visible):return
        visible[index],visible[index+delta]=visible[index+delta],visible[index]
        it=iter(visible)
        channels=[next(it) if c in visible else c for c in self._channels()]
        self._order(channels);self._changed();self.order.setCurrentRow(channels.index(ch))

    def _remove_order(self):
        row=self.order.currentRow()
        if row<0:return
        ch=self.order.item(row).data(Qt.ItemDataRole.UserRole)
        if ch not in self._visible_channels():return
        self._order([c for c in self._channels() if c!=ch]);self._changed()

    def _add_order(self):
        ch=self.add_channel.currentData()
        if ch and ch not in self._channels() and (self.mask & self.installed_mask)&(1<<(ch-1)):
            self._order(self._channels()+[ch]);self._changed();self.select_fan(ch,activate=False)

    def _pick(self,i):
        color=QColorDialog.getColor(QColor(*self.colors[i]),self)
        if color.isValid():self.colors[i]=[color.red(),color.green(),color.blue()];self._changed();self._update_swatches()

    def _activate_effect_choice(self,row):
        preset=self.effect_preset.itemData(row)
        if preset is not None:self._select_preset(preset)

    def _select_preset(self,index):
        if self.loading:return
        self._manual_effect=index==0
        if self._manual_effect:
            # Opening custom controls does not change the current scene.
            self._sync_preset()
            return
        _,layout,mode=GROUP_PRESETS[index-1]
        self.loading=True
        try:
            self.layout.setCurrentIndex(layout)
            self.effect.setCurrentIndex(mode-1)
        finally:self.loading=False
        self._changed()

    def _sync_preset(self,reset_manual=False):
        pair=(self.layout.currentIndex(),self.effect.currentIndex()+1)
        preset=next((i for i,(_,layout,mode) in enumerate(GROUP_PRESETS,1)
                    if (layout,mode)==pair),0)
        if reset_manual:self._manual_effect=not bool(preset)
        elif not preset:self._manual_effect=True
        self.effect_preset.setCurrentIndex(self.effect_preset.findData(0 if self._manual_effect else preset))
        self.manual_effect_panel.setVisible(self._manual_effect)

    def _changed(self,*args):
        if self.loading or not hasattr(self,"colors"):return
        g=self._current();channels=self._channels()
        g.update(channels=channels,layout=self.layout.currentIndex(),mode=self.effect.currentIndex()+1,
                 gap=self.gap.value(),speed=self.speed.value(),bright=self.bright.value(),
                 fade=self.fade.value(),direction=int(self.direction.isChecked()),boot=self.boot.isChecked(),
                 primary=list(self.colors[0]),secondary=list(self.colors[1]))
        g["reverse"] &= sum(1<<(c-1) for c in channels)
        self._sync_preset()
        self.save_local();self._draw_links();self._update_inspector()

    def save_local(self):
        if not self.loading:
            self.controller.settings.setValue(KEY,dumps(self.data))

    def _update_swatches(self):
        for i,button in enumerate(self.swatches):
            color=QColor(*self.colors[i])
            button.setText(f"{i+1} · {color.name().upper()}")
            # Keep the actual two protocol colors editable without turning
            # the entire settings row into two oversized saturated blocks.
            button.setStyleSheet(f"QPushButton {{border-left:14px solid {color.name()};text-align:left;}}")

    def _reset_positions(self):
        self.loading=True
        for ch,(x,y,_) in enumerate(DEFAULT_POSITIONS,1):
            self.fans[ch].setPos(x,y)
            self.data["positions"][ch-1][:2]=[x,y]
        self.loading=False
        self.save_local();self._draw_links();self._update_inspector()

    def _fan_size_changed(self):
        if self.loading:return
        size=self.fan_size.currentData()
        ch=self.selected
        if size not in FAN_SIZES_MM or size==self.fan_sizes[ch-1]:return
        item=self.fans[ch]
        item.prepareGeometryChange()
        self.fan_sizes[ch-1]=size
        self.controller.settings.setValue("caseFanSizesV1",json.dumps(self.fan_sizes))
        self.physical_geometry.move(ch,self.physical_geometry.fan(ch)["xyz"],size)
        self._physical_changed()
        item.update();self._draw_links();self._update_inspector()

    def _update_inspector(self):
        if self.loading or not hasattr(self,"membership"):return
        present=bool((self.installed_mask|self.fan_installed_mask)&(1<<(self.selected-1)))
        member=self.selected in self._visible_channels()
        available=bool(self.installed_mask&self.mask&(1<<(self.selected-1)))
        for w in (self.angle,self.angle_slider,self.fan_size,*self.rotate_buttons):w.setEnabled(present)
        self.fan_size.blockSignals(True)
        self.fan_size.setCurrentIndex(self.fan_size.findData(self.fan_sizes[self.selected-1]))
        self.fan_size.blockSignals(False)
        self.inspector_title.setText(f"FAN / ARGB {self.selected:02d}" if present else "FAN / ARGB")
        self.target_title.setText(("Група · "+self.group_names[self.slot-1]) if self.group_editor_active
                                  else (f"ARGB {self.selected:02d}" if present else "ARGB"))
        self.membership.setEnabled(available or member)
        self.reverse.setEnabled(member)
        self.membership.setText("Вилучити з групи" if member else "Додати до групи")
        if present:
            p=self.fans[self.selected].pos()
            kind = "FAN" if self.fan_installed_mask & (1 << (self.selected-1)) else "ARGB"
            name = self.channel_names.title(kind,self.selected) if self.channel_names else f"{kind} {self.selected:02d}"
            self.fan_summary.setTextFormat(Qt.TextFormat.PlainText)
            shell=getattr(self.controller,"dashboard",None)
            status=shell._fan_statuses.get(self.selected) if shell else None
            fresh=bool(shell and shell.is_connected and not shell._demo and status
                       and shell.is_channel_available(self.selected)
                       and not shell._fan_telemetry_stale(self.selected))
            rpm=f"{status.rpm} RPM" if fresh and status.rpm_feedback else "— RPM"
            pwm=f"{status.pwm}% PWM" if fresh else "— PWM"
            fan_info = rpm+" · "+pwm if kind == "FAN" else "FAN недоступний"
            counts = self.controller.led_counts
            rgb_count = f"{counts[self.selected-1]} LED" if counts and len(counts)==8 else "— LED"
            readback = shell._argb_readback.get(self.selected) if shell else None
            # DashboardShell attaches to the controller only after this panel is constructed.
            mode = readback[0] if available and shell is not None and shell.is_connected and not shell._demo and readback and time.monotonic()-readback[1]<=15 else "режим невідомий"
            rgb_info = f"ARGB · {rgb_count} · {mode}" if available else "ARGB недоступний"
            summary=name+"\n"+fan_info+"\n"+rgb_info
            if self.group_editor_active:summary+="\n"+("у цій групі" if member else "поза групою")
            self.fan_summary.setText(summary)
            self.selected_ring.set_led_count(counts[self.selected-1] if counts and len(counts)==8 else None)
            self.selected_ring.set_geometry_preview(self.fans[self.selected].angle, leds=bool(self.installed_mask & (1 << (self.selected-1))))
            self.selected_ring.set_colors(self.fans[self.selected].preview if available else ())
        else:
            self.fan_summary.setText("Усі канали приховано. Охолодження → Канали FAN / Підсвітка → Канали ARGB.")
            self.selected_ring.set_colors(())
        draft_visible=present and available and not self.group_editor_active and self._draft_preview_widget is not None
        self.selected_ring.setVisible(present and not draft_visible)
        if self._draft_preview_widget is not None:
            self._draft_preview_widget.setVisible(draft_visible)
        self.selection.setEnabled(bool(self.installed_mask|self.fan_installed_mask))
        counts=self.controller.led_counts
        members=self._visible_channels()
        total=sum(counts[ch-1] for ch in members) if counts and len(counts)==8 else None
        self.group_summary.setText(f"{self.group_names[self.slot-1]} · {len(members)} каналів · "+(f"{total} LED" if total is not None else "— LED"))
        self._refresh_order_labels()
        self.geometry_controls.refresh()
        self.physical_canvas.update()
        self._buttons()

    def _draw_links(self):
        if self.loading or not hasattr(self,"order"):return
        for link in self.links:self.scene.removeItem(link)
        self.links=[]
        ch=self._visible_channels()
        color=GROUP_COLORS[self.slot-1]
        for fan in self.fans.values():
            fan.order_index=ch.index(fan.channel)+1 if self.group_editor_active and self.show_route and fan.channel in ch else 0
            others=[i for i,g in enumerate(self.data["groups"]) if fan.channel in g["channels"]]
            fan.group_color=color if fan.order_index else GROUP_COLORS[others[0]] if others else None
            fan.update()
        # Route uses arrowheads outside the fan frames. A short or overlapping
        # segment is omitted instead of drawing a backwards arrow.
        # Physical chain order does not change when the animation direction is reversed.
        route=ch if self.group_editor_active and self.show_route and self._current()["layout"]<FIRST_SPATIAL else []
        for a,b in zip(route,route[1:]):
            p,q=self.fans[a].pos(),self.fans[b].pos()
            dx,dy=q.x()-p.x(),q.y()-p.y()
            length=math.hypot(dx,dy)
            if length<4:continue
            ux,uy=dx/length,dy/length
            # Stop at the frame rather than drawing over the LED ring.
            edge=max(abs(ux),abs(uy))
            inset_a=self.fans[a].diameter/(2*edge)
            inset_b=self.fans[b].diameter/(2*edge)
            if length-inset_a-inset_b<10:continue
            start=QPointF(p.x()+ux*inset_a,p.y()+uy*inset_a)
            finish=QPointF(q.x()-ux*inset_b,q.y()-uy*inset_b)
            pen=QPen(QColor(color),1.4,Qt.PenStyle.DashLine)
            line=self.scene.addLine(start.x(),start.y(),finish.x(),finish.y(),pen)
            line.setZValue(1);line.setAcceptedMouseButtons(Qt.MouseButton.NoButton);self.links.append(line)
            tip=QPointF(finish.x(),finish.y())
            arrow=QPolygonF([tip,QPointF(tip.x()-ux*8-uy*4,tip.y()-uy*8+ux*4),
                            QPointF(tip.x()-ux*8+uy*4,tip.y()-uy*8-ux*4)])
            item=self.scene.addPolygon(arrow,QPen(Qt.PenStyle.NoPen),QBrush(QColor(color)))
            item.setZValue(1);item.setAcceptedMouseButtons(Qt.MouseButton.NoButton);self.links.append(item)
        self._display_order=ch
        self.physical_canvas.update()

    def _preview(self, now=None):
        if not self.isVisible():return
        if now is None:now=time.monotonic()
        counts=self.controller.led_counts
        if counts is None or len(counts)!=8:counts=[24]*8
        shell=getattr(self.controller,"dashboard",None)
        frames={}
        # Always show the selected draft. The preview never sends commands.
        if self.group_editor_active:
            try:frames=preview_group(self._effective_group(),self.data["positions"],counts,now)
            except (ValueError,IndexError):frames={}
        elif shell is not None:
            frames,_=shell.case_argb_draft_frames(now,counts)
        for ch,fan in self.fans.items():
            available=bool((self.mask & self.installed_mask) & (1 << (ch-1)))
            known_available=bool(shell and shell.is_connected and not shell._demo and available)
            colors=shell._argb_colors.get(ch,()) if known_available else ()
            brightness=shell._argb_brightness.get(ch,255) if known_available else 255
            known=[tuple(round(v*brightness/255) for v in rgb) for rgb in colors]
            shown=frames.get(ch,known) if available else []
            if fan.preview!=shown:
                fan.preview=shown
                fan.update()
        self._update_inspector()

    def set_installed_mask(self,mask):
        self.set_installed_masks(mask,mask)

    def set_installed_masks(self,fan_mask,argb_mask):
        self.fan_installed_mask=fan_mask
        self.installed_mask=argb_mask
        mask=fan_mask|argb_mask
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
            item.setHidden(not bool((argb_mask & self.mask)&(1<<(item.data(Qt.ItemDataRole.UserRole)-1))))
        self.loading=False
        if mask:
            ch=self.selected if mask&(1<<(self.selected-1)) else next(c for c in range(1,9) if mask&(1<<(c-1)))
            self.select_fan(ch,activate=False)
        else:
            self.selection.blockSignals(True);self.selection.setCurrentIndex(-1);self.selection.blockSignals(False)
        self._draw_links()
        self._update_inspector()

    def set_mask(self,mask):
        self.mask=mask
        for ch,fan in self.fans.items():fan.setOpacity(1.0 if (mask|self.fan_installed_mask)&(1<<(ch-1)) else .35)
        for i in range(self.order.count()):
            item = self.order.item(i)
            item.setHidden(not bool((mask & self.installed_mask) & (1 << (item.data(Qt.ItemDataRole.UserRole)-1))))
        self._draw_links()
        self._update_inspector()

    def set_supported(self,value,max_layout=7,max_pattern=18):
        self.supported=value
        self.max_layout=max(7,min(MAX_LAYOUT,int(max_layout))) if value else 7
        self.max_pattern=max(4,min(len(MODES),int(max_pattern))) if value else 4
        # Keep unsupported choices available for offline preview only; never
        # offer an unwriteable new effect as an ordinary connected preset.
        for index in range(self.effect_preset.count()):
            preset=self.effect_preset.itemData(index)
            if type(preset) is int and preset>0:
                _,layout,mode=GROUP_PRESETS[preset-1]
                self.effect_preset.model().item(index).setEnabled(not value or (layout<=self.max_layout and mode<=self.max_pattern))
        for combo,limit,offset in ((self.layout,self.max_layout,0),(self.effect,self.max_pattern,1)):
            for index in range(combo.count()):
                combo.model().item(index).setEnabled(not value or index+offset<=limit)
        if not value:
            self.pending=None
            self.active_masks.clear()
            self.identify_supported=False
            self.calibration_supported=False
            self._clear_identify()
            self.identify_status.hide()
        self._buttons()

    def set_identify_supported(self, value):
        self.identify_supported=bool(value)
        if not value and self._identify_mode=="blink":
            self._clear_identify()
            self.identify_status.hide()
        self._buttons()

    def set_calibration_supported(self,value):
        self.calibration_supported=bool(value)
        if not value and self._identify_mode=="calibration":
            self._clear_identify();self.identify_status.hide()
        self._buttons()

    def _identify_available(self,ch):
        supported=self.calibration_supported if self._identify_mode=="calibration" else self.identify_supported
        return supported and bool(self.controller.port) and bool(self.mask & self.installed_mask & (1<<(ch-1)))

    def _can_calibrate(self):
        if self._identify_mode=="calibration":
            return bool(self.controller.port and self.calibration_supported and self._identify_started is not None and not self._identify_stopping)
        return (self.calibration_supported and bool(self.controller.port) and self.pending is None
                and self._identify_channel is None and bool(self.mask & self.installed_mask & (1<<(self.selected-1))))

    def _can_identify(self):
        return (self.identify_supported and bool(self.controller.port) and
                self.pending is None and self._identify_channel is None and
                bool(self.mask & self.installed_mask & (1 << (self.selected-1))))

    def _clear_identify(self):
        ch=self._identify_channel
        self.identify_timer.stop()
        self._identify_channel=None
        self._identify_started=None
        self._identify_mode=None
        self._identify_stopping=False
        self._identify_on=False
        if ch in self.fans:
            self.fans[ch].update()
        self.physical_canvas.update()

    def _tick_identify(self):
        ch=self._identify_channel
        if ch is None:
            self.identify_timer.stop()
            return
        if not self._identify_available(ch):
            self._clear_identify()
            self._buttons()
            return
        now=time.monotonic()
        if self._identify_started is None:
            if now-self._identify_requested>=3:
                self._clear_identify()
                self._show_identify_status(f"ARGB {ch:02d} · немає підтвердження ESP32")
                self._buttons()
            return
        elapsed=now-self._identify_started
        if self._identify_mode=="calibration":
            if elapsed>=60:
                self._clear_identify();self._show_identify_status("Калібрування завершено · 60 с");self._buttons()
            elif self._identify_stopping and now-self._identify_requested>=3:
                self._identify_stopping=False
                self._show_identify_status("Зупинку не підтверджено · повтори або дочекайся 60 с")
                self._buttons()
            return
        if elapsed>=1.5:
            self._clear_identify()
            self._buttons()
            return
        on=int(elapsed/.25)%2==0
        if on!=self._identify_on:
            self._identify_on=on
            self.fans[ch].update()
            self.physical_canvas.update()

    def _identify(self):
        if not self._can_identify():return
        ch=self.selected
        self._identify_mode="blink"
        self._identify_channel=ch
        self._identify_requested=time.monotonic()
        self._show_identify_status(f"ARGB {ch:02d} · очікуємо підтвердження ESP32")
        self.identify_timer.start()
        self._buttons()
        if not self.controller.send(f"IDENTIFY {ch}"):
            self._clear_identify()
            self._show_identify_status(f"ARGB {ch:02d} · команда не надіслана")
            self._buttons()

    def _calibrate_first(self):
        if not self._can_calibrate():return
        stopping=self._identify_mode=="calibration"
        ch=self._identify_channel if stopping else self.selected
        if not stopping:
            self._identify_mode="calibration"
            self._identify_channel=ch
        self._identify_stopping=stopping
        self._identify_requested=time.monotonic()
        self._show_identify_status(f"ARGB {ch:02d} · очікуємо підтвердження калібрування")
        self.identify_timer.start();self._buttons()
        if not self.controller.send(f"LEDCAL {ch} {0 if stopping else 1}"):
            if not stopping:self._clear_identify()
            else:self._identify_stopping=False
            self._show_identify_status("Калібрування: команда не надіслана");self._buttons()

    def _show_identify_status(self,text):
        self.status.setText(text)
        self.identify_status.setText(text)
        self.identify_status.show()

    def _buttons(self):
        ready=self.supported and self.pending is None and bool(self.controller.port)
        group=self._current()
        layout=group["layout"]
        supported=layout<=self.max_layout and group["mode"]<=self.max_pattern
        self.gap.setEnabled(layout<8)
        self.gap.setVisible(layout<8)
        self.gap_label.setVisible(layout<8)
        if layout>=FIRST_SPATIAL:
            detail="Просторовий · координати LED на макеті"
        elif layout>=8:
            detail="Груповий · ціле кільце — один крок"
        else:
            detail="Груповий · порядок каналів"
        if not supported:
            detail+=(" " if detail else "")+"Потрібна новіша прошивка · доступний локальний preview."
        self.geometry_hint.setText(detail)
        self.geometry_hint.setVisible(bool(detail))
        members=self._visible_channels()
        reason=("Підключи ESP32" if not self.controller.port else
                "Прошивка не підтвердила підтримку FXGROUP" if not self.supported else
                "Очікуємо завершення операції з ESP32" if self.pending is not None else
                f"Ефект потребує FXLAYOUT ≥ {layout}, FXMAX ≥ {group['mode']}; ESP32: {self.max_layout}, {self.max_pattern}. Вибери підтримуваний ефект або онови прошивку." if not supported else
                "Додай хоча б один доступний ARGB-канал до групи на схемі або в списку каналів." if not members else "")
        self.action_hint.setText(reason)
        self.action_hint.setVisible(bool(reason))
        for b in (self.apply,self.save):
            b.setEnabled(ready and supported and bool(members))
            b.setToolTip(reason)
        for b in (self.read,self.stop):b.setEnabled(ready)
        self.group.setEnabled(self.pending is None)
        self._refresh_group_buttons()
        if self._identify_channel is not None and not self._identify_available(self._identify_channel):
            self._clear_identify()
        self.identify_button.setText(f"Блимнути ARGB {self.selected:02d}")
        self.identify_button.setEnabled(self._can_identify())
        self.calibration_button.setEnabled(self._can_calibrate())
        self.calibration_button.setText(f"Завершити ARGB {self._identify_channel:02d}" if self._identify_mode=="calibration" else "Калібрування")
        self.calibration_button.setToolTip("Перший фізичний LED · білий · до 60 с" if self.calibration_supported else "Потрібне оновлення прошивки з підтримкою LEDCAL")
        self.identify_button.setToolTip(
            "Ідентифікація триває" if self._identify_channel is not None else
            "Потрібні з'єднання та підтримка IDENTIFY у прошивці" if not self.identify_supported or not self.controller.port else
            "Вибраний ARGB-канал недоступний" if not (self.mask & self.installed_mask & (1 << (self.selected-1))) else
            "Три спалахи вибраного ARGB; ефект і NVS не змінюються.")

    def _apply(self,persist):
        if not self.supported or self.pending is not None or not self.controller.port:return
        self._changed()
        group=self._current()
        if group["layout"]>self.max_layout or group["mode"]>self.max_pattern:
            self.status.setText("Потрібна новіша прошивка для цього ефекту");return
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
        if line.startswith("OK LEDCAL CH="):
            fields=dict(x.split("=",1) for x in line.split() if "=" in x)
            try:ch=int(fields["CH"]);on=int(fields["ON"])
            except (KeyError,ValueError):return True
            if self._identify_mode!="calibration" or ch!=self._identify_channel:return True
            if on==1 and self._identify_started is None and not self._identify_stopping:
                self._identify_started=time.monotonic();self._identify_on=True
                self.fans[ch].update()
                self._show_identify_status(f"ARGB {ch:02d} · LED 1 білий · до 60 с")
            elif on==0 and self._identify_started is not None:
                self._clear_identify();self._show_identify_status(f"ARGB {ch:02d} · калібрування завершено")
            self._buttons();return True
        if line.startswith("ERR LEDCAL"):
            if self._identify_mode=="calibration":
                if self._identify_started is None:self._clear_identify()
                else:self._identify_stopping=False
                self._show_identify_status(line);self._buttons()
            return True
        if line.startswith("OK IDENTIFY CH="):
            try:
                ch=int(line.split("=")[-1])
            except ValueError:
                return True
            if self._identify_mode=="blink" and ch == self._identify_channel and self._identify_started is None:
                self._identify_started=time.monotonic()
                self._identify_on=True
                self.fans[ch].update()
                self._show_identify_status(f"ESP32 підтвердив індикацію ARGB {ch:02d} · три спалахи")
            return True
        if line.startswith("ERR IDENTIFY"):
            if self._identify_mode=="blink" and self._identify_channel is not None and self._identify_started is None:
                self._clear_identify()
                self._show_identify_status("Індикація недоступна: " + line)
                self._buttons()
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
        try:
            slot,g,angles,active=parse_group(line)
            geometry=parse_group_geometry(line)
        except (ValueError,KeyError,TypeError):return True
        self.active_masks[slot]=active
        if not self.pending or self.pending[1]!=slot:return True
        phase,_,persist,expected=self.pending
        self.deadline.stop()
        if phase in ("verify","saved"):
            wanted=expected["groups"][slot-1]
            matches=all(g[k]==wanted[k] for k in g if k not in ("fade","boot"))
            matches=matches and all(angles[c-1]==expected["positions"][c-1][2] for c in wanted["channels"])
            if wanted["layout"]>=FIRST_SPATIAL:
                matches=matches and geometry==[p[:2] for p in expected["positions"]]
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
                self.loading=True
                try:
                    for c in g["channels"]:
                        self.data["positions"][c-1][2]=angles[c-1]
                        if geometry is not None:
                            self.data["positions"][c-1][:2]=geometry[c-1]
                            self.fans[c].setPos(*geometry[c-1])
                        self.fans[c].angle=angles[c-1];self.fans[c].update()
                finally:self.loading=False
                self._load();self.select_fan(self.selected,activate=False);self.save_local()
            self.status.setText(f"ESP32: група {slot} · активна маска {active}")
        self.pending=None;self._buttons()
        return True
