# Light API (loopback only)

Existing routes accept the same bodies. The additions below use `127.0.0.1:42388`, exact `Host` and, for JSON POST, exact `Origin: http://127.0.0.1:42388` and `Content-Type: application/json`. No CORS or command passthrough. Errors use `{"error":"…"}`: 400 malformed, 409 disconnected/unavailable/conflict/unconfirmed, 503 transport failure. Light sends only protocol/readback queries when connecting; it does not write controller settings.

## Automatic USB and LAN connection

`POST /api/auto-connect` takes exactly `{"enabled":true}` or `{"enabled":false}` and persists the shared USB/LAN preference. It does not drop the current connection and is available while LAN owns the connection. Disabling it cancels an unfinished automatic LAN connection, including initial discovery, saved-identity startup and reconnect. An unfinished explicitly manual connection remains active. A cancelled worker result cannot establish a session even if automatic connection is re-enabled before that worker finishes; a new attempt must verify the device again. `/api/state` adds `auto_connect: {enabled, remembered, armed, ambiguous}` and `usb_session`, an alias of `session` (32 lowercase hex digits for a confirmed connection, otherwise null). `remembered` includes a verified saved USB or LAN identity. The OS device serial number is not returned. `/api/disconnect` pauses recovery even when Light is waiting for the USB device; it does not change the saved preference. Use `/api/lan/disconnect` for a selected LAN connection.

Automatic connection is enabled by default. USB has priority: a remembered unique VID/PID/serial is selected first; without one, exactly one native Espressif `303A:1001` device with a unique serial number can be probed. First-use probing requires `VERSION?` to identify `TARGET=ESP32C6_LIGHT|ESP32C3_LIGHT SERIAL=8` and a valid version before the normal PING/full-ARGB handshake. Generic UART bridges require an explicit first selection. Multiple candidates produce `ambiguous:true` and no arbitrary choice. A live manual USB session without a stable serial still retains ownership. When the USB inventory is valid and has no eligible controller, the owner can select a previously verified LAN identity or one mDNS candidate; no IP ranges are scanned. An existing LAN reservation blocks USB takeover. Firmware maintenance suspends both paths.

A complete first-use `VERSION?` reply with valid numeric `VERSION` and `SERIAL` fields and an explicitly different named `TARGET` permits LAN fallback after the USB identity is rechecked and the port is closed. The owner keeps this rejection only in memory, bound to the unique VID/PID/serial and port; it does not probe the same continuously present candidate on each scan. An observed unplug, changed identity or port, ambiguous inventory, or explicit re-arming clears it. Busy/exhausted opens, timeouts, malformed replies, unsupported protocol on a Light target, failed enumeration and uncertain port closure do not authorize this fallback. Remembered and manual USB selection rules remain unchanged.

Each `/api/state` channel includes `count` from the validated `ARGBSTATE?` frame for the current USB session. A confirmed zero differs from `null` (no frame); the field reports configured LEDs, not measured light, and requires no extra USB request.

When acting on a device snapshot, pass its `usb_session` as the `X-Light-USB-Session` request header, as the bundled UI does. A stale session returns 409 before USB I/O, even if the COM name did not change. This is a freshness guard, not authentication. Host-only routes (`state`, `connect`, `disconnect`, `auto-connect`) do not use it; local clients that omit it on device routes retain their previous behavior.

Automatic recovery requires one matching USB VID/PID/serial and one OS enumeration record for that port. Light rechecks the match before and after opening and after the full handshake. On Windows, a refused agent connection or an explicit `OTHER` for a uniquely identified target allows an exclusive physical open; agent `BUSY`, an owner, and an unconfirmed handshake do not. Light never uses the agent as a data proxy. For a busy open or a confirmed lease there are at most three automatic attempts per presence interval (at least two seconds between busy retries). A failed console handshake is not retried on the same continuously present port. Manual disconnect, disabled recovery and maintenance prevent these retries.

### PC traffic heartbeat, policy and host observations

The owner sends `PCHEARTBEAT` only on a verified Light connection advertising `PC_HEARTBEAT=1` with the fixed legacy 30000 ms timeout or `PC_POLICY=1`, accepting only `OK PCHEARTBEAT`. Cadence is `max(1,min(5,timeout_ms/3000))` seconds. Browser visibility is irrelevant. Missing support sends no command; a lost acknowledgment retires the connection without mutation replay. Maintenance owns its connection exclusively.

Legacy C6 releases 19/20 retain their fixed watchdog. New firmware adds `PC_POLICY=1 HOST_STATE=1 STREAM_RESTORE=1`. Autonomous startup arms on the first accepted heartbeat/RGB frame; WAIT gates before first contact. MQTT and ordinary queries do not renew PC presence. Gating preserves saved settings, independently of physical PWR_LED.

- `POST /api/pc/presence/read {}` with a current device session returns `{supported:false}` or `{supported:true,policy:{enabled,timeout_ms,startup,host_events,restore_stream}}`.
- `/api/pc/presence/set {policy,confirm:true}` requires all five fields. Booleans are strict; timeout is an integer 5000–600000 divisible by 1000, startup is `standalone` or `wait`. Validate before any write; `PCPOLICY SET` must receive `OK PCPOLICY_SAVED` and exact `PCPOLICY?` readback. An equal policy is not rewritten.
- Windows callbacks only enqueue bounded host events; they do no wire I/O. The owner sends `PCHOST AWAKE|SUSPEND|SESSION_END|UNKNOWN` before the next heartbeat after a change/reconnection. `/api/state.host_lifecycle` is an OS observation, not physical power. Final notification can be lost on abrupt termination; timeout remains the fallback. See [WINDOWS_POWER.md](WINDOWS_POWER.md).

