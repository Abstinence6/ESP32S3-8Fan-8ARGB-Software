# Optional PC PWR_SW / power-state control

**Current firmware: see v62 runtime reassignment below. The compile-time instructions are retained for legacy builds.**

The ESP32-S3 controller can optionally emulate the case power button without
blocking fan PWM, temperature fail-safe, MQTT, OpenRGB or serial streaming.

**OFF BY DEFAULT.** GPIO1 is already ARGB channel 1 and must not be reused.
There are no universal safe spare pins across ESP32-S3 board/module variants.
Choose **two physically available, unallocated GPIOs** after checking your PCB
and the module's flash/PSRAM, USB, strapping and boot pin assignments.

Add (example only, replace with electrically checked pins) to the
`platformio.ini` environment build flags:

```ini
build_flags =
    -D PC_POWER_ENABLED=1
    -D PC_POWER_GPIO=<verified_free_output_gpio>
    -D PC_SENSE_GPIO=<verified_free_input_gpio>
```

Build-time checks reject the default unassigned pins, identical pins,
out-of-range pins, GPIOs already allocated to fan PWM/TACH or ARGB, USB pins,
strap pins, UART0 pins and flash/PSRAM-reserved pins. GPIO33/34 can also be occupied on some\nmodules; they are allowed by the compile-time guard only for a hardware\nconfiguration that has explicitly confirmed these pins are free.\nGPIO selections must
still be verified against the actual board schematic.

## Electrical connections

- **PWR_SW**: `PC_POWER_GPIO` uses **3.3 V open-drain**. LOW means a button
  press; HIGH means high impedance (release). Prefer an **isolated optocoupler**
  or correctly designed open-collector transistor connected **in parallel**
  with the case PWR_SW contacts. Do **not** inject 3.3 V into the motherboard
  header, and do not assume the motherboard PWR_SW voltage is GPIO-safe.
  When directly wiring, verify maximum voltage, pull-ups and common GND.
- **Sense**: `PC_SENSE_GPIO` must receive a clean **0–3.3 V digital signal**
  through suitable isolation/level translation from PLED or another valid
  power-state indicator. **Never connect 5 V or 12 V PLED directly** to ESP.
  The input needs external bias to a known OFF level.
- ESP32 must have an independent standby supply that remains powered
  whenever motherboard standby voltage is present. Use a suitable protected
  power source; do not count on a USB port that shuts off with the PC.
- If power-state sensing is unavailable, requests remain disabled.
  On boot the open-drain output is released; no simulated click occurs.
  A physical external pull-up/driver design must prevent a false press
  before firmware starts.

## Serial commands (921600 baud)

- `PC STATUS`: read `PC disabled|unknown|on|off BUSY=0|1`.
- `PC ON`: 300 ms simulated press only if sensed OFF.
- `PC OFF`: 300 ms simulated press only if sensed ON.
- `PC FORCE`: 6 s hold only if sensed ON.
- Requests are rejected when disabled, state unknown, already busy, or
  for at least 1 second after the previous press.
- Power-state filtering: ON after 100 ms, OFF after 2 seconds.
  This is *status*, not a guarantee the motherboard accepted the command.
- The feature never rewrites fan settings, resets the ESP or issues an
  automatic power command on boot, COM connect, Wi-Fi loss or API outage.

This is a companion to the user's ESPHome example adapted for the **ESP32-S3
firmware**, not an ESPHome configuration for the ESP32-C3. It is accessible through Serial, the Windows companion and, when enabled,
MQTT/Home Assistant Discovery. The MQTT bridge publishes a PC Power binary
sensor and three **momentary buttons** (On, Off, Force Off) with guarded
commands via `<device-base-topic>/pc/set`. MQTT must be explicitly configured
on a trusted local broker; do not publish retained commands to that topic.
The Power On/Off commands are guarded by the sensed current state.
Avoid exposing the MQTT broker to untrusted network clients.

## Desktop v60

