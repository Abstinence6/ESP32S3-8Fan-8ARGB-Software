# Reliable controller connections and RGB ownership

Selected work: Software 1, 2, 3 and 7 from the repository review. Existing split-repository update handling remains intact.

## E1.31 ownership

The agent and GUI must never both bind UDP 5568. A separate loopback TCP lease allows the GUI to request ownership regardless of whether its controller transport is USB, the serial proxy or LAN. The GUI requests ownership only with an attached transport and valid LED geometry from that session. The agent closes its UDP socket before acknowledging the lease. The GUI closes UDP before releasing its lease on controller disconnect; its enabled preference is preserved, and it reacquires ownership after fresh geometry on reconnect. A GUI opened without a controller cannot steal background RGB. A closed process releases both sockets. Both sides retry a temporarily occupied UDP port without changing the user's enabled preference. Temperature polling and serial forwarding continue while UDP is unavailable. Lease negotiation is nonblocking and bounded.

## Geometry and diagnostics

One parser accepts exactly eight LED counts, each 0..170. Zero disables only that channel. A malformed readback cannot disconnect the serial transport. Changed geometry clears queued stale frames for disabled outputs.

A bounded connection journal distinguishes the transport, protocol heartbeat and the last observed ESP Wi-Fi state. Losing TCP does not prove that the radio disconnected. Extended WIFI_CONFIG fields are optional for older firmware. The UI shows the age of the last radio observation, disconnect counters/reason and reset/uptime when available.

## Discovery and identity

Browse `_fanargb._tcp.local.` in a bounded background job using python-zeroconf. Advertisements provide candidates, never authority to configure a device. The selected connection verifies LAN API 2 and reads VERSION? / WIFI CONFIG? before becoming the active GUI transport; TARGET comes from VERSION. A discovered device ID must match the 12-digit efuse identity returned by firmware. A saved identity is re-resolved after DHCP changes; duplicate IDs with different addresses are rejected. Legacy manual-IP connections remain supported.

Firmware contract: TXT `id`, `api=2`, `target`, `version`, `web_port`, `ota_port`; stable `DEVICE_ID` in VERSION and WIFI_CONFIG. Optional radio fields: STATE, RSSI, CHANNEL, REASON, DROPS, ATTEMPTS, UPTIME_MS, RESET. RSSI=0 / CHANNEL=0 mean unavailable. No credentials are advertised or journalled.

Primary API reference: https://python-zeroconf.readthedocs.io/en/stable/api.html

## Validation

Real loopback sockets prove lease ordering and recovery. Shared parser and RGB queue tests cover disabled geometry. Diagnostic tests cover TCP loss with a previously connected radio, legacy fields, uptime wrap and reboot evidence. Discovery tests use real ServiceInfo objects and local LAN peers to prove identity mismatch rejection, cancellation and no writes before verification. Offscreen Qt tests exercise user preferences and UI states; the complete existing suite remains a regression gate.
