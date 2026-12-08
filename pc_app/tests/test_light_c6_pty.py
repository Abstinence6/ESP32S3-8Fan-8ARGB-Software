"""Run with LIGHT_C6_FIRMWARE_ROOT pointing to the C6 Light firmware snapshot."""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from pc_app.light.connection import check_direct_usb
from pc_app.light.transport import BAUD, LightSerial, RequestError
from pc_app.serial_owner import SerialPortUnownedError


@unittest.skipUnless(os.name == 'posix' and os.environ.get('LIGHT_C6_FIRMWARE_ROOT'),
                     'set LIGHT_C6_FIRMWARE_ROOT for native C6 PTY coverage')
class C6PtyTest(unittest.TestCase):
    def test_headless_heartbeat_arms_production_presence_without_changing_the_scene(self):
        from serial import Serial
        from pc_app.light.server import create_server

        commands = []

        class ObservedSerial(Serial):
            def write(self, data):
                commands.append(data)
                return super().write(data)

        with self.controller(ObservedSerial, '--finite-cdc') as (controller, port):
            controller.connect(port)
            session = controller.state()['session']
            controller.apply(1, 'rgb', '#112233')
            controller.apply(1, 'brightness', 64)
            before = controller.state()['channels']
            presence = controller.raw_console('PCPRESENCE?', session)['lines']
            self.assertEqual(presence, ['PCPRESENCE STATE=UNARMED TIMEOUT_MS=30000 REMAIN_MS=0'])
            with create_server(controller, port=0) as server:
                commands.clear()
                controller._heartbeat_at = 0
                server.service_actions()  # No browser and no HTTP request.
                self.assertEqual(commands, [b'PCPOLICY?\n', b'PCHOST AWAKE\n', b'PCHEARTBEAT\n'])
                presence = controller.raw_console('PCPRESENCE?', session)['lines']
                self.assertEqual(len(presence), 1)
                self.assertRegex(presence[0], r'^PCPRESENCE STATE=ALIVE TIMEOUT_MS=30000 REMAIN_MS=[0-9]+$')
                self.assertGreater(int(presence[0].rsplit('=', 1)[1]), 29000)
                self.assertEqual(controller.state()['channels'], before)
                self.assertEqual(controller.usb_rgb_session(), session)

    def test_raw_console_against_production_c6_firmware_over_pty(self):
        from serial import Serial
        sent = []
        class ObservedSerial(Serial):
            def write(self, data):
                sent.append(data)
                return super().write(data)
        with self.controller(ObservedSerial, '--finite-cdc') as (controller, port):
            controller.connect(port)
            session = controller.state()['session']
            sent.clear()
            result = controller.raw_console('LEDS', session)
            self.assertTrue(any(row.startswith('LEDCOUNTS ') for row in result['lines']), result)
            self.assertEqual(sum(item == b'LEDS\n' for item in sent), 1)
            self.assertEqual(sum(item.startswith(b'CONSOLE_SYNC ') for item in sent), 1)
            self.assertTrue(controller.state()['connected'])
            result = controller.raw_console('COMMAND_NOT_VALID', session)
            self.assertTrue(any(row.startswith('ERR ') for row in result['lines']), result)
            self.assertTrue(controller.state()['connected'])

    def test_host_sdk_and_studio_pixels_reach_production_c6_console(self):
        import http.client
        import json
        import socket
        import struct
        from threading import Thread
        from serial import Serial
        from pc_app.argb_effects import render_effect
        from pc_app.light.server import create_server
        from pc_app.openrgb_native import pack_packet
        from pc_app.tests.test_light_rgb import LightRgbTest

        with tempfile.TemporaryFile() as observed, self.controller(Serial, observed=observed.fileno()) as (controller, port):
            with create_server(controller, port=0, openrgb_native_port=0) as server:
                def action(path, payload, session=None):
                    conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
                    headers = {'Origin': server.origin, 'Content-Type': 'application/json'}
                    if session:
                        headers['X-Light-USB-Session'] = session
                    try:
                        conn.request('POST', path, json.dumps(payload), headers)
                        reply = conn.getresponse()
                        body = json.loads(reply.read())
                        self.assertEqual(reply.status, 200, body)
                        return body
                    finally:
                        conn.close()

                thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
                thread.start()
                try:
                    action('/api/connect', {'port': port})
                    session = controller.state()['session']
                    sdk = action('/api/rgb', dict(action='start', source='sdk', config={}), session)
                    with socket.create_connection(sdk['sdk_address'], timeout=3) as peer:
                        self.assertEqual(LightRgbTest.query(peer, 40, struct.pack('<I', 1)), struct.pack('<I', 1))
                        self.assertIn(b'FanARGB Light\0', LightRgbTest.query(peer, 1, struct.pack('<I', 1)))
                        colors = b'\x05\x08\x0b\0' * 30
                        peer.sendall(pack_packet(0, 1051, struct.pack('<IIH', 10 + len(colors), 1, 30) + colors))
                        self._await_mock_pixels(observed, b'19 ' + b'05080b' * 30)
                        config = dict(channel=1, mode='Gradient', colors=[[3, 6, 9], [14, 12, 10]], brightness=255, speed=50)
                        action('/api/rgb', dict(action='start', source='studio', config=config), session)
                        self.assertEqual(peer.recv(1), b'')
                        pixels = render_effect('Gradient', 30, 0, (3, 6, 9), (14, 12, 10), 255, 1)
                        self._await_mock_pixels(observed, b'18 ' + pixels.hex().encode())
                        action('/api/rgb', dict(action='stop', source='studio', config={}), session)
                finally:
                    server.shutdown()
                    thread.join()

    def _await_mock_pixels(self, observed, wanted):
        import time
        deadline = time.monotonic() + 3
        while True:
            # pread does not move the offset used by the child to append lines.
            data = os.pread(observed.fileno(), 65536, 0)
            if wanted in data.splitlines():
                return
            self.assertLess(time.monotonic(), deadline, data[:2048])
            time.sleep(.01)

    def test_waveshare_console_lighting_diagnostics_have_wire_parity(self):
        from serial import Serial

        firmware = Path(os.environ['LIGHT_C6_FIRMWARE_ROOT']).resolve()
        if not (firmware / 'test/native/c6_status_mock/driver/rmt_tx.h').is_file():
            self.skipTest('C6 snapshot lacks the Waveshare RMT mock')
        commands = []

        class ObservedSerial(Serial):
            def write(self, data):
                commands.append(data)
                return super().write(data)

        with self.controller(ObservedSerial, '--finite-cdc', waveshare=True) as (controller, port):
            controller.connect(port)
            session = controller.state()['session']
            data = controller.lighting_diagnostics(session)
            self.assertEqual((data['session'], data['version']), (session, '13'))
            self.assertEqual(data['pincfg'], dict(state='readback', storage_state='VALID', pending=False,
                                                 effective=[18, 19] + [-1] * 6))
            self.assertEqual(data['argb'], dict(state='readback', counts=[30, 30] + [0] * 6))
            led = data['status_led']
            self.assertEqual((led['state'], led['gpio'], led['fail'], led['last_fail_stage'], led['last_fail_err']),
                             ('readback', 8, 0, 'NONE', 0))
            self.assertEqual(led['attempts'], led['ok'])
            self.assertIn(led['tx'], ('WAIT', 'OK'))  # Depends on time since the simulated boot.
            self.assertEqual(commands, [b'PING\n', b'ARGBSTATE?\n', b'ARGBSTATE?\n',
                                        b'VERSION?\n', b'STATUSLED?\n', b'PINCFG?\n', b'LEDS\n'])
            self.assertEqual(controller.diagnostic_console('led_counts', session), {'counts': [30, 30] + [0] * 6})
            report = controller.diagnostics_report()
            self.assertEqual(report['lighting']['readback']['version'], '13')
            self.assertNotIn('session', report['lighting']['readback'])
            self.assertEqual(commands[7:], [b'LEDS\n'])  # The export never probes.

    def test_busy_real_pty_then_delayed_agent_other_cannot_open_a_recycled_com(self):
        from serial import Serial

        commands, opens = [], []

        class ObservedSerial(Serial):
            def write(self, data):
                commands.append(data)
                return super().write(data)

        with self.controller(ObservedSerial) as (_, tty_path):
            def usb(device, serial_number):
                return dict(device=device, vid=0x303a, pid=0x1001, serial_number=serial_number)

            original = 'native-pty-id'
            ports = [usb('COM7', original)]

            def open_pty(port):
                opens.append(port)
                return ObservedSerial(tty_path, BAUD, timeout=.05, write_timeout=.3, exclusive=True)

            def recycle(_):
                ports[:] = [usb('COM7', 'replacement'), usb('COM24', original)]
                raise SerialPortUnownedError('OTHER')

            controller = LightSerial(lambda: ports, open_pty, timeout=.4, agent_probe=check_direct_usb)
            with patch('pc_app.light.connection.SerialProxyClient', side_effect=ConnectionRefusedError()) as agent, \
                    patch('pc_app.light.transport.AUTO_SCAN_SECONDS', 0), \
                    patch('pc_app.light.transport.AUTO_BUSY_RETRY_SECONDS', 0):
                try:
                    controller.connect('COM7')
                    old = controller.state()['session']
                    controller.disconnect()
                    controller.set_auto_connect(True)
                    commands.clear()
                    with Serial(tty_path, BAUD, exclusive=True):
                        self.assertFalse(controller.service_auto_connect())
                        self.assertEqual(commands, [])
                    agent.side_effect = recycle
                    self.assertFalse(controller.service_auto_connect())
                    self.assertEqual(opens, ['COM7', 'COM7'])  # No actual open after OTHER on recycled COM7.
                    self.assertEqual(commands, [])
                    agent.side_effect = ConnectionRefusedError()
                    self.assertTrue(controller.service_auto_connect())
                    current = controller.state()
                    self.assertEqual(current['port'], 'COM24')
                    self.assertNotEqual(current['session'], old)
                    self.assertEqual(opens, ['COM7', 'COM7', 'COM24'])
                    with self.assertRaises(RequestError) as stale:
                        controller.diagnostic_console('led_counts', old)
                    self.assertEqual(stale.exception.status, 409)
                    self.assertEqual(commands, [b'PING\n', b'ARGBSTATE?\n', b'ARGBSTATE?\n'])
                finally:
                    controller.disconnect()

    def test_poll_resynchronizes_after_a_truncated_native_terminator(self):
        from serial import Serial

        commands = []
        class TruncatedSerial(Serial):
            def write(self, data):
                commands.append(data)
                return super().write(data)

            def read_until(self, expected=b'\n', size=None):
                data = super().read_until(expected, size)
                if len(commands) == 4 and data.rstrip(b'\r\n') == b'ARGBSTATE_END':
                    return b'ARGBSTATE_E'
                return data

        with self.controller(TruncatedSerial) as (controller, port):
            controller.connect(port)
            initial = controller.state()
            state = controller.state()
            self.assertTrue(state['connected'], state['error'])
            self.assertEqual(state['session'], initial['session'])
            self.assertEqual([row['available'] for row in state['channels']], [True, True] + [False] * 6)
            self.assertEqual(commands, [b'PING\n', b'ARGBSTATE?\n', b'ARGBSTATE?\n', b'ARGBSTATE?\n',
                                        b'LEDS\n', b'ARGBSTATE?\n'])

    def test_complete_argb_frame_fits_the_finite_cdc_queue(self):
        from serial import Serial

        firmware = Path(os.environ['LIGHT_C6_FIRMWARE_ROOT']).resolve()
        driver = firmware / 'test/native/light_c6_rgb_driver.cpp'
        if '--finite-cdc' not in driver.read_text():
            self.skipTest('C6 snapshot lacks the finite CDC queue fixture')
        commands = []
        class ObservedSerial(Serial):
            def write(self, data):
                commands.append(data)
                return super().write(data)

        with self.controller(ObservedSerial, '--finite-cdc') as (controller, port):
            controller.connect(port)
            state = controller.state()
            self.assertTrue(state['connected'], state['error'])
            self.assertEqual([row['available'] for row in state['channels']], [True, True] + [False] * 6)
            self.assertEqual(commands, [b'PING\n', b'ARGBSTATE?\n', b'ARGBSTATE?\n'])

    def test_connect_accepts_a_zone_reply_split_by_a_serial_read_timeout(self):
        from serial import Serial

        fragments = []

        class FragmentedSerial(Serial):
            before_gap = None

            def write(self, data):
                self.before_gap = 12 if data == b'ARGBSTATE?\n' else None
                return super().write(data)

            def read(self, size=1):
                # Simulate an empty read after the first 12 real wire bytes.
                if self.before_gap == 0:
                    self.before_gap = None
                    return b''
                data = super().read(size)
                if self.before_gap is not None:
                    self.before_gap -= len(data)
                return data

            def read_until(self, expected=b'\n', size=None):
                data = super().read_until(expected, size)
                if data:
                    fragments.append(data)
                return data

        with self.controller(FragmentedSerial) as (controller, port):
            controller.connect(port)
            self.assertEqual(fragments[:2], [b'PONG 5\n', b'ARGBZONE CH='])
            lines = b''.join(fragments[1:]).splitlines(keepends=True)
            self.assertEqual(len(lines), 9)
            self.assertEqual(lines[-1].rstrip(b'\r\n'), b'ARGBSTATE_END')
            self.assertTrue(all(len(line) < 512 for line in lines))
            state = controller.state()
            self.assertTrue(state['connected'], state['error'])
            self.assertEqual([row['available'] for row in state['channels']], [True, True] + [False] * 6)

    @contextmanager
    def controller(self, serial_type, *driver_args, waveshare=False, build_flags=(), observed=subprocess.DEVNULL):
        import tty

        firmware = Path(os.environ['LIGHT_C6_FIRMWARE_ROOT']).resolve()
        pin_config = 'src/Light/C6PinConfig.cpp'
        # Runtime-PINCFG drivers seed synthetic wiring through mock NVS; the
        # older test driver instead needs compile-time fixture assignments.
        pin_setup = ([pin_config] if (firmware / pin_config).is_file() else
                     ['-DLIGHT_ARGB_GPIOS=18,19,-1,-1,-1,-1,-1,-1'])
        status_led = (['-DFANARGB_LIGHT_C6_WAVESHARE_ZERO_STATUS_LED=1', '-Itest/native/c6_status_mock']
                      if waveshare else [])
        # Host fixtures use the auth module's stub; LANSEC native tests enable
        # FANARGB_TEST_C6_AUTH separately and link the real crypto backend.
        auth = 'src/Light/C6LanAuth.cpp'
        auth_sources = [auth] if (firmware / auth).is_file() else []
        with tempfile.TemporaryDirectory(prefix='light-c6-pty-') as temp:
            exe = Path(temp) / 'bridge'
            subprocess.run(['g++', '-std=c++17', '-Wall', '-Wextra', '-Werror',
                            '-DFANARGB_LIGHT_C6=1', '-DARDUINO_USB_CDC_ON_BOOT=1', *status_led, *build_flags,
                            '-Iinclude', '-Itest/native/mock', 'test/native/mock/Arduino.cpp',
                            'src/ArgbController.cpp', 'src/Light/main.cpp', 'src/Light/C6Network.cpp',
                            'src/Light/C6Ota.cpp', 'test/native/light_c6_rgb_driver.cpp', *pin_setup, *auth_sources,
                            '-o', str(exe)], cwd=firmware, check=True, timeout=45)
            master, slave = os.openpty()
            try:
                try:
                    tty.setraw(slave)
                    port = os.ttyname(slave)
                    proc = subprocess.Popen([str(exe), *driver_args], stdin=master, stdout=observed)
                finally:
                    os.close(master)
            except BaseException:
                os.close(slave)
                raise
            controller = LightSerial(lambda: [{'device': port}],
                                     lambda path: serial_type(path, BAUD, timeout=0.1, write_timeout=0.3),
                                     timeout=0.4)
            try:
                yield controller, port
            finally:
                controller.disconnect()
                os.close(slave)  # Give the native driver EOF on the master.
                try:
                    self.assertEqual(proc.wait(timeout=5), 0)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