## ESP32-C6 LAN / Wi-Fi

`/api/state.lan` adds `authenticated`, `secure_supported`, `paired`, `stream_channels` and `firmware` to the existing selection/discovery/session fields. USB state retains its meaning. Active LAN maintenance is also exposed in top-level firmware progress; active USB maintenance takes precedence over an old failed LAN update. Every accepted socket has a fresh 32-hex UI session.

Initial Wi-Fi/receiver setup and installing/replacing pairing keys require verified USB. `POST /api/pairing/read {}` returns `{supported,paired,remembered,key_id}` (unsupported firmware returns only `supported:false`). `/api/pairing/install {confirm:true}` persists a random 32-byte local key before `LANAUTH SET`, then verifies fingerprint and USB factory identity. A matching remembered key is a no-op. Lost ACK is never retried. Raw keys never appear in HTTP responses.

`lan-pairings.json` is bounded and atomically replaced; POSIX mode is 0600, Windows inherits profile directory ACLs. It is not encrypted at rest. Keys are excluded from diagnostics and profile exchange. A stored pairing must authenticate and cannot fall back to plaintext.

### Authenticated transport and routing

Outer framing remains `FANARGB-LAN-2` with a 2048-byte bound. `LANSEC BEGIN` uses a fresh 16-byte client nonce and READY binds device ID, key fingerprint and fresh device nonce. HKDF-SHA256 uses both nonces to derive separate C2D/D2C AES-256-GCM keys. IV and AAD bind the counter, identity, nonces and direction. First encrypted request is `LANSEC CONFIRM`. Requests are printable ASCII without CR/LF, 1–512 bytes; CRLF responses are bounded at 1408 bytes. Counters start at one and advance exactly once; authentication/framing uncertainty closes the connection with no retry.

Common typed routes accept exactly one current `X-Light-USB-Session` or `X-Light-LAN-Session`; mixed or duplicate transport headers are rejected. The LAN adapter requires authenticated `LAN_MGMT=1`. Legacy body-session routes remain available for their original bounded subset. HTTP session tokens are freshness guards; LANSEC provides remote authentication.

- `/api/lan/discover {}` queues mDNS; candidates contain `{ip,device_id,target,version}`. Conflicting identities cannot be selected.
- `/api/lan/connect {ip,device_id,target}` queues a target; manual private IPv4 uses null identity/target followed by full verification. HTTP 202 acknowledges the attempt, not successful connection. USB and maintenance block takeover.
- `/api/lan/argb {session,channel,kind,value}` supports basic outputs. Authenticated native changes release that session's own RGB reservation; foreign streams remain protected.
- `/api/lan/lighting {session,action,value}` supports the complete typed lighting action set when authenticated, including reactive/audio/budget/XYZ. Legacy `LIGHT_CTL=1` retains its smaller set.
- `/api/lan/gpio {session,action,value}` supports read/save/map/count/reboot when authenticated; legacy LAN supports read/count. Revisions are one-use, 120-second, session/map/count bound.
- Common layout, profiles, receiver, Wi-Fi/MQTT, physical PC state/control, policy, inputs, RGB, diagnostics and OTA routes select the LAN adapter with the LAN session header.
- `/api/receivers/read {}` and `/api/receivers/set {receiver:"lan"|"rgb",enabled,confirm:true}` require `NET_RX=1`, acknowledgment and matching readback. Persistence requires `NET_RX_PERSIST=1`. No receiver action arms OTA.
- `/api/lan/disconnect {}` cancels open/recovery and pauses auto connection for the run. Auto-off cancels unfinished automatic attempts, including late worker results, while retaining a live or explicitly manual connection. Recovery verifies the same ID/connector, may resolve DHCP changes, and never replays writes.

### USB / paired LAN parity

| Workflow | USB | Authenticated LAN |
| --- | --- | --- |
| Native/reactive/audio scenes, groups, channel setup, budget | Typed ACK/readback | Same typed operations |
| Profiles and existing portable layout editing | Current session | Current authenticated session |
| Independent physical XYZ layouts 25–32 | `SPATIAL3D=1` | Same capability/member checks |
| SDK, E1.31 bridge, Studio, CS2 | Binary USB RGB | Secure channel claim then standard DDP |
| Selected PC sensors and granted audio | Explicit input session | Same consent/lifetime |
| GPIO, PC feedback, state-aware power, reboot | Existing typed operations | Authenticated operations; unknown power refuses |
| Wi-Fi/MQTT, receivers, policy, diagnostics | Existing owner | Authenticated owner |
| App-only OTA | USB approval or signed path | Paired approval or signed path, no USB |
| Initial pairing, lost-key replacement, ROM recovery | Physical USB | Not available |
| Local profile bank, history, GSI config export | Host-local | Host-local |
| Cooling, initial empty META creation, whole backup | Outside Light scope | Outside Light scope |

Paired streaming sends `RGBSTREAM CLAIM <mask>` and requires `OK RGBSTREAM` plus matching `RGBSTREAM?` before UDP. Release is also confirmed. Claims are peer/session-bound and revoked on disconnect or USB priority. DDP payloads and MQTT remain plaintext private-LAN protocols; no binary RGB is sent through the text socket. Controller state is not proof of optical output or wiring.

## Support diagnostics

