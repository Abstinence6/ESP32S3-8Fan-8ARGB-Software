"""Validated PC-layout drafts; no hardware writes during editing."""
from __future__ import annotations
import json
import math
try:
    from .native_effects_protocol import MODES
    from .argb_effects import render_effect, render_native_field
except ImportError:
    from native_effects_protocol import MODES
    from argb_effects import render_effect, render_native_field

# Keep the wire/NVS layout IDs unchanged. Strip (0) is continuous per-pixel
# sequencing; Sequential (3) intentionally uses one sample per whole ring.
LAYOUTS = ("Послідовно", "Паралельно", "Зсув фази", "По кільцях",
           "Парні / непарні", "Назустріч", "Від центру", "До центру",
           "Група · рівні кроки", "Група · чергування кілець", "Група · від центру",
           "Простір · горизонталь", "Простір · вертикаль", "Простір · діагональ ↘",
           "Простір · діагональ ↙", "Простір · радіальна хвиля",
           "Простір · обертання", "Простір · ромб", "Простір · 2D сітка",
           "Простір · спіраль", "Простір · хрест", "Простір · хвиля з кута", "Простір · шахове поле", "Простір · орбіта", "Простір · обертальна площина",
           "XYZ · глибина", "XYZ · ширина", "XYZ · висота", "XYZ · діагональ", "XYZ · радіальна хвиля",
           "XYZ · об’ємна сітка", "XYZ · обертальна площина", "XYZ · рухоме джерело")
FIRST_SPATIAL = 11
FIRST_SPATIAL_3D = 25
MAX_LAYOUT = len(LAYOUTS)-1
# Ready-made combinations; effect ID is 1-based, layout ID is 0-based.
GROUP_PRESETS = (
    ("Група · біг по кільцях",8,4),
    ("Група · чергування кольорів",9,1),
    ("Група · пульс від центру",10,2),
    ("Група · комета по ланцюгу",0,5),
    ("Група · хвиля зі зсувом фази",2,2),
    ("Група · синхронне дихання",1,3),
    ("Простір · горизонтальна веселка",11,7),
    ("Простір · вертикальна хвиля",12,2),
    ("Простір · діагональна комета ↘",13,5),
    ("Простір · діагональний сканер ↙",14,6),
    ("Простір · радіальна хвиля",15,2),
    ("Простір · кільцева веселка",16,7),
    ("Простір · обертальний промінь",16,4),
    ("Простір · ромбова хвиля",17,2),
    ("Простір · 2D плазма",18,8),
    ("Простір · вертикальний дощ",12,11),
    ("Група · хвиля по ланцюгу",0,2),
    ("Група · подвійна комета",0,19),
    ("Група · зустрічні промені",0,20),
    ("Група · потяг імпульсів",8,21),
    ("Група · кольорові смуги",2,22),
    ("Група · театральний біг",0,23),
    ("Група · плавне мерехтіння",1,24),
    ("Група · світлячки",0,25),
    ("Група · метеорний дощ",0,26),
    ("Група · океан",2,27),
    ("Група · неоновий шлейф",8,28),
    ("Група · зміна кольору",1,29),
    ("Група · інтерференція",0,30),
    ("Простір · спіральна веселка",19,7),
    ("Простір · спіральні комети",19,19),
    ("Простір · неоновий хрест",20,28),
    ("Простір · імпульси з кута",21,21),
    ("Простір · шахові смуги",22,22),
    ("Простір · орбітальний градієнт",23,1),
    ("Простір · обертальні смуги",24,22),
    ("Простір · обертальна хвиля",24,2),
    ("Простір · вертикальні метеори",12,26),
    ("Простір · зустрічні промені",11,20),
    ("Простір · радіальна інтерференція",15,30),
    ("Простір · світлячки на сітці",18,25),
)
KEY = "caseLayoutV1"
INSTALLED_KEY = "installedChannelMaskV1"

def validate_installed_mask(value):
    """Eight local presence bits. Not a firmware GPIO or power mask."""
    if type(value) is int:
        mask = value
    elif isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 3:
        mask = int(value)
    else:
        raise ValueError("Invalid installed channel mask")
    if not 0 <= mask <= 255:
        raise ValueError("Invalid installed channel mask")
    return mask

