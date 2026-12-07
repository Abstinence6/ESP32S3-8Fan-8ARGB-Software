# Windows application for ESP32-S3 Fan & ARGB Controller

On the `light` branch, the default PC app and Windows package are [FanARGB Light](light/README.md). The rest of this page describes the legacy `FanARGBControl` desktop app on `main`; those fan, desktop, and updater features do not apply to Light.

## v8 — full ESP32 configuration via PC

From **ESP32** in the Windows app: read the current controller settings,
edit Wi-Fi with spaces/UTF-8 in SSID and PSK, MQTT with optional Home
Assistant Discovery, ARGB LED count/reverse/power budget, and fan PPR,
critical and stall thresholds. PC reads the stored settings back after
firmware acknowledgements; partial failures and timeouts are reported.
Password text is never echoed by ESP32 or persisted on Windows. The
new page requires ESP32 firmware v8+.

See [setup, persistence and safety](../docs/PC_CONFIGURATION.md).
## v7: native OpenRGB and reliable USB

- **Native OpenRGB (experimental)**: ARGB page → enable SDK server on
  `127.0.0.1:6743` after connecting ESP and reading strip counts. Add this
  host/port as a Remote SDK server in OpenRGB. One virtual device exposes
  8 linear zones, no E1.31 bridge. E1.31, native SDK and ARGB Studio do not
  run concurrently. Tested with SDK socket client; not real OpenRGB hardware.
- GUI and headless agent now serialize USB packets with ASCII priority and
  last-frame-per-zone ARGB coalescing. The existing RGB binary CRC is retained.
- Automatic USB reconnect matches a saved unique USB serial/VID/PID (or
  exact COM path+VID/PID); manual disconnect and flashing disable reconnect.
- Up to 8 DS18B20 1-Wire sensors with CRC-checked ROM mapping per fan
  (optional firmware only; disabled in default hardware build).
- Passive TACH anomalies, SQLite WAL history with 30-day retention and
  recent CSV export from Service.
- ESP32-S3 firmware image chip ID, segment bounds, XOR and SHA checks.

Instructions: [v7 guide](../docs/FEATURES_V7.md) and
[hardware safety](../docs/V7_HARDWARE_SAFETY.md).

## v6.1 reliability hardening

- Automatic Gaming/Work/Night profiles **pause** when live GPU utilization
  is missing. No missing sensor can trigger a time-of-day Silent switch.
- Any explicitly applied fan curve/profile/configuration disables automatic
  profile switching so it does not overwrite the user's manual settings.
- A failed or partial Serial write reports failure instead of claiming a
  successful curve update.
- In-app firmware flashing **blocks** if PC state is ON. When PC power state
  is unknown/disabled/stale, it requires an independently isolated bench,
  its confirmation checkbox, and a typed `СТЕНД` confirmation. The selected
  binary is SHA-256 checked again immediately before writing (including in
  the worker). Firmware flashing still requires a physically fail-ON
  cooling power stage; do not flash while the PC is powered.
- The Windows tray displays ESP/device health and, when opted in,
  deduplicated/rate-limited messages for fan faults and stale temperatures.
  The alert option is under **Сервіс → Автоматизація Windows**.

## v6 additions

- Windows **Task Scheduler elevated autostart**, with explicit UAC consent,
  GUI or headless agent selection, task removal and status check.
- System tray with manual profiles and optional minimize-on-close.
- CPU/GPU MAX sensor source, immediate-rise/delayed-fall temperature filtering
  and opt-in Gaming/Work/Night profiles with 15-minute NVS write guard.
- NWinfo provider manager with adaptive retry and hardware diagnostics.
- ARGB Studio patterns for 1 or 8 zones, separate from OpenRGB.
- Four history graphs: PWM, RPM, temperature and CPU/GPU power.
- DS18B20 physical temperature and source selection via `HTEMP?` / `HTMODE`.
- Backup/restore of allowlisted QSettings without credentials.
- Guarded ESP32-S3 application-only firmware update via packaged esptool.
  **Do not flash while the computer cooled by ESP is powered on.**

Full instructions: [features](../docs/FEATURES_V6.md) and
[DS18B20 wiring](../docs/HARDWARE_TEMPERATURE.md).