- `/api/state` includes `journal`: the most recent 64 process-local events in append order, with `sequence`, `observed_utc`, and a fixed `event` code. This is read-only; routine polls do not generate events.
- `GET /api/diagnostics/export` downloads `fanargb-light-diagnostics.json`. `GET /api/diagnostics/support.zip` downloads the same report shape in `diagnostics.json` plus `README.txt`. Both are host-only, do no USB I/O, and work offline and during maintenance. The report provides `schema`, `generated_utc`, `usb_connected`, `journal`, and `lighting` (null until a validated read), with `observed_utc`, `same_usb_session`, and the last structured lighting readback. Same session does not imply current data. No raw console input/output, errors, fan controls or telemetry, credentials, network settings, file paths, USB identifiers or session tokens are collected in the report.
- `POST /api/diagnostics/console` requires exactly `{operation:"version"}` or `{operation:"led_counts"}` and one current USB or authenticated LAN session. Both are bounded read-only operations on the selected owner, unavailable during maintenance.
- `POST /api/diagnostics/command` takes `{command,confirm:true}` and a current device session. USB requires `CONSOLE_SYNC=1` and retains its bounded marker-fenced console, including explicitly confirmed changes. Authenticated LAN accepts only `VERSION?`, `LEDS`, `ARGBSTATE?` and `PINCFG?`; settings use typed panels. Uncertain framing retires the session without retry. Do not put secrets in commands shown on shared screens.
- `POST /api/releases/check` takes `{component:"windows"|"firmware"}` and schedules a fresh discovery only; it does not install an update. A firmware check requires a compatible current USB or authenticated LAN controller.

### PC sensor polling (Windows)

- `GET /api/pc-sensors` reads the same cache as `GET /api/state` without touching the controller. It returns `sensors`, `sensor_error`, and `pc_sensors: {supported, running, interval_ms, last_poll_ms, stale, helper_connected}`. `last_poll_ms` is the server's last completed poll (Unix milliseconds), not a provider acquisition time. `helper_connected` is `null` when there is no current IPC evidence; `false` means the sampler could not reach the helper, not that it is uninstalled.
- `POST /api/pc-sensors/interval` accepts exactly `{"interval_ms":500}` (allowed integers: 500, 1000, 1500, 2000, 3000). It persists the Light preference before applying it to the existing worker. `POST /api/pc-sensors/retry` accepts `{}` and queues a retry without waiting for or interrupting a current probe. These same-origin host routes need no USB session and cannot install or manage the helper.
- `GET /api/windows-host` returns cached Task Scheduler readback (`supported`, `logon`, `helper_task`, `helper_bundle`, `pending`, `receipt`, `error`). `POST` accepts exactly `{action, confirm}`: `refresh`, `enable`, `remove`, `test`, `helper_install`, or `helper_remove`. Mutations require `confirm: true` and exact Origin; all actions are queued independently of USB. `arguments_changed` indicates an owned task with different OpenRGB flags; explicit `enable` synchronizes them to the running process. `test` requires the matching ready limited task and cannot start a second COM owner. HTTP 202 means queued, and `uac_requested` means Windows accepted the launch request, not that elevation or installation succeeded. Live IPC remains a separate `pc_sensors.helper_connected` observation.
- `GET /api/sensor-history` returns `{supported,end_ms,truncated,rows}` when available, with timestamped `{time_ms,id,name,value,unit}` observations from the latest five minutes (up to 8,000 rows). On Windows, live sensor rows additionally carry `id` to match the stored series. `GET /api/sensor-history.csv` downloads up to 50,000 measured rows from the last 24 hours. Neither route accesses USB. The two read routes return 503 on storage error; unavailable history reports `supported:false` and does not generate a CSV.

## Layout: `GET /api/layout`, `POST /api/layout`

GET returns `{ "supported": true, "writable": true, "revision": "<64 lowercase hex>", "layout": {…}, "reason": null }` from a fresh ESP portable-metadata read. On disconnect it returns 409. Older firmware reports `supported:false`; empty or invalid snapshots report `writable:false`, `revision:null`, `layout:null`, and a reason. Light never initializes an empty snapshot with synthetic cooling metadata; seed the first portable snapshot explicitly from the full app or firmware web UI.

`layout` fields are `geometry` (legacy `caseGeometryV1`, dimensions `[depth,width,height]` in mm, eight `fans` with `plane`, `xyz`, `rotation`, and read-only `airflow`; eight `strips`, null or `{xyz,size,rotation}`), `positions` (eight `[x,y,angle]` firmware-map coordinates, X 40–515, Y 40–453, angle 0–359), `sizes` (eight fan sizes, 80/92/120/140 mm), `groups` (eight group drafts, in legacy format below), `group_names` (eight strings up to 48 characters), `argb_mask` (eight-bit display metadata, not GPIO), and `argb_names` (eight strings up to 32 characters). Geometry dimensions are 160–1000 mm; strip size is `[length,12,5]` mm, length 1–1000 mm.

POST accepts `{ "revision": "<revision from GET>", "layout": {…editable subset…} }` (up to 16 KiB). Only supplied fields are edited. In `geometry`, supply any of `dimensions`, `fans`, `strips`; fan records use `plane`, `xyz`, `rotation`, and may echo unchanged `airflow`. Draft `groups` are metadata only; this does not start an effect. Light merges against a fresh full snapshot, preserves unrelated metadata (including cooling and unknown fields), honors the firmware's console/web compare-and-swap protocol, and returns the same shape as GET only after exact byte readback. Reload after a conflict; no automatic retry or overwrite. Position and physical geometry edits are independent; submit both when both are intended to change.

The browser's 3D editor stores optional `geometry.components` offsets and per-fan draft `led_counts: {ring, hub}` locally. Both are excluded from `/api/layout` writes. With firmware advertising `FAN_GEOMETRY=1`, the fan total and split use `channel_set` and the firmware's independent versioned `fan-leds` record; the existing case-layout schema is unchanged. Restoring an ESP layout preserves local PC component offsets and restores supported LED splits from confirmed channel readback. Older firmware retains count-only writes and local split drafts, but cannot save hub geometry.

