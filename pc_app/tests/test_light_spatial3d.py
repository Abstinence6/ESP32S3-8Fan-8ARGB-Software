"""Independent transcripts verify XYZ validation, preflight and stored readbacks."""
import base64
from copy import deepcopy
from threading import Event
import unittest

from pc_app.case_layout import DEFAULT_POSITIONS, default_group, group_command
from pc_app.light import spatial3d
from pc_app.light.lan import C6Wire
from pc_app.light.lan_security import FRAME_LIMIT, SessionCipher
from pc_app.light.transport import LightSerial, RequestError
from pc_app.tests.test_light_lighting import LightingWire
from pc_app.tests.test_light_lan_security import CLIENT, DEVICE, ID, PAIR, ready, response


def row(channel=1, kind='FAN'):
    return dict(channel=channel, kind=kind, center=[199, 99, 181], u=[1000, 0, 0], v=[0, -1000, 0], size=120)


def empty(*, legacy=False):
    value = dict(version=1 if legacy else 2, box=[555, 250, 493], mask=0,
                 channels=[dict(channel=ch, kind='NONE', center=[0, 0, 0], u=[0, 0, 0], v=[0, 0, 0], size=0) for ch in range(1, 9)])
    if not legacy:
        value['revision'] = 0x12345678
    return value


def lines(value):
    box = value['box']
    revision = f" REV={value['revision']}" if value['version'] == 2 else ''
    result = [f"SPATIAL3D VERSION={value['version']}{revision} X={box[0]} Y={box[1]} Z={box[2]} MASK={value['mask']}"]
    for value in value['channels']:
        fields = ' '.join(f"{key.upper()}={','.join(map(str, value[key]))}" for key in ('center', 'u', 'v'))
        result.append(f"SPATIAL3D_CH CH={value['channel']} KIND={value['kind']} {fields} SIZE={value['size']}")
    return result + ['SPATIAL3D_END']


class SpatialWire(LightingWire):
    def __init__(self):
        super().__init__()
        self.spatial = empty()
        self.supported = True
        self.atomic = True
        self.records = None
        self.reject_apply = False
        self.conflict_on_apply = False
        self.drop_ack = False
        self.ack_revision = None
        self.available = {1}

    def write(self, payload):
        command = payload.decode().strip()
        parts = command.split()
        if command == 'VERSION?':
            reply = f'FW VERSION=21 SERIAL=8 TARGET=ESP32C6_LIGHT FX=1 FXMAX=30 FXGROUP=1 FXLAYOUT=32 SPATIAL3D={int(self.supported)} SPATIAL3D_TX={int(self.atomic)}'
        elif command == 'ARGBSTATE?':
            reply = '\n'.join(f'ARGBZONE CH={ch} MODE=0 BRIGHT=255 LEDS={30 if ch in self.available else 0} GROUP=0' for ch in range(1, 9)) + '\nARGBSTATE_END'
        elif command == 'SPATIAL3D?':
            legacy = dict(self.spatial, version=1)
            legacy.pop('revision', None)
            reply = '\n'.join(self.records if self.records is not None else lines(legacy))
        elif command == 'SPATIAL3D SNAPSHOT':
            reply = '\n'.join(self.records if self.records is not None else lines(self.spatial))
        elif parts[:2] == ['SPATIAL3D', 'APPLY']:
            if self.conflict_on_apply:
                self.spatial['revision'] = 0x87654321
            if int(parts[2]) != self.spatial['revision']:
                reply = 'ERR SPATIAL3D conflict'
            elif self.reject_apply:
                reply = 'ERR SPATIAL3D NVS'
            else:
                assert len(parts) == 94, command
                value = dict(version=2, revision=0x1020304, box=list(map(int, parts[3:6])), mask=0, channels=[])
                for channel in range(1, 9):
                    start = 6 + (channel - 1) * 11
                    kind = parts[start]
                    numbers = list(map(int, parts[start + 1:start + 11]))
                    value['channels'].append(dict(channel=channel, kind=kind, center=numbers[:3], u=numbers[3:6], v=numbers[6:9], size=numbers[9]))
                    if kind != 'NONE':
                        value['mask'] |= 1 << (channel - 1)
                if self.apply_changes:
                    self.spatial = value
                revision = self.ack_revision if self.ack_revision is not None else value['revision']
                reply = None if self.drop_ack else f'OK SPATIAL3D_SAVED REV={revision}'
        elif parts[:2] == ['FXGROUP', 'SET'] and int(parts[3]) >= 25:
            # Parse the independent console transcript into its next readback.
            args = parts[2:]
            count = int(args[15]); channels = args[16:16 + count]
            angles = args[16 + count:24 + count]; xy = args[24 + count:]
            self.group = (f"ACTIVE={sum(1 << (int(ch)-1) for ch in channels)} BOOT=0 LAYOUT={args[1]} GAP={args[2]} REVERSE={args[4]} MODE={args[5]} "
                          f"R1={','.join(args[6:9])} R2={','.join(args[9:12])} SPEED={args[12]} BRIGHT={args[13]} DIR={args[14]} "
                          f"CHANNELS={','.join(channels)} ANGLES={','.join(angles)} XY={','.join(xy)}")
            reply = 'OK FXGROUP'
        else:
            return super().write(payload)
        self.commands.append(command)
        if reply is not None:
            self.out.extend((line + '\n').encode() for line in reply.split('\n'))
        return len(payload)


