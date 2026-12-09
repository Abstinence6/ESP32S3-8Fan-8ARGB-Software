"""The fixed, same-origin loopback HTTP surface for Light."""
from __future__ import annotations

import json
from collections import deque
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import re
import socket
import sys
import time
from threading import Lock
from typing import cast

from ..openrgb_native import PORT as SDK_PORT
from ..sacn_bridge import SACN_PORT
from . import firmware_update as firmware
from . import profiles
from .connection import settings_path
from .games import GameIntegration
from .history import SensorHistory
from .lan import LightLan
from .diagnostics import support_zip
from .layout import parse_json
from .lighting_inputs import LightingInputs
from .openrgb import OpenRgbBridge
from .rgb import MODES as STUDIO_MODES, RgbOwner
from .rgb_settings import RgbSettings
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
    "/games.js": ("games.js", "text/javascript; charset=utf-8"),
    "/presence.js": ("presence.js", "text/javascript; charset=utf-8"),
    "/spatial3d.js": ("spatial3d.js", "text/javascript; charset=utf-8"),
    "/fanargb-light.png": ("fanargb-light.png", "image/png"),
    "/favicon.ico": ("favicon.ico", "image/x-icon"),
}
POST_FIELDS = {
    '/api/games': {'action', 'channels', 'brightness', 'confirm'},
    '/api/games/config': {'confirm'},
    '/api/pairing/read': set(),
    '/api/pairing/install': {'confirm'},
    '/api/pc/presence/read': set(),
    '/api/pc/presence/set': {'policy', 'confirm'},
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
    "/api/rgb/settings": {"sdk", "e131", "confirm"},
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
                   'identify', 'calibration', 'channel_set', 'reactive_set', 'audio_set', 'spatial_set')


