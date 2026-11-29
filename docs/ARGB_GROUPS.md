# PC layout, ARGB groups and game synchronization

## Case layout
The ninth desktop page (Ctrl+9) shows a schematic 2D PC case. Drag eight numbered
fans; select a fan and rotate 0–359 degrees using the angle field, ±90 buttons,
or Shift+mouse wheel. The angle is a cyclic LED offset rounded down to a whole
physical pixel, not fan RPM or airflow. The amber marker indicates the reference
position. Coordinates are PC-only; the selected group order, LED angles, reversal,
layout mode, virtual gap and effect are sent to ESP32 by explicit Apply.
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
