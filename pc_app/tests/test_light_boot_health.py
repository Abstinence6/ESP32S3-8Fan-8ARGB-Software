"""Post-update success requires fresh, identity-bound C6 startup confirmation."""
from collections import deque
from dataclasses import replace
import hashlib
from threading import Event, Thread
import time
import unittest
from unittest.mock import Mock, patch

from pc_app.light import firmware_update as firmware
from pc_app.light.lan import LightLan
from pc_app.light.transport import LightSerial, RequestError
from pc_app.tests.test_light_firmware_update import ELF, MAC, UpdateWire, app
from pc_app.tests.test_light_lan_update import CURRENT, IMAGE, SELECTION, SOURCE, Wire as LanWire


def record(target, state='HEALTHY', **changes):
    fields = dict(VERSION='1', STATE=state, REASON='NONE' if state == 'HEALTHY' else 'SETTLING',
                  RELEASE=str(target.release), ELF=target.elf, ACTIVE=str(target.slot),
                  ROLLBACK='1', PENDING='0' if state == 'HEALTHY' else '1', UPTIME_MS='4200')
    fields.update(changes)
    return 'BOOTHEALTH ' + ' '.join(f'{key}={value}' for key, value in fields.items())


class HealthReplies:
    """Pause a later read so an actual maintenance worker remains observable."""
    def __init__(self, lines, pause_second=False):
        self.lines = deque(lines)
        self.calls = 0
        self.pause_second = pause_second
        self.entered, self.release = Event(), Event()

    def next(self):
        self.calls += 1
        if self.pause_second and self.calls == 2:
            self.entered.set()
            if not self.release.wait(3):
                raise OSError('Test did not release boot-health read.')
        if len(self.lines) > 1:
            return self.lines.popleft()
        return self.lines[0]


class HealthSerial(UpdateWire):
    def __init__(self, replies=None, *, supported=True, **kwargs):
        super().__init__(**kwargs)
        self.fields += ' OTA=1' + (' BOOT_HEALTH=1' if supported else '')
        self.replies = replies

    def write(self, payload):
        if payload == b'BOOTHEALTH?\n':
            self.commands.append('BOOTHEALTH?')
            self.out.append((self.replies.next() + '\r\n').encode())
            return len(payload)
        return super().write(payload)


class HealthLan(LanWire):
    def __init__(self, target=CURRENT, replies=None):
        super().__init__(target)
        self.replies = replies

    def _record(self, command, prefix):
        if command == 'BOOTHEALTH?':
            self.commands.append(command)
            return self.replies.next()
        result = super()._record(command, prefix)
        if command == 'VERSION?':
            result += ' OTA=1' + (' BOOT_HEALTH=1' if self.target.boot_health else '')
        return result


