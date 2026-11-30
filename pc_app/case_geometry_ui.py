"""Qt painter-based physical case projections (no OpenGL dependency)."""
from __future__ import annotations
import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFormLayout,
    QComboBox, QSpinBox, QLabel, QDialog, QDialogButtonBox, QCheckBox, QSizePolicy)
try:
    from .case_geometry import (PLANES, PLANE_LABELS, VIEW_LABELS, VIEW_DIRECTIONS,
                                VIEW_AXES, box_edges, depth, hull, project)
    from .case_layout import FIRST_SPATIAL
except ImportError:
    from case_geometry import (PLANES, PLANE_LABELS, VIEW_LABELS, VIEW_DIRECTIONS,
                               VIEW_AXES, box_edges, depth, hull, project)
    from case_layout import FIRST_SPATIAL


class CaseProjectionCanvas(QWidget):
    """One view of the shared physical model; isometry selects but never drags."""
    def __init__(self, owner):
        super().__init__()
        self.owner=owner
        self.mode="iso"
        self._hits=[]
        self._drag=None
        self._scale=1.0
        self._offset=(0.,0.)
        self.setObjectName("physicalCaseCanvas")
        self.setAccessibleName("Фізичний 2.5D макет корпусу")
        self.setMinimumSize(260,300)
        self.setMaximumSize(610,542)
        policy=QSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.set_mode("iso")

    def sizeHint(self):
        return QSize(610,510)

    def heightForWidth(self,width):
        return min(542,max(300,round(width*.84)))

    @property
    def geometry_model(self):
        return self.owner.physical_geometry

    def set_mode(self,mode):
        if mode not in VIEW_LABELS:raise ValueError("Invalid projection")
        if self._drag is not None:
            self.owner._physical_changed()
        self.mode=mode
        self._drag=None
        self._hits=[]
        self.setToolTip("Вибери вентилятор. Ізометрія лише для огляду; координати редагуються в інших видах."
                        if mode=="iso" else "Вибери й перетягни вентилятор вздовж площини кріплення.")
        self.update()

    def _point(self,xyz):
        u,v=project(self.mode,xyz)
        return QPointF(u*self._scale+self._offset[0],v*self._scale+self._offset[1])

    def _polygon(self,points):
        return QPolygonF([self._point(p) for p in points])

    def _outline(self,points):
        return QPolygonF([QPointF(x*self._scale+self._offset[0],y*self._scale+self._offset[1])
                          for x,y in hull([project(self.mode,p) for p in points])])

    def _fit(self,corners):
        uv=[project(self.mode,p) for p in corners]
        xmin,xmax=min(x for x,_ in uv),max(x for x,_ in uv)
        ymin,ymax=min(y for _,y in uv),max(y for _,y in uv)
        self._scale=min(max(1,self.width()-64)/(xmax-xmin),max(1,self.height()-86)/(ymax-ymin))
        self._offset=(self.width()/2-(xmin+xmax)*self._scale/2,
                      (self.height()-12)/2-(ymin+ymax)*self._scale/2)

    @staticmethod
    def _line(p,a,b,color,width=1.4,dashed=False):
        p.setPen(QPen(QColor(color),width,Qt.PenStyle.DashLine if dashed else Qt.PenStyle.SolidLine))
        p.drawLine(a,b)

    @classmethod
    def _arrow(cls,p,a,b,color,dashed=False):
        dx,dy=b.x()-a.x(),b.y()-a.y()
        length=math.hypot(dx,dy)
        if length<8:return
        cls._line(p,a,b,color,1.7,dashed)
        ux,uy=dx/length,dy/length
        p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor(color))
        p.drawPolygon(QPolygonF([b,QPointF(b.x()-7*ux-3*uy,b.y()-7*uy+3*ux),
                                  QPointF(b.x()-7*ux+3*uy,b.y()-7*uy-3*ux)]))

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        model=self.geometry_model
        dark=self.owner.backdrop.dark
        bg="#111924" if dark else "#eef3f8"
        outline="#53677d" if dark else "#8496a9"
        text="#d6e2ee" if dark else "#35475d"
        p.fillRect(self.rect(),QColor(bg))
        corners=model.corners()
        self._fit(corners)
        # Transparent case envelope; all mounts remain selectable even on the far side.
        p.setPen(Qt.PenStyle.NoPen)
        panel=QColor("#4f6a86" if dark else "#a8bcd2");panel.setAlpha(34)
        p.setBrush(panel);p.drawPolygon(self._outline(corners))
        for a,b in box_edges():
            self._line(p,self._point(corners[a]),self._point(corners[b]),outline)
        d,w,h=model.dimensions
        # Reference motherboard silhouette (mATX), not a clearance guarantee.
        if d>=264 and h>=264:
            board=[(15,w-6,30),(259,w-6,30),(259,w-6,274),(15,w-6,274)]
            p.setPen(QPen(QColor(outline),.9,Qt.PenStyle.DashLine))
            board_color=QColor("#53738c");board_color.setAlpha(45)
            p.setBrush(board_color);p.drawPolygon(self._polygon(board))
            if self.mode in ("side","iso"):
                pt=self._point((137,w-6,152));p.setPen(QColor(outline))
                p.drawText(QRectF(pt.x()-35,pt.y()-9,70,18),Qt.AlignmentFlag.AlignCenter,"mATX")
        present=self.owner.installed_mask|self.owner.fan_installed_mask
        channels=[ch for ch in range(1,9) if present&(1<<(ch-1))]
        channels.sort(key=lambda ch:depth(self.mode,model.fan(ch)["xyz"]))
        # Wiring order is a schematic route, not an assertion about cable lengths.
        ordered=sorted((ch for ch in channels if self.owner.fans[ch].order_index),
                       key=lambda ch:self.owner.fans[ch].order_index)
        if self.owner.group_editor_active and self.owner._current()["layout"]<FIRST_SPATIAL:
            for a,b in zip(ordered,ordered[1:]):
                pa,pb=self._point(model.fan(a)["xyz"]),self._point(model.fan(b)["xyz"])
                dx,dy=pb.x()-pa.x(),pb.y()-pa.y()
                dist=math.hypot(dx,dy)
                if dist<20:continue
                inset=min(dist*.25,24)
                q=QPointF(pb.x()-dx*inset/dist,pb.y()-dy*inset/dist)
                self._arrow(p,pa,q,"#78baff",True)
        self._hits=[]
        for ch in channels:
            self._draw_fan(p,ch,dark)
        p.setPen(QColor(text));font=QFont("Segoe UI");font.setPixelSize(12);p.setFont(font)
        title=VIEW_LABELS[self.mode]+" · "+str(d)+" × "+str(w)+" × "+str(h)+" мм"
        p.drawText(QRectF(10,4,self.width()-20,20),Qt.AlignmentFlag.AlignCenter,title)
        labels={"iso":"X — глибина · Y — ширина · Z — висота",
                "side":"Зад ← X → Перед   |   Z ↑",
                "front":"Скло ← Y → Плата   |   Z ↑",
                "top":"Зад ← X → Перед   |   Y ↓"}
        p.drawText(QRectF(8,self.height()-25,self.width()-16,20),Qt.AlignmentFlag.AlignCenter,labels[self.mode])
        p.end()

    def _draw_fan(self,p,ch,dark):
        model=self.geometry_model;entry=model.fan(ch);size=self.owner.fan_sizes[ch-1]
        fan=self.owner.fans[ch];center=self._point(entry["xyz"])
        polygon=self._outline(model.fan_box(ch,size));self._hits.append((ch,polygon))
        chosen=ch==self.owner.selected
        edge="#6bbdff" if chosen else fan.group_color or ("#7b8da1" if dark else "#65798e")
        p.setPen(QPen(QColor(edge),2.0 if chosen else 1.0))
        p.setBrush(QColor("#263444" if dark else "#c4d0de"));p.drawPolygon(polygon)
        axis,_=PLANES[entry["plane"]]
        facing=VIEW_DIRECTIONS[self.mode][axis]!=0
        if facing:
            def at(r,a):return model.ring_point(ch,self.mode,r,a)
            def ring(r,n=36):return self._polygon([at(r,i*math.tau/n) for i in range(n)])
            square=self._polygon([at(size/math.sqrt(2),math.pi/4+i*math.pi/2) for i in range(4)])
            p.setPen(QPen(QColor(edge),1.5 if chosen else .9))
            p.setBrush(QColor("#19232f" if dark else "#dde6f0"));p.drawPolygon(square)
            p.setPen(QPen(QColor("#53677d"),1.0))
            p.setBrush(QColor("#101923" if dark else "#b0c1d2"));p.drawPolygon(ring(size*.437))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#62768c" if dark else "#8c9fb5"))
            for i in range(7):
                a=i*math.tau/7
                p.drawPolygon(self._polygon([at(size*.10,a),at(size*.32,a+.17),
                    at(size*.31,a+.55),at(size*.13,a+.48)]))
            p.setBrush(QColor("#344658"));p.drawPolygon(ring(size*.105,18))
            if self.owner.installed_mask&(1<<(ch-1)):
                counts=self.owner.controller.led_counts
                n=max(1,min(32,int(counts[ch-1] if counts and len(counts)==8 else 24)))
                colors=fan.preview
                identify=(self.owner._identify_channel==ch and self.owner._identify_started is not None)
                led_radius=max(1.4,min(3.6,size*self._scale/(n*2.0)))
                p.setPen(Qt.PenStyle.NoPen)
                for i in range(n):
                    if identify and self.owner._identify_mode=="calibration":
                        first=round(fan.angle*n/360)%n
                        color=QColor("#ffffff" if i==first else "#141d28")
                    elif identify and self.owner._identify_mode=="blink":
                        color=QColor("#ffffff" if self.owner._identify_on else "#141d28")
                    else:
                        color=QColor(*colors[int(i*len(colors)/n)]) if colors else QColor("#425166")
                    q=self._point(at(size*.39,i*math.tau/n))
                    p.setBrush(color);p.drawEllipse(q,led_radius,led_radius)
        vector=model.air_vector(ch)
        if self.owner.fan_installed_mask&(1<<(ch-1)):
            airflow_color="#54cfbc" if entry["airflow"]=="in" else "#f0b86f"
            a=self._point([v-t*size*.25 for v,t in zip(entry["xyz"],vector)])
            b=self._point([v+t*size*.60 for v,t in zip(entry["xyz"],vector)])
            self._arrow(p,a,b,airflow_color)
        # A compact, high-contrast channel ID, including edge-on mounts.
        label=f"{ch:02d}"
        if fan.order_index:label+=f" · {fan.order_index}"
        if self.owner.fan_installed_mask&(1<<(ch-1)):
            label+=" IN" if entry["airflow"]=="in" else " OUT"
        font=QFont("Segoe UI");font.setPixelSize(10);font.setBold(chosen);p.setFont(font)
        width=48 if len(label)>5 else 32
        rect=QRectF(center.x()-width/2,center.y()-8,width,16)
        p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor("#111b27"))
        p.drawRoundedRect(rect,3,3);p.setPen(QColor("#f0f5fa"));p.drawText(rect,Qt.AlignmentFlag.AlignCenter,label)

    def mousePressEvent(self,event):
        if event.button()!=Qt.MouseButton.LeftButton:return super().mousePressEvent(event)
        for ch,polygon in reversed(self._hits):
            if polygon.containsPoint(event.position(),Qt.FillRule.OddEvenFill):
                self.owner.select_fan(ch)
                if self.mode in VIEW_AXES:
                    self._drag=(ch,event.position(),tuple(self.geometry_model.fan(ch)["xyz"]))
                event.accept();return
        super().mousePressEvent(event)

    def mouseMoveEvent(self,event):
        if self._drag is None or not event.buttons()&Qt.MouseButton.LeftButton:
            return super().mouseMoveEvent(event)
        ch,start,origin=self._drag
        delta=event.position()-start
        self.geometry_model.drag(ch,self.mode,origin,delta.x()/self._scale,delta.y()/self._scale,
                                 self.owner.fan_sizes[ch-1],self.owner.snap_enabled)
        self.owner._physical_changed(save=False)
        event.accept()

    def mouseReleaseEvent(self,event):
        if self._drag is not None and event.button()==Qt.MouseButton.LeftButton:
            self._drag=None;self.owner._physical_changed();event.accept();return
        super().mouseReleaseEvent(event)


