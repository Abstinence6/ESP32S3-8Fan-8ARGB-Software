# PC layout, ARGB groups and game synchronization

## Case layout
The ninth desktop page (Ctrl+9) shows a schematic 2D PC case. Drag eight numbered
fans; select a fan and rotate 0–359 degrees using the angle field, ±90 buttons,
or Shift+mouse wheel. The angle is a cyclic LED offset rounded down to a whole
physical pixel, not fan RPM or airflow. The amber marker indicates the reference
position. Legacy layouts send the selected group order, LED angles, reversal, layout mode, virtual gap and effect by explicit Apply. Spatial layouts additionally transmit all eight ring-center X/Y positions.
The ordered list supports drag reorder and sorting by x/y coordinates.
The preview is illustrative; actual LED counts come from ESP32, and hardware
current limit and fault overlays always take precedence.

Eight group slots; a physical channel cannot belong to two active groups.
Group configuration uses real LED counts, including unequal lengths. Modes:
continuous per-pixel strip ("Послідовно", wire ID 0), parallel ("Паралельно",
ID 1), phase offset (ID 2), ring-level sequence ("По кільцях", ID 3),
alternate, opposite, center-out, edge-in. Existing wire and NVS IDs are unchanged.
In the continuous mode, each LED receives a distinct virtual index in the
user-defined channel order, including unequal LED counts, gaps, ring rotation,
per-channel reverse and whole-chain direction. Independent FX IDs 1–4 remain unchanged; IDs 5–18 add Comet, Scanner,
Rainbow drift, Plasma, Fire, Sparkle, Rain, Gradient flow, Ripple, Starfield,
Color wipe, Lava, Aurora and Noise. Group fade duration 0–10000 ms blends old
and new RGB before the safety overlay and global current limiter.
Save to ESP32 verifies SET readback before writing a separate NVS record;
boot opt-in is explicit. A standalone zone or external frame detaches that zone.
The old offline profile bank is kept compatible; its capture does not encode
the virtual group geometry. Use group slots for autonomous grouped scenes.

## Game sync
Start an autonomous group first, then open Game synchronization on the PC map.
Choose the executable basename, group and adapter. The process mode selects a
theme on process start; it does not pretend to know in-game events. CS2 GSI
uses an exported gamestate_integration_fanargb.cfg in the game's
game/csgo/cfg directory (restart game). It requests only provider, map, round,
local player ID and state. Themes depend on round result, planted state, local
health and team; no process memory, injection, spectator positions or game input.
Other supported games can use an external authorized adapter with localhost
POST /event, JSON {"auth":{"token":"LOCAL_TOKEN"},"event":"victory"}.
Allowed events: active, blue, amber, danger, victory, defeat, planted, idle.
The token is local to the PC; generated CS2 CFG contains it, and portable backup
does not export it. The event receiver listens only on 127.0.0.1:8767 when enabled.
Game scenes are leased RAM-only overrides of a fully active group. They
crossfade in 350 ms and back in 500 ms. The device restores the base scene after
8 s without a renewal. The desktop stops renewing on process scan failure,
stale event, disconnected controller or other active RGB owner. Cooling and
NVS are unaffected. Only CS2 has a built-in live-event adapter; other games
need a process profile or an external event adapter. Requires desktop GUI
running (may be minimized); no headless-agent game integration in this version.

Ordinary desktop scene changes and offline RGB profile changes use a 1200 ms
crossfade with the new firmware. Explicit Off remains immediate outside a
profile transition. Fan cooling retains existing asymmetric PWM ramps and
thermal safety overrides. Group slots allow custom transition durations.

