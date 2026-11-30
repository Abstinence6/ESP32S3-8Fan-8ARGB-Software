# Serial protocol v5 (921600 baud, ASCII control + binary ARGB)

## v8 — PC-managed ESP32 settings, USB protocol v5

Windows PC GUI is the supported provisioning interface. It reads stored
Wi-Fi/MQTT/ARGB config, writes validated changes and waits for firmware
acknowledgement plus readback. No secret is included in status output.

- `WIFI CONFIG?`: `WIFI_CONFIG ENABLED=<0|1> CONNECTED=<0|1> SSID_HEX=<hex|-> PASSWORD_SET=<0|1> IP=<ip|->`.
- `WIFI SETHEX <ssidHex> <passwordHex|KEEP|->`: UTF-8 bytes encoded in HEX.
  `KEEP` only for same SSID; `-` is an explicitly open Wi-Fi network.
- `MQTT CONFIG?`: `MQTT_CONFIG ENABLED=... CONNECTED=... HOST_HEX=... PORT=... USER_HEX=... AUTH=... DISCOVERY=... TOPIC=...`.
- `MQTT BROKER <host> <port>` saves broker without implicitly enabling MQTT.
  `MQTT AUTHHEX <userHex|-> <passwordHex|->` saves credentials.
  `MQTT HA ON|OFF` persists Home Assistant Discovery selection.
  `MQTT ON|OFF` and `MQTT CLEAR` explicitly activate or erase the broker.
- `STRIPCFG? <1..8>`: returns `STRIPCFG CH=1 LEDS=... REVERSE=... BRIGHT=...`.
  Existing `CONFIG <ch>`, `ARGBSTATUS`, `HTLIST?`, `HTMAP?` and
  `HTMODE?` provide the remaining editable settings.

Wire HEX is delimiter-safe but **not encryption**; USB must be trusted and
unencrypted TCP MQTT remains for trusted LAN only. Power-critical GPIO and
DC safety interlocks are compile-time/physical and intentionally not
writable by arbitrary Windows commands. See [PC_CONFIGURATION.md](PC_CONFIGURATION.md).
All regular commands and responses are single-line ASCII, except for multiple-line status/calibration result streams. ARGB pixel frames use binary packets on the **same** serial connection. Fan channel numbers are **1..8**. Send only one command per line, terminating with `\n`. Other MCU replies may arrive asynchronously while a calibration is running.

## Commands

| Command | Example | Effect |
|---|---|---|
| `PING` | `PING` | Response `PONG 2` |
| `LEDS` | `LEDS` | Response `LEDCOUNTS <n1> ... <n8>` for physical ARGB pixel counts |
| `STATUS` | `STATUS` | Returns 8 `CH ...` lines |
| `TEMP <fan> <deciC>` | `TEMP 1 487` | Update fan 1's measured temperature to 48.7 °C, refreshing 10 s heartbeat |
| `CURVE? <fan>` | `CURVE? 1` | Read 5 curve points from flash |
| `CURVE <fan> <temp pwm> ... x5` | `CURVE 1 20 30 30 40 45 60 60 80 75 100` | Validate and store an ordered five-point curve in NVS |
| `CAL START <fan>` | `CAL START 3` | Start ascending calibration, learn start duty and a conservative run floor |
| `CAL SMART <fan>` | `CAL SMART 3` | Ascending and descending calibration, learn independent start/run duties |
| `CAL CANCEL` | `CAL CANCEL` | Stop current calibration without saving |
| `CAL GET <fan>` | `CAL GET 3` | Read last completed calibration stored in NVS |
| `AUTO <fan>` | `AUTO 3` | Return fan to automatic curve mode |
| `ALLAUTO` | `ALLAUTO` | Automatic mode on all 8 fans |
| `FAN <fan> <percent>` | `FAN 3 60` | Manual PWM override (ignores temp watchdog) |
| `ALLFAN <percent>` | `ALLFAN 100` | Manual override on all channels |
| `FANPWM?` | `FANPWM?` | Read the global fan supply PWM frequency, limits and build default |
| `FANPWM <Hz>` | `FANPWM 1000` | Apply and save a shared frequency within the reported LEDC hardware range |
| `LED`, `ALLLED`, `OFF`, `ALLOFF`, `RAINBOW`, `BRIGHT` | `LED 3 255 0 0` | ARGB commands (unchanged) |