class LightServer(HTTPServer):
    # POSIX permits restarting after TIME_WAIT, but not a second listener.
    # On Windows, REUSEADDR can permit competing listeners; explicitly forbid it.
    allow_reuse_address = EXCLUSIVE_ADDR is None
    allow_reuse_port = False

    def __init__(self, port, controller, sensors, openrgb_port, openrgb_native_port, usb_flash, ota_send, updates,
                 profiles_path=None, lan=None, auto_discovery=None, rgb_settings_path=None):
        if rgb_settings_path is None and controller is None:
            rgb_settings_path = settings_path().with_name('rgb-settings.json')
        self.rgb_settings = RgbSettings(rgb_settings_path, sdk=openrgb_native_port is not None,
                                        e131=openrgb_port is not None)
        self._rgb_sdk_port = SDK_PORT if openrgb_native_port is None else openrgb_native_port
        self._rgb_e131_port = SACN_PORT if openrgb_port is None else openrgb_port
        self.rgb = RgbOwner(None, self._rgb_sdk_port if self.rgb_settings.sdk else None,
                            e131_port=self._rgb_e131_port if self.rgb_settings.e131 else None)
        self.updates = None  # Only a successfully bound server owns the update workers.
        self.reactive_sensors = lambda: []
        self.lighting_inputs = LightingInputs(lambda: self.reactive_sensors())
        self.lan = None
        self.games = None
        self._host_lock = Lock()
        self._host_queue = deque(maxlen=8)
        self._host_status = dict(state='AWAKE', event='process_start', source='application')
        super().__init__((HOST, port), LightHandler)
        if openrgb_port is not None and not self.rgb_settings.saved and not self.rgb_settings.error:
            try:
                self.rgb.bridge = OpenRgbBridge(openrgb_port)
                self.rgb.owner = 'e131'  # Preserve the legacy launch flag until an explicit GUI save.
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
        self.games = GameIntegration(settings_path().with_name('game-gsi.json'))
        self.rgb.game = self.games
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
        if self.games is not None:
            self.games.close()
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

    def configure_rgb(self, sdk, e131):
        try:
            # Commit preferences before touching any active listener or source.
            self.rgb_settings.save(sdk, e131)
        except ValueError as exc:
            raise RequestError(str(exc)) from exc
        except OSError as exc:
            raise RequestError('Не вдалося зберегти дозволи OpenRGB.', 503) from exc
        if (self.rgb.owner == 'sdk' and not sdk) or (self.rgb.owner == 'e131' and not e131):
            self.stop_rgb()
        if not e131 and self.rgb.bridge is not None:
            bridge, self.rgb.bridge = self.rgb.bridge, None
            bridge.close()
        self.rgb.native_port = self._rgb_sdk_port if sdk else None
        self.rgb.e131_port = self._rgb_e131_port if e131 else None
        return self.rgb_settings.snapshot()

    def pause_rgb_for_update(self):
        self.lighting_inputs.reset()
        self.stop_rgb(keep_e131=True)
        self._rgb_update_paused = True

    def device_controller(self):
        if self.lan is not None and self.lan._managed() and self.lan._session is not None:
            return self.lan.device(self.lan._session)
        return self.controller

    def queue_host_event(self, state, flags):
        from .presence import HOST_STATES
        if not isinstance(state, str) or state not in HOST_STATES or not isinstance(flags, dict):
            return
        with self._host_lock:
            self._host_queue.append((state, {'event': str(flags.get('event', 'unknown'))[:64],
                                           'source': str(flags.get('source', 'application'))[:32]}))

    def _drain_host_events(self):
        with self._host_lock:
            events = tuple(self._host_queue)
            self._host_queue.clear()
        for state, flags in events:
            self._host_status = dict(state=state, **flags)
            self.controller.observe_host(state)
            if self.lan is not None:
                self.lan.observe_host(state)

    def service_actions(self):
        self._drain_host_events()
        if self.lan is not None:
            self.lan.service()
        if self.updates is not None:
            self.updates.service(self)
            self.updates.observe(self.device_controller())
            if self.updates.restart_busy():
                if self.lan is not None and self.lan.reserved:
                    self.lan.disconnect()
                self.lighting_inputs.reset()
                self.stop_rgb(keep_e131=True)
                return
        if self._rgb_update_paused:
            self.lighting_inputs.reset()
            self.stop_rgb(keep_e131=True)
            self._rgb_update_paused = self.controller.firmware_active() or self.lan._firmware['active']
            return
        if not self.lan.reserved and self.controller.service_auto_connect():
            self.lighting_inputs.reset()
            self.stop_rgb(keep_e131=True)
            return
        if (self._auto_discovery and not self.lan.reserved
                and self.controller.automatic_connection_policy()['lan_allowed']):
            self.lan.service_auto_connect()
        self.controller.service_heartbeat()
        controller = self.device_controller()
        self.lighting_inputs.poll(controller)
        self.rgb.poll(controller)


