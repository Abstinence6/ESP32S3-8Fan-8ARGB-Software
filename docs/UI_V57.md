# UI v57

Implementation reference: FanARGB_UX_prototype_v57.html.

The production shell has three sections: Охолодження, Підсвітка, Налаштування. Cooling exposes Керування, За програмами, Канали FAN; history and CPU/GPU Power are not visible. The primary temperature curve remains the only user-facing curve. FAN group actions share the header, without a repeated membership caption.

The unified settings bar has Windows, Прошивка, Wi-Fi, MQTT / HA, GPIO, Датчики ESP32, Консоль, Графіки. Windows includes NWinfo readings and the helper actions in one row. The duplicate backup and installed-channel panels are removed from visible navigation. The console has no diagnostic cards; the safety banner can still open the existing diagnostic view.

The ARGB table owns the real per-channel settings and shared 5 V current budget. Budget-only edits use the existing acknowledged configuration/readback transaction. Draft edits are not discarded by periodic status messages. Static FAN/ARGB explanatory notes are removed; the safety confirmations and dynamic error/status feedback remain.

The firmware page embeds one OTA form and reuses its asynchronous validation, credential protection and rollback handlers. The displayed OTA port is the actual firmware port 8765 (not the mock's 3232); the port is not editable because the protocol uses a fixed port. No firmware protocol or safety limits are changed. The production feature flags for optional peripherals remain unchanged.

Tests cover navigation, budget-only updates, and safe OTA pairing. No physical controller is required for the UI smoke tests.

## Layout refinement

The exact v57 HTML was used to check the FAN/ARGB table headers and footers, channel visibility labels, firmware cards and console. Bulk visibility buttons are removed. The header counts describe local visibility and permitted outputs (not measured physical power), ARGB names can be saved on the PC separately, and real ESP32 acknowledgements and dynamic status remain visible.

GitHub Releases and USB firmware cards share a row when the available width permits. The OTA actions form an ordered, responsive row; local application BIN selection, the actual fixed port 8765 and safety validation remain available. Authenticated LAN setup is now in Wi-Fi settings rather than the OTA card. Console clear is above the log. Narrow windows wrap actions rather than clip them. The group-preview regression now checks the v57 active-chain calculation on hide and restore without changing stored membership. CI captures all eight settings tabs and all six operational tabs for review.

## Network and remaining v57 workspace refinement

OpenRGB / network now uses paired native cards, with the existing SDK and E1.31 bridge controls, and an embedded editor for the existing GameSync service. SDK port is editable and saved locally; host is read-only 127.0.0.1 to avoid exposing the unauthenticated SDK. DDP / LAN is a read-only indicator of ESP32 Wi-Fi readback, not evidence of incoming frames or a separate receiver-enable command: firmware starts DDP (4048) and sACN (5568) together when Wi-Fi is connected. Network refresh and Wi-Fi configuration are real actions. The game editor retains the ARGB group selector, CS2 GSI export, and local HTTP token actions in addition to the mock's fields.

Windows autostart mode and all three task actions use the v57 form arrangement. Production-disabled ESP32 sensors are shown as two disabled cards using the existing real DS18B20/NTC editors; optional enabled builds retain their discovery and calibration workflows. Added action icons and adaptive card layout. Tests cover SDK port application, firmware Wi-Fi readback, game config persistence, and disabled sensor card placement; CI preview uses production feature flags. No firmware or safety algorithm change.

## Layout parity and channel identification

Process rules use an editable EXE/profile/priority table with the existing validation and PC settings. The simulation evaluates a hypothetical set of running EXEs without launching processes, issuing commands, or persisting changes. Group readings show individual fan rotors, measured RPM and PWM, with unavailable/stale telemetry handled explicitly. The curve operating point remains in the footer. The numerical-editor button was removed in v59; dragging points and the normal save workflow are unchanged. Wi-Fi and MQTT diagrams reflect verified ESP32 readback, not unsaved fields or assumed Home Assistant connectivity. The game synchronization card takes one of two columns on wide windows. The sensor chart is contained in a matching card. Additional theme-aware action icons are included.

The v58 identify action shows the selected channel, prevents overlapping requests, accepts only a matching ESP32 ACK, and illustrates the three 250 ms pulses without changing the draft or effect. Timeout, error, loss of connection and unavailable channels clear the local identify state. Firmware IDENTIFY behavior and safety limits remain unchanged. The HTML mockup uses the same timing and explicit channel selection but does not communicate with hardware.

## v60 PC Power and auxiliary GPIO

Restored the PC Power workspace, with the existing confirmed power actions and a link to GPIO. The original DS18B20 and NTC editors are mounted in GPIO, not duplicated on the sensor-readings page. PC pin assignments are read-only firmware information; the existing compile-time hardware guard remains unchanged. No unsafe defaults or automatic pin assignment were added. The v60 mockup simulates PC power actions only.

## v61 — unified GPIO workspace

The separate ESP32 sensors tab is merged into GPIO. The existing sensor configuration and (when supported by the build) live readings and graph share that workspace. Disabled sensor controls retain the existing safety restrictions. Legacy `local` tab selection resolves to `gpio`. The GPIO shortcut on the PC Power page is removed; power actions and GPIO readback are unchanged.

## v62 — runtime auxiliary GPIO roles

The GPIO workspace allows unused FAN PWM/TACH pairs and ARGB outputs to be released independently. PWR_SW/PLED are editable on firmware advertising GPIO_ROLE_NVS=1. The saved and active maps remain separate until reboot. The existing local sensor editors can use released pins after reboot, and firmware validation prevents competing roles. PC actions remain disabled until both pins are applied and state is known. Older firmware keeps read-only PC pin fields. See PC_POWER.md for electrical constraints, NVS and downgrade precautions.

### v62 GPIO UX parity

The PC Power GPIO editor separates applied pins (VERSION readback), confirmed saved NVS pins (GPIO readback) and editable draft values. Confirmed DS18B20/NTC assignments are excluded from PC pin choices; if sensor readback conflicts with an existing draft, the draft remains visible and the GUI rejects the write before sending GPIO BEGIN. Unsaved sensor choices do not release a pin. Disconnect clears the sensor evidence. Firmware still validates all GPIO roles and remains authoritative. No automatic reboot or change to firmware commands is introduced.

### Desktop branding and MQTT-only power workspace

The public sidebar has three pages: cooling, lighting and settings. PC Power is no longer a desktop workspace or command-palette destination; the legacy route redirects to GPIO. PWR_SW/PLED configuration, readback, MQTT Discovery and firmware safety remain available. The existing guarded serial path is retained for compatibility/diagnostics, not exposed as a daily-control page. Use Home Assistant or publish ON (non-retained) to the controller's actual base topic followed by /pc/set. The desktop and tray use the same original RGB fan SVG as the multi-size Windows executable icon. All three EXE build paths generate the ICO from that source.
