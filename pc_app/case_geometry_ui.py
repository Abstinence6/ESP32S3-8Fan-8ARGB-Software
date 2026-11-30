"""Qt painter-based physical case projections (no OpenGL dependency)."""
from __future__ import annotations
import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFormLayout,
    QComboBox, QSpinBox, QLabel, QDialog, QDialogButtonBox, QCheckBox, QSizePolicy)
try:
    from .case_geometry import (PLANES, PLANE_LABELS, VIEW_LABELS, VIEW_DIRECTIONS,
                                VIEW_AXES, FREE_MOUNTS, STRIP_LENGTH_MAX, STRIP_WIDTH,
                                STRIP_THICKNESS, box_edges, depth, hull, project)
    from .case_layout import FIRST_SPATIAL
except ImportError:
    from case_geometry import (PLANES, PLANE_LABELS, VIEW_LABELS, VIEW_DIRECTIONS,
                               VIEW_AXES, FREE_MOUNTS, STRIP_LENGTH_MAX, STRIP_WIDTH,
                                STRIP_THICKNESS, box_edges, depth, hull, project)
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
        self.setToolTip("Вибери вентилятор або планку. Ізометрія для огляду; координати редагуються в інших видах."
                        if mode=="iso" else "Перетягни вентилятор або планку. Настінні вентилятори обмежені площиною кріплення.")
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
            x,y,z=model.cpu_center()
            socket=[(x+dx,y-1,z+dz) for dx,dz in ((-22,-22),(22,-22),(22,22),(-22,22))]
            p.setPen(QPen(QColor("#99b7c5"),1.1));p.setBrush(QColor("#597785"))
            p.drawPolygon(self._polygon(socket))
            if self.mode in ("side","iso"):
                pt=self._point((x,y-1,z));p.setPen(QColor(text))
                p.drawText(QRectF(pt.x()-22,pt.y()-8,44,16),Qt.AlignmentFlag.AlignCenter,"CPU")
        objects=[]
        for ch in range(1,9):
            bit=1<<(ch-1)
            fan_present=bool(self.owner.fan_installed_mask&bit)
            argb_present=bool(self.owner.installed_mask&bit)
            separate=argb_present and model.strip(ch) is not None
            if fan_present or (argb_present and not separate):
                objects.append((ch,"fan",model.fan(ch)["xyz"]))
            if separate:objects.append((ch,"strip",model.strip(ch)["xyz"]))
        objects.sort(key=lambda obj:depth(self.mode,obj[2]))
        channels=[ch for ch in range(1,9) if self.owner.installed_mask&(1<<(ch-1))]
        # Wiring order is a schematic route, not an assertion about cable lengths.
        ordered=sorted((ch for ch in channels if self.owner.fans[ch].order_index),
                       key=lambda ch:self.owner.fans[ch].order_index)
        if self.owner.group_editor_active and self.owner._current()["layout"]<FIRST_SPATIAL:
            for a,b in zip(ordered,ordered[1:]):
                pa,pb=self._point(model.argb_center(a)),self._point(model.argb_center(b))
                dx,dy=pb.x()-pa.x(),pb.y()-pa.y()
                dist=math.hypot(dx,dy)
                if dist<20:continue
                inset=min(dist*.25,24)
                q=QPointF(pb.x()-dx*inset/dist,pb.y()-dy*inset/dist)
                self._arrow(p,pa,q,"#78baff",True)
        self._hits=[]
        for ch,kind,_ in objects:
            if kind=="fan":self._draw_fan(p,ch,dark)
            else:self._draw_strip(p,ch,dark)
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
        separate=bool(self.owner.installed_mask&(1<<(ch-1)) and model.strip(ch))
        vertices=model.fan_box(ch,size)
        polygon=self._outline(vertices);self._hits.append((ch,"fan",polygon))
        chosen=ch==self.owner.selected and self.owner.geometry_controls.object_kind=="fan"
        edge="#ef9b70" if not model.fits(vertices) else "#6bbdff" if chosen else (fan.group_color if not separate else None) or ("#7b8da1" if dark else "#65798e")
        p.setPen(QPen(QColor(edge),2.0 if chosen else 1.0))
        p.setBrush(QColor("#263444" if dark else "#c4d0de"));p.drawPolygon(polygon)
        facing=model.fan_face_visible(ch,self.mode)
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
            if self.owner.installed_mask&(1<<(ch-1)) and not separate:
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
        label=("CPU " if entry["plane"]=="cpu" else "")+f"{ch:02d}"
        if fan.order_index and not separate:label+=f" · {fan.order_index}"
        if self.owner.fan_installed_mask&(1<<(ch-1)):
            label+=" IN" if entry["airflow"]=="in" else " OUT"
        font=QFont("Segoe UI");font.setPixelSize(10);font.setBold(chosen);p.setFont(font)
        width=max(32,len(label)*6+8)
        rect=QRectF(center.x()-width/2,center.y()-8,width,16)
        p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor("#111b27"))
        p.drawRoundedRect(rect,3,3);p.setPen(QColor("#f0f5fa"));p.drawText(rect,Qt.AlignmentFlag.AlignCenter,label)

    def _draw_strip(self,p,ch,dark):
        model=self.geometry_model;entry=model.strip(ch);fan=self.owner.fans[ch]
        vertices=model.strip_box(ch)
        polygon=self._outline(vertices);self._hits.append((ch,"strip",polygon))
        chosen=ch==self.owner.selected and self.owner.geometry_controls.object_kind=="strip"
        edge="#ef9b70" if not model.fits(vertices) else "#6bbdff" if chosen else fan.group_color or "#7b8da1"
        p.setPen(QPen(QColor(edge),2.0 if chosen else 1.0))
        p.setBrush(QColor("#273646" if dark else "#d6e0eb"));p.drawPolygon(polygon)
        counts=self.owner.controller.led_counts
        count=max(1,min(170,int(counts[ch-1] if counts and len(counts)==8 else 24)))
        n=min(64,count)
        a,b=(self._point(model.strip_point(ch,self.mode,t)) for t in (0,1))
        spacing=math.hypot(a.x()-b.x(),a.y()-b.y())/max(1,n-1)
        radius=max(1.1,min(3.5,entry["size"][1]*self._scale*.32,spacing*.42 if n>1 else 3.5))
        identifying=self.owner._identify_channel==ch and self.owner._identify_started is not None
        colors=fan.preview
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(n):
            if identifying and self.owner._identify_mode=="calibration":
                color=QColor("#ffffff" if i==0 and self.owner._identify_on else "#141d28")
            elif identifying and self.owner._identify_mode=="blink":
                color=QColor("#ffffff" if self.owner._identify_on else "#141d28")
            else:
                color=QColor(*colors[int(i*len(colors)/n)]) if colors else QColor("#526b83")
            fraction=(i/(n-1)) if n>1 else .5
            q=self._point(model.strip_point(ch,self.mode,fraction))
            p.setBrush(color);p.drawEllipse(q,radius,radius)
        # DIN marker is the physical first end; it is independent of firmware reverse.
        p.setPen(QPen(QColor("#54cfbc"),1.1));p.setBrush(Qt.BrushStyle.NoBrush)
        marker=self._point(model.strip_point(ch,self.mode,.5)) if n==1 else a
        p.drawEllipse(marker,max(radius+2,4),max(radius+2,4))
        center=self._point(entry["xyz"])
        label=f"ARGB {ch:02d}"+(f" · {fan.order_index}" if fan.order_index else "")
        font=QFont("Segoe UI");font.setPixelSize(10);font.setBold(chosen);p.setFont(font)
        width=len(label)*6+10
        rect=QRectF(center.x()-width/2,polygon.boundingRect().bottom()+3,width,16)
        p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor("#111b27"))
        p.drawRoundedRect(rect,3,3);p.setPen(QColor("#f0f5fa"));p.drawText(rect,Qt.AlignmentFlag.AlignCenter,label)

    def mousePressEvent(self,event):
        if event.button()!=Qt.MouseButton.LeftButton:return super().mousePressEvent(event)
        for ch,kind,polygon in reversed(self._hits):
            hit=polygon.containsPoint(event.position(),Qt.FillRule.OddEvenFill)
            # Make thin bars and edge-on faces selectable without changing their geometry.
            rect=polygon.boundingRect()
            if min(rect.width(),rect.height())<8:
                hit=hit or rect.adjusted(-4,-4,4,4).contains(event.position())
            if hit:
                self.owner.select_fan(ch)
                self.owner.geometry_controls.select_object(kind)
                if self.mode in VIEW_AXES:
                    entry=self.geometry_model.fan(ch) if kind=="fan" else self.geometry_model.strip(ch)
                    self._drag=(ch,kind,event.position(),tuple(entry["xyz"]))
                event.accept();return
        super().mousePressEvent(event)

    def mouseMoveEvent(self,event):
        if self._drag is None or not event.buttons()&Qt.MouseButton.LeftButton:
            return super().mouseMoveEvent(event)
        ch,kind,start,origin=self._drag
        delta=event.position()-start
        self.geometry_model.drag(ch,self.mode,origin,delta.x()/self._scale,delta.y()/self._scale,
                                 self.owner.fan_sizes[ch-1],self.owner.snap_enabled,target=kind)
        self.owner._physical_changed(save=False)
        event.accept()

    def mouseReleaseEvent(self,event):
        if self._drag is not None and event.button()==Qt.MouseButton.LeftButton:
            self._drag=None;self.owner._physical_changed();event.accept();return
        super().mouseReleaseEvent(event)