def load_installed_mask(settings):
    try:
        return validate_installed_mask(settings.value(INSTALLED_KEY, 255))
    except (ValueError, TypeError):
        return 255

# v28 side elevation: 391 x 325 chassis plus a full fan-sized perimeter.
# Spatial layouts transmit X/Y in the same case units; legacy layouts send only angles.
CASE_W, CASE_H, FAN_SIZE, GRID = 555, 493, 120, 10
FAN_SIZES_MM = (80, 92, 100, 120, 140)
# The artwork's mATX board is 244 units wide: one scene unit per mm.
# Expand only the visible viewport; wire coordinates and bounds remain v2.
FAN_VIEW_MARGIN = 48
MIN_X, MAX_X, MIN_Y, MAX_Y = 40, CASE_W-40, 40, CASE_H-40
LEGACY_DEFAULT_POSITIONS = ((320,40,0),(240,40,0),(514,163,0),(514,245,0),
                            (514,327,0),(160,40,0),(41,185,0),(278,453,0))
DEFAULT_POSITIONS = ((400,40,0),(275,40,0),(514,165,0),(514,290,0),
                     (514,415,0),(150,40,0),(41,185,0),(278,453,0))

def load_fan_sizes(settings):
    try:
        values=json.loads(str(settings.value("caseFanSizesV1","[]")))
        if isinstance(values,list) and len(values)==8 and all(type(v) is int and v in FAN_SIZES_MM for v in values):
            return values
    except (ValueError,TypeError):
        pass
    return [FAN_SIZE]*8

def clamp_position(x, y, snap=False):
    if snap:
        x, y = round(x/GRID)*GRID, round(y/GRID)*GRID
    return (max(MIN_X,min(MAX_X,round(x))), max(MIN_Y,min(MAX_Y,round(y))))

def default_group():
    return dict(channels=[], layout=0, gap=0, reverse=0, mode=2, speed=3,
                bright=64, direction=0, fade=1200,
                primary=[20,160,255], secondary=[255,50,140], boot=False)

def _int(value, lo, hi):
    if type(value) is not int or not lo<=value<=hi:
        raise ValueError("Invalid layout parameter")
    return value

def validate_group(group):
    if not isinstance(group, dict) or set(group)!=set(default_group()):
        raise ValueError("Invalid group")
    result=dict(group)
    channels=group["channels"]
    if not isinstance(channels,list) or len(channels)>8 or any(type(c) is not int or not 1<=c<=8 for c in channels) or len(set(channels))!=len(channels):
        raise ValueError("Invalid channel order")
    result["channels"]=list(channels)
    for key,lo,hi in (("layout",0,MAX_LAYOUT),("gap",0,64),("reverse",0,255),("mode",1,len(MODES)),
                      ("speed",1,10),("bright",0,255),("direction",0,1),("fade",0,10000)):
        _int(group[key],lo,hi)
    if result["reverse"] & ~sum(1<<(c-1) for c in channels):
        raise ValueError("Reverse outside group")
    for key in ("primary","secondary"):
        color=group[key]
        if not isinstance(color,list) or len(color)!=3:
            raise ValueError("Invalid RGB")
        result[key]=[_int(c,0,255) for c in color]
    if type(group["boot"]) is not bool:
        raise ValueError("Invalid boot flag")
    return result

def loads(raw):
    if not raw:
        return dict(version=2,positions=[list(p) for p in DEFAULT_POSITIONS],groups=[default_group() for _ in range(8)])
    data=json.loads(raw)
    if not isinstance(data,dict) or data.get("version") not in (1,2) or not isinstance(data.get("positions"),list) or not isinstance(data.get("groups"),list) or len(data["positions"])!=8 or len(data["groups"])!=8:
        raise ValueError("Invalid PC layout")
    positions=[]
    for p in data["positions"]:
        if not isinstance(p,list) or len(p)!=3:
            raise ValueError("Invalid fan position")
        angle=_int(p[2],0,359)
        if data["version"]==1:
            # Migrate the old 640 x 400 canvas without losing group order,
            # rotation or membership. Scale saved coordinates to the new map.
            x=_int(p[0],48,592)
            y=_int(p[1],48,352)
            x,y=clamp_position(x*CASE_W/640,y*CASE_H/400)
        else:
            x,y=_int(p[0],MIN_X,MAX_X),_int(p[1],MIN_Y,MAX_Y)
        positions.append([x,y,angle])
    return dict(version=2,positions=positions,groups=[validate_group(g) for g in data["groups"]])

