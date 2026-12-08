"""Typed C6 Light network commands and sanitized USB configuration readback."""
from ipaddress import IPv4Address
import re
from typing import NotRequired, TypedDict

from .transport import RequestError, _wire_fields

BROKER = re.compile(r'[A-Za-z0-9.-]{1,63}')
TOPIC = re.compile(r'fanargb-c6-[a-f0-9]{12}')


def _text(value, name, maximum, *, empty=False):
    try:
        raw = value.encode('utf-8') if isinstance(value, str) else None
    except UnicodeEncodeError:
        raw = None
    if raw is None or not int(not empty) <= len(raw) <= maximum or any(b < 32 or b == 127 for b in raw):
        raise RequestError(f'Invalid {name}: expected {0 if empty else 1}–{maximum} UTF-8 bytes without control characters.')
    return raw


def _unhex(value, maximum):
    if value == '-':
        return b''
    if not re.fullmatch(rf'(?:[0-9a-fA-F]{{2}}){{1,{maximum}}}', value):
        raise ValueError
    raw = bytes.fromhex(value)
    if b'\x00' in raw:
        raise ValueError
    return raw


def _bit(fields, key):
    if fields[key] not in ('0', '1'):
        raise ValueError
    return fields[key] == '1'


def _wifi(wire):
    try:
        fields = _wire_fields(wire._record('WIFI CONFIG?', 'WIFI_CONFIG '))
        ssid = _unhex(fields['SSID_HEX'], 32)
        enabled, connected, password_set = (_bit(fields, key) for key in ('ENABLED', 'CONNECTED', 'PASSWORD_SET'))
        ip = None if fields['IP'] == '-' else str(IPv4Address(fields['IP']))
        if enabled != bool(ssid) or connected != (ip is not None) or (connected or password_set) and not enabled:
            raise ValueError
        return dict(ssid=ssid, password_set=password_set, enabled=enabled, connected=connected, ip=ip)
    except (KeyError, ValueError) as exc:
        raise OSError('Invalid Wi-Fi USB readback.') from exc


def _wifi_display(raw):
    text = raw.decode('utf-8', 'backslashreplace')
    return ''.join(c if c.isprintable() else f'\\u{ord(c):04x}' for c in text) or None


def _send(wire, command, ack, operation):
    wire._firmware_offer = None
    wire._write(command)
    wire._expect(ack, operation)


def _confirm(state, expected, operation):
    if any(state[key] != value for key, value in expected.items()):
        raise RequestError(f'Controller acknowledged but did not confirm {operation}; read the settings again.', 409)


def wifi_plan(action, values):
    if action == 'read':
        return None, {}
    if action == 'off':
        return 'WIFI OFF', dict(ssid=b'', enabled=False, password_set=False)
    if action != 'save':
        raise RequestError('Unknown Wi-Fi operation.')
    ssid = _text(values['ssid'], 'SSID', 32)
    mode, secret = values['password_mode'], values['password']
    if mode == 'set':
        key = _text(secret, 'Wi-Fi password', 64)
        if not (re.fullmatch(rb'[\x20-\x7e]{8,63}', key) or re.fullmatch(rb'[a-fA-F0-9]{64}', key)):
            raise RequestError('Wi-Fi password must be 8–63 printable ASCII characters or exactly 64 hex digits.')
        argument, password_set = key.hex(), True
    elif mode in ('open', 'keep') and secret == '':
        argument, password_set = ('-', False) if mode == 'open' else ('KEEP', None)
    else:
        raise RequestError('Choose a Wi-Fi password action and enter a password only when replacing it.')
    return f'WIFI SETHEX {ssid.hex()} {argument}', dict(ssid=ssid, enabled=True, password_set=password_set)


def wifi_run(wire, command, expected):
    if command and expected.get('password_set') is None:
        before = _wifi(wire)
        if not before['ssid'] or before['ssid'] != expected['ssid']:
            raise RequestError('Keeping the Wi-Fi password requires the same configured SSID.', 409)
        expected = {**expected, 'password_set': before['password_set']}
    if command:
        _send(wire, command, 'OK WIFI_SET' if expected['enabled'] else 'OK WIFI_OFF', 'Wi-Fi configuration')
    state = _wifi(wire)
    _confirm(state, expected, 'Wi-Fi configuration')
    return {**state, 'ssid': _wifi_display(state['ssid'])}


