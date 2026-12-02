# Validation plan for the separated repositories

This repository contains the active Windows companion. Firmware sources and
native tests are maintained in [Firmware](https://github.com/Abstinence6/ESP32S3-8Fan-8ARGB-Firmware),
and board sources in [Hardware](https://github.com/Abstinence6/ESP32S3-8Fan-8ARGB-Hardware).
Record the exact commit of each component used in an integration test.
Older implementations remain accessible through Git history. A successful
software CI run does not establish hardware qualification.

## Automated validation

1. In Software, install `pc_app/requirements.txt`, set `QT_QPA_PLATFORM=offscreen`,
   and run `python -m unittest discover -s pc_app/tests -v`. This includes
   companion helpers, profile validation, sACN, update provenance and the Qt UI.
2. In Software, run `python -m compileall -q pc_app` and verify the Windows
   bundle and release ZIP in the Windows workflow.
3. In Firmware, run `bash test/native/run.sh` and the repository's Python/web
   interoperability checks with its declared Software validation revision.
4. In Firmware, build the selected target with PlatformIO; the prototype R2
   and LC25 have separate build environments and qualification requirements.
5. Confirm Actions results belong to the exact reviewed commit in each
   repository. Check independent release discovery with different component
   versions and with one source unavailable; a Software release must not
   require a firmware asset or a matching Firmware tag.

## Selected network reliability work

- Real loopback tests verify E1.31 agent→GUI→agent ownership, GUI-first startup,
  a temporarily occupied UDP port, second-GUI exclusion and socket release on
  process exit. Offscreen Qt checks preserve the enabled preference while busy.
  A real Qt/loopback test also requires an attached controller and fresh geometry,
  releases the lease on manual/automatic disconnect, and reacquires after USB or
  LAN reattachment without changing the enabled preference. Asynchronous bind
  failures are awaited by observable state rather than a single poll assumption.
- Shared geometry tests accept exactly eight counts in 0..170; a zero disables
  that output only, and a geometry change clears old queued RGB frames.
- LAN tests use a real framed TCP peer. Discovery must verify the ID in both
  VERSION and WIFI_CONFIG, LAN API 2 and the advertised hardware target before
  exposing the socket to normal GUI control. Failed checks send only readbacks.
- mDNS tests cover actual ServiceInfo decoding, invalid advertisements,
  conflicting IDs, bounded search and resource cleanup/cancellation. Windows
  packaging explicitly collects python-zeroconf and its dependencies.
- Diagnostics distinguish protocol timeout and transport loss from the last
  observed radio state; test old firmware, missing fields, uptime wrap and
  reboot evidence. History is bounded and periodic identical polls stay quiet.
- On the real ESP/router: test DHCP address changes, blocked multicast/manual
  fallback, agent/GUI handoff under sustained E1.31, router restart and AP loss.
  Record DEVICE_ID, REASON, DROPS, ATTEMPTS, UPTIME_MS and RESET. No real-device
  stability, RF or Windows firewall result is inferred from host tests.

## Hardware-only validation — not yet performed

1. Verify GPIO mapping against the actual ESP32-S3 module and PCB; do
   not assume reference pins are safe on a different module.
2. With an oscilloscope verify the real 12 V high-side output and driver
   polarity (`board::kPwmDriverInverts`), including reset, ESP unpowered,
   brownout, cold boot and COM reconnect. A safe PC cooling deployment
   needs **fan power on** on MCU failure, guaranteed by hardware.
3. Keep `FAN_DC_PWM_VALIDATED=0` until the specific 2/3-pin motor and
   DC power switch have passed 250 Hz switching, startup/inrush,
   thermal stress, transient and fault testing. Software 100% commands
   alone cannot make a power stage fail-safe.
4. Measure the 3-pin TACH signal when fan supply is PWM-chopped.
   Validate pulse integrity, spurious edges, disconnected motor,
   stale-window handling and RPM plausibility. Two-pin fans have no TACH.
5. Verify every fan channel behaves safely if PC temperature telemetry
   stops, LHM crashes, Wi-Fi disconnects, or MQTT commands arrive
   while DC power PWM remains unvalidated.
6. Verify all eight LED outputs at the actual strip lengths, including
   5 V power injection, level shifters, current consumption and total
   ARGB current budget, then stress OpenRGB E1.31 traffic.
7. Test local E1.31 over the companion bridge and direct Wi-Fi
   separately. Confirm UDP cannot modify fan-control safety guards.
8. Test MQTT/Home Assistant discovery, eight fan controls and sensor
   reporting with a real broker, including loss/recovery and invalid
   commands. Keep the broker on a trusted network.
9. Test Windows GUI + background agent together. Exactly one process
   must own the USB port, while fan sensor updates continue.

## v8.2 software reliability checks

- [x] Host tests verify that USB and DS18B20 temperatures preempt MQTT and that
  telemetry reports SOURCE, AGE_MS and FAILSAFE without changing fan output.
- [x] MQTT staging tests cover no NVS writes before COMMIT, exactly one write,
  simulated write failure, retry, reboot persistence, cancel and no-op updates.
- [x] Python diagnostics parser tests cover source attribution, age and malformed
  input, retaining compatibility with older HEALTH responses.
- [ ] On real hardware, confirm WDT reset after a deliberately stalled loop,
  log reboot reason, verify fan power is full speed **during** reset,
  and validate boot GPIO/12 V gate behavior under brownout.
- [ ] Qualify MOSFET driver TACH and all eight 12 V channels on the intended PCB.

## Controller reliability regression checks

- A saved GPIO mapping with corrupt CRC/length must stop startup before any
  PWM/TACH/ARGB output is initialized; fresh NVS without `pins` uses the
  factory map. Restore NVS only while the cooled PC is safely off.
- GUI and headless agent must send the same valid CPU/GPU `PWRDATA` values;
  missing metrics use the `65535` sentinel.
- Eight ARGB zones are coalesced and sent with a bounded 60 kB/s RGB rate,
  leaving serial bandwidth and write priority for control commands.
- Reject ARGB budgets below the estimated total idle LED current; verify the
  actual physical current separately (software limits do not replace fuses).
- Stale temperatures must publish `unknown` to the retained MQTT topic.


## Shared PC sensor and adaptive RGB regression checks

- Foreground GUI and headless agent use the same eight-route sensor planner:
  missing/invalid primary or secondary sensors never fabricate temperatures.
- Both modes share validated CPU/GPU watt forwarding and GPU-load profile
  selection; NVS curve writes still depend on firmware acknowledgement.
- E1.31 and native OpenRGB share an adaptive scene budget (at most 25 FPS per
  changing zone, reducing the cap for eight 170-pixel strips at 60 kB/s).
- Identical frames are coalesced/suppressed, with an under-3-second keepalive
  while the source remains active. Disconnect/owner handoff drops old frames.
- RGB byte-rate limiting is still enforced in SerialTransmitter; control
  commands always have priority. Real USB and ESP rendering FPS require
  oscilloscope/bench measurement.

## New features regression checklist

- Named fan-group mask command is rejected without a qualified high-side
  driver; preflight is all-or-nothing and excludes nonmember channels.
- Background and foreground process policy chooses the same prioritized
  application, debounces changes and never logs command-line arguments.
- `RTCURVE` requires all eight valid curves before COMMIT, never writes NVS,
  expires after 20s without KEEPALIVE, and respects the existing 10s sensor
  timeout, calibration guard, TACH and thermal failsafe.
- Fan Health only flags verified 3-pin RPM trends with an explicit stable
  reference and never claims two-pin operation without a TACH sensor.
- Native effects run without Windows and use one existing RGB24 buffer per
  channel. Boot is OFF unless explicitly saved as opted in; malformed scene
  CRC restores safe defaults. Global current cap and safety overlay apply.
- Windows settings backup validates new group/application/Fan Health data and
  never imports arbitrary executable paths or authentication credentials.

## Firmware v12 sensor-reactive effects

- Native RGB tests verify Color/Bar/Brightness/Speed processing, values beyond
  range, stale external telemetry after 7 seconds, optional fresh local
  fallback and conspicuous amber missing-data indication.
- ESP32 still renders only one LED strip per scheduled render call; no new
  network or serial path bypasses the global power-estimation limiter or
  first-three-LED safety indication.
- All 8 source slots accept numeric updates through USB `RVAL` or topic
  `<base>/reactive/<slot>/set` (MQTT), never fan mode/PWM changes.
- Fresh NVS boots ARGB off; `RFX BOOT` plus explicit `RFX SAVE` enables
  optional independent playback. Malformed/CRC-damaged reactive settings
  must revert to OFF without changing older FX or cooling records.
- Host-side tests include arbitrary NWinfo CPU/GPU metrics, temperature
  assignments, invalid/future/nonfinite values and corrupt slot JSON.
- Simulate loss of Windows and MQTT with valid local fallback, and confirm
  thermally failed fans still command 100% independent of LED scene activity.

## Firmware v13 acceptance checklist

- Validate three offline snapshots' CRC, NVS no-op, failed-write rollback,
  explicit boot opt-in and safe fallback to persistent curves. If leased
  `RTCURVE` exists it takes precedence only while its 20s lease is fresh.
  Check every fan watchdog, overheating, calibration and default DC interlock
  remain active across local and MQTT profile changes.
- Home Assistant discovery advertises valid fan temperature/fault, offline
  select and estimated airflow entities. Invalid/unsaved profile selection
  is rejected, and old MQTT fan safety rules still apply.
- Audio modes are bounded 0..255, four-band packets only; no raw PCM leaves
  Windows. Test output black after 1.2s without valid audio, opt-in capture
  disabled by default, safety overlay priority, global estimated LED current
  limit and optional boot replay (silent until a new sample).
- Airflow uses only rated user input and currently reliable TACH. It must
  report unavailable for missing tach / 2-pin no feedback / no exhaust or
  intake; never change PWM or claim a measured pressure value.
- Windows offscreen GUI 1080px + 1510px layouts remain unclipped; verify the
  new offline, airflow and audio controls remain usable without hardware.
- Probe Windows loopback on a machine with both audio playback and mute:
  neither packet recording nor hidden recording shall occur. The headless
  agent must not duplicate capture while a GUI serial-proxy client owns COM.
