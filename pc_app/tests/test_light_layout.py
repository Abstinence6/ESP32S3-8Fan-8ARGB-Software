"""Test Light's isolated layout merge over the bounded ESP transfer protocol."""
from copy import deepcopy
import hashlib
import json
import zlib
import unittest

from pc_app.light import layout
from pc_app.light.transport import LightSerial, RequestError
from pc_app.portable_metadata import capture, compact, crc
from pc_app.tests.test_light_transport import ControllerWire


LIGHT_KEYS = {'caseGeometryV1', 'caseLayoutV1', 'caseFanSizesV1', 'caseGroupNamesV28',
              'installedArgbMaskV1', *(f'channelNames/ARGB/{ch}' for ch in range(1, 9))}


class SavedSettings:
    def value(self, key, default):
        return {'channelNames/FAN/3': 'Never overwrite', 'channelNames/ARGB/3': 'Strip',
                'installedChannelMaskV1': '77'}.get(key, default)


def saved_record():
    doc = capture(SavedSettings())
    doc['future_envelope'] = {'fan': [False, 0, 'preserve']}
    doc['settings']['futureCooling'] = 'leave this exactly intact'
    doc['settings']['fanGroupsV1'] = ' [ ] '  # Do not run legacy canonicalization over cooling.
    for key, path in (('caseGeometryV1', 'fans'), ('caseLayoutV1', 'groups')):
        nested = json.loads(doc['settings'][key])
        nested[path][0]['future'] = [42]
        doc['settings'][key] = compact(nested)
    return doc


class MetadataWire(ControllerWire):
    def __init__(self):
        super().__init__()
        self.data = self.encode(saved_record())
        self.conflict = False
        self.race_on_begin = None
        self.refuse_commit = False
        self.lose_commit_ack = False
        self.suppress_commit = False
        self.replace_after_commit = None
        self.supported = True
        self.staged = bytearray()

    @staticmethod
    def encode(doc):
        return zlib.compress(compact(doc).encode())

    def write(self, payload):
        text = payload.decode('ascii').removesuffix('\n')
        fields = text.split()
        if fields[0] not in ('VERSION?', 'META?', 'META'):
            return super().write(payload)
        self.commands.append(text)
        if text == 'VERSION?':
            reply = f'FW VERSION=13 SERIAL=8 META_NVS={int(self.supported)}'
        elif text == 'META?':
            reply = f'META STATE {len(self.data)} {crc(self.data)}'
        elif fields[1] == 'READ':
            checksum, offset = map(int, fields[2:])
            assert checksum == crc(self.data)
            reply = f'META DATA {checksum} {offset} {self.data[offset:offset+96].hex()}'
        elif fields[1] == 'BEGIN':
            base, size, checksum = map(int, fields[2:])
            assert 0 < size <= 4096
            if self.race_on_begin is not None:
                self.data, self.race_on_begin = self.race_on_begin, None
            if self.conflict or base != crc(self.data):
                reply = 'ERR META invalid/conflict/NVS'
            else:
                self.staged_crc, self.staged_size = checksum, size
                self.staged.clear()
                reply = f'META ACK {self.staged_crc} 0'
        elif fields[1] == 'CHUNK':
            checksum, offset = map(int, fields[2:4])
            assert checksum == self.staged_crc and offset == len(self.staged)
            self.staged.extend(bytes.fromhex(fields[4]))
            reply = f'META ACK {checksum} {len(self.staged)}'
        elif fields[1] == 'COMMIT':
            checksum = int(fields[2])
            assert crc(self.staged) == checksum and len(self.staged) == self.staged_size
            if self.refuse_commit:
                reply = 'ERR META invalid/conflict/NVS'
            else:
                if not self.suppress_commit:
                    self.data = bytes(self.staged)
                if self.replace_after_commit is not None:
                    self.data = self.replace_after_commit
                if self.lose_commit_ack:
                    return len(payload)
                reply = f'OK META_SAVED {checksum}'
        else:
            raise AssertionError(text)
        self.out.append((reply + '\r\n').encode())
        return len(payload)