Legacy draft group: `{channels:[1,2],layout:0,gap:0,reverse:0,mode:2,speed:3,bright:64,direction:0,fade:1200,primary:[20,160,255],secondary:[255,50,140],boot:false}`. `channels` is ordered, unique, 1–8; it can be empty for a draft. `reverse` is a channel-bit mask limited to members. Layout 0–32 (legacy spatial from 11; physical XYZ from 25), mode 1–30, speed 1–10, gap 0–64, brightness 0–255, direction 0/1, fade 0–10000 ms; firmware may advertise lower maxima.

## PC power pulse: `POST /api/pc-power`

Body is exactly `{ "action": "press" | "force", "confirm": true }`; a current USB or authenticated LAN session and `PC_PULSE=1` are mandatory. GPIO must be active with no pending map. USB retains its existing pulse contract; force uses the advertised 5000 ms or legacy 2000 ms and requires ON with `PC_STATE=1`. LAN additionally requires confirmed physical ON/OFF before any request, maps press to desired `PC ON`/`PC OFF` and accepts `OK PC_PULSE` or `OK PC_NO_CHANGE`; force requires ON. Response is `{accepted:true,milliseconds:...}` plus `pulsed` on LAN. It acknowledges acceptance, not changed power. No lost ACK is retried. The external hardware pulse limit remains necessary.

### Physical PC power state

These exact-body JSON POST routes require a current USB or authenticated LAN session and C6 `PC_STATE=1`:

- `/api/pc/state/read` takes `{}` and returns `{supported:true,polarity:"none"|"high"|"low",state:"unknown"|"on"|"off",level:null|0|1}` from `PCSTATE?`. Unsupported firmware returns `{supported:false}` without sending `PCSTATE?`.
- `/api/pc/state/polarity` takes `{polarity:"none"|"high"|"low"}` and returns the same shape only after `PCSTATE POLARITY <value>`, exact acknowledgment and matching fresh readback. An already matching setting is not rewritten. Unknown or malformed state never becomes a guessed ON/OFF. No power pulse is sent by either route.

The firmware stores polarity separately, bound to the configured PWR_LED GPIO. Missing or invalid records default to `none`. A changed PWR_LED assignment invalidates polarity before saving the map. Pending/unassigned GPIO, missing polarity or a settling input reports `unknown`; the ON and OFF debounce periods are 100 ms and two seconds respectively. The GPIO pane polls this feedback every two seconds while visible; heartbeat continues independently.

With configured PWR_SW and PWR_LED feedback, firmware MQTT discovery provides a PC switch and a separate force-off button. `<base>/pc/set` accepts non-retained QoS0 `ON`/`OFF`; `<base>/pc/force_off/set` accepts `PRESS`. The switch reports actual input state without optimistic changes. Same-state requests do nothing; a differing request admits one 500 ms pulse per confirmed state, and a separate one-time five-second force escalation is available only while confirmed ON. Retained/DUP, fragments, stale commands and commands from an old MQTT session are refused. Only the main loop operates the GPIO; an independent timer releases it. PC traffic presence does not stand in for PWR_LED feedback.

## Lighting: `POST /api/lighting`

Body is exactly `{ "action": "…", "value": {…} }`. Success is `{ "ok": true, "result": {…} }`; `result` is action-specific, from fresh device readback except explicitly identified transient acknowledgments. No cooling, networking credentials, generic SDK forwarding or arbitrary console input is accepted by this lighting route; host inputs use their separate typed route.

| Action | Exact value fields | Result |
|---|---|---|
| `effect` | `channel` (1–8 or `"all"`), `mode`, `primary`, `secondary`, `speed`, `brightness`, `direction` | `{effects:[…]}` containing target FX state(s). Apply all is sequential and can be partial if USB fails; no rollback. |
| `effects` | `channel` (1–8 or `"all"`) | `{effects:[…]}`; each row has the effect request fields and `active`,`boot`. |
| `group_get` | `slot` (1–8) | `{slot,group,active_mask,positions}`; `group` uses legacy keys other than `fade` (unobservable), and `positions` reports `[x,y,angle]` per channel, with null X/Y for non-spatial effects. |
| `group_set` | `slot`, `group` (nonempty legacy draft), `positions` (eight `[x,y,angle]`) | Same as `group_get`; starts live, does not change boot/NVS. `boot` in `group` must match current firmware setting; use `group_save` to change it. |
| `group_start`, `group_stop` | `slot` | Same as `group_get`; verifies active membership. |
| `group_save` | `slot`, `boot` (boolean) | Same as `group_get`; verifies saved boot flag and current group readback. |
| `identify` | `channel` | `{channel,acknowledged:true}`; firmware reports acceptance only, not emitted light. |
| `calibration` | `channel`, `enabled` (boolean) | `{channel,enabled,acknowledged:true}`; firmware overlay expires after 60 seconds and is not independently queryable. |
| `channel_get` | `channel` | `{channel,count,reverse,brightness,budget_ma}` (stored brightness and global budget), plus `led_counts:{ring,hub}` only when `FAN_GEOMETRY=1` is advertised. |
| `channel_set` | `channel` and one or more of `count` (1–170), `reverse` (boolean), `brightness` (0–255), `led_counts:{ring,hub}` | Same as `channel_get`; writes only supplied fields that differ from fresh readback, never the budget. Split counts are nonnegative integers summing to the requested or current total. Geometry capability and values are checked before any writes, and USB geometry writes require the current `X-Light-USB-Session`, checked again under the transport lock. Count/reversal changes turn off the selected zone and can detach it from its group. These setters are sequential and can be partial if USB, LAN or NVS fails. |
| `budget_get`, `budget_set` | none for get; `budget_ma` (100–20000) for set | Fresh `{budget_ma, requested_ma, limited_ma}` controller estimates. Set does not change strip fields. |
| `effect_get`, `reactive_get`, `audio_get` | `channel` (1–8) | `{channel, scene, boot, active, saved}` plus `fresh` for reactive/audio, and `value` (in tenths) for reactive. |
| `reactive_set`, `audio_set` | `channel`, `scene` | Apply the selected scene without saving NVS or enabling capture; return the confirmed controller row. |
| `effect_save`, `reactive_save`, `audio_save` | `channel`, `boot` (bool), `expected` (scene) | Save exactly one zone after comparing the scene with fresh readback; verify config, live state, boot preference and the saved flag. |
| `network` | no fields (`{}`) | Compatibility read of ESP Wi-Fi station state: `{enabled,connected,ip}`. `ip` is null when not connected. No SSID/credential fields; no proof of RGB frame reception. |

