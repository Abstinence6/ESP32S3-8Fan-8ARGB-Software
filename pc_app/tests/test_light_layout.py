"""Test Light's isolated layout merge over the bounded ESP transfer protocol."""
import json
import zlib
import unittest

from pc_app.light.transport import LightSerial, RequestError
from pc_app.portable_metadata import capture, compact, crc
from pc_app.tests.test_light_transport import ControllerWire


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
        self.suppress_commit = False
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
            base, size, self.staged_crc = map(int, fields[2:])
            assert base == crc(self.data) and 0 < size <= 4096
            self.staged.clear()
            reply = 'ERR META invalid/conflict/NVS' if self.conflict else f'META ACK {self.staged_crc} 0'
        elif fields[1] == 'CHUNK':
            checksum, offset = map(int, fields[2:4])
            assert checksum == self.staged_crc and offset == len(self.staged)
            self.staged.extend(bytes.fromhex(fields[4]))
            reply = f'META ACK {checksum} {len(self.staged)}'
        elif fields[1] == 'COMMIT':
            checksum = int(fields[2])
            assert crc(self.staged) == checksum
            if not self.suppress_commit:
                self.data = bytes(self.staged)
            reply = f'OK META_SAVED {checksum}'
        else:
            raise AssertionError(text)
        self.out.append((reply + '\r\n').encode())
        return len(payload)


class LightLayoutTest(unittest.TestCase):
    def setUp(self):
        self.wire = MetadataWire()
        self.serial = LightSerial(lambda: [{'device': 'test'}], lambda _: self.wire, timeout=0.02)
        self.addCleanup(self.serial.disconnect)
        self.serial.connect('test')
        self.assertEqual(self.wire.commands, ['PING', 'ARGBSTATE?'])

    def test_edits_only_requested_fields_and_confirms_exact_nvs_bytes(self):
        before = json.loads(zlib.decompress(self.wire.data))
        state = self.serial.layout()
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

    def test_read_only_empty_and_unsupported_records_never_stage(self):
        self.wire.data = b''
        empty = self.serial.layout()
        self.assertTrue(empty['supported'])
        self.assertFalse(empty['writable'])
        self.assertIsNone(empty['revision'])
        with self.assertRaises(RequestError):
            self.serial.save_layout('0' * 64, {'argb_mask': 42})
        self.wire.supported = False
        self.assertFalse(self.serial.layout()['supported'])
        self.assertFalse(any('BEGIN' in cmd for cmd in self.wire.commands))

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
