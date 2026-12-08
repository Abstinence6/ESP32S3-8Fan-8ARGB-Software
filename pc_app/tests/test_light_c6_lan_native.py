"""Production Light browser against the exact C6 native TCP service, not a Python console mock.

Set LIGHT_C6_LAN_FIRMWARE to the firmware checkout and install Chromium via Playwright.
"""
from contextlib import ExitStack
import os
from pathlib import Path
import select
import socket
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock, patch

from pc_app import lan_control
from pc_app.lan_discovery import SERVICE_TYPE, candidate_from_service
from pc_app.light.lan import LightLan
from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial


@unittest.skipUnless(os.name == 'posix' and os.getenv('LIGHT_C6_LAN_FIRMWARE'),
                     'set LIGHT_C6_LAN_FIRMWARE on a POSIX host with g++ and Chromium')
class NativeC6LanBrowser(unittest.TestCase):
    def test_browser_enables_receivers_only_after_explicit_usb_confirmation(self):
        from playwright.sync_api import expect, sync_playwright
        from pc_app.tests.test_light_network_settings import NetworkWire

        serial = NetworkWire()
        serial.version += ' NET_RX=1'
        with sync_playwright() as playwright, ExitStack() as stack:
            browser = playwright.chromium.launch()
            stack.callback(browser.close)
            usb = LightSerial(lambda: [{'device': 'fixture', 'label': 'Fixture'}], Mock(return_value=serial))
            usb.connect('fixture')
            server = stack.enter_context(create_server(usb, port=0, lan=LightLan()))
            worker = Thread(target=server.serve_forever, kwargs={'poll_interval': .02})
            worker.start()
            stack.callback(worker.join, 3)
            stack.callback(server.shutdown)
            page = browser.new_page(viewport={'width': 360, 'height': 820})
            page.goto(server.origin)
            page.locator('[data-workspace="controller-workspace"]').click()
            page.locator('[data-controller="settings-network"]').click()
            expect(page.locator('#lan-receiver-readback')).to_have_text('Вимкнено')
            self.assertNotIn('LAN ON', serial.commands)
            self.assertNotIn('RGBNET ON', serial.commands)
            page.once('dialog', lambda dialog: dialog.dismiss())
            page.locator('#receiver-lan').click()
            self.assertNotIn('LAN ON', serial.commands)
            page.once('dialog', lambda dialog: dialog.accept())
            page.locator('#receiver-lan').click()
            expect(page.locator('#lan-receiver-readback')).to_have_text('Увімкнено')
            expect(page.locator('#rgb-receiver-readback')).to_have_text('Вимкнено')
            self.assertEqual(serial.commands.count('LAN ON'), 1)
            self.assertNotIn('RGBNET ON', serial.commands)
            self.assertFalse(any(cmd.startswith('OTA ARM') for cmd in serial.commands))

    def test_both_connectors_with_real_browser_and_firmware(self):
        from playwright.sync_api import expect, sync_playwright
        from zeroconf import ServiceInfo

        root = Path(os.environ['LIGHT_C6_LAN_FIRMWARE']).resolve()
        with TemporaryDirectory(prefix='light-c6-lan-') as folder, sync_playwright() as playwright, ExitStack() as resources:
            browser = playwright.chromium.launch()
            resources.callback(browser.close)
            for cdc, connector, width in ((1, 'CDC', 1280), (0, 'UART', 360)):
                with self.subTest(connector=connector), ExitStack() as stack:
                    with socket.socket() as probe:
                        probe.bind(('127.0.0.1', 0))
                        port = probe.getsockname()[1]
                    with socket.socket(type=socket.SOCK_DGRAM) as ddp_probe, socket.socket(type=socket.SOCK_DGRAM) as sacn_probe:
                        ddp_probe.bind(('127.0.0.1', 0))
                        sacn_probe.bind(('127.0.0.1', 0))
                        ddp, sacn = [s.getsockname()[1] for s in (ddp_probe, sacn_probe)]
                    driver = Path(folder) / connector
                    auth = 'src/Light/C6LanAuth.cpp'
                    auth_sources = [auth] if (root / auth).is_file() else []
                    subprocess.run([
                        os.environ.get('CXX', 'g++'), '-std=c++17', '-Wall', '-Wextra', '-Werror',
                        '-DFANARGB_LIGHT_C6=1', f'-DARDUINO_USB_CDC_ON_BOOT={cdc}', '-DFANARGB_TEST_C6_LOOPBACK=1',
                        f'-DFANARGB_LIGHT_OTA_VERSION={11 if cdc else 7}',
                        f'-DFANARGB_TEST_C6_LAN_PORT={port}', '-DFANARGB_TEST_C6_RGB_SOCKET=1',
                        f'-DFANARGB_TEST_C6_DDP_PORT={ddp}', f'-DFANARGB_TEST_C6_SACN_PORT={sacn}',
                        '-Iinclude', '-Isrc/Light', '-Itest/native/mock',
                        'test/native/light_c6_lan_driver.cpp', 'test/native/mock/Arduino.cpp', 'src/ArgbController.cpp',
                        'src/Light/C6Lan.cpp', 'src/Light/C6LanService.cpp', 'src/Light/C6Network.cpp', 'src/Light/C6PinConfig.cpp',
                        'src/Light/C6Ota.cpp', 'src/Light/C6DirectRgb.cpp', *auth_sources, '-o', driver,
                    ], cwd=root, check=True, timeout=45)
                    process = stack.enter_context(subprocess.Popen([driver], cwd=folder, stdout=subprocess.PIPE))
                    def stop():
                        if process.poll() is None:
                            process.terminate()
                        process.wait(timeout=3)
                    stack.callback(stop)
                    assert process.stdout is not None
                    self.assertTrue(select.select([process.stdout], [], [], 3)[0])
                    self.assertEqual(process.stdout.readline(), b'ready\n')
                    self.assertEqual(process.poll(), None)
                    target = f'FANARGB-OTA-V1:ESP32C6-LIGHT-{connector}'
                    info = ServiceInfo(SERVICE_TYPE, 'fanargb-fixture.' + SERVICE_TYPE,
                                       addresses=[socket.inet_aton('127.0.0.1')], port=8766,
                                       properties={'id': 'aabbccddeeff', 'api': '2', 'target': target,
                                                   'version': '1', 'web_port': '0', 'ota_port': '0'})
                    original_connect = socket.create_connection
                    connections, wire = [], []
                    write_record = lan_control.LanPort.write
                    def observed_write(port, command):
                        wire.append(command.decode('ascii').strip())
                        return write_record(port, command)
                    stack.enter_context(patch.object(lan_control.LanPort, 'write', observed_write))
                    def connect_loopback(endpoint, timeout):
                        self.assertEqual(endpoint, ('127.0.0.1', 8766))
                        sock = original_connect(('127.0.0.1', port), timeout, source_address=('127.0.0.2', 0))
                        connections.append(sock)
                        return sock
                    # Host mock deliberately binds on isolated loopback and requires a different source IP.
                    stack.enter_context(patch('pc_app.light.lan.address', side_effect=lambda ip: ip))
                    stack.enter_context(patch('pc_app.lan_discovery.address', side_effect=lambda ip: ip))
                    stack.enter_context(patch.object(lan_control, 'address', side_effect=lambda ip: ip))
                    stack.enter_context(patch.object(lan_control.socket, 'create_connection', side_effect=connect_loopback))
                    stack.enter_context(patch('pc_app.light.lan.POLL_SECONDS', .5))
                    stack.enter_context(patch('pc_app.light.lan.RETRY_SECONDS', .1))
                    usb = LightSerial(lambda: [], Mock())
                    server = stack.enter_context(create_server(usb, port=0, lan=LightLan(
                        discover=lambda _: [candidate_from_service(info)])))
                    worker = Thread(target=server.serve_forever, kwargs={'poll_interval': .02})
                    worker.start()
                    stack.callback(worker.join, 3)
                    stack.callback(server.shutdown)
                    page = browser.new_page(viewport={'width': width, 'height': 820})
                    stack.callback(page.close)
                    errors, posts = [], []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.on('dialog', lambda dialog: dialog.accept())
                    page.on('request', lambda request: posts.append(request) if request.method == 'POST' else None)
                    response = page.goto(server.origin)
                    self.assertIn("default-src 'self'", response.headers['content-security-policy'])
                    page.locator('[data-workspace="controller-workspace"]').click()
                    page.locator('[data-controller="settings-network"]').click()
                    page.locator('#lan-search').click()
                    expect(page.locator('#lan-candidate option')).to_have_count(2)
                    page.locator('#lan-candidate').select_option(index=1)
                    page.locator('#lan-connect').click()
                    expect(page.locator('#connection-note')).to_have_text('127.0.0.1 · LAN')
                    expect(page.locator('#connection-note')).to_have_attribute('title', 'aabbccddeeff')
                    expect(page.locator('#lan-status')).to_contain_text('Підключено · 127.0.0.1')
                    page.get_by_role('button', name='Підсвітка', exact=True).click()
                    expect(page.locator('#usb-lighting')).to_be_visible()
                    expect(page.locator('#case-channel')).to_have_value('1')
                    self.assertFalse(any(command.startswith(('LED ', 'OFF ', 'ON ', 'BRIGHT ', 'STRIP ',
                                                            'FX SET ', 'FXGROUP SET ')) for command in wire))
                    self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
                    page.locator('#case-effect').select_option('static')
                    page.locator('#case-effect-color').fill('#42637b')
                    page.locator('#case-apply-effect').click()
                    expect(page.locator('#case-effect-note')).to_have_text('Застосовано')
                    self.assertIn('LED 1 66 99 123', wire)
                    page.locator('#case-effect').select_option('preset:Rainbow')
                    page.locator('#case-apply-effect').click()
                    expect(page.locator('#case-effect-readback')).to_contain_text('Веселка')
                    page.locator('#case-effect').select_option('preset:Off')
                    page.locator('#case-apply-effect').click()
                    expect(page.locator('#case-effect-readback')).to_contain_text('Вимкнено')
                    first_session = posts[-1].post_data_json['session']

                    def api(path, action, value, session=first_session):
                        return page.evaluate("""async ([path, session, action, value]) => {
                          const r = await fetch(`/api/lan/${path}`, {method:'POST', headers:{'Content-Type':'application/json'},
                            body:JSON.stringify({session, action, value})});
                          return [r.status, await r.json()];
                        }""", [path, session, action, value])

                    page.locator('#case-effect').select_option('native:2')
                    page.locator('#case-apply-effect').click()
                    expect(page.locator('#case-effect-note')).to_have_text('Застосовано')
                    page.locator('#case-scene-read').click()
                    expect(page.locator('#case-scene-save')).to_be_enabled()
                    page.locator('#case-scene-boot').check()
                    page.locator('#case-scene-save').click()
                    expect(page.locator('#case-effect-note')).to_have_text('Збережено')
                    self.assertIn('FX SAVE 1 1', wire)
                    page.locator('#case-identify').click()
                    expect(page.locator('#case-action-status')).to_have_text('Блимання надіслано')

                    page.locator('#case-new-group').click()
                    for ch in ('2', '1'):
                        page.locator('#case-member').select_option(ch)
                        page.locator('#case-add-member').click()
                    page.locator('#case-group-layout').select_option('11')
                    page.locator('#case-group-apply').click()
                    expect(page.locator('#case-group-note')).to_have_text('Застосовано')
                    expect(page.locator('#case-order [data-order-channel]').nth(0)).to_have_attribute('data-order-channel', '2')
                    expect(page.locator('#case-order [data-order-channel]').nth(1)).to_have_attribute('data-order-channel', '1')
                    expect(page.locator('#case-order [data-active="true"]')).to_have_count(2)
                    spatial_set = next(cmd for cmd in wire if cmd.startswith('FXGROUP SET'))
                    group_slot = int(spatial_set.split()[2])
                    self.assertGreater(len(spatial_set), 64)
                    self.assertEqual(spatial_set.split()[17:20], ['2', '2', '1'])
                    page.locator('#case-group-boot').check()
                    page.locator('#case-group-save').click()
                    expect(page.locator('#case-group-note')).to_have_text('Збережено')
                    self.assertIn(f'FXGROUP SAVE {group_slot} 1', wire)
                    self.assertTrue(api('lighting', 'group_get', {'slot': group_slot})[1]['result']['group']['boot'])
                    page.locator('#case-group-stop').click()
                    expect(page.locator('#case-group-note')).to_have_text('Зупинено')
                    expect(page.locator('#case-order [data-active="true"]')).to_have_count(0)

                    # Real UDP DDP ownership fences whole group START, without mutating the sibling.
                    with socket.socket(type=socket.SOCK_DGRAM) as stream:
                        stream.bind(('127.0.0.3', 0))
                        stream.sendto(bytes([0x41, 1, 1, 2, 0, 0, 0, 0, 0, 3, 12, 34, 56]), ('127.0.0.1', ddp))
                    page.wait_for_function("() => { refresh(); return snapshot?.lan?.channels[1]?.effect === 'external'; }", polling=100)
                    self.assertEqual(api('lighting', 'group_start', {'slot': group_slot})[0], 409)
                    self.assertEqual(api('lighting', 'group_get', {'slot': group_slot})[1]['result']['active_mask'], 0)
                    self.assertEqual(api('lighting', 'effect', dict(channel=2, mode=1, primary=[0, 0, 0],
                                     secondary=[1, 2, 3], speed=1, brightness=64, direction=0))[0], 409)
                    page.wait_for_function("() => { refresh(); return snapshot?.lan?.channels[1]?.effect === 'off'; }", polling=100)
                    page.locator('#case-group-start').click()
                    expect(page.locator('#case-group-note')).to_have_text('Працює')
                    expect(page.locator('#case-order [data-active="true"]')).to_have_count(2)

                    page.locator('[data-pane="lighting-channels"]').click()
                    row = page.locator('#channel-table tbody tr').first
                    expect(row.locator('[data-leds]')).to_have_value('30')
                    row.locator('[data-reverse]').check()
                    row.locator('[data-save]').click()
                    expect(page.locator('#channel-save-status')).to_contain_text('Збережено')
                    self.assertIn('REVERSE 1 1', wire)
                    page.locator('[data-workspace="controller-workspace"]').click()
                    page.locator('[data-controller="settings-gpio"]').click()
                    expect(page.locator('#gpio-effective-1')).to_have_text('GPIO 18')
                    expect(page.locator('#gpio-form')).to_be_hidden()
                    expect(page.locator('#gpio-reboot-form')).to_be_hidden()
                    page.get_by_role('spinbutton', name='ARGB 1 · Кількість LED').fill('17')
                    page.get_by_role('button', name='ARGB 1 · Зберегти LED').click()
                    expect(page.locator('#gpio-feedback')).to_contain_text('17 LED')
                    self.assertEqual(wire.count('STRIP 1 17'), 1)
                    with patch('pc_app.light.lan.GPIO_OFFER_SECONDS', 0):
                        expired = api('gpio', 'read', {})[1]['result']['revision']
                        self.assertEqual(api('gpio', 'count', {'channel': 1, 'count': 18,
                                                              'revision': expired, 'confirm': True})[0], 409)
                    self.assertNotIn('STRIP 1 18', wire)
                    self.assertEqual(api('gpio', 'map', {'pins': [18, 19] + [-1] * 6,
                                                       'revision': expired, 'confirm': True})[0], 409)
                    self.assertEqual(api('lighting', 'budget_set', {'budget_ma': 400})[0], 409)
                    self.assertEqual(api('lighting', 'audio_get', {'channel': 1})[0], 409)
                    page.locator('[data-controller="settings-firmware"]').click()
                    expect(page.locator('#settings-firmware-port')).to_have_text('Підключіть USB або сполучене LAN')
                    self.assertFalse(any(cmd.startswith(('PINCFG SET', 'PINCFG REBOOT', 'OTA', 'MQTT', 'WIFI SET')) for cmd in wire))
                    page.get_by_role('button', name='Підсвітка', exact=True).click()
                    connections[-1].shutdown(socket.SHUT_RDWR)
                    page.wait_for_function('old => snapshot?.lan?.session && snapshot.lan.session !== old', arg=first_session)
                    stale = page.evaluate('old => fetch("/api/lan/argb", {method:"POST", headers:{"Content-Type":"application/json"},'
                                          'body:JSON.stringify({session:old,channel:1,kind:"rgb",value:"#ff0000"})}).then(r => r.status)',
                                          first_session)
                    self.assertEqual(stale, 409)
                    self.assertEqual(api('lighting', 'group_stop', {'slot': group_slot})[0], 409)
                    self.assertEqual(api('gpio', 'read', {})[0], 409)
                    page.locator('#disconnect').click()
                    expect(page.locator('#lan-panel')).to_be_hidden()
                    # Manual mode must also derive and cross-check the actual device's identity.
                    page.locator('[data-workspace="controller-workspace"]').click()
                    page.locator('[data-controller="settings-network"]').click()
                    page.locator('#lan-candidate').select_option('')
                    page.locator('#lan-ip').fill('127.0.0.1')
                    page.locator('#lan-connect').click()
                    expect(page.locator('#connection-note')).to_have_text('127.0.0.1 · LAN')
                    expect(page.locator('#connection-note')).to_have_attribute('title', 'aabbccddeeff')
                    page.get_by_role('button', name='Підсвітка', exact=True).click()
                    page.locator('#case-channel-return').click()
                    page.locator('#case-effect').select_option('preset:Rainbow')
                    page.locator('#case-apply-effect').click()
                    expect(page.locator('#case-effect-readback')).to_contain_text('Веселка')
                    self.assertNotEqual(posts[-1].post_data_json['session'], first_session)
                    self.assertTrue(all(request.url.startswith(f'{server.origin}/api/lan/') for request in posts))
                    self.assertTrue(all(request.all_headers()['origin'] == server.origin for request in posts))
                    self.assertEqual(errors, [])
                    usb._open.assert_not_called()