def dumps(data):
    result=loads(json.dumps(data))
    return json.dumps(result,separators=(",",":"))

def validate_geometry(xy, *, physical=False):
    if not isinstance(xy,list) or len(xy)!=8 or any(not isinstance(p,list) or len(p)!=2 for p in xy):
        raise ValueError("Invalid spatial coordinates")
    return [[_int(p[0],0 if physical else MIN_X,MAX_X),_int(p[1],0 if physical else MIN_Y,MAX_Y)] for p in xy]


def parse_group_geometry(line):
    fields=dict(t.split("=",1) for t in line.split()[1:])
    if int(fields["LAYOUT"])<FIRST_SPATIAL:
        return None
    values=[int(x) for x in fields["XY"].split(",")]
    if len(values)!=16:
        raise ValueError("Incomplete spatial coordinates")
    return validate_geometry([values[i:i+2] for i in range(0,16,2)], physical=int(fields['LAYOUT']) >= FIRST_SPATIAL_3D)


def group_command(slot,group,positions,available=255):
    _int(slot,1,8)
    g=validate_group(group)
    ch=g["channels"]
    if not ch or any(not available&(1<<(c-1)) for c in ch):
        raise ValueError("Вибери доступні ARGB-канали")
    angles=[_int(p[2],0,359) for p in positions]
    if len(angles)!=8:
        raise ValueError("Invalid angles")
    values=[slot,g["layout"],g["gap"],g["fade"],g["reverse"],g["mode"],
            *g["primary"],*g["secondary"],g["speed"],g["bright"],g["direction"],len(ch),*ch,*angles]
    if g["layout"]>=FIRST_SPATIAL:
        xy=validate_geometry([list(p[:2]) for p in positions], physical=g['layout'] >= FIRST_SPATIAL_3D)
        values.extend(v for p in xy for v in p)
    return "FXGROUP SET "+" ".join(map(str,values))

def parse_group(line):
    if not line.startswith("FXGROUP ID="):
        return None
    fields=dict(t.split("=",1) for t in line.split()[1:])
    slot=_int(int(fields["ID"]),1,8)
    group=default_group()
    for key,field in (("layout","LAYOUT"),("gap","GAP"),("reverse","REVERSE"),("mode","MODE"),("speed","SPEED"),("bright","BRIGHT"),("direction","DIR")):
        group[key]=int(fields[field])
    group["channels"]=[int(x) for x in fields["CHANNELS"].split(",") if x]
    group["primary"]=[int(x) for x in fields["R1"].split(",")]
    group["secondary"]=[int(x) for x in fields["R2"].split(",")]
    group["boot"]=bool(_int(int(fields["BOOT"]),0,1))
    angles=[_int(int(x),0,359) for x in fields["ANGLES"].split(",")]
    if len(angles)!=8:
        raise ValueError("Invalid angles")
    if group["layout"]>=FIRST_SPATIAL:
        parse_group_geometry(line)
    return slot,validate_group(group),angles,_int(int(fields["ACTIVE"]),0,255)

def spatial_index(layout,x,y,cs=1.0,sn=0.0):
    """Shared projection of an absolute case point to a 0..255 field."""
    dx,dy=x-CASE_W/2,y-CASE_H/2
    if layout==11:u=x/CASE_W
    elif layout==12:u=y/CASE_H
    elif layout==13:u=(x+y)/(CASE_W+CASE_H)
    elif layout==14:u=(CASE_W-x+y)/(CASE_W+CASE_H)
    elif layout==15:u=math.hypot(dx,dy)/math.hypot(CASE_W/2,CASE_H/2)
    elif layout==16:u=(math.atan2(dx,-dy)/math.tau)%1
    elif layout==17:u=(abs(dx)/(CASE_W/2)+abs(dy)/(CASE_H/2))/2
    elif layout==18:
        a,b=x*3/CASE_W,y*3/CASE_H
        u=(1-abs(2*(a%1)-1))*(1-abs(2*(b%1)-1))
    elif layout==19:
        u=(math.atan2(dx,-dy)/math.tau+1.5*math.hypot(dx,dy)/math.hypot(CASE_W/2,CASE_H/2))%1
    elif layout==20:u=min(abs(dx)/(CASE_W/2),abs(dy)/(CASE_H/2))
    elif layout==21:u=math.hypot(x,y)/math.hypot(CASE_W,CASE_H)
    elif layout==22:u=(int(x*4/CASE_W)+int(y*4/CASE_H))%2
    elif layout==23:
        u=math.hypot(dx-CASE_W/2*.65*cs,dy-CASE_H/2*.65*sn)/(1.65*math.hypot(CASE_W/2,CASE_H/2))
    elif layout==24:
        u=.5+(dx*cs+dy*sn)/(2*math.hypot(CASE_W/2,CASE_H/2))
    else:raise ValueError("Invalid spatial layout")
    return int(max(0,min(1,u))*255+.5)


