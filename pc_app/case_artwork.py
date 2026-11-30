"""Illustrative PC hardware in the same millimetre coordinates as CaseGeometry.

These are representative mATX/Vinga-style components, not clearance data.
Keep drawing geometry separate from editable fan/ARGB placements.
"""
from __future__ import annotations

from collections import namedtuple

# Published external envelope; the true interior dimensions must be measured.
VINGA_ELEGANT_DIMENSIONS = (391, 205, 325)
BOARD_SIZE = 244
BOARD_TOP_MARGIN = 42
BOARD_BOTTOM_MIN = 30


def motherboard_bottom(dimensions):
    """Keep the board below the top fan rail, without shrinking its PCB."""
    return max(BOARD_BOTTOM_MIN, dimensions[2] - BOARD_SIZE - BOARD_TOP_MARGIN)


def reference_cpu_center(dimensions):
    d,w,h=dimensions
    if d>=264 and h>=294:
        return [100,w-6,motherboard_bottom(dimensions)+175]
    return [min(100,d//2),w-6,min(205,h//2)]


Part = namedtuple("Part", "role low high")
FACES = (
    (0,-1,(0,2,6,4)), (0,1,(1,5,7,3)),
    (1,-1,(0,4,5,1)), (1,1,(2,3,7,6)),
    (2,-1,(0,1,3,2)), (2,1,(4,6,7,5)),
)


def vertices(part):
    return [tuple(part.high[i] if bits & (1<<i) else part.low[i]
                  for i in range(3)) for bits in range(8)]


def visible_faces(view_direction):
    """Return axis, outward sign, vertex indices for camera-facing faces."""
    return [(axis,sign,indices) for axis,sign,indices in FACES
            if sign*view_direction[axis]>0]


def build_artwork(dimensions, cooler=False):
    """Return (shell, hardware) lists of bounded nonzero-volume cuboids.

    The shell is a cutaway: the glass side remains open. Static hardware
    is drawn before interactive objects to retain selection through the case.
    """
    d,w,h=dimensions
    shell=[];hardware=[]

    def add(out,role,low,high):
        lo=tuple(max(0,min(v,b)) for v,b in zip(low,dimensions))
        hi=tuple(max(0,min(v,b)) for v,b in zip(high,dimensions))
        if all(a<b for a,b in zip(lo,hi)):
            out.append(Part(role,lo,hi))

    def box(role,low,high):
        add(hardware,role,low,high)

    def rail(low,high):
        add(shell,"frame",low,high)

    # Motherboard tray, floor and slim structural corner beams.
    add(shell,"tray",(8,w-5,8),(d-8,w-2,h-8))
    add(shell,"floor",(8,8,2),(d-8,w-8,8))
    r=7
    for x in (0,d-r):
        for y in (0,w-r):
            rail((x,y,0),(x+r,y+r,h))
    for z in (0,h-r):
        for y in (0,w-r):
            rail((0,y,z),(d,y+r,z+r))
        for x in (0,d-r):
            rail((x,0,z),(x+r,w,z+r))
    # Front/rear panel lips and top mounting rails. Do not fill the front
    # or glass side with an opaque surface; the fans must remain visible.
    for x in (2,d-5):
        for y in (10,w-20):
            add(shell,"panel",(x,y,10),(x+3,y+10,h-10))
    for y in (20,w-26):
        add(shell,"vent",(12,y,h-10),(d-12,y+6,h-7))
    # Fine ventilation ribs along the rear floor and the top/front frame.
    for x in range(16,int(d)-16,16):
        add(shell,"vent",(x,12,h-10),(x+3,w-12,h-7))
    if d<264 or h<294:
        return shell,hardware

    # Anchor all motherboard-associated parts to the same PCB origin.
    # Its physical dimensions remain fixed for every chassis size.
    by=w-8
    dz=motherboard_bottom(dimensions)-BOARD_BOTTOM_MIN

    def board_box(role,low,high):
        box(role,(low[0],low[1],low[2]+dz),(high[0],high[1],high[2]+dz))

    board_box("board",(15,by,30),(259,by+2,30+BOARD_SIZE))
    # Rear I/O block, socket retention bracket, VRM heatsinks and chipset.
    board_box("metal",(18,by-27,164),(38,by,263))
    for z in range(171,257,17):
        board_box("port",(17,by-25,z),(20,by-8,z+10))
    cx,_,cz=reference_cpu_center(dimensions)
    box("metal",(cx-25,by-5,cz-25),(cx+25,by,cz+25))
    box("cpu",(cx-18,by-8,cz-18),(cx+18,by-5,cz+18))
    board_box("heatsink",(48,by-18,241),(126,by,261))
    board_box("heatsink",(43,by-16,180),(60,by,235))
    board_box("heatsink",(191,by-13,57),(237,by,91))
    # DIMM slots, RAM heat spreaders, power connector and PCIe slots.
    for x in (145,157,169,181):
        board_box("slot",(x,by-4,128),(x+7,by,261))
    for x in (145,169):
        board_box("ram",(x+1,by-30,132),(x+6,by-4,257))
        board_box("metal",(x+1,by-31,135),(x+6,by-29,254))
    board_box("port",(241,by-13,131),(253,by,200))
    for z,length in ((120,172),(78,82),(50,82)):
        board_box("slot",(44,by-6,z),(44+length,by,z+5))
    board_box("m2",(106,by-6,153),(187,by,173))

    # The approved original side elevation uses a front-mounted PSU.
    # Draw it only if the chassis has enough depth for this illustrative layout.
    if d>=380 and w>=170 and h>=300:
        # Nominal ATX PSU envelope (86 x 150 x 140 mm), front/top mount
        # from the reference artwork; not a claim about measured clearances.
        px=d-100;pz=h-158;py=(w-150)//2
        box("psu",(px,py,pz),(px+86,py+150,pz+140))
        for z in range(int(pz)+10,int(h)-25,11):
            box("vent",(px-1,py+10,z),(px+1,py+140,z+4))
        box("port",(d-36,py+10,h-34),(d-20,py+34,h-20))

    # Horizontal graphics card with a thick cooler and rear PCI bracket.
    gpu_end=min(d-18,320)
    gpu_y=max(12,by-126)
    if gpu_end>150:
        board_box("metal",(15,gpu_y,88),(21,by,148))
        board_box("gpu",(21,gpu_y,95),(gpu_end,by-3,143))
        board_box("gpu_top",(24,gpu_y-1,140),(gpu_end-3,by-3,144))
        for x in range(31,int(gpu_end)-8,13):
            board_box("heatsink",(x,gpu_y-2,100),(x+3,gpu_y+3,137))

    if cooler:
        # A representative fin stack beside the socket, not tied to
        # the selected fan's arbitrary XYZ rotation/translation.
        y0=max(10,by-116)
        box("metal",(cx-26,by-13,cz-27),(cx+26,by-8,cz+27))
        for y in range(int(y0),int(by)-13,8):
            box("heatsink",(cx-62,y,cz-50),(cx-16,y+2,cz+50))
        for z in (cz-36,cz+36):
            box("metal",(cx-43,y0,z),(cx-37,by-8,z+5))
    return shell,hardware
