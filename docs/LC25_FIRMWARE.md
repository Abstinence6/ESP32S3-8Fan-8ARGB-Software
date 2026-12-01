# Firmware for the LC25 engineering PCB

Build this board explicitly with:

```sh
pio run -e esp32s3_lc25
```

This profile targets **ESP32-S3-WROOM-1-N16R8**, 16 MB Quad-SPI flash and
8 MB Octal-SPI PSRAM (`qio_opi`), with native USB CDC/JTAG. It uses the R2
fan/ARGB pin map recorded below. The existing default prototype environment
and other deployed firmware profiles are unchanged.

## Switching frequency and hardware qualification

The LC25 680 uH / 47 uF filter has a design switching frequency of **25,000 Hz**.
The profile accepts only this frequency, both through direct controller calls
and through the shared serial/network command handler. A stored incompatible
frequency is rejected and replaced with the profile default before normal
cooling operation. No incompatible frequency is applied to LEDC during recovery.
If storage repair fails, cooling initialization fails and the fan outputs remain
at the startup full-power setting.

The discovery/readback responses include:

```text
VERSION?  -> ... HW_PROFILE=LC25 ... PWM_HZ=25000 ...
FANPWM?   -> FANPWM HZ=25000 MIN=25000 MAX=25000 DEFAULT=25000
FANPWM 1000 -> ERR FANPWM unsupported frequency
```

The supplied profile retains the default **`FAN_DC_PWM_VALIDATED=0`**. It therefore
holds 2/3-wire supply-controlled outputs at 100% and refuses partial power.
Choosing the design frequency does not mean the new board has been tested.
There is no pre-qualified LC25 release or automatic inheritance of the older
prototype's validation flag. A later, explicitly qualified build may enable
partial power after physical startup/stall, transients, thermal and fail-ON
tests; the LC25 frequency restriction still applies.

## ARGB current budget

LC25 accepts a maximum **3,000 mA total across all eight ARGB channels**.
The initial and invalid-record fallback budget remains **2,000 mA**. Runtime
requests above 3,000 mA are rejected before changing strip geometry, direction,
brightness, the active budget or NVS. The existing pixel-idle lower bound also
applies. Other board profiles retain their 20,000 mA maximum.

ARGB settings use the separate `argb-lc25-v1` namespace. A saved legacy
`argb-v4` budget cannot migrate into LC25. If an LC25 geometry/budget record
itself contains an over-limit value, the entire record is rejected before
strip initialization: the controller uses 2,000 mA, 30 pixels per channel and
normal direction. It never temporarily accepts the saved higher budget. The
invalid record is left unchanged until the next successful configuration save;
each boot applies the same safe fallback.

USB and LAN commands reach the same controller validation. For example,
`ARGBCFG 1 45 1 3000 64` is valid, while a budget of `3001` or `20000` receives
the existing `ERR ARGB config NVS` response without applying the request.
`RGBBUDGET` applies the same limit and returns its existing command error for
an out-of-range request.
`ARGBSTATUS` reports the active value as `LIMIT_MA`. The current PC application
still permits entering up to 20,000 mA for its legacy profiles; LC25 firmware
enforces its lower limit even when that generic control offers a higher value.

The limiter estimates current from pixel count and RGB values using the
existing 1 mA idle-per-pixel and 20 mA per full colour-channel model. It is not
a current measurement; the 3 A setting does not replace the PCB fuse, supply
sizing or verification of the actual LED load.

LC25 accounts for the RGB bytes last transmitted to every strip. A new
strip frame may use only the allowance left by the other seven retained
frames. A temporarily capped strip stays pending and is retried as those
frames change. Normal updates preserve the round-robin schedule and send at
most one strip, including when a bright scene moves between channels.
`ARGBSTATUS` reports limited current from transmitted RGB bytes, rounding the
aggregate estimate up rather than discarding per-pixel fractions.

After a successful NVS commit, lowering a budget first dims the existing
outputs monotonically under the old active budget, then publishes the new
limit. This configuration operation can send up to eight strip frames before
returning; failed NVS writes send none. A geometry change clears the entire
previous strip length before resizing, dims other strips if needed for the
new idle allowance, and sends a cleared frame at the new length. That path
can send up to nine frames. These bounded transfers occur only during explicit
configuration; ordinary rendering remains one strip per update. LED output
on older firmware profiles retains its existing scheduling and estimation.

## Physical pin map

| Channel | Supply PWM GPIO | TACH GPIO | ARGB GPIO |
|---|---:|---:|---:|
| 1 | 21 | 47 | 48 |
| 2 | 17 | 11 | 18 |
| 3 | 39 | 40 | 41 |
| 4 | 42 | 2 | 1 |
| 5 | 6 | 5 | 4 |
| 6 | 16 | 15 | 7 |
| 7 | 10 | 9 | 8 |
| 8 | 14 | 13 | 12 |

Native USB D- is GPIO19 (module pin13); D+ is GPIO20 (pin14).
The optional DS18B20 connector uses GPIO44 (module pin36), and remains
unassigned until explicitly configured. GPIO35/36/37 stay reserved for the
N16R8 module's Octal PSRAM.