Temperatures must be integers from 0 to 1250 (0.0–125.0 °C). Each curve has five temperature points in 0–125 °C, strictly ascending, and PWM 0–100%, nondecreasing. NVS is written for explicit configuration changes or completed calibration, never by streaming temperatures or `STATUS`.

## Temporary ARGB first-pixel calibration

`VERSION?` advertises `LEDCAL=1`. `LEDCAL <channel> 1` displays only the
first physical LED of the selected strip in white at identification brightness,
independent of `REVERSE`; `LEDCAL <channel> 0` restores the underlying scene.
Replies are `OK LEDCAL CH=<1..8> ON=<0|1>`. The overlay expires after 60 seconds,
is not stored in NVS and does not modify RGB mode, brightness or effects.
Safety warning overlays and the global lighting/standby gates retain priority.
`IDENTIFY` still blinks the entire selected strip. Only one identification
or calibration overlay can be active at a time.

The PC case map uses a common visual scale (one unit per mm of its reference
mATX drawing); fan frame sizes 80/92/120/140 mm are local visual settings,
not a firmware geometry or GPIO change.

## Per-channel PWM floors (including fans without TACH)

Firmware advertises `FAN_FLOOR=1`. Send `FANFLOOR 1 35 20` to set the
starting and running floors in percent. Each field accepts 0–100 or `AUTO`
(use measured calibration where available, otherwise no added floor).
Two explicit values require start >= run. Effective startup is never lower
than the effective running floor. The reply is `OK FANFLOOR_SAVED`;
`CONFIG 1` reports `PWMSTART` and `PWMRUN` (-1 means AUTO) plus
`EFFECTIVE_START` and `EFFECTIVE_RUN`. Original START/RUN and CALIBRATED
continue to describe RPM calibration, not a fabricated tach result.

Explicit floors are stored per channel in independent validated NVS records.
They do not change learned RPM samples and survive profile changes/reboot.
For a two-pin fan the controller cannot verify rotation: on a zero-to-nonzero
automatic PWM transition it holds the starting floor for one second, then
allows the running floor. A requested zero may still stop a fan. The raw
manual commissioning mode remains raw; thermal, sensor, stall, master and
DC-driver guards retain priority. Recheck manually chosen floors after a
motor, drive topology or PWM frequency change.

## Physical 2.5D PC case layout (desktop only)

The ARGB workspace can show the case from the side, front, top and in isometry.
The same eight fan placements are shared between views. Coordinates are
millimetres: X rear to front, Y glass to motherboard tray, Z bottom to top.
Choose a mounting plane (front/rear/top/bottom/side/tray), CPU cooler or
free placement, fan size (80/92/120/140 mm), position and intake/exhaust.
CPU placement starts near the illustrative motherboard socket and permits
free XYZ coordinates and independent global X/Y/Z rotations (0–359 degrees,
in X then Y then Z order). This is separate from the existing first-LED angle.
Orthogonal views allow dragging within the mounting plane or freely for CPU,
free fans and bars, with optional 10 mm snapping. Isometry is for selection
and preview; numeric fields allow precise placement.

Each installed ARGB channel may be shown as a ring on its corresponding
fan or as one independent rectangular bar. A bar retains its own XYZ
coordinates, global rotations and an arbitrary integer length (1–1000 mm).
All bars share a 12 mm width and 5 mm thickness; existing valid v2 records
are normalized to that cross-section on load without changing their length
or rotation. Position is clamped only if needed for the new dimensions.
The fan on the same numbered FAN output remains
independently positionable. The existing LED count, channel colors, group
order and identification commands are reused; the green marker indicates
the DIN end, and first-pixel calibration illuminates the first bar LED.
Bars that cannot fit are shown with a warning, not silently resized. There
are still eight physical ARGB outputs, not additional virtual hardware.
The 2.5D ring/bar effects are representative previews of the existing
channel output, not a new per-pixel XYZ firmware mapping.
The original generic chassis template (450 x 210 x 450 mm) and 25 mm fan
thickness are illustrative. The case dimensions dialog offers a Vinga Elegant
preset of 391 x 205 x 325 mm (depth x width x height), based on published
external dimensions; measure the interior for accurate placement. The preset
only fills the dialog: it changes geometry after confirmation, never on load.
The reference mATX PCB remains 244 x 244 mm and is anchored near the upper
rear mounting area, with CPU socket, RAM and GPU following the same origin.
The nominal front/top PSU envelope is 86 x 150 x 140 mm; the position is
illustrative, not verified against a measured chassis.

