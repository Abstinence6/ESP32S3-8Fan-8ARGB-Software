"""Qt painter-based physical case projections (no OpenGL dependency)."""
from __future__ import annotations
import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF, QPixmap, QLinearGradient, QBrush
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFormLayout,
    QComboBox, QSpinBox, QLabel, QDialog, QDialogButtonBox, QCheckBox, QSizePolicy, QPushButton)
try:
    from .case_geometry import (PLANES, PLANE_LABELS, VIEW_LABELS, VIEW_DIRECTIONS,
                                VIEW_AXES, FREE_MOUNTS, STRIP_LENGTH_MAX, STRIP_WIDTH,
                                STRIP_THICKNESS, box_edges, depth, hull, project)
    from .case_layout import FIRST_SPATIAL
    from .case_artwork import build_artwork, vertices, FACES, VINGA_ELEGANT_DIMENSIONS
except ImportError:
    from case_geometry import (PLANES, PLANE_LABELS, VIEW_LABELS, VIEW_DIRECTIONS,
                               VIEW_AXES, FREE_MOUNTS, STRIP_LENGTH_MAX, STRIP_WIDTH,
                                STRIP_THICKNESS, box_edges, depth, hull, project)
    from case_layout import FIRST_SPATIAL
    from case_artwork import build_artwork, vertices, FACES, VINGA_ELEGANT_DIMENSIONS