The scene/budget actions require the active USB or authenticated LAN session and the applicable C6 capability. Reactive scenes take a host `source` from 25–32, `fallback: 0`, `style`, `low`, `high`, `pattern`, `primary`, `secondary`, `speed`, `brightness`, and `direction`. Audio scenes take `style`, `gain`, `primary`, `secondary`, and `brightness`.

`POST /api/lighting/inputs` takes `{action,value}` with the active USB or authenticated LAN session and exact local Origin. `status` takes `{}`. `slot` takes `{slot,source}` (slot 1–8; source must be a currently valid NWinfo ID or `""` to clear). `capture` takes `{consent}` (boolean). Slot mappings and capture grants are not persisted or restored; they end at device session change, maintenance or server shutdown. Unavailable readings are not synthesized as zero. No browser endpoint accepts raw PCM, levels or arbitrary serial commands.

### Temperature and independent physical XYZ

Temperature is a UI projection of the existing reactive scene: an explicitly bound °C source in slots 1–8 becomes wire source 25–32, style/pattern 1, fallback 0 and Celsius thresholds multiplied by ten. It adds no arbitrary temperature-write endpoint and does not persist source consent.

`spatial_read {}` and `spatial_set {box:[X,Y,Z],channels:[...]}` use the lighting API, bounded at 4096 bytes. Readback contains version, box, mask and eight ordered records `{channel,kind,center,u,v,size}`. Validate all input before writing, send only changed BOX/SET and acknowledge/read back each. Layouts 25–32 require `SPATIAL3D=1` and configured geometry for every member; `group_get` includes `spatial3d` for them. Preview and firmware share axes/bases/formulas; preview is not physical feedback. The record is independent of portable META and old group ABI. See [SPATIAL3D.md](SPATIAL3D.md).

## Host RGB ownership: `POST /api/rgb`

Requires the current USB or authenticated LAN session and a same-origin JSON body (512 bytes maximum): `{action, source, config}`. `action` is `start` or `stop`; `source` is `sdk`, `e131` or `studio` (`null` stops whichever source owns RGB). `config` is `{}` except for Studio start, which takes `{channel, mode, colors, brightness, speed}`. `channel` is a controller channel 1–8, an explicit list of distinct channels, or `"all"` for all nonzero controller outputs; `mode` is a name from `rgb.studio_modes`, `colors` is two RGB byte triplets, `brightness` is 0–255, and `speed` is 10–250 (50 = 1×).

The response and `/api/state.rgb` report host `owner` (or `null`), `sdk_allowed`, `sdk_address` (active TCP address or `null`), `e131_address` (UDP listener address or `null`), `channels` (Studio/game targets), and `error`. `/api/state.rgb` also lists `studio_modes`. SDK requires `--openrgb-sdk` and an explicit start, binding only `127.0.0.1:6743/TCP`. `--openrgb` retains E1.31 on `127.0.0.1:5568/UDP`; it is the initial source when opted in. Sources share one RGB owner: USB uses its binary format; paired LAN verifies counts/permission, reserves the target mask and sends DDP on the control connection’s local interface. Stop, source changes, maintenance and session changes discard pending work; SDK/Studio/game require explicit restart after losing session or geometry. These are host control states, not optical or network reception readback.

No claim is made that reported settings reflect actual LED output, limiter behavior, or physical channel placement.

### Counter-Strike 2 integration

`GET /api/games` returns a secrets-free host snapshot. `POST /api/games` takes `{action:"start"|"stop",channels:[...],brightness,confirm:true}` with the current managed device session for either action. Start requires available selected channels; stop closes the game producer without stopping an unrelated RGB owner. Enabled state is not persisted. `/api/games/config {confirm:true}` explicitly returns `{filename,text}` for download; only this HTTP route exposes the GSI token. See [GAMES.md](GAMES.md) for listener/event/freshness semantics.

## Named ARGB profiles: `POST /api/argb/profiles`

`GET /api/state` includes `argb_profiles` (entries with `id`, `revision`, `name`, `builtin`, `channels`; named entries also include a `zones` and `groups` summary for preview) and `argb_profiles_error` (null or a local-store error). The local versioned bank is `FanARGBLight/argb-profiles.json` beside USB preferences. Light does not use the ESP offline bank. The built-in presets (zone colors, rainbow, white, off, warm and cool) are immutable; their `revision` and `channels` are null. The displayed last selection is tab-local history, not a continuous device/profile match.

POST accepts exactly `{action,value}`. `channels` is the nonempty, ascending list explicitly shown for the operation; `mask` is the local ARGB display bitmask. Capture and built-in apply require exactly the fresh available channels within that mask. Named apply requires the full saved scope and refuses if any saved channel is now hidden or unavailable; it never expands to newly available channels. `id` and `revision` must match the current local entry.

