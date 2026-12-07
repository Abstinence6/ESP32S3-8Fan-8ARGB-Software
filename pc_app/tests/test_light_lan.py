"""Production HTTP and typed LAN checks; no physical controller or Task Scheduler."""
from http.client import HTTPConnection
import json
from threading import Event, Thread
import time
import unittest
from unittest.mock import Mock, patch

from pc_app.lan_discovery import LanCandidate
from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial, RequestError
from pc_app.tests.test_lan_identity import ID

TARGET = 'FANARGB-OTA-V1:ESP32C6-LIGHT-CDC'
IP = '192.168.1.15'
ZONES = b''.join(f'ARGBZONE CH={ch} MODE=1 BRIGHT=255 LEDS={10 if ch == 1 else 0} RGB=1,2,3\r\n'.encode()
                 for ch in range(1, 9)) + b'ARGBSTATE_END\r\n'


class LightLanHttpTests(unittest.TestCase):
    def test_c6_lan_has_a_distinct_session_and_does_not_send_untyped_commands(self):
        from pc_app.light.lan import LightLan
        def connect(candidate, _cancelled, _rediscover):
            self.assertEqual((candidate.ip, candidate.device_id, candidate.target), (IP, ID, TARGET))
            return wire, candidate
        wire = Mock()
        wire.zones.return_value = ZONES.decode().splitlines()
        usb = LightSerial(lambda: [], Mock())
        with create_server(usb, port=0, lan=LightLan(connect=connect, discover=lambda _: [LanCandidate(ID, IP, TARGET)])) as server:
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                def req(path, body=None):
                    with_client = HTTPConnection('127.0.0.1', server.server_port, timeout=4)
                    try:
                        with_client.request('GET' if body is None else 'POST', path,
                                            None if body is None else json.dumps(body),
                                            {'Origin': server.origin, 'Content-Type': 'application/json'})
                        response = with_client.getresponse()
                        return response.status, json.load(response)
                    finally:
                        with_client.close()
                self.assertEqual(req('/api/lan/discover', {})[0], 202)
                def state_when(predicate):
                    deadline = time.monotonic() + 4
                    state = None
                    while time.monotonic() < deadline:
                        state = req('/api/state')[1]
                        if predicate(state['lan']):
                            return state
                        time.sleep(.02)
                    self.fail(repr(state))
                discovered = state_when(lambda lan: len(lan['candidates']) == 1)['lan']['candidates'][0]
                first = {key: discovered[key] for key in ('ip', 'device_id', 'target')}
                self.assertEqual(req('/api/lan/connect', first)[0], 202)
                state = state_when(lambda lan: bool(lan['session']))
                session = state['lan']['session']
                self.assertIsNone(state['usb_session'])
                self.assertEqual(state['lan']['channels'][0]['color'], '#010203')
                self.assertEqual(req('/api/connect', {'port': 'COM7'})[0], 409)
                self.assertEqual(req('/api/lan/argb', dict(session='0' * 32, channel=1, kind='rgb', value='#112233'))[0], 409)
                self.assertEqual(req('/api/lan/argb', dict(session=session, channel=1, kind='brightness', value=7))[0], 400)
                self.assertEqual(req('/api/lan/argb', dict(session=session, channel=1, kind='rgb', value='#112233'))[0], 409)
                wire.apply.assert_called_once_with('LED 1 17 34 51')  # ACK without changed readback is not success.
                self.assertEqual(req('/api/lan/disconnect', {})[0], 200)
                usb._open.assert_not_called()
            finally:
                server.shutdown()
                worker.join(3)