class BootHealthParserTests(unittest.TestCase):
    target = replace(CURRENT, boot_health=True)

    def test_readback_binds_release_elf_slot_and_pending_state(self):
        wire = Mock()
        wire._record.return_value = record(self.target, UPTIME_MS=str(0xffffffff))
        result = firmware.read_boot_health(wire, self.target)
        self.assertEqual(result, dict(supported=True, state='healthy', reason='NONE', release=20,
                                     slot='0x10000', rollback=True, pending=False, uptime_ms=0xffffffff))
        wire._record.assert_called_once_with('BOOTHEALTH?', 'BOOTHEALTH ')
        self.assertNotIn('ELF', repr(result))
        self.assertNotIn(MAC, repr(result))

    def test_stale_or_malformed_health_never_confirms_the_application(self):
        valid = record(self.target)
        invalid = [record(self.target, **change) for change in (
            {'VERSION': '2'}, {'RELEASE': '19'}, {'ELF': 'b2' * 32}, {'ACTIVE': str(0x150000)},
            {'PENDING': '1'}, {'REASON': 'SETTLING'}, {'STATE': 'UNKNOWN'}, {'ROLLBACK': '2'},
            {'UPTIME_MS': '-1'}, {'UPTIME_MS': str(0x100000000)}, {'RELEASE': '+20'},
            {'REASON': 'bad.reason'}, {'REASON': 'X' * 33}, {'UNEXPECTED': '1'},
        )]
        invalid.extend((valid + ' STATE=HEALTHY', valid.replace(' ROLLBACK=1', ''),
                        valid + ' garbage', valid + ' ' * 384))
        for line in invalid:
            with self.subTest(line=line), self.assertRaises(firmware.FlashRefused):
                firmware.read_boot_health(Mock(_record=Mock(return_value=line)), self.target)

    def test_legacy_capability_does_not_query_or_claim_health(self):
        wire, observe = Mock(), Mock()
        result = firmware.wait_boot_health(wire, replace(self.target, boot_health=False), 0, observe)
        self.assertEqual(result, dict(supported=False, state='unsupported', rollback=None))
        wire._record.assert_not_called()
        observe.assert_called_once_with(result)

    def test_wait_polls_only_health_until_healthy_and_reports_intermediate_state(self):
        wire = Mock(_record=Mock(side_effect=[record(self.target, 'CHECKING'), record(self.target)]))
        states = []
        with patch('pc_app.light.firmware_update.time.sleep') as sleep:
            result = firmware.wait_boot_health(wire, self.target, time.monotonic() + 3, states.append)
        self.assertEqual([item['state'] for item in states], ['checking', 'healthy'])
        self.assertEqual(result['state'], 'healthy')
        self.assertEqual([call.args for call in wire._record.call_args_list], [('BOOTHEALTH?', 'BOOTHEALTH ')] * 2)
        sleep.assert_called_once()
        wire._write.assert_not_called()

    def test_failed_and_expired_checks_never_become_success(self):
        for state, reason, message in [('FAILED', 'LOCAL_INIT', 'failed'), ('CHECKING', 'SETTLING', 'deadline')]:
            wire = Mock(_record=Mock(return_value=record(self.target, state, REASON=reason)))
            observe = Mock()
            with self.subTest(state=state), self.assertRaisesRegex(firmware.FlashRefused, message):
                firmware.wait_boot_health(wire, self.target, time.monotonic() - 1, observe)
            wire._record.assert_called_once()
            wire._write.assert_not_called()
            self.assertEqual(observe.call_args.args[0]['state'], state.lower())

    def test_usb_ota_boot_window_covers_firmware_watchdog_before_reopening(self):
        with patch('pc_app.light.firmware_update.time.sleep') as sleep:
            firmware.wait_usb_boot_window()
        sleep.assert_called_once_with(firmware.USB_OTA_BOOT_GRACE_SECONDS)
        # Firmware can spend 15 s pending, then reboot; DTR must not interrupt it.
        self.assertGreaterEqual(firmware.USB_OTA_BOOT_GRACE_SECONDS, 18)


