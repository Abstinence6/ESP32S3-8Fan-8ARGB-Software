# Counter-Strike 2 lighting

Light supports Counter-Strike 2 (Valve app ID 730) through its Game State
Integration HTTP output. This is opt-in, local input for the shared RGB stream
owner, available through verified USB or authenticated C6 LAN. It does not
inspect game memory, inject code, change game files or claim support for other
games.

In **OpenRGB / мережа → Counter-Strike 2**, download the configuration file and
place `gamestate_integration_fanargb_light.cfg` in the game's
`game/csgo/cfg` folder. Restart the game, select the Light channels and brightness,
then choose **Увімкнути CS2**. Exporting a file alone never starts the listener.
The file contains a local secret and should not be shared.

The loopback listener uses `127.0.0.1:8767/gsi`, a random 192-bit token, strict
request framing, 8 KiB headers, 16 KiB JSON and a one-second total read deadline.
Duplicate JSON fields, duplicate headers, non-finite numbers, excessive nesting,
browser Origin, compressed and chunked requests are rejected. Only the visual
theme and monotonic receipt time are retained. Raw payloads and Steam IDs are not
logged or persisted. Only the token is saved; the stream never auto-starts.

Supported themes cover CT/T, low health, death, bomb planted and round result.
Events must describe the local player in a live/warmup match. Menus, spectator
state and data older than five seconds produce no frames. The firmware's stream
expiry returns to the previous native scene. Switching to Studio, SDK or E1.31,
disconnecting, maintenance and explicit stop close the game listener through the
same RGB owner. Frames never change fan PWM.

Tests use synthetic game JSON and local sockets; they do not modify a real game.
Physical controller/game sessions remain a manual acceptance check.

Official references:
- <https://store.steampowered.com/news/app/730/view/687522235410286587>
- <https://blog.counter-strike.net/2015/12/13325/>
- <https://developer.valvesoftware.com/wiki/Counter-Strike:_Global_Offensive_Game_State_Integration>