def _mqtt(wire):
    try:
        fields = _wire_fields(wire._record('MQTT CONFIG?', 'MQTT_CONFIG '))
        host, user = _unhex(fields['HOST_HEX'], 63).decode('ascii'), _unhex(fields['USER_HEX'], 31)
        port, topic = fields['PORT'], fields['TOPIC']
        enabled, connected, auth, discovery = (_bit(fields, key) for key in ('ENABLED', 'CONNECTED', 'AUTH', 'DISCOVERY'))
        if ((host and not BROKER.fullmatch(host)) or (enabled and not host) or bool(user) != auth
                or not re.fullmatch(r'[0-9]{1,5}', port) or not 1 <= int(port) <= 65535 or not TOPIC.fullmatch(topic)):
            raise ValueError
        # Configuration and the asynchronous broker connection are independent observations.
        return dict(broker=host or None, port=int(port), user=user, auth=auth,
                    enabled=enabled, connected=connected, discovery=discovery, topic=topic)
    except (KeyError, ValueError) as exc:
        raise OSError('Invalid MQTT USB readback.') from exc


def mqtt_plan(action, values):
    if action == 'read':
        return None, {}
    if action == 'broker':
        host, port = values['broker'], values['port']
        if not isinstance(host, str) or not BROKER.fullmatch(host) or type(port) is not int or not 1 <= port <= 65535:
            raise RequestError('Expected a broker DNS name or IPv4 address (up to 63 characters) and port 1–65535.')
        return f'MQTT BROKER {host} {port}', dict(broker=host, port=port)
    if action == 'auth':
        user = _text(values['username'], 'MQTT username', 31, empty=True)
        secret = _text(values['password'], 'MQTT password', 63, empty=True)
        if secret and not user:
            raise RequestError('Enter a username for MQTT authentication.')
        return f'MQTT AUTHHEX {user.hex() or "-"} {secret.hex() or "-"}', dict(user=user, auth=bool(user))
    if action in ('discovery', 'enabled') and type(values['enabled']) is bool:
        enabled = values['enabled']
        verb = 'MQTT HA' if action == 'discovery' else 'MQTT'
        return f'{verb} {"ON" if enabled else "OFF"}', {action: enabled}
    raise RequestError('Invalid MQTT operation or switch value.')


def mqtt_run(wire, command, expected):
    if command:
        _send(wire, command, 'OK MQTT_SAVED', 'MQTT configuration')
    state = _mqtt(wire)
    _confirm(state, expected, 'MQTT configuration')
    del state['user']
    return state


def receiver_plan(operation, values):
    if operation == 'read':
        return None
    if operation != 'set':
        raise RequestError('Unexpected receiver operation.')
    receiver, enabled = values['receiver'], values['enabled']
    if receiver not in ('lan', 'rgb') or type(enabled) is not bool or values['confirm'] is not True:
        raise RequestError('Confirm the selected receiver change.')
    return receiver, enabled, f"{'LAN' if receiver == 'lan' else 'RGBNET'} {'ON' if enabled else 'OFF'}"


class LanReceiver(TypedDict):
    enabled: bool
    active: bool
    ip: str | None
    stored: NotRequired[bool]


class RgbReceiver(TypedDict):
    enabled: bool
    listening: bool
    stored: NotRequired[bool]


class ReceiverReadback(TypedDict):
    supported: bool
    lan: LanReceiver
    rgb: RgbReceiver
    persistent: NotRequired[bool]


def receiver_readback(wire, *, persistent=False) -> ReceiverReadback:
    lan_line = wire._record('LAN?', 'LAN ')
    rgb_line = wire._record('RGBNET?', 'RGBNET ')
    stored_line = wire._record('RXSTORE?', 'RXSTORE ') if persistent else None
    try:
        lan, rgb = _wire_fields(lan_line), _wire_fields(rgb_line)
        enabled, active = _bit(lan, 'ENABLED'), _bit(lan, 'ACTIVE')
        rgb_enabled, listening = _bit(rgb, 'ENABLED'), _bit(rgb, 'LISTENING')
        ip = None if lan['IP'] == '-' else str(IPv4Address(lan['IP']))
        if (lan['AUTH'] not in ('0', '1') or lan['API'] != '2' or lan['PORT'] != '8766' or
                rgb['SACN'] != '5568' or rgb['DDP'] != '4048' or
                (active and (not enabled or ip is None)) or (listening and not rgb_enabled)):
            raise ValueError('Invalid receiver state.')
        result: ReceiverReadback = {'supported': True, 'lan': {'enabled': enabled, 'active': active, 'ip': ip},
                                    'rgb': {'enabled': rgb_enabled, 'listening': listening}}
        if stored_line is not None:
            stored = _wire_fields(stored_line)
            result['lan']['stored'], result['rgb']['stored'] = _bit(stored, 'LAN'), _bit(stored, 'RGB')
        return result
    except (KeyError, ValueError) as exc:
        raise OSError('Invalid receiver readback.') from exc