def ring_index(layout,index,count):
    if count<=1:return 0
    p=index*255//(count-1)
    if layout==9:return 255 if index%2 else 0
    if layout==10:return abs(2*p-255)
    return p


def spatial_led_index(layout,center,pixel,count,cs=1.0,sn=0.0):
    a=math.tau*pixel/count
    return spatial_index(layout,center[0]+24*math.sin(a),center[1]-24*math.cos(a),cs,sn)


def preview_group(group, positions, counts, seconds):
    """Illustrative desktop preview; actual brightness also depends on ESP budget."""
    g=validate_group(group)
    if g['layout'] >= FIRST_SPATIAL_3D:
        raise ValueError('Physical XYZ preview requires geometry; use the Light spatial3d renderer.')
    ch=g["channels"]
    if not ch:
        return {}
    sizes=[max(1,min(170,int(counts[c-1]))) for c in ch]
    total=sum(sizes)+g["gap"]*(len(ch)-1)
    mode=MODES[g["mode"]-1]
    def image(length):
        if g["mode"]>=19:
            return render_native_field(mode,seconds,g["primary"],g["secondary"],g["bright"],g["speed"],count=length)
        return render_effect(mode,length,seconds,tuple(g["primary"]),tuple(g["secondary"]),
                             g["bright"],g["speed"]/5,virtual=True)
    if g["layout"]>=8:
        layout=g["layout"]
        # The map displays fixed physical positions. Rotation/reversal remap
        # hardware addresses, not the light field itself.
        if layout>=FIRST_SPATIAL:
            validate_geometry([list(p[:2]) for p in positions])
        raw=render_native_field(mode,seconds,g["primary"],g["secondary"],g["bright"],g["speed"])
        tick=((int(seconds*1000)&0xffffffff)//40)*g["speed"]
        angle=math.tau*(tick%1024)/1024*(-1 if g["direction"] else 1) if layout>=23 else 0
        cs,sn=math.cos(angle),math.sin(angle)
        result={}
        for index,(c,n) in enumerate(zip(ch,sizes)):
            pixels=[]
            for i in range(12):
                pos=(spatial_led_index(layout,positions[c-1],i*n//12,n,cs,sn)
                     if layout>=FIRST_SPATIAL else ring_index(layout,index,len(ch)))
                if g["direction"]:pos=255-pos
                pixels.append(tuple(raw[pos*3:pos*3+3]))
            result[c]=pixels
        return result
    images={total:image(total)}
    longest=max(sizes)
    result={}; offset=0
    for index,(c,n) in enumerate(zip(ch,sizes)):
        shift=positions[c-1][2]*n//360
        pix=[]
        for i in range(12): # schematic ring, irrespective of actual LED count
            local=(i*n//12+shift)%n
            if g["reverse"]&(1<<(c-1)):
                local=n-local-1
            pos,length=offset+local,total
            layout=g["layout"]
            if layout==1: pos,length=local,n
            elif layout==2: pos,length=(local+index*longest//len(ch))%longest,longest
            elif layout==3: pos=offset+n//2
            elif layout==4: pos,length=(n-local-1 if index%2 else local),n
            elif layout==5 and index>=(len(ch)+1)//2: pos=offset+n-local-1
            elif layout==6: pos=abs(2*pos-(total-1))
            elif layout==7: pos=total-1-abs(2*pos-(total-1))
            if g["direction"]: pos=length-pos-1
            if length not in images: images[length]=image(length)
            pix.append(tuple(images[length][pos*3:pos*3+3]))
        result[c]=pix
        offset+=n+g["gap"]
    return result
