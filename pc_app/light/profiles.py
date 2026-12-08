"""PC-local ARGB profiles and a scoped, readback-backed USB operation."""
from __future__ import annotations

import json
from pathlib import Path
import re
from secrets import token_hex
from tempfile import NamedTemporaryFile
from typing import Any

from ..case_layout import FIRST_SPATIAL, FIRST_SPATIAL_3D, MAX_LAYOUT, group_command, validate_group
from ..native_effects_protocol import MODES, make_fx_set
from .layout import parse_json
from .lighting import FX, _cap, _effect, _group, _int, _mask, _need, _positions, _rgb, _send
from .transport import CHANNELS, RGB, RequestError, _solid_command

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
            raise RequestError('Потрібен коректний JSON профілів Main (до 64 КіБ).') from exc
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


def _validate_scene(scene):
    if not isinstance(scene, dict) or scene.keys() != {'zones', 'groups'}:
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
        elif effect not in ('off', 'rainbow', 'group'):
            raise ValueError('Unsupported profile mode.')
        if zone.keys() != fields or (effect == 'group') != (ch in owners):
            raise ValueError('Режим каналу не відповідає активній групі.')
    return channels


def _preview(profile):
    scene = profile['scene']
    return dict(name=profile['name'], channels=[row['channel'] for row in scene['zones']],
                zones=[{k: v for k, v in row.items() if k != 'fx'} |
                       ({'pattern': row['fx']['mode']} if row['effect'] == 'native' else {}) for row in scene['zones']],
                groups=[dict(slot=row['slot'], channels=row['group']['channels'], active=_active(row),
                             pattern=row['group']['mode'], layout=row['group']['layout']) for row in scene['groups']])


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
            if (data.keys() != {'version', 'profiles'} or type(data['version']) is not int or data['version'] != 1 or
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
        data = json.dumps({'version': 1, 'profiles': profiles}, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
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

    def operate(self, controller, action, value, session) -> dict[str, Any]:
        ident = value.get('id')
        builtin = action == 'apply' and ident in BUILTINS
        profiles = [] if builtin else self._load()
        if action in ('import_preview', 'import'):
            return self._import_main(profiles, value['document'], preview=action == 'import_preview')
        profile = next((row for row in profiles if row['id'] == ident), None)
        if action != 'create' and not builtin and (profile is None or profile['revision'] != value['revision']):
            raise RequestError('Профіль змінився. Виберіть його знову.', 409)
        if action == 'export' and profile is not None:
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
            controller.argb_profile(session, channels, value['mask'], wire_scene, exact_scope=builtin)
            return dict(verified=channels)
        if action == 'create':
            if len(profiles) >= LIMIT:
                raise RequestError('Досягнуто ліміту локальних профілів.', 409)
            profile = dict(id=token_hex(16), name=value['name'])
            profiles.append(profile)
        if action in ('create', 'update'):
            profile['scene'] = controller.argb_profile(session, value['channels'], value['mask'])
        elif action == 'rename':
            profile['name'] = value['name']
        elif action == 'delete':
            profiles.remove(profile)
            self._save(profiles)
            return dict(profiles=self.listing(profiles))
        profile['revision'] = token_hex(16)
        self._save(profiles)
        return dict(profile=_summary(profile), profiles=self.listing(profiles))

    def _import_main(self, profiles, document, *, preview):
        if not isinstance(document, dict) or not document:
            raise RequestError('Потрібен JSON профілів підсвітки Main.')
        if {'fan_curves', 'argb'} <= document.keys() or document.get('application') == 'FanARGBControl':
            raise RequestError('Файли конфігурацій і резервні копії Main можуть містити охолодження; імпорт відхилено.')
        if len(profiles) + len(document) > LIMIT:
            raise RequestError('Досягнуто ліміту локальних профілів.', 409)
        names = {name.casefold() for name in (*BUILTINS.values(), *(row['name'] for row in profiles))}
        incoming = []
        notes = set()
        for name, snapshot in document.items():
            try:
                name = _name(name)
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


def _read_scene(wire, caps, zones, channels, groups, *, replacing=False):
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
        elif effect not in ('off', 'rainbow', 'group') and not (replacing and effect in ('external', 'audio', 'reactive')):
            raise RequestError(f'ARGB {ch:02d}: профілі не підтримують активний зовнішній, реактивний або аудіорежим.', 409)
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
        elif ch in group_brightness or old['effect'] != effect or old.get('color') != new.get('color'):
            command = _solid_command(ch, new['color']) if effect == 'solid' else f'{effect.upper()} {ch}'
            commands.append((command, 'OK'))
            if ch in group_brightness or old['effect'] in ('group', 'native', 'external', 'audio', 'reactive'):
                old_brightness = None  # The firmware reloads stored strip brightness leaving an effect.
        if old_brightness != brightness:
            commands.append((f'BRIGHT {ch} {brightness}', 'OK'))
    return commands


def run(wire, channels, mask, desired, exact_scope):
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
        try:
            _validate_scene(scene)
        except ValueError as exc:
            raise RequestError(str(exc), 409) from exc
        return scene
    spatial_members = {ch for group in desired['groups'] if group['group']['layout'] >= FIRST_SPATIAL_3D
                       for ch in group['group']['channels']}
    if spatial_members:
        from .spatial3d import require_members
        require_members(wire, sorted(spatial_members))
    commands = _plan(caps, scene, desired, before, channels)
    for command, ack in commands:
        _send(wire, command, ack)
    after_zones = wire._read_zones(profile=True)
    check_scope(after_zones)
    after = read_groups(after_zones, slots | _owners(after_zones, channels))
    if (_read_scene(wire, caps, after_zones, channels, after) != desired or
            any(after[slot]['group']['boot'] != group['group']['boot'] for slot, group in before.items())):
        raise RequestError('ESP32 не підтвердив профіль повністю. Частина змін могла застосуватися.', 409)
    return desired
