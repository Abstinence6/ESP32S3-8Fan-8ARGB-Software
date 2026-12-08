"""Local HTTP and wire tests; no hardware, broker, or real credentials."""
import http.client
import json
from contextlib import closing
from threading import Thread
import unittest
from unittest.mock import patch

from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial
from pc_app.tests.test_light_transport import ControllerWire


class NetworkWire(ControllerWire):
    version = 'FW VERSION=13 SERIAL=8 TARGET=ESP32C6_LIGHT USB=CDC NETCFG=1 OTA=1'
    ota = 'OTA READY=0 TARGET=FANARGB-OTA-V1:ESP32C6-LIGHT-CDC VERSION=27'
    ssid_hex = '-'
    password_set = False
    ignore_wifi_write = False
    broker = b''
    mqtt_port = 1883
    user_hex = '-'
    discovery = False
    mqtt_enabled = False
    mqtt_connected = False
    ignore_mqtt_auth = False
    lan_enabled = rgb_enabled = ignore_receiver_write = False
    lan_stored = rgb_stored = ignore_receiver_persist = False

    def write(self, payload):
        command = payload.decode('ascii').rstrip('\n')
        if command == 'VERSION?':
            reply = self.version
        elif command == 'OTA?':
            reply = self.ota
        elif command == 'TESTCONSOLE':
            reply = 'CONSOLE_RESULT <safe text>'
        elif command.startswith('CONSOLE_SYNC '):
            reply = command
        elif command == 'RXSTORE?':
            reply = f'RXSTORE LAN={int(self.lan_stored)} RGB={int(self.rgb_stored)}'
        elif command == 'LAN?' or command in ('LAN ON', 'LAN OFF', 'LAN PERSIST ON', 'LAN PERSIST OFF'):
            if command != 'LAN?' and not self.ignore_receiver_write:
                self.lan_enabled = command.endswith('ON')
                if ' PERSIST ' in command and not self.ignore_receiver_persist:
                    self.lan_stored = self.lan_enabled
            reply = (f'LAN READY=1 ENABLED={int(self.lan_enabled)} AUTH=0 API=2 ACTIVE=0 '
                     'IP=192.168.1.42 PORT=8766 INTERNAL=not-for-readback')
        elif command == 'RGBNET?':
            reply = f'RGBNET ENABLED={int(self.rgb_enabled)} LISTENING=0 SACN=5568 DDP=4048'
        elif command in ('RGBNET ON', 'RGBNET OFF', 'RGBNET PERSIST ON', 'RGBNET PERSIST OFF'):
            if not self.ignore_receiver_write:
                self.rgb_enabled = command.endswith('ON')
                if ' PERSIST ' in command and not self.ignore_receiver_persist:
                    self.rgb_stored = self.rgb_enabled
            reply = 'OK RGBNET'
        elif command == 'WIFI CONFIG?':
            reply = (f'WIFI_CONFIG ENABLED={int(self.ssid_hex != "-")} CONNECTED=0 SSID_HEX={self.ssid_hex} '
                     f'PASSWORD_SET={int(self.password_set)} IP=- VENDOR_PRIVATE=not-for-readback')
        elif command.startswith('WIFI SETHEX '):
            _, _, ssid_hex, password = command.split()
            if not self.ignore_wifi_write:
                self.ssid_hex = ssid_hex
                if password != 'KEEP':
                    self.password_set = password != '-'
            reply = 'OK WIFI_SET'
        elif command == 'WIFI OFF':
            self.ssid_hex, self.password_set = '-', False
            reply = 'OK WIFI_OFF'
        elif command == 'MQTT CONFIG?':
            reply = (f'MQTT_CONFIG ENABLED={int(self.mqtt_enabled)} CONNECTED={int(self.mqtt_connected)} '
                     f'HOST_HEX={self.broker.hex() or "-"} PORT={self.mqtt_port} USER_HEX={self.user_hex} '
                     f'AUTH={int(self.user_hex != "-")} DISCOVERY={int(self.discovery)} TOPIC=fanargb-c6-000000000000 '
                     'VENDOR_PRIVATE=not-for-readback')
        elif command.startswith('MQTT '):
            _, action, *args = command.split()
            if action == 'BROKER':
                self.broker, self.mqtt_port = args[0].encode(), int(args[1])
            elif action == 'AUTHHEX':
                if not self.ignore_mqtt_auth:
                    self.user_hex = args[0]
            elif action == 'HA':
                self.discovery = args[0] == 'ON'
            elif action in ('ON', 'OFF'):
                self.mqtt_enabled = action == 'ON'
            else:
                raise AssertionError('Unexpected fixture command')
            reply = 'OK MQTT_SAVED'
        else:
            return super().write(payload)
        self.commands.append(command)
        self.out.append((reply + '\r\n').encode('ascii'))
        return len(payload)


