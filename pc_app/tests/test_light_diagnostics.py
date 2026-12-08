"""Read-only lighting diagnostics over real loopback HTTP with an injected console."""
import http.client
from io import BytesIO
import json
from pathlib import Path
from threading import Thread
import unittest
from zipfile import ZipFile

from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial
from pc_app.tests.test_light_transport import ControllerWire


PATH = '/api/lighting/diagnostics'
SESSION_HEADER = 'X-Light-USB-Session'


class DiagnosticsWire(ControllerWire):
    def __init__(self):
        super().__init__()
        self.replies = {
            b'VERSION?\n': b'FW VERSION=13 SERIAL=8 TARGET=ESP32C6_LIGHT PINCFG=1 STATUS_LED=1 USB=CDC OTA=1 CONSOLE_SYNC=1\r\n',
            b'OTA?\n': b'OTA TARGET=FANARGB-OTA-V1:ESP32C6-LIGHT-CDC VERSION=7\r\n',
            b'STATUSLED?\n': b'STATUS_LED GPIO=8 TX=OK ATTEMPTS=3 OK=2 FAIL=1 LAST_FAIL_STAGE=WAIT LAST_FAIL_ERR=263\r\n',
            b'PINCFG?\n': b'PINCFG STATE=VALID PENDING=1 ALLOWED=0,1,2,3,18,19,20,21,22,23 '
                           b'CONFIGURED=0,20,-1,-1,-1,-1,-1,-1 EFFECTIVE=0,19,-1,-1,-1,-1,-1,-1\r\n',
            b'LEDS\n': b'LEDCOUNTS 30 0 0 0 0 0 0 0\r\n',
        }

    def write(self, payload):
        if payload.startswith(b'CONSOLE_SYNC '):
            self.commands.append(payload.decode('ascii').strip())
            self.out.append(payload.rstrip(b'\r\n') + b'\r\n')
            return len(payload)
        if payload not in self.replies:
            return super().write(payload)
        self.commands.append(payload[:-1].decode('ascii'))
        self.out.append(self.replies[payload])
        return len(payload)


