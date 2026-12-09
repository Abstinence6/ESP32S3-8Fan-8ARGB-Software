# Game lighting in FanARGB Light

Light has explicit local adapters for Dota 2, Forza Data Out, BeamNG.drive,
Live for Speed, and EA F1 UDP formats 2023–2026. The previous CS2 adapter remains
available for compatibility. The interface starts with Dota 2; adding games does
not make CS2 a prerequisite.

These adapters use published telemetry interfaces. They do not read process
memory, inject code, install plugins, or alter game files automatically. The
game runs on the **same PC** as Light. The controller can use verified USB or
authenticated C6 LAN; this does not expose the game listener to the network.
Consoles and games on another PC cannot send to these loopback listeners.

## Implemented catalog

“Implemented” means the specified decoder, setup export, local receiver and
shared RGB path are implemented and covered by synthetic fixtures and socket
tests. It does **not** claim that every store edition, game patch or physical
controller has been tested in a real game session.

| Selection / API `game` | Exact supported format | Default local port | Lighting inputs |
| --- | --- | --- | --- |
| Dota 2 / `dota2` | Valve GSI, app ID 570, flat local player/hero data | HTTP 8768 `/gsi` | Hero health, death, mana, Radiant/Dire |
| Forza / `forza` | Little-endian Data Out: 232-byte Sled and 311/324/331-byte packets; common Sled fields only | UDP 20055 | Current/max RPM, local velocity, tyre slip |
| BeamNG.drive / `beamng` | OutGauge, 92 bytes or 96 with optional signed ID, vehicle code `beam` | UDP 4444 | Throttle, braking, shift/warning lights, fuel |
| Live for Speed / `lfs` | OutGauge, 92/96 bytes | UDP 4444 | Throttle, braking, shift/warning lights, fuel |
| F1 23 / `f1_23` | EA UDP 2023, packet version 1 | UDP 20777 | Throttle, braking, rev lights, DRS |
| F1 24 / `f1_24` | EA UDP 2024, packet version 1 | UDP 20777 | Same |
| F1 25 / `f1_25` | EA UDP 2025, packet version 1 | UDP 20777 | Same |
| F1 25 — 2026 Season Pack / `f1_26` | EA UDP 2026, packet version 1; not a claimed standalone F1 26 product | UDP 20777 | Same |
| CS2 compatibility / `cs2` | Existing Valve GSI, app ID 730 | HTTP 8767 `/gsi` | Existing team, health, bomb and round themes |

Forza's official current specifications cover **Forza Motorsport (2023)** and
**Forza Horizon 6**. The common-prefix adapter also accepts the compatible
Data Out layouts used by **Forza Motorsport 7**, **Forza Horizon 4**, and
**Forza Horizon 5**. Motorsport documents the inherited FM7 interface; MOZA's
own integration instructions document local FH4/FH5 setup. This is protocol
compatibility, not a claim of separately tested game installations.
[Motorsport specification][forza] · [Horizon 6 specification][fh6] ·
[MOZA FH4/FH5 integration instructions][fh45]

## Set up a game

In **OpenRGB / мережа → Підсвітка в іграх**, choose the game and a free local
port. Expand **Налаштувати гру** for its instructions, or download them.
Configure the game, select available ARGB channels and brightness, then press
**Увімкнути гру**. Selecting a game, changing a port and exporting instructions
do not start a listener. Changing the selection while another game is running
requires another explicit start/apply action. Stop always stops the running
integration, even if a different selection is displayed.

Only one game adapter runs at a time. If another telemetry application occupies
the port, choose a free port in both the game and Light. Light reports a bind
failure and does not silently share a UDP socket. Games sending to a single
destination cannot feed two independent listeners on the same port. The UI
reports accepted, rejected and ignored packet counts plus a bounded rejection
reason to distinguish a format mismatch from a game that has not sent anything.

### Dota 2

Download `gamestate_integration_fanargb_light_dota2.cfg`. Place it under
`game/dota/cfg/gamestate_integration/` inside the Dota 2 installation. Add
`-gamestateintegration` to the Steam launch options and restart the game.
Valve documents that launch opt-in; the Dota2GSI implementation documents the
CFG directory and the player, hero and map fields used here.
[Valve announcement][dota-opt-in] · [Dota2GSI implementation][dota]