class BootHealthMaintenanceTests(unittest.TestCase):
    usb_target = firmware.FlashTarget(MAC, 'native_usb', 0x150000, '14', ELF, b'\xff' * 8, 2, boot_health=True)

    def controller(self, old, after, *, timeout=.05, on_open=None):
        wires = iter((old, after))

        def connect(_):
            candidate = next(wires, None)
            if candidate is None:
                raise OSError('Synthetic device absent.')
            if on_open:
                on_open(candidate)
            return candidate

        # Exercise the production USB reply deadlines. The separate reconnect
        # budget controls tests for expiry of the boot-health check.
        result = LightSerial(lambda: [{'device': 'COM7', 'label': 'C6'}], connect,
                             firmware_reconnect_timeout=timeout)
        result.connect('COM7')
        self.addCleanup(result.disconnect)
        self.addCleanup(result.wait_for_firmware)
        return result

    @staticmethod
    def image(board=False):
        raw = app(board=firmware.BOARD_MARKER if board else b'')
        return firmware.inspect_image(raw, hashlib.sha256(raw).hexdigest())

    def test_serial_worker_waits_without_holding_ui_lock_or_reflashing(self):
        replies = HealthReplies([record(self.usb_target, 'CHECKING'), record(self.usb_target)], pause_second=True)
        self.addCleanup(replies.release.set)
        after = HealthSerial(replies)
        controller = self.controller(UpdateWire(elf='ab' * 32), after, timeout=3)
        before_session = controller.state()['session']
        flash = Mock()
        offer = controller.inspect_firmware()['offer']
        controller.start_firmware_update(offer, self.image(), flash=flash)
        try:
            self.assertTrue(replies.entered.wait(2))
            states, returned = [], Event()

            def read_state():
                states.append(controller.state())
                returned.set()

            reader = Thread(target=read_state, daemon=True)
            reader.start()
            self.assertTrue(returned.wait(.5), 'Health wait must leave UI/state lock available.')
            reader.join(1)
            state = states[0]
            self.assertFalse(state['connected'])
            self.assertIsNone(state['session'])
            self.assertTrue(state['firmware']['active'])
            self.assertEqual(state['firmware']['phase'], 'boot_check')
            self.assertEqual(state['firmware']['boot_health']['state'], 'checking')
            with self.assertRaises(RequestError):
                controller.apply(1, 'power', False)
        finally:
            replies.release.set()
            controller.wait_for_firmware()
        state = controller.state()
        self.assertEqual(state['firmware']['phase'], 'complete')
        self.assertEqual(state['firmware']['boot_health']['state'], 'healthy')
        self.assertTrue(state['connected'])
        self.assertNotEqual(state['session'], before_session)
        self.assertEqual(after.commands.count('BOOTHEALTH?'), 2)
        self.assertNotIn('OFF 1', after.commands)
        flash.assert_called_once()

    def test_serial_worker_refuses_failed_timeout_and_wrong_elf(self):
        cases = [record(self.usb_target, 'FAILED', REASON='LOCAL_INIT'),
                 record(self.usb_target, 'CHECKING'), record(self.usb_target, ELF='a1' * 32)]
        for line in cases:
            with self.subTest(line=line):
                after = HealthSerial(HealthReplies([line]))
                controller = self.controller(UpdateWire(elf='ab' * 32), after, timeout=0)
                flash = Mock()
                controller.start_firmware_update(controller.inspect_firmware()['offer'], self.image(), flash=flash)
                controller.wait_for_firmware()
                state = controller.state()
                self.assertEqual(state['firmware']['phase'], 'failed')
                self.assertFalse(state['connected'])
                self.assertIsNone(state['session'])
                self.assertTrue(after.closed)
                self.assertFalse(state['firmware']['active'])
                flash.assert_called_once()

    def test_serial_legacy_build_is_complete_but_health_is_explicitly_unsupported(self):
        after = HealthSerial(supported=False)
        controller = self.controller(UpdateWire(elf='ab' * 32), after)
        flash = Mock()
        controller.start_firmware_update(controller.inspect_firmware()['offer'], self.image(), flash=flash)
        controller.wait_for_firmware()
        result = controller.state()['firmware']
        self.assertEqual(result['phase'], 'complete', result.get('error'))
        self.assertEqual(result['boot_health'], dict(supported=False, state='unsupported', rollback=None))
        self.assertNotIn('BOOTHEALTH?', after.commands)
        flash.assert_called_once()

    @patch('pc_app.light.firmware_update.ota_source', return_value=SOURCE)
    def test_usb_controlled_ota_does_not_reopen_serial_during_pending_boot_window(self, _):
        expected = replace(self.usb_target, slot=0x10000, board=firmware.WAVESHARE_BOARD)
        after = HealthSerial(HealthReplies([record(expected)]), running='0x10000')
        after.ota += f' BOARD={firmware.WAVESHARE_BOARD}'
        old = UpdateWire(elf='ab' * 32, ota_ip=SELECTION.ip)
        old.ota += f' BOARD={firmware.WAVESHARE_BOARD} LOCAL=1'
        opened = []
        controller = self.controller(old, after, timeout=2, on_open=opened.append)
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        def grace():
            self.assertTrue(old.closed)
            entered.set()
            self.assertTrue(release.wait(3))

        send = Mock()
        with patch('pc_app.light.firmware_update.wait_usb_boot_window', side_effect=grace) as wait:
            controller.start_ota_update(controller.inspect_firmware()['offer'], self.image(board=True), None, send=send)
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(opened, [old], 'Reopening may toggle DTR and invalidate the pending image.')
                state = controller.state()
                self.assertEqual(state['firmware']['phase'], 'boot_wait')
                self.assertTrue(state['firmware']['active'])
                self.assertIsNone(state['session'])
                self.assertEqual(after.commands, [])
            finally:
                release.set()
                controller.wait_for_firmware()
            wait.assert_called_once()
        self.assertEqual(opened, [old, after])
        self.assertEqual(controller.state()['firmware']['phase'], 'complete')
        self.assertEqual(controller.state()['firmware']['boot_health']['state'], 'healthy')
        self.assertEqual(sum(command.startswith('OTA ARM') for command in old.commands), 1)
        send.assert_called_once()

    @patch('pc_app.light.firmware_update.ota_source', return_value=SOURCE)
    @patch('pc_app.light.firmware_update.wait_usb_boot_window')
    def test_usb_controlled_ota_reports_previous_image_without_retry(self, wait, _):
        old = UpdateWire(elf='ab' * 32, ota_ip=SELECTION.ip)
        old.ota += f' BOARD={firmware.WAVESHARE_BOARD} LOCAL=1'
        previous = UpdateWire(elf='ab' * 32)
        previous.ota += f' BOARD={firmware.WAVESHARE_BOARD}'
        controller = self.controller(old, previous, timeout=0)
        send = Mock()
        controller.start_ota_update(controller.inspect_firmware()['offer'], self.image(board=True), None, send=send)
        controller.wait_for_firmware()
        state = controller.state()
        self.assertEqual(state['firmware']['phase'], 'failed')
        self.assertIn('previous C6 application', state['firmware']['error'])
        self.assertFalse(state['connected'])
        self.assertIsNone(state['session'])
        self.assertTrue(previous.closed)
        self.assertNotIn('BOOTHEALTH?', previous.commands)
        self.assertEqual(sum(command.startswith('OTA ARM') for command in old.commands), 1)
        send.assert_called_once()
        wait.assert_called_once()

    def lan(self, after, *, timeout=0):
        current = HealthLan(CURRENT)
        opened = Mock(return_value=(after, SELECTION))
        owner = LightLan(connect=opened, firmware_reconnect_timeout=timeout)
        owner._wire, owner._selection = current, SELECTION
        owner._session, owner._cancel = '1' * 32, Event()
        self.addCleanup(owner.close)
        return owner, owner.device(owner._session), current, opened

    @patch('pc_app.light.firmware_update.ota_source', return_value=SOURCE)
    def test_paired_lan_worker_waits_for_health_with_one_upload_and_one_arm(self, _):
        expected = replace(CURRENT, slot=0x150000, elf=IMAGE.elf, release=IMAGE.release, boot_health=True)
        replies = HealthReplies([record(expected, 'CHECKING'), record(expected)], pause_second=True)
        self.addCleanup(replies.release.set)
        after = HealthLan(expected, replies)
        owner, device, current, opened = self.lan(after, timeout=3)
        send = Mock()
        device.start_ota_update(device.inspect_firmware()['offer'], IMAGE, None, send=send)
        try:
            self.assertTrue(replies.entered.wait(2))
            owner.service()
            state = owner.state()
            self.assertTrue(state['firmware']['active'])
            self.assertEqual(state['firmware']['phase'], 'boot_check')
            self.assertEqual(state['firmware']['boot_health']['state'], 'checking')
            self.assertIsNone(state['session'])
            with self.assertRaises(RequestError):
                device.lighting('off_all', {})
        finally:
            replies.release.set()
            owner._firmware_future.result(timeout=3)
            owner.service()
        state = owner.state()
        self.assertEqual(state['firmware']['phase'], 'complete')
        self.assertEqual(state['firmware']['boot_health']['state'], 'healthy')
        self.assertTrue(state['authenticated'])
        self.assertNotEqual(state['session'], '1' * 32)
        self.assertEqual(after.commands.count('BOOTHEALTH?'), 2)
        self.assertEqual(sum(command.startswith('OTA ARM') for command in current.commands), 1)
        send.assert_called_once()
        opened.assert_called_once()

    @patch('pc_app.light.firmware_update.ota_source', return_value=SOURCE)
    def test_paired_lan_failed_health_or_previous_image_never_completes(self, _):
        expected = replace(CURRENT, slot=0x150000, elf=IMAGE.elf, release=IMAGE.release, boot_health=True)
        cases = [(expected, record(expected, 'FAILED', REASON='CONFIRM'), 'self-check failed'),
                 (expected, record(expected, 'CHECKING'), 'deadline'),
                 (expected, record(expected, ACTIVE=str(CURRENT.slot)), 'expected application'),
                 (CURRENT, None, 'previous C6 application')]
        for target, line, reason in cases:
            with self.subTest(reason=reason):
                after = HealthLan(target, HealthReplies([line]) if line else None)
                owner, device, current, _ = self.lan(after)
                send = Mock()
                device.start_ota_update(device.inspect_firmware()['offer'], IMAGE, None, send=send)
                owner._firmware_future.result(timeout=3)
                owner.service()
                state = owner.state()
                self.assertEqual(state['firmware']['phase'], 'failed')
                self.assertIn(reason, state['firmware']['error'])
                self.assertIsNone(state['session'])
                self.assertTrue(after.closed)
                self.assertEqual(sum(command.startswith('OTA ARM') for command in current.commands), 1)
                send.assert_called_once()
                if target == CURRENT:
                    self.assertNotIn('BOOTHEALTH?', after.commands)

    @patch('pc_app.light.firmware_update.ota_source', return_value=SOURCE)
    def test_paired_lan_legacy_build_never_issues_health_query(self, _):
        after = HealthLan(replace(CURRENT, slot=0x150000, elf=IMAGE.elf, release=IMAGE.release))
        owner, device, _, _ = self.lan(after)
        send = Mock()
        device.start_ota_update(device.inspect_firmware()['offer'], IMAGE, None, send=send)
        owner._firmware_future.result(timeout=3)
        owner.service()
        result = owner.state()['firmware']
        self.assertEqual(result['phase'], 'complete')
        self.assertEqual(result['boot_health']['state'], 'unsupported')
        self.assertNotIn('BOOTHEALTH?', after.commands)
        send.assert_called_once()
