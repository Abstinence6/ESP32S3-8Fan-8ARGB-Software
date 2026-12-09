"""Test named profiles through the production HTTP and serialized wire layers."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial
from pc_app.tests.test_light_transport import ControllerWire


PROFILE_API = '/api/argb/profiles'


class ProfileWire(ControllerWire):
    def __init__(self):
        super().__init__()
        self.second = True
        self.groups = {}
        self.owners = {}
        self.fx = {}
        self.caps = 'ARGB_RGB=1 FX=1 FXMAX=30 FXGROUP=1 FXLAYOUT=24'

    def write(self, payload):
        verb, *args = payload.decode().split()
        if verb == 'VERSION?':
            self.commands.append('VERSION?')
            self.out.append(f'FW VERSION=13 SERIAL=8 {self.caps}\n'.encode())
            return len(payload)
        if verb == 'FX?':
            self.commands.append(payload.decode().strip())
            self.out.append((self.fx[int(args[0])] + '\n').encode())
            return len(payload)
        if verb == 'FXGROUP?':
            self.commands.append(payload.decode().strip())
            self.out.append((self.groups[int(args[0])] + '\n').encode())
            return len(payload)
        if verb == 'FXGROUP' and args[0] == 'SET':
            self.commands.append(payload.decode().strip())
            slot, layout, gap, fade, reverse, mode, *tail = map(int, args[1:])
            r1, r2 = tail[:3], tail[3:6]
            speed, bright, direction, count = tail[6:10]
            members, angles = tail[10:10 + count], tail[10 + count:18 + count]
            xy = tail[18 + count:]
            self.asserted = (slot, fade, members)
            self.owners = {ch: owner for ch, owner in self.owners.items() if owner != slot}
            self.owners.update(dict.fromkeys(members, slot))
            self.groups[slot] = self.group(slot, members, layout, bright, angles, xy, mode, gap, reverse, speed, direction, r1, r2)
            self.out.append(b'OK FXGROUP\n')
            return len(payload)
        if verb == 'STRIPCFG?' and args == ['2']:
            # This fixture provisions CH2 as well as the base wire's CH1. Both
            # expose only legacy channel state, so optional config is unsupported.
            self.commands.append(payload.decode().strip())
            self.out.append(b'ERR unknown command\r\n')
            return len(payload)
        size = super().write(payload)
        if verb in ('OFF', 'RAINBOW', 'LED'):
            self.owners.pop(1, None)
        if verb == 'ARGBSTATE?':
            rows = list(self.out)
            offset = 8 + (not self.drop_end)
            for ch in (1, 2):
                if ch == 2 and not self.second:
                    continue
                owner = self.owners.get(ch, 0)
                mode, bright = (self.mode, self.brightness) if ch == 1 else (1, 88)
                if owner:
                    mode = 4
                    bright = int(dict(t.split('=', 1) for t in self.groups[owner].split()[1:])['BRIGHT'])
                rgb = ','.join(map(str, self.color)) if ch == 1 else '44,55,66'
                rows[-offset + ch - 1] = f'ARGBZONE CH={ch} MODE={mode} BRIGHT={bright} LEDS=30 GROUP={owner} RGB={rgb}\n'.encode()
            self.out.clear()
            self.out.extend(rows)
        return size

    @staticmethod
    def group(slot, members, layout=0, bright=70, angles=None, xy=(), mode=2, gap=0, reverse=0,
              speed=3, direction=0, r1=(1, 2, 3), r2=(4, 5, 6), active=None):
        csv = lambda cells: ','.join(map(str, cells))
        bits = sum(1 << (ch - 1) for ch in members) if active is None else active
        return (f'FXGROUP ID={slot} ACTIVE={bits} BOOT=0 LAYOUT={layout} GAP={gap} REVERSE={reverse} '
                f'MODE={mode} SPEED={speed} BRIGHT={bright} DIR={direction} R1={csv(r1)} R2={csv(r2)} '
                f'CHANNELS={csv(members)} ANGLES={csv(angles or [0] * 8)}' + (f' XY={csv(xy)}' if xy else ''))

    def writes(self):
        return [command for command in self.commands if command.startswith(('OFF ', 'BRIGHT ', 'LED ', 'RAINBOW ', 'FX ', 'FXGROUP '))]


class ProfileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(TemporaryDirectory())
        self.path = Path(self.tmp) / 'profiles.json'
        self.wire = ProfileWire()
        self.serial = LightSerial(lambda: [{'device': 'COM7'}], lambda _: self.wire, timeout=.02)
        self.addCleanup(self.serial.disconnect)
        self.serial.connect('COM7')
        self.session = self.serial.state()['session']
        self.start_server()

    def start_server(self):
        self.server = create_server(self.serial, port=0, profiles_path=self.path)
        self.origin = self.server.origin
        self.thread = Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01})
        self.thread.start()
        self.addCleanup(self.stop_server, self.server, self.thread)

    @staticmethod
    def stop_server(server, thread):
        server.shutdown()
        thread.join()
        server.server_close()

    def http(self, path, body=None, session=None):
        headers = {'Origin': self.origin, 'Content-Type': 'application/json'}
        if session is not None:
            headers['X-Light-USB-Session'] = session
        request = Request(self.origin + path, None if body is None else json.dumps(body).encode(), headers)
        try:
            response = urlopen(request, timeout=3)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    def action(self, verb, *, online=True, session=None, **args):
        return self.http(PROFILE_API, {'action': verb, 'value': args}, (session or self.session) if online else None)

    def capture(self, channels=None, mask=1):
        return self.action('create', name='Мій <профіль>', channels=channels or [1], mask=mask)

    @staticmethod
    def entry(result):
        return {key: result['profile'][key] for key in ('id', 'revision')}

    def test_named_crud_survives_server_restart_without_writing_device(self):
        status, created = self.capture()
        self.assertEqual(status, 200, created)
        self.assertEqual(created['profile']['channels'], [1])
        self.assertEqual(created['profile']['name'], 'Мій <профіль>')
        self.assertEqual(self.wire.writes(), [])
        self.assertEqual(self.action('create', name='мІЙ <ПРОФІЛЬ>', channels=[1], mask=1)[0], 409)
        self.wire.color = (9, 7, 5)
        status, updated = self.action('update', **self.entry(created), channels=[1], mask=1, confirm=True)
        self.assertEqual(status, 200, updated)
        self.assertEqual(self.action('delete', online=False, **self.entry(created), confirm=True)[0], 409)
        self.serial.disconnect()
        status, renamed = self.action('rename', online=False, **self.entry(updated), name='Вечір')
        self.assertEqual(status, 200, renamed)
        self.stop_server(self.server, self.thread)
        self.start_server()
        _, state = self.http('/api/state')
        self.assertEqual([x['name'] for x in state['argb_profiles'] if not x['builtin']], ['Вечір'])
        self.assertEqual(self.action('delete', online=False, **self.entry(renamed), confirm=False)[0], 400)
        self.assertEqual(self.action('delete', online=False, **self.entry(renamed), confirm=True)[0], 200)
        self.assertEqual(self.wire.writes(), [])

    def test_apply_only_captured_visible_channels_and_checks_fresh_readback(self):
        status, created = self.capture()
        self.assertEqual(status, 200, created)
        target = dict(**self.entry(created), channels=[1], mask=3, confirm=True)
        self.wire.color, self.wire.brightness = (4, 5, 6), 99
        self.wire.fail_brightness = True
        status, result = self.action('apply', **target)
        self.assertEqual(status, 409, result)
        self.assertNotIn('verified', result)
        self.assertEqual(result['profile_apply']['zones'], [dict(channel=1, state='failed')])
        self.assertFalse(result['profile_apply']['complete'])
        self.wire.fail_brightness = False
        status, result = self.action('apply', **target)
        self.assertEqual(status, 200, result)
        self.assertEqual(result['verified'], [1])
        self.assertEqual(self.wire.writes(), ['LED 1 1 2 3', 'BRIGHT 1 70', 'BRIGHT 1 70'])
        self.assertEqual(self.wire.commands[-4:], ['VERSION?', 'ARGBSTATE?', 'BRIGHT 1 70', 'ARGBSTATE?'])

    def test_rejects_unconfirmed_stale_hidden_and_changed_scope(self):
        status, created = self.capture()
        self.assertEqual(status, 200, created)
        target = dict(**self.entry(created), channels=[1], mask=1, confirm=True)
        before = list(self.wire.commands)
        for session, override in [(None, {'confirm': False}), ('a' * 32, {}), (None, {'channels': [2]})]:
            with self.subTest(session=session, override=override):
                self.assertGreaterEqual(self.action('apply', session=session, **{**target, **override})[0], 400)
        self.assertEqual(self.action('apply', online=False, **target)[0], 400)
        self.assertEqual(self.wire.commands, before)
        self.assertEqual(self.action('apply', **{**target, 'mask': 2})[0], 409)
        self.assertEqual(self.capture([1], mask=3)[0], 409)
        self.assertEqual(self.wire.writes(), [])

    def test_refuses_group_crossing_visibility_scope(self):
        self.wire.owners = {1: 3, 2: 3}
        self.wire.groups[3] = self.wire.group(3, [2, 1])
        self.assertEqual(self.capture()[0], 409)
        self.assertEqual(self.wire.writes(), [])


    def test_restores_group_order_and_spatial_effect_without_boot_write(self):
        self.wire.owners = {1: 3, 2: 3}
        angles = list(range(8))
        xy = [v for ch in range(8) for v in (40 + ch, 50 + ch)]
        self.wire.groups[3] = self.wire.group(3, [2, 1], 11, angles=angles, xy=xy)
        status, profile = self.capture([1, 2], mask=3)
        self.assertEqual(status, 200, profile)
        self.wire.groups[3] = self.wire.group(3, [1, 2], 11, angles=angles, xy=xy)
        status, result = self.action('apply', **self.entry(profile), channels=[1, 2], mask=3, confirm=True)
        self.assertEqual(status, 200, result)
        self.assertEqual(result['verified'], [1, 2])
        self.assertEqual(self.wire.asserted, (3, 0, [2, 1]))
        self.assertEqual(len(self.wire.writes()), 1)

    def test_incomplete_capture_does_not_create_profile(self):
        self.wire.drop_end = True
        self.assertEqual(self.capture()[0], 503)
        self.assertFalse(self.path.exists())
        self.assertTrue(self.wire.closed)


@unittest.skipUnless(os.name == 'posix' and os.environ.get('LIGHT_C6_FIRMWARE_ROOT'),
                     'set LIGHT_C6_FIRMWARE_ROOT for production C6 console coverage')
class NativeProfileTest(unittest.TestCase):
    def test_browser_imported_partial_spatial_group_and_native_override(self):
        from playwright.sync_api import expect, sync_playwright  # pyright: ignore[reportMissingImports]
        from serial import Serial
        from pc_app.case_layout import DEFAULT_POSITIONS, default_group
        from pc_app.tests import test_light_c6_pty

        commands = []

        class ObservedSerial(Serial):
            def write(self, data):
                commands.append(data.decode().strip())
                return super().write(data)

        directory = Path(self.enterContext(TemporaryDirectory()))
        effect = dict(mode=30, primary=[1, 2, 3], secondary=[4, 5, 6], speed=6, brightness=81,
                      direction=1, boot=True)
        config = {**default_group(), 'channels': [2, 1], 'layout': 24, 'mode': 30, 'boot': True}
        pos = [list(p) for p in DEFAULT_POSITIONS]
        group = dict(name='Spiral', config=config, active=2, angles=[a for _, _, a in pos], geometry=[p[:2] for p in pos])
        snapshot = dict(version=2, channels=[dict(mode='native', brightness=81, effect=effect),
                                            dict(mode='group', brightness=64, group=3)] + [None] * 6,
                        groups=[None, None, group] + [None] * 5, host={'kind': 'none'}, reactive_slots=[''] * 8,
                        audio_capture=False)
        with test_light_c6_pty.C6PtyTest().controller(
                ObservedSerial, '--finite-cdc', waveshare=True,
                build_flags=('-DFANARGB_LIGHT_OTA_VERSION=11',)) as (controller, port), \
                create_server(controller, port=0, profiles_path=directory / 'profiles.json') as server, \
                sync_playwright() as playwright:
            controller.connect(port)
            controller.lighting('effect', {'channel': 1, **{k: v for k, v in effect.items() if k != 'boot'}})
            session = controller.state()['session']
            thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
            thread.start()
            try:
                browser = playwright.chromium.launch()
                page = browser.new_page(viewport={'width': 390, 'height': 844}, reduced_motion='reduce')
                response = page.goto(server.origin)
                assert response is not None
                self.assertIn("default-src 'self'", response.headers['content-security-policy'])
                expect(page.locator('#controller-summary')).to_contain_text('OTA: 11')
                page.locator('#argb-profile-select').select_option('action:manage')
                dialog = page.locator('#argb-profile-dialog')
                before = len(commands)
                dialog.locator('#argb-profile-file').set_input_files(dict(
                    name='main.json', mimeType='application/json', buffer=json.dumps({'Main': snapshot}).encode()))
                expect(dialog).to_contain_text('порядок 02 → 01 · активні 02')
                expect(dialog).to_contain_text('Прапорці запуску після перезавантаження не переносяться')
                if screenshots := os.environ.get('LIGHT_PROFILE_SCREENSHOTS'):
                    page.screenshot(path=str(Path(screenshots) / 'profile-import-native-390.png'))
                dialog.get_by_role('button', name='Імпортувати', exact=True).click()
                dialog.get_by_role('button', name='Застосувати: Main', exact=True).click()
                expect(dialog).to_contain_text('Main · ARGB 01, 02')
                self.assertFalse(any(line.startswith(('FX ', 'FXGROUP ', 'BRIGHT ')) for line in commands[before:]))
                with page.expect_response(lambda r: r.url.endswith(PROFILE_API) and r.request.method == 'POST') as reply:
                    dialog.get_by_role('button', name='Застосувати', exact=True).click()
                self.assertEqual(reply.value.request.all_headers()['x-light-usb-session'], session)
                self.assertEqual(reply.value.json(), {'verified': [1, 2]})
                expect(page.locator('#argb-profile-status')).to_contain_text('Застосовано')
                browser.close()
            finally:
                server.shutdown()
                thread.join()
            start = next(i for i in range(before, len(commands)) if commands[i].startswith('FXGROUP SET '))
            affected = commands[start - 4:start + 5]
            self.assertEqual([line.split()[0] for line in affected],
                             ['VERSION?', 'ARGBSTATE?', 'FXGROUP?', 'FX?', 'FXGROUP', 'FX', 'ARGBSTATE?', 'FXGROUP?', 'FX?'])
            self.assertIn('FX SET 1 30 1 2 3 4 5 6 6 81 1', affected)
            self.assertIn('FXGROUP SET 3 24 0 0 0 30 20 160 255 255 50 140 3 64 0 2 2 1 ', affected[4])
            self.assertEqual([line for line in commands[before:] if line.split()[0] not in
                              {'VERSION?', 'ARGBSTATE?', 'ARGBSTATUS', 'OTA?', 'FX?', 'FXGROUP?', 'WIFI?',
                               'LEDS', 'STRIPCFG?', 'FANLED?', 'PCHEARTBEAT'}], affected[4:6])
            scene = controller.argb_profile(session, [1, 2], 3)
            self.assertEqual(scene['groups'][0]['positions'], pos)
            self.assertEqual(scene['groups'][0]['active'], 2)
            self.assertEqual(scene['zones'][0]['effect'], 'native')

    def test_native_fx_and_spatial_group_roundtrip_on_c6_pty(self):
        from serial import Serial
        from pc_app.case_layout import DEFAULT_POSITIONS, default_group
        from pc_app.tests import test_light_c6_pty

        commands = []

        class ObservedSerial(Serial):
            def write(self, data):
                commands.append(data.decode().strip())
                return super().write(data)

        with test_light_c6_pty.C6PtyTest().controller(ObservedSerial, '--finite-cdc') as (controller, port):
            controller.connect(port)
            fx = dict(channel=1, mode=20, primary=[1, 2, 3], secondary=[4, 5, 6], speed=5,
                      brightness=81, direction=1)
            controller.lighting('effect', fx)
            controller.apply(2, 'rgb', '#123456')
            session = controller.state()['session']
            native = controller.argb_profile(session, [1], 1)
            controller.apply(1, 'power', False)
            before = len(commands)
            controller.argb_profile(session, [1], 1, native)
            self.assertEqual(commands[before:], ['VERSION?', 'ARGBSTATE?', 'FX SET 1 20 1 2 3 4 5 6 5 81 1',
                                                 'ARGBSTATE?', 'FX? 1'])
            self.assertEqual(controller.state()['channels'][1]['color'], '#123456')
            group = dict(slot=3, group={**default_group(), 'channels': [2, 1], 'layout': 11},
                         positions=[list(p) for p in DEFAULT_POSITIONS])
            controller.lighting('group_set', group)
            scene = controller.argb_profile(session, [1, 2], 3)
            controller.lighting('group_stop', {'slot': 3})
            before = len(commands)
            controller.argb_profile(session, [1, 2], 3, scene)
            self.assertEqual([line.split()[0] for line in commands[before:]],
                             ['VERSION?', 'ARGBSTATE?', 'FXGROUP?', 'FXGROUP', 'ARGBSTATE?', 'FXGROUP?'])
            self.assertEqual(scene['groups'][0]['group']['channels'], [2, 1])