class DiagnosticsHttpTest(unittest.TestCase):
    def setUp(self):
        self.wire = DiagnosticsWire()
        self.device = LightSerial(lambda: [{'device': 'COM40'}], lambda _: self.wire, timeout=.03)
        self.server = create_server(self.device, port=0)
        thread = Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01})
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.device.disconnect)
        self.device.connect('COM40')
        self.session = self.device.state()['session']
        self.wire.commands.clear()

    def request(self, method='GET', path=PATH, *, headers=None, body=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        try:
            connection.request(method, path, body=body, headers={SESSION_HEADER: self.session, **(headers or {})})
            response = connection.getresponse()
            self.assertEqual(response.getheader('Cache-Control'), 'no-store')
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_exact_queries_return_structured_driver_and_effective_strip_readback(self):
        status, data = self.request()
        self.assertEqual(status, 200, data)
        self.assertEqual(data, {
            'session': self.session, 'version': '13',
            'status_led': dict(state='readback', gpio=8, tx='OK', attempts=3, ok=2, fail=1,
                               last_fail_stage='WAIT', last_fail_err=263),
            'pincfg': dict(state='readback', storage_state='VALID', pending=True,
                           effective=[0, 19] + [-1] * 6),
            'argb': dict(state='readback', counts=[30] + [0] * 7),
        })
        self.assertEqual(self.wire.commands, ['VERSION?', 'STATUSLED?', 'PINCFG?', 'LEDS'])

    def test_missing_capabilities_skip_the_optional_commands_but_read_counts(self):
        for identity in (b'FW VERSION=7 SERIAL=8',
                         b'FW VERSION=13 TARGET=ESP32C6_LIGHT STATUS_LED=0 PINCFG=0',
                         b'FW VERSION=13 TARGET=ESP32C3_LIGHT STATUS_LED=1 PINCFG=1'):
            with self.subTest(identity=identity):
                self.wire.commands.clear()
                self.wire.replies[b'VERSION?\n'] = identity + b'\n'
                status, data = self.request()
                self.assertEqual(status, 200, data)
                self.assertEqual(data['status_led'], {'state': 'unsupported'})
                self.assertEqual(data['pincfg'], {'state': 'unsupported'})
                self.assertEqual(data['argb'], {'state': 'readback', 'counts': [30] + [0] * 7})
                self.assertEqual(self.wire.commands, ['VERSION?', 'LEDS'])

    def test_controller_rejection_is_not_unsupported_and_preserves_other_evidence(self):
        self.wire.replies[b'STATUSLED?\n'] = b'ERR unknown Light command\n'
        self.wire.replies[b'LEDS\n'] = b'ERR private driver detail\n'
        status, data = self.request()
        self.assertEqual(status, 200, data)
        self.assertEqual(data['status_led'], {'state': 'rejected'})
        self.assertEqual(data['pincfg']['effective'], [0, 19] + [-1] * 6)
        self.assertEqual(data['argb'], {'state': 'rejected'})
        self.assertEqual(self.wire.commands, ['VERSION?', 'STATUSLED?', 'PINCFG?', 'LEDS'])

    def test_firmware_reports_wait_error_and_halted_as_distinct_tx_states(self):
        for tx, attempts, ok, fail, stage, error in (
            ('WAIT', 0, 0, 0, 'NONE', 0), ('ERROR', 1, 0, 1, 'INIT', 261),
            ('HALTED', 4, 1, 3, 'RELEASE', 259),
        ):
            with self.subTest(tx=tx):
                self.wire.replies[b'STATUSLED?\n'] = (f'STATUS_LED GPIO=8 TX={tx} ATTEMPTS={attempts} OK={ok} '
                    f'FAIL={fail} LAST_FAIL_STAGE={stage} LAST_FAIL_ERR={error}\n').encode('ascii')
                status, data = self.request()
                self.assertEqual(status, 200, data)
                self.assertEqual(data['status_led'], dict(state='readback', gpio=8, tx=tx, attempts=attempts,
                                                         ok=ok, fail=fail, last_fail_stage=stage, last_fail_err=error))

    def test_configurable_status_gpio_and_disabled_output_readback(self):
        for pin, tx in ((0, 'OK'), (23, 'OK'), (-1, 'DISABLED')):
            with self.subTest(pin=pin):
                self.wire.replies[b'STATUSLED?\n'] = (f'STATUS_LED GPIO={pin} TX={tx} ATTEMPTS=0 OK=0 '
                    'FAIL=0 LAST_FAIL_STAGE=NONE LAST_FAIL_ERR=0\n').encode('ascii')
                status, data = self.request()
                self.assertEqual(status, 200, data)
                self.assertEqual((data['status_led']['gpio'], data['status_led']['tx']), (pin, tx))

    def test_missing_terminator_or_malformed_reply_publishes_no_evidence_and_closes(self):
        valid = self.wire.replies[b'STATUSLED?\n']
        for reply in (valid.rstrip(), valid.replace(b'TX=OK', b'TX=UNKNOWN'),
                      valid.replace(b'GPIO=8', b'GPIO=12'), valid.replace(b'GPIO=8', b'GPIO=-1'),
                      valid.replace(b'TX=OK', b'TX=DISABLED'),
                      valid.replace(b'FAIL=1', b'FAIL=4294967296')):
            with self.subTest(reply=reply):
                self.wire.replies[b'STATUSLED?\n'] = reply
                status, data = self.request()
                self.assertEqual(status, 503, data)
                self.assertEqual(set(data), {'error'})
                self.assertTrue(self.wire.closed)
                self.assertEqual(self.wire.commands, ['VERSION?', 'STATUSLED?'])
                self.device.connect('COM40')
                self.session = self.device.state()['session']
                self.wire.commands.clear()
                self.wire.closed = False

    def test_no_wire_activity_for_stale_session_invalid_origin_or_command_input(self):
        expected_origin = f'http://127.0.0.1:{self.server.server_port}'
        self.device.disconnect()
        self.assertEqual(self.request()[0], 409)
        self.device.connect('COM40')
        current = self.device.state()['session']
        self.wire.commands.clear()
        self.assertNotEqual(current, self.session)
        self.assertEqual(self.request()[0], 409)
        self.session = current
        self.assertEqual(self.request(headers={SESSION_HEADER: ''})[0], 400)
        self.assertEqual(self.request(headers={'Host': 'example.test'})[0], 403)
        self.assertEqual(self.request(headers={'Origin': 'https://example.test'})[0], 403)
        self.assertEqual(self.request(path=PATH + '?cmd=OFF')[0], 404)
        self.assertEqual(self.request(body=b'OFF')[0], 400)
        self.assertEqual(self.request('POST', headers={'Origin': expected_origin}, body=b'{"line":"OFF"}')[0], 404)
        self.assertEqual(self.wire.commands, [])

    def test_export_and_zip_use_only_latest_validated_evidence_and_bounded_journal(self):
        self.wire.replies[b'VERSION?\n'] = self.wire.replies[b'VERSION?\n'].rstrip() + b' SECRET=sentinel-secret\n'
        for _ in range(70):
            self.assertEqual(self.request()[0], 200)
        self.device.disconnect()
        self.wire.commands.clear()
        status, report = self.request(path='/api/diagnostics/export')
        self.assertEqual(status, 200)
        self.assertFalse(report['usb_connected'])
        self.assertEqual(report['lighting']['readback']['version'], '13')
        self.assertEqual(len(report['journal']), 64)
        sequence = [event['sequence'] for event in report['journal']]
        self.assertEqual(sequence, sorted(set(sequence)))
        self.assertEqual(report['journal'][-1]['event'], 'usb_disconnected')
        client = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        self.addCleanup(client.close)
        client.request('GET', '/api/diagnostics/support.zip')
        response = client.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader('Content-Disposition'), 'attachment; filename="fanargb-light-support.zip"')
        with ZipFile(BytesIO(response.read())) as bundle:
            self.assertEqual(set(bundle.namelist()), {'diagnostics.json', 'README.txt'})
            zipped = json.loads(bundle.read('diagnostics.json'))
            all_text = b'\n'.join(bundle.read(name) for name in bundle.namelist()).decode()
        self.assertEqual(zipped['journal'], report['journal'])
        self.assertEqual(zipped['lighting'], report['lighting'])
        for secret in (self.session, 'sentinel-secret', 'COM40', 'RPM', 'pwm'):
            self.assertNotIn(secret, all_text)
        self.assertEqual(self.wire.commands, [])

    def test_console_admits_only_typed_readbacks_on_the_current_usb_session(self):
        path = '/api/diagnostics/console'
        origin = {'Origin': self.server.origin, 'Content-Type': 'application/json'}
        for body in ({'line': 'OFF 1'}, {'operation': 'LEDS\nOFF 1'},
                     {'operation': 'led_counts', 'password': 'test'}, {'operation': 'wifi'}):
            self.assertEqual(self.request('POST', path, headers=origin, body=json.dumps(body))[0], 400)
        self.assertEqual(self.request('POST', path, headers={**origin, SESSION_HEADER: 'a' * 32},
                                      body='{"operation":"version"}')[0], 409)
        self.assertEqual(self.request('POST', path, headers={**origin, 'Origin': 'https://example.test'},
                                      body='{"operation":"version"}')[0], 403)
        self.assertEqual(self.wire.commands, [])
        self.assertEqual(self.request('POST', path, headers=origin, body='{"operation":"version"}'),
                         (200, {'version': '13'}))
        self.assertEqual(self.request('POST', path, headers=origin, body='{"operation":"led_counts"}'),
                         (200, {'counts': [30] + [0] * 7}))
        self.assertEqual(self.wire.commands, ['VERSION?', 'LEDS'])

    def test_chromium_terminal_history_download_and_disconnect_at_narrow_width(self):
        try:
            from playwright.sync_api import expect, sync_playwright  # pyright: ignore[reportMissingImports]
        except ImportError:
            self.skipTest('Playwright is required for browser coverage')
        with sync_playwright() as playwright, playwright.chromium.launch() as browser:
            page = browser.new_page(viewport={'width': 360, 'height': 780})
            errors = []
            page.on('pageerror', lambda exc: errors.append(str(exc)))
            page.goto(self.server.origin)
            page.locator('[data-workspace="controller-workspace"]').click()
            page.locator('[data-controller="settings-console"]').click()
            expect(page.locator('#lighting-diagnostics-results')).to_have_count(0)
            expect(page.locator('#diagnostics-export, #diagnostics-zip, #diagnostic-journal')).to_have_count(0)
            expect(page.locator('#console-output')).to_contain_text('USB підключено')
            with page.expect_request('**/api/diagnostics/command') as request:
                page.locator('#diagnostic-led_counts').click()
            self.assertEqual(request.value.post_data_json, {'command': 'LEDS', 'confirm': True})
            self.assertEqual(request.value.headers['x-light-usb-session'], self.session)
            expect(page.locator('#console-output')).to_contain_text('LEDCOUNTS 30 0 0 0 0 0 0 0')
            command = page.locator('#console-command')
            expect(command).to_be_enabled()
            command.press('ArrowUp')
            expect(command).to_have_value('LEDS')
            command.press('ArrowDown')
            expect(command).to_have_value('')
            with page.expect_download() as download:
                page.locator('#console-download').click()
            self.assertRegex(download.value.suggested_filename, r'^light-console-.*\.txt$')
            saved = Path(download.value.path()).read_text(encoding='utf-8')
            self.assertIn('> LEDS', saved)
            self.assertIn('< LEDCOUNTS 30 0 0 0 0 0 0 0', saved)
            page.locator('#disconnect').click()
            expect(page.locator('#diagnostic-led_counts')).to_be_disabled()
            expect(page.locator('#diagnostic-version')).to_be_disabled()
            expect(command).to_be_disabled()
            expect(page.locator('#diagnostic-result')).to_be_empty()
            expect(page.locator('#console-output')).to_contain_text('LEDCOUNTS 30 0 0 0 0 0 0 0')
            expect(page.locator('#console-download')).to_be_enabled()
            self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
            self.assertEqual(errors, [])
