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