LC25 accepts only GPIO44 or disabled for OneWire. GPIO38 and GPIO43 are
reserved for the physical PC interface even while that feature is disabled;
fan, TACH, ARGB and sensor assignments cannot reuse them. These restrictions
apply both to runtime configuration and to restored NVS records. GPIO44 is
still a bidirectional OneWire pin, not an input-only reservation.

## Optional PC power interface

The feature remains disabled/unassigned in a fresh profile. For the V3 board,
the physical assignments are:

| Signal | Module pin | GPIO | Active level |
|---|---:|---:|---|
| `PC_PWR_PULSE` into U5 LED resistor | 31 | 38 | HIGH, push-pull |
| `PC_PLED_SENSE` from U6 | 37 | 43 | LOW means PC on |

The firmware writes the inactive LOW output latch before enabling GPIO38 as
an output. A normal press lasts 300 ms; force-off lasts 6 s. PLED ON is debounced
for 100 ms, OFF for 2 s; standby shutdown requires 5 s of continuous OFF and
an ON sample immediately revokes that trust, before debounce completes.

To assign the verified board pins through the existing runtime GPIO transaction:

```text
GPIO BEGIN
GPIO PC 38 43
GPIO COMMIT
```

Reboot to apply the assignment, then confirm `GPIO?`, `VERSION?` and PC state
readback. This uses the PCB's optocouplers; the sourcing GPIO is not a direct
motherboard PWR_SW connection. A compile-time opt-in may instead specify
`PC_POWER_ENABLED=1`, `PC_POWER_GPIO=38` and `PC_SENSE_GPIO=43` in a separate
profile. LC25 rejects any other PC pin pair. No default assignment was added.

GPIO43 is also boot-ROM UART TX. The V3 schematic adds a series resistor in
its sense path to limit contention with U6 before firmware makes it an input.
The software polarity change alone cannot prevent pre-application UART activity.
PC-off network operation additionally requires the board's standby power input.

Legacy firmware profiles continue to use open-drain active-low power pulses
and active-high PC-state sensing.

## Settings migration

LC25 uses separate NVS namespaces for hardware-dependent settings:

| Namespace | Content |
|---|---|
| `pinmap-lc25-v1` | Fan/ARGB GPIO map and optional PC pins |
| `cooling-lc25-v1` | Cooling profiles, frequency and RPM calibration |
| `sensor-lc25-v1` | Local sensor pins, mapping and modes |
| `argb-lc25-v1` | ARGB geometry, total current budget, brightness and effects |
| `lan-ota-lc25` | OTA key and prior-image rollback record |

This prevents a prototype's saved 1 kHz frequency, calibration or auxiliary
GPIO assignment from being applied to the new PCB. In particular, a former
DS18B20 assignment on GPIO38 must not drive the new PC-power optocoupler.
Old namespaces remain untouched for deliberate use with the older hardware.
Configure LC25 sensor mappings, cooling and ARGB profiles explicitly; network and
unrelated application settings retain their existing storage behavior.

## OTA compatibility

The supplied locked profile advertises the distinct target
`FANARGB-OTA-V1:N16R8-LC25-LOCKED`. The PC client checks the target marker in a
valid ESP32 application image and refuses prototype images or a different DC
qualification state before upload. The firmware independently requires its
own target marker. An explicitly qualified LC25 build would use the separate
`FANARGB-OTA-V1:N16R8-LC25-DC` marker; this target is recognized by the client
but no unlocked LC25 build is supplied.

Configure a fresh OTA key for LC25. Its storage is separate so an older
prototype's saved rollback slot cannot restore incompatible 1 kHz firmware.
The first change from a prototype profile to LC25 therefore uses USB; routine
OTA updates then remain within the matching LC25 profile.

## Verification

```sh
bash test/native/run.sh
python3 -m unittest discover -s pc_app/tests -v
```

The native suite includes the LC25 profile, invalid saved-frequency recovery,
serial rejection, NVS migration isolation, default DC guard, PC pulse polarity
and PLED/standby debounce, fixed GPIO roles and rejection of conflicting saved
pin maps, together with the existing legacy profile tests. Client tests check
LC25 image identity and refusal of prototype or incompatible guard-state images.
ARGB tests run for both LC25 and legacy profiles: they restore independently
constructed 20 A NVS records, check namespace separation and atomic runtime
rejection, exercise the shared command handler using USB and decoded LAN input
streams, and inspect rendered RGB bytes for eight 170-pixel full-white strips
at the 3 A ceiling. Transition tests inspect the aggregate after every strip
transmission while moving a white frame from channel 8 to channel 1, reducing
the budget with all channels lit, and shortening an illuminated strip. They
also verify retry progress, the one-frame update cadence and no transmissions
on a failed configuration write. ESP network socket I/O is outside these native tests.
These tests exercise production C++ with Arduino/NVS adapters on the host.
They do not substitute for an ESP32 cross-build or a physical bench test.
The build workflow also compiles `esp32s3_lc25` and checks its actual OTA image
against the LC25 locked target.

Pin assignments are based on the actual PCB pad/net mapping and Espressif's
[ESP32-S3-WROOM-1/1U datasheet](https://documentation.espressif.com/esp32-s3-wroom-1_wroom-1u_datasheet_en.pdf),
Table 3-1 (GPIO38 at module pin31, GPIO43/TXD0 at pin37 and GPIO44/RXD0 at pin36).