class CasePlacementControls(QWidget):
    """Mount, local coordinates and airflow for the existing selected channel."""
    def __init__(self,owner):
        super().__init__()
        self.owner=owner;self._selected=None;self._loading=True
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0);layout.setSpacing(5)
        row=QHBoxLayout();row.addWidget(QLabel("Кріплення"))
        self.plane=QComboBox();self.plane.setAccessibleName("Площина кріплення вентилятора")
        for key,label in PLANE_LABELS.items():self.plane.addItem(label,key)
        row.addWidget(self.plane,1);layout.addLayout(row)
        coords=QHBoxLayout();self.coords=[]
        for name in ("X","Y","Z"):
            spin=QSpinBox();spin.setRange(0,1000);spin.setSuffix(" мм")
            spin.setAccessibleName("Координата "+name+" вентилятора")
            spin.setKeyboardTracking(False)
            coords.addWidget(QLabel(name));coords.addWidget(spin,1);self.coords.append(spin)
            spin.editingFinished.connect(self._coordinates_changed)
        layout.addLayout(coords)
        row=QHBoxLayout();row.addWidget(QLabel("Потік"))
        self.air=QComboBox();self.air.setAccessibleName("Напрям потоку вентилятора")
        self.air.addItem("Вдув","in");self.air.addItem("Видув","out")
        row.addWidget(self.air,1);layout.addLayout(row)
        self.plane.currentIndexChanged.connect(self._mount_changed)
        self.air.currentIndexChanged.connect(self._air_changed)
        self._loading=False

    def refresh(self,force=False):
        ch=self.owner.selected
        present=bool((self.owner.installed_mask|self.owner.fan_installed_mask)&(1<<(ch-1)))
        self.setEnabled(present)
        if not force and ch==self._selected:return
        self._selected=ch
        model=self.owner.physical_geometry;entry=model.fan(ch)
        fixed,_=PLANES[entry["plane"]]
        self._loading=True
        try:
            self.plane.setCurrentIndex(self.plane.findData(entry["plane"]))
            self.air.setCurrentIndex(self.air.findData(entry["airflow"]))
            for i,spin in enumerate(self.coords):
                spin.setRange(0,model.dimensions[i]);spin.setValue(entry["xyz"][i])
                spin.setEnabled(i!=fixed)
        finally:self._loading=False

    def _mount_changed(self):
        if self._loading or self.owner.loading:return
        ch=self.owner.selected
        self.owner.physical_geometry.mount(ch,self.plane.currentData(),self.owner.fan_sizes[ch-1])
        self.owner._physical_changed()

    def _coordinates_changed(self):
        if self._loading or self.owner.loading:return
        ch=self.owner.selected
        self.owner.physical_geometry.move(ch,[s.value() for s in self.coords],self.owner.fan_sizes[ch-1])
        self.owner._physical_changed()

    def _air_changed(self):
        if self._loading or self.owner.loading:return
        self.owner.physical_geometry.airflow(self.owner.selected,self.air.currentData())
        self.owner._physical_changed()


def edit_case_dimensions(owner):
    dialog=QDialog(owner);dialog.setWindowTitle("Розміри корпусу")
    layout=QVBoxLayout(dialog)
    hint=QLabel("Введи реальні внутрішні розміри. Початкові 450 × 210 × 450 мм — умовний шаблон, не паспорт Vinga. Товщина вентиляторів на схемі 25 мм.")
    hint.setWordWrap(True);layout.addWidget(hint)
    form=QFormLayout();spins=[]
    for name,value in zip(("X · глибина","Y · ширина","Z · висота"),owner.physical_geometry.dimensions):
        spin=QSpinBox();spin.setRange(160,1000);spin.setSuffix(" мм");spin.setValue(value)
        form.addRow(name,spin);spins.append(spin)
    layout.addLayout(form)
    snap=QCheckBox("Сітка 10 мм при перетягуванні");snap.setChecked(owner.snap_enabled)
    layout.addWidget(snap)
    buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dialog.accept);buttons.rejected.connect(dialog.reject);layout.addWidget(buttons)
    if dialog.exec()==QDialog.DialogCode.Accepted:
        owner.physical_geometry.resize([s.value() for s in spins],owner.fan_sizes)
        owner.snap.setChecked(snap.isChecked());owner._physical_changed()
