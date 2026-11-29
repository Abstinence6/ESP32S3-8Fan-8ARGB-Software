# LAN / Wi-Fi control without a key (API 2)

N16R8 native USB operational targets only. Configure the controller's ordinary
Wi-Fi SSID/password through USB once (not a LAN key). LAN control starts
automatically whenever Wi-Fi is connected, including after a reboot.

Select **LAN / Wi-Fi** in the main port selector, enter the ESP32 IPv4 address,
and connect. There is no password, shared secret, pairing, or per-client key.
The GUI remembers only the IP for LAN reconnects. The Service → LAN settings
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