class SpatialProtocolTest(unittest.TestCase):
    def setUp(self):
        self.wire = SpatialWire()
        self.usb = LightSerial(lambda: [{'device': 'XYZ'}], lambda _: self.wire, timeout=.02)
        self.addCleanup(self.usb.disconnect)
        self.usb.connect('XYZ')
        self.session = self.usb.state()['session']
        self.values = dict(revision=self.wire.spatial['revision'], box=[391, 205, 325], channels=[row()])

    def action(self, action='spatial_set', values=None):
        return self.usb.lighting(action, self.values if values is None else values, session=self.session)

    def test_one_whole_configuration_write_has_full_verified_readback(self):
        self.assertEqual(self.action('spatial_read', {}), empty())
        result = self.action()
        self.assertEqual(result['mask'], 1)
        self.assertEqual(result['box'], [391, 205, 325])
        self.assertEqual(result['channels'][0], row())
        commands = self.wire.commands
        writes = [i for i, command in enumerate(commands) if command.startswith('SPATIAL3D APPLY ')]
        self.assertEqual(len(writes), 1)
        for i in writes:
            self.assertEqual(commands[i + 1], 'SPATIAL3D SNAPSHOT')
        self.assertNotEqual(result['revision'], self.values['revision'])
        self.assertLess(result['revision'], self.values['revision'])  # Content token, not an increasing counter.
        self.values['revision'] = result['revision']
        self.action()
        self.assertEqual(len([command for command in self.wire.commands if command.startswith('SPATIAL3D APPLY ')]), 1)
        self.assertFalse(any(command.startswith(('SPATIAL3D BOX ', 'SPATIAL3D SET ')) for command in self.wire.commands))

    def test_invalid_mutations_are_rejected_before_wire(self):
        for change in ({'box': [True, 200, 300]}, {'box': [159, 200, 300]}, {'channels': [row(), row()]},
                       {'channels': [dict(row(), center=[-1, 0, 0])]}, {'channels': [dict(row(), u=[1, 0, 0])]},
                       {'channels': [dict(row(), v=[1000, 0, 0])]}, {'channels': [dict(row(), kind='NONE')]},
                       {'channels': [dict(row(), size=301)]}, {'revision': True}, {'revision': -1},
                       {'revision': 0x100000000}, {'revision': '123'}, {'extra': 1}):
            before = list(self.wire.commands)
            with self.subTest(change=change), self.assertRaises(RequestError):
                self.action(values={**self.values, **change})
            self.assertEqual(self.wire.commands, before)

    def test_capability_session_and_available_channels_precede_any_mutation(self):
        for session in (None, 'wrong'):
            before = list(self.wire.commands)
            with self.assertRaises(RequestError):
                self.usb.lighting('spatial_set', self.values, session=session)
            self.assertEqual(self.wire.commands, before)
        self.wire.supported = False
        with self.assertRaises(RequestError):
            self.action()
        self.wire.supported = True
        with self.assertRaises(RequestError):
            self.action(values=dict(self.values, channels=[row(2)]))
        self.assertFalse(any(command.startswith('SPATIAL3D APPLY ') for command in self.wire.commands))

    def test_ack_is_not_persistence_confirmation(self):
        self.wire.apply_changes = False
        with self.assertRaisesRegex(RequestError, 'confirm'):
            self.action()
        self.assertEqual(sum(command.startswith('SPATIAL3D APPLY ') for command in self.wire.commands), 1)
        self.assertEqual(self.wire.spatial, empty())

    def test_nvs_failure_preserves_box_and_all_geometry_without_retry(self):
        other = row(2, 'STRIP')
        self.wire.spatial['channels'][1] = other
        self.wire.spatial['mask'] = 2
        before = deepcopy(self.wire.spatial)
        self.wire.reject_apply = True
        with self.assertRaises(RequestError):
            self.action()
        self.assertEqual(self.wire.spatial, before)
        self.assertEqual(sum(cmd.startswith('SPATIAL3D APPLY ') for cmd in self.wire.commands), 1)

    def test_untouched_unavailable_geometry_is_preserved_in_the_single_commit(self):
        other = row(2, 'STRIP')
        self.wire.spatial['channels'][1] = other
        self.wire.spatial['mask'] = 2
        result = self.action()
        self.assertEqual(result['channels'][1], other)
        self.assertEqual(result['mask'], 3)

    def test_stale_original_revision_is_rejected_before_mutation(self):
        self.wire.spatial['revision'] = 8
        before = deepcopy(self.wire.spatial)
        with self.assertRaisesRegex(RequestError, 'changed since'):
            self.action()
        self.assertEqual(self.wire.spatial, before)
        self.assertFalse(any(cmd.startswith('SPATIAL3D APPLY ') for cmd in self.wire.commands))

    def test_racing_writer_is_rejected_by_firmware_without_retry(self):
        self.wire.conflict_on_apply = True
        with self.assertRaisesRegex(RequestError, 'refused'):
            self.action()
        self.assertEqual(self.wire.spatial['box'], empty()['box'])
        self.assertEqual(self.wire.spatial['mask'], 0)
        self.assertEqual(sum(cmd.startswith('SPATIAL3D APPLY ') for cmd in self.wire.commands), 1)

    def test_lost_ack_is_unconfirmed_and_never_replayed(self):
        self.wire.drop_ack = True
        with self.assertRaisesRegex(RequestError, 'unconfirmed'):
            self.action()
        self.assertTrue(self.wire.closed)
        self.assertEqual(self.wire.spatial['box'], self.values['box'])
        self.assertEqual(sum(cmd.startswith('SPATIAL3D APPLY ') for cmd in self.wire.commands), 1)

    def test_ack_revision_must_match_complete_snapshot(self):
        self.wire.ack_revision = 25
        with self.assertRaisesRegex(RequestError, 'revision'):
            self.action()
        self.assertEqual(sum(cmd.startswith('SPATIAL3D APPLY ') for cmd in self.wire.commands), 1)

    def test_legacy_firmware_remains_readable_but_has_no_sequential_write_fallback(self):
        self.wire.atomic = False
        self.assertEqual(self.action('spatial_read', {}), empty(legacy=True))
        with self.assertRaisesRegex(RequestError, 'Update the controller firmware'):
            self.action()
        self.assertFalse(any(cmd.startswith('SPATIAL3D ') for cmd in self.wire.commands))

    def test_advertised_atomic_support_cannot_return_a_legacy_snapshot(self):
        self.wire.records = lines(empty(legacy=True))
        with self.assertRaisesRegex(RequestError, 'Invalid SPATIAL3D'):
            self.action()
        self.assertFalse(any(cmd.startswith('SPATIAL3D APPLY ') for cmd in self.wire.commands))

    def test_all_eight_rows_are_validated_before_the_usb_commit(self):
        self.wire.available = set(range(1, 9))
        values = dict(self.values, channels=[dict(row(ch, 'STRIP'), center=[1000] * 3,
                      u=[-577, -577, -577], v=[-408, -408, 816], size=1000) for ch in range(1, 9)])
        actual = self.action(values=values)
        self.assertEqual(actual['channels'], values['channels'])
        self.assertEqual(actual['mask'], 255)
        command, = [cmd for cmd in self.wire.commands if cmd.startswith('SPATIAL3D APPLY ')]
        self.assertLessEqual(len(command), spatial3d.MAX_COMMAND)
        self.assertEqual(len(command.split()), 94)

    def test_malformed_readbacks_are_not_trusted(self):
        valid = lines(empty())
        variants = [valid[:-1], [valid[0].replace('MASK=0', 'MASK=1'), *valid[1:]],
                    [valid[0], valid[1], valid[1], *valid[3:]],
                    [valid[0] + ' MASK=0', *valid[1:]],
                    [valid[0], valid[1].replace('SIZE=0', 'SIZE=1'), *valid[2:]],
                    [valid[0].replace('VERSION=2', 'VERSION=3'), *valid[1:]],
                    [valid[0].replace('REV=305419896', 'REV=-1'), *valid[1:]],
                    [valid[0].replace('REV=305419896', 'REV=4294967296'), *valid[1:]],
                    [valid[0].replace('REV=305419896', 'REV=01'), *valid[1:]],
                    [valid[0].replace(' REV=305419896', ''), *valid[1:]]]
        for value in variants:
            with self.subTest(value=value[0]), self.assertRaises(ValueError):
                spatial3d.parse(value)

    def test_xyz_group_requires_current_configured_geometry(self):
        group = dict(default_group(), channels=[1], layout=27)
        values = dict(slot=3, group=group, positions=[list(p) for p in DEFAULT_POSITIONS])
        with self.assertRaisesRegex(RequestError, 'configure'):
            self.usb.lighting('group_set', values)
        self.assertFalse(any(command.startswith('FXGROUP SET') for command in self.wire.commands))
        self.action()
        result = self.usb.lighting('group_set', values)
        self.assertEqual(result['group']['layout'], 27)
        self.assertEqual(result['spatial3d'], self.wire.spatial)

    def test_xyz_zero_xy_placeholders_are_valid_without_weakening_2d_bounds(self):
        positions = [[0, 0, 0] for _ in range(8)]
        group = dict(default_group(), channels=[1], layout=25)
        self.assertTrue(group_command(1, group, positions).endswith('0 ' * 15 + '0'))
        with self.assertRaises(ValueError):
            group_command(1, dict(group, layout=11), positions)
        self.action()
        result = self.usb.lighting('group_set', dict(slot=3, group=group, positions=positions))
        self.assertEqual(result['positions'], positions)


