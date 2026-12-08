"""Typed, bounded C6 physical XYZ geometry with persistence readback after writes."""
from __future__ import annotations

from copy import deepcopy
import re

from .transport import RequestError, _wire_fields

ACTIONS = {'spatial_read', 'spatial_set'}
FIELDS = {'channel', 'kind', 'center', 'u', 'v', 'size'}


def _int(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'Expected an integer between {low} and {high}.')
    return value


def _vector(value, low, high):
    if type(value) is not list or len(value) != 3:
        raise ValueError('Expected three physical coordinates.')
    return [_int(item, low, high) for item in value]


def geometry(value, *, allow_none=False):
    if type(value) is not dict or value.keys() != FIELDS:
        raise ValueError('Unexpected physical geometry fields.')
    channel = _int(value['channel'], 1, 8)
    kind = value['kind']
    if kind == 'NONE' and allow_none:
        if value != dict(channel=channel, kind='NONE', center=[0, 0, 0], u=[0, 0, 0], v=[0, 0, 0], size=0):
            raise ValueError('Unconfigured geometry must have zero coordinates.')
        return deepcopy(value)
    if kind not in ('FAN', 'STRIP'):
        raise ValueError('Choose FAN or STRIP physical geometry.')
    center = _vector(value['center'], 0, 1000)
    u, v = (_vector(value[key], -1000, 1000) for key in ('u', 'v'))
    if any(not 995000 <= sum(n * n for n in axis) <= 1005000 for axis in (u, v)) or abs(sum(a * b for a, b in zip(u, v))) > 3000:
        raise ValueError('Physical axes must be orthonormal unit vectors scaled by 1000.')
    size = _int(value['size'], 40 if kind == 'FAN' else 1, 300 if kind == 'FAN' else 1000)
    return dict(channel=channel, kind=kind, center=center, u=u, v=v, size=size)


def validate(action, values):
    try:
        if action not in ACTIONS or type(values) is not dict or values.keys() != (set() if action == 'spatial_read' else {'box', 'channels'}):
            raise ValueError('Unexpected physical geometry action or fields.')
        if action == 'spatial_read':
            return
        _vector(values['box'], 160, 1000)
        channels = values['channels']
        if type(channels) is not list or not 1 <= len(channels) <= 8:
            raise ValueError('Choose one to eight physical channel geometries.')
        rows = [geometry(row) for row in channels]
        if len({row['channel'] for row in rows}) != len(rows):
            raise ValueError('Duplicate physical geometry channel.')
    except (KeyError, ValueError) as exc:
        raise RequestError(str(exc)) from exc


def _wire_int(value, low, high):
    if not isinstance(value, str) or not re.fullmatch(r'-?[0-9]{1,5}', value):
        raise ValueError('Invalid integer in physical geometry readback.')
    return _int(int(value), low, high)


def _wire_vector(value, low, high):
    parts = value.split(',')
    if len(parts) != 3:
        raise ValueError('Invalid physical geometry vector.')
    return [_wire_int(part, low, high) for part in parts]


def parse(lines):
    if len(lines) != 10 or not lines[0].startswith('SPATIAL3D ') or lines[-1] != 'SPATIAL3D_END':
        raise ValueError('Incomplete physical geometry readback.')
    header = _wire_fields(lines[0])
    if header.keys() != {'VERSION', 'X', 'Y', 'Z', 'MASK'} or header['VERSION'] != '1':
        raise ValueError('Unsupported physical geometry version.')
    box = [_wire_int(header[axis], 160, 1000) for axis in ('X', 'Y', 'Z')]
    mask = _wire_int(header['MASK'], 0, 255)
    rows = []
    for expected, line in enumerate(lines[1:-1], 1):
        if not line.startswith('SPATIAL3D_CH '):
            raise ValueError('Invalid physical geometry record.')
        fields = _wire_fields(line)
        if fields.keys() != {'CH', 'KIND', 'CENTER', 'U', 'V', 'SIZE'} or _wire_int(fields['CH'], 1, 8) != expected:
            raise ValueError('Unexpected or duplicated physical geometry channel.')
        row = dict(channel=expected, kind=fields['KIND'], center=_wire_vector(fields['CENTER'], 0, 1000),
                   u=_wire_vector(fields['U'], -1000, 1000), v=_wire_vector(fields['V'], -1000, 1000),
                   size=_wire_int(fields['SIZE'], 0, 1000))
        rows.append(geometry(row, allow_none=True))
    actual_mask = sum(1 << (row['channel'] - 1) for row in rows if row['kind'] != 'NONE')
    if actual_mask != mask:
        raise ValueError('Physical geometry mask does not match its channels.')
    return dict(version=1, box=box, mask=mask, channels=rows)


def read(wire):
    wire._write('SPATIAL3D?')
    lines = []
    try:
        for line in wire._lines('SPATIAL3D', limit=512):
            if not lines and not line.startswith('SPATIAL3D '):
                continue
            lines.append(line)
            if line == 'SPATIAL3D_END':
                return parse(lines)
            if len(lines) >= 10:
                raise ValueError('Too many physical geometry records.')
    except (KeyError, ValueError) as exc:
        raise OSError('Invalid SPATIAL3D readback.') from exc
    raise OSError('Incomplete SPATIAL3D readback.')


def _capability(wire):
    caps = wire._version()
    if caps.get('TARGET') != 'ESP32C6_LIGHT' or caps.get('SPATIAL3D') != '1':
        raise RequestError('This controller does not advertise C6 physical XYZ geometry.', 409)


def require_members(wire, channels):
    _capability(wire)
    value = read(wire)
    if not channels or any(type(channel) is not int or not 1 <= channel <= 8 or not value['mask'] & (1 << (channel - 1)) for channel in channels):
        raise RequestError('Read and configure physical XYZ geometry for every group channel first.', 409)
    return value


def _write_verified(wire, command, expected):
    wire._write(command)
    wire._expect('OK SPATIAL3D_SAVED', 'SPATIAL3D')
    actual = read(wire)
    if actual != expected:
        raise RequestError('Controller did not confirm the physical geometry. Earlier writes may have persisted; read XYZ again.', 409)
    return actual


def run(wire, action, values, *, lan=False):
    validate(action, values)
    _capability(wire)
    actual = read(wire)
    if action == 'spatial_read':
        return actual
    available = {row['channel'] for row in wire._read_zones() if row['available']}
    if any(row['channel'] not in available for row in values['channels']):
        raise RequestError('A physical geometry channel is unavailable.', 409)
    expected = deepcopy(actual)
    if expected['box'] != values['box']:
        expected['box'] = list(values['box'])
        actual = _write_verified(wire, 'SPATIAL3D BOX ' + ' '.join(map(str, values['box'])), expected)
    for row in sorted(values['channels'], key=lambda value: value['channel']):
        row = geometry(row)
        channel = row['channel']
        if expected['channels'][channel - 1] == row:
            continue
        expected['channels'][channel - 1] = row
        expected['mask'] |= 1 << (channel - 1)
        numbers = [channel, row['kind'], *row['center'], *row['u'], *row['v'], row['size']]
        actual = _write_verified(wire, 'SPATIAL3D SET ' + ' '.join(map(str, numbers)), expected)
    return actual
