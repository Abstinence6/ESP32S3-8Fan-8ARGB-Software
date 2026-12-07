import unittest

from pc_app.light.transport import LightSerial, RequestError
from pc_app.tests.test_light_lighting import LightingWire


class EffectsWire(LightingWire):
    def __init__(self):
        super().__init__()
        self.fx += ' SAVED=1'
        self.budget = 2000

    def write(self, payload):
        cmd = payload.decode('ascii').strip()
        if cmd == 'VERSION?':
            reply = 'FW VERSION=13 SERIAL=8 TARGET=ESP32C6_LIGHT FX=1 FXMAX=30 FXSAVE=1 RGBBUDGET=1 RFX=1 AUDIO=1'
        elif cmd == 'FX SAVE 1 1':
            if self.apply_changes:
                self.fx = self.fx.replace('BOOT=0', 'BOOT=1')
            reply = 'OK FX_SAVED'
        elif cmd == 'RGBBUDGET 1000':
            if self.apply_changes:
                self.budget = 1000
            reply = 'OK BUDGET_SAVED'
        elif cmd == 'ARGBSTATUS':
            reply = f'ARGBSTATUS LIMIT_MA={self.budget} REQUESTED_MA=300 LIMITED_MA=301'
        else:
            return super().write(payload)
        self.commands.append(cmd)
        self.out.append((reply + '\n').encode())
        return len(payload)


class LightEffectsTest(unittest.TestCase):
    def setUp(self):
        self.wire = EffectsWire()
        self.usb = LightSerial(lambda: [{'device': 'mock'}], lambda _: self.wire, timeout=0.01)
        self.addCleanup(self.usb.disconnect)
        self.usb.connect('mock')
        self.session = self.usb.state()['session']

    def test_session_bound_budget_requires_readback_not_ack(self):
        with self.assertRaisesRegex(RequestError, 'session'):
            self.usb.lighting('budget_set', {'budget_ma': 1000}, session='wrong')
        self.assertNotIn('RGBBUDGET 1000', self.wire.commands)
        self.wire.apply_changes = False
        with self.assertRaisesRegex(RequestError, 'confirm'):
            self.usb.lighting('budget_set', {'budget_ma': 1000}, session=self.session)
        self.wire.apply_changes = True
        self.assertEqual(self.usb.lighting('budget_set', {'budget_ma': 1000}, session=self.session)['budget_ma'], 1000)
        self.assertEqual(self.wire.commands[-2:], ['RGBBUDGET 1000', 'ARGBSTATUS'])

    def test_channel_save_rejects_replaced_scene_and_preserves_live_mode(self):
        get = lambda: self.usb.lighting('effect_get', {'channel': 1}, session=self.session)
        live = get()
        args = dict(channel=1, boot=True, expected=live['scene'])
        self.wire.fx = self.wire.fx.replace('MODE=1', 'MODE=2')
        with self.assertRaisesRegex(RequestError, 'changed'):
            self.usb.lighting('effect_save', args, session=self.session)
        self.assertNotIn('FX SAVE 1 1', self.wire.commands)
        args['expected'] = get()['scene']
        result = self.usb.lighting('effect_save', args, session=self.session)
        self.assertEqual((result['boot'], result['active'], result['saved']), (True, False, True))
        self.assertEqual(self.wire.commands[-2:], ['FX SAVE 1 1', 'FX? 1'])