class LayoutCreationContract:
    """Exercise the same first-save contract through USB and paired LAN."""

    def mutations(self, operation):
        return [command for command in self.wire.commands if command.startswith('META ' + operation + ' ')]

    def assert_one_transaction(self):
        self.assertEqual(len(self.mutations('BEGIN')), 1)
        self.assertEqual(len(self.mutations('COMMIT')), 1)

    def assert_light_record(self):
        doc = json.loads(zlib.decompress(self.wire.data))
        self.assertEqual(set(doc), {'version', 'scope', 'settings'})
        self.assertEqual((doc['version'], doc['scope']), (1, 'light'))
        self.assertEqual(set(doc['settings']), LIGHT_KEYS)
        self.assertEqual(len(doc['settings']), 13)
        self.assertTrue(all(type(value) is str for value in doc['settings'].values()))
        geometry = json.loads(doc['settings']['caseGeometryV1'])
        self.assertEqual(len(geometry['fans']), 8)
        for fan in geometry['fans']:
            self.assertEqual(set(fan), {'plane', 'xyz', 'rotation'})
        return doc

    def test_empty_get_is_writable_but_does_not_initialize_storage(self):
        self.wire.data = b''
        state = self.device.layout()
        self.assertTrue(state['supported'])
        self.assertTrue(state['writable'])
        self.assertTrue(state['empty'])
        self.assertEqual(state['revision'], hashlib.sha256(b'').hexdigest())
        self.assertEqual(len(state['layout']['geometry']['fans']), 8)
        self.assertEqual(len(state['layout']['groups']), 8)
        self.assertEqual(state, self.device.layout())
        self.assertEqual(self.wire.data, b'')
        self.assertEqual(self.mutations('BEGIN'), [])
        self.assertEqual(self.mutations('CHUNK'), [])
        self.assertEqual(self.mutations('COMMIT'), [])

    def test_first_save_matching_defaults_commits_and_survives_reopen(self):
        self.wire.data = b''
        state = self.device.layout()
        # Saving an unchanged template is still an explicit initialization.
        result = self.device.save_layout(state['revision'], deepcopy(state['layout']))
        self.assertFalse(result['empty'])
        self.assertTrue(result['writable'])
        self.assertEqual(result['layout'], state['layout'])
        self.assertEqual(result['revision'], hashlib.sha256(self.wire.data).hexdigest())
        self.assertNotEqual(result['revision'], state['revision'])
        self.assertEqual(self.mutations('BEGIN'), [f'META BEGIN 0 {len(self.wire.data)} {crc(self.wire.data)}'])
        self.assert_one_transaction()
        doc = self.assert_light_record()
        self.assertTrue(all(fan['airflow'] == 'in' for fan in result['layout']['geometry']['fans']))
        self.assertEqual(layout.view(doc), result['layout'])
        # Projection must not add its temporary airflow to the persisted object.
        self.assertTrue(all('airflow' not in fan for fan in json.loads(doc['settings']['caseGeometryV1'])['fans']))
        self.reopen_device()
        self.assertEqual(self.device.layout(), result)
        self.assert_one_transaction()

    def test_92_and_100_mm_fan_sizes_persist_over_the_controller_transport(self):
        self.wire.data = b''
        state = self.device.layout()
        sizes = [92, 100, 120, 140, 80, 92, 100, 120]
        saved = self.device.save_layout(state['revision'], {'sizes': sizes})
        self.assertEqual(saved['layout']['sizes'], sizes)
        doc = self.assert_light_record()
        self.assertEqual(json.loads(doc['settings']['caseFanSizesV1']), sizes)
        self.assertEqual(layout.view(doc)['sizes'], sizes)
        self.reopen_device()
        self.assertEqual(self.device.layout(), saved)
        self.assert_one_transaction()

        with self.assertRaises(RequestError):
            self.device.save_layout(saved['revision'], {'sizes': [101] + sizes[1:]})
        self.assertEqual(self.device.layout(), saved)
        self.assert_one_transaction()

    def test_changed_first_draft_and_later_edits_keep_only_light_owned_data(self):
        self.wire.data = b''
        state = self.device.layout()
        draft = deepcopy(state['layout'])
        draft['argb_names'] = [f'Zone {ch}' for ch in range(1, 9)]
        draft['argb_mask'] = 17
        draft['group_names'][0] = 'Front lighting'
        draft['groups'][0]['bright'] = 36
        draft['geometry']['fans'][0].update(plane='free', xyz=[225, 105, 225])
        result = self.device.save_layout(state['revision'], draft)
        self.assertEqual(result['layout'], draft)
        self.assert_light_record()
        self.assertEqual(self.device.layout(), result)
        next_result = self.device.save_layout(result['revision'], {'argb_names': ['Updated'] * 8})
        self.assertEqual(next_result['layout']['argb_names'], ['Updated'] * 8)
        self.assertEqual(next_result['layout']['groups'], draft['groups'])
        self.assertNotEqual(next_result['revision'], result['revision'])
        self.assert_light_record()
        self.assertEqual(len(self.mutations('BEGIN')), 2)
        self.assertEqual(len(self.mutations('COMMIT')), 2)

    def test_stale_empty_revision_cannot_replace_a_snapshot_created_elsewhere(self):
        self.wire.data = b''
        empty = self.device.layout()
        other = self.wire.data = self.wire.encode(saved_record())
        with self.assertRaises(RequestError):
            self.device.save_layout(empty['revision'], {'argb_mask': 42})
        self.assertEqual(self.wire.data, other)
        self.assertEqual(self.mutations('BEGIN'), [])
        self.assertEqual(self.mutations('COMMIT'), [])

    def test_writer_racing_the_initial_begin_is_preserved_without_retry(self):
        self.wire.data = b''
        empty = self.device.layout()
        other = self.wire.race_on_begin = self.wire.encode(saved_record())
        with self.assertRaises(RequestError):
            self.device.save_layout(empty['revision'], {'argb_mask': 42})
        self.assertEqual(self.wire.data, other)
        self.assertEqual(len(self.mutations('BEGIN')), 1)
        self.assertTrue(self.mutations('BEGIN')[0].startswith('META BEGIN 0 '))
        self.assertEqual(self.mutations('CHUNK'), [])
        self.assertEqual(self.mutations('COMMIT'), [])
        self.assertFalse(self.device.layout()['empty'])
        self.assertEqual(len(self.mutations('BEGIN')), 1)

    def test_initial_edits_cannot_introduce_cooling_or_change_placeholder_airflow(self):
        self.wire.data = b''
        empty = self.device.layout()
        fans = deepcopy(empty['layout']['geometry']['fans'])
        fans[0]['airflow'] = 'out'
        for patch in ({'installedChannelMaskV1': '0'}, {'fanGroupsV1': '[]'},
                      {'customCurves': '[]'}, {'geometry': {'fans': fans}}):
            with self.subTest(patch=patch), self.assertRaises(RequestError):
                self.device.save_layout(empty['revision'], patch)
        self.assertEqual(self.wire.data, b'')
        self.assertEqual(self.mutations('BEGIN'), [])

    def test_scoped_snapshots_reject_foreign_envelopes_keys_and_persisted_airflow(self):
        original = layout.initial_document()
        cases = []
        for field, value in (('version', 2), ('future_envelope', {})):
            doc = deepcopy(original)
            doc[field] = value
            cases.append((field, doc))
        for field, value in (('installedChannelMaskV1', '0'), ('fanGroupsV1', '[]'),
                             ('channelNames/FAN/1', 'Must not import'), ('futureCooling', 'unknown')):
            doc = deepcopy(original)
            doc['settings'][field] = value
            cases.append((field, doc))
        missing = deepcopy(original)
        del missing['settings']['channelNames/ARGB/8']
        cases.append(('missing ARGB key', missing))
        wrong_type = deepcopy(original)
        wrong_type['settings']['installedArgbMaskV1'] = 255
        cases.append(('non-string setting', wrong_type))
        airflow = deepcopy(original)
        geometry = json.loads(airflow['settings']['caseGeometryV1'])
        geometry['fans'][0]['airflow'] = 'in'
        airflow['settings']['caseGeometryV1'] = compact(geometry)
        cases.append(('persisted airflow', airflow))
        for label, doc in cases:
            with self.subTest(case=label):
                stored = self.wire.data = self.wire.encode(doc)
                state = self.device.layout()
                self.assertTrue(state['supported'])
                self.assertFalse(state['writable'])
                self.assertIsNot(state.get('empty'), True)
                self.assertIsNone(state['revision'])
                self.assertIsNone(state['layout'])
                with self.assertRaises(RequestError):
                    self.device.save_layout(hashlib.sha256(stored).hexdigest(), {'argb_mask': 42})
                self.assertEqual(self.wire.data, stored)
        self.assertEqual(self.mutations('BEGIN'), [])

    def test_unknown_scope_cannot_fall_back_to_an_otherwise_valid_full_snapshot(self):
        legacy = saved_record()
        self.wire.data = self.wire.encode(legacy)
        self.assertTrue(self.device.layout()['writable'])
        for scope in ('unknown', None, ['light'], 1):
            with self.subTest(scope=scope):
                doc = deepcopy(legacy)
                doc['scope'] = scope
                stored = self.wire.data = self.wire.encode(doc)
                state = self.device.layout()
                self.assertTrue(state['supported'])
                self.assertFalse(state['writable'])
                self.assertFalse(state['empty'])
                self.assertIsNone(state['revision'])
                self.assertIsNone(state['layout'])
                with self.assertRaises(RequestError):
                    self.device.save_layout(hashlib.sha256(stored).hexdigest(), {'argb_mask': 42})
                self.assertEqual(self.wire.data, stored)
        self.assertEqual(self.mutations('BEGIN'), [])
        self.wire.data = self.wire.encode(legacy)
        self.assertTrue(self.device.layout()['writable'])

    def test_corrupt_or_unsupported_storage_is_never_treated_as_empty(self):
        for stored in (b'not compressed metadata', zlib.compress(b'{}'),
                       self.wire.encode(saved_record())[:-1]):
            with self.subTest(data=stored[:15]):
                self.wire.data = stored
                state = self.device.layout()
                self.assertTrue(state['supported'])
                self.assertFalse(state['writable'])
                self.assertIsNot(state.get('empty'), True)
                with self.assertRaises(RequestError):
                    self.device.save_layout(hashlib.sha256(stored).hexdigest(), {'argb_mask': 42})
                self.assertEqual(self.wire.data, stored)
        self.wire.data = b''
        self.wire.supported = False
        unsupported = self.device.layout()
        self.assertFalse(unsupported['supported'])
        self.assertFalse(unsupported['writable'])
        with self.assertRaises(RequestError):
            self.device.save_layout(hashlib.sha256(b'').hexdigest(), {'argb_mask': 42})
        self.assertEqual(self.mutations('BEGIN'), [])

    def test_refused_first_commit_retains_empty_storage_and_never_retries(self):
        self.wire.data = b''
        empty = self.device.layout()
        self.wire.refuse_commit = True
        with self.assertRaises(RequestError):
            self.device.save_layout(empty['revision'], {'argb_mask': empty['layout']['argb_mask']})
        self.assertEqual(self.wire.data, b'')
        self.assert_one_transaction()
        self.assertTrue(self.device.layout()['empty'])
        self.assert_one_transaction()

    def test_lost_commit_ack_is_unconfirmed_and_reopen_never_replays_the_write(self):
        self.wire.data = b''
        empty = self.device.layout()
        self.wire.lose_commit_ack = True
        with self.assertRaises(RequestError):
            self.device.save_layout(empty['revision'], {'argb_mask': 42})
        self.assert_light_record()
        self.assert_one_transaction()
        self.assertTrue(self.wire.closed)
        commands = list(self.wire.commands)
        with self.assertRaises(RequestError):
            self.device.layout()
        self.assertEqual(self.wire.commands, commands)
        self.reopen_device()
        observed = self.device.layout()
        self.assertFalse(observed['empty'])
        self.assertEqual(observed['layout']['argb_mask'], 42)
        self.assert_one_transaction()

    def test_ack_without_persisted_first_snapshot_is_rejected_without_retry(self):
        self.wire.data = b''
        empty = self.device.layout()
        self.wire.suppress_commit = True
        with self.assertRaises(RequestError):
            self.device.save_layout(empty['revision'], {'argb_mask': 42})
        self.assertEqual(self.wire.data, b'')
        self.assert_one_transaction()
        self.assertTrue(self.device.layout()['empty'])
        self.assert_one_transaction()

    def test_different_readback_after_first_commit_is_not_overwritten(self):
        self.wire.data = b''
        empty = self.device.layout()
        other = self.wire.replace_after_commit = self.wire.encode(saved_record())
        with self.assertRaises(RequestError):
            self.device.save_layout(empty['revision'], {'argb_mask': 42})
        self.assertEqual(self.wire.data, other)
        self.assert_one_transaction()
        observed = self.device.layout()
        self.assertFalse(observed['empty'])
        self.assertNotEqual(observed['layout']['argb_mask'], 42)
        self.assert_one_transaction()