Physical placements are cached locally as caseGeometryV1 and synchronized with ESP32 when META_NVS is supported, separate from
caseLayoutV1 (the existing firmware-compatible XY effect geometry).
The physical schema v2 migrates v1 records without losing existing mounts
or positions; new rotation and bar fields are independent and included in
settings backup. Migration from the original XY-only map infers mounts once. FXGROUP readback and
profile changes cannot replace physical placements. The ARGB XY view keeps
the old layout and offers an explicit copy of the physical side projection
into the local XY draft (the bar center replaces the fan center for a bar
channel). Applying or saving a group remains the only way
to send its XY effect mapping. This does not extend the firmware protocol
to genuine XYZ spatial effects. The detailed cutaway draws a shaded chassis, mATX motherboard, DIMMs, GPU,
front-mounted PSU (where the reference chassis has room) and a representative
CPU heatsink when a CPU fan is present. Static artwork is cached per view,
size, theme and chassis geometry; movable fan and ARGB objects remain drawn
separately and selectable. The artwork is illustrative, not a CAD measurement.
The 2.5D canvas is a schematic, not a
collision/airflow simulation or an optical measurement.

## Portable desktop hardware metadata (META_NVS=1)

ESP32 stores a single versioned CRC32-protected compressed snapshot in
`case-meta-v1/snapshot`, up to 4096 bytes (uncompressed desktop limit 16 KiB).
The allowlist contains physical dimensions and XYZ placements, fan sizes,
ARGB bars, XY/group drafts, group/channel names, local installed FAN/ARGB
masks, FAN group membership, Custom curve templates and diagnostic RPM
references. These are editor/diagnostic data, not native cooling settings.
All normal firmware settings remain independent. No Wi-Fi passwords, MQTT
credentials, host sensor routes, app rules, executable paths or telemetry
history are included. The controller never executes the opaque payload.

- `META?` -> `META STATE <size> <crc32-decimal>` (0 0 = empty).
- `META READ <crc> <offset>` -> `META DATA <crc> <offset> <hex>` (up to 96 bytes).
- `META BEGIN <base-crc> <size> <new-crc>` -> `META ACK <new-crc> 0`.
- `META CHUNK <new-crc> <offset> <hex>` -> `META ACK <new-crc> <next-offset>`.
- `META COMMIT <new-crc>` -> `OK META_SAVED <new-crc>`.
- `META CANCEL <new-crc>` aborts matching staging. Inactivity >15 s expires it.
- Failure: `ERR META invalid/conflict/NVS`. A stale base CRC prevents overwrites.
  No flash writes before COMMIT; incomplete/invalid uploads preserve the last
  valid record. Identical payloads skip NVS writes. All request lines fit 240 bytes.

Desktop discovers the capability in VERSION?, reads the controller on
connection, checks checksum and validates the whole payload before restoring
editor state. The first migration into an empty ESP requires **Save to ESP**.
Once synchronized, desktop changes are saved after 2 s of inactivity and
at least 15 s between automatic writes. Success requires COMMIT acknowledgement
and state readback. Offline edits after a prior sync require explicit read/save
choice instead of a silent overwrite. Previous local metadata is retained for
recovery when a different device snapshot is loaded. Older firmware and
disconnected operation retain the local cache. Runtime effects, active curves
and GPIO assignments are not changed by loading metadata. The existing LAN
transport trust model also applies to these commands. The keyless browser
uses POST /api/meta and the same shared record/CRC; a web upload and console
upload cannot interleave. Connected desktop clients probe the revision every
4 s when clean and defer restore while a modal/drag/group edit is active.

