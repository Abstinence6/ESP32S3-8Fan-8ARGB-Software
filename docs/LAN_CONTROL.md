# LAN / Wi-Fi control without a key (API 2)

N16R8 native USB operational targets only. Configure the controller's ordinary
Wi-Fi SSID/password through USB once (not a LAN key). LAN control starts
automatically whenever Wi-Fi is connected, including after a reboot.

Select **LAN / Wi-Fi** in the main port selector and click **Знайти контролери**.
Choose the discovered controller by its stable ID and address, then connect.
The search runs in the background for three seconds; manual IPv4 remains
available if multicast is blocked or the firmware does not advertise discovery.
There is no password, shared secret, pairing, or per-client key.
The GUI verifies the selected controller's ID and hardware target through
`VERSION?` and `WIFI CONFIG?` before attaching the control transport. It saves
that identity and can find the same controller after a DHCP address change.
Older firmware without identity fields continues to use explicit/manual IP.
The Service → LAN settings
dialog can read the IP and persistently enable/disable LAN via USB:
`LAN ON`, `LAN OFF`, `LAN?`. New API 2 defaults to enabled; old LAN keys and
old key-based enable state are not used. Both app and firmware must be updated
together; the old authenticated API 1 is not supported by the new app.

**Trusted network only.** Any device that can reach TCP 8766 may control the
controller, including fan/ARGB settings. There is no authentication, integrity
against a malicious peer, or encryption. Use a trusted/isolated local network;
never forward the port to the internet. Keep the existing Wi-Fi/MQTT credential
and OTA configuration commands USB-only. The OTA update service remains separate
and authenticated, with automatic desktop credential handling.

TCP 8766: both peers exchange the public greeting `FANARGB-LAN-2\\n`, then
exchange records consisting of length (uint16 BE), sequence (uint32 BE), and
payload (1–1024 bytes). Sequence counters detect framing/order errors, not
malicious replay. Incoming complete ASCII commands and RGB frames are validated
before passing to the existing console. One active console owner, bounded
buffers and 20 s idle timeout. USB input is discarded during LAN ownership;
disconnect LAN before USB configuration. MQTT and autonomous cooling continue.
Existing temperature watchdog, fan protection, ARGB power budget and
USB/OTA safety checks are unchanged. On connection loss, thermal watchdog and
leased profiles expire normally.

## Discovery and diagnostics

Firmware advertises `_fanargb._tcp.local.` on TCP 8766, with TXT fields `id`,
`api=2`, `target`, `version`, `web_port` and `ota_port`. Only supported API and
hardware targets are selectable. Advertisements and MAC-derived IDs are not
authentication: a malicious LAN participant can impersonate them. The normal
trusted-network restriction above still applies. No settings are written while
checking identity. A conflicting ID or changed hardware target requires an
explicit new selection; automatic reconnect never substitutes an unrelated IP.

Open **Діагностика зв’язку** in the ARGB network card, or **Перевірити** in the
connection warning. The dialog remains available after disconnect.
It separates the PC transport (TCP, USB or agent proxy),
protocol heartbeat, and the ESP's last observed Wi-Fi state. After TCP loss,
the last Wi-Fi reading remains visible with its age; TCP failure alone is not
labelled a radio disconnect. Updated firmware also reports the connection
phase, RSSI/channel, attempt/drop counters, last numeric disconnect reason,
uptime and reset cause. Missing fields on older firmware remain unknown.
The local journal retains at most 200 connection events and displays the
latest 50, without credentials or command payloads.

The ESP's Wi-Fi and reset reason numbers are raw SDK values. Capturing them
helps distinguish a reconnect from a controller reboot; it does not prove an
RF, power or router cause without testing the actual hardware/network.
