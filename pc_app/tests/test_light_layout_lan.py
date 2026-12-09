"""Portable layout first-save through the real authenticated LAN adapter.

Only the established channel's byte exchange is synthetic; C6Wire reply
validation, LightLan session ownership, and LanDevice operations are real.
"""
import json
from threading import Event
import unittest
import zlib

from pc_app.light.lan import C6Wire, LightLan, Selection
from pc_app.light.transport import RequestError
from pc_app.tests.test_light_layout import LayoutCreationContract, MetadataWire, saved_record

SESSION = 'a' * 32


class MetadataLanWire(C6Wire):
    def __init__(self, store):
        super().__init__(store, Event(), dict(TARGET='ESP32C6_LIGHT', LIGHT_CTL='1',
                                             LAN_MGMT='1', META_NVS='1'))
        self.authenticated = True

    def _version(self):
        return {**self.capabilities, 'META_NVS': str(int(self.port.supported))}

    def _exchange(self, command, match):
        self.port.write((command + '\n').encode('ascii'))
        reply = self.port.read_until()
        if not reply:
            raise OSError('Synthetic LAN reply was lost.')
        rows = reply.decode('ascii').splitlines()
        if not match(rows):
            raise OSError('Synthetic LAN reply is incomplete.')
        return rows


class LightLayoutLanTest(LayoutCreationContract, unittest.TestCase):
    def setUp(self):
        self.wire = MetadataWire()
        self.owner = LightLan()
        self.owner._auto_enabled = False
        self.addCleanup(self.owner.close)
        self.reopen_device()

    def reopen_device(self):
        self.owner.disconnect()
        self.wire.closed = False
        self.owner._wire = MetadataLanWire(self.wire)
        self.owner._session = SESSION
        self.owner._selection = Selection('192.168.1.44', '02a1b203dcfe',
                                          'FANARGB-OTA-V1:ESP32C6-LIGHT-CDC')
        self.owner._poll_at = self.owner._heartbeat_at = float('inf')
        self.device = self.owner.device(SESSION)

    def test_initial_save_requires_the_current_authenticated_session(self):
        self.wire.data = b''
        empty = self.device.layout()
        before = list(self.wire.commands)
        for field, value in (('_session', 'b' * 32), ('authenticated', False)):
            target = self.owner if field == '_session' else self.owner._wire
            previous = getattr(target, field)
            setattr(target, field, value)
            try:
                with self.subTest(field=field), self.assertRaises(RequestError):
                    self.device.save_layout(empty['revision'], {'argb_mask': 42})
            finally:
                setattr(target, field, previous)
        self.assertEqual(self.wire.commands, before)
        self.assertEqual(self.wire.data, b'')

    def test_existing_full_snapshot_retains_cooling_and_unknown_fields(self):
        before = saved_record()
        self.wire.data = self.wire.encode(before)
        state = self.device.layout()
        result = self.device.save_layout(state['revision'], {'argb_mask': 42})
        stored = json.loads(zlib.decompress(self.wire.data))
        expected = saved_record()
        expected['settings']['installedArgbMaskV1'] = '42'
        self.assertEqual(stored, expected)
        self.assertNotIn('scope', stored)
        self.assertFalse(result['empty'])
        self.assertEqual(result, self.device.layout())
