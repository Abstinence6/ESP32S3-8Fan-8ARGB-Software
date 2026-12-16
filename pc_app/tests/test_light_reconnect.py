"""Delayed controllers, intermittent USB and owner/worker cancellation."""
import errno
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from pc_app.lan_control import HELLO, LanPort
from pc_app.light import firmware_update as firmware, lan
from pc_app.light.connection import UsbIdentity, save_settings
from pc_app.light.transport import LightSerial, RequestError
from pc_app.tests.test_light_auto_connect import usb
from pc_app.tests.test_light_auto_discovery import native, PresenceWire
from pc_app.tests.test_light_firmware_update import app, UpdateWire
from pc_app.tests.test_light_lan import IP, ID, TARGET, ZONES
from pc_app.tests.test_light_transport import ControllerWire


class UsbReconnectTests(unittest.TestCase):
    def setUp(self):
        self.ports = [usb()]
        self.settings = Path(self.enterContext(TemporaryDirectory())) / 'usb.json'
        save_settings(self.settings, True, UsbIdentity.from_record(self.ports[0]))

    def make_owner(self, opener, **kwargs):
        owner = LightSerial(lambda: list(self.ports), opener, connection_settings=self.settings, **kwargs)
        self.addCleanup(owner.disconnect)
        self.addCleanup(owner.shutdown_auto_connect)
        return owner

    def test_busy_for_minutes_same_port_recovers_without_unplug_or_command_replay(self):
        ready = ControllerWire()
        opener = Mock(side_effect=[OSError(errno.EBUSY, 'busy')] * 9 + [ready])
        owner = self.make_owner(opener)
        with patch('pc_app.light.transport.time.monotonic', return_value=100) as clock:
            for attempt, delay in enumerate([2, 2, 5, 10, 20, 40, 60, 60, 60], 1):
                self.assertFalse(owner.service_auto_connect())
                self.assertEqual(owner.state()['auto_connect']['retry_in'], delay)
                self.assertFalse(owner.automatic_connection_policy()['lan_allowed'])
                clock.return_value += delay - 1
                self.assertFalse(owner.service_auto_connect())
                self.assertEqual(opener.call_count, attempt)
                clock.return_value += 1
            self.assertTrue(owner.service_auto_connect())
        self.assertEqual(ready.commands, ['PING', 'ARGBSTATE?'])
        self.assertIsNone(owner.state()['auto_connect']['retry_in'])

    def test_slow_handshake_uses_extended_timeout_only_while_connecting(self):
        wire = ControllerWire()
        owner = self.make_owner(lambda _: wire)
        with patch('pc_app.light.transport.time.monotonic', return_value=100) as clock:
            read = wire.read_until

            def delayed(**kwargs):
                if wire.commands[-1] in ('PING', 'OFF 1'):
                    clock.return_value += 3
                return read(**kwargs)
            wire.read_until = delayed
            self.assertTrue(owner.service_auto_connect())
            with self.assertRaises(RequestError):
                owner.apply(1, 'power', False)
            self.assertTrue(wire.closed)
            self.assertEqual(wire.commands.count('OFF 1'), 1)

    def test_timeout_then_early_drop_backs_off_and_resume_checks_same_identity(self):
        first, second, third = ControllerWire(), ControllerWire(), ControllerWire()
        opener = Mock(side_effect=[first, second, third])
        owner = self.make_owner(opener)
        with patch('pc_app.light.transport.time.monotonic', return_value=100) as clock:
            def late(**_):
                clock.return_value += 6
                return b'PONG 5\r\n'
            first.read_until = late
            self.assertFalse(owner.service_auto_connect())
            self.assertTrue(first.closed)
            self.assertEqual(owner.state()['auto_connect']['retry_in'], 5)
            clock.return_value += 5
            self.assertTrue(owner.service_auto_connect())
            old = owner.state()['session']
            second.read_until = Mock(side_effect=OSError('removed'))
            self.assertFalse(owner.state()['connected'])
            self.assertEqual(owner.state()['auto_connect']['retry_in'], 10)
            owner.observe_host('SUSPEND')
            owner.observe_host('AWAKE')
            self.assertTrue(owner.service_auto_connect())
            self.assertNotEqual(owner.state()['session'], old)
            self.assertEqual(third.commands[:2], ['PING', 'ARGBSTATE?'])
            self.assertEqual(opener.call_count, 3)

    def test_serial_driver_error_on_opening_handshake_retries_known_device(self):
        from serial import SerialException
        failed, ready = ControllerWire(), ControllerWire()
        failed.read_until = Mock(side_effect=SerialException('not ready'))
        owner = self.make_owner(Mock(side_effect=[failed, ready]), background_open=True)
        owner.service_auto_connect()
        with self.assertRaises(RequestError):
            owner._pending_open[1].result(timeout=2)
        self.assertFalse(owner.service_auto_connect())
        self.assertTrue(failed.closed)
        self.assertTrue(owner.state()['auto_connect']['can_retry'])
        owner.retry_now()
        owner.service_auto_connect()
        owner._pending_open[1].result(timeout=2)
        self.assertTrue(owner.service_auto_connect())
        self.assertEqual(ready.commands, ['PING', 'ARGBSTATE?'])

    def test_retry_now_requires_scheduled_verified_target_and_rechecks_inventory(self):
        opener = Mock(side_effect=[OSError('transient driver failure'), ControllerWire()])
        owner = self.make_owner(opener)
        self.assertFalse(owner.service_auto_connect())
        self.assertTrue(owner.state()['auto_connect']['can_retry'])
        self.ports = [usb(serial='replacement')]
        owner.retry_now()
        self.assertFalse(owner.service_auto_connect())
        opener.assert_called_once()
        owner.disconnect()
        owner.observe_host('SUSPEND')
        owner.observe_host('AWAKE')
        with self.assertRaises(RequestError):
            owner.retry_now()
        self.ports = [usb()]
        self.assertFalse(owner.service_auto_connect())
        opener.assert_called_once()

    def test_background_probe_is_exclusive_and_late_success_cannot_survive_disable(self):
        first, second = ControllerWire(), ControllerWire()
        owner = self.make_owner(Mock(side_effect=[first, second]), background_open=True)
        self.assertFalse(owner.service_auto_connect())
        owner._pending_open[1].result(timeout=2)
        self.assertTrue(owner.state()['auto_connect']['opening'])
        self.assertIsNone(owner.state()['session'])
        with self.assertRaises(RequestError):
            owner.connect('COM7')
        with self.assertRaises(RequestError):
            owner.pause_usb_for_lan()
        owner.set_auto_connect(False)
        owner.set_auto_connect(True)
        self.assertFalse(owner.service_auto_connect())
        self.assertTrue(first.closed)
        self.assertIsNone(owner.state()['session'])
        self.assertFalse(owner.service_auto_connect())
        owner._pending_open[1].result(timeout=2)
        self.assertTrue(owner.service_auto_connect())
        self.assertTrue(owner.state()['connected'])
        self.assertFalse(second.closed)

    def test_recycled_port_between_worker_and_publication_closes_unpublished_handle(self):
        first = ControllerWire()
        owner = self.make_owner(lambda _: first, background_open=True)
        owner.service_auto_connect()
        owner._pending_open[1].result(timeout=2)
        self.ports = [usb(serial='replacement')]
        self.assertFalse(owner.service_auto_connect())
        self.assertTrue(first.closed)
        self.assertFalse(owner.state()['connected'])
        self.assertFalse(owner.automatic_connection_policy()['lan_allowed'])

    def test_shutdown_discards_unconsumed_first_use_success_without_saving_it(self):
        self.settings.unlink()
        self.ports = [native()]
        wire = PresenceWire()
        owner = self.make_owner(lambda _: wire, background_open=True)
        owner.service_auto_connect()
        owner._pending_open[1].result(timeout=2)
        owner.shutdown_auto_connect()
        self.assertTrue(wire.closed)
        self.assertFalse(self.settings.exists())
        self.assertIsNone(owner.state()['session'])

    def test_update_can_return_after_old_30_second_limit_with_one_flash(self):
        before, after = UpdateWire(elf='ab' * 32), UpdateWire()
        opener = Mock(side_effect=[before, after])
        owner = self.make_owner(opener)
        owner.connect('COM7')
        offer = owner.inspect_firmware()
        raw = app()
        image = firmware.inspect_image(raw, hashlib.sha256(raw).hexdigest())
        flash = Mock(side_effect=lambda *_: self.ports.clear())
        with patch('pc_app.light.transport.time.monotonic', return_value=100) as clock:
            def advance(seconds):
                clock.return_value += seconds
                if clock.return_value >= 155:
                    self.ports = [usb()]
            with patch('pc_app.light.transport.time.sleep', side_effect=advance):
                owner.start_firmware_update(offer['offer'], image, flash=flash)
                owner.wait_for_firmware()
        flash.assert_called_once()
        self.assertEqual(opener.call_count, 2)
        self.assertEqual(owner.state()['firmware']['phase'], 'complete')