## Installed fans (desktop visibility)
The illustrated PC editor has a channel-management dialog and a Hide FAN button.
Use the same Channels dialog on the main, cooling, and ARGB pages or Service →
Windows to restore hidden slots. The 8-bit installedChannelMaskV1 setting is
portable and persistent. Fixed GPIO/channel IDs, calibration, curves and case
positions are preserved. Hidden channels are omitted from dashboard cards,
ordinary selectors, group preview/apply and studio targets. Local hiding sends
no fan stop, deletes no firmware data, and does not stop an already running
firmware group; explicitly apply its edited scene if desired. The full hardware
telemetry, logging and safeguards remain intact. The diagnostic service can
show all physical channels on demand, including hidden ones. Firmware-wide
operations and external Home Assistant/OpenRGB clients retain their existing
physical eight-channel protocol. Layout changes are a desktop-only update.

## Spatial and expanded group effects

The new firmware advertises `FXLAYOUT=18`. Existing IDs 0–7 and the 18 effect patterns are unchanged. Choose a mapping and then any effect, colors, speed, brightness and direction. New ring mappings (8–10) use equal steps by group order, alternating whole rings, or center-out by ring order. Spatial mappings (11–18) are horizontal, vertical, two diagonals, radial from case center, angular around case center, diamond distance, and a continuous two-axis grid. Spatial mapping does not depend on group order or virtual gap.

Each physical ring is modeled as a circle of radius 24 case units on the existing 555 × 493 side-elevation canvas. For each actual LED count, the controller computes its location from the center, logical LED index, ring rotation and group reversal. The strip's independent hardware reversal is applied by the existing output stage. Preview colors are sampled at fixed visible locations, so moving a ring changes the field at that ring, not at the others. This is a 2D circular-ring approximation; arbitrary strip paths and true 3D coordinates are not represented. The extended preview uses the firmware's integer pattern sampler with an independent animation clock; brightness remains illustrative because it cannot know optical output, the hardware current limiter or safety overlays. The desktop effect catalog groups 41 named presets by group or spatial mapping and hides the separate mapping/pattern controls unless a custom effect is selected. Custom combinations and all wire IDs remain unchanged; selecting a preset never sends a hardware command.

`FXGROUP SET` retains its original arguments. For layouts >=11 it additionally requires eight X/Y pairs after the eight angles, all bounded to the canvas margins (40..515, 40..453). Readback adds `XY=x1,y1,...,x8,y8` only for spatial layouts. Apply/Save verifies all coordinates before saving. Named RGB profiles preserve geometry; older firmware is not sent unsupported layouts. ESP32 renders autonomously, including opt-in boot, without Windows or continuous RGB streaming. All frames still pass through existing current-limit and warning-overlay logic. NVS group records migrate on read from GRP1 to GRP2 in RAM, and the first explicit group save writes GRP2. Older firmware safely ignores the newer record, so export or restore compatible scenes before downgrading. No flash writes occur during rendering or dragging.

## Expanded catalog: FXMAX=30, FXLAYOUT=24

The 12 new native patterns are Dual comet, Collision, Pulse train, Color bands, Theater chase, Twinkle fade, Fireflies, Meteor shower, Ocean, Neon trail, Color shift, Interference. They work on a single zone, the existing 19 geometry mappings, and six new spatial mappings: spiral (19), distance from a cross (20), distance from the upper-left corner (21), checkerboard (22), orbiting focal point (23) and rotating projection plane (24). The moving fields compute their orientation once per channel from the same firmware tick and speed; the direction option reverses their angular motion as well as the pattern index. All six use physical LED X/Y, not channel order. The orbit and plane run even with Gradient as their pattern. Geometry IDs and pattern IDs of existing scenes remain unchanged; no record or command format change. Windows previews new algorithms using the same fixed-point formulas (independent clock and hardware brightness). A group draft or profile requiring a higher FXMAX/FXLAYOUT is rejected before sending writes. The preset catalog contains 41 named combinations. The existing brightness/current limit, safety overlays and explicit NVS persistence are unchanged. Downgrading firmware with unsupported saved scenes can invalidate those scenes; export a compatible profile first.
