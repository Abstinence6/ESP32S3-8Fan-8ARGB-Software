"""Extended profiles through the real serialized USB and authenticated LAN adapters."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import json
import unittest

from pc_app.light import profiles
from pc_app.light.lan import C6Wire
from pc_app.light.lan_device import LanDevice
from pc_app.light.lan_security import SessionCipher
from pc_app.light.lighting_inputs import LightingInputs
from pc_app.light.transport import LightSerial, RequestError
from pc_app.tests.test_light_profiles import ProfileWire
from pc_app.tests.test_light_spatial3d import SpatialWire, SecureSpatialPort, empty, row
from pc_app.tests.test_light_lan_security import CLIENT, PAIR, ready


SOURCE = 'temp:nwinfo/cpu/package'
REACTIVE = dict(source=25, fallback=0, style=1, low=300, high=850, pattern=2,
                primary=[0, 100, 255], secondary=[255, 0, 0], speed=3, brightness=64, direction=0)
AUDIO = dict(style=2, gain=90, brightness=71, primary=[1, 2, 3], secondary=[9, 8, 7])


class ExtendedProfileWire(ProfileWire):
    """Independent console transcript, including three mutable strip states."""
    def __init__(self):
        super().__init__()
        self.caps += ' TARGET=ESP32C6_LIGHT SPATIAL3D=1 SPATIAL3D_TX=1 RFX=1 AUDIO=1'
        self.channels = {ch: dict(mode=1, brightness=70, color=(ch, 2, 3)) for ch in (1, 2, 3)}
        self.spatial = empty()
        self.spatial['channels'][0] = row()
        self.spatial['mask'] = 1
        self.reactive, self.audio = {}, {}
        self.atomic = self.supported = self.apply_changes = True
        self.records = self.ack_revision = None
        self.reject_apply = self.conflict_on_apply = self.drop_ack = False
        self.reject_command = self.drop_command = self.ignore_command = None

    def write(self, payload):
        command = payload.decode().strip()
        verb, *args = command.split()
        if verb in ('SPATIAL3D', 'SPATIAL3D?'):
            return SpatialWire.write(self, payload)
        if command == self.reject_command:
            reply = 'ERR refused'
        elif command == 'ARGBSTATE?':
            records = []
            for ch in range(1, 9):
                value = self.channels.get(ch, dict(mode=0, brightness=255, color=(0, 0, 0)))
                owner = self.owners.get(ch, 0)
                color = ','.join(map(str, value['color']))
                records.append(f"ARGBZONE CH={ch} MODE={4 if owner else value['mode']} BRIGHT={value['brightness']} "
                               f"LEDS={30 if ch in self.channels else 0} GROUP={owner} RGB={color}")
            reply = '\n'.join(records + ['ARGBSTATE_END'])
        elif verb in ('LED', 'BRIGHT', 'OFF', 'RAINBOW'):
            ch = int(args[0])
            if command != self.ignore_command:
                if verb == 'BRIGHT':
                    self.channels[ch]['brightness'] = int(args[1])
                else:
                    self.owners.pop(ch, None)
                    self.channels[ch]['mode'] = {'LED': 1, 'OFF': 0, 'RAINBOW': 2}[verb]
                    if verb == 'LED':
                        self.channels[ch]['color'] = tuple(map(int, args[1:]))
            reply = 'OK'
        elif verb in ('RFX?', 'AUDIOCFG?'):
            ch = int(args[0])
            scene = (self.reactive if verb == 'RFX?' else self.audio)[ch]
            prefix = 'RFX' if verb == 'RFX?' else 'AUDIOCFG'
            colors = f"R1={','.join(map(str, scene['primary']))} R2={','.join(map(str, scene['secondary']))}"
            reply = f"{prefix} CH={ch} STYLE={scene['style']} BRIGHT={scene['brightness']} {colors} BOOT=0 ACTIVE=1 FRESH=0 SAVED=0"
            if verb == 'RFX?':
                reply += (f" SRC={scene['source']} FALL={scene['fallback']} LOW={scene['low']} HIGH={scene['high']} "
                          f"PATTERN={scene['pattern']} SPEED={scene['speed']} DIR={scene['direction']} VALUE=0")
            else:
                reply += f" GAIN={scene['gain']}"
        elif verb in ('RFX', 'AUDIOCFG') and args[0] == 'SET':
            values = list(map(int, args[1:])); ch = values[0]
            if verb == 'RFX':
                self.reactive[ch] = dict(source=values[1], fallback=values[2], style=values[3], low=values[4],
                                         high=values[5], pattern=values[6], primary=values[7:10], secondary=values[10:13],
                                         speed=values[13], brightness=values[14], direction=values[15])
                self.channels[ch].update(mode=5, brightness=values[14])
            else:
                self.audio[ch] = dict(style=values[1], gain=values[2], brightness=values[3],
                                      primary=values[4:7], secondary=values[7:10])
                self.channels[ch].update(mode=6, brightness=values[3])
            self.owners.pop(ch, None)
            reply = 'OK ' + verb
        elif verb == 'RVAL':
            reply = 'OK RVAL'
        elif verb == 'STRIPCFG?':
            reply = 'ERR unknown command'
        else:
            return super().write(payload)
        self.commands.append(command)
        if command != self.drop_command:
            self.out.extend((line + '\n').encode() for line in reply.split('\n'))
        return len(payload)

    def mutations(self):
        prefixes = ('LED ', 'BRIGHT ', 'OFF ', 'RAINBOW ', 'RFX SET ', 'AUDIOCFG SET ', 'FXGROUP ', 'SPATIAL3D APPLY ')
        return [command for command in self.commands if command.startswith(prefixes)]


class NoAudioCapture:
    running = False
    error = ''

    def start(self):
        raise AssertionError('A profile must never grant audio capture')

    def stop(self):
        self.running = False


class ExtendedProfilesTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.bank = profiles.ProfileBank(self.directory / 'profiles.json')
        self.wire = ExtendedProfileWire()
        self.device = LightSerial(lambda: [{'device': 'profile'}], lambda _: self.wire, timeout=.02)
        self.addCleanup(self.device.disconnect)
        self.device.connect('profile')
        self.session = self.device.state()['session']
        self.readings = [dict(id=SOURCE, name='CPU', unit='°C', value=45.1)]
        self.inputs = LightingInputs(lambda: self.readings, capture=NoAudioCapture())
        self.wire.commands.clear()

    def action(self, action, **value):
        profiles.validate(action, value)
        return self.bank.operate(self.device, action, value, self.session, inputs=self.inputs)

    def capture(self, channels=(1,)):
        return self.action('create', name='Extended', channels=list(channels), mask=sum(1 << (ch - 1) for ch in channels))['profile']

    def apply(self, profile):
        return self.action('apply', id=profile['id'], revision=profile['revision'], confirm=True,
                           channels=profile['channels'], mask=sum(1 << (ch - 1) for ch in profile['channels']))

    def bind(self, slot=1, source=SOURCE):
        self.inputs.apply(self.device, self.session, 'slot', dict(slot=slot, source=source))

    def reactive(self, channel=1, source=25):
        self.wire.channels[channel].update(mode=5, brightness=64)
        self.wire.reactive[channel] = dict(REACTIVE, source=source)

    def test_extended_capture_and_export_round_trip_geometry_and_bound_source(self):
        self.reactive(); self.bind()
        profile = self.capture()
        self.assertEqual(profile['format'], 'light')
        self.assertEqual(profile['geometry']['channels'], [row()])
        self.assertEqual(profile['bindings'], [dict(slot=1, source=SOURCE)])
        self.assertEqual(self.wire.mutations(), [])
        stored = json.loads(self.bank.path.read_text())
        self.assertEqual(stored['version'], 2)
        exported = self.action('export', **{key: profile[key] for key in ('id', 'revision')})
        self.assertEqual(exported['document']['application'], 'FanARGBLight')
        self.assertNotIn('revision', exported['document']['profiles'][0]['scene']['geometry'])
        bank = profiles.ProfileBank(self.directory / 'imported.json')
        self.assertEqual(bank.operate(None, 'import_preview', dict(document=exported['document']), None)['preview'][0]['bindings'], profile['bindings'])
        self.assertFalse(bank.path.exists())
        bank.operate(None, 'import', dict(document=exported['document']), None)
        self.assertEqual(bank._load()[0]['scene'], stored['profiles'][0]['scene'])

    def test_scoped_geometry_restores_with_current_revision_and_preserves_other_rows(self):
        profile = self.capture()
        other = dict(row(2, 'STRIP'), center=[245, 130, 200], size=333)
        self.wire.spatial['channels'][0]['center'] = [110, 111, 112]
        self.wire.spatial['channels'][1] = other
        self.wire.spatial.update(mask=3, revision=812)
        self.wire.channels[1]['color'] = (0, 0, 0)
        result = self.apply(profile)
        self.assertTrue(result['profile_apply']['complete'])
        self.assertEqual(result['profile_apply']['geometry']['state'], 'verified')
        self.assertEqual(self.wire.spatial['channels'][:2], [row(), other])
        writes = self.wire.mutations()
        self.assertTrue(writes[0].startswith('SPATIAL3D APPLY 812 '))
        self.assertEqual(sum(command.startswith('SPATIAL3D APPLY ') for command in writes), 1)
        self.assertEqual(writes[1:], ['LED 1 1 2 3'])

    def test_global_box_cannot_exclude_preserved_unselected_geometry(self):
        profile = self.capture()
        self.wire.spatial['box'] = [1000] * 3
        self.wire.spatial['channels'][1] = dict(row(2), center=[900] * 3)
        self.wire.spatial['mask'] = 3
        self.wire.channels[1]['color'] = (9, 9, 9)
        with self.assertRaisesRegex(RequestError, 'Розміри корпусу') as caught:
            self.apply(profile)
        self.assertEqual(self.wire.mutations(), [])
        self.assertEqual(caught.exception.profile_apply['zones'][0]['state'], 'not_attempted')

    def test_stale_geometry_cas_rejects_before_any_lighting_write(self):
        profile = self.capture()
        self.wire.spatial['channels'][0]['center'] = [100] * 3
        self.wire.conflict_on_apply = True
        self.wire.channels[1]['color'] = (9, 9, 9)
        with self.assertRaises(RequestError) as caught:
            self.apply(profile)
        receipt = caught.exception.profile_apply
        self.assertEqual(receipt['geometry']['state'], 'failed')
        self.assertEqual(receipt['zones'], [dict(channel=1, state='not_attempted')])
        self.assertEqual(len(self.wire.mutations()), 1)
        self.assertEqual(self.wire.channels[1]['color'], (9, 9, 9))

    def test_lost_xyz_ack_is_unconfirmed_closes_usb_and_never_replays(self):
        profile = self.capture()
        self.wire.spatial['channels'][0]['center'] = [100] * 3
        self.wire.drop_ack = True
        with self.assertRaises(RequestError) as caught:
            self.apply(profile)
        receipt = caught.exception.profile_apply
        self.assertEqual(receipt['geometry']['state'], 'unconfirmed')
        self.assertEqual(receipt['zones'][0]['state'], 'not_attempted')
        self.assertTrue(self.wire.closed)
        self.assertEqual(self.wire.spatial['channels'][0], row())
        self.assertEqual(len(self.wire.mutations()), 1)

    def test_partial_refusal_reports_each_zone_from_fresh_readback(self):
        profile = self.capture((1, 2, 3))
        for value in self.wire.channels.values():
            value['color'] = (9, 9, 9)
        self.wire.reject_command = 'LED 2 2 2 3'
        with self.assertRaises(RequestError) as caught:
            self.apply(profile)
        receipt = caught.exception.profile_apply
        self.assertFalse(receipt['complete'])
        self.assertEqual([item['state'] for item in receipt['zones']], ['verified', 'failed', 'not_attempted'])
        self.assertEqual(receipt['geometry']['state'], 'verified')
        self.assertEqual(self.wire.mutations(), ['LED 1 1 2 3', 'LED 2 2 2 3'])
        self.assertFalse(self.wire.closed)

    def test_lost_lighting_ack_does_not_promote_prior_ack_to_verified(self):
        profile = self.capture((1, 2, 3))
        for value in self.wire.channels.values():
            value['color'] = (9, 9, 9)
        self.wire.drop_command = 'LED 2 2 2 3'
        with self.assertRaises(RequestError) as caught:
            self.apply(profile)
        self.assertEqual([item['state'] for item in caught.exception.profile_apply['zones']],
                         ['unconfirmed', 'unconfirmed', 'not_attempted'])
        self.assertTrue(self.wire.closed)
        self.assertEqual(self.wire.mutations(), ['LED 1 1 2 3', 'LED 2 2 2 3'])

    def test_unattempted_external_zone_does_not_hide_prior_confirmed_zones(self):
        profile = self.capture((1, 2, 3))
        for value in self.wire.channels.values():
            value['color'] = (9, 9, 9)
        self.wire.channels[3]['mode'] = 3
        self.wire.reject_command = 'LED 2 2 2 3'
        with self.assertRaises(RequestError) as caught:
            self.apply(profile)
        self.assertEqual([item['state'] for item in caught.exception.profile_apply['zones']],
                         ['verified', 'failed', 'not_attempted'])
        self.assertEqual(self.wire.mutations(), ['LED 1 1 2 3', 'LED 2 2 2 3'])

    def test_sensor_source_must_be_bound_fresh_and_available_before_writes(self):
        self.reactive()
        with self.assertRaises(RequestError):
            self.capture()
        self.assertFalse(self.bank.path.exists())
        self.bind(); profile = self.capture()
        self.readings.clear()
        self.wire.spatial['channels'][0]['center'] = [100] * 3
        with self.assertRaises(RequestError) as caught:
            self.apply(profile)
        self.assertEqual(caught.exception.profile_apply['bindings']['state'], 'failed')
        self.assertEqual(self.wire.mutations(), [])

    def test_restores_only_referenced_sensor_bindings_without_audio_grant(self):
        self.reactive(); self.bind()
        self.wire.channels[2].update(mode=6, brightness=71)
        self.wire.audio[2] = dict(AUDIO)
        profile = self.capture((1, 2))
        self.bind(source=''); self.bind(slot=8)
        self.wire.channels[1]['mode'] = self.wire.channels[2]['mode'] = 1
        result = self.apply(profile)
        self.assertTrue(result['profile_apply']['complete'])
        self.assertEqual(result['profile_apply']['bindings']['state'], 'verified')
        state = self.inputs.apply(self.device, self.session, 'status', {})
        self.assertEqual(state['slots'], [SOURCE, '', '', '', '', '', '', SOURCE])
        self.assertFalse(state['consent'])
        self.assertFalse(state['capturing'])
        self.assertEqual(self.wire.audio[2], AUDIO)

    def test_source_binding_shared_with_unselected_reactive_zone_is_rejected(self):
        self.reactive(); self.bind(); profile = self.capture()
        self.reactive(2)
        with self.assertRaisesRegex(RequestError, 'поза областю'):
            self.apply(profile)
        self.assertEqual(self.wire.mutations(), [])

    def test_sensor_disappearance_after_device_writes_has_separate_binding_receipt(self):
        self.reactive(); self.bind(); profile = self.capture()
        self.bind(source='')
        self.wire.channels[1]['mode'] = 1
        readings = self.inputs._readings
        calls = 0

        def disappear():
            nonlocal calls
            calls += 1
            return readings() if calls == 1 else {}

        self.inputs._readings = disappear
        with self.assertRaises(RequestError) as caught:
            self.apply(profile)
        receipt = caught.exception.profile_apply
        self.assertEqual(receipt['zones'], [dict(channel=1, state='verified')])
        self.assertEqual(receipt['geometry']['state'], 'verified')
        self.assertEqual(receipt['bindings']['state'], 'unconfirmed')
        self.assertFalse(receipt['complete'])
        self.assertEqual(self.inputs._slots[0], '')

    def test_reconnect_requires_new_session_and_never_reuses_sensor_preferences(self):
        self.reactive(); self.bind(); profile = self.capture()
        self.device.disconnect()
        self.device.connect('profile')
        with self.assertRaises(RequestError):
            self.apply(profile)
        self.assertEqual(self.wire.mutations(), [])
        self.session = self.device.state()['session']
        self.assertTrue(self.apply(profile)['profile_apply']['complete'])
        self.assertEqual(self.inputs._session, self.session)
        self.assertFalse(self.inputs._consent)

    def test_invalid_native_extension_never_changes_bank_or_device(self):
        self.reactive(); self.bind(); profile = self.capture()
        saved = self.bank.path.read_bytes()
        scene = self.bank._load()[0]['scene']
        for change in ({'bindings': []}, {'bindings': [dict(slot=1, source='file:/secret')]},
                       {'geometry': dict(scene['geometry'], channels=[row(2)])}, {'audio_capture': True}):
            document = dict(application='FanARGBLight', version=1, profiles=[dict(name='Invalid', scene={**scene, **change})])
            with self.subTest(change=change), self.assertRaises(RequestError):
                self.action('import', document=json.dumps(document), confirm=True)
            self.assertEqual(self.bank.path.read_bytes(), saved)
            self.assertEqual(self.wire.mutations(), [])
        self.assertEqual(profile['channels'], [1])

    def test_native_import_normalizes_rgb_text_before_verified_apply(self):
        scene = dict(zones=[dict(channel=1, effect='solid', brightness=70, color='#AABBCC')], groups=[],
                     geometry=dict(version=1, box=[555, 250, 493], channels=[row()]))
        document = dict(application='FanARGBLight', version=1, profiles=[dict(name='Hex', scene=scene)])
        profile = self.action('import', document=json.dumps(document), confirm=True)['profiles'][-1]
        self.assertEqual(profile['zones'][0]['color'], '#aabbcc')
        self.assertTrue(self.apply(profile)['profile_apply']['complete'])
        self.assertEqual(self.wire.channels[1]['color'], (170, 187, 204))

    def test_authenticated_lan_preserves_same_geometry_bindings_and_partial_receipts(self):
        port = SecureSpatialPort()
        port.controller = self.wire
        caps = dict(part.split('=', 1) for part in self.wire.caps.split())
        wire = C6Wire(port, Event(), caps)
        wire._secure, wire.authenticated = SessionCipher(PAIR, CLIENT, ready()), True

        class Owner:
            lost = False

            def _managed_wire(owner, session):
                if session != 'paired' or owner.lost:
                    raise RequestError('Session changed', 409)
                return wire

            def _lost(owner):
                owner.lost = True

        owner = Owner()
        self.device, self.session = LanDevice(owner, 'paired'), 'paired'
        self.reactive(); self.bind()
        profile = self.capture((1, 2, 3))
        self.wire.spatial['channels'][0]['center'] = [100] * 3
        self.bind(source='')
        self.assertTrue(self.apply(profile)['profile_apply']['complete'])
        self.assertEqual(self.inputs._slots[0], SOURCE)
        self.assertEqual(self.wire.spatial['channels'][0], row())
        self.wire.channels[2]['color'] = self.wire.channels[3]['color'] = (9, 9, 9)
        self.wire.reject_command = 'LED 2 2 2 3'
        with self.assertRaises(RequestError) as caught:
            self.apply(profile)
        self.assertEqual([item['state'] for item in caught.exception.profile_apply['zones']],
                         ['verified', 'failed', 'not_attempted'])
        self.assertEqual(caught.exception.profile_apply['bindings']['state'], 'not_attempted')
        self.assertFalse(owner.lost)
        self.wire.reject_command = None
        self.wire.spatial['channels'][0]['center'] = [100] * 3
        self.wire.conflict_on_apply = True
        with self.assertRaises(RequestError) as caught:
            self.apply(profile)
        self.assertEqual(caught.exception.profile_apply['geometry']['state'], 'failed')
        self.assertTrue(all(item['state'] == 'not_attempted' for item in caught.exception.profile_apply['zones']))
        self.assertFalse(owner.lost)
        self.assertTrue(port.frames)
        self.assertFalse(any('SPATIAL3D' in frame or 'RFX' in frame for frame in port.frames))


if __name__ == '__main__':
    unittest.main()