class LanReconnectTests(unittest.TestCase):
    def test_fragmented_greeting_cannot_extend_deadline(self):
        sock = Mock()
        sock.recv.side_effect = [HELLO[:1], HELLO[1:2], HELLO[2:]]
        with patch('pc_app.lan_control.socket.create_connection', return_value=sock), \
                patch('pc_app.lan_control.time.monotonic', side_effect=[0, 0, 3, 4.1]):
            with self.assertRaises(TimeoutError):
                LanPort(IP, connect_timeout=4)
        sock.close.assert_called_once()
        sock.sendall.assert_not_called()

    def test_initial_zone_read_may_be_slow_but_live_commands_keep_short_deadline(self):
        selected = lan.Selection(IP, ID, TARGET)
        cancelled = Event()
        with patch('pc_app.light.lan.time.monotonic', return_value=100) as clock:
            class SlowPort:
                def write(self, data):
                    self.ready = clock.return_value + 1.8

                @property
                def in_waiting(self):
                    clock.return_value += .2
                    return len(ZONES) if clock.return_value >= self.ready else 0

                def read(self, count):
                    return ZONES
            wire = lan.C6Wire(SlowPort(), cancelled, {})
            owner = lan.LightLan(connect=lambda *_: (wire, selected))
            self.addCleanup(owner.close)
            _, _, zones = owner._open_ready(selected, cancelled, True)
            self.assertEqual(len(zones), 8)
            with self.assertRaises(OSError):
                wire.zones()

    def test_resume_preempts_backoff_but_disabled_recovery_releases_reservation(self):
        chosen = lan.Selection(IP, ID, TARGET)
        owner = lan.LightLan(connect=Mock(side_effect=OSError('offline')))
        self.addCleanup(owner.close)
        owner._remembered = chosen
        owner.service_auto_connect()
        with self.assertRaises(OSError):
            owner._opening.result(timeout=2)
        owner.service()
        self.assertGreater(owner.state()['retry_in'], 0)
        owner.observe_host('SUSPEND')
        owner.observe_host('AWAKE')
        owner.service()
        self.assertIsNotNone(owner._opening)
        with self.assertRaises(OSError):
            owner._opening.result(timeout=2)
        owner.service()
        self.assertGreater(owner.state()['retry_in'], 0)
        owner.set_auto_connect(False)
        self.assertFalse(owner.reserved)
        with self.assertRaises(RequestError):
            owner.retry_now()
        owner.observe_host('SUSPEND')
        owner.observe_host('AWAKE')
        owner.service()
        self.assertEqual(owner._connect.call_count, 2)
