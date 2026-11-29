# Authenticated LAN control
N16R8 native USB operational targets only. Use Tools → Configure LAN control
over USB once. Generate a distinct 256-bit LAN key, copy it to a password
manager, save, and check LAN? IP/ENABLED. Select LAN / Wi-Fi in the main port
selector and enter IPv4 and key. Ordinary Serial commands and RGB frames share
the existing bounded console, fan watchdog, power budget and fault overlays.
One active USB/LAN console owner. USB input is discarded during LAN ownership;
disconnect LAN before USB provisioning. MQTT and autonomous control retain
their existing independent operation. Reconnect keeps the key only in process
memory. The headless USB agent does not connect via LAN.
TCP 8766: random 32-byte challenge, mutual HMAC-SHA256 proofs, each frame
length (uint16 BE), sequence (uint32 BE), payload, HMAC over nonce, direction,
header and payload. Monotonic counters, size limits, 20 s idle timeout, single
peer. Separate OTA key. No TLS/confidentiality; trusted LAN only, no port
forwarding. Wi-Fi/MQTT credentials and LAN/OTA pairing remain USB-only.
On a broken connection, thermal watchdog and leased profiles expire normally.
