"""Typed controller presence policy and host observations on the current owner."""
from ipaddress import IPv4Address, IPv4Network

from .transport import RequestError, _wire_fields

FIELDS = {'enabled', 'timeout_ms', 'startup', 'host_events', 'restore_stream'}
SOURCES = ('light', 'usb', 'ping', 'usb_or_ping')
PRIVATE = tuple(map(IPv4Network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))
HOST_STATES = {'UNKNOWN', 'AWAKE', 'SUSPEND', 'SESSION_END'}


def validate_policy(policy):
    if (not isinstance(policy, dict) or policy.keys() not in (FIELDS, FIELDS | {'source', 'ip'})
            or any(type(policy[key]) is not bool for key in ('enabled', 'host_events', 'restore_stream'))
            or type(policy['timeout_ms']) is not int or not 5000 <= policy['timeout_ms'] <= 600000
            or policy['timeout_ms'] % 1000
            or policy['startup'] not in ('standalone', 'wait')):
        raise RequestError('Supply the complete PC presence policy with a timeout from 5 to 600 seconds.')
    if 'source' in policy:
        source, ip = policy['source'], policy['ip']
        if source not in SOURCES or not isinstance(ip, str):
            raise RequestError('Invalid PC presence source.')
        if source in ('ping', 'usb_or_ping'):
            try:
                address = IPv4Address(ip)
                if not any(address in net for net in PRIVATE):
                    raise ValueError
            except ValueError as exc:
                raise RequestError('Вкажіть приватну IPv4-адресу ПК у мережі контролера.') from exc
        elif ip:
            raise RequestError('Only a ping source accepts a PC address.')
    return policy


def read_policy(wire, *, extended=False):
    try:
        fields = _wire_fields(wire._record('PCPOLICY GET2' if extended else 'PCPOLICY?', 'PCPOLICY '))
        extra = {}
        if extended:
            source, number = fields.pop('SOURCE'), fields.pop('IPV4')
            if source not in ('0', '1', '2', '3') or not number.isdecimal():
                raise ValueError
            extra = dict(source=SOURCES[int(source)], ip=str(IPv4Address(int(number))) if number != '0' else '')
        if (fields.keys() != {'ENABLED', 'TIMEOUT_MS', 'STARTUP', 'HOST_EVENTS', 'RESTORE_STREAM'}
                or any(fields[key] not in ('0', '1') for key in ('ENABLED', 'HOST_EVENTS', 'RESTORE_STREAM'))
                or fields['STARTUP'] not in ('STANDALONE', 'WAIT')
                or not fields['TIMEOUT_MS'].isdigit()):
            raise ValueError
        result = dict(enabled=fields['ENABLED'] == '1', timeout_ms=int(fields['TIMEOUT_MS']),
                      startup=fields['STARTUP'].lower(), host_events=fields['HOST_EVENTS'] == '1',
                      restore_stream=fields['RESTORE_STREAM'] == '1', **extra)
        validate_policy(result)
        return result
    except (ValueError, KeyError, RequestError) as exc:
        raise OSError('Invalid PC presence policy readback.') from exc


def set_policy(wire, policy, *, extended=False):
    validate_policy(policy)
    if 'source' in policy and not extended:
        raise RequestError('Для вибору джерела потрібна новіша прошивка C6.', 409)
    extended = 'source' in policy
    current = read_policy(wire, extended=extended)
    if current == policy:
        return current
    op, suffix = 'SET', ''
    if extended:
        op = 'SET2'
        suffix = f" {SOURCES.index(policy['source'])} {int(IPv4Address(policy['ip'])) if policy['ip'] else 0}"
    wire._write(f"PCPOLICY {op} {int(policy['enabled'])} {policy['timeout_ms']} "
                f"{int(policy['startup'] == 'wait')} {int(policy['host_events'])} {int(policy['restore_stream'])}{suffix}")
    wire._expect('OK PCPOLICY_SAVED', 'PC presence policy')
    observed = read_policy(wire, extended=extended)
    if observed != policy:
        raise RequestError('Controller did not confirm the PC presence policy; read it again.', 409)
    return observed


def host_state(wire, state):
    if state not in HOST_STATES:
        raise RequestError('Unknown host lifecycle state.')
    wire._write('PCHOST ' + state)
    wire._expect('OK PCHOST', 'PC host state')


def heartbeat_seconds(timeout_ms):
    return max(1.0, min(5.0, timeout_ms / 3000.0))
