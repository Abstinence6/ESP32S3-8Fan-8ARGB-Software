"""Serialize the USB console's bounded lighting-only commands and readbacks."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
from math import ceil
import os
import re
from secrets import token_hex
import time
import zlib
from threading import Event, Lock, Thread
from typing import Any, Literal, overload

from ..sacn_bridge import encode_rgb_frame
from . import firmware_update as firmware
from . import layout as portable
from .connection import UsbBusy, UsbIdentity, automatic_usb_candidates, busy_open_error, check_direct_usb, load_settings, save_settings
from .diagnostics import Diagnostics

BAUD = 921600
CHANNELS = range(1, 9)
MODES = ("off", "solid", "rainbow", "external", "native", "reactive", "audio")
RGB = re.compile(r"#[0-9a-fA-F]{6}")
AUTO_SCAN_SECONDS = 1.0
AUTO_STABLE_SECONDS = 15.0
AUTO_BUSY_RETRY_SECONDS = 2.0
AUTO_BUSY_ATTEMPTS = 3  # Unidentified, first-use devices only.
USB_CONNECT_SECONDS = 5.0
USB_RETRY_MAX_SECONDS = 60.0
HEARTBEAT_SECONDS = 5.0
LIGHT_TARGETS = ('ESP32C6_LIGHT', 'ESP32C3_LIGHT')


class RequestError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def read_output_frame(caps, record):
    """Read one frozen GRB snapshot, never combine pages from different renders."""
    if caps.get('LED_FRAME') != '1':
        raise RequestError('Firmware does not expose LED frames.', 409)
    raw = bytearray()
    token = total = 0
    try:
        while not total or len(raw) < total:
            line = record(f'LEDFRAME? {token} {len(raw)}', 'LEDFRAME ')
            tag, seq, offset, size, payload = line.split(' ')
            if (tag != 'LEDFRAME' or not seq.isdecimal() or not 1 <= int(seq) <= 65535
                    or not size.isdecimal() or not 17 <= int(size) <= 4097 or offset != str(len(raw))
                    or token and (int(seq) != token or int(size) != total)):
                raise ValueError
            token, total = int(seq), int(size)
            page = bytes.fromhex(payload)
            if len(page) != min(480, total - len(raw)) or len(payload) != len(page) * 2:
                raise ValueError
            raw.extend(page)
        channels = []
        pos = 1
        for _ in range(8):
            count, ring = raw[pos:pos + 2]
            pos += 2
            end = pos + 3 * count
            if ring > count or count > 170 or end > total:
                raise ValueError
            rgb = raw[pos:end]
            rgb[::3], rgb[1::3] = rgb[1::3], rgb[::3]
            channels.append(dict(ring=ring, rgb=rgb.hex()))
            pos = end
        if pos != total or raw[0] > 8 or raw[0] and not channels[raw[0] - 1]['rgb']:
            raise ValueError
        return dict(channels=channels, calibration=raw[0])
    except ValueError as exc:
        raise RequestError('Invalid LED frame.', 409) from exc


class DeviceRejected(OSError):
    """The controller sent a complete, explicit error reply."""


class ReplyTimeout(TimeoutError):
    """No complete protocol reply arrived by the read deadline."""


class BusyConnect(RequestError):
    """An open attempt was busy, not a failed console handshake."""


class UsbOpenFailed(OSError):
    """The OS could not open a port whose identity was checked."""


def _transient_usb_failure(error):
    if isinstance(error, (TimeoutError, UsbOpenFailed, ConnectionError)):
        return True
    # pyserial often drops errno on Win32, including when the device is
    # still enumerated but its driver has not finished waking up.
    try:
        from serial import SerialException
    except ImportError:
        return False
    return isinstance(error, SerialException)


class IncompatibleUsbTarget(RequestError):
    """A complete identity reply explicitly names a different firmware target."""


def _wire_fields(line, start=1):
    tokens = [token.split("=", 1) for token in line.split()[start:]]
    result = dict(tokens)
    if len(result) != len(tokens):
        raise ValueError("Duplicate USB reply field.")
    return result


def _diagnostic_version(fields):
    version = fields.get('VERSION', '')
    if not re.fullmatch(r'[0-9]{1,10}', version):
        raise OSError('Invalid firmware VERSION? readback.')
    return version


def list_ports():
    try:
        from serial.tools import list_ports as pyserial_ports
    except ImportError as exc:
        raise OSError("Install pyserial to use USB lighting control.") from exc
    return [{"device": item.device, "label": item.description or item.device,
             "vid": item.vid, "pid": item.pid, "serial_number": item.serial_number}
            for item in sorted(pyserial_ports.comports())]


def open_port(port: str, *, cancelled=None):
    from serial import Serial

    # Windows CreateFile opens with no sharing. Request exclusive ownership
    # explicitly on POSIX. Do not route through the legacy fan-control agent.
    stream = Serial(port, BAUD, timeout=0.1, write_timeout=0.3,
                    exclusive=True if os.name == "posix" else None)
    try:
        # DTR can reset the ESP at open; match the existing desktop boot delay.
        if cancelled is None:
            time.sleep(2.2)
        elif cancelled.wait(2.2):
            raise OSError('USB connection cancelled.')
    except (KeyboardInterrupt, OSError):
        stream.close()
        raise
    return stream


def _parse_zone(line: str, *, profile=False) -> dict[str, Any]:
    fields = {}
    for token in line.split()[1:]:
        key, value = token.split("=", 1)
        if key in fields:
            raise ValueError("duplicate field")
        fields[key] = value

    def number(value, low, high):
        if not re.fullmatch(r"[0-9]{1,3}", value) or not low <= int(value) <= high:
            raise ValueError("out of range")
        return int(value)

    channel = number(fields["CH"], 1, 8)
    mode = MODES[number(fields["MODE"], 0, len(MODES) - 1)]
    brightness = number(fields["BRIGHT"], 0, 255)
    count = number(fields["LEDS"], 0, 170)
    group = number(fields["GROUP"] if profile else fields.get("GROUP", "0"), 0, 8)
    color = None
    if "RGB" in fields:
        r, g, b = [number(word, 0, 255) for word in fields["RGB"].split(",")]
        color = f"#{r:02x}{g:02x}{b:02x}"
    row = _empty_zone(channel, count)
    if profile:
        if group and (not count or mode != "native"):
            raise ValueError("inconsistent group ownership")
        row["group_slot"] = group
    if count:
        row.update(available=True, brightness=brightness, color=color,
                   effect="group" if group else mode, on=mode != "off")
    return row


def _empty_zone(channel: int, count: int | None = None) -> dict[str, Any]:
    return dict(channel=channel, available=False, count=count, color=None, brightness=None, effect=None, on=None)


def _parse_led_counts(line):
    words = line.split()[1:]
    if len(words) != len(CHANNELS) or any(
            not re.fullmatch(r"[0-9]{1,3}", n) or int(n) > 170 for n in words):
        raise OSError("Invalid LEDCOUNTS readback.")
    return [int(n) for n in words]


def _read_status_led(wire):
    line = wire._record("STATUSLED?", "STATUS_LED ")
    record = re.fullmatch(
        r"STATUS_LED GPIO=(-1|0|1|2|3|8|18|19|20|21|22|23) TX=(WAIT|OK|ERROR|HALTED|DISABLED) ATTEMPTS=([0-9]{1,10}) "
        r"OK=([0-9]{1,10}) FAIL=([0-9]{1,10}) "
        r"LAST_FAIL_STAGE=(NONE|INIT|ENCODER|ENABLE|WRITE|WAIT|DISABLE|RELEASE|FREE_ENCODER) "
        r"LAST_FAIL_ERR=(-?[0-9]{1,10})", line)
    if record:
        gpio, tx, attempts, ok, fail, stage, error = record.groups()
        gpio, attempts, ok, fail, error = map(int, (gpio, attempts, ok, fail, error))
        if ((gpio == -1) == (tx == "DISABLED")
                and max(attempts, ok, fail) <= 0xffffffff and -(1 << 31) <= error < (1 << 31)):
            return dict(gpio=gpio, tx=tx, attempts=attempts, ok=ok, fail=fail,
                        last_fail_stage=stage, last_fail_err=error)
    raise OSError("Invalid STATUS_LED readback.")


def _validate_action(channel, kind, value):
    if type(channel) is not int or channel not in CHANNELS:
        raise RequestError("Channel must be an integer from 1 to 8.")
    if kind == "rgb":
        if isinstance(value, str) and RGB.fullmatch(value):
            return value.lower()
        if (isinstance(value, list) and len(value) == 3 and
                all(type(byte) is int and 0 <= byte <= 255 for byte in value)):
            return "#" + bytes(value).hex()
    if kind == "brightness" and type(value) is int and 0 <= value <= 255:
        return value
    if kind == "effect" and value in ("solid", "rainbow"):
        return value
    if kind == "power" and type(value) is bool:
        return value
    raise RequestError("Invalid ARGB action or value.")


def _solid_command(channel: int, color: str | None) -> str:
    if color is None:
        raise RequestError("No solid color reported; choose a color first.", 409)
    r, g, b = bytes.fromhex(color[1:])
    return f"LED {channel} {r} {g} {b}"


def _plan(channel, kind, value, row) -> tuple[str | None, dict]:
    if kind == "rgb":
        return _solid_command(channel, value), {"effect": "solid", "color": value}
    if kind == "brightness":
        return f"BRIGHT {channel} {value}", {"brightness": value}
    if kind == "effect" and value == "rainbow":
        return f"RAINBOW {channel}", {"effect": "rainbow"}
    if kind == "power" and not value:
        return f"OFF {channel}", {"on": False}
    if kind == "power" and row["on"]:
        return None, {}
    return _solid_command(channel, row["color"]), {"effect": "solid", "color": row["color"]}


class LightSerial:
    def __init__(self, enumerate_ports=list_ports, opener=open_port, *, timeout=None,
                 firmware_reconnect_timeout=firmware.RECONNECT_SECONDS, connection_settings=None, agent_probe=None,
                 background_open=False):
        self._enumerate_ports = enumerate_ports
        self._open = opener
        self._agent_probe = (check_direct_usb if agent_probe is None and opener is open_port and os.name == 'nt'
                             else agent_probe)
        self._timeout = 2.0 if timeout is None else timeout
        self._connect_timeout = USB_CONNECT_SECONDS if timeout is None else timeout
        self._background_open = background_open
        self._open_worker = self._pending_open = self._probe_cancel = None
        self._retry_at = 0.0
        self._retry_count = 0
        self._lock = Lock()
        self._serial: Any = None
        self._port = None
        self._session = None
        self._error = None
        self._diagnostics = Diagnostics()
        self._connection_settings = connection_settings
        self._auto_enabled, self._remembered_usb = load_settings(connection_settings)
        self._auto_paused = False
        self._auto_requires_manual = False
        self._auto_scan_at = 0.0
        self._auto_attempt_port = None
        self._auto_attempt_identity = None
        self._auto_rejected_usb = None
        self._auto_usb_present = False
        self._auto_inventory_valid = False
        self._auto_ambiguous = False
        self._auto_busy_attempts = 0
        self._auto_connected_at = None
        self._capabilities = None
        self._heartbeat_at = 0.0
        self._presence_policy = self._host_sent = None
        self._host_state = 'AWAKE'
        self._usb_rgb = None
        self._gpio_offer = None
        self._gpio_restart = None
        self._firmware_offer = None
        self._firmware_generation = 0
        self._firmware_worker = None
        self._reconnect_timeout = firmware_reconnect_timeout
        self._firmware: dict[str, Any] = dict(active=False, phase='idle', error=None, version=None, port=None)

    def _close(self, *, strict=False):
        stream = self._serial
        self._serial = self._port = self._session = None
        self._auto_connected_at = None
        self._capabilities = None
        self._heartbeat_at = 0.0
        self._presence_policy = self._host_sent = None
        self._firmware_offer = None
        self._gpio_offer = None
        self._usb_rgb = None
        if stream is not None:
            try:
                stream.close()
            except OSError:
                self._auto_requires_manual = True
                if strict:
                    raise

    def disconnect(self):
        with self._lock:
            self._require_not_flashing()
            self._auto_paused = True
            self._cancel_probe()
            self._close()
            self._error = None
            self._diagnostics.record('usb_disconnected')

    def pause_usb_for_lan(self):
        with self._lock:
            self._require_not_flashing()
            if self._pending_open is not None:
                raise RequestError('Зупиніть автоматичне підключення USB й дочекайтеся закриття порту.', 409)
            if self._serial is not None:
                raise RequestError('Disconnect USB before connecting through LAN.', 409)
            self._auto_paused = True

    def set_auto_connect(self, enabled):
        if type(enabled) is not bool:
            raise RequestError("Auto-connect preference must be a boolean.")
        with self._lock:
            try:
                save_settings(self._connection_settings, enabled, self._remembered_usb)
            except OSError as exc:
                raise RequestError("Could not save the USB auto-connect preference.", 503) from exc
            self._auto_enabled = enabled
            self._auto_paused = not enabled
            if not enabled:
                self._cancel_probe()
            self._auto_reset_attempt()
            self._diagnostics.record('usb_auto_enabled' if enabled else 'usb_auto_disabled')

    def require_usb_session(self, session):
        with self._lock:
            self._require_session_locked(session)

    def _require_session_locked(self, session):
        self._require_connection()
        if self._session != session:
            raise RequestError("USB connection changed; read the controller again.", 409)

    def diagnostics_report(self) -> dict[str, Any]:
        with self._lock:
            return self._diagnostics.report(None if self._firmware['active'] else self._session)

    def _auto_armed(self):
        return (self._auto_enabled and not self._auto_paused
                and not self._auto_requires_manual and not self._firmware['active'])

    @property
    def connection_settings_path(self):
        return self._connection_settings

    def automatic_connection_policy(self):
        with self._lock:
            return dict(enabled=self._auto_enabled, armed=self._auto_armed(),
                        lan_allowed=self._auto_armed() and self._serial is None
                        and self._pending_open is None and self._auto_inventory_valid
                        and (not self._auto_usb_present or self._auto_rejected_usb is not None))

    def _auto_reset_attempt(self, scan_at=0.0):
        self._auto_scan_at = scan_at
        self._retry_at = 0.0
        self._retry_count = 0
        self._auto_attempt_port = None
        self._auto_attempt_identity = None
        self._auto_rejected_usb = None
        self._auto_busy_attempts = 0

    def _retry_later(self):
        # Inventory checks continue during backoff. Repeated DTR opens can reset
        # a board, so only a previously verified identity gets long-lived retries.
        self._retry_count += 1
        delay = min(USB_RETRY_MAX_SECONDS, 5.0 * 2 ** min(self._retry_count - 1, 4))
        self._retry_at = time.monotonic() + delay
        self._diagnostics.record('usb_retry_scheduled')

    def _retry_due(self):
        if not self._auto_armed() or self._pending_open is not None or self._serial is not None or self._auto_ambiguous:
            return None
        if self._retry_at:
            return self._retry_at
        if self._auto_attempt_port is None and 0 < self._auto_busy_attempts < AUTO_BUSY_ATTEMPTS:
            return self._auto_scan_at
        return None

    def retry_now(self):
        with self._lock:
            if self._retry_due() is None or self._remembered_usb is None:
                raise RequestError('Немає запланованого повторного підключення USB.', 409)
            self._auto_scan_at = 0.0
            self._retry_at = time.monotonic()

    def _cancel_probe(self):
        if self._pending_open is not None:
            self._pending_open[0]._probe_cancel.set()

    def shutdown_auto_connect(self):
        with self._lock:
            self._cancel_probe()
            if self._open_worker is not None:
                self._open_worker.shutdown(wait=True)
                self._open_worker = None
            if self._pending_open is not None:
                self._finish_probe()

    def _finish_probe(self):
        probe, future, port, identity = self._pending_open
        if not future.done():
            return False
        self._pending_open = None
        try:
            if probe._probe_cancel.is_set() or not self._auto_armed():
                return False
            try:
                future.result()
                self._require_usb_identity(identity, port)
            except RequestError as exc:
                if not isinstance(exc, BusyConnect):
                    self._diagnostics.record('usb_failed')
                return self._probe_failed(exc, port, identity)
            except OSError:
                self._error = 'Не вдалося підтвердити USB-підключення.'
                self._auto_inventory_valid = False
                if self._remembered_usb is not None:
                    self._retry_later()
                return False
            except Exception:
                self._error = 'Помилка перевірки USB. Виберіть контролер вручну.'
                self._auto_requires_manual = True
                return False
            self._serial, probe._serial = probe._serial, None
            self._port, self._session, self._error = port, probe._session, None
            self._capabilities = probe._capabilities
            self._heartbeat_at = time.monotonic() + HEARTBEAT_SECONDS
            for entry in probe._diagnostics.journal:
                self._diagnostics.record(entry['event'])
            return self._auto_connected(identity)
        finally:
            probe._close()
            self._auto_requires_manual |= probe._auto_requires_manual

    def _probe_failed(self, exc, port, identity):
        self._error = str(exc)
        if isinstance(exc, IncompatibleUsbTarget):
            self._auto_rejected_usb = (port, identity)
        elif isinstance(exc, BusyConnect):
            self._auto_busy_attempts += 1
            if self._auto_busy_attempts < AUTO_BUSY_ATTEMPTS:
                self._auto_attempt_port = None
                self._auto_scan_at = max(self._auto_scan_at, time.monotonic() + AUTO_BUSY_RETRY_SECONDS)
                self._diagnostics.record('usb_busy_retry')
            elif self._remembered_usb is not None:
                self._retry_later()
            else:
                self._diagnostics.record('usb_busy_exhausted')
        elif self._remembered_usb is not None and _transient_usb_failure(exc.__cause__):
            self._retry_later()
        return False

    def _auto_connected(self, identity):
        self._retry_at = 0.0
        self._auto_busy_attempts = 0
        if self._remembered_usb is None:
            self._remembered_usb = identity
            try:
                save_settings(self._connection_settings, self._auto_enabled, identity)
            except OSError:
                self._error = 'Connected, but could not save the remembered USB setting.'
                self._auto_paused = True
        self._auto_connected_at = time.monotonic()
        return True

    def service_auto_connect(self):
        """Only the HTTP owner can publish an independently verified USB probe."""
        with self._lock:
            if self._pending_open is not None:
                return self._finish_probe()
            now = time.monotonic()
            identity = self._remembered_usb
            if not self._auto_armed() or now < self._auto_scan_at:
                return False
            if self._serial is not None and identity is None:
                return False  # An explicit unverifiable USB choice still owns its live session.
            self._auto_scan_at = now + AUTO_SCAN_SECONDS
            try:
                ports = self._enumerate_ports()
            except OSError:
                self._auto_inventory_valid = False
                return False  # A failed scan is not evidence the device left.
            self._auto_inventory_valid = True
            if identity is None:
                candidates = automatic_usb_candidates(ports)
                # Duplicate native identities are ambiguous too, even though
                # no individual candidate passes resolves().
                native = [row for row in ports if (row.get('vid'), row.get('pid')) == (0x303A, 0x1001)
                          and UsbIdentity.from_record(row) is not None]
                if (self._auto_rejected_usb is not None
                        and (len(native) != 1 or candidates != [self._auto_rejected_usb])):
                    # A rejection only describes one continuously present,
                    # unambiguous device at this port, never a replacement.
                    self._auto_reset_attempt(self._auto_scan_at)
                self._auto_usb_present = bool(native)
                self._auto_ambiguous = len(native) > 1
                if len(candidates) != 1 or self._auto_ambiguous:
                    if not native:
                        self._auto_reset_attempt(self._auto_scan_at)
                    return False
                port, identity = candidates[0]
                if self._auto_attempt_identity not in (None, identity):
                    self._auto_reset_attempt(self._auto_scan_at)
                self._auto_attempt_identity = identity
                if self._auto_rejected_usb == (port, identity):
                    return False
            matches = identity.matching_ports(ports)
            self._auto_usb_present = bool(matches)
            self._auto_ambiguous = len(matches) > 1
            if self._serial is not None:
                if not identity.resolves(ports, self._port):
                    self._lost(OSError("The remembered USB controller is no longer at this port."))
                    if not matches or (len(matches) == 1 and identity.resolves(ports, matches[0])):
                        self._auto_reset_attempt(self._auto_scan_at)
                return False
            if not matches:
                self._auto_reset_attempt(self._auto_scan_at)
            if len(matches) != 1 or not identity.resolves(ports, matches[0]):
                return False
            port = matches[0]
            if self._auto_attempt_port == port and (not self._retry_at or now < self._retry_at):
                return False
            if self._auto_attempt_port not in (None, port):
                self._auto_reset_attempt(self._auto_scan_at)
            self._retry_at = 0.0
            self._auto_attempt_port = port
            verify_light = self._remembered_usb is None
            if self._background_open:
                # The probe owns only an unpublished handle. No settings, active
                # session, commands or pending writes are shared with the worker.
                if self._open_worker is None:
                    self._open_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='LightUSB')
                probe = LightSerial(self._enumerate_ports, self._open, timeout=self._connect_timeout,
                                    agent_probe=self._agent_probe)
                probe._probe_cancel = Event()
                try:
                    future = self._open_worker.submit(probe._connect_locked, port, expected=identity,
                                                      verify_light=verify_light)
                except RuntimeError:
                    self._error = 'Не вдалося запустити перевірку USB. Виберіть контролер вручну.'
                    self._auto_requires_manual = True
                    return False
                self._pending_open = (probe, future, port, identity)
                return False
            try:
                self._connect_locked(port, expected=identity, verify_light=verify_light)
            except RequestError as exc:
                return self._probe_failed(exc, port, identity)
            return self._auto_connected(identity)

    def service_heartbeat(self):
        """The HTTP owner keeps PC presence alive even when no browser is open."""
        with self._lock:
            now = time.monotonic()
            if self._serial is None or self._firmware['active'] or now < self._heartbeat_at:
                return
            self._heartbeat_at = now + HEARTBEAT_SECONDS
            try:
                if self._capabilities is None:
                    try:
                        self._version()
                    except DeviceRejected:
                        self._capabilities = {}
                caps = self._capabilities or {}
                if (caps.get('TARGET') in LIGHT_TARGETS and caps.get('PC_HEARTBEAT') == '1'
                        and (caps.get('PC_TIMEOUT_MS') == '30000' or caps.get('PC_POLICY') == '1')):
                    from .presence import heartbeat_seconds, host_state, read_policy
                    if caps.get('PC_POLICY') == '1':
                        if self._presence_policy is None:
                            self._presence_policy = read_policy(self)
                        self._heartbeat_at = now + heartbeat_seconds(self._presence_policy['timeout_ms'])
                    if caps.get('HOST_STATE') == '1' and self._host_sent != self._host_state:
                        host_state(self, self._host_state)
                        self._host_sent = self._host_state
                    self._write('PCHEARTBEAT')
                    self._expect('OK PCHEARTBEAT', 'PC presence heartbeat')
            except OSError as exc:
                self._lost(exc)

    def observe_host(self, state):
        from .presence import HOST_STATES
        if isinstance(state, str) and state in HOST_STATES and state != self._host_state:
            self._host_state = state
            self._heartbeat_at = 0.0
            if state == 'AWAKE' and self._serial is None and self._auto_armed():
                self._auto_scan_at = 0.0
                if self._retry_at:
                    self._retry_at = time.monotonic()

    def output_frame(self, *, session):
        with self._lock:
            self._require_session_locked(session)
            def read():
                return read_output_frame(self._capabilities or {},
                                         lambda cmd, prefix: self._record(cmd, prefix, limit=1024))
            try:
                return self._retry_readback(read)
            except DeviceRejected as exc:
                raise RequestError('LED frame temporarily unavailable.', 409) from exc
            except OSError as exc:
                raise self._lost(exc) from exc

    def presence(self, action='read', value=None, *, session):
        from .presence import read_policy, set_policy, validate_policy
        if action not in ('read', 'set'):
            raise RequestError('Unknown PC presence operation.')
        if action == 'set':
            validate_policy(value)
        with self._lock:
            self._require_session_locked(session)
            try:
                caps = self._version()
                if caps.get('TARGET') != 'ESP32C6_LIGHT' or caps.get('PC_POLICY') != '1':
                    if action == 'set':
                        raise RequestError('Firmware does not support configurable PC presence.', 409)
                    return {'supported': False}
                extended = caps.get('PC_PROBE') == '1'
                policy = (read_policy(self, extended=extended) if action == 'read'
                          else set_policy(self, value, extended=extended))
                self._presence_policy = policy
                self._heartbeat_at = 0.0
                return {'supported': True, 'policy': policy}
            except DeviceRejected as exc:
                raise RequestError('Controller rejected the presence operation.', 409) from exc
            except OSError as exc:
                raise self._lost(OSError('PC presence readback was lost; reconnect before continuing.')) from exc

    def lan_pairing(self, action, store, *, session):
        from secrets import token_bytes
        from .lan_security import Pairing, key_id
        from .gpio import identity
        if action not in ('read', 'install'):
            raise RequestError('Unknown LAN pairing operation.')
        with self._lock:
            self._require_session_locked(session)
            try:
                caps = self._version()
                if caps.get('TARGET') != 'ESP32C6_LIGHT' or caps.get('LAN_AUTH') != '1':
                    if action == 'install':
                        raise RequestError('Firmware does not support paired LAN management.', 409)
                    return {'supported': False}
                verified = identity(caps)
                if verified is None:
                    raise RequestError('LAN pairing requires a verified USB factory identity.', 409)
                connector, identifier = verified
                target = firmware.TARGETS[firmware.VARIANTS[connector]]
                fields = _wire_fields(self._record('LANAUTH?', 'LANAUTH '))
                if (fields.keys() != {'V', 'PAIRED', 'KEY_ID'} or fields['V'] != '1'
                        or fields['PAIRED'] not in ('0', '1')
                        or (fields['KEY_ID'] != '-' if fields['PAIRED'] == '0'
                            else re.fullmatch(r'[0-9a-f]{16}', fields['KEY_ID']) is None)):
                    raise OSError('Invalid LAN pairing readback.')
                pair = store.get(identifier, target)
                remembered = pair is not None and fields['KEY_ID'] == key_id(pair.key)
                if action == 'install' and not remembered:
                    pair = pair or Pairing(identifier, target, token_bytes(32))
                    # Preserve the key before the command: a lost ACK is never
                    # a reason to discard the only copy or resend automatically.
                    store.save(pair)
                    self._write('LANAUTH SET ' + pair.key.hex())
                    self._expect('OK LANAUTH KEY_ID=' + key_id(pair.key), 'LAN pairing')
                    fields = _wire_fields(self._record('LANAUTH?', 'LANAUTH '))
                    if fields != {'V': '1', 'PAIRED': '1', 'KEY_ID': key_id(pair.key)} or identity(self._version()) != verified:
                        raise OSError('LAN pairing identity or fingerprint was not confirmed.')
                    remembered = True
                return dict(supported=True, paired=fields['PAIRED'] == '1', remembered=remembered,
                            key_id=None if fields['KEY_ID'] == '-' else fields['KEY_ID'])
            except DeviceRejected as exc:
                raise RequestError('Controller did not acknowledge LAN pairing; read it again.', 409) from exc
            except (OSError, ValueError) as exc:
                raise self._lost(OSError('LAN pairing was not confirmed; reconnect and inspect its fingerprint.')) from exc

    def _write(self, command):
        self._write_bytes((command + "\n").encode("ascii"))

    def _write_bytes(self, payload):
        self._check_probe()
        if self._serial.write(payload) != len(payload):
            raise OSError("Incomplete USB write.")

    def _lines(self, operation, *, limit=512):
        deadline = time.monotonic() + (self._connect_timeout if self._session is None else self._timeout)
        pending = bytearray()
        while time.monotonic() < deadline:
            self._check_probe()
            # pyserial can return a partial line on its shorter read timeout.
            payload = self._serial.read_until(size=limit - len(pending))
            if not payload:
                continue
            if time.monotonic() >= deadline:
                break
            pending.extend(payload)
            if len(pending) >= limit:
                raise OSError(f"Oversized USB reply line during {operation}.")
            if not payload.endswith(b"\n"):
                continue
            try:
                line = pending.rstrip(b"\r\n").decode("ascii")
            except UnicodeDecodeError as exc:
                raise OSError("Invalid USB reply encoding.") from exc
            pending.clear()
            if line.startswith("ERR "):
                raise DeviceRejected(f"Controller rejected {operation}.")
            yield line
        if pending:
            raise ReplyTimeout(f"Incomplete USB reply line during {operation}.")
        raise ReplyTimeout(f"Controller timed out during {operation}.")

    def _expect(self, response, operation):
        for line in self._lines(operation):
            if line == response:
                return

    def _record(self, command, prefix, *, limit=512):
        self._write(command)
        for line in self._lines(command.split()[0], limit=limit):
            if line.startswith(prefix):
                return line
        raise AssertionError("USB read loop must return a record or raise")

    def _version(self):
        def read():
            return self._record("VERSION?", "FW VERSION=", limit=2048)
        # During a new device probe, do not send additional commands to an
        # unidentified serial device. During an established session, VERSION?
        # is read-only and can be retried after a verified reply boundary.
        record = self._retry_readback(read) if self._session and not self._firmware['active'] else read()
        try:
            self._capabilities = _wire_fields(record)
            return self._capabilities
        except ValueError as exc:
            raise OSError("Invalid firmware capability reply.") from exc

    def _require_connection(self):
        self._require_not_flashing()
        if self._serial is None:
            raise RequestError("No controller connected.", 409)

    def _require_not_flashing(self):
        if self._firmware['active']:
            raise RequestError('C6 firmware update owns the USB port.', 409)

    def receivers(self, session, operation, values):
        from .network import receiver_plan, receiver_readback

        plan = receiver_plan(operation, values)
        with self._lock:
            self._require_connection()
            if not session or self._session != session:
                raise RequestError('USB connection session changed; read the controller again.', 409)
            try:
                caps = self._version()
                if caps.get('TARGET') != 'ESP32C6_LIGHT' or caps.get('NET_RX') != '1':
                    if plan:
                        raise RequestError('Firmware does not advertise USB receiver setup.', 409)
                    return {'supported': False}
                if plan is not None:
                    receiver, enabled, command = plan
                    if caps.get('NET_RX_PERSIST') == '1':
                        command = f"{'LAN' if receiver == 'lan' else 'RGBNET'} PERSIST {'ON' if enabled else 'OFF'}"
                    if receiver == 'lan':
                        self._record(command, 'LAN ')
                    else:
                        self._write(command)
                        self._expect('OK RGBNET', 'direct RGB receiver setup')
                result = receiver_readback(self, persistent=caps.get('NET_RX_PERSIST') == '1')
                result['persistent'] = caps.get('NET_RX_PERSIST') == '1'
                if plan is not None:
                    receiver, enabled, _ = plan
                    reported = result['lan']['enabled'] if receiver == 'lan' else result['rgb']['enabled']
                    if reported != enabled:
                        raise RequestError('Controller did not confirm the receiver setting.', 409)
                    if result['persistent'] and result[receiver].get('stored') != enabled:
                        raise RequestError('Controller did not confirm the stored receiver permission.', 409)
                return result
            except DeviceRejected as exc:
                raise RequestError('Controller refused receiver setup. Check Wi-Fi and maintenance state.', 409) from exc
            except OSError as exc:
                raise self._lost(OSError('USB receiver readback failed; connect and read again.')) from exc

    def network_settings(self, section, action, body):
        from . import network

        if section == 'wifi':
            plan, run = network.wifi_plan(action, body), network.wifi_run
        elif section == 'mqtt':
            plan, run = network.mqtt_plan(action, body), network.mqtt_run
        else:
            raise RequestError('Unknown USB network section.')
        with self._lock:
            self._require_connection()
            if section == 'wifi' and action == 'read' and 'session' in body:
                session = body['session']
                if not isinstance(session, str) or not re.fullmatch(r'[0-9a-f]{32}', session):
                    raise RequestError('Invalid USB session.')
                if session != self._session:
                    raise RequestError('USB session changed. Refresh the connection state.', 409)
            try:
                caps = self._version()
                if caps.get('TARGET') != 'ESP32C6_LIGHT' or caps.get('NETCFG') != '1':
                    raise RequestError('USB network configuration requires ESP32-C6 Light with NETCFG=1.', 409)
                return run(self, *plan)
            except DeviceRejected as exc:
                raise RequestError('Controller rejected the USB network operation; read the settings again.', 409) from exc
            except OSError as exc:
                # Do not log or expose errors from a serial driver handling credentials.
                raise self._lost(OSError('USB network readback is unavailable; reconnect and check the settings.')) from exc

    def firmware_version(self):
        with self._lock:
            self._require_connection()
            try:
                fields = self._version()
                version = fields.get('VERSION', '')
                if not re.fullmatch(r'[0-9]{1,10}', version):
                    raise OSError('Invalid firmware VERSION? readback.')
                serial = fields.get('SERIAL', '')
                target = fields.get('TARGET', '')
                usb = fields.get('USB')
                variant = firmware.VARIANTS.get(usb)
                release = None
                health = dict(supported=False, state='unsupported', rollback=None)
                if target == 'ESP32C6_LIGHT' and variant and fields.get('OTA') == '1':
                    try:
                        status = self._ota_status()
                    except DeviceRejected:
                        status = {}
                    counter = status.get('VERSION', '')
                    if (status.get('TARGET') == firmware.TARGETS[variant]
                            and re.fullmatch(r'[0-9]{1,10}', counter) and 0 < int(counter) <= 0xffffffff):
                        release = int(counter)
                    if fields.get('BOOT_HEALTH') == '1':
                        health = firmware.read_boot_health(self, firmware.target_from_version(fields, lambda: status))
                return dict(version=version, serial=serial if re.fullmatch(r'[0-9]{1,10}', serial) else None,
                            target=target if re.fullmatch(r'[A-Za-z0-9_-]{1,40}', target) else None,
                            usb=usb if variant else None, release=release,
                            **({'boot_health': health} if health['supported'] else {}))
            except DeviceRejected as exc:
                raise RequestError('Firmware does not support VERSION? readback.', 409) from exc
            except (OSError, ValueError) as exc:
                raise self._lost(OSError('Could not read firmware identity over USB.')) from exc

    def firmware_release_connection(self):
        with self._lock:
            if self._session is None or self._firmware['active']:
                return None
            return self._port, self._session, self._firmware['phase']

    def firmware_release_target(self):
        with self._lock:
            self._require_connection()
            try:
                return self._firmware_target()
            except (ValueError, DeviceRejected) as exc:
                # An older console rejecting read-only OTA? must not break lighting.
                raise RequestError('No compatible C6 release identity.', 409) from exc
            except OSError as exc:
                raise self._lost(exc) from exc

    @overload
    def inspect_firmware(self, *, release: Literal[False] = False) -> dict: ...

    @overload
    def inspect_firmware(self, *, release: Literal[True]) -> tuple[dict, firmware.FlashTarget, dict[str, str]]: ...

    def inspect_firmware(self, *, release=False):
        with self._lock:
            self._require_connection()
            self._firmware_offer = None
            if not self._port or not firmware.PORT.fullmatch(self._port):
                raise RequestError('USB endpoint is not supported for firmware update.', 409)
            target, status = self._read_firmware_target()
            self._firmware_generation += 1
            # A non-secret one-shot stale-selection guard, never an auth token.
            offer = str(self._firmware_generation)
            self._firmware_offer = (offer, self._port, target, status.get('IP'), time.monotonic() + 180)
            details = dict(offer=offer, **self._firmware_details(target, status))
            return (details, target, status) if release else details

    def firmware_compatibility(self):
        """Report compatibility without minting/clearing an update offer or arming OTA."""
        with self._lock:
            self._require_connection()
            try:
                target, status = self._firmware_target()
            except (ValueError, DeviceRejected) as exc:
                return {"supported": False, "reason": str(exc) if isinstance(exc, ValueError) else
                        'Firmware rejected the C6 compatibility read.'}
            except OSError as exc:
                raise self._lost(exc) from exc
            return dict(supported=True, manual=bool(self._port and firmware.PORT.fullmatch(self._port)),
                        **self._firmware_details(target, status))

    def _firmware_details(self, target, status):
        try:
            firmware.ota_endpoint(status)
        except firmware.FlashRefused as exc:
            ota_reason = str(exc)
        else:
            ota_reason = None
        try:
            firmware.ota_endpoint(status, local=True)
        except firmware.FlashRefused:
            local_ota_ready = False
        else:
            local_ota_ready = target.variant == 'native_usb'
        return dict(port=self._port, variant=target.variant, slot=hex(target.slot), board=target.board,
                    version=target.version, release=target.release, ota_ready=ota_reason is None,
                    ota_reason=ota_reason, local_ota_ready=local_ota_ready)

    def _read_firmware_target(self):
        try:
            return self._firmware_target()
        except ValueError as exc:
            raise RequestError(str(exc), 409) from exc
        except OSError as exc:
            raise self._lost(exc) from exc

    def _ota_status(self):
        return _wire_fields(self._record('OTA?', 'OTA '))

    def _firmware_target(self, *, allow_armed=False):
        fields = self._version()
        status: dict[str, str] = {}

        def read_status():
            nonlocal status
            status = self._ota_status()
            return status

        target = firmware.target_from_version(fields, read_status, allow_armed=allow_armed)
        return target, status

    def _confirm_update_locked(self, offer, image, *, release_publisher=None):
        self._require_connection()
        confirmation, self._firmware_offer = self._firmware_offer, None
        port = self._port
        if (port is None or confirmation is None or confirmation[:2] != (offer, port)
                or time.monotonic() >= confirmation[4]):
            raise RequestError('Update selection expired or connection changed; inspect C6 again.', 409)
        target, status = self._read_firmware_target()
        if (target != confirmation[2] or (image.variant, image.pin_map) != (target.variant, target.pin_map)
                or (target.board and image.board != target.board)):
            raise RequestError('C6 identity, slot, USB connector or ARGB pin map differs; no write started.', 409)
        if release_publisher is not None and (
                image.board != firmware.WAVESHARE_BOARD or target.board != image.board
                or status.get('TRUSTED') != '1' or status.get('PUBLISHER') != release_publisher
                or image.release <= target.release):
            raise RequestError('Waveshare board, trusted publisher or release changed; no write started.', 409)
        if image.elf == target.elf:
            raise RequestError('The selected application build is already running.', 409)
        return port, target, status, confirmation[3]

    def _loan_close(self):
        try:
            self._close(strict=True)
        except OSError as exc:
            self._error = 'Could not close Light’s USB handle; no flash started.'
            raise RequestError(self._error, 503) from exc

    def start_firmware_update(self, offer, image, *, flash=firmware.flash_app, release_publisher=None):
        with self._lock:
            port, target, _, _ = self._confirm_update_locked(offer, image, release_publisher=release_publisher)
            self._loan_close()
            self._start_update_locked('usb', 'bootloader', port, self._run_usb, (flash, port, target, image))

    def start_ota_update(self, offer, image, signature, *, send=firmware.send_ota, release_publisher=None):
        with self._lock:
            port, target, status, inspected_ip = self._confirm_update_locked(offer, image, release_publisher=release_publisher)
            if image.release <= target.release or status.get('IP') != inspected_ip:
                raise RequestError('LAN endpoint changed or application is not newer; no maintenance window opened.', 409)
            local = signature is None
            if local and (release_publisher is not None or target.variant != 'native_usb'
                          or not target.board or image.board != target.board):
                raise RequestError('Local OTA requires the exact Waveshare native USB application.', 409)
            try:
                address, _ = firmware.ota_endpoint(status, local=local)
                source = firmware.ota_source(address) if local else None
            except firmware.FlashRefused as exc:
                raise RequestError(str(exc), 409) from exc
            self._start_update_locked('ota', 'arm', port, self._run_ota,
                                      (send, port, target, image, address, signature, release_publisher, source))

    def _start_update_locked(self, method, phase, port, run, args):
        self._firmware = dict(active=True, phase=phase, error=None, version=None, release=None, port=port, method=method,
                              boot_health=None)
        worker = Thread(target=run, args=args, name='light-c6-update')
        try:
            worker.start()
        except RuntimeError as exc:
            message = 'Could not start C6 update worker.'
            self._firmware.update(active=False, phase='failed', error=message)
            self._auto_requires_manual = True
            raise RequestError(message, 503) from exc
        self._firmware_worker = worker
        self._diagnostics.record('maintenance_started')

    def firmware_active(self):
        with self._lock:
            return self._firmware['active']

    def wait_for_firmware(self):
        worker = self._firmware_worker
        if worker is not None:
            worker.join()

    def _firmware_phase(self, phase):
        with self._lock:
            self._firmware['phase'] = phase

    def _firmware_health(self, status):
        with self._lock:
            self._firmware['boot_health'] = status
            if status['supported']:
                self._firmware['phase'] = 'boot_check'

    def _run_usb(self, flash, port, target, image):
        error = None
        try:
            flash(port, target, image, self._firmware_phase)
        except firmware.FlashRefused as exc:
            error = str(exc)
        except ImportError:
            error = 'The esptool dependency is missing; no flash could start.'
        except (Exception, SystemExit):
            # No raw tool output, MAC, filesystem paths or unrelated secrets in HTTP.
            with self._lock:
                failed_at = self._firmware['phase']
            error = f'C6 USB operation failed ({failed_at}); check the cable and close other serial monitors.'
        finally:
            self._firmware_phase('reconnect')
            self._restore_firmware_port(port, target, image if error is None else None, target.slot, error)

    def _run_ota(self, send, port, target, image, address, signature, release_publisher, source):
        error = None
        try:
            # While active, all other paths skip the console. Never re-arm or retry.
            if source is not None:
                digest = hashlib.sha256(image.data).hexdigest()
                self._write(f'OTA ARMLOCAL {source.packed.hex()} {len(image.data)} {digest}')
                self._expect('OK OTA_LOCAL_ARMED', 'USB local OTA arm')
            else:
                self._write('OTA ARM')
                self._expect('OK OTA_ARMED', 'USB OTA arm')
            armed_target, status = self._firmware_target(allow_armed=True)
            armed_addr, window = firmware.ota_endpoint(status, armed=True, local=source is not None)
            if (armed_target != target or armed_addr != address
                    or (release_publisher is not None and status.get('PUBLISHER') != release_publisher)):
                raise firmware.FlashRefused('The C6 identity, LAN endpoint or publisher changed when arming OTA.')
            self._firmware_phase('upload')
            if source is not None:
                send(address, image, None, window, source=source)
            else:
                send(address, image, signature, window)
        except (firmware.FlashRefused, DeviceRejected) as exc:
            error = str(exc)
        except (Exception, SystemExit):
            error = 'LAN OTA was not acknowledged; verify the controller before another attempt.'
        finally:
            if error is not None:
                # Only while the original console handle is still ours; no LAN disarm path.
                try:
                    self._write('OTA DISARM')
                    self._expect('OK OTA_DISARMED', 'USB OTA disarm')
                except OSError:
                    error += ' USB disarm was not verified; wait for the maintenance window to expire.'
            with self._lock:
                self._close()
                self._firmware['phase'] = 'reconnect'
            next_slot = next(slot for slot in firmware.APP_SLOTS if slot != target.slot)
            self._restore_firmware_port(port, target, image if error is None else None, next_slot, error)

    def _restore_firmware_port(self, port, target, expected_image, expected_slot, error):
        expected_usb = self._remembered_usb
        health_error = None
        previous_running = False
        if self._firmware['method'] == 'ota':
            self._firmware_phase('boot_wait')
            firmware.wait_usb_boot_window()
            self._firmware_phase('reconnect')
        deadline = time.monotonic() + self._reconnect_timeout
        delay = .5
        while True:
            candidate = None
            try:
                if port in {item['device'] for item in self._enumerate_ports()}:
                    candidate = self._open_checked(port, expected_usb)
            except OSError:
                pass
            if candidate is not None:
                try:
                    with self._lock:
                        self._serial = candidate
                        self._require_usb_identity(expected_usb, port)
                        self._handshake()
                        observed, _ = self._firmware_target()
                        if expected_image is None:
                            expected = (target.slot, target.elf, target.release)
                        else:
                            expected = (expected_slot, expected_image.elf, expected_image.release)
                        previous_running |= bool(expected_image is not None and self._firmware['method'] == 'ota'
                            and (observed.mac, observed.variant, observed.pin_map, observed.board, observed.slot, observed.elf, observed.release)
                            == (target.mac, target.variant, target.pin_map, target.board, target.slot, target.elf, target.release))
                        if ((observed.mac, observed.variant, observed.pin_map) != (target.mac, target.variant, target.pin_map)
                                or observed.board != (expected_image.board if expected_image is not None else target.board)
                                or (observed.slot, observed.elf, observed.release) != expected):
                            raise ValueError('C6 identity, slot or flashed build did not match.')
                        self._read_zones()
                        self._require_usb_identity(expected_usb, port)
                    # Maintenance owns this handle. Keep polling the same verified
                    # application without holding the UI/state lock during waits.
                    firmware.wait_boot_health(self, observed, deadline, self._firmware_health)
                except (ValueError, OSError) as exc:
                    if isinstance(exc, firmware.FlashRefused):
                        health_error = str(exc)
                    with self._lock:
                        self._close()
                else:
                    with self._lock:
                        self._port, self._session, self._error = port, token_hex(16), None
                        self._firmware.update(active=False, phase='failed' if error else 'complete',
                                              error=error, version=observed.version, release=observed.release)
                        self._diagnostics.record('maintenance_failed' if error else 'maintenance_complete')
                        return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                with self._lock:
                    reason = health_error or ('The previous C6 application is running; startup of the new application was not confirmed.'
                        if previous_running else 'Could not verify the same C6 and expected build after update. Light left USB disconnected.')
                    self._auto_requires_manual = True
                    self._firmware.update(active=False, phase='failed', error=f'{error} {reason}' if error else reason)
                    self._diagnostics.record('maintenance_failed')
                return
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 5.0)

    def _layout_snapshot(self):
        if self._version().get("META_NVS") != "1":
            return None
        return portable.read_snapshot(self)

    @staticmethod
    def _layout_response(data) -> dict[str, Any]:
        if data is None:
            reason = "Firmware does not advertise portable layout storage."
        else:
            try:
                doc = portable.decode(data) if data else portable.initial_document()
                return dict(supported=True, writable=True, empty=not data, revision=portable.revision(data),
                            layout=portable.view(doc), reason=None)
            except (ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError, zlib.error):
                reason = "The ESP snapshot cannot be safely interpreted by Light."
        return dict(supported=data is not None, writable=False, empty=False,
                    revision=None, layout=None, reason=reason)

    def layout(self):
        with self._lock:
            self._require_connection()
            try:
                return self._layout_response(self._layout_snapshot())
            except DeviceRejected as exc:
                raise RequestError("ESP layout read refused (concurrent writer or unavailable NVS).", 409) from exc
            except OSError as exc:
                raise self._lost(exc) from exc

    def save_layout(self, revision, edits):
        if type(revision) is not str or not portable.REVISION.fullmatch(revision):
            raise RequestError("Expected the layout revision from GET /api/layout.")
        if not isinstance(edits, dict) or not edits or edits.keys() - portable.FIELDS:
            raise RequestError("Unexpected layout fields.")
        with self._lock:
            self._require_connection()
            try:
                base = self._layout_snapshot()
                current = self._layout_response(base)
                if not current["writable"] or base is None:
                    raise RequestError(current["reason"], 409)
                if current["revision"] != revision:
                    raise RequestError("ESP layout changed; reload before saving.", 409)
                try:
                    doc = portable.decode(base) if base else portable.initial_document()
                    previous = doc["settings"].copy()
                    portable.merge(doc, edits)
                    if base and doc["settings"] == previous:
                        return current
                    data = portable.encode(doc)
                except (ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError) as exc:
                    raise RequestError("Invalid layout edit: " + str(exc)) from exc
                if zlib.crc32(data) == zlib.crc32(base):
                    raise RequestError("ESP layout checksum collision; cannot safely save.", 409)
                portable.write_snapshot(self, base, data)
                confirmed = portable.read_snapshot(self)
                if confirmed != data:
                    raise RequestError("ESP did not confirm the exact saved layout; reload before retrying.", 409)
                return self._layout_response(confirmed)
            except DeviceRejected as exc:
                raise RequestError("ESP layout transaction refused (conflict or unavailable NVS).", 409) from exc
            except OSError as exc:
                raise self._lost(exc) from exc

    def lighting(self, action, values, *, session=None) -> dict[str, Any]:
        from . import lighting, lighting_effects

        extended = isinstance(action, str) and action in lighting_effects.ACTIONS
        handler = lighting_effects if extended else lighting
        handler.validate(action, values)
        fan_geometry = action == 'channel_set' and 'led_counts' in values
        with self._lock:
            self._require_connection()
            if (extended or fan_geometry) and (not session or self._session != session):
                raise RequestError('USB connection session changed; read the controller again.', 409)
            try:
                return handler.run(self, action, values)
            except DeviceRejected as exc:
                raise RequestError(str(exc), 409) from exc
            except OSError as exc:
                raise self._lost(exc) from exc

    def lighting_inputs(self, session, capability, *, authorize=False, levels=None, values=()):
        from ..audio_capture import audio_command
        from .lighting import _send
        from .lighting_effects import c6_capability

        with self._lock:
            self._require_connection()
            if not session or self._session != session:
                raise RequestError('USB connection session changed; inputs stopped.', 409)
            try:
                if authorize:
                    c6_capability(self, capability)
                elif levels is not None:
                    _send(self, audio_command(levels), 'OK AUDIO')
                else:
                    for slot, value in values:
                        _send(self, f'RVAL {slot:d} {value:d}', 'OK RVAL')
            except DeviceRejected as exc:
                raise RequestError(str(exc), 409) from exc
            except OSError as exc:
                raise self._lost(exc) from exc

    def argb_profile(self, session, channels, mask, desired=None, *, exact_scope=True):
        from . import profiles

        with self._lock:
            self._require_connection()
            if session != self._session:
                raise RequestError("USB connection changed; read the controller again.", 409)
            try:
                return profiles.run(self, channels, mask, desired, exact_scope)
            except DeviceRejected as exc:
                raise RequestError(str(exc), 409) from exc
            except OSError as exc:
                raise self._lost(exc) from exc

    def lighting_diagnostics(self, session):
        from .gpio import read_pins

        def read(query, *, supported=True):
            if not supported:
                return {"state": "unsupported"}
            try:
                return {"state": "readback", **query()}
            except DeviceRejected:
                return {"state": "rejected"}

        def effective_pins():
            pins = read_pins(self)
            return dict(storage_state=pins["state"], pending=pins["pending"], effective=pins["effective"])

        with self._lock:
            self._require_session_locked(session)
            try:
                caps = self._version()
                version = _diagnostic_version(caps)
                c6 = caps.get("TARGET") == "ESP32C6_LIGHT"
                result = dict(version=version,
                              status_led=read(lambda: _read_status_led(self), supported=c6 and caps.get("STATUS_LED") == "1"),
                              pincfg=read(effective_pins, supported=c6 and caps.get("PINCFG") == "1"),
                              argb=read(lambda: {"counts": self._led_counts()}))
                self._diagnostics.observe_lighting(session, **result)
                return dict(session=session, **result)
            except DeviceRejected as exc:
                self._diagnostics.record('lighting_rejected')
                raise RequestError("Controller rejected VERSION?; lighting diagnostics are unavailable.", 409) from exc
            except OSError as exc:
                # Do not reuse an uncertain reply boundary or expose serial-driver details.
                raise self._lost(OSError("USB lighting diagnostics readback failed; reconnect and read again.")) from exc

    def raw_console(self, command, session):
        """One manually confirmed command; unique marker fences the USB reply."""
        self.validate_console_command(command)
        with self._lock:
            self._require_session_locked(session)
            try:
                caps = self._version()
                if caps.get('TARGET') != 'ESP32C6_LIGHT' or caps.get('CONSOLE_SYNC') != '1':
                    raise RequestError('This controller needs firmware with USB console synchronization.', 409)
                marker = token_hex(8)
                self._write(command)
                self._write('CONSOLE_SYNC ' + marker)
                deadline = time.monotonic() + max(self._timeout, 2.0)
                pending = bytearray()
                result = []
                total = 0
                while time.monotonic() < deadline:
                    chunk = self._serial.read_until(size=1024 - len(pending))
                    if not chunk:
                        continue
                    pending.extend(chunk)
                    total += len(chunk)
                    if len(pending) >= 1024 or total > 16384:
                        raise OSError('Console response exceeded the safety limit.')
                    if not chunk.endswith(b'\n'):
                        continue
                    line = pending.rstrip(b'\r\n').decode('ascii')
                    pending.clear()
                    if line == 'CONSOLE_SYNC ' + marker:
                        return {'lines': result}
                    result.append(line)
                raise OSError('Console response did not reach its synchronization marker.')
            except (OSError, UnicodeError) as exc:
                # A command may already have taken effect. Never replay it or
                # use this ambiguous stream for a subsequent operation.
                raise self._lost(OSError('Console response incomplete; reconnect and do not retry automatically.')) from exc

    @staticmethod
    def validate_console_command(command):
        if (not isinstance(command, str) or not 1 <= len(command) <= 192
                or not command.isascii() or any(ord(c) < 32 or ord(c) > 126 for c in command)
                or not command.strip() or command != command.strip()):
            raise RequestError('Command must be one printable ASCII line (1–192 bytes).')

    def require_console_capability(self, session):
        with self._lock:
            self._require_session_locked(session)
            try:
                caps = self._version()
                if caps.get('TARGET') != 'ESP32C6_LIGHT' or caps.get('CONSOLE_SYNC') != '1':
                    raise RequestError('This controller needs firmware with USB console synchronization.', 409)
            except OSError as exc:
                raise self._lost(OSError('Console capability read failed; reconnect.')) from exc

    def diagnostic_console(self, operation, session):
        if operation not in ('version', 'led_counts'):
            raise RequestError('Unknown diagnostic read operation.')
        with self._lock:
            self._require_session_locked(session)
            try:
                if operation == 'version':
                    result = dict(version=_diagnostic_version(self._version()))
                    self._diagnostics.record('console_version')
                else:
                    result = dict(counts=self._led_counts())
                    self._diagnostics.record('console_led_counts')
                return result
            except DeviceRejected as exc:
                self._diagnostics.record('console_rejected')
                raise RequestError('Controller rejected the diagnostic read.', 409) from exc
            except OSError as exc:
                raise self._lost(OSError('USB diagnostic read failed; connect and read again.')) from exc

    def pc_state(self, action='read', polarity=None, *, session):
        from .pc_state import read_state, set_polarity, validate_polarity
        if action not in ('read', 'polarity'):
            raise RequestError('Unknown PC power state operation.')
        if action == 'polarity':
            validate_polarity(polarity)
        with self._lock:
            self._require_session_locked(session)
            try:
                caps = self._version()
                if caps.get('TARGET') != 'ESP32C6_LIGHT' or caps.get('PC_STATE') != '1':
                    if action != 'read':
                        raise RequestError('Controller firmware does not support PC power state.', 409)
                    return {'supported': False}
                state = read_state(self) if action == 'read' else set_polarity(self, polarity)
                return {'supported': True, **state}
            except DeviceRejected as exc:
                raise RequestError(str(exc), 409) from exc
            except OSError as exc:
                raise self._lost(OSError('PC power state readback was lost; read it again after reconnecting.')) from exc

    def pc_power_pulse(self, action, session):
        if action not in ('press', 'force'):
            raise RequestError('Unknown PC power action.')
        from .gpio import read_pins
        from .pc_state import force_duration, read_state
        with self._lock:
            self._require_session_locked(session)
            try:
                caps = self._version()
                if caps.get('TARGET') != 'ESP32C6_LIGHT' or caps.get('PC_PULSE') != '1':
                    raise RequestError('Controller firmware does not support PC power pulse.', 409)
                pins = read_pins(self, True, caps.get("STATUS_GPIO") == "1")
                if pins['pending'] or pins.get('pc_effective', [-1])[0] < 0:
                    raise RequestError('Configure and activate the PC power GPIO first.', 409)
                duration = force_duration(caps) if action == 'force' else 500
                if action == 'force' and caps.get('PC_STATE') == '1' and read_state(self)['state'] != 'on':
                    raise RequestError('Force-off requires a confirmed powered-on PC.', 409)
                self._write('PC FORCE' if action == 'force' else 'PC PRESS')
                self._expect('OK PC_PULSE', 'PC power pulse')
                return {'accepted': True, 'milliseconds': duration}
            except DeviceRejected as exc:
                raise RequestError(str(exc), 409) from exc
            except OSError as exc:
                raise self._lost(OSError('PC power command failed; do not retry automatically.')) from exc

    def gpio(self, action="read", body=None):
        from .gpio import assignment, configuration, identity as gpio_identity, read_pins, save_count, save_map, save_pin, validate
        from .pc_state import force_duration, read_state

        validate(action, body)
        with self._lock:
            self._require_connection()
            offer, self._gpio_offer = self._gpio_offer, None
            try:
                caps = self._version()
                if caps.get("TARGET") != "ESP32C6_LIGHT" or caps.get("PINCFG") != "1":
                    if body is not None:
                        raise RequestError("Firmware does not advertise C6 GPIO setup.", 409)
                    return {"supported": False}
                identity = gpio_identity(caps)
                current = read_pins(self, caps.get("PC_GPIO") == "1", caps.get("STATUS_GPIO") == "1")
                count = counts = None
                if body is not None:
                    if identity is None or offer != (body["revision"], identity, configuration(current)):
                        raise RequestError("GPIO identity or configuration changed; read the controller again.", 409)
                    if action == "reboot":
                        if not current["pending"]:
                            raise RequestError("No saved GPIO change is pending.", 409)
                        # Even an interrupted write/acknowledgment might precede a real reboot.
                        prior_restart = self._gpio_restart
                        prior_pause = self._auto_requires_manual
                        self._auto_requires_manual = True
                        self._gpio_restart = (identity, assignment(current, "configured"))
                        try:
                            self._write("PINCFG REBOOT")
                            self._expect("OK PINCFG_REBOOT", "GPIO restart")
                        except DeviceRejected:
                            self._gpio_restart = prior_restart
                            self._auto_requires_manual = prior_pause
                            raise
                        self._close()
                        return {"ok": True}
                    if action == "save":
                        current = save_pin(self, current, body["channel"], body["pin"])
                    elif action == "map":
                        current = save_map(self, current, body["pins"])
                    else:
                        counts = save_count(self, current, body["channel"], body["count"])
                        count = counts[body["channel"] - 1]
                if counts is None:
                    counts = self._led_counts()
                verification = None
                if self._gpio_restart is not None:
                    target, expected = self._gpio_restart
                    if identity != target:
                        verification = "different_device"
                    elif current["state"] == "VALID" and not current["pending"] and assignment(current, "effective") == expected:
                        verification = "applied"
                        self._gpio_restart = None
                    else:
                        verification = "unconfirmed"
                revision = token_hex(16)
                self._gpio_offer = (revision, identity, configuration(current))
                pc_state = {'pc_state': read_state(self)} if caps.get('PC_STATE') == '1' else {}
                return {**current, "supported": True, "writable": identity is not None, "revision": revision,
                        "port": self._port, "verification": verification, "counts": counts, "count": count,
                        "power_pulse": caps.get('PC_PULSE') == '1', 'power_force_ms': force_duration(caps), **pc_state}
            except DeviceRejected as exc:
                raise RequestError(str(exc), 409) from exc
            except OSError as exc:
                raise self._lost(exc) from exc

    def _led_counts(self):
        return _parse_led_counts(self._record("LEDS", "LEDCOUNTS "))

    def usb_rgb_session(self):
        with self._lock:
            return None if self._firmware['active'] else self._session

    def _require_usb_rgb(self):
        if self._usb_rgb is None:
            caps = self._version()
            # The full S3 shipped binary RGB before the explicit flag.
            self._usb_rgb = caps.get("USB_RGB", caps.get("TARGB_FULL")) == "1"
        if not self._usb_rgb:
            raise RequestError("Firmware does not advertise USB RGB streaming.", 409)

    def usb_rgb_layout(self):
        """Read session-bound geometry only from a binary-capable USB controller."""
        with self._lock:
            self._require_connection()
            try:
                self._require_usb_rgb()
                return self._session, tuple(self._led_counts())
            except OSError as exc:
                raise self._lost(exc) from exc

    def stream_rgb(self, frames: dict[int, bytes], *, session=None, layout=None):
        """Forward one bounded batch of decoded RGB pixels, not raw commands."""
        with self._lock:
            if self._serial is None or self._firmware['active']:
                if session is not None:
                    raise RequestError("USB connection changed; restart the RGB source.", 409)
                return
            if session is not None and session != self._session:
                raise RequestError("USB connection changed; restart the RGB source.", 409)
            try:
                self._require_usb_rgb()
                counts = self._led_counts()
                if layout is not None and tuple(counts) != layout:
                    raise RequestError("USB LED counts changed; restart the RGB source.", 409)
                packets = []
                for channel, rgb in frames.items():
                    if channel in CHANNELS:
                        size = counts[channel - 1] * 3
                        if size and len(rgb) >= size:
                            packets.append(encode_rgb_frame(channel, rgb[:size]))
                if packets:
                    self._write_bytes(b"".join(packets))
            except OSError as exc:
                raise self._lost(exc) from exc

    def _read_zones(self, *, profile=False) -> list[dict[str, Any]]:
        self._write("ARGBSTATE?")
        zones = {}
        for line in self._lines("ARGB readback"):
            if line == "ARGBSTATE_END":
                if zones.keys() != set(CHANNELS):
                    raise OSError("Incomplete ARGB readback.")
                return [zones[ch] for ch in CHANNELS]
            if not line.startswith("ARGBZONE "):
                continue
            try:
                row = _parse_zone(line, profile=profile)
            except (KeyError, ValueError) as exc:
                raise OSError("Invalid ARGB readback.") from exc
            ch = row["channel"]
            if ch in zones:
                raise OSError("Duplicate channel in ARGB readback.")
            zones[ch] = row
        raise AssertionError("USB read loop must return a frame or raise")

    def _readback_fence(self):
        # The exclusive console replies in order. Prefer the firmware's
        # read-only, nonce-bearing marker so stale lines cannot confirm the
        # retry. On older firmware, LEDS is the established distinct fence.
        # The larger bound permits a delayed or truncated VERSION? record.
        caps = self._capabilities or {}
        if caps.get('TARGET') == 'ESP32C6_LIGHT' and caps.get('CONSOLE_SYNC') == '1':
            marker = 'CONSOLE_SYNC ' + token_hex(8)
            self._write(marker)
            for line in self._lines("USB readback resync", limit=2048):
                if line.endswith(marker):
                    return
        else:
            self._write("LEDS")
            for line in self._lines("USB readback resync", limit=2048):
                _, marker, counts = line.rpartition("LEDCOUNTS ")
                if marker:
                    _parse_led_counts(marker + counts)
                    return
        raise AssertionError("USB read loop must return a fence or raise")

    def _retry_readback(self, read):
        try:
            return read()
        except ReplyTimeout as exc:
            first_timeout = exc
        try:
            self._readback_fence()
        except OSError as exc:
            raise first_timeout from exc
        result = read()  # Exactly one fresh, read-only query; never replay a write.
        self._diagnostics.record('usb_readback_recovered')
        return result

    def _poll_zones(self) -> list[dict[str, Any]]:
        return self._retry_readback(self._read_zones)

    def _lost(self, exc):
        # No request IDs: never reuse a connection without a known reply boundary.
        self._diagnostics.record('usb_failed')
        if self._auto_connected_at is not None:
            if time.monotonic() - self._auto_connected_at >= AUTO_STABLE_SECONDS:
                self._auto_reset_attempt()
            elif self._auto_armed() and self._remembered_usb is not None:
                self._auto_attempt_port = self._port
                self._retry_later()
        self._close()
        self._error = str(exc)
        return RequestError(self._error, 503)

    def connect(self, port):
        if not isinstance(port, str) or not port or len(port) > 256:
            raise RequestError("Choose a listed serial port.")
        with self._lock:
            self._require_not_flashing()
            if self._pending_open is not None:
                raise RequestError('Автоматична перевірка USB ще триває.', 409)
            if self._serial is not None:
                raise RequestError("Disconnect the current port before connecting.", 409)
            self._auto_paused = True  # The explicit choice owns this attempt, even if it fails.
            try:
                ports = self._enumerate_ports()
            except OSError as exc:
                raise RequestError(str(exc), 503) from exc
            selected = [item for item in ports if item['device'] == port]
            if len(selected) != 1:
                raise RequestError("Choose a listed serial port.")
            candidate = UsbIdentity.from_record(selected[0])
            identity = candidate if candidate and candidate.resolves(ports, port) else None
            try:
                self._connect_locked(port, expected=identity)
            except BusyConnect:
                self._diagnostics.record('usb_busy')
                raise
            self._remembered_usb = identity  # An unverifiable manual target supersedes the old one.
            self._auto_paused = self._auto_requires_manual = False
            self._auto_reset_attempt()
            try:
                save_settings(self._connection_settings, self._auto_enabled, identity)
            except OSError:
                self._error = "Connected, but could not save the remembered USB setting."
                self._auto_paused = True

    def _check_probe(self):
        if self._probe_cancel is not None and self._probe_cancel.is_set():
            raise OSError('USB connection cancelled.')

    def _require_usb_identity(self, expected, port):
        self._check_probe()
        if expected is not None and not expected.resolves(self._enumerate_ports(), port):
            raise OSError("USB identity changed while connecting; select the controller again.")

    def _open_checked(self, port, expected):
        self._require_usb_identity(expected, port)
        if self._agent_probe is not None:
            self._agent_probe(port, identified=expected is not None)
            # Refusal/OTHER can arrive after Windows has recycled the COM path.
            self._require_usb_identity(expected, port)
        try:
            if self._open is open_port and self._probe_cancel is not None:
                return open_port(port, cancelled=self._probe_cancel)
            return self._open(port)
        except OSError as exc:
            if busy_open_error(exc):
                raise UsbBusy('Could not take exclusive USB ownership; close other serial monitors.') from exc
            raise UsbOpenFailed('Could not open the USB controller.') from exc

    def _connect_locked(self, port, *, expected, verify_light=False):
        try:
            self._serial = self._open_checked(port, expected)
            self._require_usb_identity(expected, port)
        except UsbBusy as exc:
            self._error = str(exc)
            raise BusyConnect(self._error, 503) from exc
        except OSError as exc:
            raise self._lost(exc) from exc
        try:
            if verify_light:
                self._serial.reset_input_buffer()
                caps = self._version()
                if (not re.fullmatch(r'[1-9][0-9]{0,9}', caps.get('VERSION', ''))
                        or not re.fullmatch(r'[1-9][0-9]{0,9}', caps.get('SERIAL', ''))
                        or not re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}', caps.get('TARGET', ''))):
                    raise OSError('The USB device did not identify as a supported FanARGB Light controller.')
                self._require_usb_identity(expected, port)
                if caps['TARGET'] not in LIGHT_TARGETS:
                    raise IncompatibleUsbTarget('The USB firmware reports a different target than FanARGB Light.', 409)
                if caps['SERIAL'] != '8':
                    raise OSError('The USB device did not identify as a supported FanARGB Light controller.')
            self._handshake()
            self._poll_zones()
            self._require_usb_identity(expected, port)
        except IncompatibleUsbTarget as exc:
            self._lost(exc)
            raise
        except OSError as exc:
            raise self._lost(exc) from exc
        self._port, self._session, self._error = port, token_hex(16), None
        self._heartbeat_at = time.monotonic() + HEARTBEAT_SECONDS
        self._diagnostics.record('usb_recovered' if not self._auto_paused else 'usb_connected')

    def _handshake(self):
        self._serial.reset_input_buffer()
        # The distinct response separates late frames from this connection.
        self._write("PING")
        self._expect("PONG 5", "USB handshake")

    def apply(self, channel, kind, value):
        value = _validate_action(channel, kind, value)
        with self._lock:
            self._require_connection()
            try:
                row = self._poll_zones()[channel - 1]
                if not row["available"]:
                    raise RequestError("ARGB channel is unavailable.", 409)
                command, expected = _plan(channel, kind, value, row)
                if command is None:
                    return
                self._write(command)
                self._expect("OK", "ARGB write")
                row = self._poll_zones()[channel - 1]
            except OSError as exc:
                raise self._lost(exc) from exc
            if not row["available"] or any(row[key] != wanted for key, wanted in expected.items()):
                raise RequestError("Controller did not confirm the ARGB change.", 409)

    def tray_state(self):
        # No enumeration or serial requests from the native UI thread. The
        # latest owner state can wait until the next tick if COM is busy.
        if not self._lock.acquire(blocking=False):
            return None
        try:
            if self._firmware['active']:
                return 'Firmware maintenance'
            if self._port is not None:
                return f'USB connected · {self._port}'
            if self._pending_open is not None:
                return 'Connecting via USB'
            if self._retry_at and self._auto_armed():
                return 'Reconnecting via USB'
            if self._error:
                return 'USB connection lost or unavailable'
            return 'Waiting for controller' if self._auto_armed() else 'USB disconnected'
        finally:
            self._lock.release()

    def state(self) -> dict[str, Any]:
        with self._lock:
            error = None
            try:
                ports = [{key: item[key] for key in ('device', 'label') if key in item}
                         for item in self._enumerate_ports()]
            except OSError as exc:
                ports, error = [], str(exc)
            zones = [_empty_zone(ch) for ch in CHANNELS]
            if self._serial is not None and not self._firmware['active']:
                try:
                    zones = self._poll_zones()
                except OSError as exc:
                    self._lost(exc)
            session = None if self._firmware['active'] else self._session
            retry_at = self._retry_due()
            retry_in = max(0, ceil(retry_at - time.monotonic())) if retry_at is not None else None
            return dict(connected=self._serial is not None and not self._firmware['active'],
                        port=None if self._firmware['active'] else self._port,
                        session=session, usb_session=session,
                        led_frame=bool(session and (self._capabilities or {}).get('LED_FRAME') == '1'),
                        auto_connect=dict(enabled=self._auto_enabled, remembered=self._remembered_usb is not None,
                                          armed=self._auto_armed(), ambiguous=self._auto_ambiguous,
                                          opening=self._pending_open is not None, retry_in=retry_in,
                                          can_retry=retry_at is not None and self._remembered_usb is not None),
                        journal=list(self._diagnostics.journal),
                        channels=zones, ports=ports, error=self._error or error, firmware=self._firmware.copy())
