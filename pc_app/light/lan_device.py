"""Session-bound typed device operations on an authenticated C6 LAN owner.

The owner still drives every socket operation on the HTTP service thread. This
adapter reuses the USB validators and readbacks without impersonating a USB
connection or transferring a token between transports.
"""
from __future__ import annotations

import re
from secrets import token_hex
import socket
import struct
import time
import zlib

from . import gpio, layout, lighting, lighting_effects, network, pc_state, profiles
from .transport import LightSerial, RequestError, _diagnostic_version, _read_status_led


class LanDevice:
    is_lan = True

    def __init__(self, owner, session):
        self.owner, self.session = owner, session

    def require_usb_session(self, session):
        # Compatibility with the existing host-input/RGB owner protocol.
        # HTTP always uses X-Light-LAN-Session for this adapter.
        if session != self.session:
            raise RequestError('LAN connection session changed.', 409)
        self.owner._managed_wire(session)

    def _run(self, operation):
        wire = self.owner._managed_wire(self.session)
        try:
            return operation(wire)
        except OSError as exc:
            self.owner._lost()
            raise RequestError('Secure LAN readback was lost; the operation is unconfirmed. Reconnect before continuing.', 503) from exc

    def lighting(self, action, values, *, session=None):
        if not isinstance(action, str):
            raise RequestError('Expected a typed lighting action.')
        if session is not None:
            self.require_usb_session(session)
        handler = lighting_effects if action in lighting_effects.ACTIONS else lighting
        handler.validate(action, values)
        return self._run(lambda wire: handler.run(wire, action, values))

    def apply(self, channel, kind, value):
        self.require_usb_session(self.session)
        return self.owner.apply(self.session, channel, kind, value)

    def usb_rgb_session(self):
        return self.session if self.owner._session == self.session and self.owner._managed() else None

    def usb_rgb_layout(self):
        def run(wire):
            lighting_effects.c6_capability(wire, 'NET_RX')
            state = network.receiver_readback(wire)
            if not state['rgb']['enabled']:
                raise RequestError('Enable the direct RGB receiver before starting LAN host streaming.', 409)
            return self.session, tuple(wire._led_counts())
        return self._run(run)

    def _claim_rgb(self, wire, mask):
        if self.owner._rgb_mask != mask:
            lighting._send(wire, f'RGBSTREAM CLAIM {mask}', 'OK RGBSTREAM')
        from .transport import _wire_fields
        try:
            fields = _wire_fields(wire._record('RGBSTREAM?', 'RGBSTREAM '))
        except ValueError as exc:
            raise OSError('Invalid LAN RGB stream ownership readback.') from exc
        if fields != {'MASK': str(mask), 'OWNED': '1'}:
            raise RequestError('Controller did not confirm the LAN RGB stream lease.', 409)
        self.owner._rgb_mask = mask

    def release_rgb_stream(self):
        mask = self.owner._rgb_mask
        if self.owner._session != self.session or not mask:
            return

        def run(wire):
            lighting._send(wire, f'RGBSTREAM RELEASE {mask}', 'OK RGBSTREAM')
            if wire._record('RGBSTREAM?', 'RGBSTREAM ') != 'RGBSTREAM MASK=0 OWNED=0':
                raise RequestError('Controller did not confirm the LAN RGB stream release.', 409)
            self.owner._rgb_mask = 0
        return self._run(run)

    def stream_rgb(self, frames, *, session=None, layout=None):
        if session is not None:
            self.require_usb_session(session)

        def run(wire):
            counts = tuple(wire._led_counts())
            if layout is not None and counts != tuple(layout):
                raise RequestError('LAN LED counts changed; restart the RGB source.', 409)
            batch = [(ch, rgb[:counts[ch - 1] * 3]) for ch, rgb in frames.items()
                     if type(ch) is int and 1 <= ch <= 8 and counts[ch - 1]
                     and isinstance(rgb, bytes) and len(rgb) >= counts[ch - 1] * 3]
            if not batch:
                return
            mask = self.owner._rgb_mask | sum(1 << (ch - 1) for ch, _ in batch)
            self._claim_rgb(wire, mask)
            if self.owner._rgb_socket is None:
                self.owner._rgb_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self.owner._rgb_socket.bind((wire.port.sock.getsockname()[0], 0))
            for channel, rgb in batch:
                self.owner._rgb_sequence = self.owner._rgb_sequence % 15 + 1
                header = struct.pack('!BBBBIH', 0x41, self.owner._rgb_sequence, 1, channel, 0, len(rgb))
                self.owner._rgb_socket.sendto(header + rgb, (self.owner._selection.ip, 4048))
        return self._run(run)

    def lighting_inputs(self, session, capability, *, authorize=False, levels=None, values=()):
        from ..audio_capture import audio_command
        self.require_usb_session(session)

        def run(wire):
            lighting_effects.c6_capability(wire, capability)
            if authorize:
                return
            if levels is not None:
                lighting._send(wire, audio_command(levels), 'OK AUDIO')
            else:
                for slot, value in values:
                    lighting._send(wire, f'RVAL {slot:d} {value:d}', 'OK RVAL')
        return self._run(run)

    def argb_profile(self, session, channels, mask, desired=None, *, exact_scope=True):
        self.require_usb_session(session)
        return self._run(lambda wire: profiles.run(wire, channels, mask, desired, exact_scope))

    def layout(self):
        def run(wire):
            data = layout.read_snapshot(wire) if wire._version().get('META_NVS') == '1' else None
            return LightSerial._layout_response(data)
        return self._run(run)

    def save_layout(self, revision, edits):
        if not isinstance(revision, str) or not layout.REVISION.fullmatch(revision):
            raise RequestError('Expected the layout revision from GET /api/layout.')
        if not isinstance(edits, dict) or not edits or edits.keys() - layout.FIELDS:
            raise RequestError('Unexpected layout fields.')

        def run(wire):
            lighting._need(wire._version(), 'META_NVS')
            base = layout.read_snapshot(wire)
            current = LightSerial._layout_response(base)
            if not current['writable']:
                raise RequestError(current['reason'], 409)
            if current['revision'] != revision:
                raise RequestError('ESP layout changed; reload before saving.', 409)
            try:
                doc = layout.decode(base) if base else layout.initial_document()
                previous = doc['settings'].copy()
                layout.merge(doc, edits)
                if base and previous == doc['settings']:
                    return current
                data = layout.encode(doc)
            except (ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError) as exc:
                raise RequestError('Invalid layout edit.') from exc
            if zlib.crc32(data) == zlib.crc32(base):
                raise RequestError('ESP layout checksum collision; cannot safely save.', 409)
            layout.write_snapshot(wire, base, data)
            if layout.read_snapshot(wire) != data:
                raise RequestError('ESP did not confirm the exact saved layout; reload before retrying.', 409)
            return LightSerial._layout_response(data)
        return self._run(run)

    def network_settings(self, section, action, values):
        if section not in ('wifi', 'mqtt'):
            raise RequestError('Unknown network settings section.')
        if section == 'wifi' and action == 'read' and 'session' in values:
            if not isinstance(values['session'], str) or not re.fullmatch(r'[0-9a-f]{32}', values['session']):
                raise RequestError('Invalid LAN session.')
            self.require_usb_session(values['session'])
        plan, run = (network.wifi_plan, network.wifi_run) if section == 'wifi' else (network.mqtt_plan, network.mqtt_run)
        command, expected = plan(action, values)

        def operation(wire):
            lighting_effects.c6_capability(wire, 'NETCFG')
            return run(wire, command, expected)
        return self._run(operation)

    def receivers(self, session, action, values):
        self.require_usb_session(session)
        plan = network.receiver_plan(action, values)

        def run(wire):
            caps = wire._version()
            lighting_effects.c6_capability(wire, 'NET_RX')
            persistent = caps.get('NET_RX_PERSIST') == '1'
            if plan is not None:
                receiver, enabled, command = plan
                if persistent:
                    command = f"{'LAN' if receiver == 'lan' else 'RGBNET'} PERSIST {'ON' if enabled else 'OFF'}"
                if receiver == 'lan':
                    wire._record(command, 'LAN ')
                else:
                    lighting._send(wire, command, 'OK RGBNET')
            read = network.receiver_readback(wire, persistent=persistent)
            if plan is not None and (read[receiver]['enabled'] != enabled or
                                    persistent and read[receiver]['stored'] != enabled):
                raise RequestError('Controller did not confirm the receiver change.', 409)
            return {**read, 'persistent': persistent}
        return self._run(run)

    def pc_state(self, action='read', polarity=None, *, session):
        self.require_usb_session(session)
        if action not in ('read', 'polarity'):
            raise RequestError('Unknown PC state operation.')
        if action == 'polarity':
            pc_state.validate_polarity(polarity)

        def run(wire):
            if wire._version().get('PC_STATE') != '1':
                if action != 'read':
                    raise RequestError('Controller firmware does not support PC power state.', 409)
                return {'supported': False}
            result = pc_state.read_state(wire) if action == 'read' else pc_state.set_polarity(wire, polarity)
            return {'supported': True, **result}
        return self._run(run)

    def output_frame(self, *, session):
        from .transport import read_output_frame
        self.require_usb_session(session)
        return self._run(lambda wire: read_output_frame(wire._version(), wire._record))

    def presence(self, action='read', value=None, *, session):
        from .presence import read_policy, set_policy, validate_policy
        self.require_usb_session(session)
        if action not in ('read', 'set'):
            raise RequestError('Unknown PC presence operation.')
        if action == 'set':
            validate_policy(value)

        def run(wire):
            caps = wire._version()
            if caps.get('PC_POLICY') != '1':
                if action == 'set':
                    raise RequestError('Firmware does not support configurable PC presence.', 409)
                return {'supported': False}
            extended = caps.get('PC_PROBE') == '1'
            policy = (read_policy(wire, extended=extended) if action == 'read'
                      else set_policy(wire, value, extended=extended))
            self.owner._presence_policy = policy
            self.owner._heartbeat_at = 0.0
            return {'supported': True, 'policy': policy}
        return self._run(run)

    def pc_power_pulse(self, action, session):
        self.require_usb_session(session)
        if action not in ('press', 'force'):
            raise RequestError('Unknown PC power action.')

        def run(wire):
            caps = wire._version()
            lighting_effects.c6_capability(wire, 'PC_PULSE')
            if caps.get('PC_STATE') != '1':
                raise RequestError('LAN PC control requires confirmed physical power feedback.', 409)
            pins = gpio.read_pins(wire, True, caps.get('STATUS_GPIO') == '1')
            state = pc_state.read_state(wire)['state']
            if pins['pending'] or pins['pc_effective'][0] < 0 or state not in ('on', 'off'):
                raise RequestError('Activate the PC GPIOs and confirm power feedback first.', 409)
            if action == 'force' and state != 'on':
                raise RequestError('Force-off requires a confirmed powered-on PC.', 409)
            command = 'PC FORCE' if action == 'force' else ('PC OFF' if state == 'on' else 'PC ON')
            reply = wire._reply(command, lambda rows: rows in (['OK PC_PULSE'], ['OK PC_NO_CHANGE']))
            return dict(accepted=True, pulsed=reply == ['OK PC_PULSE'],
                        milliseconds=pc_state.force_duration(caps) if action == 'force' else 500)
        return self._run(run)

    @staticmethod
    def validate_gpio(action, value):
        fields = {'read': set(), 'save': {'channel', 'pin', 'revision', 'confirm'},
                  'map': {'pins', 'revision', 'confirm'}, 'count': {'channel', 'count', 'revision', 'confirm'},
                  'reboot': {'revision', 'confirm'}}
        if not isinstance(action, str) or action not in fields or not isinstance(value, dict) or value.keys() != fields[action]:
            raise RequestError('Supply exactly the fields of one typed GPIO action.')
        gpio.validate(action, value)

    def gpio(self, action='read', body=None):
        value = {} if body is None else body
        self.validate_gpio(action, value)
        owner = self.owner
        offer, owner._gpio_offer = owner._gpio_offer, None

        def run(wire):
            caps = wire._version()
            if caps.get('PINCFG') != '1':
                if action != 'read':
                    raise RequestError('Firmware does not advertise C6 GPIO setup.', 409)
                return {'supported': False}
            identity = gpio.identity(caps)
            if identity is None:
                raise RequestError('GPIO setup requires a verified factory identity.', 409)
            current = gpio.read_pins(wire, caps.get('PC_GPIO') == '1', caps.get('STATUS_GPIO') == '1')
            counts = wire._led_counts()
            count = None
            if action != 'read':
                if (offer is None or offer[:3] != (value['revision'], gpio.configuration(current), counts)
                        or time.monotonic() >= offer[3]):
                    raise RequestError('GPIO readback expired or changed; read the controller again.', 409)
                if action == 'reboot':
                    if not current['pending']:
                        raise RequestError('No saved GPIO change is pending.', 409)
                    previous = owner._gpio_restart
                    owner._gpio_restart = (identity, gpio.assignment(current, 'configured'))
                    try:
                        lighting._send(wire, 'PINCFG REBOOT', 'OK PINCFG_REBOOT')
                    except RequestError:
                        owner._gpio_restart = previous
                        raise
                    owner._retire()
                    owner._reconnecting = owner._auto_enabled and not owner._auto_paused
                    owner._retry_at = time.monotonic() + 1.0
                    return {'ok': True}
                if action == 'map':
                    current = gpio.save_map(wire, current, value['pins'])
                elif action == 'save':
                    current = gpio.save_pin(wire, current, value['channel'], value['pin'])
                else:
                    counts = gpio.save_count(wire, current, value['channel'], value['count'])
                    confirmed = gpio.read_pins(wire, caps.get('PC_GPIO') == '1', caps.get('STATUS_GPIO') == '1')
                    if gpio.configuration(confirmed) != gpio.configuration(current):
                        raise RequestError('GPIO changed; the LED count could not be confirmed.', 409)
                    count = counts[value['channel'] - 1]
                    owner._channels = wire._read_zones()
            verification = None
            if owner._gpio_restart is not None:
                target, expected = owner._gpio_restart
                verification = ('different_device' if target != identity else 'applied'
                                if current['state'] == 'VALID' and not current['pending']
                                and gpio.assignment(current, 'effective') == expected else 'unconfirmed')
                if verification == 'applied':
                    owner._gpio_restart = None
            revision = token_hex(16)
            owner._gpio_offer = (revision, gpio.configuration(current), counts, time.monotonic() + 120)
            sense = {'pc_state': pc_state.read_state(wire)} if caps.get('PC_STATE') == '1' else {}
            return {**current, 'supported': True, 'writable': True, 'map_writable': True, 'revision': revision,
                    'port': owner._selection.ip, 'verification': verification, 'counts': counts, 'count': count,
                    'power_pulse': caps.get('PC_PULSE') == '1', 'power_force_ms': pc_state.force_duration(caps), **sense}
        return self._run(run)

    def firmware_release_connection(self):
        if self.owner._session != self.session or self.owner._firmware['active']:
            return None
        return self.owner._selection.ip, self.session, self.owner._firmware['phase']

    def firmware_release_target(self):
        from .lan_update import target_readback

        def run(wire):
            try:
                return target_readback(wire)
            except ValueError as exc:
                raise RequestError(str(exc), 409) from exc
        return self._run(run)

    def firmware_version(self):
        def run(wire):
            from . import firmware_update as firmware
            from .transport import _wire_fields
            caps = _wire_fields(wire._record('VERSION?', 'FW VERSION='))
            version = caps.get('VERSION', '')
            if re.fullmatch(r'[0-9]{1,10}', version) is None:
                raise OSError('Invalid firmware VERSION? readback.')
            release = None
            health = dict(supported=False, state='unsupported', rollback=None)
            if caps.get('OTA') == '1':
                from .lan_update import target_readback
                try:
                    target, _ = target_readback(wire)
                    release = target.release
                    health = firmware.read_boot_health(wire, target)
                except ValueError:
                    if caps.get('BOOT_HEALTH') == '1':
                        raise OSError('Could not verify C6 startup health.')
            return dict(version=version, serial=caps.get('SERIAL'), target=caps.get('TARGET'), usb=caps.get('USB'), release=release,
                        **({'boot_health': health} if health['supported'] else {}))
        return self._run(run)

    def firmware_compatibility(self):
        from .lan_update import details
        try:
            target, status = self.firmware_release_target()
        except RequestError as exc:
            if exc.status != 409:
                raise
            return {'supported': False, 'reason': str(exc)}
        return dict(supported=True, manual=True, **details(self.owner._selection, target, status))

    def inspect_firmware(self, *, release=False):
        from .lan_update import inspect
        return inspect(self, release=release)

    def start_ota_update(self, offer, image, signature, *, send, release_publisher=None):
        from .lan_update import start
        return start(self, offer, image, signature, send, release_publisher)

    def start_firmware_update(self, *args, **kwargs):
        raise RequestError('ROM flashing requires USB; use the verified LAN OTA action for this connection.', 409)

    def lighting_diagnostics(self, session):
        self.require_usb_session(session)

        def run(wire):
            caps = wire._version()
            pins = gpio.read_pins(wire) if caps.get('PINCFG') == '1' else None
            return dict(session=session, version=_diagnostic_version(caps),
                        status_led={'state': 'readback', **_read_status_led(wire)} if caps.get('STATUS_LED') == '1' else {'state': 'unsupported'},
                        pincfg={'state': 'readback', 'storage_state': pins['state'], 'pending': pins['pending'],
                                'effective': pins['effective']} if pins else {'state': 'unsupported'},
                        argb={'state': 'readback', 'counts': wire._led_counts()})
        return self._run(run)

    def diagnostic_console(self, operation, session):
        self.require_usb_session(session)
        if operation not in ('version', 'led_counts'):
            raise RequestError('Unknown diagnostic read operation.')
        return self._run(lambda wire: {'version': _diagnostic_version(wire._version())} if operation == 'version'
                         else {'counts': wire._led_counts()})

    @staticmethod
    def validate_console_command(command):
        if command not in ('VERSION?', 'LEDS', 'ARGBSTATE?', 'PINCFG?'):
            raise RequestError('Use the typed settings controls for LAN changes; the LAN console supports VERSION?, LEDS, ARGBSTATE? and PINCFG?.')

    def require_console_capability(self, session):
        self.require_usb_session(session)

    def raw_console(self, command, session):
        self.require_usb_session(session)
        self.validate_console_command(command)
        return self._run(lambda wire: {'lines': wire.zones() if command == 'ARGBSTATE?' else
                        [wire._record(command, {'VERSION?': 'FW VERSION=', 'LEDS': 'LEDCOUNTS ', 'PINCFG?': 'PINCFG '}[command])]})
