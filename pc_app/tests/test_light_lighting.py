"""Exercise lighting commands against an independent transcript-style controller."""
import unittest

from pc_app.case_layout import DEFAULT_POSITIONS, default_group
from pc_app.light.transport import LightSerial, RequestError
from pc_app.tests.test_light_transport import ControllerWire


class LightingWire(ControllerWire):
    def __init__(self):
        super().__init__()
        self.fx = 'MODE=1 R1=20,160,255 R2=255,50,140 SPEED=3 BRIGHT=64 DIR=0 BOOT=0 ACTIVE=0 GROUP=0'
        self.group = 'ACTIVE=0 BOOT=0 LAYOUT=0 GAP=0 REVERSE=0 MODE=1 SPEED=3 BRIGHT=64 DIR=0 R1=20,160,255 R2=255,50,140 CHANNELS= ANGLES=0,0,0,0,0,0,0,0'
        self.strip = 'LEDS=30 REVERSE=0 BRIGHT=70'
        self.apply_changes = True
        self.bad_readback_target = False

    def write(self, payload):
        text = payload.decode('ascii').strip()
        verb, *args = text.split()
        if verb not in ('VERSION?', 'FX?', 'FX', 'FXGROUP?', 'FXGROUP', 'LEDCAL', 'IDENTIFY',
                        'STRIPCFG?', 'ARGBSTATUS', 'STRIP', 'REVERSE', 'BRIGHT', 'WIFI'):
            return super().write(payload)
        self.commands.append(text)
        if text == 'VERSION?':
            reply = 'FW VERSION=13 SERIAL=8 TARGET=ESP32C6_LIGHT NETCFG=1 FX=1 FXLAYOUT=24 FXMAX=30 FXGROUP=1 IDENTIFY=1 LEDCAL=1'
        elif verb == 'FX?':
            reply = f'FX CH={2 if self.bad_readback_target else args[0]} {self.fx}'
        elif verb == 'FX':
            assert args == ['SET', '1', '20', '1', '2', '3', '4', '5', '6', '5', '81', '1'], text
            if self.apply_changes:
                self.fx = 'MODE=20 R1=1,2,3 R2=4,5,6 SPEED=5 BRIGHT=81 DIR=1 BOOT=0 ACTIVE=1 GROUP=0'
            reply = 'OK FX'
        elif verb == 'FXGROUP?':
            reply = f'FXGROUP ID={args[0]} {self.group}'
        elif verb == 'FXGROUP':
            assert args[1] == '3', text
            if args[0] == 'SET':
                xy = ','.join(str(n) for x, y, _ in DEFAULT_POSITIONS for n in (x, y))
                assert args == ('SET 3 11 0 1200 0 2 20 160 255 255 50 140 3 64 0 1 1'.split()
                                + ['0'] * 8 + xy.split(',')), text
                self.group = 'ACTIVE=1 BOOT=0 LAYOUT=11 GAP=0 REVERSE=0 MODE=2 SPEED=3 BRIGHT=64 DIR=0 R1=20,160,255 R2=255,50,140 CHANNELS=1 ANGLES=0,0,0,0,0,0,0,0 XY=' + xy
            elif args[0] == 'STOP':
                self.group = self.group.replace('ACTIVE=1', 'ACTIVE=0')
            elif args[0] == 'START':
                self.group = self.group.replace('ACTIVE=0', 'ACTIVE=1')
            elif args[0] == 'SAVE' and args[2] == '1':
                self.group = self.group.replace('BOOT=0', 'BOOT=1')
            else:
                raise AssertionError(text)
            reply = 'OK FXGROUP'
        elif verb == 'LEDCAL':
            reply = f'OK LEDCAL CH={args[0]} ON={args[1]}'
        elif verb == 'IDENTIFY':
            reply = f'OK IDENTIFY CH={args[0]}'
        elif verb == 'STRIPCFG?':
            reply = f'STRIPCFG CH={args[0]} {self.strip}'
        elif verb == 'ARGBSTATUS':
            reply = 'ARGBSTATUS LIMIT_MA=2000 REQUESTED_MA=300 LIMITED_MA=300'
        elif verb == 'WIFI':
            assert args == ['CONFIG?'], text
            reply = 'WIFI_CONFIG ENABLED=1 CONNECTED=1 SSID_HEX=667574757265 PASSWORD_SET=1 IP=192.0.2.10'
        else:
            field, before, after, reply = {
                'STRIP': ('LEDS', 30, 45, 'OK STRIP_SAVED'),
                'REVERSE': ('REVERSE', 0, 1, 'OK STRIP_SAVED'),
                'BRIGHT': ('BRIGHT', 70, 95, 'OK'),
            }[verb]
            assert args == ['1', str(after)], text
            if self.apply_changes:
                self.strip = self.strip.replace(f'{field}={before}', f'{field}={after}')
        self.out.append((reply + '\n').encode())
        return len(payload)


