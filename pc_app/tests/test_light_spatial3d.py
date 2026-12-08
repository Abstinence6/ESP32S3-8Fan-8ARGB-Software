"""Independent transcripts verify XYZ validation, preflight and stored readbacks."""
from copy import deepcopy
import unittest

from pc_app.case_layout import DEFAULT_POSITIONS, default_group, group_command
from pc_app.light import spatial3d
from pc_app.light.transport import LightSerial, RequestError
from pc_app.tests.test_light_lighting import LightingWire


def row(channel=1, kind='FAN'):
    return dict(channel=channel, kind=kind, center=[199, 99, 181], u=[1000, 0, 0], v=[0, -1000, 0], size=120)


def empty():
    return dict(version=1, box=[555, 250, 493], mask=0,
                channels=[dict(channel=ch, kind='NONE', center=[0, 0, 0], u=[0, 0, 0], v=[0, 0, 0], size=0) for ch in range(1, 9)])


def lines(value):
    box = value['box']
    result = [f"SPATIAL3D VERSION=1 X={box[0]} Y={box[1]} Z={box[2]} MASK={value['mask']}"]
    for value in value['channels']:
        fields = ' '.join(f"{key.upper()}={','.join(map(str, value[key]))}" for key in ('center', 'u', 'v'))
        result.append(f"SPATIAL3D_CH CH={value['channel']} KIND={value['kind']} {fields} SIZE={value['size']}")
    return result + ['SPATIAL3D_END']


class SpatialWire(LightingWire):
    def __init__(self):
        super().__init__()
        self.spatial = empty()
        self.supported = True
        self.records = None
        self.reject_set = False

    def write(self, payload):
        command = payload.decode().strip()
        parts = command.split()
        if command == 'VERSION?':
            reply = f'FW VERSION=21 SERIAL=8 TARGET=ESP32C6_LIGHT FX=1 FXMAX=30 FXGROUP=1 FXLAYOUT=32 SPATIAL3D={int(self.supported)}'
        elif command == 'SPATIAL3D?':
            reply = '\n'.join(self.records if self.records is not None else lines(self.spatial))
        elif parts[:2] == ['SPATIAL3D', 'BOX']:
            if self.apply_changes:
                self.spatial['box'] = list(map(int, parts[2:]))
            reply = 'OK SPATIAL3D_SAVED'
        elif parts[:2] == ['SPATIAL3D', 'SET']:
            if self.reject_set:
                reply = 'ERR invalid geometry'
            else:
                if self.apply_changes:
                    channel, kind = int(parts[2]), parts[3]
                    numbers = list(map(int, parts[4:]))
                    self.spatial['channels'][channel - 1] = dict(channel=channel, kind=kind, center=numbers[:3], u=numbers[3:6], v=numbers[6:9], size=numbers[9])
                    self.spatial['mask'] |= 1 << (channel - 1)
                reply = 'OK SPATIAL3D_SAVED'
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
        self.out.extend((line + '\n').encode() for line in reply.split('\n'))
        return len(payload)


class SpatialProtocolTest(unittest.TestCase):
    def setUp(self):
        self.wire = SpatialWire()
        self.usb = LightSerial(lambda: [{'device': 'XYZ'}], lambda _: self.wire, timeout=.02)
        self.addCleanup(self.usb.disconnect)
        self.usb.connect('XYZ')
        self.session = self.usb.state()['session']
        self.values = dict(box=[391, 205, 325], channels=[row()])

    def action(self, action='spatial_set', values=None):
        return self.usb.lighting(action, self.values if values is None else values, session=self.session)

    def test_typed_read_and_write_each_have_complete_verified_readback(self):
        self.assertEqual(self.action('spatial_read', {}), empty())
        result = self.action()
        self.assertEqual(result['mask'], 1)
        self.assertEqual(result['box'], [391, 205, 325])
        self.assertEqual(result['channels'][0], row())
        commands = self.wire.commands
        writes = [i for i, command in enumerate(commands) if command.startswith('SPATIAL3D ')]
        self.assertEqual(len(writes), 2)
        for i in writes:
            self.assertEqual(commands[i + 1], 'SPATIAL3D?')
        self.action()
        self.assertEqual(len([command for command in self.wire.commands if command.startswith('SPATIAL3D ')]), 2)

    def test_invalid_mutations_are_rejected_before_wire(self):
        for change in ({'box': [True, 200, 300]}, {'box': [159, 200, 300]}, {'channels': [row(), row()]},
                       {'channels': [dict(row(), center=[-1, 0, 0])]}, {'channels': [dict(row(), u=[1, 0, 0])]},
                       {'channels': [dict(row(), v=[1000, 0, 0])]}, {'channels': [dict(row(), kind='NONE')]},
                       {'channels': [dict(row(), size=301)]}, {'extra': 1}):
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
        self.assertFalse(any(command.startswith('SPATIAL3D ') for command in self.wire.commands))

    def test_ack_is_not_persistence_confirmation(self):
        self.wire.apply_changes = False
        with self.assertRaisesRegex(RequestError, 'confirm'):
            self.action()
        self.assertFalse(any(command.startswith('SPATIAL3D SET') for command in self.wire.commands))
        self.assertEqual(self.wire.spatial, empty())

    def test_partial_failure_preserves_unrelated_geometry_and_does_not_retry(self):
        other = row(2, 'STRIP')
        self.wire.spatial['channels'][1] = other
        self.wire.spatial['mask'] = 2
        self.wire.reject_set = True
        with self.assertRaises(RequestError):
            self.action()
        self.assertEqual(self.wire.spatial['box'], self.values['box'])
        self.assertEqual(self.wire.spatial['channels'][1], other)
        self.assertEqual(self.wire.spatial['mask'], 2)
        self.assertEqual(len([cmd for cmd in self.wire.commands if cmd.startswith('SPATIAL3D SET')]), 1)

    def test_malformed_readbacks_are_not_trusted(self):
        valid = lines(empty())
        variants = [valid[:-1], [valid[0].replace('MASK=0', 'MASK=1'), *valid[1:]],
                    [valid[0], valid[1], valid[1], *valid[3:]],
                    [valid[0] + ' MASK=0', *valid[1:]],
                    [valid[0], valid[1].replace('SIZE=0', 'SIZE=1'), *valid[2:]],
                    [valid[0].replace('VERSION=1', 'VERSION=2'), *valid[1:]]]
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