class SecureSpatialPort:
    """Independent encrypted peer around the transcript, using the real C6Wire."""
    def __init__(self):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF

        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=bytes.fromhex(CLIENT + DEVICE),
                   info=f'FANARGB-LAN-SEC-1|{ID}|C2D'.encode()).derive(PAIR.key)
        self.cipher = AESGCM(key)
        self.controller, self.pending, self.frames = SpatialWire(), bytearray(), []

    @property
    def in_waiting(self):
        return len(self.pending)

    def write(self, payload):
        envelope = payload.decode('ascii').strip()
        kind, sequence, encoded = envelope.split()
        assert kind == 'LANSEC'
        counter = int(sequence)
        nonce = bytes.fromhex(DEVICE)[:8] + counter.to_bytes(4, 'big')
        aad = f'FANARGB-LAN-SEC-1|{ID}|{CLIENT}|{DEVICE}|C2D|{counter}'.encode()
        command = self.cipher.decrypt(nonce, base64.b64decode(encoded, validate=True), aad)
        self.frames.append(envelope)
        self.controller.write(command + b'\n')
        reply = b''.join(line.rstrip(b'\r\n') + b'\r\n' for line in self.controller.out)
        self.controller.out.clear()
        self.pending.extend((response(reply, counter=counter) + '\n').encode('ascii'))
        return len(payload)

    def read(self, count):
        result = bytes(self.pending[:count])
        del self.pending[:count]
        return result


