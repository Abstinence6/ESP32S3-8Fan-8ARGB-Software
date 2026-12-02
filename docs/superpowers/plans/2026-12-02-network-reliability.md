# Network reliability implementation

- [x] Add shared LED geometry parsing and regression tests; clear stale disabled-channel RGB.
- [x] Add nonblocking E1.31 foreground lease and integrate agent/GUI; prove actual socket ownership transfer.
- [x] Add bounded layered connection diagnostics and dashboard presentation.
- [x] Add background mDNS discovery, verified device identity and identity-aware reconnect.
- [x] Include discovery dependency in Windows packaging.
- [x] Run targeted and complete local test coverage, inspect the change and record evidence.

## Verification progress

Targeted parser, real UDP lease, agent-loop, framed TCP identity/DHCP/cancellation,
diagnostic model and six new offscreen Qt integration checks pass. Independent
review identified a reboot-detection gap across TCP reconnect; fixed by retaining
comparison evidence only for a matching nonempty device ID. The UI still clears
its current Wi-Fi observation until fresh readback. Uptime wrap is covered.

The first complete local Qt process exited with signal 9 (code 137), without a
test assertion failure. Sequential batches then completed all 463 tests present
at the start of that run, without failures. Windows-only DPAPI and the optional
screenshot test were skipped on that pass. The screenshot test was subsequently
run with SAVE_DASHBOARD_PREVIEW=1 and passed, including inspected connection
diagnostics and discovery previews. Additional review regressions all pass;
the current suite contains 470 cases. The Windows workflow remains the
full-process test and PyInstaller packaging gate; no real ESP/router or Windows
firewall result has been claimed.

Follow-up review also made diagnostics reachable after disconnect, added scroll
containment for smaller displays, checked the new modules in the actual frozen
bundle, and normalized mDNS library failures for the existing connection UI.

Independent review caught a foreground lease retained after controller
disconnect. A failing real Qt/loopback regression reproduced it. Foreground
ownership now requires an attached transport and fresh valid LED geometry;
disconnect releases UDP and its lease immediately without changing the saved
preference. The regression covers an enabled GUI with no controller, LAN
acquisition, automatic/manual disconnect and USB reacquisition. The Windows
busy-port test now waits for its bounded asynchronous error predicate.
