"""Local 2.5D case geometry. X: rear -> front; Y: glass -> tray; Z: bottom -> top.

All physical coordinates are millimetres. Fan frames are 25 mm thick.
Case-mounted fans are axis-aligned; CPU/free fans and ARGB bars have XYZ rotation.
This is independent of the legacy ESP32 XY effect coordinates.
"""
from __future__ import annotations
import json
import math

try:
    from .case_artwork import reference_cpu_center
except ImportError:
    from case_artwork import reference_cpu_center

KEY = "caseGeometryV1"
DEFAULT_DIMENSIONS = (450, 210, 450)
PLANES = {"front": (0, 1), "rear": (0, -1), "top": (2, 1), "bottom": (2, -1),
          "side": (1, -1), "tray": (1, 1)}
PLANE_LABELS = {"front": "Перед", "rear": "Зад", "top": "Верх", "bottom": "Низ",
                "side": "Бічна панель", "tray": "Панель за платою",
                "cpu": "Кулер CPU", "free": "Вільне розміщення"}
FREE_MOUNTS = ("cpu", "free")
STRIP_LENGTH_MAX = 1000
STRIP_WIDTH = 12
STRIP_THICKNESS = 5
DEFAULT_STRIP_SIZE = (200, STRIP_WIDTH, STRIP_THICKNESS)
# Validate legacy v2 records before normalizing their cross-section.
STRIP_LIMITS = (STRIP_LENGTH_MAX, 1000, 100)
VIEWS = ("iso", "side", "front", "top")
VIEW_LABELS = {"iso": "Ізометрія", "side": "Збоку", "front": "Спереду", "top": "Зверху"}
VIEW_DIRECTIONS = {"iso": (1, -1, 1), "side": (0, -1, 0), "front": (1, 0, 0), "top": (0, 0, 1)}
VIEW_AXES = {"side": (0, 2, -1), "front": (1, 2, -1), "top": (0, 1, 1)}
THICKNESS = 25
# The firmware accepts only these unchanged XY coordinates.
XY_MIN, XY_MAX_X, XY_MAX_Y = 40, 515, 453


def _clamp(value, lo, hi):
    return max(lo, min(hi, round(value)))


def _dimensions(values):
    if not isinstance(values, (tuple, list)) or len(values) != 3 or any(
            type(v) is not int or not 160 <= v <= 1000 for v in values):
        raise ValueError("Invalid case dimensions")
    return tuple(values)


def _vector(values, low, high):
    if (not isinstance(values,(tuple,list)) or len(values)!=3 or
            any(type(v) is not int or not low<=v<=high for v in values)):
        raise ValueError("Invalid three-axis value")
    return list(values)


def _strip_size(values):
    values=_vector(values,1,STRIP_LENGTH_MAX)
    if any(v>hi for v,hi in zip(values,STRIP_LIMITS)):
        raise ValueError("Invalid ARGB bar dimensions")
    # Keep the existing record format for backups and migration. All bars
    # share one physical cross-section; the only variable size is length.
    return [values[0],STRIP_WIDTH,STRIP_THICKNESS]


def rotate_vector(vector, angles):
    """Extrinsic rotations around global X, then Y, then Z."""
    x,y,z=vector
    a,b,c=(math.radians(v) for v in angles)
    y,z=y*math.cos(a)-z*math.sin(a),y*math.sin(a)+z*math.cos(a)
    x,z=x*math.cos(b)+z*math.sin(b),-x*math.sin(b)+z*math.cos(b)
    return (x*math.cos(c)-y*math.sin(c),x*math.sin(c)+y*math.cos(c),z)


def oriented_box(center,basis,half):
    return [tuple(center[i]+sum(basis[j][i]*half[j]*(1 if bits&(1<<j) else -1)
                                for j in range(3)) for i in range(3)) for bits in range(8)]


def _dot(a,b):
    return sum(x*y for x,y in zip(a,b))