def create_server(controller=None, sensors=None, *, port=PORT, openrgb_port=None, openrgb_native_port=None,
                  usb_flash=firmware.flash_app, ota_send=firmware.send_ota, updates: Updates | None = None,
                  profiles_path=None, lan=None, auto_discovery=None, rgb_settings_path=None):
    return LightServer(port, controller, sensors, openrgb_port, openrgb_native_port, usb_flash, ota_send, updates,
                       profiles_path, lan, auto_discovery, rgb_settings_path)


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
        if self.headers.get_all('X-Light-LAN-Session'):
            raise RequestError('This USB action cannot use a LAN session header.')
        sessions = self.headers.get_all("X-Light-USB-Session", [])
        if sessions or required:
            if len(sessions) != 1 or not re.fullmatch(r"[0-9a-f]{32}", sessions[0]):
                raise RequestError("Invalid USB connection session.")
            # HTTP operations and automatic opens run on the same server thread.
            self.light.controller.require_usb_session(sessions[0])
            return sessions[0]

    def _request_device(self, *, required=False):
        sessions = self.headers.get_all('X-Light-LAN-Session', [])
        if sessions:
            if (self.headers.get_all('X-Light-USB-Session') or len(sessions) != 1
                    or not re.fullmatch(r'[0-9a-f]{32}', sessions[0])):
                raise RequestError('Supply exactly one current device session for one transport.')
            return self.light.lan.device(sessions[0]), sessions[0]
        return self.light.controller, self._check_usb_session(required=required)

    def do_GET(self):
        if not self._allowed():
            return
        if self.path == '/api/rgb/settings':
            self._json(200, self.light.rgb_settings.snapshot())
            return
        if self.path == '/api/games':
            self._json(200, self.light.games.snapshot())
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
                if (not state['firmware'].get('active') and state['lan']['firmware']['phase'] != 'idle'
                        and (state['lan']['reserved'] or not state['connected'])):
                    state['firmware'] = state['lan']['firmware']
                lan_auto = state['lan']['auto_connect']
                state['auto_connect']['remembered'] |= lan_auto['remembered']
                state['auto_connect']['ambiguous'] |= lan_auto['ambiguous']
                if state['lan']['reserved']:
                    state['auto_connect']['armed'] = lan_auto['armed']
            device_session = state.get('lan', {}).get('session') or state['session']
            state['rgb'] = {**self.light.rgb.snapshot(device_session), 'studio_modes': STUDIO_MODES,
                            'permissions': self.light.rgb_settings.snapshot()}
            state['games'] = self.light.games.snapshot()
            state['host_lifecycle'] = self.light._host_status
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
                controller, _ = self._request_device(required=True)
                read = controller.firmware_version if self.path.endswith('/version') else controller.firmware_compatibility
                self._json(200, read())
            except RequestError as exc:
                self._error(exc.status, str(exc))
            return
        if self.path == "/api/layout":
            try:
                controller, _ = self._request_device()
                self._json(200, controller.layout())
            except RequestError as exc:
                self._error(exc.status, str(exc))
            return
        if self.path == "/api/gpio":
            try:
                controller, _ = self._request_device()
                self._json(200, controller.gpio())
            except RequestError as exc:
                self._error(exc.status, str(exc))
            return
        if self.path == "/api/lighting/diagnostics":
            try:
                controller, session = self._request_device(required=True)
                if (self.headers.get_all("Content-Length", []) not in ([], ["0"])
                        or self.headers.get_all("Transfer-Encoding")):
                    raise RequestError("Lighting diagnostics do not accept a request body.")
                self._json(200, controller.lighting_diagnostics(session))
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
        optional = {'game', 'port'} if self.path in ('/api/games', '/api/games/config') else set()
        if not isinstance(body, dict) or (not (POST_FIELDS[self.path] <= body.keys()
                and not body.keys() - POST_FIELDS[self.path] - optional)
                and not (self.path == '/api/wifi/read' and body.keys() == {'session'})):
            raise RequestError("Unexpected request fields.")
        return body

    def _firmware_update(self, controller, *, ota, local):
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
            controller.start_ota_update(offers[0], image, signature, send=self.light.ota_send)
        else:
            controller.start_firmware_update(offers[0], image, flash=self.light.usb_flash)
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
            if self.path == '/api/rgb/settings':
                body = self._read_body()
                if body['confirm'] is not True:
                    raise RequestError('Підтвердіть зміну дозволів OpenRGB.')
                self._json(200, self.light.configure_rgb(body['sdk'], body['e131']))
                return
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
            if self.path == '/api/games/config':
                body = self._read_body()
                if body['confirm'] is not True:
                    raise RequestError('Confirm the game configuration download.')
                try:
                    self._json(200, self.light.games.export_config(game=body.get('game', 'cs2'), port=body.get('port')))
                except ValueError as exc:
                    raise RequestError(str(exc)) from exc
                except OSError as exc:
                    raise RequestError('Could not prepare the local game configuration.', 503) from exc
                return
            if self.path == '/api/games':
                body = self._read_body()
                if body['confirm'] is not True or body['action'] not in ('start', 'stop'):
                    raise RequestError('Confirm a game lighting start or stop.')
                controller, _ = self._request_device(required=True)
                if body['action'] == 'start':
                    self.light.rgb.start_game(controller, body['channels'], body['brightness'],
                                               game=body.get('game', 'cs2'), port=body.get('port'))
                else:
                    self.light.rgb.validate_game(body['channels'], body['brightness'])
                    if self.light.rgb.owner == 'game':
                        self.light.stop_rgb()
                    else:
                        self.light.games.stop()
                self._json(200, {'ok': True, 'games': self.light.games.snapshot()})
                return
            if self.path in ('/api/pairing/read', '/api/pairing/install'):
                session = self._check_usb_session(required=True)
                body = self._read_body()
                action = self.path.rsplit('/', 1)[1]
                if action == 'install' and body['confirm'] is not True:
                    raise RequestError('Confirm pairing this PC with the connected controller.')
                self._json(200, self.light.controller.lan_pairing(action, self.light.lan._pairings, session=session))
                return
            if self.path in ('/api/pc/presence/read', '/api/pc/presence/set'):
                controller, session = self._request_device(required=True)
                body = self._read_body()
                action = self.path.rsplit('/', 1)[1]
                if action == 'set' and body['confirm'] is not True:
                    raise RequestError('Confirm the PC presence policy.')
                self._json(200, controller.presence(action, body.get('policy'), session=session))
                return
            if self.path in ('/api/receivers/read', '/api/receivers/set'):
                controller, session = self._request_device(required=True)
                result = controller.receivers(session, self.path.rsplit('/', 1)[1], self._read_body())
                self._json(200, result)
                return
            if self.path == '/api/diagnostics/console':
                controller, session = self._request_device(required=True)
                result = controller.diagnostic_console(self._read_body()['operation'], session)
                self._json(200, result)
                return
            if self.path == '/api/diagnostics/command':
                controller, session = self._request_device(required=True)
                body = self._read_body()
                if body['confirm'] is not True:
                    raise RequestError('Confirm the device command.')
                controller.validate_console_command(body['command'])
                controller.require_console_capability(session)
                self.light.lighting_inputs.reset()
                self.light.stop_rgb()
                result = controller.raw_console(body['command'], session)
                self._json(200, result)
                return
            if self.path == '/api/pc-power':
                controller, session = self._request_device(required=True)
                body = self._read_body()
                if body['confirm'] is not True:
                    raise RequestError('Explicit confirmation is required.')
                self._json(200, controller.pc_power_pulse(body['action'], session))
                return
            if self.path in ('/api/pc/state/read', '/api/pc/state/polarity'):
                controller, session = self._request_device(required=True)
                body = self._read_body()
                action = self.path.rsplit('/', 1)[1]
                values = (body['polarity'],) if action == 'polarity' else ()
                self._json(200, controller.pc_state(action, *values, session=session))
                return
            controller, session = self.light.controller, None
            if self.path not in ("/api/connect", "/api/disconnect", "/api/auto-connect", "/api/releases/windows", "/api/argb/profiles"):
                controller, session = self._request_device(required=local or self.path in ('/api/lighting/inputs', '/api/rgb'))
            if is_update:
                self._firmware_update(controller, ota=self.path != "/api/firmware/usb", local=local)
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
                self._json(200, controller.save_layout(body["revision"], body["layout"]))
                return
            elif self.path == "/api/lighting":
                from . import lighting, lighting_effects
                ACTIONS = lighting_effects.ACTIONS
                action = body['action']
                if not isinstance(action, str):
                    raise RequestError('Expected a typed lighting action.')
                handler = lighting_effects if action in ACTIONS else lighting
                handler.validate(action, body['value'])
                session_bound = action in ACTIONS or (action == 'channel_set' and 'led_counts' in body['value'])
                if session_bound and session is None:
                    controller, session = self._request_device(required=True)
                if action in LIGHTING_WRITES:
                    self.light.stop_rgb()
                options = {'session': session} if session_bound else {}
                result = controller.lighting(action, body['value'], **options)
                self._json(200, {"ok": True, "result": result})
                return
            elif self.path == "/api/argb/profiles":
                action, value = body['action'], body['value']
                profiles.validate(action, value)
                if action in profiles.USB_ACTIONS:
                    controller, session = self._request_device(required=True)
                if action == 'apply' and self.light.rgb.snapshot(session)['owner']:
                    raise RequestError('Спочатку зупиніть потік RGB. Профіль не змінює джерело підсвітки.', 409)
                self._json(200, self.light.profiles.operate(controller, action, value, session,
                                                           inputs=self.light.lighting_inputs))
                return
            elif self.path == '/api/lighting/inputs':
                result = self.light.lighting_inputs.apply(controller, session,
                                                          body['action'], body['value'])
                self._json(200, {'ok': True, 'result': result})
                return
            elif self.path == '/api/rgb':
                self._json(200, self.light.rgb.select(controller, **body))
                return
            elif self.path.startswith('/api/releases/'):
                if updates is None:
                    raise RequestError('Release checks are unavailable.', 503)
                if self.path == '/api/releases/check':
                    updates.check_now(body['component'])
                    self._json(202, {'ok': True})
                    return
                if self.path == '/api/releases/firmware/inspect':
                    self._json(200, updates.inspect(controller, body['method']))
                    return
                if self.path == '/api/releases/windows':
                    if self.light.lan._firmware['active']:
                        raise RequestError('LAN firmware maintenance is active.', 409)
                    updates.install(self.light.controller, body['version'], body['digest'])
                else:
                    updates.apply(self.light, body['token'])
                self._json(202, {'ok': True})
                return
            elif self.path == "/api/firmware/inspect":
                self._json(200, controller.inspect_firmware())
                return
            elif self.path == "/api/firmware/version":
                self._json(200, controller.firmware_version())
                return
            elif self.path == "/api/gpio" or self.path.startswith("/api/gpio/"):
                action = self.path.removeprefix("/api/gpio/") if self.path != "/api/gpio" else "save"
                from .lan_device import LanDevice
                LanDevice.validate_gpio(action, body)
                if action in ('reboot', 'count'):
                    self.light.stop_rgb()
                result = controller.gpio(action, body)
                if action == 'reboot':
                    self.light.lighting_inputs.reset()
                self._json(200, result)
                return
            elif self.path.startswith(('/api/wifi/', '/api/mqtt/')):
                _, _, section, action = self.path.split('/')
                self._json(200, controller.network_settings(section, action, body))
                return
            else:
                from .transport import _validate_action
                _validate_action(body["channel"], body["kind"], body["value"])
                self.light.stop_rgb()
                controller.apply(body["channel"], body["kind"], body["value"])
        except RequestError as exc:
            report = getattr(exc, 'profile_apply', None) if self.path == '/api/argb/profiles' else None
            if isinstance(report, dict):
                self._json(exc.status, {'error': str(exc), 'profile_apply': report})
            else:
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
            if lan._firmware['active']:
                raise RequestError('Firmware maintenance owns this LAN connection.', 409)
            if lan.reserved:
                self.light.controller.pause_usb_for_lan()
            lan.disconnect()
        elif self.path == '/api/lan/argb':
            from .transport import _validate_action
            lan._session_wire(body['session'])
            _validate_action(body['channel'], body['kind'], body['value'])
            self.light.stop_rgb()
            lan.apply(**body)
        elif self.path in ('/api/lan/lighting', '/api/lan/gpio'):
            lan._session_wire(body['session'], advanced=True)
            action, value = body['action'], body['value']
            if self.path == '/api/lan/gpio':
                from .lan_device import LanDevice
                LanDevice.validate_gpio(action, value)
            else:
                from . import lighting, lighting_effects
                if not isinstance(action, str):
                    raise RequestError('Expected a typed lighting action.')
                (lighting_effects if action in lighting_effects.ACTIONS else lighting).validate(action, value)
            if (self.path == '/api/lan/lighting' and action in LIGHTING_WRITES or
                    self.path == '/api/lan/gpio' and action in ('count', 'reboot')):
                self.light.stop_rgb()
            run = lan.lighting if self.path == '/api/lan/lighting' else lan.gpio
            self._json(status, {'ok': True, 'result': run(**body)})
            return
        else:
            raise AssertionError('Unknown LAN route')
        self._json(status, {'ok': True})

    def do_OPTIONS(self):
        self._error(405, "Method not allowed.")