The export requests only provider, map, player and hero categories. The local
192-bit token is included in the CFG; keep the file private. The decoder requires
a playing local player, Radiant/Dire team, a valid hero, active pre-game or game
state, and an explicit unpaused map. Nested spectator data, hero selection,
post-game and menus produce no frames. Low health takes priority over low mana.
Dota's provider does not carry the local Steam ID, so the CS2 provider/player
identity comparison is deliberately not reused.

### Forza

Enable **Data Out** under **HUD and Gameplay / Gameplay & HUD**, use IP
`127.0.0.1` and the same port as Light. Motorsport can use **Sled** or **Dash**;
Horizon 6 has a fixed format. Avoid ports **5200–5300**, which Horizon 6 reserves
for its outgoing socket. Light rejects that range before changing an existing
RGB owner. [Official Forza setup][forza] · [Horizon 6 setup][fh6]

Older Microsoft Store editions may restrict localhost delivery. Light does not
change Windows network isolation exemptions; protocol compatibility cannot
remove an edition's network restrictions. Console telemetry is not accepted.
If no packets arrive while driving, check the edition, selected port and any
existing telemetry application.

Only common leading fields are read. Horizon's extra Dash offsets are not
guessed, and FH6's integer puddle fields are not treated as Motorsport floats.
Known sizes, race state, finite floats, RPM ranges and forward timestamps are
checked. Inactive race state clears the theme. Duplicate/out-of-order active
packets do not renew it. A timestamp reset after five seconds without a valid
sample is allowed; integer wraparound is supported.

### BeamNG.drive and Live for Speed

For BeamNG, enable **Options → Other → Protocols → OutGauge** with IP `127.0.0.1`
and the selected port. For LFS, the downloaded instructions contain these lines
for the game's `cfg.txt`, using your chosen port:

```text
OutGauge Mode 1
OutGauge Delay 5
OutGauge IP 127.0.0.1
OutGauge Port 4444
OutGauge ID 0
```

LFS Mode 1 selects driving rather than replay output. OutGauge is available
in the internal/cockpit view. BeamNG documents its time/player ID as constant
zero, so its decoder does not reject every packet after the first. The optional
final signed ID is accepted but not used.
[BeamNG protocol specification][beamng] · [LFS OutGauge specification][lfs]

**OutGauge has no explicit menu/pause flag.** These integrations stop frames
after five seconds without packets; they cannot detect a pause if a game or
mod keeps publishing unchanged active telemetry. Stop explicitly when needed.
The LFS decoder rejects repeated/out-of-order time counters; that check cannot
be applied to BeamNG's constant timestamp.

### EA F1

Enable UDP telemetry, disable broadcast, use `127.0.0.1` and the selected port,
and choose the **exact UDP year** shown in Light. 20–60 Hz is sufficient. The
2026 Season Pack has a separate format selector; older settings may still select
2025. Select 2026 in both the game and Light for `f1_26`.
[EA F1 25 / 2026 announcement and attachments][f1-post]

The decoder reads the local player's Car Telemetry only after a matching recent
Session packet. Unsupported year/version, wrong size, non-finite values,
out-of-range player indexes and invalid pedals are rejected. Pause, spectating,
unknown session type, absent player and stale session state stop frames.
Session heartbeats do not renew old telemetry. Overall frame counters reject
duplicate/out-of-order updates; eight retired session IDs are fenced. Other
known packet types are ignored and cannot generate a theme.

| UDP year | Header bytes | Session bytes | Car Telemetry bytes | Car records |
| --- | ---: | ---: | ---: | --- |
| 2023 | 29 | 644 | 1352 | 22 × 60 bytes |
| 2024 | 29 | 753 | 1352 | 22 × 60 bytes |
| 2025 | 29 | 753 | 1352 | 22 × 60 bytes |
| 2026 Season Pack | 29 | 926 | 1448 | 24 × 59 bytes |