class CasePlacementControls(QWidget):
    """Edit independent fan and ARGB geometry without changing hardware settings."""
    def __init__(self,owner):
        super().__init__()
        self.owner=owner;self._selected=None;self._loading=True;self.object_kind="fan"
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0);layout.setSpacing(5)
        self.argb_row=QWidget();row=QHBoxLayout(self.argb_row);row.setContentsMargins(0,0,0,0);row.addWidget(QLabel("Тип ARGB"))
        self.argb_kind=QComboBox();self.argb_kind.setAccessibleName("Фізичний тип ARGB")
        self.argb_kind.addItem("Кільце / FAN","ring");self.argb_kind.addItem("Окрема планка","strip")
        row.addWidget(self.argb_kind,1);layout.addWidget(self.argb_row)
        self.target_row=QWidget();row=QHBoxLayout(self.target_row);row.setContentsMargins(0,0,0,0);row.addWidget(QLabel("Об'єкт"))
        self.target=QComboBox();self.target.setAccessibleName("Об'єкт для розміщення")
        row.addWidget(self.target,1);layout.addWidget(self.target_row)
        self.mount_row=QWidget();row=QHBoxLayout(self.mount_row);row.setContentsMargins(0,0,0,0)
        row.addWidget(QLabel("Кріплення"))
        self.plane=QComboBox();self.plane.setAccessibleName("Площина кріплення вентилятора")
        for key,label in PLANE_LABELS.items():self.plane.addItem(label,key)
        row.addWidget(self.plane,1);layout.addWidget(self.mount_row)
        self.coords=self._fields(layout,("X","Y","Z"),(1000,)*3,0," мм","Координата",self._coordinates_changed)
        self.rotation_row=QWidget();rotation_layout=QVBoxLayout(self.rotation_row)
        rotation_layout.setContentsMargins(0,0,0,0);rotation_layout.setSpacing(3)
        rotation_layout.addWidget(QLabel("Поворот об'єкта навколо осей"))
        self.rotation=self._fields(rotation_layout,("X","Y","Z"),(359,)*3,0,"°","Поворот",self._rotation_changed)
        for spin in self.rotation:spin.setWrapping(True)
        layout.addWidget(self.rotation_row)
        self.size_row=QWidget();size_layout=QVBoxLayout(self.size_row)
        size_layout.setContentsMargins(0,0,0,0);size_layout.setSpacing(3)
        length_row=QHBoxLayout();length_row.addWidget(QLabel("Довжина планки"))
        self.strip_length=QSpinBox()
        self.strip_length.setRange(1,STRIP_LENGTH_MAX)
        self.strip_length.setSuffix(" мм")
        self.strip_length.setAccessibleName("Довжина планки ARGB")
        self.strip_length.setKeyboardTracking(False)
        self.strip_length.editingFinished.connect(self._size_changed)
        length_row.addWidget(self.strip_length,1);size_layout.addLayout(length_row)
        cross_section=QLabel(f"Однакова ширина {STRIP_WIDTH} мм · товщина {STRIP_THICKNESS} мм")
        cross_section.setWordWrap(True);cross_section.setProperty("role","minor")
        size_layout.addWidget(cross_section)
        layout.addWidget(self.size_row)
        self.air_row=QWidget();row=QHBoxLayout(self.air_row);row.setContentsMargins(0,0,0,0)
        row.addWidget(QLabel("Потік"))
        self.air=QComboBox();self.air.setAccessibleName("Напрям потоку вентилятора")
        self.air.addItem("Вдув","in");self.air.addItem("Видув","out")
        row.addWidget(self.air,1);layout.addWidget(self.air_row)
        self.note=QLabel("");self.note.setWordWrap(True);self.note.setProperty("role","minor")
        layout.addWidget(self.note)
        self.argb_kind.currentIndexChanged.connect(self._argb_changed)
        self.target.currentIndexChanged.connect(self._target_changed)
        self.plane.currentIndexChanged.connect(self._mount_changed)
        self.air.currentIndexChanged.connect(self._air_changed)
        self._loading=False

    @staticmethod
    def _fields(layout,names,maxima,minimum,suffix,label,callback):
        row=QHBoxLayout();spins=[]
        for name,maximum in zip(names,maxima):
            spin=QSpinBox();spin.setRange(minimum,maximum);spin.setSuffix(suffix)
            spin.setAccessibleName(label+" "+name);spin.setKeyboardTracking(False)
            row.addWidget(QLabel(name));row.addWidget(spin,1);spins.append(spin)
            spin.editingFinished.connect(callback)
        layout.addLayout(row)
        return spins

    def select_object(self,kind):
        if kind not in ("fan","strip"):return
        self.object_kind=kind
        self.refresh(force=True)
        self.owner.physical_canvas.update()

    def refresh(self,force=False):
        ch=self.owner.selected;bit=1<<(ch-1)
        fan_present=bool(self.owner.fan_installed_mask&bit)
        argb_present=bool(self.owner.installed_mask&bit)
        model=self.owner.physical_geometry
        separate=argb_present and model.strip(ch) is not None
        kinds=(["fan"] if fan_present or (argb_present and not separate) else [])+(["strip"] if separate else [])
        signature=(ch,fan_present,argb_present,separate)
        self.setEnabled(bool(kinds))
        if not force and signature==self._selected:return
        if self._selected is None or ch!=self._selected[0]:
            self.object_kind="fan" if "fan" in kinds else "strip"
        if self.object_kind not in kinds:self.object_kind=kinds[0] if kinds else "fan"
        self._selected=signature
        is_strip=self.object_kind=="strip"
        entry=model.strip(ch) if is_strip else model.fan(ch)
        free=is_strip or entry["plane"] in FREE_MOUNTS
        fixed=None if free else PLANES[entry["plane"]][0]
        self._loading=True
        try:
            self.argb_row.setVisible(argb_present)
            self.target_row.setVisible(len(kinds)>1)
            self.argb_kind.setEnabled(argb_present)
            self.argb_kind.setCurrentIndex(self.argb_kind.findData("strip" if separate else "ring"))
            self.target.clear()
            for kind in kinds:self.target.addItem("FAN / кільце" if kind=="fan" else "Планка ARGB",kind)
            self.target.setCurrentIndex(self.target.findData(self.object_kind))
            self.mount_row.setVisible(not is_strip)
            self.air_row.setVisible(not is_strip and fan_present)
            self.rotation_row.setVisible(free)
            self.size_row.setVisible(is_strip)
            if not is_strip:
                self.plane.setCurrentIndex(self.plane.findData(entry["plane"]))
                self.air.setCurrentIndex(self.air.findData(entry["airflow"]))
            for i,spin in enumerate(self.coords):
                spin.setRange(0,model.dimensions[i]);spin.setValue(entry["xyz"][i])
                spin.setEnabled(i!=fixed)
            for spin,value in zip(self.rotation,entry["rotation"]):spin.setValue(value)
            if is_strip:
                self.strip_length.setValue(entry["size"][0])
                vertices=model.strip_box(ch)
                detail="DIN — зелена позначка. Кількість LED береться з каналу ARGB."
            else:
                vertices=model.fan_box(ch,self.owner.fan_sizes[ch-1])
                detail=("Вільна позиція · XYZ-поворот не змінює кут першого LED." if free else
                        "Координата нормалі зафіксована на панелі.")
            if not model.fits(vertices):detail="Об'єкт не вміщується в корпус за цими розмірами/кутами. "+detail
            self.note.setText(detail)
        finally:self._loading=False

    def _argb_changed(self):
        if self._loading or self.owner.loading:return
        ch=self.owner.selected
        if not self.owner.installed_mask&(1<<(ch-1)):return
        enabled=self.argb_kind.currentData()=="strip"
        self.owner.physical_geometry.set_strip(ch,enabled)
        self.object_kind="strip" if enabled else "fan"
        self.owner._physical_changed()

    def _target_changed(self):
        if self._loading or self.owner.loading:return
        self.select_object(self.target.currentData())

    def _mount_changed(self):
        if self._loading or self.owner.loading or self.object_kind!="fan":return
        ch=self.owner.selected
        self.owner.physical_geometry.mount(ch,self.plane.currentData(),self.owner.fan_sizes[ch-1])
        self.owner._physical_changed()

    def _coordinates_changed(self):
        if self._loading or self.owner.loading:return
        ch=self.owner.selected;xyz=[s.value() for s in self.coords]
        if self.object_kind=="strip":self.owner.physical_geometry.move_strip(ch,xyz)
        else:self.owner.physical_geometry.move(ch,xyz,self.owner.fan_sizes[ch-1])
        self.owner._physical_changed()

    def _rotation_changed(self):
        if self._loading or self.owner.loading:return
        ch=self.owner.selected;model=self.owner.physical_geometry
        angles=[s.value() for s in self.rotation]
        if self.object_kind=="strip":
            model.configure_strip(ch,model.strip(ch)["size"],angles)
        elif model.fan(ch)["plane"] in FREE_MOUNTS:
            model.rotate_fan(ch,angles,self.owner.fan_sizes[ch-1])
        else:return
        self.owner._physical_changed()

    def _size_changed(self):
        if self._loading or self.owner.loading or self.object_kind!="strip":return
        ch=self.owner.selected;model=self.owner.physical_geometry
        model.configure_strip(ch,[self.strip_length.value(),STRIP_WIDTH,STRIP_THICKNESS],model.strip(ch)["rotation"])
        self.owner._physical_changed()

    def _air_changed(self):
        if self._loading or self.owner.loading or self.object_kind!="fan":return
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
