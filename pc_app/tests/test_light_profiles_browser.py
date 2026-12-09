"""Exercise the v38 sidebar in Chromium against Light's production loopback server."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

try:
    from playwright.sync_api import expect, sync_playwright  # pyright: ignore[reportMissingImports]
except ImportError as exc:
    raise unittest.SkipTest('Playwright Chromium is required') from exc

from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial
from pc_app.tests.test_light_profiles import PROFILE_API, ProfileWire


class ProfileBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        playwright = cls.enterClassContext(sync_playwright())
        cls.browser = playwright.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        tmp = Path(self.enterContext(TemporaryDirectory()))
        self.wire = ProfileWire()
        serial = LightSerial(lambda: [{'device': 'COM7'}], lambda _: self.wire, timeout=.05)
        self.serial = serial
        self.addCleanup(serial.disconnect)
        serial.connect('COM7')
        self.session = serial.state()['session']
        server = create_server(serial, port=0, profiles_path=tmp / 'profiles.json')
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.origin = server.origin
        self.page = self.browser.new_page(viewport={'width': 390, 'height': 844})
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(3500)
        self.page_errors, self.posts = [], []
        self.page.on('pageerror', lambda err: self.page_errors.append(str(err)))
        self.page.on('console', lambda msg: self.page_errors.append(msg.text) if 'Content Security Policy' in msg.text else None)
        self.page.on('request', self.observe)
        resp = self.page.goto(server.origin)
        self.assertIn("default-src 'self'", resp.headers['content-security-policy'])
        self.select = self.page.locator('aside').get_by_label('Профіль підсвітки', exact=True)
        self.dialog = self.page.locator('#argb-profile-dialog')

    def observe(self, request):
        if request.url == self.origin + PROFILE_API and request.method == 'POST':
            headers = request.all_headers()
            self.posts.append((request.post_data_json, headers.get('origin'), headers.get('x-light-usb-session')))

    def create(self, name):
        self.select.select_option('action:create')
        self.dialog.get_by_label('Назва', exact=True).fill(name)
        self.dialog.get_by_role('button', name='Зберегти', exact=True).click()
        expect(self.dialog).to_be_hidden()

    def manage(self):
        self.select.select_option('action:manage')
        expect(self.dialog).to_be_visible()

    def test_main_exchange_uses_actual_file_input_and_download_without_usb(self):
        self.page.locator('#disconnect').click()
        expect(self.page.locator('#disconnect')).to_be_hidden()
        self.manage()
        rows = [{'mode': 'rainbow', 'brightness': 90}] + [None] * 7
        self.dialog.locator('#argb-profile-file').set_input_files({
            'name': 'main.json', 'mimeType': 'application/json', 'buffer': json.dumps({'Fixture': rows}).encode(),
        })
        expect(self.dialog).to_contain_text('Fixture · ARGB 01')
        expect(self.dialog).to_contain_text('Веселка · 35%')
        self.assertEqual([value['action'] for value, _, _ in self.posts], ['import_preview'])
        self.assertEqual(self.wire.writes(), [])
        self.dialog.get_by_role('button', name='Імпортувати', exact=True).click()
        export = self.dialog.get_by_role('button', name='Експорт Main: Fixture', exact=True)
        expect(export).to_be_enabled()
        with self.page.expect_download() as result:
            export.click()
        document = json.loads(result.value.path().read_text(encoding='utf-8'))
        self.assertEqual(document['Fixture']['channels'], rows)
        self.assertEqual([value['action'] for value, _, _ in self.posts], ['import_preview', 'import', 'export'])
        self.assertTrue(all(origin == self.origin and session is None for _, origin, session in self.posts))
        self.assertTrue(self.posts[1][0]['value']['confirm'])
        self.page.reload()
        expect(self.select.locator('option', has_text='Fixture')).to_have_count(1)
        self.assertEqual(self.wire.writes(), [])
        self.assertEqual(self.page_errors, [])

    def test_create_cancel_apply_update_rename_and_delete_in_sidebar(self):
        self.manage()
        self.assertEqual(self.wire.writes(), [])
        self.assertEqual(self.posts, [])
        self.dialog.get_by_role('button', name='Закрити', exact=True).click()
        original = '<Нічний>'
        self.create(original)
        expect(self.select.locator('option:checked')).to_have_text(original)
        self.assertEqual(self.wire.writes(), [])
        self.page.reload()
        expect(self.select.locator('option', has_text=original)).to_have_count(1)
        expect(self.select.locator('option:checked')).to_have_text('Власні налаштування')
        self.wire.color = (21, 22, 23)
        choice = self.select.locator('option', has_text=original).get_attribute('value')
        self.select.select_option(choice)
        expect(self.dialog).to_contain_text('ARGB 01, 02')
        self.dialog.get_by_role('button', name='Скасувати', exact=True).click()
        self.assertEqual([post['action'] for post, _, _ in self.posts], ['create'])
        self.assertEqual(self.wire.writes(), [])
        self.select.select_option(choice)
        self.dialog.get_by_role('button', name='Застосувати', exact=True).click()
        expect(self.dialog).to_be_hidden()
        expect(self.page.locator('#argb-profile-status')).to_contain_text('Застосовано')
        self.assertEqual(self.wire.writes(), ['LED 1 1 2 3'])
        apply, origin, session = self.posts[-1]
        self.assertEqual((origin, session), (self.origin, self.session))
        self.assertEqual({key: apply['value'][key] for key in ('channels', 'confirm')}, {'channels': [1, 2], 'confirm': True})
        self.wire.color = (9, 8, 7)
        self.select.select_option('action:update')
        self.dialog.get_by_role('button', name='Оновити', exact=True).click()
        expect(self.dialog).to_be_hidden()
        self.manage()
        self.dialog.get_by_role('button', name=f'Назва: {original}', exact=True).click()
        self.dialog.get_by_label('Назва', exact=True).fill('Вечір')
        self.dialog.get_by_role('button', name='Зберегти', exact=True).click()
        expect(self.dialog.get_by_text('Вечір', exact=True)).to_be_visible()
        self.dialog.get_by_role('button', name='Видалити: Вечір', exact=True).click()
        self.dialog.get_by_role('button', name='Видалити', exact=True).click()
        expect(self.dialog.get_by_text('Вечір', exact=True)).to_have_count(0)
        self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth === innerWidth'))
        self.assertEqual(self.wire.writes(), ['LED 1 1 2 3'])
        self.assertEqual(self.page_errors, [])

    def test_false_ack_does_not_show_success_or_replay(self):
        self.create('Яскравість')
        self.wire.brightness = 99
        self.wire.fail_brightness = True
        self.manage()
        self.dialog.get_by_role('button', name='Застосувати: Яскравість', exact=True).click()
        self.dialog.get_by_role('button', name='Застосувати', exact=True).click()
        expect(self.dialog.get_by_role('alert')).to_contain_text('не підтвердив')
        receipt = self.dialog.locator('#argb-profile-result')
        expect(receipt).to_be_visible()
        expect(receipt).to_contain_text('ARGB 01 · Не застосовано повністю')
        expect(receipt).to_contain_text('ARGB 02 · Підтверджено')
        expect(self.page.locator('#argb-profile-status')).not_to_contain_text('Застосовано')
        self.assertEqual([post['action'] for post, _, _ in self.posts], ['create', 'apply'])
        self.assertEqual(self.wire.writes(), ['BRIGHT 1 70'])
        self.assertEqual(self.page_errors, [])

    def test_native_exchange_previews_xyz_sources_and_keeps_audio_consent_separate(self):
        from pc_app.tests.test_light_profiles_extended import REACTIVE, AUDIO, SOURCE
        from pc_app.tests.test_light_spatial3d import row

        self.page.locator('#disconnect').click()
        expect(self.page.locator('#disconnect')).to_be_hidden()
        self.manage()
        scene = dict(zones=[dict(channel=1, effect='reactive', brightness=64, rfx=REACTIVE),
                            dict(channel=2, effect='audio', brightness=71, audio=AUDIO)], groups=[],
                     geometry=dict(version=1, box=[555, 250, 493], channels=[row()]),
                     bindings=[dict(slot=1, source=SOURCE)])
        document = dict(application='FanARGBLight', version=1, profiles=[dict(name='<XYZ і звук>', scene=scene)])
        self.dialog.locator('#argb-profile-file').set_input_files({
            'name': 'light.json', 'mimeType': 'application/json', 'buffer': json.dumps(document).encode(),
        })
        expect(self.dialog).to_contain_text('<XYZ і звук> · ARGB 01, 02')
        expect(self.dialog).to_contain_text('XYZ · спільні розміри корпусу 555 × 250 × 493 мм')
        expect(self.dialog).to_contain_text(f'Датчик ПК · слот 1 · {SOURCE}')
        expect(self.dialog).to_contain_text('Захоплення аудіо вмикається окремо')
        self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth === innerWidth'))
        self.dialog.get_by_role('button', name='Імпортувати', exact=True).click()
        export = self.dialog.get_by_role('button', name='Експорт Light: <XYZ і звук>', exact=True)
        expect(export).to_be_enabled()
        with self.page.expect_download() as download:
            export.click()
        self.assertEqual(download.value.suggested_filename, 'FanARGB-Light-profile.json')
        self.assertEqual(json.loads(download.value.path().read_text(encoding='utf-8')), document)
        self.assertEqual([value['action'] for value, _, _ in self.posts], ['import_preview', 'import', 'export'])
        self.assertEqual(self.wire.writes(), [])
        self.assertTrue(all(session is None for _, _, session in self.posts))
        self.assertEqual(self.page_errors, [])

    def test_scope_change_disables_confirmation_and_manager_fits_both_viewports(self):
        self.create('С' * 48)
        self.manage()
        for width, height in [(1440, 1000), (390, 844)]:
            self.page.set_viewport_size({'width': width, 'height': height})
            self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth === innerWidth'))
            box = self.dialog.bounding_box()
            self.assertGreaterEqual(box['x'], 0)
            self.assertLessEqual(box['x'] + box['width'], width)
            if path := os.environ.get('LIGHT_PROFILE_SCREENSHOTS'):
                self.page.screenshot(path=str(Path(path) / f'profile-manager-{width}.png'))
        self.dialog.get_by_role('button', name='Застосувати: ' + 'С' * 48).click()
        self.wire.second = False
        expect(self.dialog.get_by_role('button', name='Застосувати', exact=True)).to_be_disabled(timeout=4500)
        expect(self.dialog.get_by_role('alert')).to_contain_text('список каналів змінилися')
        self.assertEqual([post['action'] for post, _, _ in self.posts], ['create'])
        self.assertEqual(self.wire.writes(), [])
        self.assertEqual(self.page_errors, [])

    def test_same_port_new_usb_session_requires_a_new_confirmation(self):
        self.create('Session fixture')
        self.manage()
        self.dialog.get_by_role('button', name='Застосувати: Session fixture', exact=True).click()
        self.serial.disconnect()
        self.wire.closed = False  # Reopen the same fixture endpoint with a new transport session.
        self.serial.connect('COM7')
        self.assertNotEqual(self.serial.state()['session'], self.session)
        expect(self.dialog.get_by_role('button', name='Застосувати', exact=True)).to_be_disabled(timeout=4500)
        self.assertEqual([post['action'] for post, _, _ in self.posts], ['create'])
        self.assertEqual(self.wire.writes(), [])
