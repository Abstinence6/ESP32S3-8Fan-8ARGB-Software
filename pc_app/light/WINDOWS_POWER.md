# Observed Windows lifecycle

The Light Windows tray process owns an invisible native top-level window and
registers `RegisterSuspendResumeNotification`. Qt's native event filter forwards
only its own HWND messages to a bounded server queue; no USB or LAN I/O is done
inside the native callback. The transport owner applies the next host state.

| Observation | Host state | Detail |
| --- | --- | --- |
| Notification window successfully started | `AWAKE` | `process_start` |
| `PBT_APMSUSPEND` | `SUSPEND` | `suspend` |
| Resume critical, resume suspend or resume automatic | `AWAKE` | `resume` |
| Confirmed `WM_ENDSESSION`, logoff flag | `SESSION_END` | `logoff` |
| Confirmed `WM_ENDSESSION`, no logoff flag | `SESSION_END` | `shutdown_or_restart` |
| Application-only end / unavailable listener | `UNKNOWN` | `application_end` / `listener_unavailable` |

Sleep and hibernation share the suspend notification. Shutdown and restart share
the session-end notification. Light reports those combined facts without
inventing a more specific state. `WM_QUERYENDSESSION` is allowed and does not
change host state; a cancelled session end is ignored. Listener teardown sends
no replacement `UNKNOWN`, preserving the last meaningful observation.

Delivery is best effort during OS shutdown. Firmware heartbeat freshness remains
the fallback when the PC or process stops before its queue can drain. Policy
controls are independent of master enable and explicit PC standby.

Unit tests cover mapping, flags, cancelled queries, deduplication and queue-only
callbacks. Windows CI additionally posts synthetic messages to the test's own
HWND. This never puts Windows to sleep or ends a real user session. Physical
sleep, hibernation, shutdown and restart are separate manual checks.

Microsoft references:
- <https://learn.microsoft.com/en-us/windows/win32/power/wm-powerbroadcast>
- <https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-registersuspendresumenotification>
- <https://learn.microsoft.com/en-us/windows/win32/shutdown/wm-endsession>
- <https://learn.microsoft.com/en-us/windows/win32/power/pbt-apmsuspend>
