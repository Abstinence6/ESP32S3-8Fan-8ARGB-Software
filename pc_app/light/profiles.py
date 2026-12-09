"""PC-local ARGB profiles and a scoped, readback-backed USB operation."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
import re
from secrets import token_hex
from tempfile import NamedTemporaryFile
from typing import Any

from ..case_layout import FIRST_SPATIAL, FIRST_SPATIAL_3D, MAX_LAYOUT, group_command, validate_group
from ..native_effects_protocol import MODES, make_fx_set
from .layout import parse_json
from .lighting import FX, _cap, _effect, _group, _int, _mask, _need, _positions, _rgb, _send
from .transport import CHANNELS, RGB, DeviceRejected, RequestError, _solid_command
from . import lighting_effects, profile_extensions as extended

BUILTINS = {'zones': 'Кольори зон', 'rainbow': 'Rainbow', 'white': 'Білий', 'off': 'Без підсвітки',
            'warm': 'Теплий', 'cool': 'Холодний'}
ZONE_COLORS = ('#70c9ff', '#70c9ff', '#9b8bff', '#9b8bff', '#9b8bff', '#62e1b5', '#62e1b5', '#e3aa61')
TOKEN = re.compile(r'[0-9a-f]{32}')
LIMIT = 64
FILE_LIMIT = 512 * 1024
EXCHANGE_LIMIT = 64 * 1024
SCOPED = {'channels', 'mask'}
ENTRY = {'id', 'revision'}
FIELDS = {
    'create': {'name', *SCOPED}, 'update': {*ENTRY, *SCOPED, 'confirm'},
    'apply': {*ENTRY, *SCOPED, 'confirm'}, 'rename': {*ENTRY, 'name'}, 'delete': {*ENTRY, 'confirm'},
    'import_preview': {'document'}, 'import': {'document', 'confirm'}, 'export': ENTRY,
}
USB_ACTIONS = {'create', 'update', 'apply'}
MAIN_NEUTRAL = {'groups': [None] * 8, 'host': {'kind': 'none'}, 'reactive_slots': [''] * 8, 'audio_capture': False}


def _name(name):
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 48 or not name.strip().isprintable():
        raise ValueError('Введіть назву профілю (1–48 видимих символів).')
    return name.strip()


def _channels(channels):
    if (not isinstance(channels, list) or not 1 <= len(channels) <= 8 or
            any(type(ch) is not int or ch not in CHANNELS for ch in channels) or
            channels != sorted(set(channels))):
        raise ValueError('Укажіть точний список каналів ARGB.')
    return channels


def _token(value):
    return isinstance(value, str) and TOKEN.fullmatch(value) is not None


def _active(entry):
    return entry.get('active', _mask(entry['group']['channels']))


def validate(action, value):
    if not isinstance(action, str) or action not in FIELDS or not isinstance(value, dict) or value.keys() != FIELDS[action]:
        raise RequestError('Некоректна дія або поля профілю ARGB.')
    if 'confirm' in value and value['confirm'] is not True:
        raise RequestError('Потрібне явне підтвердження дії з профілем.')
    if action in ('import_preview', 'import'):
        try:
            source = value['document']
            if not isinstance(source, str) or len(source.encode('utf-8')) > EXCHANGE_LIMIT:
                raise ValueError('Invalid document size.')
            value['document'] = parse_json(source)
        except (ValueError, RecursionError) as exc:
            raise RequestError('Потрібен коректний JSON профілів Light або Main (до 64 КіБ).') from exc
    if 'id' in value:
        ident, rev = value['id'], value['revision']
        if not (_token(ident) and _token(rev) or action == 'apply' and
                isinstance(ident, str) and ident in BUILTINS and rev is None):
            raise RequestError('Некоректний ідентифікатор або версія профілю.')
    try:
        if 'name' in value:
            value['name'] = _name(value['name'])
        if 'channels' in value:
            _channels(value['channels'])
            _int(value['mask'], 1, 255)
    except ValueError as exc:
        raise RequestError(str(exc)) from exc


def _validate_scene(scene, *, pending_bindings=False):
    if (not isinstance(scene, dict) or not {'zones', 'groups'} <= scene.keys() or
            scene.keys() - {'zones', 'groups', 'geometry', 'bindings'}):
        raise ValueError('Invalid profile scene.')
    zones, groups = scene['zones'], scene['groups']
    if not isinstance(zones, list) or not isinstance(groups, list):
        raise ValueError('Invalid profile scene lists.')
    channels = _channels([zone['channel'] for zone in zones])
    slots = [group['slot'] for group in groups]
    if slots:
        _channels(slots)
    owners = {}
    configured = set()
    for entry in groups:
        g = validate_group({**entry['group'], 'fade': 0, 'boot': False})
        if (entry.keys() - {'active', 'name'} != {'slot', 'group', 'positions'} or
                entry['group'].keys() != g.keys() - {'fade', 'boot'}):
            raise ValueError('Invalid profile group fields.')
        if 'name' in entry:
            _name(entry['name'])
        positions = entry['positions']
        if g['layout'] >= FIRST_SPATIAL:
            _positions(positions, physical=g['layout'] >= FIRST_SPATIAL_3D)
        else:
            if not isinstance(positions, list) or len(positions) != 8 or any(
                    not isinstance(p, list) or len(p) != 3 or p[:2] != [None, None] for p in positions):
                raise ValueError('Invalid profile group angles.')
            for p in positions:
                _int(p[2], 0, 359)
        members = set(g['channels'])
        full = _mask(members)
        active = _int(_active(entry), 1, 255)
        if members - set(channels):
            raise ValueError('Налаштовані учасники групи виходять за межі каналів профілю.')
        if members & configured:
            raise ValueError('Налаштовані учасники активних груп перетинаються.')
        if active & ~full or ('active' in entry and active == full):
            raise ValueError('Некоректна активна маска групи.')
        configured.update(members)
        owners.update(dict.fromkeys((ch for ch in members if active & _mask([ch])), entry['slot']))
    for zone in zones:
        ch, effect = zone['channel'], zone['effect']
        _int(zone['brightness'], 0, 255)
        fields = {'channel', 'effect', 'brightness'}
        if effect == 'solid':
            fields.add('color')
            if not isinstance(zone['color'], str) or not RGB.fullmatch(zone['color']):
                raise ValueError('Invalid profile RGB.')
        elif effect == 'native':
            fields.add('fx')
            fx = zone['fx']
            if fx.keys() != FX:
                raise ValueError('Invalid profile FX fields.')
            make_fx_set(ch, **fx)
            _rgb(fx['primary'])
            _rgb(fx['secondary'])
        elif effect in ('reactive', 'audio'):
            field = 'rfx' if effect == 'reactive' else 'audio'
            fields.add(field)
            lighting_effects._scene_command(effect, ch, zone[field])
        elif effect not in ('off', 'rainbow', 'group'):
            raise ValueError('Unsupported profile mode.')
        if zone.keys() != fields or (effect == 'group') != (ch in owners):
            raise ValueError('Режим каналу не відповідає активній групі.')
    references = {zone['rfx']['source'] - 24 for zone in zones if zone['effect'] == 'reactive'}
    if references and not pending_bindings or 'bindings' in scene:
        extended.bindings(scene.get('bindings', []), references)
    if 'geometry' in scene:
        extended.geometry(scene['geometry'], channels)
    return channels


def _preview(profile):
    scene = profile['scene']
    result = dict(name=profile['name'], channels=[row['channel'] for row in scene['zones']],
                zones=[{k: v for k, v in row.items() if k not in ('fx', 'rfx', 'audio')} |
                       ({'pattern': row['fx']['mode']} if row['effect'] == 'native' else {}) for row in scene['zones']],
                groups=[dict(slot=row['slot'], channels=row['group']['channels'], active=_active(row),
                             pattern=row['group']['mode'], layout=row['group']['layout']) for row in scene['groups']])
    if 'geometry' in scene:
        result['geometry'] = deepcopy(scene['geometry'])
    if scene.get('bindings'):
        result['bindings'] = deepcopy(scene['bindings'])
    if _extended(scene):
        result['format'] = 'light'
    return result


def _extended(scene):
    return bool(scene.keys() - {'zones', 'groups'} or any(row['effect'] in ('reactive', 'audio') for row in scene['zones']))


def _summary(profile):
    return {key: profile[key] for key in ('id', 'revision')} | _preview(profile) | {'builtin': False}


def _main_channels(snapshot: Any, notes: set[str]):
    legacy = isinstance(snapshot, list)
    if legacy:
        snapshot = dict(version=2, channels=snapshot, **MAIN_NEUTRAL)
    if (not isinstance(snapshot, dict) or snapshot.keys() != {'version', 'channels', *MAIN_NEUTRAL} or
            type(snapshot['version']) is not int or snapshot['version'] != 2):
        raise ValueError('Потрібен ARGB-знімок Main v2 або старий список каналів, без налаштувань охолодження.')
    if snapshot['host'] != MAIN_NEUTRAL['host'] or snapshot['audio_capture'] is not False:
        raise ValueError('Зовнішній потік або захоплення аудіо не підтримуються у профілі Light.')
    rows, slots, bindings = snapshot['channels'], snapshot['groups'], snapshot['reactive_slots']
    if any(not isinstance(value, list) or len(value) != 8 for value in (rows, slots, bindings)):
        raise ValueError('Потрібно вісім каналів, слотів груп і прив’язок ARGB.')
    if any(not isinstance(bind, str) for bind in bindings):
        raise ValueError('Некоректний список прив’язок датчиків.')
    if any(bindings):
        notes.add('Прив’язки датчиків Main не переносяться.')
    zones = []
    group_by_channel = {}
    for channel, row in enumerate(rows, 1):
        if row is None:
            continue
        mode = row.get('mode') if isinstance(row, dict) else None
        if not isinstance(mode, str) or mode not in (('off', 'solid', 'rainbow') if legacy else ('off', 'solid', 'rainbow', 'native', 'group')):
            raise ValueError(f'ARGB {channel:02d}: аудіо, реактивний і зовнішній режими не переносяться.')
        fields = {'mode', 'brightness'} | {'solid': {'rgb'}, 'native': {'effect'}, 'group': {'group'}}.get(mode, set())
        optional = {'brightness'} if legacy else {'temperature'}
        if row.keys() - fields - optional or fields - optional - row.keys():
            raise ValueError(f'ARGB {channel:02d}: невідомі або відсутні поля підсвітки.')
        if row.get('temperature') is not None:
            notes.add('Налаштування температурної підсвітки Main не переносяться.')
        zone: dict[str, Any] = dict(channel=channel, effect=mode, brightness=_int(row.get('brightness', 0), 0, 255))
        if mode == 'solid':
            zone['color'] = '#' + bytes(_rgb(row['rgb'])).hex()
        elif mode == 'native':
            fx = row['effect']
            if fx.keys() != FX | {'boot'} or type(fx['boot']) is not bool:
                raise ValueError('Некоректні поля ефекту FX.')
            if fx['boot']:
                notes.add('Прапорці запуску після перезавантаження не переносяться.')
            zone['fx'] = {k: v for k, v in fx.items() if k != 'boot'}
        elif mode == 'group':
            group_by_channel[channel] = _int(row['group'], 1, 8)
        zones.append(zone)
    groups = []
    scope = _mask(row['channel'] for row in zones)
    for slot, item in enumerate(slots, 1):
        expected = _mask(ch for ch, owner in group_by_channel.items() if owner == slot)
        if item is None:
            if expected:
                raise ValueError(f'Не знайдено слот активної групи {slot}.')
            continue
        group = validate_group(item['config'])
        fields = {'name', 'config', 'angles', 'active'}
        spatial = group['layout'] >= FIRST_SPATIAL
        if item.keys() != (fields | {'geometry'} if spatial else fields):
            raise ValueError('Некоректні поля групи ARGB.')
        active = _int(item['active'], 0, 255)
        members = _mask(group['channels'])
        if active & ~members or active & scope != expected:
            raise ValueError(f'Група {slot}: режим каналу не відповідає активній масці.')
        if not expected:
            if members:
                notes.add('Неактивні групи та групи поза областю профілю не переносяться.')
            continue
        if members & ~scope:
            raise ValueError(f'Група {slot}: налаштовані учасники виходять за межі профілю.')
        if group.pop('boot'):
            notes.add('Прапорці запуску після перезавантаження не переносяться.')
        if group.pop('fade'):
            notes.add('Перехід групи (fade) не переноситься: ESP32 не повертає його під час зчитування.')
        geometry = item['geometry'] if spatial else [[None, None]] * 8
        positions = [[*xy, a] for xy, a in zip(geometry, item['angles'], strict=True)]
        entry = dict(slot=slot, group=group, positions=positions, name=_name(item['name']))
        if active != members:
            entry['active'] = active
        groups.append(entry)
    scene = dict(zones=zones, groups=groups)
    _validate_scene(scene)
    return scene


def _main_export(profile):
    rows: list[dict[str, Any] | None] = [None] * 8
    groups: list[dict[str, Any] | None] = [None] * 8
    owners = {}
    for entry in profile['scene']['groups']:
        group, pos, slot = entry['group'], entry['positions'], entry['slot']
        active = _active(entry)
        item = dict(name=entry.get('name', f'Group {slot}'), config={**group, 'boot': False, 'fade': 0},
                    angles=[p[2] for p in pos], active=active)
        if group['layout'] >= FIRST_SPATIAL:
            item['geometry'] = [p[:2] for p in pos]
        groups[slot - 1] = item
        owners.update(dict.fromkeys((ch for ch in group['channels'] if active & _mask([ch])), slot))
    for zone in profile['scene']['zones']:
        mode = zone['effect']
        row: dict[str, Any] = dict(mode=mode, brightness=zone['brightness'])
        if mode == 'solid':
            row['rgb'] = list(bytes.fromhex(zone['color'][1:]))
        elif mode == 'native':
            row['effect'] = {**zone['fx'], 'boot': False}
        elif mode == 'group':
            row['group'] = owners[zone['channel']]
        rows[zone['channel'] - 1] = row
    return {profile['name']: {**MAIN_NEUTRAL, 'version': 2, 'channels': rows, 'groups': groups}}


class ProfileBank:
    def __init__(self, path):
        self.path = Path(path)

    def _load(self):
        try:
            with self.path.open('rb') as source:
                raw = source.read(FILE_LIMIT + 1)
            if len(raw) > FILE_LIMIT:
                raise ValueError('Profile bank too large.')
            data = parse_json(raw.decode('utf-8'))
            if (data.keys() != {'version', 'profiles'} or type(data['version']) is not int or data['version'] not in (1, 2) or
                    not isinstance(data['profiles'], list) or len(data['profiles']) > LIMIT):
                raise ValueError('Invalid profile bank schema.')
            # New built-in captions must not invalidate previously saved names.
            ids, names = set(), set()
            for row in data['profiles']:
                if (row.keys() != {'id', 'revision', 'name', 'scene'} or not _token(row['id']) or not _token(row['revision']) or
                        row['id'] in ids or _name(row['name']) != row['name'] or row['name'].casefold() in names):
                    raise ValueError('Invalid profile entry.')
                _validate_scene(row['scene'])
                ids.add(row['id'])
                names.add(row['name'].casefold())
            return data['profiles']
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
            raise RequestError('Локальне сховище профілів недоступне або пошкоджене.', 503) from exc

    def _save(self, profiles):
        version = 2 if any(_extended(row['scene']) for row in profiles) else 1
        data = json.dumps({'version': version, 'profiles': profiles}, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        if len(data) > FILE_LIMIT:
            raise RequestError('Досягнуто ліміту локального сховища профілів.', 409)
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=self.path.parent, delete=False) as target:
                temporary = Path(target.name)
                target.write(data)
            temporary.replace(self.path)
        except OSError as exc:
            raise RequestError('Не вдалося зберегти локальне сховище профілів.', 503) from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def listing(self, profiles):
        return [dict(id=id_, name=name, revision=None, builtin=True, channels=None)
                for id_, name in BUILTINS.items()] + [_summary(row) for row in profiles]

    def index(self) -> dict[str, Any]:
        try:
            return dict(argb_profiles=self.listing(self._load()), argb_profiles_error=None)
        except RequestError as exc:
            return dict(argb_profiles=self.listing([]), argb_profiles_error=str(exc))

    def operate(self, controller, action, value, session, *, inputs=None) -> dict[str, Any]:
        ident = value.get('id')
        builtin = action == 'apply' and ident in BUILTINS
        profiles = [] if builtin else self._load()
        if action in ('import_preview', 'import'):
            return self._import(profiles, value['document'], preview=action == 'import_preview')
        profile = next((row for row in profiles if row['id'] == ident), None)
        if action != 'create' and not builtin and (profile is None or profile['revision'] != value['revision']):
            raise RequestError('Профіль змінився. Виберіть його знову.', 409)
        if action == 'export' and profile is not None:
            if _extended(profile['scene']):
                return dict(format='light', document=dict(application='FanARGBLight', version=1,
                            profiles=[dict(name=profile['name'], scene=deepcopy(profile['scene']))]))
            return dict(document=_main_export(profile))
        if 'name' in value:
            used = [*BUILTINS.values(), *(row['name'] for row in profiles if row is not profile)]
            if value['name'].casefold() in {name.casefold() for name in used}:
                raise RequestError('Профіль із такою назвою вже є.', 409)
        if action == 'apply':
            channels = value['channels']
            scene = _preset(ident, channels) if builtin else profile['scene']
            if channels != [zone['channel'] for zone in scene['zones']]:
                raise RequestError('Канали не відповідають збереженому профілю.', 409)
            # Main group labels are local metadata, not device readback fields.
            wire_scene = {**scene, 'groups': [{k: v for k, v in row.items() if k != 'name'} for row in scene['groups']]}
            receipt = extended.report(channels, scene)
            binding_plan = None
            try:
                if scene.get('bindings'):
                    if inputs is None:
                        receipt['bindings']['state'] = 'failed'
                        raise RequestError('Джерела датчиків ПК недоступні у цьому з’єднанні.', 409)
                    try:
                        binding_plan = inputs.prepare_profile(controller, session, scene['bindings'])
                    except RequestError:
                        receipt['bindings']['state'] = 'failed'
                        raise
                applied = controller.argb_profile(session, channels, value['mask'], wire_scene, exact_scope=builtin)
                receipt = getattr(applied, 'profile_apply', receipt)
                if binding_plan is not None:
                    try:
                        inputs.commit_profile(controller, binding_plan)
                    except RequestError:
                        receipt['bindings']['state'] = 'unconfirmed'
                        raise
                    receipt['bindings']['state'] = 'verified'
                receipt['complete'] = True
            except RequestError as exc:
                exc.profile_apply = extended.detail(exc) or receipt
                raise
            return dict(verified=channels, **({'profile_apply': receipt} if _extended(scene) else {}))
        if action == 'create':
            if len(profiles) >= LIMIT:
                raise RequestError('Досягнуто ліміту локальних профілів.', 409)
            profile = dict(id=token_hex(16), name=value['name'])
            profiles.append(profile)
        if action in ('create', 'update'):
            scene = controller.argb_profile(session, value['channels'], value['mask'])
            references = {row['rfx']['source'] - 24 for row in scene['zones'] if row['effect'] == 'reactive'}
            if references:
                if inputs is None:
                    raise RequestError('Для збереження реактивного профілю потрібні прив’язки датчиків ПК.', 409)
                scene['bindings'] = inputs.capture_profile(controller, session, references)
            _validate_scene(scene)
            profile['scene'] = scene
        elif action == 'rename':
            profile['name'] = value['name']
        elif action == 'delete':
            profiles.remove(profile)
            self._save(profiles)
            return dict(profiles=self.listing(profiles))
        profile['revision'] = token_hex(16)
        self._save(profiles)
        return dict(profile=_summary(profile), profiles=self.listing(profiles))

    def _import(self, profiles, document, *, preview):
        if not isinstance(document, dict) or not document:
            raise RequestError('Потрібен JSON профілів підсвітки Light або Main.')
        if {'fan_curves', 'argb'} <= document.keys() or document.get('application') == 'FanARGBControl':
            raise RequestError('Файли конфігурацій і резервні копії Main можуть містити охолодження; імпорт відхилено.')
        native = document.get('application') == 'FanARGBLight'
        if native:
            if (document.keys() != {'application', 'version', 'profiles'} or type(document['version']) is not int or
                    document['version'] != 1 or not isinstance(document['profiles'], list) or not document['profiles'] or
                    any(not isinstance(row, dict) or row.keys() != {'name', 'scene'} for row in document['profiles'])):
                raise RequestError('Некоректний або непідтримуваний формат профілів Light.')
            entries = [(row['name'], row['scene']) for row in document['profiles']]
        else:
            entries = list(document.items())
        if len(profiles) + len(entries) > LIMIT:
            raise RequestError('Досягнуто ліміту локальних профілів.', 409)
        names = {name.casefold() for name in (*BUILTINS.values(), *(row['name'] for row in profiles))}
        incoming = []
        notes = set()
        for name, snapshot in entries:
            try:
                name = _name(name)
                if native:
                    _validate_scene(snapshot)
                    scene = deepcopy(snapshot)
                    for zone in scene['zones']:
                        if zone['effect'] == 'solid':
                            zone['color'] = zone['color'].lower()
                    if scene.get('bindings'):
                        notes.add('Прив’язки перевіряються за доступними датчиками ПК під час застосування.')
                    if any(row['effect'] == 'audio' for row in scene['zones']):
                        notes.add('Профіль містить параметри аудіоефекту. Захоплення аудіо вмикається окремо.')
                else:
                    scene = _main_channels(snapshot, notes)
            except ValueError as exc:
                raise RequestError(f'Профіль «{name}»: {exc}') from exc
            except (TypeError, KeyError, AttributeError) as exc:
                raise RequestError(f'Профіль «{name}»: некоректна структура ARGB.') from exc
            if name.casefold() in names:
                raise RequestError('Профіль із такою назвою вже є.', 409)
            names.add(name.casefold())
            incoming.append(dict(name=name, scene=scene))
        if preview:
            return dict(preview=[_preview(row) for row in incoming], notes=sorted(notes))
        for row in incoming:
            row.update(id=token_hex(16), revision=token_hex(16))
        profiles = profiles + incoming
        self._save(profiles)
        return dict(profiles=self.listing(profiles))


def _preset(ident, channels):
    if ident in ('warm', 'cool'):
        color = '#ff6e1e' if ident == 'warm' else '#3c82ff'  # Main RGB_SCENES
        return dict(zones=[dict(channel=ch, effect='solid', brightness=64, color=color) for ch in channels], groups=[])
    effect = 'solid' if ident in ('zones', 'white') else ident
    zones = [dict(channel=ch, effect=effect, brightness=0 if ident == 'off' else 153) for ch in channels]
    if effect == 'solid':
        for row in zones:
            row['color'] = '#ffffff' if ident == 'white' else ZONE_COLORS[row['channel'] - 1]
    return dict(zones=zones, groups=[])


def _owners(zones, channels):
    return {zones[ch - 1]['group_slot'] for ch in channels} - {0}


def _read_scene(wire, caps, zones, channels, groups, *, replacing=False, allow_external=False):
    scene = dict(zones=[], groups=[])
    for slot in sorted(_owners(zones, channels)):
        group = groups[slot]
        members = group['group']['channels']
        if set(members) - set(channels):
            raise RequestError('Група ARGB виходить за межі вибраних каналів.', 409)
        entry = dict(slot=slot, positions=group['positions'], group={k: v for k, v in group['group'].items() if k != 'boot'})
        if group['active_mask'] != _mask(members):
            entry['active'] = group['active_mask']
        scene['groups'].append(entry)
    for ch in channels:
        live = zones[ch - 1]
        effect = live['effect']
        row = dict(channel=ch, effect=effect, brightness=live['brightness'])
        if effect == 'solid':
            if live['color'] is None:
                raise RequestError('Прошивка не повідомляє статичний колір ARGB.', 409)
            row['color'] = live['color']
        elif effect == 'native':
            _need(caps, 'FX')
            fx = _effect(wire, ch)
            if not fx['active']:
                raise RequestError('Вбудований ефект змінився під час читання.', 409)
            row['fx'] = {key: fx[key] for key in FX}
        elif effect in ('reactive', 'audio') and not replacing:
            _need(caps, 'RFX' if effect == 'reactive' else 'AUDIO')
            result = lighting_effects._read(wire, effect, ch)
            if not result['active']:
                raise RequestError('Реактивний або аудіоефект змінився під час читання.', 409)
            row['rfx' if effect == 'reactive' else 'audio'] = result['scene']
        elif effect == 'external' and allow_external:
            pass  # A still-external zone can be reported as failed/unattempted.
        elif effect not in ('off', 'rainbow', 'group') and not (replacing and effect in ('external', 'audio', 'reactive')):
            raise RequestError(f'ARGB {ch:02d}: зовнішній RGB-потік не зберігається у профілі.', 409)
        scene['zones'].append(row)
    return scene


def _plan(caps, before, desired, groups, channels):
    now = {entry['slot']: entry for entry in before['groups']}
    want = {entry['slot']: entry for entry in desired['groups']}
    stopped = set()
    group_brightness = {}
    commands = []
    for slot, entry in now.items():
        if slot not in want or set(entry['group']['channels']) != set(want[slot]['group']['channels']):
            commands.append((f'FXGROUP STOP {slot}', 'OK FXGROUP'))
            stopped.update(ch for ch in entry['group']['channels'] if _active(entry) & _mask([ch]))
    for slot, entry in want.items():
        group = entry['group']
        previous = groups[slot]
        if set(previous['group']['channels']) - set(channels):
            raise RequestError(f'Слот групи ARGB {slot} містить канали поза підтвердженою областю.', 409)
        _cap(caps, 'FXMAX', group['mode'], len(MODES))
        _cap(caps, 'FXLAYOUT', group['layout'], MAX_LAYOUT)
        if entry != now.get(slot):
            commands.append((group_command(slot, {**group, 'fade': 0, 'boot': previous['group']['boot']},
                                           entry['positions'], _mask(channels)), 'OK FXGROUP'))
            group_brightness.update(dict.fromkeys(group['channels'], group['bright']))
    for old, new in zip(before['zones'], desired['zones'], strict=True):
        ch, effect, brightness = new['channel'], new['effect'], new['brightness']
        old_brightness = old['brightness'] if ch not in stopped else None
        if effect == 'group':
            old_brightness = group_brightness.get(ch, old_brightness)
        elif effect == 'native':
            fx = new['fx']
            _need(caps, 'FX')
            _cap(caps, 'FXMAX', fx['mode'], len(MODES))
            if ch in group_brightness or old.get('fx') != fx:
                commands.append((make_fx_set(ch, **fx), 'OK FX'))
                old_brightness = fx['brightness']
        elif effect in ('reactive', 'audio'):
            if caps.get('TARGET') != 'ESP32C6_LIGHT':
                raise RequestError('Реактивні та аудіопрофілі потребують прошивки C6 Light.', 409)
            _need(caps, 'RFX' if effect == 'reactive' else 'AUDIO')
            field = 'rfx' if effect == 'reactive' else 'audio'
            if ch in group_brightness or old.get(field) != new[field]:
                commands.append((lighting_effects._scene_command(effect, ch, new[field]),
                                 'OK RFX' if effect == 'reactive' else 'OK AUDIOCFG'))
                old_brightness = new[field]['brightness']
        elif ch in group_brightness or old['effect'] != effect or old.get('color') != new.get('color'):
            command = _solid_command(ch, new['color']) if effect == 'solid' else f'{effect.upper()} {ch}'
            commands.append((command, 'OK'))
            if ch in group_brightness or old['effect'] in ('group', 'native', 'external', 'audio', 'reactive'):
                old_brightness = None  # The firmware reloads stored strip brightness leaving an effect.
        if old_brightness != brightness:
            commands.append((f'BRIGHT {ch} {brightness}', 'OK'))
    return commands


def run(wire, channels, mask, desired, exact_scope):
    receipt = extended.report(channels, desired) if desired is not None else None
    try:
        return _run(wire, channels, mask, desired, exact_scope, receipt)
    except (OSError, RequestError) as exc:
        if receipt is not None:
            exc.profile_apply = receipt
        raise


def _run(wire, channels, mask, desired, exact_scope, receipt):
    if desired is not None:
        try:
            if _validate_scene(desired) != channels:
                raise ValueError('The profile channels do not match the confirmed scope.')
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise RequestError('Некоректний профіль підсвітки.', 409) from exc
    caps = wire._version()
    _need(caps, 'ARGB_RGB')
    zones = wire._read_zones(profile=True)

    def check_scope(rows):
        visible = [row['channel'] for row in rows if row['available'] and mask & (1 << (row['channel'] - 1))]
        if set(channels) - set(visible) or (exact_scope and channels != visible):
            raise RequestError('Видимі доступні канали ARGB змінилися. Підтвердьте область знову.', 409)

    check_scope(zones)
    slots = _owners(zones, channels) | ({entry['slot'] for entry in desired['groups']} if desired else set())
    if slots:
        _need(caps, 'FXGROUP')

    def read_groups(rows, slots):
        groups = {slot: _group(wire, slot) for slot in sorted(slots)}
        if any(group['active_mask'] != _mask(row['channel'] for row in rows if row['group_slot'] == slot)
               for slot, group in groups.items()):
            raise RequestError('Зчитування групи ARGB змінилося. Повторіть читання.', 409)
        return groups

    before = read_groups(zones, slots)
    scene = _read_scene(wire, caps, zones, channels, before, replacing=desired is not None)
    if desired is None:
        geometry = extended.capture_geometry(wire, caps, channels)
        if geometry is not None:
            scene['geometry'] = geometry
        try:
            _validate_scene(scene, pending_bindings=True)
        except ValueError as exc:
            raise RequestError(str(exc), 409) from exc
        return scene
    # All checks below are read-only. Build the complete plan before XYZ or
    # lighting writes so invalid later zones cannot cause partial application.
    geometry = None
    if 'geometry' in desired:
        geometry, geometry_changed = extended.prepare_geometry(wire, caps, desired['geometry'], channels)
    spatial_members = {ch for group in desired['groups'] if group['group']['layout'] >= FIRST_SPATIAL_3D
                       for ch in group['group']['channels']}
    if spatial_members:
        if geometry is not None:
            if any(not geometry['mask'] & _mask([ch]) for ch in spatial_members):
                raise RequestError('Профіль потребує налаштованої XYZ-геометрії для всіх учасників групи.', 409)
        else:
            from .spatial3d import require_members
            require_members(wire, sorted(spatial_members))
    binding_slots = {row['slot'] for row in desired.get('bindings', [])}
    if binding_slots:
        for row in zones:
            if row['channel'] not in channels and row['effect'] == 'reactive':
                actual = lighting_effects._read(wire, 'reactive', row['channel'])
                if actual['scene']['source'] - 24 in binding_slots:
                    raise RequestError('Слот датчика профілю використовується реактивною зоною поза областю. Додайте її до профілю.', 409)
    commands = _plan(caps, scene, desired, before, channels)
    if geometry is not None:
        if geometry_changed:
            from .spatial3d import _write_verified
            receipt['geometry']['state'] = 'unconfirmed'
            try:
                _write_verified(wire, geometry)
            except RequestError:
                receipt['geometry']['state'] = 'failed'
                raise
        receipt['geometry']['state'] = 'verified'

    touched = set()

    def affected(command):
        verb, *parts = command.split()
        if verb == 'FXGROUP':
            slot = int(parts[1])
            return set(before[slot]['group']['channels']) | {
                ch for row in desired['groups'] if row['slot'] == slot for ch in row['group']['channels']}
        return {int(parts[1] if verb in ('FX', 'RFX', 'AUDIOCFG') else parts[0])}

    def confirm(*, final):
        after_zones = wire._read_zones(profile=True)
        check_scope(after_zones)
        after = read_groups(after_zones, slots | _owners(after_zones, channels))
        actual = _read_scene(wire, caps, after_zones, channels, after, allow_external=True)
        wanted_groups = {row['slot']: row for row in desired['groups']}
        actual_groups = {row['slot']: row for row in actual['groups']}
        bad_groups = {slot for slot in wanted_groups.keys() | actual_groups.keys()
                      if wanted_groups.get(slot) != actual_groups.get(slot)}
        bad_groups |= {slot for slot, row in before.items() if after[slot]['group']['boot'] != row['group']['boot']}
        bad_channels = {ch for slot in bad_groups for group in (before.get(slot), after.get(slot))
                        if group for ch in group['group']['channels']}
        for status, want, got in zip(receipt['zones'], desired['zones'], actual['zones'], strict=True):
            status['state'] = ('verified' if want == got and status['channel'] not in bad_channels else
                               'failed' if final or status['channel'] in touched else 'not_attempted')
        return all(row['state'] == 'verified' for row in receipt['zones']) and not bad_groups

    try:
        for command, ack in commands:
            touched.update(affected(command))
            for row in receipt['zones']:
                if row['channel'] in touched:
                    row['state'] = 'unconfirmed'
            _send(wire, command, ack)
    except (DeviceRejected, RequestError):
        # A complete refusal preserves framing. Inspect once, never replay a
        # command. Timeouts/malformed replies skip this path and retire transport.
        confirm(final=False)
        raise
    if not confirm(final=True):
        raise RequestError('ESP32 не підтвердив профіль повністю. Частина змін могла застосуватися.', 409)
    receipt['complete'] = not desired.get('bindings')
    return extended.AppliedScene(desired, receipt)