| Action | Exact `value` fields |
|---|---|
| `create` | `name, channels, mask` |
| `update` | `id, revision, channels, mask, confirm:true` |
| `rename` | `id, revision, name` |
| `delete` | `id, revision, confirm:true` |
| `apply` | `id, revision, channels, mask, confirm:true` |
| `import_preview` | `document` (original JSON text, up to 64 KiB) |
| `import` | `document, confirm:true` |
| `export` | `id, revision` |

Import/export are PC-local and need no USB session. `import_preview` validates the whole document and returns `{preview,notes}` without saving. The browser submits the same document only after confirmation; `import` revalidates it against the current bank and saves it as one batch. `export` returns `{document}` (the selected name mapped to a Main ARGB v2 snapshot). Import accepts the JSON value of Main's `globalProfilesV28/rgb`: named legacy 8-channel lists and v2 ARGB snapshots. It rejects combined `fan_curves`/`argb` presets, full `FanARGBControl` backups and cooling profile banks. External streams, active reactive/audio scenes and capture requests are rejected; inactive temperature settings and bindings, dormant/out-of-scope groups, boot flags and fade are excluded with preview notes when present. Import does not modify the source file or Main settings. Exchange files carry the supported lighting projection, not a device startup/restore backup.

Capture, update and apply require one current USB or authenticated LAN session and firmware reporting `ARGB_RGB=1`. Capture/update only read the selected device; rename/delete only edit the local bank. Mutations return updated local profile metadata (delete and import return the list); apply returns `{verified:[…]}` only after a complete matching readback on the same device session. Supported scenes include off, static color, rainbow, the native patterns and active groups with mode, colors, direction, order, angles and spatial effect XY. A partially active group can be restored when **all configured members** are in scope and no other retained group's configured members overlap. The device's advertised pattern/layout limits are checked before any writes. XYZ profiles require configured geometry for all members; the existing profile format does not back up or replace that independent geometry record. An active Light host RGB stream must be stopped separately; profile actions do not stop it. No boot/scene-save, strip geometry, current budget, GPIO, FAN/pump or OneWire commands are sent. A changed zone brightness may persist via `BRIGHT`. A failed apply can leave partial changes; Light does not roll back or retry automatically. Readback confirms reported configuration, not emitted light.

## C6 Wi-Fi and MQTT provisioning

These same-origin JSON POST routes have a 512-byte body limit; they require current USB or authenticated LAN firmware with `TARGET=ESP32C6_LIGHT NETCFG=1`. Each mutation requires the exact firmware acknowledgment and a new matching configuration record under the same device owner. On a mismatch, reload through the read route; no automatic retry or rollback. These PC routes contact only the selected controller, not the MQTT broker or Home Assistant directly.

| Path | Exact JSON fields |
| --- | --- |
| `/api/wifi/read` | `{session}` from `GET /api/state` (32 lowercase hex digits); a stale session returns 409 before accessing the selected device. `{}` remains valid for explicit API clients. |
| `/api/wifi/save` | `{ssid, password_mode, password}`: 1–32 UTF-8 SSID bytes; `password_mode` is `set`, `keep`, or `open`. For `set`, enter 8–63 printable ASCII characters or exactly 64 hex digits. Otherwise send `password:""`; `keep` requires the currently configured SSID, `open` explicitly removes its password. |
| `/api/wifi/off` | `{}` — clears SSID and password and disables Wi-Fi. |
| `/api/mqtt/read` | `{}` |
| `/api/mqtt/broker` | `{broker, port}` — DNS/IPv4 host token, at most 63 ASCII characters; integer port 1–65535. |
| `/api/mqtt/auth` | `{username, password}` — at most 31/63 UTF-8 bytes respectively; send both empty to clear. A username without a password is allowed. |
| `/api/mqtt/discovery`, `/api/mqtt/enabled` | `{enabled}` — JSON boolean; separate operations. |

Wi-Fi replies expose only `{ssid, enabled, connected, password_set, ip}`; SSID is display text (nonprintable or invalid bytes are escaped) or `null`. MQTT replies expose only `{broker, port, auth, discovery, enabled, connected, topic}`; `broker` is `null` when unset. The backend privately checks MQTT username bytes but does not send them back. No password value is queryable; an acknowledgment and matching configuration do not establish that a password is correct, that the latest settings have connected, or that HA discovery was delivered. Light refreshes Wi-Fi status automatically and reads MQTT when its pane is opened. Credential data is only carried by the local POST and bounded USB or encrypted authenticated LAN writes, not saved in PC/browser storage or returned in errors.

### Native verification (without hardware)

Run `LIGHT_FIRMWARE_ROOT=/path/to/firmware python -m unittest pc_app.tests.test_light_firmware_pty -v` on POSIX with `g++`. This connects Light to the full firmware's real `SerialConsole` in a PTY with mocked Arduino/NVS, exercises controller-side writes, concurrent metadata refusal and E1.31-driven pixel output, and checks that fan duty is unchanged. It does not use or certify physical hardware.

## Read-only lighting diagnostics: `GET /api/lighting/diagnostics`

Requires exactly one current USB or authenticated LAN session header; no body or query parameters. The selected owner checks the session before device I/O. Returns `{session, version, status_led, pincfg, argb}` from fresh read-only queries, not cached lighting settings. `version` is the running firmware's `VERSION?` value, not its OTA release number.

