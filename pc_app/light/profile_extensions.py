"""Bounded geometry and receipt helpers for extended, PC-local Light profiles."""
from __future__ import annotations

from copy import deepcopy

from ..reactive_argb import validate_slot
from . import spatial3d
from .transport import RequestError


def bindings(value, referenced):
    if not isinstance(value, list) or len(value) > 8:
        raise ValueError('Некоректні прив’язки датчиків профілю.')
    slots = []
    for row in value:
        if (not isinstance(row, dict) or row.keys() != {'slot', 'source'} or
                type(row['slot']) is not int or not 1 <= row['slot'] <= 8 or
                not validate_slot(row['source'])):
            raise ValueError('Потрібна прив’язка слота до датчика ПК.')
        slots.append(row['slot'])
    if slots != sorted(set(slots)) or set(slots) != set(referenced):
        raise ValueError('Прив’язки мають точно відповідати реактивним джерелам профілю.')
    return deepcopy(value)


def geometry(value, channels):
    if (not isinstance(value, dict) or value.keys() != {'version', 'box', 'channels'} or
            type(value['version']) is not int or value['version'] != 1 or
            not isinstance(value['channels'], list) or not 1 <= len(value['channels']) <= 8):
        raise ValueError('Некоректна XYZ-геометрія профілю.')
    box = spatial3d._vector(value['box'], 160, 1000)
    rows = [spatial3d.geometry(row) for row in value['channels']]
    ids = [row['channel'] for row in rows]
    if ids != sorted(set(ids)) or set(ids) - set(channels):
        raise ValueError('XYZ-геометрія виходить за межі каналів профілю.')
    if any(any(point > limit for point, limit in zip(row['center'], box)) for row in rows):
        raise ValueError('Центр XYZ-зони виходить за розміри корпусу профілю.')
    return dict(version=1, box=box, channels=rows)


def capture_geometry(wire, caps, channels):
    if caps.get('TARGET') != 'ESP32C6_LIGHT' or caps.get('SPATIAL3D') != '1':
        return None
    actual = spatial3d.read(wire, atomic=caps.get('SPATIAL3D_TX') == '1')
    rows = [row for row in actual['channels'] if row['channel'] in channels and row['kind'] != 'NONE']
    if not rows:
        return None
    return geometry(dict(version=1, box=actual['box'], channels=rows), channels)


def prepare_geometry(wire, caps, value, channels):
    """Read one fresh CAS base; retain every unselected channel verbatim."""
    value = geometry(value, channels)
    if (caps.get('TARGET') != 'ESP32C6_LIGHT' or caps.get('SPATIAL3D') != '1' or
            caps.get('SPATIAL3D_TX') != '1'):
        raise RequestError('Для профілю з XYZ потрібна прошивка з атомарним збереженням геометрії.', 409)
    actual = spatial3d.read(wire, atomic=True)
    expected = deepcopy(actual)
    expected['box'] = value['box']
    for row in value['channels']:
        expected['channels'][row['channel'] - 1] = row
        expected['mask'] |= 1 << (row['channel'] - 1)
    if any(row['kind'] != 'NONE' and any(point > limit for point, limit in
            zip(row['center'], expected['box'])) for row in expected['channels']):
        raise RequestError('Розміри корпусу профілю виключають наявну XYZ-зону. Узгодьте геометрію всіх зон.', 409)
    return expected, expected != actual


def report(channels, scene):
    return dict(complete=False, zones=[dict(channel=ch, state='not_attempted') for ch in channels],
                geometry=dict(state='not_attempted' if 'geometry' in scene else 'not_included',
                              channels=[row['channel'] for row in scene.get('geometry', {}).get('channels', [])]),
                bindings=dict(state='not_attempted' if scene.get('bindings') else 'not_included',
                              slots=[row['slot'] for row in scene.get('bindings', [])]))


def detail(exception):
    """Transport wrappers retain the original I/O error as their cause."""
    for _ in range(6):
        if exception is None:
            break
        if isinstance(getattr(exception, 'profile_apply', None), dict):
            return deepcopy(exception.profile_apply)
        exception = exception.__cause__
    return None


class AppliedScene(dict):
    """Keep the legacy returned scene mapping while carrying a typed receipt."""
    def __init__(self, scene, receipt):
        super().__init__(scene)
        self.profile_apply = receipt