class AtomicSpatialLanTest(unittest.TestCase):
    def test_eight_row_transaction_uses_authenticated_envelopes_and_matching_snapshot(self):
        port = SecureSpatialPort()
        port.controller.available = set(range(1, 9))
        wire = C6Wire(port, Event(), {'TARGET': 'ESP32C6_LIGHT', 'SPATIAL3D': '1', 'SPATIAL3D_TX': '1'})
        wire._secure, wire.authenticated = SessionCipher(PAIR, CLIENT, ready()), True
        value = dict(revision=port.controller.spatial['revision'], box=[1000] * 3,
                     channels=[dict(row(ch, 'STRIP'), center=[1000] * 3, u=[-577, -577, -577],
                                    v=[-408, -408, 816], size=1000) for ch in range(1, 9)])
        result = spatial3d.run(wire, 'spatial_set', value, lan=True)
        self.assertEqual(result['mask'], 255)
        self.assertEqual(result['channels'], value['channels'])
        self.assertEqual(result, port.controller.spatial)
        self.assertEqual(sum(cmd.startswith('SPATIAL3D APPLY ') for cmd in port.controller.commands), 1)
        self.assertTrue(all(len(frame) + 1 < FRAME_LIMIT for frame in port.frames))
        self.assertFalse(any('SPATIAL3D' in frame for frame in port.frames))