- `status_led`: `STATUSLED?` is sent only for `TARGET=ESP32C6_LIGHT STATUS_LED=1`. A `readback` contains `gpio`, `tx` (`WAIT`, `OK`, `ERROR`, `HALTED`), `attempts`, `ok`, `fail`, `last_fail_stage` and `last_fail_err`. The last failure is retained after a successful retry. `TX=OK` reports driver completion and cleanup, not emitted light.
- `pincfg`: `PINCFG?` is sent only for `TARGET=ESP32C6_LIGHT PINCFG=1`. A `readback` contains `storage_state`, `pending` and the eight `effective` GPIOs (`-1` unassigned, `0` GPIO0). Pending saved changes are not part of the effective map.
- `argb`: `LEDS` → `LEDCOUNTS` supplies eight `counts` in channel order, including zero. These are the firmware's active pixel counts, not a measurement of connected LEDs or emitted light.

Each section has `state:"readback"` or `state:"unsupported"` when capability is absent. USB may also retain valid evidence beside a `state:"rejected"` section; authenticated LAN returns 409 for an explicit command refusal. Malformed/incomplete readback retires the session. Disconnect, maintenance and stale sessions return 409 without probing a replacement. Diagnostics do not activate lighting, create GPIO write revisions or arm OTA.

## ESP32-C6 ARGB GPIO (USB or paired LAN)

- `GET /api/gpio` reads `VERSION?`; only `TARGET=ESP32C6_LIGHT PINCFG=1` permits `PINCFG?`. Older firmware returns `{supported:false}`. Otherwise it returns `{supported, writable, port, revision, state, pending, allowed, configured, effective, verification, counts, count}`. Both pin maps are eight entries in channel order; `-1` is unassigned and `0` is GPIO0. `configured` may come from firmware defaults or saved settings; the protocol does not distinguish them when both report `VALID`. `counts` is the eight-entry `LEDCOUNTS` readback, not a measurement. The PC does not derive pin assignments from USB identifiers or the allowlist. A valid connector and factory MAC are required for writes; paired LAN obtains both from authenticated identity.
- `POST /api/gpio` takes exactly `{revision, channel, pin, confirm:true}`. The requested output alone changes in the saved map; `pin:-1` disables it. The other entries are preserved. Current device identity and the entire GPIO readback must still match the one-use revision. A fresh `PINCFG?` must confirm the configured map while the effective map stays unchanged. No automatic reboot. A second edit requires applying the first pending map.
- `POST /api/gpio/map` takes exactly `{revision, pins, confirm:true}`. `pins` starts with eight ARGB entries in channel order; each entry is `-1` or a unique controller-allowed integer GPIO, including GPIO0. On firmware advertising `PC_GPIO=1`, the table adds two entries in `PWR_SW`, `PWR_LED` order and saves all assignments atomically with `PINCFG SETROLES`; eight-entry requests preserve the PC assignments. A GPIO involved in a PC-role ownership change must first be released and the device rebooted. ARGB-only swaps still work. The same full-map readback and separate reboot rules apply. LED counts are not part of this write.
- With `PC_GPIO=1`, `/api/gpio` uses `PINCFG FULL?` and exposes `pc_configured` and `pc_effective` (two pins each, same order), and `pwr_led_level` (`null` when unassigned or unsettled; otherwise the electrical level `0` or `1`). `pending` and save/reboot verification cover all ten assignments. The input level is not part of the configuration revision. `power_pulse` reports `PC_PULSE=1`; `power_force_ms` is the supported 2000/5000 ms hold. With `PC_STATE=1`, `pc_state:{polarity,state,level}` reports separately validated physical state. Firmware without power-pulse support leaves PWR_SW assignment-only.
- `POST /api/gpio/reboot` takes exactly `{revision, confirm:true}` for a pending map. `{ok:true}` acknowledges only the restart request and retires the connection. USB recovery is explicitly requested; paired LAN may reverify the same selected identity when automatic connection remains enabled. On the new session call `GET /api/gpio`; `verification:"applied"` requires matching factory MAC and connector plus `PENDING=0` and an exact effective map. `"different_device"` and `"unconfirmed"` do not prove success. The verification expectation is in-memory only. After any interruption, reread, never automatically retry.
- `POST /api/gpio/count` takes exactly `{revision, channel, count, confirm:true}`. Supply a known strip count (integer 1–170) for an effective GPIO with no pending map; this works even if the output currently reports zero pixels. The route writes only `STRIP` and verifies fresh `LEDCOUNTS`; changing length can stop the output's effect. `count` is non-null only on confirmed count setup. An unassigned output cannot accept `STRIP`; apply GPIO first. Storage errors and a firmware-rejected count are not recovered by the PC.
- Channel selection still requires a complete `ARGBSTATE?` reporting a positive count. A zero count is not physical LED detection and does not by itself establish missing GPIO. Neither runtime pin map is used as firmware image identity or compared with `OTA? MAP_HEX`.

With Playwright Chromium, pyserial and `g++` installed, set `LIGHT_C6_FIRMWARE_ROOT` to a firmware checkout with `PC_GPIO=1` and the finite CDC fixture (Waveshare r9 or newer) and run `python -m unittest pc_app.tests.test_light_c6_pty pc_app.tests.test_light_gpio_native -v`. The tests compile the production C6 console in place without editing the firmware, and use a raw PTY, real loopback HTTP and browser controls with mocked board/NVS. No flash or physical USB is involved.

## GitHub Release update workflow

The production server adds `updates: {windows, firmware}` to `GET /api/state`. This is a snapshot of bounded background checks, not an installation grant. `ready` means newer compatible bytes were verified and cached. `checking`, `none`, `unavailable`, `unsupported`, `waiting` and `untrusted` distinguish active, absent, offline/invalid, not versioned, disconnected and missing publisher-trust conditions. Only fixed Light tag/asset pairs in their corresponding official repositories are considered. No browser-provided URLs, paths, manifest, digest for firmware or publisher override are accepted.