## Dashboard interface

The desktop GUI uses eight focused pages instead of one large engineering panel:

- **Огляд**: eight live fan cards, ESP connection, NWinfo local sensors, E1.31, MQTT and PC Power status.
- **Вентилятори**: temperature-only source selection, curves, PWM/RPM and history.
- **Датчики**: searchable temperatures and other live CPU/GPU/RAM/SSD/Intel/AMD metrics.
- **ARGB**: single-zone or all-zone lighting presets; these send only LED
  commands and never overwrite fan curves. Live OpenRGB uses E1.31.
- **Живлення ПК**: monitored PC state and guarded power/force-off actions.
- **Контролер ESP32**: tabbed Wi-Fi, MQTT/Home Assistant, ARGB and TACH configuration.
- **Сервіс**: calibration, hardware ARGB, searchable temperature/telemetry tabs, network setup,
  combined configuration presets and diagnostics.
- **Логи**: Serial output and advanced raw command entry.

On **Головна → Назви каналів…**, set separate display names for FAN and ARGB
channels, even while disconnected. Names are stored on this PC only. Clear a
field to restore the numbered label. The physical channel numbers, firmware
settings, and OpenRGB mapping are unchanged.

The firmware protocol, channel numbering, NVS storage, fan power interlock
and stale-temperature fail-safe remain unchanged. A separate **offscreen GUI
smoke test** checks that pages construct, sensor updates reach fan cards and
PC power buttons obey the reported state.


Requirements: Windows 10/11 x64. The packaged EXE has a **bundled NWinfo sensor engine**: no separate LibreHardwareMonitor, LHM HTTP server or Python installation is needed. Source-code execution requires Python 3.11+, the Python requirements and NWinfo CLI in `pc_app/nwinfo/` or the `FANARGB_NWINFO_EXE` environment override. No cloud telemetry.

## Install and run

```powershell
cd pc_app
py -3 -m pip install -r requirements.txt
py -3 main.py
```

