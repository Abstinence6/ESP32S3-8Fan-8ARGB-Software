# Advanced controls

## Resonance avoidance
The desktop resonance editor and the prototype resonance chart were removed in UX v71. Firmware behavior and existing saved ranges are unchanged. The serial console remains available for maintenance: read with RESON? <ch>, or clear both ranges for a channel with RESON <ch> 0 0 0 0 and verify the readback. The firmware accepts up to two nonoverlapping inclusive bands (60–20000 RPM; 0/0 disables). Each channel has a separate checksummed NVS record; no writes occur during control. Auto/fixed-RPM only; manual PWM, calibration, start/fault and temperature fallback guards take priority. Requires a calibrated three-wire fan, valid TACH and qualified DC driver. The controller uses calibrated duty-to-RPM estimates to choose the next higher safe target/duty. If no safe higher duty exists, 100% is retained. Downward ramps may step across a band, but never below the already filtered demand. A motor can physically traverse a resonance during acceleration; the feature is not an acoustic measurement, guaranteed exclusion of actual RPM, or replacement for thermal safeguards. Recalibration and physical measurement are required after fan/PWM changes; bands remain stored but are suspended when calibration or TACH is invalid. Two-wire fans cannot enable bands. Readback READY is a snapshot of calibration/TACH/driver eligibility, not proof of silence.

Serial: `RESON? <1..8>` and `RESON <ch> <low1> <high1> <low2> <high2>`. Capability RESONANCE=1. Existing fan calibration NVS layouts unchanged.

## Home Assistant
See [HA_EXTENDED.md](HA_EXTENDED.md). MQTT changes are runtime-only, and no new PC power path is added.

## Local web dashboard (WEB_KEYLESS=1)

Supported N16R8 operational builds start HTTP automatically when Wi-Fi
connects. Open `http://<ESP32-IPv4>:8080/` directly, with no login or key.
The old key namespace is ignored; `WEB ON` and `WEB OFF` (USB only) set a
persistent enable flag, `WEB?` reports status/IP. The new flag defaults ON
after updating. Settings → Wi-Fi → Web interface opens the numeric IPv4 URL.
HTTP is unencrypted and unauthenticated: use only a trusted/isolated LAN,
never forward 8080 or 8766 to the internet. Requests must name the actual
numeric IP:8080 as Host; POSTs need the public X-FanARGB-Local: 1 header
(no secret, no CORS/OPTIONS support) to resist cross-site browser writes and
DNS rebinding. This does not authenticate other LAN clients.

The dashboard reports firmware version, PWM, reliable RPM, fresh temperature,
fan faults, ARGB status and groups. Runtime commands still pass the guarded
MQTT allowlist; no generic serial execution, credentials, OTA, PC power or
temperature injection through HTTP. The layout tab edits the same
`case-meta-v1/snapshot` as the Windows app. Four projections share millimetre
coordinates; dimensions, fan size/mount/position/airflow/rotation, independent
ARGB bar length/position/rotation, names and installed masks are portable.
The SVG chassis is illustrative, not a pixel-identical Qt renderer.
`POST /api/meta` accepts only the bounded META protocol (up to 239 bytes,
plain ASCII) and returns the exact META response line as text. Both clients
use the same CRC compare-and-swap transaction; unfinished uploads do not write
NVS. Browser CompressionStream/DecompressionStream with deflate is required.
No external JS/CDN is needed. On a blank controller, use the browser Create
layout button or migrate the Windows cache once. Clean clients poll remote
revision (browser ~3 s, desktop ~4 s), automatically read changed data;
simultaneous edits require a deliberate resolution, never silently overwrite.
Autosave after edits settle and at least 15 s between automatic writes.
Applying metadata never changes live fan, GPIO or effect state. XY effect
drafts and other desktop metadata are preserved when the browser edits the
physical layout. Bounded nonblocking sockets and 3-second request deadline
remain in effect; service is suspended during OTA. Real hardware/browser
validation is still required.

## PC-dependent standby (PCSTBY=1)
Optional, disabled by default. Source: sustained PLED low (5 seconds), Serial/LAN inactivity, or both. There is no ICMP/network PING probe. Incoming USB/LAN port bytes (including fragmented text/binary frames) renew the activity timer; ordinary host polling counts, but MQTT, sACN and the ESP32 web UI do not. Malformed traffic may postpone shutdown; it is never evidence of OFF. An active PLED input is required for modes 1/3. Verify the input, including sleep/blink behavior and isolation, before enabling. The PLED-only mode trusts the wired state even without the PC app; the combined mode requires low PLED and silent host port. A high PLED sample immediately cancels the PLED shutdown decision. Port activity wakes the port/combined modes. The config persists in a separate verified NVS record; boot default is disabled when absent/corrupt.

`PCSTBY SET <mode:0 disabled,1 PLED,2 port,3 both> <silence 15..300 seconds> <cooldown 30..600 seconds> <targets:1 ARGB,2 FAN,3 both>`. `PCSTBY?` shows config and gate/readback state. ARGB pauses immediately on the confirmed condition; fans retain normal cooling during cooldown, then request stop. Port silence alone never waives missing-temperature protection: fresh safe temperature data is required, e.g. DS18B20/NTC or MQTT. A confirmed physical PLED OFF after cooldown permits missing PC-source telemetry, but not known critical heat, faults, unavailable DC hardware, configured local sensor failure or stale external MQTT readings. This is an explicit opt-in trust of the hardware power signal; disconnected/miswired PLED cannot be distinguished from a powered-off PC. Fan safety overrides keep 100% if any guard fails. HA master requests and existing scenes/individual modes are independent. Wake releases only the standby gate and resumes current individual settings, with fail-on while host temperatures are absent. Existing ARGB diagnostic overlays retain priority. Neither USB power nor fan/LED supply is disconnected electrically. The controller must stay powered to detect wake. No automatic changes to GPIO assignments.
