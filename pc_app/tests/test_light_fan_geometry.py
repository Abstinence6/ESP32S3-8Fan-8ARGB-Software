"""Typed fan rim/hub persistence over real USB and LAN bridge implementations."""
from contextlib import closing
import http.client
import json
from threading import Event, Thread
import unittest
from unittest.mock import patch

from pc_app.light.lan import C6Wire, LightLan, Selection
from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial, RequestError
from pc_app.tests.test_light_transport import ControllerWire


class FanWire(ControllerWire):
    def __init__(self, *, supported=True):
        super().__init__()
        self.supported = supported
        self.count, self.ring, self.hub = 30, 30, 0
        self.reverse = False
        self.reject = None
        self.ignore_fan_write = False
        self.fan_reply = None
        self.corrupt_after_write = False

    def write(self, payload):
        command = payload.decode('ascii').strip()
        verb, *args = command.split()
        if verb not in ('VERSION?', 'LEDS', 'ARGBSTATE?', 'STRIPCFG?', 'ARGBSTATUS',
                        'FANLED?', 'FANLED', 'STRIP', 'REVERSE', 'BRIGHT'):
            return super().write(payload)
        self.commands.append(command)
        if verb == 'VERSION?':
            reply = 'FW VERSION=13 SERIAL=8 TARGET=ESP32C6_LIGHT' + (' FAN_GEOMETRY=1' if self.supported else '')
        elif verb == 'LEDS':
            reply = f'LEDCOUNTS {self.count} 0 0 0 0 0 0 0'
        elif verb == 'ARGBSTATE?':
            reply = (f'ARGBZONE CH=1 MODE={self.mode} BRIGHT={self.brightness} LEDS={self.count} GROUP=0 RGB=1,2,3\n' +
                     ''.join(f'ARGBZONE CH={ch} MODE=0 BRIGHT=255 LEDS=0 GROUP=0\n' for ch in range(2, 9)) +
                     'ARGBSTATE_END')
        elif verb == 'STRIPCFG?':
            reply = f'STRIPCFG CH={args[0]} LEDS={self.count} REVERSE={int(self.reverse)} BRIGHT={self.brightness}'
        elif verb == 'ARGBSTATUS':
            reply = 'ARGBSTATUS LIMIT_MA=2000 REQUESTED_MA=300 LIMITED_MA=300'
        elif verb == 'FANLED?':
            reply = self.fan_reply or f'FANLED CH={args[0]} RING={self.ring} HUB={self.hub} LEDS={self.count}'
        elif self.reject == verb:
            reply = f'ERR {verb} storage'
        elif verb == 'STRIP':
            count = int(args[1])
            if self.count != count:
                self.count, self.ring, self.hub = count, count, 0
            reply = 'OK STRIP_SAVED'
        elif verb == 'REVERSE':
            self.reverse = bool(int(args[1]))
            reply = 'OK STRIP_SAVED'
        elif verb == 'BRIGHT':
            self.brightness = int(args[1])
            reply = 'OK'
        else:
            assert verb == 'FANLED' and args[0] == '1'
            if not self.ignore_fan_write:
                self.ring, self.hub = map(int, args[1:])
            if self.corrupt_after_write:
                self.fan_reply = f'FANLED CH=1 RING={self.ring} HUB={self.hub} LEDS={self.count + 1}'
            reply = 'OK FANLED'
        self.out.extend((line + '\n').encode() for line in reply.splitlines())
        return len(payload)


class LanPortFixture:
    """A framed-reply boundary for production C6Wire; no physical socket is opened."""
    def __init__(self, wire):
        self.wire = wire
        self.pending = bytearray()

    def write(self, payload):
        count = self.wire.write(payload)
        while self.wire.out:
            line = self.wire.out.popleft()
            self.pending.extend(line.replace(b'ERR FANLED ', b'ERR LAN FANLED '))
        return count

    @property
    def in_waiting(self):
        return len(self.pending)

    def read(self, count):
        data = bytes(self.pending[:count])
        del self.pending[:count]
        return data

    def close(self):
        self.wire.close()