# Material colors are stable across views; only the theme and face lighting vary.
MATERIALS = {
    "frame": ("#465568","#8798aa"), "tray": ("#263544","#c4cfda"),
    "floor": ("#283848","#b6c4d2"), "panel": ("#596a7e","#96a8b9"),
    "vent": ("#4d6072","#95a6b7"), "board": ("#264b43","#6b9a85"),
    "metal": ("#8194a4","#9eaebc"), "port": ("#18232e","#586a7d"),
    "cpu": ("#bec9d1","#c6d2dc"), "heatsink": ("#637588","#a0aebd"),
    "slot": ("#151f29","#647789"), "ram": ("#435e76","#738da5"),
    "m2": ("#394c60","#8497ac"), "psu": ("#334152","#8293a7"),
    "gpu": ("#354252","#8797aa"), "gpu_top": ("#526578","#a1b1c0"),
}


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
        self._art_cache_key=None
        self._art_cache=None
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

    def _face(self,p,points,color,edge=None):
        p.setPen(QPen(QColor(edge),.55) if edge else Qt.PenStyle.NoPen)
        p.setBrush(color if isinstance(color,QColor) else QColor(color))
        p.drawPolygon(self._polygon(points))

    def _solid(self,p,points,basis,color,edge):
        """Shade oriented cuboids with the same projection as the hit geometry."""
        direction=VIEW_DIRECTIONS[self.mode]
        faces=[]
        for axis,sign,indices in FACES:
            normal=tuple(sign*v for v in basis[axis])
            if sum(a*b for a,b in zip(normal,direction))<=1e-6:continue
            # Keep face lighting dependent on world normal, not on screen rotation.
            shade=max(68,min(128,round(98+26*normal[2]-12*normal[0]-9*normal[1])))
            face=[points[i] for i in indices]
            faces.append((sum(depth(self.mode,q) for q in face)/4,face,shade))
        for _,face,shade in sorted(faces,key=lambda item:item[0]):
            self._face(p,face,QColor(color).lighter(shade),edge)

    def _artwork(self,p,model,dark,corners):
        """Cached cutaway shell and representative internals; no serial state."""
        cooler=any((self.owner.fan_installed_mask&(1<<(ch-1))) and
                   model.fan(ch)["plane"]=="cpu" for ch in range(1,9))
        dpr=self.devicePixelRatioF()
        key=(self.width(),self.height(),dpr,self.mode,dark,model.dimensions,cooler,
             self.owner.snap_enabled)
        if self._art_cache_key!=key or self._art_cache is None:
            pix=QPixmap(max(1,round(self.width()*dpr)),max(1,round(self.height()*dpr)))
            pix.setDevicePixelRatio(dpr);pix.fill(Qt.GlobalColor.transparent)
            a=QPainter(pix);a.setRenderHint(QPainter.RenderHint.Antialiasing)
            gradient=QLinearGradient(0,0,self.width(),self.height())
            gradient.setColorAt(0,QColor("#182330" if dark else "#f8fafc"))
            gradient.setColorAt(1,QColor("#0b1119" if dark else "#dce5ee"))
            a.fillRect(self.rect(),QBrush(gradient))
            a.setPen(Qt.PenStyle.NoPen)
            glass=QColor("#6988a5" if dark else "#97b3cb");glass.setAlpha(24)
            a.setBrush(glass);a.drawPolygon(self._outline(corners))
            shell,hardware=build_artwork(model.dimensions,cooler)
            identity=((1,0,0),(0,1,0),(0,0,1))
            def part_depth(part):
                return depth(self.mode,[(x+y)/2 for x,y in zip(part.low,part.high)])
            edge="#1e2935" if dark else "#718397"
            # Put the far panels first, then structural details and hardware.
            for parts in ([q for q in shell if q.role in ("tray","floor")],
                          [q for q in shell if q.role not in ("tray","floor")],
                          hardware):
                for part in sorted(parts,key=part_depth):
                    color=MATERIALS[part.role][0 if dark else 1]
                    self._solid(a,vertices(part),identity,color,edge)
            # Fine shell outline: retain the recognizable enclosure without
            # drawing an opaque glass panel over interactive fans.
            outline="#677b90" if dark else "#8394a5"
            for i,j in box_edges():
                self._line(a,self._point(corners[i]),self._point(corners[j]),outline,.75)
            if self.mode in ("iso","side"):
                font=QFont("Segoe UI");font.setPixelSize(9);font.setBold(True);a.setFont(font)
                a.setPen(QColor("#a5bbce" if dark else "#354b5f"))
                labels={"board":"mATX","psu":"PSU","gpu":"GPU","cpu":"CPU"}
                for part in hardware:
                    if part.role not in labels:continue
                    if part.role=="cpu" and cooler:continue
                    xyz=[(x+y)/2 for x,y in zip(part.low,part.high)]
                    xyz[1]=part.low[1]
                    pt=self._point(xyz)
                    a.drawText(QRectF(pt.x()-24,pt.y()-7,48,14),
                               Qt.AlignmentFlag.AlignCenter,labels[part.role])
            a.end()
            self._art_cache=pix;self._art_cache_key=key
        p.drawPixmap(0,0,self._art_cache)

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        model=self.geometry_model
        dark=self.owner.backdrop.dark
        text="#d6e2ee" if dark else "#35475d"
        corners=model.corners()
        self._fit(corners)
        self._artwork(p,model,dark,corners)
        d,w,h=model.dimensions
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
        self._solid(p,vertices,model.fan_basis(ch),"#344352" if dark else "#b7c4d1",edge)
        if chosen or not model.fits(vertices):
            p.setPen(QPen(QColor(edge),1.7));p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolygon(polygon)
        facing=model.fan_face_visible(ch,self.mode)
        if facing:
            def at(r,a):return model.ring_point(ch,self.mode,r,a)
            def ring(r,n=36):return self._polygon([at(r,i*math.tau/n) for i in range(n)])
            square=self._polygon([at(size/math.sqrt(2),math.pi/4+i*math.pi/2) for i in range(4)])
            p.setPen(QPen(QColor(edge),1.5 if chosen else .9))
            p.setBrush(QColor("#263341" if dark else "#dbe5ed"));p.drawPolygon(square)
            # Separate frame, rim, recessed rotor and nine curved blade profiles.
            p.setPen(QPen(QColor("#788b9e" if dark else "#8a9bab"),.8))
            p.setBrush(QColor("#16212c" if dark else "#a1b2c3"));p.drawPolygon(ring(size*.465,48))
            p.setPen(QPen(QColor("#53677d"),.6))
            p.setBrush(QColor("#0e1620" if dark else "#8e9eae"));p.drawPolygon(ring(size*.345,48))
            for i in range(9):
                a=i*math.tau/9
                shape=[(0.105,0.0),(0.19,-.06),(0.29,-.16),(0.335,-.13),
                       (0.332,.20),(0.29,.33),(0.21,.34),(0.12,.20)]
                p.setPen(QPen(QColor("#334456" if dark else "#697e92"),.55))
                p.setBrush(QColor("#8093a8" if dark else "#c1cfdb"))
                p.drawPolygon(self._polygon([at(size*r,a+theta) for r,theta in shape]))
                self._line(p,self._point(at(size*.17,a+.05)),self._point(at(size*.29,a+.18)),
                           "#a4b5c7" if dark else "#e3ebf2",.65)
            p.setPen(QPen(QColor("#6c8298"),.8))
            p.setBrush(QColor("#344658" if dark else "#91a4b7"));p.drawPolygon(ring(size*.115,24))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#5f7389" if dark else "#acbac7"));p.drawPolygon(ring(size*.072,20))
            # Four fastener recesses in the corners, scaled with the frame.
            for i in range(4):
                pt=self._point(at(size*.59,math.pi/4+i*math.pi/2))
                radius=max(1.2,min(3.5,size*self._scale*.027))
                p.setPen(QPen(QColor("#728598"),.75));p.setBrush(QColor("#141e29"))
                p.drawEllipse(pt,radius,radius)
                p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor("#8a9caf"))
                p.drawEllipse(pt,radius*.45,radius*.45)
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
                    q=self._point(at(size*.405,i*math.tau/n))
                    glow=QColor(color);glow.setAlpha(36)
                    p.setBrush(glow);p.drawEllipse(q,led_radius*1.65,led_radius*1.65)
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
        # Keep the rotor visible; place status at the lower edge when possible.
        y=polygon.boundingRect().bottom()-15 if facing else center.y()-8
        y=max(23,min(self.height()-42,y))
        rect=QRectF(max(2,min(self.width()-width-2,center.x()-width/2)),y,width,16)
        p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor("#111b27"))
        p.drawRoundedRect(rect,3,3);p.setPen(QColor("#f0f5fa"));p.drawText(rect,Qt.AlignmentFlag.AlignCenter,label)

    def _draw_strip(self,p,ch,dark):
        model=self.geometry_model;entry=model.strip(ch);fan=self.owner.fans[ch]
        vertices=model.strip_box(ch)
        polygon=self._outline(vertices);self._hits.append((ch,"strip",polygon))
        chosen=ch==self.owner.selected and self.owner.geometry_controls.object_kind=="strip"
        edge="#ef9b70" if not model.fits(vertices) else "#6bbdff" if chosen else fan.group_color or "#7b8da1"
        self._solid(p,vertices,model.strip_basis(ch),"#627b90" if dark else "#c9d5df",edge)
        if chosen or not model.fits(vertices):
            p.setPen(QPen(QColor(edge),1.6));p.setBrush(Qt.BrushStyle.NoBrush);p.drawPolygon(polygon)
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
    hint=QLabel("Введи виміряні внутрішні розміри. Шаблон Vinga Elegant використовує паспортні зовнішні габарити, лише як орієнтир для пропорцій. Збережені координати зміняться тільки після підтвердження нових розмірів.")
    hint.setWordWrap(True);layout.addWidget(hint)
    form=QFormLayout();spins=[]
    for name,value in zip(("X · глибина","Y · ширина","Z · висота"),owner.physical_geometry.dimensions):
        spin=QSpinBox();spin.setRange(160,1000);spin.setSuffix(" мм");spin.setValue(value)
        form.addRow(name,spin);spins.append(spin)
    layout.addLayout(form)
    preset=QPushButton("Vinga Elegant · 391 × 205 × 325 мм")
    preset.setAccessibleName("Заповнити габарити Vinga Elegant")
    preset.setToolTip("Паспортні зовнішні розміри: X=391, Y=205, Z=325 мм. Для точності заміни виміряними внутрішніми.")
    def fill_preset():
        for spin,value in zip(spins,VINGA_ELEGANT_DIMENSIONS):spin.setValue(value)
    preset.clicked.connect(fill_preset);layout.addWidget(preset)
    snap=QCheckBox("Сітка 10 мм при перетягуванні");snap.setChecked(owner.snap_enabled)
    layout.addWidget(snap)
    buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dialog.accept);buttons.rejected.connect(dialog.reject);layout.addWidget(buttons)
    if dialog.exec()==QDialog.DialogCode.Accepted:
        owner.physical_geometry.resize([s.value() for s in spins],owner.fan_sizes)
        owner.snap.setChecked(snap.isChecked());owner._physical_changed()
