"""Local 2.5D case geometry. X: rear -> front; Y: glass -> tray; Z: bottom -> top.

All physical coordinates are millimetres. Mounts are axis-aligned, 25 mm thick.
This is independent of the legacy ESP32 XY effect coordinates.
"""
from __future__ import annotations
import json
import math

KEY = "caseGeometryV1"
DEFAULT_DIMENSIONS = (450, 210, 450)
PLANES = {"front": (0, 1), "rear": (0, -1), "top": (2, 1), "bottom": (2, -1),
          "side": (1, -1), "tray": (1, 1)}
PLANE_LABELS = {"front": "Перед", "rear": "Зад", "top": "Верх", "bottom": "Низ",
                "side": "Бічна панель", "tray": "Панель за платою"}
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
    def __init__(self, dimensions, placements, sizes):
        self.dimensions=_dimensions(dimensions)
        if len(placements)!=8 or len(sizes)!=8:raise ValueError("Expected eight fans")
        self.placements=[]
        for entry,size in zip(placements,sizes):
            plane=entry["plane"];xyz=entry["xyz"];airflow=entry["airflow"]
            if plane not in PLANES or airflow not in ("in", "out") or not isinstance(xyz,list) or len(xyz)!=3 or any(type(v) is not int for v in xyz):
                raise ValueError("Invalid fan placement")
            self.placements.append(dict(plane=plane,xyz=list(xyz),airflow=airflow))
            self.move(len(self.placements),xyz,size)

    @classmethod
    def loads(cls, raw, sizes):
        data=json.loads(raw)
        if not isinstance(data,dict) or data.get("version")!=1:raise ValueError("Unsupported case geometry")
        try:
            return cls(data["dimensions"],data["fans"],sizes)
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
        return json.dumps(dict(version=1,dimensions=list(self.dimensions),fans=self.placements),separators=(",",":"))

    def fan(self,ch):
        if not 1<=ch<=8:raise ValueError("Invalid channel")
        return self.placements[ch-1]

    def move(self,ch,xyz,size):
        entry=self.fan(ch);axis,sign=PLANES[entry["plane"]]
        half=math.ceil(size/2)
        pos=[_clamp(v,half,self.dimensions[i]-half) for i,v in enumerate(xyz)]
        pos[axis]=math.ceil(THICKNESS/2) if sign<0 else self.dimensions[axis]-math.ceil(THICKNESS/2)
        entry["xyz"]=pos
        return tuple(pos)

    def mount(self,ch,plane,size):
        if plane not in PLANES:raise ValueError("Invalid mount")
        entry=self.fan(ch);entry["plane"]=plane
        return self.move(ch,entry["xyz"],size)

    def airflow(self,ch,direction):
        if direction not in ("in","out"):raise ValueError("Invalid airflow")
        self.fan(ch)["airflow"]=direction

    def resize(self,dimensions,sizes):
        dims=_dimensions(dimensions);old=self.dimensions
        self.dimensions=dims
        for ch,size in enumerate(sizes,1):
            self.move(ch,[v*d/o for v,d,o in zip(self.fan(ch)["xyz"],dims,old)],size)

    def drag(self,ch,view,origin,du,dv,size,snap=False):
        if view not in VIEW_AXES:return tuple(self.fan(ch)["xyz"])
        u,v,sign=VIEW_AXES[view]
        xyz=list(origin);xyz[u]+=du;xyz[v]+=sign*dv
        if snap:
            xyz[u]=round(xyz[u]/10)*10;xyz[v]=round(xyz[v]/10)*10
        return self.move(ch,xyz,size)

    def corners(self):
        half=tuple(v/2 for v in self.dimensions)
        return box_vertices(half,half)

    def fan_box(self,ch,size):
        entry=self.fan(ch);axis,_=PLANES[entry["plane"]]
        half=[size/2]*3;half[axis]=THICKNESS/2
        return box_vertices(entry["xyz"],half)

    def ring_point(self,ch,view,radius,angle):
        entry=self.fan(ch);axis,_=PLANES[entry["plane"]]
        xyz=list(entry["xyz"]);direction=VIEW_DIRECTIONS[view][axis]
        xyz[axis]+=math.copysign(THICKNESS/2,direction)
        # Fixed local ring basis, independent of camera. Zero is toward +Z
        # on vertical faces; toward the tray (+Y) on horizontal faces.
        u,v=((1,2) if axis==0 else (0,2) if axis==1 else (0,1))
        xyz[u]+=radius*math.sin(angle);xyz[v]+=radius*math.cos(angle)
        return xyz

    def air_vector(self,ch):
        entry=self.fan(ch);axis,sign=PLANES[entry["plane"]]
        result=[0,0,0];result[axis]=sign if entry["airflow"]=="out" else -sign
        return result

    def legacy_xy(self,ch):
        x,_,z=self.fan(ch)["xyz"];d,_,h=self.dimensions
        return [_clamp(XY_MIN+x*(XY_MAX_X-XY_MIN)/d,XY_MIN,XY_MAX_X),
                _clamp(XY_MAX_Y-z*(XY_MAX_Y-XY_MIN)/h,XY_MIN,XY_MAX_Y)]