## Runtime fan PWM frequency

`VERSION?` advertises `FAN_PWM_NVS=1` when these commands are supported and
reports the applied frequency as `PWM_HZ=<Hz>`. Clients must check the
capability before sending frequency commands; older clients may ignore it.

```text
FANPWM?
FANPWM HZ=1000 MIN=153 MAX=156555 DEFAULT=1000
FANPWM 500
OK FANPWM
FANPWM?
FANPWM HZ=500 MIN=153 MAX=156555 DEFAULT=1000
```

The reported range is inclusive and accepts decimal integer Hz only. It is
derived from the actual XTAL clock and LEDC divider at the configured duty
resolution, not an experimental fan-frequency cap. With the pinned
Arduino-ESP32 2.0.17 / IDF 4.4.7 driver, 40 MHz XTAL and 8-bit duty, accepted
requests are 153–156555 Hz. At the upper end divider rounding gives a maximum
physical output of 156250 Hz; `HZ` remains the nominal requested/stored value.
Clients must use the advertised `MIN`/`MAX`, including when connected to an
older firmware that reports a narrower range. There is one
frequency for all enabled fan channels; each channel retains independent duty
control. `DEFAULT` is the compiled default (250 Hz in standard builds,
1000 Hz in N16R8 DC builds), not a second active setting. `FANPWM?` never
writes NVS. Reapplying the current frequency also avoids flash writes.
During a frequency change, outputs briefly demand 100% while timers are
reconfigured, then restore their safe duties. Reported Hz is the nominal
configuration, not an oscilloscope measurement.

A changed frequency is applied immediately and saved in the `cooling-v1`
NVS namespace. The saved frequency is restored at boot without a PC. The
controller rejects changes during calibration with
`ERR FANPWM calibration busy`. A frequency with no valid hardware divider
returns `ERR FANPWM unsupported frequency` before modifying duty, calibration
or NVS. Malformed commands return `ERR arguments ...`. Large integer requests
are checked without overflowing the driver's frequency-times-resolution math.

Before changing frequency, firmware durably clears every channel's RPM
calibration, learned minimum starting/running duty and enabled PID. Fixed-RPM
channels return to Auto. Saved temperature curves, fan types, PPR and thermal
or stall thresholds are preserved. On first upgrade, a missing frequency
record invalidates legacy calibration before establishing the build default;
corrupt records use the same conservative recovery. Recalibration is required
before PID/fixed-RPM operation.

`ERR FANPWM ...` indicates the write did not complete. Frequency rollback is
attempted after hardware/storage failure, but already invalidated calibration
is not revived. If hardware rollback cannot restore a consistent frequency,
outputs remain at full duty and `FANPWM?` reports hardware unavailable until
recovery. Clients must re-read configuration after errors and report success
only after `OK FANPWM` followed by matching readback. The existing DC hardware
interlock, temperature watchdog and fault handling remain in force.

## Replies

- `OK`, `OK CURVE_SAVED`, or `ERR ...` for a command.
- `CH 1 FAN=55% RPM=1270 TEMP=487 MODE=auto SENSOR=ok` — current fan state, temperature in deci-Celsius. `SENSOR=stale` means fail-safe PWM=100% in auto mode; `MODE=manual` intentionally overrides temperature control.
- `CURVE 1 20 30 30 40 45 60 60 80 75 100` — stored curve.
- `CAL_STARTED 3` — calibration started.
- `CAL_POINT 3 5 400` — current calibration's step 5% PWM -> 400 RPM.
- `CAL_SAVED 3` — complete calibration was written to ESP32 NVS.
- `CAL_MIN 3 35 20` — persisted startup PWM 35% and running floor 20%.
- `CAL_ERROR 3 NO_STOP`, `NO_VALID_START`, `UNRELIABLE_TACH` or `STORAGE` — no new calibration saved; previous profile retained.
- `CAL_CANCELLED 3` — stop without saving.
- `CAL_RESULT 3 5 400` — saved calibration samples emitted by `CAL GET 3` (21 lines), followed by `CAL_END 3`.