class LightLayoutTest(LayoutCreationContract, unittest.TestCase):
    def setUp(self):
        self.wire = MetadataWire()
        self.serial = LightSerial(lambda: [{'device': 'test'}], lambda _: self.wire, timeout=0.02)
        self.addCleanup(self.serial.disconnect)
        self.serial.connect('test')
        self.device = self.serial
        self.assertEqual(self.wire.commands, ['PING', 'ARGBSTATE?'])

    def reopen_device(self):
        self.serial.disconnect()
        self.wire.closed = False
        self.serial.connect('test')

    def test_edits_only_requested_fields_and_confirms_exact_nvs_bytes(self):
        before = json.loads(zlib.decompress(self.wire.data))
        state = self.serial.layout()
        self.assertFalse(state['empty'])
        self.assertNotIn('futureCooling', state['layout'])
        self.assertNotIn('future', state['layout']['geometry']['fans'][0])
        patches = {'argb_names': ['A'] * 8, 'groups': state['layout']['groups'],
                   'geometry': {'fans': state['layout']['geometry']['fans']}}
        patches['groups'][0]['bright'] = 36
        patches['geometry']['fans'][0]['xyz'][0] += 1
        result = self.serial.save_layout(state['revision'], patches)
        after = json.loads(zlib.decompress(self.wire.data))
        self.assertEqual(result['layout']['argb_names'], ['A'] * 8)
        self.assertNotEqual(result['revision'], state['revision'])
        self.assertEqual(after['future_envelope'], before['future_envelope'])
        unchanged = before['settings'].keys() - {'caseGeometryV1', 'caseLayoutV1'} - {f'channelNames/ARGB/{i}' for i in range(1, 9)}
        self.assertEqual({k: after['settings'][k] for k in unchanged}, {k: before['settings'][k] for k in unchanged})
        self.assertEqual(json.loads(after['settings']['caseGeometryV1'])['fans'][0]['future'], [42])
        self.assertEqual(json.loads(after['settings']['caseLayoutV1'])['groups'][0]['future'], [42])
        self.assertTrue(self.wire.commands[-1].startswith('META READ '))

    def test_revision_conflict_and_cloud_writer_refusal_do_not_overwrite(self):
        stale = self.serial.layout()['revision']
        fresh = saved_record()
        fresh['settings']['channelNames/FAN/3'] = 'Changed in desktop'
        self.wire.data = self.wire.encode(fresh)
        with self.assertRaisesRegex(RequestError, 'changed'):
            self.serial.save_layout(stale, {'argb_mask': 42})
        self.assertFalse(any('BEGIN' in cmd for cmd in self.wire.commands))
        self.wire.conflict = True
        with self.assertRaisesRegex(RequestError, 'conflict'):
            self.serial.save_layout(self.serial.layout()['revision'], {'argb_mask': 42})
        self.assertEqual(json.loads(zlib.decompress(self.wire.data)), fresh)
        self.assertFalse(any('CHUNK' in cmd for cmd in self.wire.commands))

    def test_acknowledgement_without_expected_readback_is_rejected(self):
        self.wire.suppress_commit = True
        with self.assertRaisesRegex(RequestError, 'confirm'):
            self.serial.save_layout(self.serial.layout()['revision'], {'argb_mask': 42})

    def test_metadata_endpoint_cannot_edit_fan_role_or_airflow(self):
        state = self.serial.layout()
        fans = state['layout']['geometry']['fans']
        fans[0]['airflow'] = 'in' if fans[0]['airflow'] == 'out' else 'out'
        for patch in ({'installedChannelMaskV1': '0'}, {'geometry': {'fans': fans}}):
            with self.assertRaises(RequestError):
                self.serial.save_layout(state['revision'], patch)
        self.assertFalse(any('BEGIN' in cmd for cmd in self.wire.commands))

    def test_hidden_strip_fields_prevent_deleting_that_entry(self):
        doc = saved_record()
        geometry = json.loads(doc['settings']['caseGeometryV1'])
        geometry['strips'][0] = dict(xyz=[100, 100, 100], size=[100, 12, 5], rotation=[0, 0, 0],
                                     future={'unrecognized': [42]})
        doc['settings']['caseGeometryV1'] = compact(geometry)
        original = self.wire.data = self.wire.encode(doc)
        state = self.serial.layout()
        with self.assertRaisesRegex(RequestError, 'safely remove'):
            self.serial.save_layout(state['revision'], {'geometry': {'strips': [None] * 8}})
        self.assertEqual(self.wire.data, original)
        self.assertFalse(any('BEGIN' in cmd for cmd in self.wire.commands))

    def test_unknown_non_roundtrippable_json_number_never_changes(self):
        base = zlib.decompress(self.wire.data)
        self.wire.data = zlib.compress(base[:-1] + b',"futurePrecision":1.234567890123456789}')
        state = self.serial.layout()
        self.assertFalse(state['writable'])
        self.assertFalse(any('BEGIN' in cmd for cmd in self.wire.commands))


class ScopedMetadataCompatibilityTest(unittest.TestCase):
    def test_main_refuses_light_scope_without_changing_its_cache_or_device(self):
        from pc_app.portable_metadata import MetadataSync
        from pc_app.tests.test_portable_metadata import FakeDevice, Settings

        settings = Settings({'channelNames/FAN/1': 'Keep CPU fan', 'installedChannelMaskV1': '37',
                             'fanHealthRefsV1': '{"version":1,"fans":{"1":[50,1200]}}'})
        before = deepcopy(settings.values)
        device = FakeDevice(layout.encode(layout.initial_document()))
        stored = device.data
        applied = []
        sync = MetadataSync(device.send, settings, applied.append, lambda *args: None)
        sync.set_supported(True)
        device.respond(sync)
        sync.tick()
        self.assertEqual(applied, [])
        self.assertEqual(settings.values, before)
        self.assertEqual(device.writes, 0)
        self.assertEqual(device.data, stored)
        self.assertEqual(device.out, [])
        self.assertFalse(sync.auto)
        self.assertIsNone(sync.base)