Session/Car Telemetry packets are version 1. The 2026 engine temperature is
one byte, changing tyre-pressure offsets. Fixtures cover the first and last
car in each grid. Offline pause may stop telemetry without a pause flag;
freshness still expires. [EA 2023 structures][f123] · [EA 2024 structures][f124] ·
[EA 2025 structures][f125] · [EA 2026 structures][f126]

The current Season 8 PDF (document version 1.2) retains these consumed packet
layouts and adds F2 driver IDs. Its header example uses product `gameYear=25`
with `packetFormat=2026`; the earlier TXT says 26. The adapter accepts both
documented product-year values while keeping wire format/version/size strict.
[EA Season 8 specification][f126-s8]

### Existing CS2 compatibility

The old `gamestate_integration_fanargb_light.cfg` and app ID 730 behavior are
preserved. Place the CFG in `game/csgo/cfg` and restart the game. Legacy API
requests omitting `game` still select `cs2`; new UI requests select explicitly.
No new CS2 feature is required by other integrations. [Valve GSI][cs2]

## Lifetime, privacy and controller behavior

Listeners bind to `127.0.0.1` and exist only while this RGB source owns the
verified device session. Restart, disconnect, source change, maintenance and
explicit stop close the listener. Late callbacks from a closed generation are
discarded. No listener is restored automatically from profiles or settings.

HTTP GSI uses a token, strict framing, 8 KiB headers, 16 KiB JSON and a one-second
total request deadline. Duplicate JSON fields/headers, non-finite numbers,
excessive nesting, browser Origin, compressed/chunked requests are rejected.
UDP has one worker, a bounded receive buffer and a 4096-byte datagram limit;
there is no thread/queue per packet. Native game UDP protocols have no token:
other local applications can send datagrams, which must still pass the decoder.

Only a visual theme, monotonic receipt time, bounded diagnostics and small
protocol state for freshness/order checks are retained. Raw payloads, Steam IDs,
names, positions and telemetry histories are not logged or persisted. Only the
GSI token is saved, when GSI is explicitly configured or enabled. Exporting UDP
instructions does not create a token/settings file.

Frames respect selected available ARGB channels, device LED counts and
brightness. They never change fan PWM. After five seconds without fresh data,
frames stop; firmware stream expiry returns to the previous native scene. The
same RGB owner arbitrates Studio, SDK/OpenRGB, E1.31 and games.

## Additional games: available routes and remaining work

There is no universal game-state protocol. A title outside this catalog is not
implicitly supported because it uses Steam, Unreal Engine, Unity or RGB.
The registry allows more decoders without changing the device stream path.
Concrete remaining candidates are:

| Game or family | Published route | What Light still needs |
| --- | --- | --- |
| DiRT Rally / DiRT Rally 2.0 | `extradata="3"` UDP; [Simucube's integration setup][dirt] | Verify byte layout and pause/lifetime behavior; implement a dedicated decoder. F1 packets are not interchangeable. |
| Project CARS 2 | SMS UDP header plus game-state/timing packets; [header mirror][pcars] | Verify version and correlate viewed car with local participant. A physics-only parser would also follow spectator cars. |
| EA SPORTS WRC | [EA customizable UDP structures][wrc] | Read/version-check generated `readme/channels.json` and packet structures, or export an exact custom structure. No guessed fixed offsets. |
| Euro Truck Simulator 2 / American Truck Simulator | [SCS Telemetry SDK][scs] | An explicitly installed SDK plugin and local bridge; neither is bundled or installed automatically. |
| RaceRoom Racing Experience | [Developer's shared-memory API][raceroom] | A version-checked reader of the published mapping and player/pause validity fields. No process-memory scanning. |
| Microsoft Flight Simulator 2020/2024 | [Microsoft SimConnect SDK][simconnect] | A dedicated SimConnect client and flight-state mapping. |

For games with a companion that controls OpenRGB, use its documented **OpenRGB
SDK** output and Light's OpenRGB connection. The OpenRGB project documents
external app control and links Aurora/Artemis clients. Which game events or
screen/audio colors are available depends on that companion. Select the
OpenRGB/SDK source explicitly; Light does not manufacture missing game telemetry
or install third-party companions automatically. [OpenRGB SDK][openrgb]

## Validation and manual acceptance

`test_light_game_protocols.py` constructs independent little-endian fixtures
from the referenced layouts. It covers all supported years/sizes, last-car
boundaries, truncated/oversized packets, NaN/Infinity, counter wrap/reordering,
pause/spectator/menu states, stale Session versus fresh Telemetry, port conflicts,
thread-start failures and stopped generations. Real localhost HTTP/UDP sockets
exercise authentication, shutdown, counters, channels and brightness limits.
`test_light_games_integration.py` drives the local API through the shared owner
into mocked USB frames, including Forza/F1 and session loss.
`test_light_games_browser.py` covers selection, custom ports, download without
activation, device session headers and small-screen layout.

Physical acceptance still requires a live game/edition/controller session:
select the exact format, check packet counters and theme, test menu/pause/exit,
disconnect/reconnect the controller, and confirm that device-session loss
requires explicit restart. Synthetic tests do not replace that check.

## Protocol sources

Reviewed 2026-12-09. Dota field mapping cites the implementing library; the launch
flag cites Valve. Forza/F1/BeamNG/LFS layouts cite the game developers. Peripheral
vendor setup documentation is identified separately.

[forza]: https://support.forza.net/hc/en-us/articles/21742934024211-Forza-Motorsport-Data-Out-Documentation
[fh6]: https://support.forza.net/hc/en-us/articles/51744149102611-Forza-Horizon-6-Data-Out-Documentation
[fh45]: https://support.mozaracing.com/en/support/solutions/articles/70000625637-forza-horizon-4-5-telemetry-configuration
[beamng]: https://documentation.beamng.com/modding/protocols/
[lfs]: https://www.lfs.net/programmer/insim
[dota]: https://github.com/antonpup/Dota2GSI
[dota-opt-in]: https://store.steampowered.com/news/posts/?appids=570&enddate=1656109094&feed=steam_community_announcements
[f1-post]: https://forums.ea.com/blog/f1-games-game-info-hub-en/ea-sports%E2%84%A2-f1%C2%AE25-2026-season-pack-udp-specification/12187347
[f123]: https://forums.ea.com/t5/s/tghpe58374/attachments/tghpe58374/f1-23-en/20144/1/Data%20Output%20from%20F1%2023%20v29x3.docx
[f124]: https://forums.ea.com/t5/s/tghpe58374/attachments/tghpe58374/f1-24-general-discussion-en/4624/1/Data%20Output%20from%20F1%2024%20v27.2x.docx
[f125]: https://forums.ea.com/t5/s/tghpe58374/attachments/tghpe58374/f1-games-game-info-hub-en/61/5/F1%2025%20Telemetry%20Output%20Structures.txt
[f126]: https://forums.ea.com/t5/s/tghpe58374/attachments/tghpe58374/f1-games-game-info-hub-en/61/8/2026%20Season%20Pack%20Telemetry%20Output%20Structures%20%281%29.txt
[f126-s8]: https://forums.ea.com/t5/s/tghpe58374/attachments/tghpe58374/f1-games-game-info-hub-en/61/10/Data%20Output%20from%20F1%2025%202026%20Season%20Pack%20%28Season%208%29.pdf
[cs2]: https://developer.valvesoftware.com/wiki/Counter-Strike:_Global_Offensive_Game_State_Integration
[dirt]: https://docs.simucube.com/TunerSoftware/games/DirtRally.html
[pcars]: https://github.com/saildeep/pcars2-udp/blob/master/SMS_UDP_Definitions.hpp
[wrc]: https://forums.ea.com/t5/s/tghpe58374/attachments/tghpe58374/wrc-general-discussion-en/2667/1/EA%20SPORTS%20WRC%20-%20UDP%20Telemetry%20Guide%20%28v1.3%29.pdf
[scs]: https://modding.scssoft.com/wiki/Documentation/Engine/SDK/Telemetry
[raceroom]: https://github.com/kwstudios-sweden/r3e-api
[simconnect]: https://docs.flightsimulator.com/html/Programming_Tools/SimConnect/SimConnect_SDK.htm
[openrgb]: https://openrgb.org/sdk.html