The computer collects temperatures using LibreHardwareMonitor (or another user-space provider) and streams selected values every ~2 seconds. A channel that receives no fresh temperature for >10 seconds automatically goes to 100% duty. PC sensor selection is saved on the PC, curves and calibration are saved on the ESP.

## Calibration algorithm

1. Warm up the selected fan at 100% PWM for 1.2 s, then set it to 0%. Require a full 3.5 s without TACH edges or nonzero RPM; abort after four windows if it cannot be confirmed stopped.
2. Sweep 0–100% in 5% steps, holding each point for 3.5 s. SMART also sweeps 100–0%. The first ascending point with plausible RPM at or above max(60 RPM, configured stall threshold) determines startup; the first such descending point determines the running floor. START uses its ascending minimum for both floors.
3. Persist the RPM table and thresholds together only after success. Read them with `CONFIG <ch>`: `CALIBRATED=1 START=35 RUN=20` (values are per-channel examples). The PC refreshes CONFIG and CAL GET on CAL_SAVED.
4. Auto and fixed-RPM mode clamp positive requests to START until reliable rotation, then RUN. A zero request stays zero. Explicit manual PWM remains available for commissioning. All thermal, freshness, DC interlock and stall protections take priority.
5. On failure or cancellation, leave the prior calibration unchanged and return the channel to its previous mode with the existing full-power recovery. Other channels continue normal operation.

RPM accuracy still depends on correct PPR, electrically valid TACH and the qualified DC power stage. Measurements have 5 percentage-point resolution. Recalibrate after changing PWM frequency, fan or PPR.

## E1.31 bridge and USB binary RGB frames (v3)

See [OpenRGB setup](OPENRGB.md). OpenRGB transmits eight E1.31 universes (UDP 5568) to the desktop GUI, one universe per output. The GUI reads RGB data from sACN DMX channels 1–510 (DMX start code 0) and sends it to the ESP with a compact binary frame. **Thermal ASCII control remains active on the same serial port.**

Wire bytes (little-endian counts/CRC):

```
A5 5A | output 1..8 | count_lo count_hi | R0 G0 B0 R1 G1 B1 ... | crc_lo crc_hi
```

`count` is **1–170 RGB pixels**, no more than the `kArgbLedCounts` for the output. The CRC is **CRC-16/CCITT-FALSE** (poly 0x1021, init 0xFFFF), calculated over the output byte, 2 count bytes, and RGB bytes only (excluding sync marker and CRC bytes). The ESP drops an invalid CRC packet. It also safely discards oversized/incomplete frames; unfinished binary frames expire after 300 ms idle. The USB baud rate is **921600** for RGB streaming. On `LEDS` the ESP returns eight lengths, allowing the GUI to crop frames to the exact physical strip lengths; it refuses to stream until counts are known.

Example: output 3, two RGB pixels `(255,0,0)` and `(0,255,0)`:

```
A5 5A 03 02 00 FF 00 00 00 FF 00 D0 ED
```

The ESP displays incoming RGB values in **External** mode and automatically uses brightness 255 on first external frame. External packets affect only lighting, never fans. Legacy `LED`, `RAINBOW`, `OFF` commands remain available.

**Important compatibility:** v3 desktop and firmware must be updated together; older serial applications running at 115200 baud will not communicate correctly.

## Universal 2/3/4-pin fan protocol (v4)

- `TYPE? <ch>` returns `TYPE <ch> SET=<2|3|4> DETECTED=255 RPM_OK=<0|1> DC_HW=<0|1>` (no connector sensing; DC_HW is compile-time validation, not measured presence).
- `TYPE <ch> 2|3|4` saves a user-confirmed connector mode; 3-pin is default on fresh NVS. `TYPE <ch> AUTO` is rejected (no hardware detector). 2/3-pin power PWM is held at 100% until the smart key is verified and `FAN_DC_PWM_VALIDATED=1` is built into firmware.
- `CONFIG <ch>` now contains `TYPE` and `DETECTED`; `STATUS` adds `TYPE` and `RPM_OK`.
- Type changes invalidate RPM calibration for that channel. A 2-pin fan has no TACH: RPM, PID and tach-based stall detection are unavailable.

