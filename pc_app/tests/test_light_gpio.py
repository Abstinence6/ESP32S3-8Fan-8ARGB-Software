"""Exercise GPIO through Light's actual HTTP handler and serial transport."""
import json
from http.client import HTTPConnection
from threading import Thread
import unittest

from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial
from pc_app.tests.test_light_transport import ControllerWire


class PinWire(ControllerWire):
    def __init__(self):
        super().__init__()
        self.target = 'ESP32C6_LIGHT'
        self.mac = '123456abcdef'
        self.configured = self.effective = [-1] * 8
        self.saved = self.false_ack = self.busy = False
        self.allowed = '0,1,2,3,18,19,20,21,22,23'
        self.count = 0
        self.pc_roles = False
        self.pc_configured = self.pc_effective = [-1, -1]
        self.pwr_led_level = 'NA'
        self.status_roles = False
        self.status_configured = self.status_effective = [8]
        self.status_allowed = '0,1,2,3,8,18,19,20,21,22,23'

    def write(self, payload):
        command = payload.decode('ascii').strip()
        pins = lambda values: ','.join(map(str, values))
        if command == 'VERSION?':
            reply = f'FW VERSION=13 TARGET={self.target} PINCFG=1 USB=CDC USB_MAC={self.mac}'
            if self.pc_roles:
                reply += ' PC_GPIO=1'
            if self.status_roles:
                reply += ' STATUS_GPIO=1 STATUS_LED=1'
        elif (command == 'PINCFG?' or (command == 'PINCFG FULL?' and self.pc_roles)
              or (command == 'PINCFG ALL?' and self.status_roles)):
            full, status = command != 'PINCFG?', command == 'PINCFG ALL?'
            pending = (self.configured != self.effective or (full and self.pc_configured != self.pc_effective)
                       or (status and self.status_configured != self.status_effective))
            valid = self.saved or (status and self.status_configured != [-1])
            reply = (f'PINCFG STATE={"VALID" if valid else "EMPTY"} '
                     f'PENDING={int(pending)} ALLOWED={self.allowed} '
                     f'CONFIGURED={pins(self.configured)} EFFECTIVE={pins(self.effective)}')
            if full:
                reply += (f' PC_CONFIGURED={pins(self.pc_configured)} PC_EFFECTIVE={pins(self.pc_effective)}'
                          f' PWR_LED_LEVEL={self.pwr_led_level}')
            if status:
                reply += (f' STATUS_CONFIGURED={pins(self.status_configured)}'
                          f' STATUS_EFFECTIVE={pins(self.status_effective)} STATUS_ALLOWED={self.status_allowed}')
        elif command.startswith(('PINCFG SET ', 'PINCFG SETROLES ', 'PINCFG SETALL ')):
            if not self.false_ack and not self.busy:
                values = list(map(int, command.split()[2:]))
                self.configured = values[:8]
                if len(values) >= 10:
                    self.pc_configured = values[8:10]
                if len(values) == 11:
                    self.status_configured = values[10:]
                self.saved = True
            reply = 'ERR PINCFG OTA busy' if self.busy else 'OK PINCFG_SAVED'
        elif command == 'PINCFG REBOOT':
            reply = 'OK PINCFG_REBOOT'  # The test controls which device reconnects.
        elif command.startswith('STRIP 1 '):
            if not self.false_ack:
                self.count = int(command.split()[-1])
            reply = 'OK STRIP_SAVED'
        elif command == 'LEDS':
            reply = f'LEDCOUNTS {self.count} 0 0 0 0 0 0 0'
        else:
            size = super().write(payload)
            if command == 'ARGBSTATE?':
                self.out[0] = self.out[0].replace(b'LEDS=30', f'LEDS={self.count}'.encode('ascii'))
            return size
        self.commands.append(command)
        self.out.append((reply + '\n').encode('ascii'))
        return len(payload)


