"""Offline Chromium -> Light -> pyserial/PTY -> production ESP32-C6 console."""
import os
from pathlib import Path
import select
import subprocess
import tempfile
from threading import Thread
import unittest

from pc_app.light.server import create_server
from pc_app.light.transport import BAUD, LightSerial, _wire_fields
from pc_app.light.update_flow import Updates


@unittest.skipUnless(os.name == 'posix' and os.environ.get('LIGHT_C6_FIRMWARE_ROOT'),
                     'set LIGHT_C6_FIRMWARE_ROOT for native C6 GPIO coverage')
class NativeGpioBrowserTest(unittest.TestCase):
    def test_first_channel_becomes_selectable_after_explicit_verified_reboot(self):
        import tty
        from serial import Serial
        try:
            from playwright.sync_api import expect, sync_playwright  # pyright: ignore[reportMissingImports]
        except ImportError as exc:
            self.skipTest(f'Chromium smoke requires Playwright: {exc}')

        firmware = Path(os.environ['LIGHT_C6_FIRMWARE_ROOT']).resolve()
        if not (firmware / 'src/Light/C6PinConfig.cpp').is_file():
            self.skipTest('C6 snapshot does not implement PINCFG')
        temp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='light-gpio-native-')))
        common = ['g++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-DFANARGB_LIGHT_C6=1',
                  '-DARDUINO_USB_CDC_ON_BOOT=1', '-Iinclude', '-Itest/native/mock']
        console, exe = temp / 'console.o', temp / 'bridge'
        subprocess.run([*common, '-DARDUINO_ARCH_ESP32=1', '-DCONFIG_IDF_TARGET_ESP32C6=1',
                        '-Itest/native/c6_identity_mock', '-c', 'src/Light/main.cpp', '-o', console],
                       cwd=firmware, check=True, timeout=45)
        subprocess.run([*common, console, Path(__file__).with_name('light_c6_gpio_driver.cpp').resolve(),
                        'test/native/mock/Arduino.cpp', 'src/ArgbController.cpp', 'src/Light/C6Network.cpp',
                        'src/Light/C6Ota.cpp', 'src/Light/C6PinConfig.cpp', '-o', exe],
                       cwd=firmware, check=True, timeout=45)

        master, slave = os.openpty()
        try:
            tty.setraw(slave)
            path = os.ttyname(slave)
            process = subprocess.Popen([exe], stdin=master, stderr=subprocess.PIPE, bufsize=0)
        except BaseException:
            os.close(slave)
            raise
        finally:
            os.close(master)
        stderr = process.stderr
        assert stderr is not None

        observations = []
        proof_complete = False

        def finish():
            os.close(slave)
            try:
                _, tail = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise
            if proof_complete:
                self.assertEqual(process.returncode, 0, (observations, tail))
                evidence = observations + tail.decode().splitlines()
                self.assertEqual(evidence[:2], ['NeoPixel 18 30', 'Native restart complete'])
                self.assertIn('NeoPixel 18 12', evidence)

        self.addCleanup(finish)
        commands = []

        class RecordedSerial(Serial):
            def write(self, data):
                commands.append(data.decode('ascii').strip())
                return super().write(data)

        device = LightSerial(lambda: [{'device': 'TEST_C6'}],
                             lambda _: RecordedSerial(path, BAUD, timeout=.1, write_timeout=.3))
        self.addCleanup(device.disconnect)
        release_requests = []

        def fetch(url, _limit, _deadline):
            release_requests.append(url)
            raise OSError('Offline GPIO fixture.')

        updates = Updates(temp / 'releases', fetch=fetch, current=lambda: None)
        server = self.enterContext(create_server(device, port=0, updates=updates))
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={'width': 360, 'height': 780})
            page.route('**/*', lambda route: route.continue_() if route.request.url.startswith(server.origin + '/') else route.abort())
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))

            def connect():
                page.get_by_label('Послідовний порт').select_option('TEST_C6')
                page.get_by_role('button', name='Підключити', exact=True).click()
                expect(page.locator('#status')).to_have_text('Підключено')
                expect(page.locator('#settings-wifi-state')).to_contain_text('Wi-Fi вимкнений')

            def record(command, prefix):
                with device._lock:
                    return device._record(command, prefix)

            def counts():
                return record('LEDS', 'LEDCOUNTS ').split()[1:]

            page.goto(server.origin)
            page.get_by_role('button', name='Канали ARGB', exact=True).click()
            expect(page.locator('#channel-note')).to_contain_text('Підключіть контролер')
            connect()
            self.assertEqual([cmd for cmd in commands if cmd.startswith('WIFI ')], ['WIFI CONFIG?'])
            expect(page.locator('#channel-note')).to_contain_text('немає налаштованих каналів ARGB')
            expect(page.locator('#channel-table [data-leds]:disabled')).to_have_count(8)
            self.assertEqual(counts(), ['0'] * 8)
            ota_map = _wire_fields(record('OTA?', 'OTA '))['MAP_HEX']
            page.get_by_role('button', name='Відкрити налаштування GPIO').click()
            expect(page.locator('#gpio-state')).to_contain_text('Збереженої конфігурації немає')
            expect(page.locator('#gpio-table tbody tr')).to_have_count(10)
            pwr_sw = page.get_by_label('PWR_SW · GPIO')
            pwr_led = page.get_by_label('PWR_LED · GPIO')
            expect(pwr_sw).to_have_value('-1')
            expect(pwr_led).to_have_value('-1')
            expect(page.locator('#gpio-table tbody tr').nth(8)).to_contain_text('Вихід')
            expect(page.locator('#gpio-table tbody tr').nth(9)).to_contain_text('Вхід')
            pin = page.get_by_label('ARGB 1 · DATA GPIO')
            expect(pin).to_have_value('-1')
            allowed = _wire_fields(record('PINCFG?', 'PINCFG '))['ALLOWED'].split(',')
            self.assertEqual(pin.locator('option').evaluate_all('(items) => items.map(item => item.value)'), ['-1'] + allowed)
            self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
            pin.select_option('18')
            save = page.locator('#gpio-save')
            expect(save).to_be_disabled()
            pwr_sw.select_option('18')
            page.locator('#gpio-confirm').check()
            expect(save).to_be_disabled()
            expect(pwr_sw).to_have_attribute('aria-invalid', 'true')
            pwr_sw.select_option('0')
            pwr_led.select_option('1')
            page.locator('#gpio-confirm').check()
            save.click()
            expect(page.locator('#gpio-state')).to_contain_text('Потрібен перезапуск')
            expect(pin).to_have_value('18')
            expect(page.locator('#gpio-effective-1')).to_have_text('—')
            expect(page.locator('#gpio-effective-pwr_sw')).to_have_text('—')
            expect(page.locator('#gpio-effective-pwr_led')).to_have_text('—')
            expect(page.locator('#gpio-table tbody tr').first).to_contain_text('Очікує перезапуску')
            self.assertEqual(counts(), ['0'] * 8)
            self.assertFalse(select.select([stderr], [], [], 0)[0], 'Output touched before restart')
            self.assertNotIn('PINCFG REBOOT', commands)
            reboot = page.locator('#gpio-reboot')
            expect(reboot).to_be_disabled()
            page.locator('#gpio-reboot-confirm').check()
            reboot.click()
            expect(page.locator('#status')).to_have_text('Не підключено')
            for _ in range(2):
                self.assertTrue(select.select([stderr], [], [], 3)[0], 'Native reboot not observed')
                observations.append(stderr.readline().decode().rstrip())
            self.assertEqual(observations[-1], 'Native restart complete')
            connect()
            self.assertEqual([cmd for cmd in commands if cmd.startswith('WIFI ')], ['WIFI CONFIG?'] * 2)
            expect(page.locator('#gpio-feedback')).to_contain_text('застосовано на тому самому контролері')
            expect(page.locator('#gpio-effective-1')).to_have_text('GPIO 18')
            expect(page.locator('#gpio-effective-pwr_sw')).to_have_text('GPIO 0')
            expect(page.locator('#gpio-effective-pwr_led')).to_have_text('GPIO 1')
            expect(page.locator('#gpio-table tbody tr').nth(8)).to_contain_text('Високий імпеданс')
            expect(page.locator('#gpio-table tbody tr').nth(9)).to_contain_text('Зчитаний рівень: 1')
            pin.select_option('-1')
            pwr_sw.select_option('18')
            page.locator('#gpio-confirm').check()
            expect(save).to_be_disabled()
            expect(page.locator('#gpio-table tbody tr').nth(8)).to_contain_text('Звільніть GPIO та перезапустіть')
            pwr_sw.select_option('0')
            pin.select_option('18')
            self.assertEqual(counts(), ['30'] + ['0'] * 7)  # Firmware has a default, not measured wiring.
            count = page.get_by_label('ARGB 1 · Кількість LED')
            expect(count).to_have_value('30')
            count.fill('12')
            count_save = page.get_by_role('button', name='ARGB 1 · Зберегти LED')
            expect(count_save).to_be_enabled()
            before = _wire_fields(record('STRIPCFG? 1', 'STRIPCFG '))
            page.once('dialog', lambda dialog: dialog.accept())
            count_save.click()
            expect(page.locator('#gpio-feedback')).to_contain_text('ARGB 1 · 12 LED')
            expect(count).to_have_value('12')
            expect(count_save).to_be_hidden()
            self.assertEqual(counts(), ['12'] + ['0'] * 7)
            self.assertEqual(_wire_fields(record('STRIPCFG? 1', 'STRIPCFG ')), {**before, 'LEDS': '12'})
            self.assertEqual(_wire_fields(record('OTA?', 'OTA '))['MAP_HEX'], ota_map)
            page.get_by_role('button', name='Канали ARGB', exact=True).click()
            table = page.get_by_role('table', name='Канали ARGB', exact=True)
            expect(table.locator('tbody tr')).to_have_count(8)
            expect(table.get_by_role('columnheader', name='Колір', exact=True)).to_have_count(0)
            expect(table.get_by_role('columnheader', name='Базовий ефект', exact=True)).to_have_count(0)
            expect(table.locator('[data-leds]:disabled')).to_have_count(7)
            expect(table.get_by_label('ARGB 01 · Кількість LED')).to_have_value('12')
            brightness = table.get_by_label('ARGB 01 · Яскравість, %')
            expect(brightness).to_be_enabled()
            raw = 0 if brightness.input_value() != '0' else 255
            brightness.press('Home' if raw == 0 else 'End')
            page.once('dialog', lambda dialog: dialog.accept())
            table.get_by_role('button', name='ARGB 01 · Зберегти в ESP32').click()
            expect(page.locator('#channel-save-status')).to_have_text('Підтверджено ESP32: ARGB 01.')
            self.assertEqual(_wire_fields(record('STRIPCFG? 1', 'STRIPCFG ')),
                             {**before, 'LEDS': '12', 'BRIGHT': str(raw)})
            self.assertEqual([cmd for cmd in commands if cmd != 'PINCFG FULL?' and
                              cmd.startswith(('PINCFG ', 'STRIP ', 'REVERSE ', 'BRIGHT ', 'WIFI ', 'MQTT ', 'OTA ', 'PC '))],
                             ['WIFI CONFIG?', 'PINCFG SETROLES 18 -1 -1 -1 -1 -1 -1 -1 0 1', 'PINCFG REBOOT',
                              'WIFI CONFIG?', 'STRIP 1 12', f'BRIGHT 1 {raw}'])
            self.assertGreaterEqual(commands.count('OTA?'), 4)  # Two explicit reads plus release probes on both sessions.
            self.assertEqual(release_requests, [])  # No trusted board build, so never fetch an update.
            self.assertEqual(errors, [])
            browser.close()
            proof_complete = True
