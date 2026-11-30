# Extended Home Assistant integration (firmware v13)

ESP32 remains the sole cooling safety arbiter. With a trusted local MQTT
broker configured and MQTT Discovery enabled, the new HA entities are:

- `Offline cooling/ARGB profile` select: Base, Profile 1, Profile 2,
  Profile 3. Profiles need explicit USB capture before being selected.
- Fan N Temperature sensor (°C). For aged/missing sources it reports
  `unknown`, never a fabricated fresh reading.
- Fan N Fault problem binary sensor.
- Estimated Intake Airflow, Estimated Exhaust Airflow, Estimated Airflow
  Balance and Estimated Airflow Tendency. Without reliable tachometer
  data for every configured fan, these report unavailable/unknown.

Direct MQTT commands:

| Topic relative to `<base>` | Payload | Meaning |
| --- | --- | --- |
| `profile/set` | `Base` or `Profile 1..3` | Select saved offline cooling/RGB profile |
| `light/N/effect/set` | `OFF/RAINBOW/EFFECT/REACTIVE/AUDIO` | Change on-device RGB mode |
| `audio/set` | `bass,mid,treble,peak` (0..255 each) | Supply numeric audio bands, fresh for 1.2s |
| `reactive/N/set` | bounded nonnegative integer, tenths | Update an existing reactive slot |
| `fan/N/temp/set` | temperature in 0.1 °C | Only if external temp explicitly allowed |

The base topic is discovered through `MQTT?` (not necessarily
`esp32fan/esp32s3`). To publish audio without the Windows app,
send unretained updates more often than every 1.2 seconds. Publishing
misleading temperature telemetry is dangerous: isolate MQTT on a trusted
LAN with explicit account/topic ACLs. ESP still treats missing temperature
after 10 seconds as full-power cooling, and never bypasses hardware PWM
validation.

## ARGB groups and native effects (HA_GROUP=1)

Each existing MQTT light reports actual on/off state, RGB when solid, brightness 0–255 and native effect. All 30 algorithms can be selected by their English names (or 1–30). The new 8 group slots are discovered as switches, effect selects, brightness and speed numbers. Groups must first be configured in Windows; MQTT cannot create geometry or save boot scenes. Unconfigured groups reject ON/effect changes; sliders only apply to a fully active group. Partial active membership is exposed as a numeric mask; the switch is ON when any member is active. Selection can start a configured group; other groups' channel ownership is respected.

| Relative topic | Payload |
|---|---|
| light/N/brightness/set | 0–255 (RAM, not NVS; independent solid/rainbow/native channels) |
| light/N/effect/set | Native pattern name or ID 1–30; existing mode commands also work |
| group/N/set | ON / OFF |
| group/N/effect/set | Native pattern name/ID, or Off |
| group/N/brightness/set | 0–255 |
| group/N/speed/set | 1–10 |
| group/N/state, effect, brightness, speed, mask | Retained observed state |

All commands are non-retained, temporary changes; disabling Discovery removes the expanded retained configuration topics. Existing group layouts, LED counts and power estimates remain authoritative. External OpenRGB/game/host controls may take ownership again. HA group names are numbered slots, not Windows-local labels. No live HA broker has been used for hardware qualification.
