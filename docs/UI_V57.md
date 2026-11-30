# UI v57

Implementation reference: FanARGB_UX_prototype_v57.html.

The production shell has three sections: Охолодження, Підсвітка, Налаштування. Cooling exposes Керування, За програмами, Канали FAN; history and CPU/GPU Power are not visible. The primary temperature curve remains the only user-facing curve. FAN group actions share the header, without a repeated membership caption.

The unified settings bar has Windows, Прошивка, Wi-Fi, MQTT / HA, GPIO, Датчики ESP32, Консоль, Графіки. Windows includes NWinfo readings and the helper actions in one row. The duplicate backup and installed-channel panels are removed from visible navigation. The console has no diagnostic cards; the safety banner can still open the existing diagnostic view.

The ARGB table owns the real per-channel settings and shared 5 V current budget. Budget-only edits use the existing acknowledged configuration/readback transaction. Draft edits are not discarded by periodic status messages. Static FAN/ARGB explanatory notes are removed; the safety confirmations and dynamic error/status feedback remain.

The firmware page embeds one OTA form and reuses its asynchronous validation, credential protection and rollback handlers. The displayed OTA port is the actual firmware port 8765 (not the mock's 3232); the port is not editable because the protocol uses a fixed port. No firmware protocol or safety limits are changed. The production feature flags for optional peripherals remain unchanged.

Tests cover navigation, budget-only updates, and safe OTA pairing. No physical controller is required for the UI smoke tests.
