# Separate ESP32-S3 N16R8 prototype

This is the user-confirmed prototype wiring, not the Altium PCB configuration.
All eight channels remain available. GPIO35/36/37 are reserved for Octal PSRAM;
GPIO46 is not used. Native USB GPIO19/20 remain dedicated to USB.

| FAN/ARGB | PWM | TACH | ARGB |
|---|---|---|---|
| 1 | 21 | 47 | 48 |
| 2 | 17 | 11 | 18 |
| 3 | 39 | 40 | 41 |
| 4 | 42 | 2 | 1 |
| 5 | 6 | 5 | 4 |
| 6 | 16 | 15 | 7 |
| 7 | 10 | 9 | 8 |
| 8 | 14 | 13 | 12 |

Build: `pio run -e esp32s3_n16r8_native_usb_prototype`.
The separate `esp32s3_n16r8_native_usb_prototype_dc_validated` build allows
partial supply-PWM only after the existing physical power-stage validation.
GPIO17 is PWM2 and GPIO18 is ARGB2; neither is an NTC or DS18B20 input. No spare permitted internal ADC
input remains with this exact map. Disable any previous GPIO18 NTC before
rewiring or commissioning the prototype. Use a suitable external ADC or
reassign other signals only after separate hardware review.

Use the **PROTOTYPE-R2** artifact, not the standard N16R8/PCB image.
For first installation, with the PC off and external circuits isolated,
back up configuration and flash the appropriate PROTOTYPE-R2-FULL.bin at 0x0
(overwrites NVS). A plain application-only write is appropriate only with
verified matching partition/active slot, not as a blind update.

The prototype has a separate GPIO namespace (pinmap-proto-v2). The earlier R1 prototype had PWM2/ARGB2 reversed; its saved map is deliberately not reused. It does not
inherit or overwrite the PCB's saved pin map when preserving NVS. GPIO FACTORY
restores the prototype defaults; subsequent custom GPIO edits remain
reboot-only and validated. Firmware reports N16R8_PROTOTYPE=1 PROTO_REV=2. The Windows
GPIO dialog reads this capability and uses the matching factory values.
OTA targets N16R8-PROTO2-LOCKED and N16R8-PROTO2-DC are distinct from the
previous standard N16R8-R2 and R1 prototype targets. Switch from the old map over USB using the corrected FULL image to reset NVS; configure the OTA key again. The first switch to prototype must be
done over USB; later OTA must use the matching prototype application BIN.
The standard GitHub Releases downloader still selects standard firmware;
download prototype artifacts explicitly from the CI build.

No PCB files, standard/legacy board routing, thermal logic, PWM polarity,
or protection behavior are changed. Verify all physical connections and
fail-ON hardware before energizing fans. The new map is compile/test
validated only when the corresponding CI passes; no physical test is implied.