- `POST /api/releases/windows` is host-only and accepts `{version,digest}` from an explicitly confirmed `ready` Windows snapshot. `202` accepts preparation, not verified restart. Any active C6 update blocks Windows installation; a staged Windows restart blocks maintenance. The shared installer re-hashes its staged EXE, keeps the old EXE as `helper.exe`, and waits for the restarted Light loopback UI to serve exact bundled files before confirming startup.
- `POST /api/releases/firmware/inspect` accepts `{method:"usb"|"ota"}`. Performs fresh read-only preflight on the selected device and returns `{...inspection,token,candidate,board}` for current verified cache bytes. Confirm the port, connector, method and candidate in the UI.
- `POST /api/releases/firmware/apply` accepts `{token}`. A current one-use token, fresh device/publisher/slot readback, still-newer counter and successful re-verification of cached bytes are required. `202` admits work; monitor `firmware.phase`. The LAN path additionally requires current trusted private-network state before arming. Existing USB ROM and post-boot verification and signed device-side OTA are unchanged.
- Automatic firmware discovery requires a verified Waveshare board marker and exact connector/map/counter/source manifest. Signed candidates additionally require matching installed publisher trust and signature. Supported unsigned candidates retain source/digest/image checks and explicit USB or paired-LAN approval. Pairing does not provision publisher trust. The BIN board marker is zero-padded `FANARGB-WS-C6-ZERO-V1` at offset `0x154`; board identity is never inferred from COM descriptions.

## ESP32-C6 firmware (advanced local file maintenance)

- `GET /api/firmware/version` requires one current device-session header; POST with `{}` remains available. It reads running version/serial/target/connector and separate target-matching OTA counter when supported. It neither arms OTA nor creates an offer.
- `GET /api/firmware/compatibility` reads VERSION/OTA and returns supported/manual/port/variant/slot/board/version/release/OTA eligibility. Paired LAN also reports `usb_ready:false` and `secure_ota_ready`. It creates no offer or window. USB ROM flashing is unavailable through a LAN-only session.
- `POST /api/firmware/inspect {}` makes a fresh read-only preflight after file confirmation. Its opaque offer is expiring, one-use and bound to the exact current session/device/image constraints; disconnect or another inspection invalidates it.
- `POST /api/firmware/usb` requires exact loopback Host/Origin, octet-stream, one Content-Length of 1024–1310720, no transfer/content encoding, SHA256 in `X-Light-Image-SHA256` and the offer in `X-Light-USB-Confirm`. Body is an app-only BIN with no caller-defined offsets/commands. The USB owner checks ROM identity, partitions and exact written bytes. HTTP 202 is admission, not success.
- Firmware progress has active/phase/error/version/release/port/method. Completion requires exact ACK and fresh identity/build/counter on the expected slot. USB maintenance loans its serial connection; LAN maintenance loans its control socket to one worker. Ordinary writes and live feeds remain blocked. An old failed LAN result cannot replace active USB progress.
- `POST /api/firmware/ota` adds `X-Light-OTA-Signature` (128 lowercase hex raw P-256 r||s) and `X-Light-OTA-Publisher` (130 lowercase hex SEC1 key). The publisher must match installed trust and signature verification must pass. `OTA ARM` uses verified USB or authenticated LAN; the direct upload is `/ota/upload` on 8765. No redirect, caller URL, implicit signature downgrade or key installation.
- `POST /api/firmware/ota/local` takes the same bounded BIN/checksum/offer and one device-session header, with no publisher headers. Legacy native USB uses `OTA ARMLOCAL` and retains USB through verification. Paired C6 with `SECURE=1` uses `OTA ARMSEC <size> <sha256>` for either matching connector, checks `OK OTA_SECURE_ARMED` and `ARM_MODE=SECURE` with 1–45 seconds remaining. The window is peer/session-bound, one-use and revoked if control disconnects before admission.
- For paired OTA, control stays open through upload acknowledgment; the direct HTTP socket binds to the same selected local interface. After reboot, a fresh authenticated connection must report the same MAC/board/connector/map, exact expected ELF/counter and the former inactive slot. Wrong readback is never adopted; missing ACK remains failed/unconfirmed and no upload is retried. Best-effort DISARM cannot turn uncertainty into success.

### Required firmware wire and build identity

The already-running and replacement firmware must report one `FW VERSION=…` record for `VERSION?` with `TARGET=ESP32C6_LIGHT`, numeric `VERSION`, `USB=CDC|UART`, `USB_MAC` (12 lowercase hex characters of the eFuse factory base MAC, in esptool byte order), and `USB_ELF` (64 lowercase hex characters from `esp_app_get_description()->app_elf_sha256`). `OTA?` must report `READY=1 ARMED=0`, the matching `TARGET=FANARGB-OTA-V1:ESP32C6-LIGHT-CDC|FANARGB-OTA-V1:ESP32C6-LIGHT-UART`, decimal `ACTIVE=65536|1376256` (firmware must confirm the running slot matches the next boot slot), `MAX=1310720`, `MAP_HEX` (8 pin bytes in lowercase hex), and `VERSION` (positive uint32 release). The image must have the matching zero-padded 40-byte target at `0x120`, the pin map at `0x148`, and the little-endian uint32 release at `0x150`, with an ESP-IDF app descriptor and appended image hash. The USB consumer also checks the ROM boot selector and the previous app descriptor before writing. It rejects older/unknown contracts, mismatched provisioning or an armed OTA window without writing; it does not guess the slot or accept unverified reconnect.
