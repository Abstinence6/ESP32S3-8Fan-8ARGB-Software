"""Only the ARGB-only Main profile setting crosses the Light boundary."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from typing import Any

from pc_app.case_layout import DEFAULT_POSITIONS, FIRST_SPATIAL, MAX_LAYOUT, default_group
from pc_app.light.profiles import BUILTINS, ProfileBank, validate
from pc_app.light.transport import RequestError
from pc_app.native_effects_protocol import MODES
from pc_app.profile_state import validate_snapshot


class ProfileExchange(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'profiles.json'
        self.bank = ProfileBank(self.path)
        self.rows = [{'mode': 'solid', 'brightness': 55, 'rgb': [1, 2, 3]}, None,
                     {'mode': 'off', 'brightness': 99}, *([None] * 5)]
        self.document = {'Gaming': self.rows}

    def operate(self, action, value) -> dict[str, Any]:
        if action in ('import', 'import_preview'):
            value = {**value, 'document': json.dumps(value['document'])}
            if action == 'import':
                value.setdefault('confirm', True)
        validate(action, value)
        # No usable controller; import/export must be offline.
        return self.bank.operate(None, action, value, None)

    def test_preview_is_read_only_and_import_requires_confirmation(self):
        preview = self.operate('import_preview', {'document': self.document})
        self.assertEqual(preview['preview'][0]['name'], 'Gaming')
        self.assertEqual(preview['preview'][0]['channels'], [1, 3])
        self.assertFalse(self.path.exists())
        for confirm in ({}, {'confirm': False}):
            with self.assertRaises(RequestError):
                validate('import', {'document': json.dumps(self.document), **confirm})
        self.assertFalse(self.path.exists())
        [profile] = self.operate('import', {'document': self.document})['profiles'][len(BUILTINS):]
        self.assertEqual(profile['channels'], [1, 3])

    def test_legacy_bank_names_survive_new_built_in_scenes(self):
        profile = dict(id='1' * 32, revision='2' * 32, name='Теплий',
                       scene=dict(zones=[dict(channel=1, effect='off', brightness=0)], groups=[]))
        self.path.write_text(json.dumps({'version': 1, 'profiles': [profile]}), encoding='utf-8')
        self.assertIsNone(self.bank.index()['argb_profiles_error'])
        self.assertEqual(self.bank.index()['argb_profiles'][-1]['id'], profile['id'])

    def test_main_profile_setting_round_trips_scoped_channels(self):
        [profile] = self.operate('import', {'document': self.document})['profiles'][len(BUILTINS):]
        self.assertEqual(profile['channels'], [1, 3])
        value = {key: profile[key] for key in ('id', 'revision')}
        exported = self.operate('export', value)['document']
        self.assertEqual(validate_snapshot('rgb', exported['Gaming'])['channels'], self.rows)
        with self.assertRaisesRegex(RequestError, 'вже є'):
            self.operate('import', {'document': exported})
        second = ProfileBank(self.path.with_name('second.json'))
        value_in = {'document': json.dumps(exported), 'confirm': True}
        validate('import', value_in)
        [imported] = second.operate(None, 'import', value_in, None)['profiles'][len(BUILTINS):]
        self.assertEqual(imported['channels'], [1, 3])
        with self.assertRaises(RequestError):
            self.operate('export', {**value, 'revision': '0' * 32})

    def test_mixed_or_unsupported_content_never_changes_the_bank(self):
        docs = [
            {'Cooling': {'version': 2, 'channels': self.rows, 'smoothing': True}},
            {'application': 'FanARGBControl', 'settings': {'fanGroupsV1': '[]'}},
            {**self.document, 'Other': [{**self.rows[0], 'pwm': 100}, *([None] * 7)]},
            {'External': [{'mode': 'external'}, *([None] * 7)]},
        ]
        for document in docs:
            with self.subTest(document=document), self.assertRaises(RequestError):
                self.operate('import', {'document': document})
            self.assertFalse(self.path.exists())
        with self.assertRaises(RequestError):
            validate('import_preview', {'document': '{"Gaming": [], "Gaming": []}'})

    def test_main_native_patterns_and_group_layouts_round_trip(self):
        for mode in range(1, len(MODES) + 1):
            with self.subTest(mode=mode):
                layout = (mode - 1) % (MAX_LAYOUT + 1)
                angles = [p[2] for p in DEFAULT_POSITIONS]
                geometry = {'geometry': [list(p[:2]) for p in DEFAULT_POSITIONS]} if layout >= FIRST_SPATIAL else {}
                group = dict(name='Front', config={**default_group(), 'channels': [2, 1], 'mode': mode,
                             'layout': layout, 'fade': 0}, angles=angles, active=2, **geometry)
                fx = dict(mode=mode, primary=[1, 2, 3], secondary=[4, 5, 6], speed=2,
                          brightness=50, direction=1, boot=False)
                rows = [{'mode': 'native', 'brightness': 80, 'effect': fx},
                        {'mode': 'group', 'brightness': 100, 'group': 3}] + [None] * 6
                snapshot = dict(version=2, channels=rows, groups=[None, None, group] + [None] * 5,
                                host={'kind': 'none'}, reactive_slots=[''] * 8, audio_capture=False)
                name = f'Spatial {mode}'
                profile = self.operate('import', {'document': {name: snapshot}})['profiles'][-1]
                self.bank = ProfileBank(self.path)  # Decode from disk, not the import result.
                exported = self.operate('export', {k: profile[k] for k in ('id', 'revision')})['document'][name]
                self.assertEqual(exported, validate_snapshot('rgb', snapshot))