class LightLightingTest(unittest.TestCase):
    def setUp(self):
        self.wire = LightingWire()
        # Use the real deadline for complete in-memory transcripts: hosted
        # Windows can preempt the reader for longer than 10 ms. Dedicated
        # transport tests retain short budgets for missing/truncated replies.
        self.serial = LightSerial(lambda: [{'device': 'test'}], lambda _: self.wire)
        self.addCleanup(self.serial.disconnect)
        self.serial.connect('test')
        self.fx = dict(channel='all', mode=20, primary=[1, 2, 3], secondary=[4, 5, 6], speed=5,
                       brightness=81, direction=1)

    def test_all_effects_only_target_available_zones_and_return_readback(self):
        result = self.serial.lighting('effect', self.fx)
        self.assertEqual(result['effects'], [{**self.fx, 'channel': 1, 'active': True, 'boot': False}])
        self.assertEqual(self.wire.commands[-2:], ['FX SET 1 20 1 2 3 4 5 6 5 81 1', 'FX? 1'])

    def test_acknowledgement_does_not_confirm_an_effect(self):
        self.wire.apply_changes = False
        with self.assertRaisesRegex(RequestError, 'confirm'):
            self.serial.lighting('effect', self.fx)

    def test_row_save_can_change_length_without_overwriting_other_fields(self):
        self.wire.strip = 'LEDS=30 REVERSE=1 BRIGHT=71'
        old = len(self.wire.commands)
        result = self.serial.lighting('channel_set', {'channel': 1, 'count': 45})
        self.assertEqual(result, dict(channel=1, count=45, reverse=True, brightness=71, budget_ma=2000))
        self.assertEqual([cmd for cmd in self.wire.commands[old:] if cmd.startswith(('STRIP ', 'REVERSE ', 'BRIGHT '))],
                         ['STRIP 1 45'])
        for fields in ({}, {'budget_ma': 1800}, {'count': True}, {'reverse': 1}):
            with self.subTest(fields=fields), self.assertRaises(RequestError):
                self.serial.lighting('channel_set', {'channel': 1, **fields})

    def test_effect_wrong_response_channel_loses_connection(self):
        self.wire.bad_readback_target = True
        with self.assertRaisesRegex(RequestError, 'readback'):
            self.serial.lighting('effect', self.fx)
        self.assertTrue(self.wire.closed)

    def test_spatial_group_set_save_stop_and_start(self):
        args = dict(slot=3, group={**default_group(), 'channels': [1], 'layout': 11},
                    positions=[list(p) for p in DEFAULT_POSITIONS])
        initial = self.serial.lighting('group_get', {'slot': 3})
        self.assertEqual(initial['active_mask'], 0)
        result = self.serial.lighting('group_set', args)
        self.assertEqual(result['positions'], args['positions'])
        self.assertEqual(result['active_mask'], 1)
        self.assertNotIn('fade', result['group'])
        self.assertTrue(self.serial.lighting('group_save', {'slot': 3, 'boot': True})['group']['boot'])
        self.assertEqual(self.serial.lighting('group_stop', {'slot': 3})['active_mask'], 0)
        self.assertEqual(self.serial.lighting('group_start', {'slot': 3})['active_mask'], 1)

    def test_channel_config_preserves_budget_and_verifies_stored_geometry(self):
        requested = dict(channel=1, count=45, reverse=True, brightness=95)
        self.assertEqual(self.serial.lighting('channel_set', requested), {**requested, 'budget_ma': 2000})
        self.assertEqual(self.wire.commands[-5:], ['STRIP 1 45', 'REVERSE 1 1', 'BRIGHT 1 95', 'STRIPCFG? 1', 'ARGBSTATUS'])

    def test_identify_and_calibration_report_specific_acceptance_only(self):
        self.assertEqual(self.serial.lighting('identify', {'channel': 1}), {'channel': 1, 'acknowledged': True})
        args = {'channel': 1, 'enabled': False}
        self.assertEqual(self.serial.lighting('calibration', args), {**args, 'acknowledged': True})

    def test_network_status_does_not_expose_ssid_or_change_wifi(self):
        result = self.serial.lighting('network', {})
        self.assertEqual(result, {'enabled': True, 'connected': True, 'ip': '192.0.2.10'})
        self.assertEqual(self.wire.commands[-1], 'WIFI CONFIG?')

    def test_invalid_action_is_rejected_before_any_new_wire_commands(self):
        count = len(self.wire.commands)
        for action, value in [('LED\nFAN', {'channel': 1}), ('effect', {**self.fx, 'mode': True}),
                              ('channel_set', dict(channel=1, count=29, reverse=False, brightness=60, budget_ma=18000)),
                              ('identify', {'channel': 'all'}), ('group_get', {'slot': False}),
                              ('calibration', {'channel': 1, 'enabled': 1})]:
            with self.subTest(action=action), self.assertRaises(RequestError):
                self.serial.lighting(action, value)
        self.assertEqual(len(self.wire.commands), count)
