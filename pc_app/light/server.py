"""The fixed, same-origin loopback HTTP surface for Light."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import re
import socket
import sys
import time
from typing import cast

from . import firmware_update as firmware
from . import profiles
from .connection import settings_path
from .history import SensorHistory
from .lan import LightLan
from .diagnostics import support_zip
from .layout import parse_json
from .lighting_inputs import LightingInputs
from .openrgb import OpenRgbBridge
from .rgb import MODES as STUDIO_MODES, RgbOwner
from .sensors import LightSensors
from .transport import LightSerial, RequestError
from .update_flow import Updates
from .windows_host import WindowsHost

HOST = "127.0.0.1"
PORT = 42388
MAX_BODY = 512
EXCLUSIVE_ADDR = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
STATIC = Path(__file__).with_name("static")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/case-3d.css": ("case-3d.css", "text/css; charset=utf-8"),
    "/case-3d.js": ("case-3d.js", "text/javascript; charset=utf-8"),
}
POST_FIELDS = {
    '/api/windows-host': {'action', 'confirm'},
    "/api/connect": {"port"},
    "/api/disconnect": set(),
    "/api/auto-connect": {"enabled"},
    '/api/lan/discover': set(),
    '/api/lan/connect': {'ip', 'device_id', 'target'},
    '/api/lan/disconnect': set(),
    '/api/lan/argb': {'session', 'channel', 'kind', 'value'},
    '/api/lan/lighting': {'session', 'action', 'value'},
    '/api/lan/gpio': {'session', 'action', 'value'},
    '/api/receivers/read': set(),
    '/api/receivers/set': {'receiver', 'enabled', 'confirm'},
    "/api/pc-sensors/interval": {"interval_ms"},
    "/api/pc-sensors/retry": set(),
    "/api/diagnostics/console": {"operation"},
    "/api/diagnostics/command": {"command", "confirm"},
    "/api/pc-power": {"action", "confirm"},
    '/api/pc/state/read': set(),
    '/api/pc/state/polarity': {'polarity'},
    "/api/argb": {"channel", "kind", "value"},
    "/api/argb/profiles": {"action", "value"},
    "/api/layout": {"revision", "layout"},
    "/api/lighting": {"action", "value"},
    "/api/lighting/inputs": {"action", "value"},
    "/api/rgb": {"action", "source", "config"},
    "/api/gpio": {"revision", "channel", "pin", "confirm"},
    "/api/gpio/map": {"revision", "pins", "confirm"},
    "/api/gpio/reboot": {"revision", "confirm"},
    "/api/gpio/count": {"revision", "channel", "count", "confirm"},
    "/api/firmware/version": set(),
    "/api/firmware/inspect": set(),
    "/api/releases/windows": {"version", "digest"},
    "/api/releases/check": {"component"},
    "/api/releases/firmware/inspect": {"method"},
    "/api/releases/firmware/apply": {"token"},
    "/api/wifi/read": set(),
    "/api/wifi/save": {"ssid", "password_mode", "password"},
    "/api/wifi/off": set(),
    "/api/mqtt/read": set(),
    "/api/mqtt/broker": {"broker", "port"},
    "/api/mqtt/auth": {"username", "password"},
    "/api/mqtt/discovery": {"enabled"},
    "/api/mqtt/enabled": {"enabled"},
}
BODY_LIMITS = {"/api/layout": 16384, "/api/lighting": 4096, "/api/lan/lighting": 4096, "/api/argb/profiles": 2 * profiles.EXCHANGE_LIMIT + MAX_BODY}
FIRMWARE_READS = {'/api/firmware/version', '/api/firmware/compatibility'}
USB_READS = FIRMWARE_READS | {'/api/layout', '/api/gpio', '/api/lighting/diagnostics'}
LIGHTING_WRITES = ('effect', 'group_set', 'group_start', 'group_stop',
                   'identify', 'calibration', 'channel_set', 'reactive_set', 'audio_set')


class LightServer(HTTPServer):
    # POSIX permits restarting after TIME_WAIT, but not a second listener.
    # On Windows, REUSEADDR can permit competing listeners; explicitly forbid it.
    allow_reuse_address = EXCLUSIVE_ADDR is None
    allow_reuse_port = False

    def __init__(self, port, controller, sensors, openrgb_port, openrgb_native_port, usb_flash, ota_send, updates,
                 profiles_path=None, lan=None, auto_discovery=None):
        self.rgb = RgbOwner(None, openrgb_native_port)
        self.updates = None  # Only a successfully bound server owns the update workers.
        self.reactive_sensors = lambda: []
        self.lighting_inputs = LightingInputs(lambda: self.reactive_sensors())
        self.lan = None
        super().__init__((HOST, port), LightHandler)
        if openrgb_port is not None:
            try:
                self.rgb = RgbOwner(OpenRgbBridge(openrgb_port), openrgb_native_port)
            except OSError as exc:
                self.server_close()
                raise OSError(f"OpenRGB could not bind 127.0.0.1:{openrgb_port}/UDP: {exc}") from exc
        self.authority = f"{HOST}:{self.server_port}"
        self.origin = f"http://{self.authority}"
        self.controller = LightSerial(connection_settings=settings_path()) if controller is None else controller
        self._auto_discovery = controller is None if auto_discovery is None else auto_discovery
        connection_path = self.controller.connection_settings_path
        self.lan = LightLan(connection_settings=connection_path.with_name('lan-connection.json')
                            if connection_path is not None else None) if lan is None else lan
        self.lan.set_auto_connect(self.controller.automatic_connection_policy()['enabled'])
        self.sensors = sensors
        self.updates = updates
        self.profiles = profiles.ProfileBank(profiles_path if profiles_path is not None
                                             else settings_path().with_name('argb-profiles.json'))
        self.windows_host: WindowsHost | None = None
        self.history: SensorHistory | None = None
        self.usb_flash = usb_flash
        self.ota_send = ota_send
        self._rgb_update_paused = False

    @property
    def openrgb(self):
        return self.rgb.bridge

    def server_bind(self):
        if EXCLUSIVE_ADDR is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, EXCLUSIVE_ADDR, 1)
        super().server_bind()

    def server_close(self):
        self.lighting_inputs.reset()
        if self.lan is not None:
            self.lan.close()
        if self.updates is not None:
            self.updates.close()
        self.stop_rgb()
        if self.rgb.bridge is not None:
            self.rgb.bridge.close()
            self.rgb.bridge = None
        super().server_close()

    def tray_state(self):
        if self.updates is not None and self.updates.restart_busy():
            return 'Windows update in progress'
        return (self.lan.tray_state() if self.lan is not None else None) or self.controller.tray_state()

    def stop_rgb(self, *, keep_e131=False):
        self.rgb.stop(keep_e131=keep_e131)

    def pause_rgb_for_update(self):
        self.lighting_inputs.reset()
        self.stop_rgb(keep_e131=True)
        self._rgb_update_paused = True

    def service_actions(self):
        if self.updates is not None:
            self.updates.service(self)
            self.updates.observe(self.controller)
            if self.updates.restart_busy():
                if self.lan is not None and self.lan.reserved:
                    self.lan.disconnect()
                self.lighting_inputs.reset()
                self.stop_rgb(keep_e131=True)
                return
        if self._rgb_update_paused:
            self.lighting_inputs.reset()
            self.stop_rgb(keep_e131=True)
            self._rgb_update_paused = self.controller.firmware_active()
            return
        if self.lan is not None:
            self.lan.service()
        if not self.lan.reserved and self.controller.service_auto_connect():
            self.lighting_inputs.reset()
            self.stop_rgb(keep_e131=True)
            return
        if (self._auto_discovery and not self.lan.reserved
                and self.controller.automatic_connection_policy()['lan_allowed']):
            self.lan.service_auto_connect()
        self.controller.service_heartbeat()
        self.lighting_inputs.poll(self.controller)
        self.rgb.poll(self.controller)


def create_server(controller=None, sensors=None, *, port=PORT, openrgb_port=None, openrgb_native_port=None,
                  usb_flash=firmware.flash_app, ota_send=firmware.send_ota, updates: Updates | None = None,
                  profiles_path=None, lan=None, auto_discovery=None):
    return LightServer(port, controller, sensors, openrgb_port, openrgb_native_port, usb_flash, ota_send, updates,
                       profiles_path, lan, auto_discovery)


class LightHandler(BaseHTTPRequestHandler):
    @property
    def light(self) -> LightServer:
        return cast(LightServer, self.server)

    def setup(self):
        self.request.settimeout(3.0)
        super().setup()

    def log_message(self, format, *args):
        # Periodic state polling should not flood the foreground terminal.
        pass

    def _send(self, status, content_type, body, *, extra_headers=(), filename=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if filename is not None:
            self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        for name, value in extra_headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass

    def _json(self, status, data):
        self._send(status, "application/json; charset=utf-8",
                   json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"))

    def _error(self, status, message):
        self._json(status, {"error": message})

    def _allowed(self, *, write=False):
        hosts = self.headers.get_all("Host")
        origins = self.headers.get_all("Origin")
        if (hosts != [self.light.authority] or
                ((write or origins is not None) and origins != [self.light.origin])):
            self._error(403, "Use the exact local Light address and same-origin requests.")
            return False
        return True

    def _check_usb_session(self, *, required=False):
        sessions = self.headers.get_all("X-Light-USB-Session", [])
        if sessions or required:
            if len(sessions) != 1 or not re.fullmatch(r"[0-9a-f]{32}", sessions[0]):
                raise RequestError("Invalid USB connection session.")
            # HTTP operations and automatic opens run on the same server thread.
            self.light.controller.require_usb_session(sessions[0])
            return sessions[0]

    def do_GET(self):
        if not self._allowed():
            return
        if self.path == '/api/windows-host':
            self._json(200, self.light.windows_host.snapshot() if self.light.windows_host else {'supported': False})
            return
        if self.path in ('/api/sensor-history', '/api/sensor-history.csv'):
            history = self.light.history
            try:
                if self.path.endswith('.csv'):
                    if history is None:
                        raise OSError('Local sensor history is unavailable.')
                    data, truncated = history.csv()
                    filename = 'fanargb-sensors-partial.csv' if truncated else 'fanargb-sensors.csv'
                    self._send(200, 'text/csv; charset=utf-8', data, extra_headers=(
                        ('Content-Disposition', f'attachment; filename="{filename}"'),))
                else:
                    self._json(200, history.graph() if history else {'supported': False})
            except OSError as exc:
                self._error(503, str(exc))
            return
        if self.path == "/api/pc-sensors":
            self._json(200, self._sensor_state())
            return
        if self.path in ('/api/diagnostics/export', '/api/diagnostics/support.zip'):
            if (self.headers.get_all('Content-Length', []) not in ([], ['0'])
                    or self.headers.get_all('Transfer-Encoding')):
                self._error(400, 'Diagnostics downloads do not accept a request body.')
                return
            report = self.light.controller.diagnostics_report()
            if self.path.endswith('.zip'):
                self._send(200, 'application/zip', support_zip(report), filename='fanargb-light-support.zip')
            else:
                body = (json.dumps(report, indent=2, allow_nan=False) + '\n').encode('utf-8')
                self._send(200, 'application/json; charset=utf-8', body, filename='fanargb-light-diagnostics.json')
            return
        if self.path == "/api/state":
            state = self.light.controller.state()
            if self.light.lan is not None:
                state['lan'] = self.light.lan.state()
                lan_auto = state['lan']['auto_connect']
                state['auto_connect']['remembered'] |= lan_auto['remembered']
                state['auto_connect']['ambiguous'] |= lan_auto['ambiguous']
                if state['lan']['reserved']:
                    state['auto_connect']['armed'] = lan_auto['armed']
            state['rgb'] = {**self.light.rgb.snapshot(state['session']), 'studio_modes': STUDIO_MODES}
            state.update(self.light.profiles.index())
            state.update(self._sensor_state())
            if self.light.windows_host is not None:
                state['windows_host'] = self.light.windows_host.snapshot()
            if self.light.history is not None:
                state['sensor_history'] = True
            if self.light.updates is not None:
                state['updates'] = self.light.updates.snapshot()
            self._json(200, state)
            return
        if self.path in USB_READS and self.light.updates is not None and self.light.updates.restart_busy():
            self._error(409, 'Windows update is preparing or restarting Light.')
            return
        if self.path in FIRMWARE_READS:
            try:
                self._check_usb_session(required=True)
                controller = self.light.controller
                read = controller.firmware_version if self.path.endswith('/version') else controller.firmware_compatibility
                self._json(200, read())
            except RequestError as exc:
                self._error(exc.status, str(exc))
            return
        if self.path == "/api/layout":
            try:
                self._check_usb_session()
                self._json(200, self.light.controller.layout())
            except RequestError as exc:
                self._error(exc.status, str(exc))
            return
        if self.path == "/api/gpio":
            try:
                self._check_usb_session()
                self._json(200, self.light.controller.gpio())
            except RequestError as exc:
                self._error(exc.status, str(exc))
            return
        if self.path == "/api/lighting/diagnostics":
            try:
                sessions = self.headers.get_all("X-Light-USB-Session", [])
                if len(sessions) != 1 or not re.fullmatch(r"[0-9a-f]{32}", sessions[0]):
                    raise RequestError("Supply the current USB connection session.")
                if (self.headers.get_all("Content-Length", []) not in ([], ["0"])
                        or self.headers.get_all("Transfer-Encoding")):
                    raise RequestError("Lighting diagnostics do not accept a request body.")
                self._json(200, self.light.controller.lighting_diagnostics(sessions[0]))
            except RequestError as exc:
                self._error(exc.status, str(exc))
            return
        asset = ASSETS.get(self.path)
        if asset is None:
            self._error(404, "Not found.")
            return
        name, content_type = asset
        try:
            body = (STATIC / name).read_bytes()
        except OSError:
            self._error(404, "Light browser asset not found.")
            return
        self._send(200, content_type, body)

    def _sensor_state(self):
        sensors = self.light.sensors
        if isinstance(sensors, LightSensors):
            rows, error, status = sensors.readback()
            return dict(sensors=rows, sensor_error=error, pc_sensors=status)
        rows, error = sensors() if sensors else ([], None)
        return dict(sensors=rows, sensor_error=error)

    def _content_length(self, ceiling):
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get_all("Transfer-Encoding") or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,10}", lengths[0]):
            raise RequestError("Expected a single, valid Content-Length.")
        length = int(lengths[0])
        if length > ceiling:
            raise RequestError("Request body is too large.", 413)
        return length

    def _read_body(self):
        if (len(self.headers.get_all("Content-Type", [])) != 1 or
                self.headers.get_content_type() != "application/json"):
            raise RequestError("Expected an application/json body.", 415)
        length = self._content_length(BODY_LIMITS.get(self.path, MAX_BODY))
        try:
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError("Incomplete request")
            body = parse_json(raw.decode("utf-8"))
        except (ValueError, TimeoutError, RecursionError) as exc:
            raise RequestError("Expected a valid JSON object.") from exc
        if not isinstance(body, dict) or (body.keys() != POST_FIELDS[self.path] and
                not (self.path == '/api/wifi/read' and body.keys() == {'session'})):
            raise RequestError("Unexpected request fields.")
        return body

    def _firmware_update(self, *, ota, local):
        if self.headers.get_all("Content-Type") != ["application/octet-stream"] or self.headers.get_all("Content-Encoding"):
            raise RequestError("Expected an unencoded application/octet-stream app BIN.", 415)
        hashes = self.headers.get_all("X-Light-Image-SHA256", [])
        offers = self.headers.get_all("X-Light-USB-Confirm", [])
        if len(hashes) != 1 or not firmware.SHA256.fullmatch(hashes[0]):
            raise RequestError("Expected the trusted application SHA-256.")
        if len(offers) != 1 or not re.fullmatch(r"[1-9][0-9]{0,15}", offers[0]):
            raise RequestError("Explicit confirmation of a current C6 selection is required.")
        signature = publisher = None
        if local and any(self.headers.get_all(name) for name in ('X-Light-OTA-Signature', 'X-Light-OTA-Publisher')):
            raise RequestError('Local OTA does not accept publisher credentials.')
        if ota and not local:
            signatures = self.headers.get_all("X-Light-OTA-Signature", [])
            publishers = self.headers.get_all("X-Light-OTA-Publisher", [])
            if len(signatures) != 1 or len(publishers) != 1:
                raise RequestError("Expected a detached OTA signature and a trusted publisher public key.")
            signature, publisher = signatures[0], publishers[0]
        length = self._content_length(firmware.MAX_IMAGE)
        if length < 1024:
            raise RequestError("Expected a C6 Light application BIN.")
        deadline, raw = time.monotonic() + 8.0, bytearray()
        try:
            while len(raw) < length:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError
                self.request.settimeout(min(3.0, left))
                chunk = self.rfile.read1(min(65536, length - len(raw)))
                if not chunk:
                    raise RequestError("Incomplete application BIN upload.")
                raw.extend(chunk)
        except TimeoutError as exc:
            raise RequestError("Application BIN upload timed out.", 408) from exc
        finally:
            self.request.settimeout(3.0)
        try:
            image = firmware.inspect_image(bytes(raw), hashes[0])
            if ota and not local:
                firmware.verify_publisher(image, signature, publisher)
        except ValueError as exc:
            raise RequestError(str(exc)) from exc
        except ImportError as exc:
            raise RequestError("The local trusted-signature verifier is unavailable.", 503) from exc
        if ota:
            self.light.controller.start_ota_update(offers[0], image, signature, send=self.light.ota_send)
        else:
            self.light.controller.start_firmware_update(offers[0], image, flash=self.light.usb_flash)
        self.light.pause_rgb_for_update()
        self._json(202, {"ok": True})

    def do_POST(self):
        if not self._allowed(write=True):
            return
        local = self.path == "/api/firmware/ota/local"
        is_update = local or self.path in ("/api/firmware/usb", "/api/firmware/ota")
        if self.path not in POST_FIELDS and not is_update:
            self._error(404, "Not found.")
            return
        try:
            updates = self.light.updates
            if updates is not None and updates.restart_busy():
                raise RequestError('Windows update is preparing or restarting Light.', 409)
            if self.path.startswith('/api/lan/'):
                self._lan_action()
                return
            if (self.path == '/api/connect' and self.light.lan is not None
                    and self.light.lan.reserved):
                raise RequestError('Disconnect LAN before changing the USB connection.', 409)
            if self.path == '/api/windows-host':
                host = self.light.windows_host
                if host is None:
                    raise RequestError('Windows host operations are unavailable.', 503)
                body = self._read_body()
                try:
                    host.submit(body['action'], body['confirm'])
                except ValueError as exc:
                    raise RequestError(str(exc)) from exc
                except OSError as exc:
                    raise RequestError(str(exc), 409) from exc
                self._json(202, {'ok': True})
                return
            if self.path in ('/api/pc-sensors/interval', '/api/pc-sensors/retry'):
                body = self._read_body()
                sensors = self.light.sensors
                if not isinstance(sensors, LightSensors):
                    raise RequestError('PC sensor settings are unavailable.', 503)
                interval_update = self.path == '/api/pc-sensors/interval'
                try:
                    if interval_update:
                        sensors.set_interval(body['interval_ms'])
                    else:
                        sensors.retry()
                except ValueError as exc:
                    raise RequestError(str(exc)) from exc
                except OSError as exc:
                    message = ('Could not save the PC sensor interval.' if interval_update
                               else 'PC sensor sampler is unavailable.')
                    raise RequestError(message, 503) from exc
                self._json(200, {'ok': True})
                return
            if self.path in ('/api/receivers/read', '/api/receivers/set'):
                session = self._check_usb_session(required=True)
                result = self.light.controller.receivers(session, self.path.rsplit('/', 1)[1], self._read_body())
                self._json(200, result)
                return
            if self.path == '/api/diagnostics/console':
                sessions = self.headers.get_all('X-Light-USB-Session', [])
                if len(sessions) != 1 or not re.fullmatch(r'[0-9a-f]{32}', sessions[0]):
                    raise RequestError('Supply the current USB connection session.')
                result = self.light.controller.diagnostic_console(self._read_body()['operation'], sessions[0])
                self._json(200, result)
                return
            if self.path == '/api/diagnostics/command':
                session = self._check_usb_session(required=True)
                body = self._read_body()
                if body['confirm'] is not True:
                    raise RequestError('Confirm the USB command.')
                self.light.controller.validate_console_command(body['command'])
                self.light.controller.require_console_capability(session)
                self.light.lighting_inputs.reset()
                self.light.stop_rgb()
                result = self.light.controller.raw_console(body['command'], session)
                self._json(200, result)
                return
            if self.path == '/api/pc-power':
                session = self._check_usb_session(required=True)
                body = self._read_body()
                if body['confirm'] is not True:
                    raise RequestError('Explicit confirmation is required.')
                self._json(200, self.light.controller.pc_power_pulse(body['action'], session))
                return
            if self.path in ('/api/pc/state/read', '/api/pc/state/polarity'):
                session = self._check_usb_session(required=True)
                body = self._read_body()
                action = self.path.rsplit('/', 1)[1]
                values = (body['polarity'],) if action == 'polarity' else ()
                self._json(200, self.light.controller.pc_state(action, *values, session=session))
                return
            if self.path not in ("/api/connect", "/api/disconnect", "/api/auto-connect", "/api/releases/windows", "/api/argb/profiles"):
                self._check_usb_session(required=local or self.path in ('/api/lighting/inputs', '/api/rgb'))
            if is_update:
                self._firmware_update(ota=self.path != "/api/firmware/usb", local=local)
                return
            body = self._read_body()
            if self.path == "/api/connect":
                self.light.controller.connect(body["port"])
                self.light.lighting_inputs.reset()
                self.light.stop_rgb(keep_e131=True)
            elif self.path == "/api/disconnect":
                self.light.controller.disconnect()
                self.light.lighting_inputs.reset()
                self.light.stop_rgb(keep_e131=True)
            elif self.path == "/api/auto-connect":
                self.light.controller.set_auto_connect(body["enabled"])
                self.light.lan.set_auto_connect(body['enabled'])
            elif self.path == "/api/layout":
                self._json(200, self.light.controller.save_layout(body["revision"], body["layout"]))
                return
            elif self.path == "/api/lighting":
                from .lighting_effects import ACTIONS
                action = body['action']
                if action in LIGHTING_WRITES:
                    self.light.stop_rgb()
                session_bound = isinstance(action, str) and (action in ACTIONS or action == 'channel_set' and
                    isinstance(body['value'], dict) and 'led_counts' in body['value'])
                options = {'session': self.headers.get('X-Light-USB-Session')} if session_bound else {}
                result = self.light.controller.lighting(action, body['value'], **options)
                self._json(200, {"ok": True, "result": result})
                return
            elif self.path == "/api/argb/profiles":
                action, value = body['action'], body['value']
                profiles.validate(action, value)
                session = self._check_usb_session(required=True) if action in profiles.USB_ACTIONS else None
                if action == 'apply' and self.light.rgb.snapshot(session)['owner']:
                    raise RequestError('Спочатку зупиніть потік RGB. Профіль не змінює джерело підсвітки.', 409)
                self._json(200, self.light.profiles.operate(self.light.controller, action, value, session))
                return
            elif self.path == '/api/lighting/inputs':
                result = self.light.lighting_inputs.apply(self.light.controller, self.headers['X-Light-USB-Session'],
                                                          body['action'], body['value'])
                self._json(200, {'ok': True, 'result': result})
                return
            elif self.path == '/api/rgb':
                self._json(200, self.light.rgb.select(self.light.controller, **body))
                return
            elif self.path.startswith('/api/releases/'):
                if updates is None:
                    raise RequestError('Release checks are unavailable.', 503)
                if self.path == '/api/releases/check':
                    updates.check_now(body['component'])
                    self._json(202, {'ok': True})
                    return
                if self.path == '/api/releases/firmware/inspect':
                    self._json(200, updates.inspect(self.light.controller, body['method']))
                    return
                if self.path == '/api/releases/windows':
                    updates.install(self.light.controller, body['version'], body['digest'])
                else:
                    updates.apply(self.light, body['token'])
                self._json(202, {'ok': True})
                return
            elif self.path == "/api/firmware/inspect":
                self._json(200, self.light.controller.inspect_firmware())
                return
            elif self.path == "/api/firmware/version":
                self._json(200, self.light.controller.firmware_version())
                return
            elif self.path == "/api/gpio" or self.path.startswith("/api/gpio/"):
                action = self.path.removeprefix("/api/gpio/") if self.path != "/api/gpio" else "save"
                if action in ('reboot', 'count'):
                    self.light.stop_rgb()
                result = self.light.controller.gpio(action, body)
                if action == 'reboot':
                    self.light.lighting_inputs.reset()
                self._json(200, result)
                return
            elif self.path.startswith(('/api/wifi/', '/api/mqtt/')):
                _, _, section, action = self.path.split('/')
                self._json(200, self.light.controller.network_settings(section, action, body))
                return
            else:
                self.light.stop_rgb()
                self.light.controller.apply(body["channel"], body["kind"], body["value"])
        except RequestError as exc:
            self._error(exc.status, str(exc))
            return
        self._json(200, {"ok": True})

    def _lan_action(self):
        lan = self.light.lan
        if lan is None:
            raise RequestError('LAN is unavailable.', 503)
        body = self._read_body()
        status = 200
        if self.path == '/api/lan/discover':
            lan.discover()
            status = 202
        elif self.path == '/api/lan/connect':
            selection = lan.validate_selection(**body)
            self.light.controller.pause_usb_for_lan()
            lan.connect(selection)
            status = 202
        elif self.path == '/api/lan/disconnect':
            if lan.reserved:
                self.light.controller.pause_usb_for_lan()
            lan.disconnect()
        elif self.path == '/api/lan/argb':
            lan.apply(**body)
        elif self.path in ('/api/lan/lighting', '/api/lan/gpio'):
            run = lan.lighting if self.path == '/api/lan/lighting' else lan.gpio
            self._json(status, {'ok': True, 'result': run(**body)})
            return
        else:
            raise AssertionError('Unknown LAN route')
        self._json(status, {'ok': True})

    def do_OPTIONS(self):
        self._error(405, "Method not allowed.")
