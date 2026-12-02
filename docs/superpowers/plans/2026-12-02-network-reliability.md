# Network reliability implementation

- [x] Add shared LED geometry parsing and regression tests; clear stale disabled-channel RGB.
- [x] Add nonblocking E1.31 foreground lease and integrate agent/GUI; prove actual socket ownership transfer.
- [x] Add bounded layered connection diagnostics and dashboard presentation.
- [x] Add background mDNS discovery, verified device identity and identity-aware reconnect.
- [x] Include discovery dependency in Windows packaging.
- [ ] Run targeted and complete tests, inspect the change and record evidence.

## Verification progress

Targeted parser, real UDP lease, agent-loop, framed TCP identity/DHCP/cancellation,
diagnostic model and six new offscreen Qt integration checks pass. Independent
review identified a reboot-detection gap across TCP reconnect; fixed by retaining
comparison evidence only for a matching nonempty device ID. The UI still clears
its current Wi-Fi observation until fresh readback. Uptime wrap is covered.

The first complete local Qt process exited with signal 9 (code 137), without a
test assertion failure. Complete local coverage is being rerun in sequential
small Qt subprocess batches. The Windows workflow remains the full-process test
and PyInstaller packaging gate; no real ESP/router or Windows firewall result
has been claimed.