The Windows PC Power page is visible again. Power commands remain guarded by the reported PC state, connection, explicit confirmation and firmware protection. The GPIO workspace shows compiled PWR_SW and sense assignments from the VERSION response (older firmware may not report them). These pins are not runtime GPIO/NVS fields. A build with PC_POWER_ENABLED=0 reports disabled; no pin is auto-assigned. The default N16R8 R2 map consumes 24 permitted GPIOs and leaves at most GPIO38, which may have a board LED attached; there is no safe two-pin default. A different verified physical routing or additional hardware is required before enabling the feature. Local temperature sensor GPIO editors share the GPIO workspace; existing sensor feature flags are unchanged.

## v62 — Reassign spare FAN/ARGB GPIO at runtime

**OFF BY DEFAULT**, but no recompilation is needed on the new firmware. The GPIO editor can release unused FAN PWM/TACH pairs and individual ARGB outputs. Select "Не використовується" (wire value 0, never GPIO0), choose two distinct free PWR_SW / PLED pins, save, and verify readback. The entire map is validated and persisted atomically. The applied routing changes only on reboot. Physically disconnect the unused peripherals and wire the new isolated/level-shifted interface with power off. Never repurpose a pin on a connected fan driver or LED strip without checking the schematic.

Example for the verified R2 logical pin list (not a wiring instruction): releasing FAN8 PWM GPIO14 and TACH GPIO13 permits those pins to be selected as PC roles, while ARGB8 remains independent. Releasing ARGB6 GPIO7 can make it available for DS18B20 or an ADC NTC, after reboot. DS18B20/NTC keep their separate existing validated NVS settings; use the firmware-reported available-pin lists after the saved map becomes active. NTC only accepts valid ADC GPIO1–18 excluding GPIO3. GPIO38 may have a board LED.

New GPIO_ROLE_NVS=1 firmware accepts GPIO PC <power|0> <sense|0> within GPIO BEGIN/COMMIT. GPIO? returns GPIO PC followed by both saved pins; VERSION? reports actual applied pins plus independent FANMASK and ARGBMASK. CHMASK remains the conservative legacy intersection. Both PC pins must be unassigned or both assigned, and a FAN's PWM/TACH must be released together. Existing safety, pulse timing and confirmation remain. Sensor pins, active and saved maps, boot straps, flash/PSRAM, UART and USB are mutually checked. New N16R8 operational images include optional local sensor support, with no new automatic sensor assignments.

PIN1 record v1 is read without migration; extended maps use v2 at the same CRC offset. Older firmware cannot interpret v2 and will fail closed. **Before any downgrade, disable/release auxiliary sensors, restore a complete compatible GPIO map and verify reboot with the new firmware.** A normal complete map is saved in legacy v1 format. Factory reset is refused while a sensor occupies a required default pin. Do not downgrade with repurposed wiring connected.



## Desktop navigation — MQTT power control

The standalone PC Power tab has been removed. Configure PWR_SW/PLED in Settings → GPIO and MQTT in Settings → MQTT / HA. With verified wiring, both pins applied after reboot, an ESP32 powered even while the PC is off, and an active broker connection, Home Assistant Discovery exposes the PC Power On button. Alternatively publish ON to the actual device base topic followed by /pc/set (retain=false); /pc/state reports ON, OFF or unknown. No running Windows application is required. The existing firmware state and busy interlocks, MQTT Discovery and serial diagnostics are unchanged. Do not retain power commands.


### Native USB UART0 pin reuse (GPIO_UART_FREE=1)
The Native USB application allows GPIO43 and GPIO44 as runtime digital pins. UART builds still reserve both. The default R2 map is unchanged: PWR_SW=38 and PLED=44 can be assigned together without releasing a FAN/ARGB channel. GPIO43 may be selected for PLED but never for PWR_SW because boot ROM/bootloader UART TX can drive it before the application's open-drain initialization. Use only after checking that no USB-UART bridge or other circuit drives these pins. GPIO43 external circuitry must tolerate boot TX activity; use suitable isolation/series protection for inputs. NTC cannot use either pin (no ADC). All active/saved map and sensor collision checks remain in force. Reverting to older firmware requires restoring a compatible pin map first.
