# External hardware temperature sensors: DS18B20 and NTC

Optional: ESP32-S3 can read a **physical DS18B20** without Windows/NWinfo
and use it as a local or backup input for any of its eight fan curves.

## Electrical safety and enablement

Disabled by default. In the Windows **Датчики → DS18B20** tab, select a
physically **unallocated, verified 3.3 V GPIO** and save it to ESP32 NVS.
The firmware supplies a list of safe, unused candidates from the active
and saved fan/ARGB maps. On the default N16R8 Prototype R2, GPIO38 and,
with GPIO_UART_FREE=1 (Native USB), GPIO43/44 are candidates if unoccupied.
GPIO43 transmits UART boot logs; verify the OneWire bus tolerates this
activity without contention. GPIO43/44 have no ADC and cannot host NTC.
UART builds keep both reserved. Check the onboard LED
and all additional wiring first. Legacy compile-time defaults remain
supported; a saved runtime setting takes precedence.

`DS18B20?` reads the active pin and permitted digital/ADC candidates.
`DS18B20 38` enables a verified GPIO; `DS18B20 0` disables it. The
`DS18B20_NVS=1` capability advertises runtime support. Configuration and
re-scanning do not require a reboot. Both sensor pins are reserved against
future fan map commits. The **Графіки** tab displays the most recent five
minutes of real local sensor samples, with gaps for invalid readings.

Wiring (normal three-wire supply, NOT parasite power):

| DS18B20 | ESP32-S3 / supply |
|---|---|
| VDD | 3.3 V |
| GND | GND |
| DQ | chosen GPIO + **4.7 kOhm** pull-up from DQ to 3.3 V |

Do NOT connect DS18B20 data to 5 V; do NOT reuse GPIOs occupied by
PWM/TACH/ARGB, USB, bootstrapping, flash/PSRAM or PC Power. The firmware
checks configured pin collisions at runtime and on boot, but cannot verify the
physical board's additional wiring. Max recommended cabling depends on
topology/noise. v7 reads up to **eight sensors with CRC-checked 64-bit ROM
addresses**, and can map each fan to its explicit ROM. With more than one
sensor present, `AUTO` is deliberately unavailable for fan control until
you select a specific sensor.

## Serial protocol (921600 baud)

- `HTEMP?` → `HTEMP ENABLED=1 VALID=1 TEMP=265 AGE_MS=100`.
  `TEMP` is in tenths of a degree Celsius and only valid if `VALID=1`.
- `HTMODE? 1` → `HTMODE 1 PC` (or `LOCAL` / `BACKUP`).
- `HTMODE 1 LOCAL` → persist DS18B20 as channel 1's **primary** source.
- `HTMODE 1 BACKUP` → use PC temperature when fresh, physical DS18B20
  after 6 s without a PC update.
- `HTMODE 1 PC` → only temperature commands from PC.

Modes persist in ESP32 NVS **only after an explicit change**. At boot,
power switching remains hardware-interlocked to 100% until a fresh
temperature is received. If the DS18B20 is absent, stale or invalid, the
normal **10-second 100% fan fail-safe** remains intact. DS18B20 updates
do not fabricate a fresh temperature.

Two-source (`DUAL`) cooling still requires a separate fresh secondary
source. For fully offline local control, disable DUAL on that fan.
The controller returns sensor state to the Windows GUI through `HTEMP?`.
The Windows agent is optional for the LOCAL source.

**Bench test temperature sensors and MOSFET driver before relying on this
for autonomous PC cooling.** `FAN_DC_PWM_VALIDATED=0` remains the default;
changing sensors does not bypass this safety guard.

## NTC thermistor (runtime setup, one input)

The operational firmware advertises `NTC_NVS=1`. NTC is disabled on fresh NVS;
no GPIO is touched until explicitly configured. Windows: **Датчики → Терморезистор
NTC**, select an unused ADC GPIO, R25, Beta, fixed pull-up resistance and measured
divider supply voltage in mV. Defaults are an example NTC 10 kOhm B3950 and
10 kOhm pull-up, 3300 mV. Do not assume these match the installed sensor.

Wiring: regulated VCC -- Rpull -- ADC node -- NTC -- GND. Add 100 nF at the ADC
node. Verify the ESP32-S3 startup ADC voltage restriction: during the first 5 ms
after CHIP_PU rises, the ADC pin voltage must be <=1.4 V or >=2.0 V. A permanent
equal-resistance divider at 25 C produces ~1.65 V and can violate this condition.
Use an external delayed excitation/isolation circuit if necessary; software
cannot enforce pre-boot analog voltage. See
https://docs.espressif.com/projects/esp-hardware-design-guidelines/en/latest/esp32s3/schematic-checklist.html#adc.

Use ADC1 GPIO1–10 (excluding strapping GPIO3) if a physical free pin exists.
In the current N16R8 default map, GPIO18 is free but is ADC2; ADC2 reads may fail
while Wi-Fi is active. The driver checks conversion status; no invalid reading
refreshes cooling telemetry. If simultaneous reliable Wi-Fi and NTC operation
is required, free a suitable ADC1 pin through a verified physical reroute or
use an external ADC in a future hardware revision. ADC2 continuous mode is not used.

`NTC?` reads the persisted configuration. `NTC 18 10000 3950 10000 3300` enables
an example configuration; `NTC 0 10000 3950 10000 3300` disables it. NVS pin
reservation rejects active/saved fan, TACH, ARGB, PC-power and DS18B20 collisions.
An active reservation also prevents GPIO map commits that reuse that pin.

The NTC has stable synthetic ID `FE4E544300000001` (not a DS18B20 ROM) and appears
in HTLIST? with KIND=NTC, alongside DS18B20 sensors (up to eight total, including
one NTC). Assign the ID in Cooling → FAN → temperature source, LOCAL or BACKUP.
It can also be selected as a local-sensor ARGB source. The ADC uses calibrated
one-shot voltage conversion and a median of five samples every second. Invalid
ADC, open/short and out-of-range readings do not refresh the cooling watchdog;
without another permitted fresh source the existing 10-second full-power
fail-safe applies. Verify accuracy, wiring and fail-safe on actual hardware.

If a sensor is disabled, any previously configured LOCAL mapping is retained
rather than silently changed. Select PC or another explicit sensor in the FAN
source dialog to restore normal operation. A missing LOCAL source remains safe.