class LightGpioTest(unittest.TestCase):
    def setUp(self):
        self.wire = PinWire()
        self.serial = LightSerial(lambda: [{'device': 'COM7'}], lambda _: self.wire, timeout=.05)
        self.addCleanup(self.serial.disconnect)
        self.server = create_server(self.serial, port=0)
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.assertEqual(self.api('/api/connect', {'port': 'COM7'})[0], 200)

    def api(self, path='/api/gpio', body=None, *, origin=True):
        conn = HTTPConnection('127.0.0.1', self.server.server_port, timeout=2)
        try:
            conn.request('GET' if body is None else 'POST', path,
                         body=None if body is None else json.dumps(body),
                         headers={'Content-Type': 'application/json', **({'Origin': self.server.origin} if origin else {})})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def save(self, revision, *, pin=0, confirm=True):
        return self.api(body=dict(revision=revision, channel=1, pin=pin, confirm=confirm))

    def test_gpio_zero_save_requires_reboot_and_matches_identity_and_effective_map(self):
        status, original = self.api()
        self.assertEqual(status, 200)
        self.assertEqual(original['state'], 'EMPTY')
        status, saved = self.save(original['revision'])
        self.assertEqual(status, 200)
        mapped = [0] + [-1] * 7
        self.assertEqual((saved['configured'], saved['effective'], saved['pending']), (mapped, [-1] * 8, True))
        self.assertEqual(self.api('/api/gpio/reboot', dict(revision=saved['revision'], confirm=False))[0], 400)
        self.assertEqual(self.api('/api/gpio/reboot', dict(revision=saved['revision'], confirm=True))[0], 200)
        self.assertFalse(self.api('/api/state')[1]['connected'])
        self.assertEqual(self.api('/api/connect', {'port': 'COM7'})[0], 200)
        self.assertEqual(self.api()[1]['verification'], 'unconfirmed')
        self.api('/api/disconnect', {})
        self.wire.effective = mapped
        for mac, expected in [('abcdef123456', 'different_device'), ('123456abcdef', 'applied')]:
            self.wire.mac = mac
            self.assertEqual(self.api('/api/connect', {'port': 'COM7'})[0], 200)
            self.assertEqual(self.api()[1]['verification'], expected)
            self.api('/api/disconnect', {})

    def test_complete_map_validates_before_one_atomic_pin_save(self):
        defaults = [0, 1, 2, 3, 19, 20, 21, 22]
        self.wire.saved = True
        self.wire.configured = self.wire.effective = defaults
        path = '/api/gpio/map'
        initial = self.api()[1]['revision']
        for rejected in ([0] * 8, [1, False, *defaults[2:]], [12, *defaults[1:]], defaults[:-1]):
            with self.subTest(rejected=rejected):
                self.assertIn(self.api(path, dict(revision=initial, pins=rejected, confirm=True))[0], (400, 409))
                initial = self.api()[1]['revision']
        self.assertFalse(any(cmd.startswith('PINCFG SET') for cmd in self.wire.commands))

        swapped = [1, 0, *defaults[2:]]
        body = dict(revision=initial, pins=swapped, confirm=True)
        self.assertEqual(self.api(path, {**body, 'revision': 'stale'})[0], 409)
        body['revision'] = self.api()[1]['revision']
        status, saved = self.api(path, body)
        self.assertEqual(status, 200)
        self.assertEqual((saved['configured'], saved['effective'], saved['pending']), (swapped, defaults, True))
        self.assertEqual(self.api(path, dict(revision=saved['revision'], pins=defaults, confirm=True))[0], 409)
        self.assertEqual([cmd for cmd in self.wire.commands if cmd.startswith('PINCFG ')],
                         ['PINCFG SET 1 0 2 3 19 20 21 22'])

    def test_complete_map_ack_without_matching_readback_is_not_success(self):
        self.wire.false_ack = True
        status, result = self.api('/api/gpio/map', dict(revision=self.api()[1]['revision'],
                                                       pins=[0, 18] + [-1] * 6, confirm=True))
        self.assertEqual(status, 409)
        self.assertIn('did not confirm', result['error'])
        self.assertEqual(self.wire.commands[-2:], ['PINCFG SET 0 18 -1 -1 -1 -1 -1 -1', 'PINCFG?'])

    def test_pc_roles_revalidate_assignments_but_not_changing_sense(self):
        self.wire.pc_roles = self.wire.saved = True
        self.wire.pc_configured = self.wire.pc_effective = [-1, 23]
        self.wire.pwr_led_level = '0'
        status, read = self.api()
        self.assertEqual((status, read['pwr_led_level']), (200, 0))
        self.wire.pwr_led_level = 'NA'
        status, unsettled = self.api()
        self.assertEqual((status, unsettled['pwr_led_level']), (200, None))
        self.wire.pwr_led_level = '1'
        status, saved = self.save(unsettled['revision'])  # Sense settled; legacy ARGB-only POST preserves both roles.
        self.assertEqual(status, 200)
        self.assertEqual((saved['pc_configured'], saved['pc_effective'], saved['pwr_led_level']), ([-1, 23], [-1, 23], 1))
        self.assertEqual(self.wire.commands[-3:-1], ['PINCFG SETROLES 0 -1 -1 -1 -1 -1 -1 -1 -1 23', 'PINCFG FULL?'])

    def test_pc_role_readback_rejects_cross_map_collision(self):
        self.wire.pc_roles = self.wire.saved = True
        self.wire.configured = self.wire.effective = [0] + [-1] * 7
        self.wire.pc_configured = self.wire.pc_effective = [0, -1]
        self.assertEqual(self.api()[0], 503)
        self.assertFalse(any(command.startswith('PINCFG SET') for command in self.wire.commands))

    def test_status_gpio_default_custom_pin_and_reboot_verification(self):
        self.wire.pc_roles = self.wire.status_roles = True
        status, original = self.api()
        self.assertEqual(status, 200)
        self.assertEqual((original['state'], original['status_configured'], original['status_effective']),
                         ('VALID', [8], [8]))
        self.assertIn(8, original['status_allowed'])
        self.assertNotIn(8, original['allowed'])
        self.assertIn('PINCFG ALL?', self.wire.commands)
        status, saved = self.api('/api/gpio/map', dict(
            revision=original['revision'], pins=[-1] * 10 + [0], confirm=True))
        self.assertEqual(status, 200, saved)
        self.assertEqual((saved['status_configured'], saved['status_effective'], saved['pending']), ([0], [8], True))
        self.assertIn('PINCFG SETALL -1 -1 -1 -1 -1 -1 -1 -1 -1 -1 0', self.wire.commands)
        self.assertEqual(self.api('/api/gpio/reboot', dict(revision=saved['revision'], confirm=True))[0], 200)
        self.assertEqual(self.api('/api/connect', {'port': 'COM7'})[0], 200)
        self.assertEqual(self.api()[1]['verification'], 'unconfirmed')
        self.api('/api/disconnect', {})
        self.wire.status_effective = [0]
        self.assertEqual(self.api('/api/connect', {'port': 'COM7'})[0], 200)
        self.assertEqual(self.api()[1]['verification'], 'applied')

    def test_waveshare_gpio14_power_led_requires_advertised_pin_and_reboot(self):
        self.wire.pc_roles = self.wire.status_roles = self.wire.saved = True
        self.wire.configured = self.wire.effective = [0, 1, 2, 3, 19, 20, 21, 22]
        self.wire.pc_configured = self.wire.pc_effective = [18, 23]
        desired = self.wire.configured + [18, 14, 8]
        original = self.api()[1]
        self.assertNotIn(14, original['allowed'])
        self.assertEqual(self.api('/api/gpio/map', dict(
            revision=original['revision'], pins=desired, confirm=True))[0], 409)
        self.assertFalse(any(cmd.startswith('PINCFG SET') for cmd in self.wire.commands))
        self.wire.allowed = '0,1,2,3,14,18,19,20,21,22,23'
        self.wire.status_allowed = '0,1,2,3,8,14,18,19,20,21,22,23'
        status, original = self.api()
        self.assertEqual(status, 200, original)
        self.assertIn(14, original['allowed'])
        status, saved = self.api('/api/gpio/map', dict(
            revision=original['revision'], pins=desired, confirm=True))
        self.assertEqual(status, 200, saved)
        self.assertEqual((saved['pc_configured'], saved['pc_effective']), ([18, 14], [18, 23]))
        self.assertIn('PINCFG SETALL 0 1 2 3 19 20 21 22 18 14 8', self.wire.commands)
        self.assertEqual(self.api('/api/gpio/reboot', dict(revision=saved['revision'], confirm=True))[0], 200)
        self.wire.pc_effective = [18, 14]
        self.assertEqual(self.api('/api/connect', {'port': 'COM7'})[0], 200)
        status, applied = self.api()
        self.assertEqual(status, 200, applied)
        self.assertEqual(applied['pc_effective'], [18, 14])
        self.assertEqual(applied['verification'], 'applied')

    def test_argb_only_and_ten_role_saves_preserve_status_gpio(self):
        self.wire.pc_roles = self.wire.status_roles = self.wire.saved = True
        self.wire.pc_configured = self.wire.pc_effective = [18, 23]
        self.wire.status_configured = self.wire.status_effective = [8]
        status, saved = self.save(self.api()[1]['revision'])
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved['pc_configured'], [18, 23])
        self.assertEqual(saved['status_configured'], [8])
        self.assertIn('PINCFG SETALL 0 -1 -1 -1 -1 -1 -1 -1 18 23 8', self.wire.commands)
        self.wire.effective = self.wire.configured.copy()
        status, saved = self.api('/api/gpio/map', dict(
            revision=self.api()[1]['revision'], pins=[1] + [-1] * 7 + [18, 23], confirm=True))
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved['status_configured'], [8])
        self.assertIn('PINCFG SETALL 1 -1 -1 -1 -1 -1 -1 -1 18 23 8', self.wire.commands)

    def test_status_gpio_rejects_collisions_and_requires_reboot_before_role_transfer(self):
        self.wire.pc_roles = self.wire.status_roles = self.wire.saved = True
        self.wire.status_configured = self.wire.status_effective = [23]
        for rejected in ([8] + [-1] * 9 + [23], [-1] * 10 + [12],
                         [0] + [-1] * 9 + [0], [-1] * 8 + [18, -1, 18],
                         [23] + [-1] * 10, [-1] * 8 + [23, -1, -1]):
            with self.subTest(pins=rejected):
                status, _ = self.api('/api/gpio/map', dict(
                    revision=self.api()[1]['revision'], pins=rejected, confirm=True))
                self.assertEqual(status, 409)
        self.assertFalse(any(command.startswith('PINCFG SET') for command in self.wire.commands))
        status, disabled = self.api('/api/gpio/map', dict(
            revision=self.api()[1]['revision'], pins=[-1] * 11, confirm=True))
        self.assertEqual(status, 200, disabled)
        self.assertEqual((disabled['status_configured'], disabled['status_effective']), ([-1], [23]))
        self.assertEqual(self.api('/api/gpio/map', dict(
            revision=disabled['revision'], pins=[23] + [-1] * 10, confirm=True))[0], 409)
        self.assertEqual(self.api('/api/gpio/reboot', dict(
            revision=self.api()[1]['revision'], confirm=True))[0], 200)
        self.wire.status_effective = [-1]
        self.assertEqual(self.api('/api/connect', {'port': 'COM7'})[0], 200)
        status, saved = self.save(self.api()[1]['revision'], pin=23)
        self.assertEqual(status, 200, saved)
        self.assertEqual((saved['configured'][0], saved['status_configured']), (23, [-1]))

    def test_status_gpio_save_requires_matching_readback_and_current_revision(self):
        self.wire.pc_roles = self.wire.status_roles = self.wire.saved = True
        original = self.api()[1]
        self.wire.status_configured = self.wire.status_effective = [23]
        self.assertEqual(self.api('/api/gpio/map', dict(
            revision=original['revision'], pins=[-1] * 11, confirm=True))[0], 409)
        self.assertFalse(any(command.startswith('PINCFG SET') for command in self.wire.commands))
        self.wire.false_ack = True
        status, result = self.api('/api/gpio/map', dict(
            revision=self.api()[1]['revision'], pins=[-1] * 11, confirm=True))
        self.assertEqual(status, 409, result)
        self.assertIn('did not confirm', result['error'])

    def test_status_gpio_malformed_and_colliding_readback_closes_connection(self):
        self.wire.pc_roles = self.wire.status_roles = self.wire.saved = True
        cases = (
            {'status_allowed': '0,8,12'}, {'status_allowed': '0,8,8'},
            {'status_configured': [12]}, {'status_effective': [12]},
            {'status_configured': [8, 23]}, {'status_effective': []},
            {'configured': [0] + [-1] * 7, 'status_configured': [0]},
            {'pc_effective': [18, -1], 'status_effective': [18]},
        )
        for changes in cases:
            with self.subTest(changes=changes):
                original = {key: getattr(self.wire, key) for key in changes}
                for key, value in changes.items():
                    setattr(self.wire, key, value)
                self.assertEqual(self.api()[0], 503)
                self.assertFalse(self.api('/api/state')[1]['connected'])
                for key, value in original.items():
                    setattr(self.wire, key, value)
                self.assertEqual(self.api('/api/connect', {'port': 'COM7'})[0], 200)
        self.assertFalse(any(command.startswith('PINCFG SET') for command in self.wire.commands))

    def test_old_firmware_rejects_status_role_writes_without_sending_new_commands(self):
        for pc_roles in (False, True):
            with self.subTest(pc_roles=pc_roles):
                self.wire.pc_roles = pc_roles
                status, _ = self.api('/api/gpio/map', dict(
                    revision=self.api()[1]['revision'], pins=[-1] * 10 + [8], confirm=True))
                self.assertEqual(status, 409)
        self.assertFalse(any(command.startswith('PINCFG SET') for command in self.wire.commands))
        self.assertNotIn('PINCFG ALL?', self.wire.commands)

    def test_stale_and_invalid_selections_do_not_write(self):
        self.wire.target = 'ESP32C3_LIGHT'
        self.assertEqual(self.api(), (200, {'supported': False}))
        self.assertNotIn('PINCFG?', self.wire.commands)
        self.wire.target = 'ESP32C6_LIGHT'
        revision = self.api()[1]['revision']
        self.assertEqual(self.api(body=dict(revision=revision, channel=1, pin=0, confirm=True), origin=False)[0], 403)
        self.assertEqual(self.save(revision, confirm=False)[0], 400)
        self.assertEqual(self.save(revision, pin=12)[0], 409)
        revision = self.api()[1]['revision']
        self.wire.saved = True
        self.wire.configured = self.wire.effective = [-1, 0] + [-1] * 6
        self.assertEqual(self.save(revision)[0], 409)
        self.assertEqual(self.save(self.api()[1]['revision'])[0], 409)
        revision = self.api()[1]['revision']
        self.api('/api/disconnect', {})
        self.api('/api/connect', {'port': 'COM7'})
        self.assertEqual(self.save(revision, pin=18)[0], 409)
        self.assertFalse(any(cmd.startswith('PINCFG ') for cmd in self.wire.commands))

    def test_save_ack_without_matching_readback_is_not_success(self):
        self.wire.false_ack = True
        status, result = self.save(self.api()[1]['revision'])
        self.assertEqual(status, 409)
        self.assertIn('did not confirm', result['error'])
        self.assertEqual(self.wire.commands[-2:], ['PINCFG SET 0 -1 -1 -1 -1 -1 -1 -1', 'PINCFG?'])

    def test_malformed_pin_readback_fails_closed(self):
        self.wire.allowed = '0,12,18'
        self.assertEqual(self.api()[0], 503)
        self.assertFalse(self.api('/api/state')[1]['connected'])
        self.assertTrue(self.wire.closed)

    def test_firmware_ota_refusal_leaves_configuration_unchanged(self):
        self.wire.busy = True
        self.assertEqual(self.save(self.api()[1]['revision'])[0], 409)
        self.assertEqual(self.api()[1]['state'], 'EMPTY')

    def test_strict_known_count_setup_can_initialize_effective_zone_with_zero_leds(self):
        self.wire.saved = True
        self.wire.configured = self.wire.effective = [0] + [-1] * 7
        self.assertFalse(self.api('/api/state')[1]['channels'][0]['available'])
        body = dict(revision=self.api()[1]['revision'], channel=2, count=12, confirm=True)
        self.assertEqual(self.api('/api/gpio/count', body)[0], 409)
        self.assertFalse(any(cmd.startswith('STRIP ') for cmd in self.wire.commands))
        body.update(revision=self.api()[1]['revision'], channel=1)
        self.wire.false_ack = True
        self.assertEqual(self.api('/api/gpio/count', body)[0], 409)
        body.update(revision=self.api()[1]['revision'])
        self.wire.false_ack = False
        self.assertEqual(self.api('/api/gpio/count', body)[1]['count'], 12)
        self.assertTrue(self.api('/api/state')[1]['channels'][0]['available'])
        self.assertIn('STRIP 1 12', self.wire.commands)
        self.assertFalse(any(cmd.startswith(('BRIGHT ', 'REVERSE ')) for cmd in self.wire.commands))

    def test_default_map_with_zero_counts_reads_and_updates_only_the_chosen_fields(self):
        defaults = [0, 1, 2, 3, 19, 20, 21, 22]
        self.wire.saved = True  # Both persisted and firmware-provided maps report VALID on the wire.
        self.wire.configured = self.wire.effective = defaults
        status, initial = self.api()
        self.assertEqual(status, 200)
        self.assertEqual((initial['configured'], initial['effective']), (defaults, defaults))
        self.assertEqual(initial['counts'], [0] * 8)
        status, count = self.api('/api/gpio/count', dict(revision=initial['revision'], channel=1, count=9, confirm=True))
        self.assertEqual(status, 200)
        self.assertEqual(count['counts'], [9] + [0] * 7)
        status, saved = self.save(count['revision'], pin=18)
        self.assertEqual(status, 200)
        self.assertEqual((saved['configured'], saved['effective'], saved['pending']), ([18] + defaults[1:], defaults, True))
        self.assertEqual([cmd for cmd in self.wire.commands if cmd.startswith(('STRIP ', 'PINCFG ', 'REVERSE ', 'BRIGHT '))],
                         ['STRIP 1 9', 'PINCFG SET 18 1 2 3 19 20 21 22'])