The bundled [NWinfo](https://github.com/a1ive/nwinfo) executable reads local
CPU, GPU, SSD, RAM and vendor-specific sensor data through independent
`CPU`, `GPU`, `SMART`, `DIMM`, `INTEL`, `ZEN` and `DISK` probes. The application
does **not** start LHM, a web server or external monitoring services. Each
provider has an independent timeout so an unsupported Intel/AMD/RAM/disk
driver does not prevent GPU/CPU telemetry.

### Expanded sensor catalog

In the dedicated **Датчики** page, the searchable tables are separated into:

- **Температури:** CPU package/core; AMD Zen Tctl/Tdie/Tccd (CCD), core/GFX/L3;
  Intel PCH/chipset, GT/eDRAM and package; GPU temperature; SSD SMART;
  RAM DIMM temperature where the RAM modules and driver actually expose it.
- **Інші показники:** CPU/GPU utilization and frequencies, CPU/GPU powers,
  voltage, GPU fan RPM, GPU memory usage, DIMM load, SSD life and disk I/O
  utilization, latency/IOPS (only when reported by NWinfo).

**Only true live temperature readings can be assigned to fan curves.**
Maximum/threshold/alarm temperatures (Tj Max, T-Control, SMART alarm) are
excluded. Loads, watts, voltages, clocks and RPM are informational only and
cannot accidentally become a temperature target.

Not all motherboard VRM, coolant, DIMM, SSD or GPU hotspot sensors are
exposed by NWinfo for every device. The program lists only values returned
by the detected hardware and drivers; absent sensors are not fabricated.
The single EXE embeds NWinfo v1.6.6 built from pinned upstream source with
an asInvoker manifest. The original upstream CLI requested Administrator even
with --driver=NONE. In ordinary Windows sessions, GPU and supported disk
providers run with --driver=NONE; CPU utilization/frequency and RAM usage use
Windows counters through psutil. No additional service, installed agent,
driver installation, or elevation prompt is required. CPU package/core,
DIMM, Intel PCH and Zen temperatures still require an authorized hardware
driver; they may be unavailable without elevated access. CPU-inclusive MAX
cooling routes then withhold temperature instead of substituting a GPU
reading, preserving ESP safety. Explicit GPU-only routes remain possible.
No temperature is invented or replaced by an ACPI/WMI thermal-zone guess.
The LHM/HWiNFO/GPU-Z providers remain disabled.

### Optional elevated sensor helper

On **Датчики → Менеджер джерел NWinfo**, choose **Встановити помічник (UAC)**
once to install the separate `SensorHelper` package under a protected Program
Files directory and register it at the current user's logon. Approve UAC for
the same Windows account that runs FanARGBControl. The GUI and headless agent
continue to run without elevation and receive only read-only sensor snapshots
over a current-user local socket. The helper does not accept fan, firmware,
GPIO or arbitrary commands and does not run as SYSTEM.

The helper can make CPU/MSR, DIMM and supported Intel/AMD platform sensors
available when Windows and the hardware expose them. It cannot bypass blocked
or incompatible drivers, missing sensors, or Windows security policy. Setup,
updates and removal require explicit UAC approval; a normal app launch does
not. The helper starts at user logon, so it is not active before that account
signs in. If it is stopped or its readings become stale, those readings are
removed; the existing ESP32 temperature watchdog returns AUTO fans to their
safe full-power fallback.

Connect the **COM port** of the ESP32-S3 at **921600 baud**, or select
**LAN / Wi-Fi** and use **Знайти контролери**, or enter its IPv4 address (LAN API 2, no key or pairing).
See [LAN control and trusted-network restrictions](../docs/LAN_CONTROL.md). The GUI reads all eight stored fan curves, displays current duty/RPM and gives each fan a temperature sensor selector. The default selector is MAX of all available temperatures; an individual CPU, GPU, motherboard or disk sensor may be selected instead. Select a fan on the right and **drag the five dots** to edit the temperature/PWM curve. Click **Save curve in ESP** to store it in flash (NVS).

Calibration: select one fan, click **Calibrate**, confirm temporary stop at low PWM, then watch 21 steps of PWM and measured RPM. On success the calibration is saved in NVS independently for each fan. **No calibration is saved when all RPM samples are zero** (missing TACH). Calibration/curve writes are not continuous, preventing unnecessary flash wear.

### PWM frequency

The **Охолодження → FAN / TACH** tab includes a global frequency setting for all fan
channels, in 1 Hz increments. The app reads the current setting and the full
hardware-derived frequency range from the ESP32. There is no fixed PC-side
250–2000 Hz clamp; for example, 200 Hz and 25 kHz are supported by the
current 40 MHz / 8-bit configuration. Changing the editor does not send commands; use the
apply button to change the frequency and save it in ESP32 NVS. Success is
shown only after the controller acknowledges the write and returns the same
frequency. Reconnecting the app reads the controller again; Windows settings
and backups do not override this value.

Both the app and firmware must include this feature (`FAN_PWM_NVS=1` in
`VERSION?`). Older firmware displays an update-required state. Standard builds
start at 250 Hz and N16R8 DC builds at 1000 Hz until a different value is saved.
The frequency is shared by all fans, independent of the selected FAN button.

A changed frequency clears RPM calibration, learned minimum duty and PID for
all fans; fixed-RPM channels return to automatic control. Temperature curves,
TACH PPR and protection thresholds are retained. Recalibrate at the new
frequency before enabling PID or fixed RPM. Frequency changes are rejected
while calibration is running. Failed writes require a fresh read before
retrying; calibration may already have been invalidated to keep it consistent
with the hardware. Existing DC-output and thermal protections still apply.

## Safety and persistence

- PC temperatures are streamed over USB every ~2 seconds; the **curve and calibration are stored on the ESP**. Sensor selection is stored locally in Windows QSettings because the PC sensor IDs belong to the host machine.
- If NWinfo cannot access a real temperature sensor: **the app stops sending that fan's temperature**. ESP demands 100% within 10 seconds in automatic, manual and fixed-RPM modes. Electrical fail-ON still requires a qualified driver.
- Without the GUI running, the ESP does **not** know CPU/GPU temperatures. Automatic mode remains at full speed by design; independent thermistors or coolant probes could later provide autonomous control.
- The app only reads NWinfo-reported hardware temperatures; it never changes your motherboard's fan configuration.

## Package a legacy Windows EXE (`main` only)

The following build commands are for the `main` branch. On `light`, the same script and workflow build only the [Light CI package](light/README.md#build-the-windows-ci-package-locally).

```powershell
py -3 -m pip install -r requirements.txt pyinstaller
powershell -ExecutionPolicy Bypass -File .\build_windows.ps1
# Requires git, NuGet, MSBuild and Visual Studio C++ v145 on PATH.
# Downloads verified NWinfoLite resources, builds its pinned native CLI
# asInvoker and checks embedded files.
```

Run `dist/FanARGBControl.exe`. No separate monitor or HTTP server is required. The GitHub Actions build verifies both the Python modules and bundled native `nwinfo.exe` inside the final executable. The `prepare_nwinfo.ps1` script pins the NWinfoLite v1.6.6 resource SHA-256 and source commit, rebuilds the CLI with asInvoker, and verifies the PE manifest before bundling. Low-level CPU sensor access still depends on an approved Windows driver. Do not disable Windows protections to obtain readings.

## Sensor groups (AVG and MAX)

For **each** fan, the `Датчик для кривої` selector offers:

- `MAX усіх температур` (legacy default): highest available PC temperature.
- An individual CPU/GPU/SSD/other temperature sensor.
- `AVG групи` / `MAX групи`: average or maximum of an **explicitly selected group** of sensors.

Select a fan, press **Вибрати датчики групи**, check the desired sensor IDs, and choose AVG/MAX in its source selector. The group is saved **on the PC** using QSettings (stable NWinfo-based device/attribute IDs), while the five-point fan curve itself remains in ESP32 NVS. If a group is empty **or any selected sensor disappears**, the GUI stops sending temperatures for that fan. The ESP then switches that automatic fan to 100% after the normal 10-second watchdog timeout. No fictional temperature, zero substitute, or silently partial average is used.

NWinfo runs as **independent asynchronous CPU/GPU/SMART/DIMM/INTEL/ZEN/DISK probes**. A slow
SMART disk or CPU driver can time out without hiding fresh GPU readings. The
GPU-only provider runs with `--driver=NONE` (vendor driver APIs do not need
NWinfo's ring-0 driver), while CPU is allowed a longer initialization window.
Each source has a retry delay. A reading older than **7 seconds** is discarded,
so the firmware's 10-second missing-temperature fail-safe still operates.
The GUI displays `частково` and per-provider errors if some readings fail.

If the application reports a CPU timeout but GPU temperatures are present,
try its **Сервіс → Оновити датчики** action. On Windows you can also test
`nwinfo.exe --format=JSON --driver=NONE --sensors=GPU` versus
`nwinfo.exe --format=JSON --sensors=CPU` using the official bundled tool.
Do not disable Windows driver security protections to gain CPU sensor access.

NWinfo runs in background workers so a nonresponsive provider does not freeze the UI or OpenRGB lighting bridge. The old LHM sensor IDs are **not equivalent** to NWinfo IDs: if you previously selected individual sensors, choose their NWinfo counterparts again. Until then the unavailable assignment prevents updates and the firmware retains its 10-second 100% fail-safe.

## OpenRGB and alternative E1.31 transmitters

OpenRGB **E1.31 Devices** send RGB pixels to the local companion over UDP 5568, with 8 individually configured E1.31 zones; the companion forwards per-pixel RGB to the ESP over USB at **921600 baud**, alongside fan-temperature commands. Check **E1.31 → USB, 8 zones** in the ARGB area of the GUI. Each sACN universe maps to the same-numbered ARGB output, using DMX start channel **1**. The GUI must own the ESP COM port; OpenRGB should NOT attempt to open it directly. Firmware returns physical strip lengths with `LEDS` before any binary RGB is forwarded.

This is **manual E1.31 integration**, not automatic HID/USB discovery in OpenRGB and not a native SignalRGB plugin. For a step-by-step OpenRGB configuration and limitations, see [docs/OPENRGB.md](../docs/OPENRGB.md).

## v4: enhanced cooling and optional fan connector types

- Choose **2-pin or 3-pin (default)**. Each fan uses a switched 12 V high-side supply and an optional TACH input; 4-pin fan PWM is no longer supported. Duty below 100% is locked until the specific hardware is qualified for **250 Hz** supply switching with independent fail-ON, then `FAN_DC_PWM_VALIDATED=1` is explicitly enabled. See [`docs/FAN_MODES.md`](../docs/FAN_MODES.md).
- **Smart calibration** (requires valid temperatures and RPM feedback), optional PID and target RPM (not available on 2-pin), RPM/PWM live status, second temperature-based curve, and per-fan calibration migration across firmware versions.
- Sensor sources: MAX all, one sensor, AVG/MAX of a group and weighted average with per-sensor weights (set via **Вибрати датчики групи**).
- Named curve presets **Silent**, **Balanced**, **Performance**, and local **Custom**. Apply to all eight channels with confirmation. Curves are then stored in ESP NVS.
- PWM timeline and CSV export (records kept in memory for the current GUI session, maximum 3600 samples per channel).
- ARGB: per-strip LED count/reversal and a saved approximate global current limit, plus network E1.31/DDP where Wi-Fi credentials have been configured. The current limiter is a *software estimate*, not a replacement for fuses or power supply current limiting.

### Optional background user-logon agent

The packaged `FanARGBControl.exe --headless` runs a **headless companion** after Windows logon. It streams CPU/GPU/SSD temperatures and bridges OpenRGB E1.31 to USB. To register the built EXE in Task Scheduler: `powershell -ExecutionPolicy Bypass -File pc_app/register_agent.ps1`; remove with `pc_app/unregister_agent.ps1`. No separate LHM server is needed. The scheduled agent uses the same bundled NWinfo engine.

This is a user-session process and starts after user logon. It owns the COM port;
the GUI connects through the local serial proxy described below. Logging is
written to `%LOCALAPPDATA%\FanARGBControl\agent.log`. Firmware applies its own
configured thermal protection when temperature readings are missing.

## v5: background agent handoff and MQTT

When `FanARGBControl.exe --headless` is running and owns the selected COM port,
opening the GUI now uses a **localhost 127.0.0.1:42386** serial proxy to the
agent rather than competing for COM. The GUI streams sensor temperatures and
OpenRGB data while attached. When it disconnects, the agent resumes its own
background sensor and OpenRGB tasks; a crashed GUI connection also closes and
releases the proxy. If the agent is not active, GUI opens COM directly.

E1.31 uses a separate nonblocking ownership lease on **127.0.0.1:42387**, so
foreground handoff also works when the GUI controls ESP32 over LAN. The agent
closes UDP 5568 before granting ownership; the GUI closes UDP before releasing
it. Foreground ownership requires an attached controller and fresh LED geometry;
disconnect releases ownership immediately even while the GUI stays open. The
enabled preference remains saved, so reconnect resumes RGB after readback.
A busy port is retried without stopping temperature polling or clearing the
saved **E1.31** preference. Enable that checkbox once to allow background RGB;
the agent follows the same saved preference. `LEDCOUNTS` accepts zero for a
disabled channel and continues forwarding the remaining active channels.

The GUI has a **Налаштувати MQTT…** dialog for a locally reachable broker.
MQTT runs on ESP32 over Wi-Fi, not on the PC; configure Wi-Fi first. MQTT
Home Assistant Discovery and security considerations are in
[docs/MQTT.md](../docs/MQTT.md). In firmware v5, only 2-pin and 3-pin fan types
are supported; old 4-pin UI descriptions above are historical.

## v8.2 USB liveness and recovery

The GUI now checks ESP32 `PING`/`PONG` over the active serial session.
If no `PONG` arrives within 18 seconds of the earliest outstanding PING,
the connection is closed, queued RGB frames are discarded, and the existing
USB identity-based reconnection mechanism is armed. Repeat PINGs cannot
extend the deadline indefinitely. Manual disconnect still disables automatic
reconnect. This only detects communication loss; loss of PC temperatures
is still handled independently by the ESP32 10-second full-fan fail-safe.


## v8.3 UI/UX refinement (Windows)

The overview now prioritizes the real cooling state: a single safety status
banner distinguishes disconnected, waiting for telemetry, healthy, stale
temperature fail-safe and fan faults. Four small cards summarize sensor
availability, ARGB/OpenRGB, MQTT and PC power; the eight fan cards flow
across **2, 3 or 4 columns** according to window width. The
**Показати джерела** option controls optional fan source detail and is
stored in Windows QSettings, not on ESP32.

Navigation is grouped by daily tasks, device controls and diagnostics.
**Ctrl+K** opens a read-only searchable navigation palette. **Ctrl+1…8**
opens the eight main pages in sidebar order; palette search can jump to
a particular fan or ESP32 configuration tab. Search/navigation does not
send any fan or power commands.

ESP32 settings are presented as Wi-Fi, MQTT / HA, ARGB and TACH tabs instead
of one long scroll. Unsaved Wi-Fi/MQTT changes are indicated on tab labels.
Fields remain read-only until current controller configuration is received;
editing is temporarily blocked while a USB NVS transaction awaits an
acknowledgment/readback. Password visibility is user-controlled and never
saves secrets to Windows settings or logs.

The Windows CI captures offscreen screenshots for the overview, each main
page and all four ESP32 configuration tabs. All PWM, GPIO, NVS, watchdog,
firmware flashing interlocks and PC-power safety protections remain unchanged.

## Updated layout: focused workspaces

The desktop UI uses a single restrained dark theme and an 8 px spacing rhythm.
Overview contains one cooling safety banner, a flat telemetry strip and eight
uniform fan cards. The grid adapts to 2–4 columns without horizontal page
scrolling. **Fans** separates the curve editor, complete channel table and
historical graphs. **Sensors** separates PC NWinfo, DS18B20 and source mapping;
**ARGB** separates effects, OpenRGB and Studio; **Service** separates fault
analysis, calibration, profiles, firmware maintenance and Windows options.
The ESP32 configuration form has a maximum width to avoid excessively long
inputs. Visual controls were reorganized without changing USB, PWM, MQTT or
fan safety logic. CI now captures compact 1080 px and desktop 1510 px layouts.

## UI v3 — Layout & Consistency

The Windows application retains all original serial commands, safety checks
and saved settings. Three workflows now use the same layout scale and reading
order:

- **Fans:** the five-point PWM/temperature graph stays visible alongside a
  compact panel with selected fan RPM, PWM, temperature, mode and safety state.
  Existing curve-save/readback, PID, dual-curve and target-RPM controls are
  placed in adjacent labeled groups, not stretched underneath the plot.
- **ARGB:** the effects tab shows eight schematic zones with a highlighted
  selection, a concise scene form and four original quick commands. Selecting
  a schematic zone does **not** send a light command; pressing Apply or a quick
  action does. The schematic does not pretend to read physical LED colors.
  E1.31 bridge and OpenRGB connection settings live together under OpenRGB;
  the Studio retains its own tab.
- **ESP32 configuration:** Wi-Fi/MQTT/ARGB/TACH forms fill the page content
  area, with a single bottom action area for the current tab's Save/Reset
  actions.

Native Windows CI includes tests for fan selection/telemetry, ARGB channel
highlighting, all four settings action-footers, 1080/1510px layout clipping
and saves real Qt preview screenshots for visual review. The preview's
status bar explicitly states that the measurements are demo data.

## Cooling benchmark · offline demo

Open **Охолодження → Бенчмарк охолодження…**. In the demo, start the baseline,
wait at least five seconds, mark it complete, and repeat for the candidate and
confirmation. Both fan groups and all CPU/GPU/TACH measurements are simulated;
do not start a real stress test. The comparison uses equivalent CPU/GPU load
and power and scores the smaller of the two peak-temperature margins. Each
trial verifies requested and applied PWM before measurement, then checks the
original fan modes and targets after rollback. Cancel or close the dialog to
stop. The final suggestion is for review only: there is no Apply, NVS write,
or settings persistence in this workflow.

**Real start is disabled**, even with a complete diagnostic `READBACK=1`:

- The Windows NWinfo path does not provide independently fresh CPU and GPU
  telemetry with trustworthy explicit thermal-throttle state alongside each
  component's temperature, utilization and power. Unknown is not `false`.
- `READBACK=1` gives a controller tick, applied PWM, RPM and guard reason; it
  does not prove TACH acquisition time and explicit fault validity per tested
  channel. Receipt time and an absent guard reason do not fill those gaps.
- `FANMASK` is a command, not a controller-enforced, expiring benchmark lease.
  Neither the USB flash lease nor the ARGB lease excludes other fan writers
  across GUI, agent, LAN and MQTT or guarantees fan rollback on disconnect.
  Live control requires a lease-bound, nonpersistent override and an
  authoritative readback of the original and restored modes/setpoints.


## Оновлення з GitHub Releases

Програма та прошивка мають окремі джерела стабільних оновлень:

| Що оновлюється | Репозиторій | Архів |
| --- | --- | --- |
| Windows-програма | [ESP32S3-8Fan-8ARGB-Software](https://github.com/Abstinence6/ESP32S3-8Fan-8ARGB-Software/releases) | `FanARGBControl-Windows.zip` |
| Прошивка ESP32 | [ESP32S3-8Fan-8ARGB-Firmware](https://github.com/Abstinence6/ESP32S3-8Fan-8ARGB-Firmware/releases) | `ESP32S3-N16R8-PROTOTYPE-R2-firmware.zip` |

Кнопка перевірки оновлень програми звертається до Software. Після
підтвердження зібраний Windows EXE може завантажити перевірене оновлення,
замінити себе та перезапуститися через наявний механізм відновлення.
Розділ **Оновлення ESP32** у сервісних налаштуваннях звертається до Firmware;
завантаження application BIN, FULL BIN та LAN OTA використовують те саме
джерело прошивки. Саме завантаження файла не запускає прошивання.

Версії й коміти двох компонентів можуть відрізнятися. Відсутність релізу
Firmware не блокує перевірку Software, і навпаки. Якщо потрібний репозиторій
ще не має стабільного релізу, програма називає це джерело у повідомленні.
Сторінка релізу й адреса архіву перевіряються для обраного компонента;
SHA256SUMS, manifest.json, структура архіву та ціль ESP32 перевіряються перед
використанням пакета. Маніфест містить контрольні суми, а не цифровий підпис.

**Перехід зі старої програми:** один раз завантаж і запусти новий EXE із
Software Releases вручну. Старий EXE продовжує шукати оновлення у спільному
репозиторії й сам не дізнається про нові адреси. Після цієї заміни працює
звичайна перевірка оновлень. Перехід програми на новий репозиторій не вимагає
перепрошивання ESP32.

Workflow Software публікує Windows ZIP для стабільного тега `vX.Y.Z` після
тестів і перевірки зібраного пакета. Звичайні push та pull request створюють
development-артефакти GitHub Actions. Нумерацію слід продовжити після вже
встановлених версій: на момент підготовки переходу останній спільний реліз
був `v1.0.41`, тому перший окремий реліз Software має бути `v1.0.42` або
новішим. Прошивка публікується окремо зі свого репозиторію.


## Shared sensor planner and adaptive USB RGB (main)

GUI and the background agent now use the same `sensor_pipeline.py` to route
primary/secondary temperature readings, smoothing, `PWRDATA`, and automatic
GPU-load profiles. Lost sensors are omitted so the ESP32 10-second fail-safe
continues to work.

Both OpenRGB E1.31 and the native SDK use `rgb_stream.py` for adaptive scene
pacing. Up to 25 scene updates/s are queued when the active LED count fits the
60 kB/s RGB allocation; many long, changing strips automatically lower the
rate. Repeated identical frames are suppressed but refreshed within 2 seconds
while new source frames keep arriving, avoiding the firmware's 3-second
external-frame timeout. SerialTransmitter still enforces its byte budget and
keeps temperature and control writes ahead of RGB. Live limits are estimates,
not measured electrical or USB performance.

## New controls: fan groups, application profiles, Fan Health, native scenes

- **Fans → Групи вентиляторів:** store unique named groups of channels 1..8
  and request atomic Auto or Manual mask control. A group can also receive a
  user-confirmed persistent Silent/Balanced/Performance temperature curve.
- **Fans → Профілі за програмами:** opt-in rules for exact Windows process
  names, prioritized and debounced, with runtime-only `RTCURVE` values that
  expire after 20 seconds without the connected GUI or agent refreshing them.
- **Service → Diagnostics:** capture/reset the TACH baseline for a selected
  three-pin fan after stable RPM samples. Fan Health records anomalies; it
  never controls power or asserts a missing TACH means the fan has stopped.
- **ARGB → Ефекти ESP32:** preview Gradient/Wave/Breathe/Chase directly on
  ESP32, independently for each strip, and explicitly persist scene and
  optional power-on playback. OpenRGB can still take over; fault warning
  pixels and the global LED current estimate take precedence.

These additions are capability-negotiated through `VERSION?` (`RTCURVE`,
`FX` flags), and preserve the existing serial, MQTT and NVS settings.

## Reactive ARGB driven by any live sensor

Use **Підсвітка → Реактивні датчики**. Choose an ARGB zone, an ESP-local
source or a PC/MQTT numeric slot, visualization (Color, Bar, Brightness or
Speed), min/max values, palette, and a local fallback. For a PC slot, select
the exact NWinfo temperature or metric (e.g. GPU Utilization, CPU Package
Power, GPU Frequency, SSD IOPS). The GUI and background agent use the same
slot mapping and transmit only actual, fresh numeric values using `RVAL`.

The ESP32 renders the animation independently and persists its configuration
only after explicit `RFX SAVE` acknowledgment. Auto-run after MCU reset is
opt-in and OFF by default. The UI may be closed after setup for ESP-local
sources; Windows metrics require a running GUI/agent, while MQTT/Home
Assistant can supply the slot instead. Missing inputs expire after 7 s and
switch to local fallback or amber missing-data indication.
See [`docs/REACTIVE_ARGB.md`](../docs/REACTIVE_ARGB.md).

## Firmware v13: device profiles, airflow and opt-in audio

- **Fans → Автономні профілі ESP32…**: 3 device-resident presets. Capture
  copies persistent ESP curves (not a temporary `RTCURVE` host override),
  and current ARGB modes. An external RGB frame is saved as OFF, not as a
  replayable scene. Use explicit save to write NVS; profile selection does
  not write flash. Boot auto-selection is opt-in. A leased PC profile still
  temporarily overrides the selected offline curve.
- **Fans → Airflow Assistant…**: configure intake/exhaust, manufacturer rated
  RPM and CFM, approximate restriction coefficient. The ESP estimates flow
  only when all selected TACH readings are reliable. It cannot measure
  static case pressure without independent pressure hardware.
- **ARGB → Звукова підсвітка**: choose VU / spectrum / bass / wave, two RGB
  colors, brightness and sensitivity per strip. System-audio capture via
  Windows is OFF until the user checks the WASAPI-loopback box. The GUI
  relinquishes capture when closing and the headless agent may resume it
  from the explicit persistent opt-in, never without permission. PCM is not
  recorded or transmitted; only 4 instantaneous 0..255-band values are
  sent using `AUDIO` at the UI's serial pacing. The ESP handles all LED
  frames. Without the PC, MQTT can supply `<base>/audio/set` instead.
- **Home Assistant**: device offline-profile select, per-fan temperature and
  fault, native light effect commands and passive airflow metrics. The
  broker must be restricted to your local trusted network with ACLs.

Missing audio packets expire after 1.2 seconds and fade to black (not
replayed music). Unreliable TACH or omitted fan CFM produces unavailable
airflow information, not a false diagnostic. All cooling guards remain
identical; see the four v13 docs linked from the root README.

## Modern Dashboard A8 visual layout
Overview uses real CPU/GPU maximum temperature readings, measured running FAN
count and mean PWM, a separate status banner, profile shortcuts, RGB zone
overview and integration status. Missing/stale readings stay unknown. The
profile shortcuts target installed available channels through the existing
confirmation. ARGB uses four-column cards with requested LED colour strips and
an editor/preview side-by-side when the real minimum widths fit, otherwise
stacked. The effect selector remains unified. Visual previews do not assert
physical LED output. Firmware, pinout and transport are unchanged. The CI
captures real Qt dark and light screenshots for comparison to the HTML A8.
