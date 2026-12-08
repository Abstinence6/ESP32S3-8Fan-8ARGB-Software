"""Session-bound C6 effect configuration; runtime input stays on the host."""
from __future__ import annotations

from dataclasses import asdict

from ..native_effects_protocol import make_fx_set
from ..reactive_argb import MAX_TENTHS, ReactiveScene, make_set, parse_readback
from .lighting import FX, _colors, _confirm, _int, _need, _read_fields, _rgb, _send, _targets, _wire_int
from .transport import RequestError
from . import spatial3d

REACTIVE = {'source', 'fallback', 'style', 'low', 'high', 'pattern', 'primary', 'secondary',
            'speed', 'brightness', 'direction'}
AUDIO = {'style', 'gain', 'brightness', 'primary', 'secondary'}
FAMILIES = {'effect': ('FX', 'FXSAVE', FX), 'reactive': ('RFX', 'RFX', REACTIVE),
            'audio': ('AUDIOCFG', 'AUDIO', AUDIO)}
ACTIONS = spatial3d.ACTIONS | {'budget_get', 'budget_set'} | {
    f'{family}_{op}' for family in FAMILIES for op in ('get', 'set', 'save')
    if (family, op) != ('effect', 'set')  # existing effect action handles apply
}


def _scene_command(family, channel, scene):
    if not isinstance(scene, dict) or scene.keys() != FAMILIES[family][2]:
        raise ValueError('Unexpected effect settings.')
    primary, secondary = (_rgb(scene[k]) for k in ('primary', 'secondary'))
    if family == 'effect':
        return make_fx_set(channel, **scene)
    if family == 'reactive':
        _int(scene['source'], 25, 32)
        _int(scene['fallback'], 0, 0)
        return make_set(ReactiveScene(channel, **scene))
    numbers = [_int(scene['style'], 1, 4), _int(scene['gain'], 1, 200),
               _int(scene['brightness'], 0, 255), *primary, *secondary]
    return f'AUDIOCFG SET {channel} ' + ' '.join(map(str, numbers))


def validate(action, values):
    if action in spatial3d.ACTIONS:
        return spatial3d.validate(action, values)
    family, op = action.split('_')
    keys = ({'budget_ma'} if op == 'set' else set()) if family == 'budget' else (
        {'channel'} | {'set': {'scene'}, 'save': {'boot', 'expected'}, 'get': set()}[op])
    try:
        if not isinstance(values, dict) or values.keys() != keys:
            raise ValueError('Unexpected lighting fields.')
        if family == 'budget':
            if op == 'set':
                _int(values['budget_ma'], 100, 20000)
            return
        channel = _int(values['channel'], 1, 8)
        if op == 'set':
            _scene_command(family, channel, values['scene'])
        elif op == 'save':
            if type(values['boot']) is not bool:
                raise ValueError('Expected a boolean boot preference.')
            _scene_command(family, channel, values['expected'])
    except ValueError as exc:
        raise RequestError(str(exc)) from exc


def _budget(wire):
    f = _read_fields(wire, 'ARGBSTATUS', 'ARGBSTATUS')
    try:
        return dict(budget_ma=_wire_int(f['LIMIT_MA'], 100, 20000),
                    requested_ma=_wire_int(f['REQUESTED_MA'], 0, 82960),
                    limited_ma=_wire_int(f['LIMITED_MA'], 0, 82960))
    except (KeyError, ValueError) as exc:
        raise OSError('Invalid ARGB current readback.') from exc


def _read(wire, family, channel):
    verb, _, keys = FAMILIES[family]
    command = f'{verb}? {channel}'
    try:
        if family == 'reactive':
            from .transport import _wire_fields
            raw = wire._record(command, 'RFX CH=')
            f = _wire_fields(raw)
            parsed = parse_readback(raw)
            if not parsed or parsed.channel != channel or (not parsed.fresh and parsed.value != 0):
                raise ValueError('Invalid sensor scene.')
            result = asdict(parsed)
            result['scene'] = {k: result.pop(k) for k in keys}
            for key in ('primary', 'secondary'):
                result['scene'][key] = list(result['scene'][key])
        else:
            f = _read_fields(wire, command, verb, ('CH', channel))
            scene = dict(primary=_colors(f, 'R1'), secondary=_colors(f, 'R2'),
                         brightness=_wire_int(f['BRIGHT'], 0, 255))
            result = dict(channel=channel, scene=scene, boot=bool(_wire_int(f['BOOT'], 0, 1)),
                          active=bool(_wire_int(f['ACTIVE'], 0, 1)))
            if family == 'effect':
                scene.update(mode=_wire_int(f['MODE'], 1, 255), speed=_wire_int(f['SPEED'], 1, 10),
                             direction=_wire_int(f['DIR'], 0, 1))
                make_fx_set(channel, **scene)
                if result['active'] and _wire_int(f['GROUP'], 0, 8):
                    raise ValueError('A group owns the active effect.')
            else:
                scene.update(style=_wire_int(f['STYLE'], 1, 4), gain=_wire_int(f['GAIN'], 1, 200))
                result['fresh'] = bool(_wire_int(f['FRESH'], 0, 1))
        result['saved'] = bool(_wire_int(f['SAVED'], 0, 1))
        return result
    except (KeyError, ValueError) as exc:
        raise OSError(f'Invalid {verb} readback.') from exc


def c6_capability(wire, key):
    caps = wire._version()
    if caps.get('TARGET') != 'ESP32C6_LIGHT':
        raise RequestError('This operation requires supported C6 Light firmware.', 409)
    _need(caps, key)


def run(wire, action, values, *, lan=False):
    if action in spatial3d.ACTIONS:
        return spatial3d.run(wire, action, values, lan=lan)
    family, op = action.split('_')
    if family == 'budget':
        c6_capability(wire, 'RGBBUDGET')
        if op == 'set':
            _send(wire, f"RGBBUDGET {values['budget_ma']}", 'OK BUDGET_SAVED')
        return _confirm(_budget(wire), values)
    verb, cap, _ = FAMILIES[family]
    if lan:
        _need(wire._version(), cap)
    else:
        c6_capability(wire, cap)
    channel = values['channel']
    _targets(wire, channel)
    if op == 'get':
        return _read(wire, family, channel)
    if op == 'set':
        _send(wire, _scene_command(family, channel, values['scene']), f'OK {verb}')
        expected = dict(scene=values['scene'], active=True)
    else:
        before = _read(wire, family, channel)
        if before['scene'] != values['expected']:
            raise RequestError('The device scene changed; read it again before saving.', 409)
        _send(wire, f"{verb} SAVE {channel} {int(values['boot'])}", f'OK {verb}_SAVED')
        expected = dict(scene=values['expected'], boot=values['boot'], active=before['active'], saved=True)
    return _confirm(_read(wire, family, channel), expected)
