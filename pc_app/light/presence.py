"""Typed controller presence policy and host observations on the current owner."""
from .transport import RequestError, _wire_fields

FIELDS = {'enabled', 'timeout_ms', 'startup', 'host_events', 'restore_stream'}
HOST_STATES = {'UNKNOWN', 'AWAKE', 'SUSPEND', 'SESSION_END'}


def validate_policy(policy):
    if (not isinstance(policy, dict) or policy.keys() != FIELDS
            or any(type(policy[key]) is not bool for key in ('enabled', 'host_events', 'restore_stream'))
            or type(policy['timeout_ms']) is not int or not 5000 <= policy['timeout_ms'] <= 600000
            or policy['timeout_ms'] % 1000
            or policy['startup'] not in ('standalone', 'wait')):
        raise RequestError('Supply the complete PC presence policy with a timeout from 5 to 600 seconds.')
    return policy


def read_policy(wire):
    try:
        fields = _wire_fields(wire._record('PCPOLICY?', 'PCPOLICY '))
        if (fields.keys() != {'ENABLED', 'TIMEOUT_MS', 'STARTUP', 'HOST_EVENTS', 'RESTORE_STREAM'}
                or any(fields[key] not in ('0', '1') for key in ('ENABLED', 'HOST_EVENTS', 'RESTORE_STREAM'))
                or fields['STARTUP'] not in ('STANDALONE', 'WAIT')
                or not fields['TIMEOUT_MS'].isdigit()):
            raise ValueError
        result = dict(enabled=fields['ENABLED'] == '1', timeout_ms=int(fields['TIMEOUT_MS']),
                      startup=fields['STARTUP'].lower(), host_events=fields['HOST_EVENTS'] == '1',
                      restore_stream=fields['RESTORE_STREAM'] == '1')
        validate_policy(result)
        return result
    except (ValueError, KeyError, RequestError) as exc:
        raise OSError('Invalid PC presence policy readback.') from exc


def set_policy(wire, policy):
    validate_policy(policy)
    current = read_policy(wire)
    if current == policy:
        return current
    wire._write(f"PCPOLICY SET {int(policy['enabled'])} {policy['timeout_ms']} "
                f"{int(policy['startup'] == 'wait')} {int(policy['host_events'])} {int(policy['restore_stream'])}")
    wire._expect('OK PCPOLICY_SAVED', 'PC presence policy')
    observed = read_policy(wire)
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
