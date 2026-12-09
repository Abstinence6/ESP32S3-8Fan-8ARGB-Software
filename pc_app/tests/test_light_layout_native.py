"""Public Light layout initialization against production C6 firmware over a PTY."""
from copy import deepcopy
import hashlib
import json
import os
import shutil
import unittest

from pc_app.light import layout
from pc_app.light.transport import RequestError
from pc_app.tests import test_light_c6_pty as pty_fixture


@unittest.skipUnless(
    os.name == 'posix' and os.getenv('LIGHT_C6_FIRMWARE_ROOT') and shutil.which('g++'),
    'Set LIGHT_C6_FIRMWARE_ROOT on POSIX with g++ for production C6 layout initialization',
)
class NativeLayoutInitializationTest(unittest.TestCase):
    controller = pty_fixture.C6PtyTest.controller

    def assert_scoped_snapshot(self, encoded):
        document = layout.decode(encoded)
        self.assertEqual(set(document), {'version', 'scope', 'settings'})
        self.assertEqual(document['version'], 1)
        self.assertEqual(document['scope'], 'light')
        self.assertEqual(set(document['settings']), {
            layout.GEOMETRY, layout.XY, layout.SIZES, layout.GROUP_NAMES,
            layout.ARGB_MASK, *layout.ARGB_NAMES,
        })
        self.assertEqual(len(document['settings']), 13)
        geometry = json.loads(document['settings'][layout.GEOMETRY])
        self.assertTrue(all('airflow' not in row for row in geometry['fans']))
        return document

    def hardware_snapshot(self, controller):
        session = controller.state()['session']
        return {
            'pins': controller.raw_console('PINCFG FULL?', session)['lines'],
            'counts': controller.raw_console('LEDS', session)['lines'],
            'lighting': controller.raw_console('ARGBSTATE?', session)['lines'],
            'budget': controller.raw_console('ARGBSTATUS', session)['lines'],
            'policy': controller.raw_console('PCPOLICY?', session)['lines'],
            'xyz': controller.lighting('spatial_read', {}, session=session),
        }

    def test_public_initial_save_readback_reconnect_and_stale_empty_do_not_change_hardware(self):
        from serial import Serial

        commands = []

        class ObservedSerial(Serial):
            def write(self, payload):
                commands.append(payload.decode('ascii').strip())
                return super().write(payload)

        with self.controller(ObservedSerial, '--finite-cdc') as (controller, port):
            controller.connect(port)
            controller.apply(1, 'rgb', '#112233')
            controller.apply(1, 'brightness', 64)
            session = controller.state()['session']
            xyz = controller.lighting('spatial_read', {}, session=session)
            controller.lighting('spatial_set', {
                'revision': xyz['revision'], 'box': [391, 205, 325],
                'channels': [dict(channel=1, kind='FAN', center=[199, 99, 181],
                                  u=[1000, 0, 0], v=[0, 0, 1000], size=120)],
            }, session=session)
            before = self.hardware_snapshot(controller)
            commands.clear()
            initial = controller.layout()
            self.assertTrue(initial['supported'])
            self.assertTrue(initial['writable'])
            self.assertTrue(initial['empty'])
            self.assertEqual(initial['revision'], hashlib.sha256(b'').hexdigest())
            self.assertFalse(any(command.startswith(('META BEGIN ', 'META CHUNK ', 'META COMMIT '))
                                 for command in commands))
            names = deepcopy(initial['layout']['argb_names'])
            names[0] = 'Верхній вентилятор'
            commands.clear()
            saved = controller.save_layout(initial['revision'], {
                'argb_names': names, 'argb_mask': 3,
                'geometry': {'dimensions': [600, 300, 500]},
            })
            self.assertFalse(saved['empty'])
            self.assertTrue(saved['writable'])
            self.assertEqual(saved['layout']['argb_names'], names)
            self.assertEqual(saved['layout']['argb_mask'], 3)
            self.assertEqual(saved['layout']['geometry']['dimensions'], [600, 300, 500])
            self.assertEqual(sum(command.startswith('META BEGIN 0 ') for command in commands), 1)
            self.assertEqual(sum(command.startswith('META COMMIT ') for command in commands), 1)
            self.assertTrue(all(command == 'VERSION?' or command == 'META?' or command.startswith('META ')
                                for command in commands), commands)
            encoded = layout.read_snapshot(controller)
            self.assert_scoped_snapshot(encoded)
            self.assertEqual(saved['revision'], hashlib.sha256(encoded).hexdigest())
            self.assertEqual(controller.layout(), saved)
            self.assertEqual(self.hardware_snapshot(controller), before)

            controller.disconnect()
            controller.connect(port)
            self.assertEqual(controller.layout(), saved)
            self.assertEqual(layout.read_snapshot(controller), encoded)
            self.assertEqual(self.hardware_snapshot(controller), before)
            commands.clear()
            with self.assertRaisesRegex(RequestError, 'changed'):
                controller.save_layout(initial['revision'], {'argb_mask': 1})
            self.assertFalse(any(command.startswith('META BEGIN ') for command in commands))
            self.assertEqual(layout.read_snapshot(controller), encoded)
            self.assertEqual(self.hardware_snapshot(controller), before)

    def test_unchanged_initial_draft_commits_and_unsupported_nonempty_bytes_are_not_overwritten(self):
        from serial import Serial

        commands = []

        class ObservedSerial(Serial):
            def write(self, payload):
                commands.append(payload.decode('ascii').strip())
                return super().write(payload)

        with self.controller(ObservedSerial, '--finite-cdc') as (controller, port):
            controller.connect(port)
            initial = controller.layout()
            self.assertTrue(initial['empty'])
            commands.clear()
            saved = controller.save_layout(initial['revision'], {
                'argb_mask': initial['layout']['argb_mask'],
            })
            self.assertFalse(saved['empty'])
            self.assertEqual(saved['layout'], initial['layout'])
            self.assertEqual(sum(command.startswith('META BEGIN 0 ') for command in commands), 1)
            self.assertEqual(sum(command.startswith('META COMMIT ') for command in commands), 1)
            encoded = layout.read_snapshot(controller)
            self.assert_scoped_snapshot(encoded)

            # The firmware intentionally stores opaque bytes. A valid META CRC
            # must not make unknown nonempty desktop formats eligible for seeding.
            unsupported = b'opaque snapshot from an unsupported desktop format'
            layout.write_snapshot(controller, encoded, unsupported)
            state = controller.layout()
            self.assertTrue(state['supported'])
            self.assertFalse(state['writable'])
            self.assertIsNone(state['layout'])
            commands.clear()
            with self.assertRaises(RequestError):
                controller.save_layout(initial['revision'], {'argb_mask': 1})
            self.assertFalse(any(command.startswith('META BEGIN ') for command in commands))
            self.assertEqual(layout.read_snapshot(controller), unsupported)


if __name__ == '__main__':
    unittest.main()