class LightLanRecoveryTests(unittest.TestCase):
    def test_dhcp_resolution_opens_only_the_same_unambiguous_id_and_connector(self):
        from pc_app.light import lan
        chosen = lan.Selection(IP, ID, TARGET)
        moved = LanCandidate(ID, '192.168.1.16', TARGET)
        wrong_connector = LanCandidate(ID, moved.ip, TARGET.replace('CDC', 'UART'))
        different = LanCandidate('001122334455', '192.168.1.18', TARGET)
        cancelled = Event()
        with patch.object(lan, '_open', side_effect=[OSError('old IP'), 'verified socket']) as open_local, \
                patch.object(lan, 'discover_controllers', return_value=[moved, different]):
            self.assertEqual(lan._connect(chosen, cancelled, True), 'verified socket')
            open_local.assert_called_with(lan.Selection(moved.ip, ID, TARGET), cancelled)
        for candidates in ([different], [wrong_connector], [moved, LanCandidate(ID, '192.168.1.19', TARGET)]):
            with self.subTest(candidates=candidates), patch.object(lan, '_open', side_effect=OSError) as open_local, \
                    patch.object(lan, 'discover_controllers', return_value=candidates):
                with self.assertRaises(OSError):
                    lan._connect(chosen, cancelled, True)
                open_local.assert_called_once_with(chosen, cancelled)

    def test_loss_drops_session_before_reconnect_and_never_replays_a_write(self):
        from pc_app.light.lan import LightLan, Selection
        first, second = Mock(), Mock()
        first.zones.side_effect = [ZONES.decode().splitlines(), ZONES.decode().splitlines(), OSError('late reply')]
        second.zones.return_value = ZONES.decode().splitlines()
        chosen = Selection(IP, ID, TARGET)
        moved = Selection('192.168.1.16', ID, TARGET)
        opener = Mock(side_effect=[(first, chosen), (second, moved)])
        owner = LightLan(connect=opener)
        self.addCleanup(owner.close)
        owner.connect(chosen)
        self.await_state(owner, 'session')
        old = owner.state()['session']
        with patch('pc_app.light.lan.RETRY_SECONDS', 0):
            with self.assertRaisesRegex(RequestError, 'not verified'):
                owner.apply(old, 1, 'rgb', '#112233')
        self.assertIsNone(owner.state()['session'])
        self.assertEqual(owner.state()['channels'], [])
        self.await_state(owner, 'session')
        self.assertNotEqual(old, owner.state()['session'])
        self.assertEqual(owner.state()['identity']['ip'], moved.ip)
        self.assertEqual(opener.call_args.args[::2], (chosen, True))
        with self.assertRaisesRegex(RequestError, 'changed'):
            owner.apply(old, 1, 'rgb', '#112233')
        first.apply.assert_called_once_with('LED 1 17 34 51')
        second.apply.assert_not_called()

    def test_verified_controller_recovers_after_more_than_three_failures(self):
        from pc_app.light.lan import LightLan, Selection, _retry_delay
        chosen = Selection(IP, ID, TARGET)
        first, recovered = Mock(), Mock()
        first.zones.side_effect = [ZONES.decode().splitlines(), OSError('offline')]
        recovered.zones.return_value = ZONES.decode().splitlines()
        opener = Mock(side_effect=[(first, chosen)] + [OSError('offline')] * 5 + [(recovered, chosen)])
        owner = LightLan(connect=opener)
        self.addCleanup(owner.close)
        owner.connect(chosen)
        self.await_state(owner, 'session')
        old = owner.state()['session']
        with patch('pc_app.light.lan.RETRY_SECONDS', 0):
            owner._poll_at = 0
            owner.service()
            self.assertIsNone(owner.state()['session'])
            self.await_state(owner, 'session')
        self.assertEqual(opener.call_count, 7)
        self.assertNotEqual(old, owner.state()['session'])
        self.assertTrue(all(call.args[2] for call in opener.call_args_list[1:]))
        self.assertEqual(_retry_delay(100), 30.0)
        recovered.apply.assert_not_called()

    def test_connect_completing_after_disconnect_is_closed_not_published(self):
        from pc_app.light.lan import LightLan, Selection
        entered, finish = Event(), Event()
        wire = Mock()
        wire.zones.return_value = ZONES.decode().splitlines()
        chosen = Selection(IP, ID, TARGET)

        def open_after_cancel(selection, cancelled, _retry):
            entered.set()
            self.assertTrue(finish.wait(2))
            self.assertTrue(cancelled.is_set())
            return wire, selection

        owner = LightLan(connect=open_after_cancel)
        self.addCleanup(owner.close)
        self.addCleanup(finish.set)
        owner.connect(chosen)
        self.assertTrue(entered.wait(2))
        owner.disconnect()
        finish.set()
        owner.close()
        self.assertFalse(owner.reserved)
        self.assertIsNone(owner.state()['session'])
        wire.close.assert_called_once()

    def await_state(self, owner, key):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            owner.service()
            if owner.state()[key]:
                return
            time.sleep(.01)
        self.fail(repr(owner.state()))
