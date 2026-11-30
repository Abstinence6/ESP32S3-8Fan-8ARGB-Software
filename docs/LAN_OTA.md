# Authenticated LAN OTA — N16R8 native USB

**Experimental, opt-in; physical board qualification is still required.**
Only standard N16R8 Native USB 8-channel builds (locked or explicitly DC-unlocked)
without compile-time PC_POWER/DS18B20 GPIOs participate. The running image must
be in one of two same-size OTA slots. The exact locked/DC build marker must
match. No partition table, bootloader, NVS or merged FULL.bin is written.
A new image must be a compatible application BIN.

1. Install the initial OTA-enabled firmware over USB using the appropriate
   partition map. Preserve NVS with application-only USB flashing only when
   the active application slot and existing partition map are verified. A full
   flash at address 0 erases NVS; save settings first.
2. Configure Wi-Fi through the existing USB settings. In Service → OTA through
   Wi-Fi, click **Prepare OTA over USB** (Підготувати OTA через USB) once.
   The desktop generates a random 32-byte key, provisions it over USB, and
   stores only a Windows-user DPAPI-encrypted credential after ESP32 ACK.
   No manual key entry or clipboard step is needed. No OTA listener is created
   on fresh NVS. The key is not sent over the network, included in portable
   backups or printed in responses. `OTA KEY OFF` over USB disables the
   listener and removes the local credential after ACK; `OTA?` reports support,
   IP, port and target. Preparing OTA again rotates the previous key.
3. LAN/Wi-Fi control uses a separate keyless API 2; OTA remains authenticated.
   On the same Windows account and PC, choose the verified application BIN
   (release downloader supports extracting the app from the existing firmware
   ZIP) and enter the IP. The app uses the protected credential automatically.
   One paired controller is supported per app configuration; re-pair via USB
   after NVS reset, moving to a different Windows user/PC or switching controllers.
   Explicit confirmation of isolated/PC-off maintenance and physical fail-ON
   remains required. A matching official GitHub release is still user-selected;
   no silent updates occur.
4. The controller accepts a short-lived random challenge and HMAC-SHA256 over
   operation, target, length and SHA256 of the exact image. The authenticated
   request is one-use. The SHA, build marker and ESP image validation must all
   pass before selecting the inactive partition. HTTP is plaintext on TCP
   8765; HMAC authorizes the exact bytes, but does not provide TLS confidentiality,
   signed firmware or protection against LAN denial of service. Never forward
   the port to the internet.
5. During a verified transfer the main task commands all fans to 100%, refuses
   calibration/known running PC or active power-switch pulse, suspends normal
   Serial/MQTT/lighting control, and enforces transfer/idle timeouts. A broken or
   rejected upload cannot select the new slot. Hardware fail-ON across MCU
   reset remains mandatory. A successful acknowledgement means only that the
   boot slot was selected, not that the new application was proven healthy.
6. If the new firmware starts and is reachable, the authenticated manual
   rollback button can select the recorded previous application only if its
   partition SHA matches the recorded value. The record is updated only when
   selecting a boot image. If the new application cannot start, recover via
   USB. Automatic rollback after boot crash requires an ESP-IDF bootloader
   built with CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE; the stock Arduino
   bootloader configuration is not claimed to provide it.

API: GET /ota/challenge returns nonce, target and slot size. POST
/ota/upload or /ota/rollback uses Content-Length, X-OTA-Nonce, X-OTA-SHA256
and X-OTA-MAC. MAC = HMAC-SHA256(key, UTF-8 canonical text:
FANARGB-OTA-1 newline nonce newline operation newline target newline decimal
length newline lowercase image SHA256). Rollback uses length 0 and 64 zero
hex characters in the digest. Only desktop upload is supported in this
version; browser root is an informational endpoint, not an upload form.
See the source and pc_app/lan_ota.py for details.

Once OTA has selected app1, blindly writing an application to USB address
0x10000 is not a reliable update. The manual USB path blocks application-only
writes when the active slot is unknown or not at 0x10000. The unified automatic
USB workflow below verifies the actual partition table and writes only the
confirmed active application slot.


## Unified latest-release update
The Firmware tab now exposes **Check updates / Update OTA / Update USB** in one workspace. Check is read-only. Either update button requires one explicit maintenance confirmation; it resolves the latest stable release and validates the complete release manifest and image SHA-256, then writes the application BIN without a save-file dialog. The already installed or newer stable version is not rewritten. Unknown release numbers require explicit confirmation that replacing the installed image may be a downgrade. A connected ESP32 must respond to VERSION; OTA also requires the Windows credential and a fresh network challenge confirming the exact release target and sufficient slot capacity. USB automatically requests fresh OTA? metadata on every explicit update click, with a five-second timeout before confirmation; missing legacy serial metadata is not a reason to reject network OTA. Conflicting serial target/IP, incompatible network target, changed connection, known PC ON, missing OTA credentials or unconfirmed active USB slot block the relevant operation. Automatic USB application writes support either confirmed active OTA slot. Before writing, esptool reads the real partition table at 0x8000; MD5, non-overlap, two equal OTA app slots, active offset, encryption flags and image/sector fit must all pass. Only that application slot is written. The legacy manual BIN path remains restricted to 0x10000 unless deliberately selecting FULL recovery (NVS reset). There is no automatic fallback to FULL, rewriting a known newer release, background flashing, or claim that transfer acknowledgement proves a successful boot. Reconnect after reboot to confirm the reported version. Pairing, rollback, manual BIN selection and optional archive downloads remain available in the advanced menu. No firmware-side safety interlock is changed.

### Completion and interrupted acknowledgement
The OTA controls are released on actual worker-thread completion, including exceptions or a missing result, not merely on the upload-result signal. A missing acknowledgement is an unconfirmed outcome, not permission to retry automatically. Check VERSION after the controller has rebooted. No control is released while the worker is still running. The auto update also compares the exact image SHA-256 inside the upload worker before POST.
