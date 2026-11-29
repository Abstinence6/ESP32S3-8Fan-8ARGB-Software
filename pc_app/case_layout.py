"""Validated PC-layout drafts; no hardware writes during editing."""
from __future__ import annotations
import json
import math
try:
    from .native_effects_protocol import MODES
    from .argb_effects import render_effect
except ImportError:
    from native_effects_protocol import MODES
    from argb_effects import render_effect

# Keep the wire/NVS layout IDs unchanged. Strip (0) is continuous per-pixel
# sequencing; Sequential (3) intentionally uses one sample per whole ring.
LAYOUTS = ("Послідовно", "Паралельно", "Зсув фази", "По кільцях",
           "Парні / непарні", "Назустріч", "Від центру", "До центру")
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
# Coordinates are desktop-only; the firmware receives angles, never X/Y.
CASE_W, CASE_H, FAN_SIZE, GRID = 555, 493, 63, 10
MIN_X, MAX_X, MIN_Y, MAX_Y = 40, CASE_W-40, 40, CASE_H-40
DEFAULT_POSITIONS = ((320,40,0),(240,40,0),(514,163,0),(514,245,0),
                     (514,327,0),(160,40,0),(41,185,0),(278,453,0))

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
    for key,lo,hi in (("layout",0,7),("gap",0,64),("reverse",0,255),("mode",1,len(MODES)),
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
    return slot,validate_group(group),angles,_int(int(fields["ACTIVE"]),0,255)

def preview_group(group, positions, counts, seconds):
    """Illustrative desktop preview; actual brightness also depends on ESP budget."""
    g=validate_group(group)
    ch=g["channels"]
    if not ch:
        return {}
    sizes=[max(1,min(170,int(counts[c-1]))) for c in ch]
    total=sum(sizes)+g["gap"]*(len(ch)-1)
    mode=MODES[g["mode"]-1]
    def image(length):
        return render_effect(mode,length,seconds,tuple(g["primary"]),tuple(g["secondary"]),
                             g["bright"],g["speed"]/5,virtual=True)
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