def project(view, xyz):
    x, y, z = xyz
    if view == "iso":
        return ((x+y)*math.sqrt(3)/2, (x-y)/2-z)
    u, v, sign = VIEW_AXES[view]
    return xyz[u], xyz[v]*sign


def depth(view, xyz):
    return sum(a*b for a,b in zip(VIEW_DIRECTIONS[view], xyz))


def box_vertices(center, half):
    return [tuple(center[i]+(half[i] if bits & (1<<i) else -half[i]) for i in range(3))
            for bits in range(8)]


def box_edges():
    return [(i, i^(1<<axis)) for i in range(8) for axis in range(3) if not i&(1<<axis)]


def hull(points):
    """Convex outline of projected box; deterministic even for edge-on faces."""
    points=sorted(set(points))
    if len(points)<=2:return points
    def cross(a,b,c):return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
    def half(seq):
        result=[]
        for p in seq:
            while len(result)>=2 and cross(result[-2],result[-1],p)<=0:result.pop()
            result.append(p)
        return result
    return half(points)[:-1]+half(reversed(points))[:-1]


class CaseGeometry:
    def __init__(self, dimensions, placements, sizes, strips=None):
        self.dimensions=_dimensions(dimensions)
        if len(placements)!=8 or len(sizes)!=8:raise ValueError("Expected eight fans")
        self.placements=[]
        for entry,size in zip(placements,sizes):
            if not isinstance(entry,dict):raise ValueError("Invalid fan placement")
            plane=entry["plane"];xyz=_vector(entry["xyz"],-10000,10000);airflow=entry["airflow"]
            rotation=_vector(entry.get("rotation",[0,0,0]),0,359)
            if plane not in PLANE_LABELS or airflow not in ("in","out"):
                raise ValueError("Invalid fan placement")
            self.placements.append(dict(plane=plane,xyz=xyz,airflow=airflow,rotation=rotation))
            self.move(len(self.placements),xyz,size)
        self.strips=[None]*8
        if strips is not None:
            if not isinstance(strips,list) or len(strips)!=8:raise ValueError("Invalid ARGB bars")
            for ch,entry in enumerate(strips,1):
                if entry is None:continue
                if not isinstance(entry,dict):raise ValueError("Invalid ARGB bar")
                self.strips[ch-1]=dict(xyz=_vector(entry["xyz"],-10000,10000),
                    size=_strip_size(entry["size"]),rotation=_vector(entry["rotation"],0,359))
                self.move_strip(ch,self.strips[ch-1]["xyz"])

    @classmethod
    def loads(cls, raw, sizes):
        data=json.loads(raw)
        if not isinstance(data,dict) or type(data.get("version")) is not int or data["version"] not in (1,2):
            raise ValueError("Unsupported case geometry")
        try:
            strips=data["strips"] if data["version"]==2 else None
            if data["version"]==2 and not isinstance(strips,list):raise ValueError("Invalid ARGB bars")
            return cls(data["dimensions"],data["fans"],sizes,strips)
        except (TypeError, KeyError, IndexError) as exc:
            raise ValueError("Invalid case geometry") from exc

    @classmethod
    def load(cls, raw, legacy, sizes):
        if raw:
            try:
                return cls.loads(raw,sizes)
            except (TypeError, ValueError, KeyError, AttributeError, IndexError):
                pass
        # Infer mounts once, from the old side view; existing XY is never modified.
        d,w,h=DEFAULT_DIMENSIONS
        placements=[]
        for x,y,_ in legacy:
            distances={"top":y-XY_MIN,"bottom":XY_MAX_Y-y,
                       "rear":x-XY_MIN,"front":XY_MAX_X-x}
            plane=min(distances,key=distances.get)
            if distances[plane]>40:plane="side"
            xyz=[round((x-XY_MIN)*d/(XY_MAX_X-XY_MIN)),w//2,
                 round((XY_MAX_Y-y)*h/(XY_MAX_Y-XY_MIN))]
            placements.append(dict(plane=plane,xyz=xyz,airflow="in" if plane in ("front","bottom","side") else "out"))
        return cls(DEFAULT_DIMENSIONS,placements,sizes)

    def dumps(self):
        return json.dumps(dict(version=2,dimensions=list(self.dimensions),fans=self.placements,strips=self.strips),separators=(",",":"))

    def fan(self,ch):
        if not 1<=ch<=8:raise ValueError("Invalid channel")
        return self.placements[ch-1]

    def _fit_center(self,xyz,basis,half):
        # Oversized objects retain real dimensions; center along any impossible
        # axis and allow the canvas to report the resulting overhang.
        out=[]
        for i,d in enumerate(self.dimensions):
            extent=math.ceil(sum(abs(basis[j][i])*half[j] for j in range(3))-1e-9)
            out.append(_clamp(xyz[i],extent,d-extent) if 2*extent<=d else d//2)
        return out

    def fan_basis(self,ch):
        entry=self.fan(ch);plane=entry["plane"]
        if plane in FREE_MOUNTS:
            return tuple(rotate_vector(v,entry["rotation"]) for v in ((1,0,0),(0,0,1),(0,-1,0)))
        axis,sign=PLANES[plane]
        u,v=((1,2) if axis==0 else (0,2) if axis==1 else (0,1))
        return tuple(tuple(m if i==a else 0 for i in range(3)) for a,m in ((u,1),(v,1),(axis,sign)))

    def move(self,ch,xyz,size):
        entry=self.fan(ch)
        pos=self._fit_center(xyz,self.fan_basis(ch),(size/2,size/2,THICKNESS/2))
        if entry["plane"] in PLANES:
            axis,sign=PLANES[entry["plane"]]
            pos[axis]=math.ceil(THICKNESS/2) if sign<0 else self.dimensions[axis]-math.ceil(THICKNESS/2)
        entry["xyz"]=pos
        return tuple(pos)

    def cpu_center(self):
        return reference_cpu_center(self.dimensions)

    def mount(self,ch,plane,size):
        if plane not in PLANE_LABELS:raise ValueError("Invalid mount")
        entry=self.fan(ch);old=entry["plane"];entry["plane"]=plane
        xyz=entry["xyz"]
        if plane=="cpu" and old!="cpu":
            x,y,z=self.cpu_center()
            xyz=[x,y-75,z]
            entry["rotation"]=[0,0,90]
        elif plane=="free" and old in PLANES:
            axis,sign=PLANES[old]
            # Preserve the old normal when freeing a case-mounted fan.
            entry["rotation"]={(0,1):[0,0,90],(0,-1):[0,0,270],
                               (1,-1):[0,0,0],(1,1):[0,0,180],
                               (2,1):[270,0,0],(2,-1):[90,0,0]}[(axis,sign)]
        return self.move(ch,xyz,size)

    def rotate_fan(self,ch,angles,size):
        entry=self.fan(ch)
        if entry["plane"] not in FREE_MOUNTS:raise ValueError("Select CPU or free mount")
        entry["rotation"]=_vector(angles,0,359)
        return self.move(ch,entry["xyz"],size)

    def strip(self,ch):
        self.fan(ch)
        return self.strips[ch-1]

    def set_strip(self,ch,enabled):
        self.fan(ch)
        if enabled and self.strip(ch) is None:
            d,w,h=self.dimensions
            self.strips[ch-1]=dict(xyz=[d//2,15,15],size=list(DEFAULT_STRIP_SIZE),rotation=[0,0,0])
            self.move_strip(ch,self.strip(ch)["xyz"])
        elif not enabled:
            self.strips[ch-1]=None

    def strip_basis(self,ch):
        entry=self.strip(ch)
        if entry is None:raise ValueError("No ARGB bar on this channel")
        return tuple(rotate_vector(v,entry["rotation"]) for v in ((1,0,0),(0,1,0),(0,0,1)))

    def move_strip(self,ch,xyz):
        entry=self.strip(ch)
        if entry is None:raise ValueError("No ARGB bar on this channel")
        entry["xyz"]=self._fit_center(xyz,self.strip_basis(ch),[v/2 for v in entry["size"]])
        return tuple(entry["xyz"])

    def configure_strip(self,ch,size,angles):
        entry=self.strip(ch)
        if entry is None:raise ValueError("No ARGB bar on this channel")
        size=_strip_size(size);angles=_vector(angles,0,359)
        entry.update(size=size,rotation=angles)
        return self.move_strip(ch,entry["xyz"])

    def strip_box(self,ch):
        entry=self.strip(ch)
        return oriented_box(entry["xyz"],self.strip_basis(ch),[v/2 for v in entry["size"]])

    def strip_point(self,ch,view,fraction):
        entry=self.strip(ch);u,_,n=self.strip_basis(ch)
        x=(max(0.,min(1.,fraction))-.5)*entry["size"][0]*.94
        face=math.copysign(entry["size"][2]/2,_dot(n,VIEW_DIRECTIONS[view]))
        return tuple(v+a*x+b*face for v,a,b in zip(entry["xyz"],u,n))

    def argb_center(self,ch):
        return (self.strip(ch) or self.fan(ch))["xyz"]

    def fits(self,vertices):
        return all(-1e-6<=v<=d+1e-6 for p in vertices for v,d in zip(p,self.dimensions))

    def airflow(self,ch,direction):
        if direction not in ("in","out"):raise ValueError("Invalid airflow")
        self.fan(ch)["airflow"]=direction

    def resize(self,dimensions,sizes):
        dims=_dimensions(dimensions);old=self.dimensions
        self.dimensions=dims
        for ch,size in enumerate(sizes,1):
            self.move(ch,[v*d/o for v,d,o in zip(self.fan(ch)["xyz"],dims,old)],size)
            if self.strip(ch):
                self.move_strip(ch,[v*d/o for v,d,o in zip(self.strip(ch)["xyz"],dims,old)])

    def drag(self,ch,view,origin,du,dv,size,snap=False,*,target="fan"):
        if target not in ("fan","strip"):raise ValueError("Invalid object")
        entry=self.fan(ch) if target=="fan" else self.strip(ch)
        if entry is None:raise ValueError("No ARGB bar on this channel")
        if view not in VIEW_AXES:return tuple(entry["xyz"])
        u,v,sign=VIEW_AXES[view]
        xyz=list(origin);xyz[u]+=du;xyz[v]+=sign*dv
        if snap:
            xyz[u]=round(xyz[u]/10)*10;xyz[v]=round(xyz[v]/10)*10
        return self.move(ch,xyz,size) if target=="fan" else self.move_strip(ch,xyz)

    def corners(self):
        half=tuple(v/2 for v in self.dimensions)
        return box_vertices(half,half)

    def fan_box(self,ch,size):
        return oriented_box(self.fan(ch)["xyz"],self.fan_basis(ch),(size/2,size/2,THICKNESS/2))

    def ring_point(self,ch,view,radius,angle):
        entry=self.fan(ch);u,v,n=self.fan_basis(ch)
        face=math.copysign(THICKNESS/2,_dot(n,VIEW_DIRECTIONS[view]))
        return tuple(c+a*radius*math.sin(angle)+b*radius*math.cos(angle)+t*face
                     for c,a,b,t in zip(entry["xyz"],u,v,n))

    def fan_face_visible(self,ch,view):
        return abs(_dot(self.fan_basis(ch)[2],VIEW_DIRECTIONS[view]))>1e-6

    def air_vector(self,ch):
        sign=1 if self.fan(ch)["airflow"]=="out" else -1
        return [v*sign for v in self.fan_basis(ch)[2]]

    def legacy_xy(self,ch):
        x,_,z=self.argb_center(ch);d,_,h=self.dimensions
        return [_clamp(XY_MIN+x*(XY_MAX_X-XY_MIN)/d,XY_MIN,XY_MAX_X),
                _clamp(XY_MAX_Y-z*(XY_MAX_Y-XY_MIN)/h,XY_MIN,XY_MAX_Y)]
