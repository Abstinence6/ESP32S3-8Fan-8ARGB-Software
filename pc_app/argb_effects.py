"""Original ARGB patterns encoded as RGB bytes for the ESP32 serial protocol.

Brightness is capped in the GUI, and the ESP32 retains its independent
total-current limiter. Streaming affects LEDs only, never fan PWM.
"""
from __future__ import annotations
import math


try:
    from .native_effects_protocol import MODES as NATIVE_MODES
except ImportError:
    from native_effects_protocol import MODES as NATIVE_MODES
MODES = (*NATIVE_MODES, "Static")


def render_effect(
    mode: str, count: int, seconds: float,
    primary: tuple[int, int, int], secondary: tuple[int, int, int],
    brightness: int = 64, speed: float = 1.0, *, virtual: bool = False,
) -> bytes:
    if mode not in MODES or not 1 <= count <= (1808 if virtual else 170) or not 0 <= brightness <= 255:
        raise ValueError("Invalid ARGB effect settings")
    if any(len(c) != 3 or any(type(x) is not int or not 0 <= x <= 255 for x in c)
           for c in (primary, secondary)):
        raise ValueError("Invalid color")
    if not math.isfinite(speed) or not 0.05 <= speed <= 5:
        raise ValueError("Invalid speed")
    if not math.isfinite(seconds):
        raise ValueError("Invalid timestamp")
    out = bytearray()
    for i in range(count):
        pos = i / max(1, count - 1)
        wave = 0.5 + 0.5 * math.sin(seconds * speed * 3.0 - pos * math.tau)
        if mode == "Static":
            blend = 0.0
            opacity = 1.0
        elif mode == "Gradient":
            blend = pos
            opacity = 1.0
        elif mode == "Wave":
            blend = wave
            opacity = 1.0
        elif mode == "Breathe":
            blend = pos
            opacity = 0.12 + 0.88 * (0.5 + 0.5 * math.sin(seconds * speed * 2))
        elif mode == "Rainbow drift":
            for k in range(3):
                out.append(round(brightness * (0.5+0.5*math.sin(seconds*speed+pos*math.tau+k*math.tau/3))))
            continue
        elif mode in ("Plasma","Fire","Sparkle","Rain","Gradient flow","Ripple","Starfield","Color wipe","Lava","Aurora","Noise"):
            tick = int(seconds*speed*25)
            noise = ((i*1103515245 + (tick//8)*2654435761) >> 17 & 255)/255
            blend, opacity = wave, 1.0
            if mode == "Plasma": blend=(wave+0.5+0.5*math.sin(seconds*speed+pos*19))/2
            elif mode == "Fire": blend=(wave+noise)/2; opacity=.45+.55*blend
            elif mode in ("Sparkle","Starfield"): blend=noise; opacity=1 if noise>(.95 if mode=="Starfield" else .85) else .05
            elif mode == "Rain": opacity=1 if math.sin(pos*44-seconds*speed*8)>.75 else .07
            elif mode == "Ripple": blend=.5+.5*math.sin(abs(pos-.5)*24-seconds*speed*4)
            elif mode == "Color wipe": blend=float(pos>wave)
            elif mode == "Lava": blend=.5+.5*math.sin(pos*13+seconds*speed+wave)
            elif mode == "Aurora": opacity=.3+.7*wave
            elif mode == "Noise": blend=noise
        else:  # Chase, Comet and Scanner
            head = (seconds * speed * 0.2) % 1.0
            delta = min(abs(pos - head), 1.0 - abs(pos - head))
            if mode == "Comet": delta = (head-pos)%1.0
            elif mode == "Scanner": delta = abs(pos-(.5+.5*math.sin(seconds*speed*2)))
            blend = 0
            opacity = max(0.0, 1.0 - delta * 5.0)
        for a, b in zip(primary, secondary):
            out.append(round((a * (1 - blend) + b * blend) * brightness / 255 * opacity))
    return bytes(out)


def render_native_field(mode, seconds, primary, secondary, brightness, speed):
    """256-position field matching ArgbEffects.h integer pattern sampling.

    Used by the geometry-aware previews. Time origins are independent, and
    real hardware may apply a power limit, crossfade or warning overlay.
    """
    if (mode not in NATIVE_MODES or not math.isfinite(seconds) or
            type(speed) is not int or not 1<=speed<=10 or not 0<=brightness<=255):
        raise ValueError("Invalid native field")
    if any(len(c)!=3 or any(type(v) is not int or not 0<=v<=255 for v in c)
           for c in (primary,secondary)):
        raise ValueError("Invalid RGB")
    def triangle(p):
        p &= 255
        return p*2 if p<128 else (255-p)*2
    def noise(x):
        x &= 0xffffffff
        x ^= x>>16; x=(x*0x7feb352d)&0xffffffff
        x ^= x>>15; x=(x*0x846ca68b)&0xffffffff
        x ^= x>>16
        return x&255
    tick=((int(seconds*1000)&0xffffffff)//40)*speed
    head=tick//3%256
    width=256//6
    out=bytearray()
    for p in range(256):
        phase=(tick+p)&255
        wave=triangle(phase)
        mix,intensity=p,255
        if mode=="Wave":mix=wave
        elif mode=="Breathe":intensity=24+triangle(tick)*231//255
        elif mode=="Chase":
            d=abs(p-head);d=min(d,256-d)
            mix=0;intensity=0 if d>=width else 255-d*255//width
        elif mode=="Comet":
            d=(head+256-p)%256
            mix=255 if d>=width else d*255//width
            intensity=0 if d>=width else 255-d*255//width
        elif mode=="Scanner":
            d=abs(p-triangle(tick)*255//255)
            mix=0;intensity=0 if d>=width else 255-d*255//width
        elif mode=="Rainbow drift":
            out.extend(triangle(phase+k*85)*brightness//255 for k in range(3))
            continue
        elif mode=="Plasma":mix=(wave+triangle(tick//2+p*3))//2
        elif mode=="Fire":
            mix=(wave+noise(p+tick//5*4099))//2;intensity=120+mix*135//255
        elif mode=="Sparkle":
            mix=noise(p+tick//8*4099);intensity=255 if mix>225 else 22
        elif mode=="Rain":
            mix=0;intensity=220 if triangle(p*7-tick*3)>195 else 20
        elif mode=="Gradient flow":mix=triangle(p+tick)
        elif mode=="Ripple":mix=triangle(abs(p-128)*4-tick)
        elif mode=="Starfield":
            mix=noise(p+tick//18*2053);intensity=255 if mix>244 else 8
        elif mode=="Color wipe":mix=0 if p<triangle(tick) else 255
        elif mode=="Lava":mix=triangle(p*2+tick//2+wave//3)
        elif mode=="Aurora":
            mix=wave;intensity=90+triangle(p*2-tick//3)*165//255
        elif mode=="Noise":mix=noise(p//3+tick//12*4099)
        for a,b in zip(primary,secondary):
            raw=((a*(255-mix)+b*mix+127)//255)*intensity//255
            out.append(raw*brightness//255)
    return bytes(out)