def writes(wire):
    return [command for command in wire.commands if command.startswith(('STRIP ', 'REVERSE ', 'BRIGHT ', 'FANLED '))]


class FanGeometryTest(unittest.TestCase):
    def usb(self, *, supported=True):
        wire = FanWire(supported=supported)
        controller = LightSerial(lambda: [{'device': 'fixture'}], lambda _: wire, timeout=.02)
        self.addCleanup(controller.disconnect)
        controller.connect('fixture')
        session = controller.state()['session']
        wire.commands.clear()
        return wire, controller, session

    def lan(self, *, supported=True):
        wire = FanWire(supported=supported)
        owner = LightLan()
        self.addCleanup(owner.close)
        owner._cancel = Event()
        owner._selection = Selection('192.168.1.15', 'aabbccddeeff', 'FANARGB-OTA-V1:ESP32C6-LIGHT-CDC')
        owner._session = 'a' * 32
        caps = {'LIGHT_CTL': '1', **({'FAN_GEOMETRY': '1'} if supported else {})}
        owner._wire = C6Wire(LanPortFixture(wire), owner._cancel, caps)
        return wire, owner, owner._session

    def test_count_and_split_save_preserves_unrelated_strip_fields(self):
        wire, controller, session = self.usb()
        wire.brightness, wire.reverse = 71, True
        result = controller.lighting('channel_set', {'channel': 1, 'count': 18,
            'led_counts': {'ring': 12, 'hub': 6}}, session=session)
        self.assertEqual(result, dict(channel=1, count=18, reverse=True, brightness=71,
                                     budget_ma=2000, led_counts={'ring': 12, 'hub': 6}))
        self.assertEqual(writes(wire), ['STRIP 1 18', 'FANLED 1 12 6'])
        self.assertEqual(controller.lighting('channel_get', {'channel': 1})['led_counts'], {'ring': 12, 'hub': 6})

    def test_same_total_partition_save_and_noop_avoid_unrelated_nvs_writes(self):
        wire, controller, session = self.usb()
        value = {'channel': 1, 'count': 30, 'led_counts': {'ring': 12, 'hub': 18}}
        self.assertEqual(controller.lighting('channel_set', value, session=session)['count'], 30)
        self.assertEqual(writes(wire), ['FANLED 1 12 18'])
        wire.commands.clear()
        controller.lighting('channel_set', value, session=session)
        self.assertEqual(writes(wire), [])

    def test_zero_partition_and_maximum_total_are_valid_for_both_transports(self):
        for kind in ('usb', 'lan'):
            for ring, hub in ((0, 170), (170, 0), (169, 1), (0, 1), (1, 0)):
                with self.subTest(kind=kind, ring=ring, hub=hub):
                    wire, owner, session = getattr(self, kind)()
                    value = {'channel': 1, 'count': ring + hub, 'led_counts': {'ring': ring, 'hub': hub}}
                    result = (owner.lighting('channel_set', value, session=session) if kind == 'usb' else
                              owner.lighting(session, 'channel_set', value))
                    self.assertEqual(result['led_counts'], value['led_counts'])
                    self.assertEqual(result['count'], ring + hub)
                    if hub == 0:
                        self.assertFalse(any(command.startswith('FANLED ') for command in writes(wire)))

    def test_invalid_geometry_is_rejected_before_any_io(self):
        wire, controller, session = self.usb()
        invalid = (None, [12, 18], {}, {'ring': 12}, {'ring': 12, 'hub': 18, 'extra': 0},
                   {'ring': True, 'hub': 29}, {'ring': '12', 'hub': 18}, {'ring': 12.0, 'hub': 18},
                   {'ring': -1, 'hub': 31}, {'ring': 171, 'hub': 0}, {'ring': 0, 'hub': 0},
                   {'ring': 100, 'hub': 100})
        for counts in invalid:
            with self.subTest(counts=counts), self.assertRaises(RequestError):
                controller.lighting('channel_set', {'channel': 1, 'led_counts': counts}, session=session)
        with self.assertRaises(RequestError):
            controller.lighting('channel_set', {'channel': 1, 'count': 18,
                'led_counts': {'ring': 12, 'hub': 18}}, session=session)
        self.assertEqual(wire.commands, [])

    def test_mismatched_current_total_is_rejected_before_any_write(self):
        wire, controller, session = self.usb()
        with self.assertRaisesRegex(RequestError, 'current channel LED count'):
            controller.lighting('channel_set', {'channel': 1, 'brightness': 100,
                'led_counts': {'ring': 12, 'hub': 6}}, session=session)
        self.assertEqual(writes(wire), [])

    def test_unavailable_channel_is_rejected_before_any_write(self):
        wire, controller, session = self.usb()
        with self.assertRaisesRegex(RequestError, 'unavailable'):
            controller.lighting('channel_set', {'channel': 2, 'count': 18,
                'led_counts': {'ring': 12, 'hub': 6}}, session=session)
        self.assertEqual(writes(wire), [])
        self.assertFalse(any(command.startswith('FANLED?') for command in wire.commands))

    def test_legacy_shape_is_preserved_and_geometry_capability_is_checked_before_writes(self):
        for kind in ('usb', 'lan'):
            with self.subTest(kind=kind):
                wire, owner, session = getattr(self, kind)(supported=False)
                result = (owner.lighting('channel_get', {'channel': 1}) if kind == 'usb' else
                          owner.lighting(session, 'channel_get', {'channel': 1}))
                self.assertEqual(result, dict(channel=1, count=30, reverse=False, brightness=70, budget_ma=2000))
                value = {'channel': 1, 'count': 18, 'reverse': True, 'brightness': 100,
                         'led_counts': {'ring': 12, 'hub': 6}}
                with self.assertRaisesRegex(RequestError, 'FAN_GEOMETRY'):
                    if kind == 'usb': owner.lighting('channel_set', value, session=session)
                    else: owner.lighting(session, 'channel_set', value)
                self.assertEqual(writes(wire), [])
                self.assertFalse(any(command.startswith('FANLED?') for command in wire.commands))

    def test_length_reset_and_reverse_preservation_are_reported_from_readback(self):
        wire, controller, session = self.usb()
        wire.ring, wire.hub = 12, 18
        result = controller.lighting('channel_set', {'channel': 1, 'reverse': True})
        self.assertEqual(result['led_counts'], {'ring': 12, 'hub': 18})
        result = controller.lighting('channel_set', {'channel': 1, 'count': 45})
        self.assertEqual(result['led_counts'], {'ring': 45, 'hub': 0})
        self.assertEqual(writes(wire), ['REVERSE 1 1', 'STRIP 1 45'])

    def test_nvs_failure_is_not_retried_and_prior_count_write_can_be_partial(self):
        wire, controller, session = self.usb()
        wire.reject = 'FANLED'
        with self.assertRaisesRegex(RequestError, 'rejected FANLED'):
            controller.lighting('channel_set', {'channel': 1, 'count': 18,
                'led_counts': {'ring': 12, 'hub': 6}}, session=session)
        self.assertEqual(writes(wire), ['STRIP 1 18', 'FANLED 1 12 6'])
        self.assertEqual((wire.count, wire.ring, wire.hub), (18, 18, 0))
        self.assertFalse(wire.closed)

    def test_ack_without_matching_saved_partition_is_not_success(self):
        wire, controller, session = self.usb()
        wire.ignore_fan_write = True
        with self.assertRaisesRegex(RequestError, 'did not confirm'):
            controller.lighting('channel_set', {'channel': 1,
                'led_counts': {'ring': 12, 'hub': 18}}, session=session)
        self.assertEqual(writes(wire), ['FANLED 1 12 18'])

    def test_malformed_readback_closes_usb_before_mutation(self):
        records = ('FANLED CH=2 RING=30 HUB=0 LEDS=30', 'FANLED CH=1 RING=-1 HUB=31 LEDS=30',
                   'FANLED CH=1 RING=30 HUB=1 LEDS=30', 'FANLED CH=1 RING=30 HUB=0 LEDS=31',
                   'FANLED CH=1 RING=30 HUB=0 LEDS=30 EXTRA=1', 'FANLED CH=1 RING=30 RING=0 HUB=0 LEDS=30')
        for reply in records:
            with self.subTest(reply=reply):
                wire, controller, session = self.usb()
                wire.fan_reply = reply
                with self.assertRaisesRegex(RequestError, 'readback'):
                    controller.lighting('channel_set', {'channel': 1,
                        'led_counts': {'ring': 12, 'hub': 18}}, session=session)
                self.assertTrue(wire.closed)
                self.assertEqual(writes(wire), [])

    def test_malformed_post_write_readback_loses_connection_without_retry(self):
        wire, controller, session = self.usb()
        wire.corrupt_after_write = True
        with self.assertRaisesRegex(RequestError, 'readback'):
            controller.lighting('channel_set', {'channel': 1,
                'led_counts': {'ring': 12, 'hub': 18}}, session=session)
        self.assertTrue(wire.closed)
        self.assertEqual(writes(wire), ['FANLED 1 12 18'])

    def test_usb_and_lan_session_changes_prevent_all_geometry_io(self):
        wire, controller, session = self.usb()
        value = {'channel': 1, 'led_counts': {'ring': 12, 'hub': 18}}
        for token in (None, 'b' * 32):
            with self.subTest(token=token), self.assertRaisesRegex(RequestError, 'session changed'):
                controller.lighting('channel_set', value, session=token)
        self.assertEqual(wire.commands, [])
        wire, owner, session = self.lan()
        with self.assertRaisesRegex(RequestError, 'changed'):
            owner.lighting('b' * 32, 'channel_set', value)
        self.assertEqual(wire.commands, [])

    def test_lan_reports_same_shape_and_nvs_rejection_without_raw_dispatch(self):
        wire, owner, session = self.lan()
        value = {'channel': 1, 'count': 18, 'led_counts': {'ring': 12, 'hub': 6}}
        result = owner.lighting(session, 'channel_set', value)
        self.assertEqual(result, dict(channel=1, count=18, reverse=False, brightness=70,
                                     budget_ma=2000, led_counts=value['led_counts']))
        wire.commands.clear()
        wire.reject = 'FANLED'
        with self.assertRaisesRegex(RequestError, 'refused'):
            owner.lighting(session, 'channel_set', {'channel': 1, 'led_counts': {'ring': 0, 'hub': 18}})
        self.assertEqual(writes(wire), ['FANLED 1 0 18'])
        self.assertFalse(wire.closed)
        self.assertEqual(owner.state()['session'], session)

    def test_http_header_is_rechecked_under_the_geometry_write_lock(self):
        wire, controller, session = self.usb()
        server = create_server(controller, port=0)
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        body = {'action': 'channel_set', 'value': {'channel': 1, 'led_counts': {'ring': 12, 'hub': 18}}}
        def post(token):
            with closing(http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=4)) as client:
                headers = {'Origin': server.origin, 'Content-Type': 'application/json'}
                if token is not None: headers['X-Light-USB-Session'] = token
                client.request('POST', '/api/lighting', json.dumps(body), headers)
                response = client.getresponse()
                result = json.loads(response.read())
                return response.status, result
        # The shared USB/LAN route validates required header syntax before
        # entering the device owner; a well-formed stale token remains 409.
        self.assertEqual(post(None)[0], 400)
        self.assertEqual(post('b' * 32)[0], 409)
        with patch.object(server, 'stop_rgb', side_effect=lambda: setattr(controller, '_session', 'c' * 32)):
            status, result = post(session)
        self.assertEqual(status, 409)
        self.assertIn('session changed', result['error'])
        self.assertEqual(writes(wire), [])


if __name__ == '__main__':
    unittest.main()