class NetworkTest(unittest.TestCase):
    def setUp(self):
        self.wire = NetworkWire()
        self.controller = LightSerial(lambda: [{'device': 'COM7', 'label': 'fixture'}], lambda _: self.wire, timeout=0.02)
        self.controller.connect('COM7')
        self.addCleanup(self.controller.disconnect)
        self.server = create_server(self.controller, port=0)
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.wire.commands.clear()

    def post(self, path, body=None, *, origin=None, session=None):
        with closing(http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=2)) as client:
            # Send this small fixture request as one frame: a stale-session header
            # is rejected before reading JSON, and a later body send can otherwise
            # race the Windows socket close instead of exposing the HTTP response.
            chunks = []
            with patch.object(client, 'send', side_effect=chunks.append):
                client.request('POST', '/api/' + path, json.dumps({} if body is None else body), headers={
                    'Content-Type': 'application/json', 'Origin': self.server.origin if origin is None else origin,
                    **({'X-Light-USB-Session': session} if session else {}),
                })
            client.send(b''.join(chunks))
            response = client.getresponse()
            self.assertEqual(response.getheader('Cache-Control'), 'no-store')
            return response.status, json.loads(response.read())

    def test_per_boot_lan_receivers_require_fresh_usb_session_and_matching_readback(self):
        self.wire.version += ' NET_RX=1'
        session = self.controller.state()['session']
        self.wire.commands.clear()
        payload = {'receiver': 'lan', 'enabled': True, 'confirm': True}
        self.assertEqual(self.post('receivers/set', payload)[0], 400)
        self.assertEqual(self.post('receivers/set', payload, session='a' * 32)[0], 409)
        self.assertEqual(self.post('receivers/set', {**payload, 'confirm': False}, session=session)[0], 400)
        self.assertEqual(self.wire.commands, [])
        status, actual = self.post('receivers/read', session=session)
        self.assertEqual(status, 200)
        self.assertEqual(actual, dict(supported=True, persistent=False, lan=dict(enabled=False, active=False, ip='192.168.1.42'),
                                      rgb=dict(enabled=False, listening=False)))
        self.assertEqual(self.wire.commands, ['VERSION?', 'LAN?', 'RGBNET?'])
        status, actual = self.post('receivers/set', payload, session=session)
        self.assertEqual(status, 200)
        self.assertTrue(actual['lan']['enabled'])
        self.assertFalse(actual['rgb']['enabled'])
        self.assertEqual(self.wire.commands[-4:], ['VERSION?', 'LAN ON', 'LAN?', 'RGBNET?'])
        self.wire.ignore_receiver_write = True
        self.assertEqual(self.post('receivers/set', {**payload, 'receiver': 'rgb'}, session=session)[0], 409)
        self.assertEqual(self.wire.commands[-4:], ['VERSION?', 'RGBNET ON', 'LAN?', 'RGBNET?'])
        self.assertFalse(self.wire.rgb_enabled)

    def test_persistent_receiver_capability_is_reported(self):
        self.wire.version += ' NET_RX=1 NET_RX_PERSIST=1'
        session = self.controller.state()['session']
        status, result = self.post('receivers/read', session=session)
        self.assertEqual(status, 200)
        self.assertIs(result['persistent'], True)
        self.assertIs(result['lan']['stored'], False)
        status, result = self.post('receivers/set', {'receiver':'lan', 'enabled':True, 'confirm':True}, session=session)
        self.assertEqual(status, 200)
        self.assertTrue(result['lan']['enabled'])
        self.assertTrue(result['lan']['stored'])
        self.assertEqual(self.wire.commands[-5:], ['VERSION?', 'LAN PERSIST ON', 'LAN?', 'RGBNET?', 'RXSTORE?'])

    def test_saved_receiver_can_be_disabled_even_when_not_currently_enabled(self):
        try:
            from playwright.sync_api import expect, sync_playwright  # pyright: ignore[reportMissingImports]
        except ImportError:
            self.skipTest('Playwright is required')
        self.wire.version += ' NET_RX=1 NET_RX_PERSIST=1'
        self.wire.lan_enabled, self.wire.lan_stored = False, True
        with sync_playwright() as playwright:
            with closing(playwright.chromium.launch()) as browser:
                page = browser.new_page(viewport={'width': 1000, 'height': 800})
                page.on('dialog', lambda dialog: dialog.accept())
                page.goto(self.server.origin)
                page.get_by_role('button', name='Налаштування', exact=True).click()
                page.get_by_role('button', name='Wi-Fi / LAN', exact=True).click()
                expect(page.locator('#lan-receiver-readback')).to_have_text('Вимкнено')
                expect(page.locator('#receiver-lan')).to_have_text('Вимкнути LAN')
                page.locator('#receiver-lan').click()
                expect(page.locator('#receiver-lan')).to_have_text('Увімкнути LAN')
                self.assertEqual(self.wire.commands.count('LAN PERSIST OFF'), 1)
                self.assertFalse(self.wire.lan_stored)

    def test_receiver_persistent_readback_mismatch_is_not_success(self):
        self.wire.version += ' NET_RX=1 NET_RX_PERSIST=1'
        self.wire.ignore_receiver_persist = True
        session = self.controller.state()['session']
        status, result = self.post('receivers/set', {'receiver':'lan', 'enabled':True, 'confirm':True}, session=session)
        self.assertEqual(status, 409)
        self.assertIn('stored', result['error'])
        self.assertTrue(self.wire.lan_enabled)
        self.assertFalse(self.wire.lan_stored)

    def test_update_check_buttons_trigger_independent_rechecks(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from pc_app.light.update_flow import Updates
        try:
            from playwright.sync_api import expect, sync_playwright  # pyright: ignore[reportMissingImports]
        except ImportError:
            self.skipTest('Playwright is required')
        calls = []
        def fetch(url, limit, deadline):
            calls.append(url)
            return b'[]'
        with TemporaryDirectory() as tmp:
            updates = Updates(cache=Path(tmp), current=lambda: '1.0.1', fetch=fetch)
            updates.observe = lambda controller: None
            updates.windows.poll(('1.0.1',))
            poll = updates.channels['native_usb']
            poll.poll(('1', 'ff' * 8, 'aa' * 32, ''))
            updates.firmware = poll
            for item in (updates.windows, poll):
                worker = item.worker
                if worker is not None: worker.join(timeout=5)
            self.server.updates = updates
            with sync_playwright() as playwright:
                with closing(playwright.chromium.launch()) as browser:
                    page = browser.new_page()
                    page.goto(self.server.origin)
                    page.get_by_role('button', name='Налаштування', exact=True).click()
                    for section, component in [('Windows', 'windows'), ('Прошивка', 'firmware')]:
                        page.get_by_role('button', name=section, exact=True).click()
                        button = page.locator(f'#{component}-release-check')
                        expect(button).to_be_enabled()
                        before = len(calls)
                        with page.expect_response(lambda response: '/api/releases/check' in response.url and response.status == 202):
                            button.click()
                        expect(page.locator(f'#{component}-check-feedback')).to_be_hidden()
                        item = updates.windows if component == 'windows' else poll
                        worker = item.worker
                        if worker is not None: worker.join(timeout=5)
                        self.assertGreater(len(calls), before)
                    self.assertEqual(updates.restart, 'idle')

    def test_console_browser_submits_one_command_after_confirmation(self):
        try:
            from playwright.sync_api import expect, sync_playwright  # pyright: ignore[reportMissingImports]
        except ImportError:
            self.skipTest('Playwright is required')
        self.wire.version += ' CONSOLE_SYNC=1'
        with sync_playwright() as playwright:
            with closing(playwright.chromium.launch()) as browser:
                page = browser.new_page(viewport={'width': 1200, 'height': 800})
                page.set_default_timeout(5000)
                page.on('dialog', lambda dialog: dialog.accept())
                page.goto(self.server.origin)
                page.get_by_role('button', name='Налаштування', exact=True).click()
                page.get_by_role('button', name='Консоль', exact=True).click()
                box = page.locator('#console-command')
                expect(box).to_be_enabled()
                box.fill('TESTCONSOLE')
                page.locator('#console-send').click()
                expect(page.locator('#console-output')).to_contain_text('CONSOLE_RESULT <safe text>')
                expect(page.locator('#console-output')).to_contain_text('TESTCONSOLE')
                expect(box).to_have_value('')
                self.assertEqual(self.wire.commands.count('TESTCONSOLE'), 1)
                self.assertEqual(page.locator('#console-output').locator('safe').count(), 0)

    def test_firmware_version_distinguishes_console_version_and_release_even_without_update_identity(self):
        status, result = self.post('firmware/version')
        self.assertEqual(status, 200)
        self.assertEqual(result, {'version': '13', 'serial': '8', 'target': 'ESP32C6_LIGHT', 'usb': 'CDC', 'release': 27})
        self.assertEqual(self.wire.commands, ['VERSION?', 'OTA?'])

    def test_old_firmware_has_no_guessed_target_or_release(self):
        self.wire.version = 'FW VERSION=7 SERIAL=5'
        status, result = self.post('firmware/version')
        self.assertEqual(status, 200)
        self.assertEqual(result, {'version': '7', 'serial': '5', 'target': None, 'usb': None, 'release': None})
        self.assertEqual(self.wire.commands, ['VERSION?'])

    def test_release_from_unrelated_target_is_not_displayed(self):
        self.wire.ota = self.wire.ota.replace('CDC', 'UART')
        status, result = self.post('firmware/version')
        self.assertEqual(status, 200)
        self.assertIsNone(result['release'])

    def test_wifi_save_keep_and_clear_use_exact_wire_and_only_return_sanitized_readback(self):
        ssid, secret = 'Office café', 'fixture password'
        command = f'WIFI SETHEX {ssid.encode().hex()} {secret.encode().hex()}'
        status, result = self.post('wifi/save', {'ssid': ssid, 'password_mode': 'set', 'password': secret})
        self.assertEqual(status, 200)
        self.assertEqual(result, dict(ssid=ssid, password_set=True, enabled=True, connected=False, ip=None))
        self.assertEqual(self.wire.commands, ['VERSION?', command, 'WIFI CONFIG?'])
        status, result = self.post('wifi/save', {'ssid': ssid, 'password_mode': 'keep', 'password': ''})
        self.assertEqual(status, 200)
        self.assertTrue(result['password_set'])
        self.assertEqual(self.wire.commands[-4:], ['VERSION?', 'WIFI CONFIG?',
                                                 f'WIFI SETHEX {ssid.encode().hex()} KEEP', 'WIFI CONFIG?'])
        self.assertEqual(self.post('wifi/off'), (200, dict(ssid=None, password_set=False, enabled=False, connected=False, ip=None)))
        self.assertEqual(self.wire.commands[-3:], ['VERSION?', 'WIFI OFF', 'WIFI CONFIG?'])

    def test_wifi_ack_without_matching_configuration_is_not_success(self):
        self.wire.ignore_wifi_write = True
        status, result = self.post('wifi/save', {'ssid': 'Open lab', 'password_mode': 'open', 'password': ''})
        self.assertEqual(status, 409)
        self.assertIn('did not confirm', result['error'])
        self.assertEqual(self.wire.commands, ['VERSION?', 'WIFI SETHEX 4f70656e206c6162 -', 'WIFI CONFIG?'])

    def test_wifi_requires_local_origin_valid_fields_and_capable_firmware(self):
        command = {'ssid': 'New', 'password_mode': 'set', 'password': 'not-a-real-secret'}
        self.assertEqual(self.post('wifi/save', command, origin='http://elsewhere.invalid')[0], 403)
        self.assertEqual(self.post('wifi/save', {**command, 'ssid': '€' * 11})[0], 400)
        self.assertEqual(self.post('wifi/save', {**command, 'command': 'WIFI OFF'})[0], 400)
        self.assertEqual(self.wire.commands, [])
        for version in ('FW VERSION=13 TARGET=ESP32C6_LIGHT USB=CDC', 'FW VERSION=13 TARGET=OTHER USB=CDC NETCFG=1'):
            self.wire.version = version
            self.assertEqual(self.post('wifi/read')[0], 409)
            self.assertEqual(self.post('wifi/save', command)[0], 409)
        self.assertEqual(self.wire.commands, ['VERSION?'] * 4)

    def test_wifi_read_with_stale_session_does_not_touch_reconnected_usb(self):
        first = self.controller.state().get('session')
        self.assertEqual(self.post('disconnect')[0], 200)
        self.assertIsNone(self.controller.state().get('session'))
        self.assertEqual(self.post('connect', {'port': 'COM7'})[0], 200)
        second = self.controller.state().get('session')
        self.assertNotEqual(first, second)
        self.wire.commands.clear()
        self.assertEqual(self.post('wifi/read', {'session': None})[0], 400)
        self.assertEqual(self.post('wifi/read', {'session': first})[0], 409)
        self.assertEqual(self.wire.commands, [])
        self.assertEqual(self.post('wifi/read', {'session': second}), (200, dict(
            ssid=None, password_set=False, enabled=False, connected=False, ip=None)))
        self.assertEqual(self.wire.commands, ['VERSION?', 'WIFI CONFIG?'])

    def test_mqtt_settings_verify_each_operation_without_returning_credentials(self):
        self.assertEqual(self.post('mqtt/read'), (200, dict(broker=None, port=1883, auth=False,
                         discovery=False, enabled=False, connected=False, topic='fanargb-c6-000000000000')))
        username, password = 'ha user', 'fixture mqtt secret'
        steps = [
            ('broker', {'broker': 'broker.local', 'port': 1884}, 'MQTT BROKER broker.local 1884', 'broker', 'broker.local'),
            ('auth', {'username': username, 'password': password},
             f'MQTT AUTHHEX {username.encode().hex()} {password.encode().hex()}', 'auth', True),
            ('discovery', {'enabled': True}, 'MQTT HA ON', 'discovery', True),
            ('enabled', {'enabled': True}, 'MQTT ON', 'enabled', True),
            ('auth', {'username': '', 'password': ''}, 'MQTT AUTHHEX - -', 'auth', False),
            ('enabled', {'enabled': False}, 'MQTT OFF', 'enabled', False),
        ]
        for action, data, command, key, expected in steps:
            with self.subTest(action=action):
                self.wire.commands.clear()
                status, result = self.post('mqtt/' + action, data)
                self.assertEqual(status, 200)
                self.assertEqual(result[key], expected)
                self.assertFalse(result['connected'])
                for private in (username, password, username.encode().hex(), password.encode().hex(), 'VENDOR_PRIVATE'):
                    self.assertNotIn(private, json.dumps(result))
                self.assertEqual(self.wire.commands, ['VERSION?', command, 'MQTT CONFIG?'])

    def test_mqtt_auth_does_not_accept_old_username_or_expose_serial_errors(self):
        self.wire.user_hex = b'old'.hex()
        self.wire.ignore_mqtt_auth = True
        password = 'fixture private credential'
        status, result = self.post('mqtt/auth', {'username': 'new', 'password': password})
        self.assertEqual(status, 409)
        self.assertIn('did not confirm', result['error'])
        self.assertNotIn(password, str(result))
        self.assertEqual(self.wire.commands, ['VERSION?', f'MQTT AUTHHEX 6e6577 {password.encode().hex()}', 'MQTT CONFIG?'])

    def test_mqtt_rejects_invalid_values_before_any_usb_activity(self):
        for route, data in [('broker', {'broker': 'broker.local\nMQTT OFF', 'port': 1883}),
                            ('broker', {'broker': 'broker.local', 'port': True}),
                            ('auth', {'username': '', 'password': 'only a password'}),
                            ('auth', {'username': 'x', 'password': 'a' * 64}),
                            ('enabled', {'enabled': 1})]:
            self.assertEqual(self.post('mqtt/' + route, data)[0], 400)
        self.assertEqual(self.wire.commands, [])

    def test_bad_network_frame_disconnects_with_only_static_error_text(self):
        self.wire.ssid_hex = 'not-a-valid-hex-record'
        status, result = self.post('wifi/read')
        self.assertEqual(status, 503)
        self.assertNotIn(self.wire.ssid_hex, result['error'])
        self.assertTrue(self.wire.closed)
        self.assertFalse(self.controller.state()['connected'])

    def test_serial_driver_error_does_not_echo_plain_or_hex_credentials(self):
        normal_write = self.wire.write

        def fail_write(payload):
            if payload.startswith(b'MQTT AUTHHEX'):
                raise OSError(f'Driver printed outgoing bytes: {payload!r}')
            return normal_write(payload)

        with patch.object(self.wire, 'write', fail_write):
            status, result = self.post('mqtt/auth', {'username': 'demo', 'password': 'example secret'})
        self.assertEqual(status, 503)
        self.assertEqual(result, {'error': 'USB network readback is unavailable; reconnect and check the settings.'})
        self.assertTrue(self.wire.closed)

    def test_real_browser_network_settings_and_firmware_readback(self):
        try:
            from playwright.sync_api import expect, sync_playwright  # pyright: ignore[reportMissingImports]
        except ImportError:
            self.skipTest('Playwright is required for the browser smoke test')
        with sync_playwright() as playwright:
            with closing(playwright.chromium.launch()) as browser:
                self.exercise_browser(browser.new_page(viewport={'width': 360, 'height': 780}), expect)

    def exercise_browser(self, page, expect):
        errors, requests = [], []
        page.set_default_timeout(3500)
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('console', lambda message: errors.append(message.text) if 'Content Security Policy' in message.text else None)
        page.on('request', lambda request: requests.append((request.method, request.url)))
        page.on('dialog', lambda dialog: dialog.accept())
        response = page.goto(self.server.origin)
        self.assertIsNotNone(response)
        self.assertIn("default-src 'self'", response.headers['content-security-policy'])
        page.get_by_role('button', name='Налаштування', exact=True).click()
        page.get_by_role('button', name='Прошивка', exact=True).click()
        expect(page.locator('#firmware-version')).to_contain_text('Версія 13')
        expect(page.locator('#firmware-version')).to_contain_text('Випуск 27')

        page.get_by_role('button', name='Wi-Fi / LAN', exact=True).click()
        expect(page.locator('#settings-wifi-read')).to_have_count(0)
        expect(page.locator('#settings-wifi-state')).to_have_text('Вимкнено')
        expect(page.locator('#wifi-form')).to_be_visible()
        self.wire.ignore_wifi_write = True
        page.get_by_label('Назва мережі (SSID)', exact=True).fill('False acknowledgment')
        page.locator('#wifi-password-mode').select_option('open')
        page.get_by_role('button', name='Зберегти Wi-Fi', exact=True).click()
        expect(page.locator('#wifi-feedback')).to_contain_text('did not confirm')
        expect(page.locator('#settings-wifi-state')).to_have_text('Вимкнено')
        expect(page.get_by_label('Назва мережі (SSID)', exact=True)).to_have_value('False acknowledgment')
        self.wire.ignore_wifi_write = False
        page.get_by_label('Назва мережі (SSID)', exact=True).fill('Lab SSID')
        page.locator('#wifi-password-mode').select_option('set')
        page.locator('#wifi-password').fill('example wifi secret')
        page.get_by_role('button', name='Зберегти Wi-Fi', exact=True).click()
        expect(page.locator('#settings-wifi-state')).to_have_text('Без з’єднання')
        expect(page.locator('#settings-wifi-state')).to_have_attribute('title', 'Lab SSID')
        expect(page.locator('#wifi-feedback')).to_have_text('Збережено')
        expect(page.locator('#wifi-password')).to_have_value('')
        page.locator('#wifi-off').click()
        expect(page.locator('#settings-wifi-state')).to_have_text('Вимкнено')

        page.get_by_role('button', name='MQTT / HA', exact=True).click()
        expect(page.locator('#mqtt-controls')).to_be_visible()
        page.get_by_label('Брокер MQTT').fill('broker.local')
        page.get_by_label('Порт MQTT').fill('1884')
        page.get_by_role('button', name='Зберегти брокер', exact=True).click()
        expect(page.get_by_label('Брокер MQTT')).to_have_value('broker.local')
        expect(page.get_by_label('Порт MQTT')).to_have_value('1884')
        page.get_by_label('Користувач MQTT').fill('example user')
        page.get_by_label('Пароль MQTT').fill('example mqtt secret')
        page.get_by_role('button', name='Зберегти облікові дані MQTT', exact=True).click()
        expect(page.locator('#mqtt-auth-state')).to_have_text('Задано')
        expect(page.get_by_label('Користувач MQTT')).to_have_value('')
        expect(page.get_by_label('Пароль MQTT')).to_have_value('')
        page.locator('#mqtt-discovery').click()
        expect(page.locator('#mqtt-discovery-state')).to_have_text('Увімкнено')
        page.locator('#mqtt-enabled').click()
        expect(page.locator('#mqtt-enabled')).to_have_text('Вимкнути MQTT')
        expect(page.locator('#settings-mqtt-state')).to_have_text('Без з’єднання')
        self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
        self.assertNotIn('example', page.evaluate('JSON.stringify(localStorage) + JSON.stringify(sessionStorage)'))
        self.assertEqual(errors, [])
        self.assertTrue(all(url.startswith(self.server.origin + '/') for _, url in requests))
        self.assertNotIn('example', str(requests))
