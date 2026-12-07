import unittest

from pc_app.light import server
from pc_app.light.transport import RequestError


class TestFeed(unittest.TestCase):
    def test_explicit_capture_and_fresh_selected_slots_only(self):
        class Wire:
            current = 'a' * 32
            events = []

            def require_usb_session(self, session):
                if session != self.current:
                    raise RequestError('Expired USB session.', 409)

            def lighting_inputs(self, session, capability, *, authorize=False, levels=None, values=()):
                self.require_usb_session(session)
                self.events.append((capability, authorize, levels, values))

        class Capture:
            running = False
            error = ''
            stops = 0

            def start(self):
                self.running = True

            def stop(self):
                self.running = False
                self.stops += 1

            def read_latest(self):
                return (1, 2, 3, 4) if self.running else None

        wire, capture = Wire(), Capture()
        readings = [dict(id='temp:nwinfo/test', name='CPU', unit='°C', value=52.1)]
        feeds = server.LightingInputs(lambda: readings, capture=capture)
        session = wire.current
        feeds.apply(wire, session, 'status', {})
        feeds.poll(wire)
        self.assertEqual(wire.events, [])
        self.assertFalse(capture.running)
        with self.assertRaises(RequestError):
            feeds.apply(wire, session, 'capture', {'consent': 1})
        with self.assertRaises(RequestError):
            feeds.apply(wire, session, 'slot', {'slot': 4, 'source': 'temp:nwinfo/gone'})
        feeds.apply(wire, session, 'slot', {'slot': 4, 'source': readings[0]['id']})
        feeds.poll(wire)
        self.assertEqual(wire.events[-1][-1], ((4, 521),))
        readings.clear()
        self.assertEqual(feeds.apply(wire, session, 'status', {})['slots'][3], 'temp:nwinfo/test')
        count = len(wire.events)
        feeds.poll(wire)
        self.assertEqual(len(wire.events), count)
        feeds.apply(wire, session, 'capture', {'consent': True})
        feeds.poll(wire)
        self.assertEqual(wire.events[-1][2], (1, 2, 3, 4))
        wire.current = 'b' * 32
        feeds.poll(wire)
        self.assertFalse(capture.running)
        self.assertEqual(feeds.apply(wire, wire.current, 'status', {})['slots'], [''] * 8)