See [FAN_MODES.md](FAN_MODES.md) for physical jumper wiring, frequency validation and limitations.

## v4.1: Operational safety and read-only diagnostics

- `ALLFAN <pwm>` is now **all-or-nothing**. It checks that every one of the eight channels can apply the requested duty before changing any channel; with the default `FAN_DC_PWM_VALIDATED=0`, `ALLFAN 35` returns `ERR fan control blocked` and changes nothing. `ALLFAN 100` remains permitted. A single disallowed `FAN n p` is rejected with the same error and does not enter Manual mode.
- `ALLAUTO` is also rejected while a calibration is running, preventing a partial mode change.
- `HEALTH` reports the state of all eight channels, terminated by `HEALTH_END`. `HEALTH <ch>` reports one channel (also terminated by `HEALTH_END`) without changing PWM, modes, GPIO, fan type or temperature settings.
- Health lines have the form `HEALTH 1 TYPE=3 DETECTED=255 PWM=100 RPM=0 TACH=unseen SENSOR=stale FAULT=0 DC_READY=0 MODE=auto`.
- `TACH=seen` means *some real tach pulses have been observed since this boot or type change*, **not** that the fan is currently rotating. `TACH=unseen` can mean a missing/broken tach connection, a stopped fan, or a not-yet-spinning fan. `TACH=na` is expected for 2-pin. `TYPE` is the user-selected logical mode; `DETECTED=255` remains unknown because no identification hardware exists. `DC_READY=0` means the DC-power PWM safety interlock is active.
- After TACH has actually been seen, a later tach failure can trigger stall recovery even if the PC stops providing temperatures. At that point the controller already commands 100% duty, but it still records a stall event and attempts a safe fan restart. To avoid false alarms on unconnected channels, stall detection is not armed before the first genuine TACH sample. For 2-pin, use smart-key fault telemetry in future hardware; no TACH means no RPM/stall feedback.
- In every mode, no recent temperature update means a fail-safe request of 100% duty. **Without a validated key and physical fail-safe circuitry, software cannot guarantee actual fan power when the MCU is resetting/unpowered.**

## v5: 2/3-pin-only supply drive and MQTT

**Supersedes older 4-pin sections above.** `TYPE <ch> 2|3` is the only valid
set command; `TYPE 4` and `TYPE AUTO` are rejected. The supply PWM reference
frequency is 250 Hz, **not** the old 4-pin 25 kHz pin-4 PWM signal.
`HEALTH` now includes `TACH_VALID=0|1` in addition to the historical
`TACH=seen|unseen|na` latch. A connected 3-pin fan with untrusted pulse timing
has `TACH_VALID=0` and cannot drive RPM PID; 2-pin always reports no RPM.

NVS profile format v4 migrates old v1/v2/v3 profiles by retaining the
five-point thermal curves, but dropping RPM calibration and PID settings
because PWM-driven motor behavior depends on the changed power hardware.

`MQTT?` prints current broker and state. `MQTT HOST <host> <1..65535>`,
`MQTT AUTH <user> <password>`, `MQTT AUTH CLEAR`, `MQTT ON|OFF` manage optional
local-broker MQTT. See [MQTT.md](MQTT.md) for topic and safety details.

### Individual FAN reserve PWM

Firmware advertising `FALLBACK_CH=1` supports `FALLBACKCH <ch> <0..100>` (channels 1–8). The reply `OK FALLBACKCH_SAVED` indicates the per-channel preference was persisted; verify it with `CONFIG <ch>` and its `FALLBACK=<percent>` field. Other channels are unchanged. The default is 100%; a valid legacy common reserve is inherited until the independent record is first saved. The setting is a reserve preference, not an override of the hardware interlock, startup, stall or thermal safety. The existing conservative minimum applied duty and escalation to 100% on long sensor loss remain. Legacy global reserve commands are retained for compatibility but are no longer advertised to the desktop app.
