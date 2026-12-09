"""Actual browser statuses distinguish upload, startup checking and confirmation."""
from copy import deepcopy
import unittest
from urllib.parse import urlsplit

from pc_app.tests import test_light_browser as fixture
from playwright.sync_api import expect


def health(state='healthy', **changes):
    value = dict(supported=True, state=state, reason='NONE' if state == 'healthy' else 'SETTLING',
                 rollback=True, pending=state != 'healthy', release=23, slot='0x150000', uptime_ms=4200)
    return {**value, **changes}


class BootHealthBrowserTest(unittest.TestCase):
    setUpClass = classmethod(fixture.LightBrowserSmoke.setUpClass.__func__)
    respond_to_wifi = fixture.LightBrowserSmoke.respond_to_wifi
    respond_to_post = fixture.LightBrowserSmoke.respond_to_post

    def setUp(self):
        fixture.LightBrowserSmoke.setUp(self)
        self.version_reads = 0
        self.identity = dict(version='14', serial='8', target='ESP32C6_LIGHT', usb='CDC', release=23,
                             boot_health=health())

    def route(self, route):
        request = route.request
        path = urlsplit(request.url).path
        if request.method == 'GET' and path == '/api/firmware/version':
            self.version_reads += 1
            route.fulfill(json=self.identity)
            return
        if request.method == 'GET' and path == '/api/firmware/compatibility':
            route.fulfill(json=dict(supported=False, reason='Select a verified update image.'))
            return
        return fixture.LightBrowserSmoke.route(self, route)

    def open_firmware(self):
        self.page.goto(fixture.ORIGIN)
        self.page.locator('[data-workspace="controller-workspace"]').click()
        self.page.locator('[data-controller="settings-firmware"]').click()

    def test_startup_checking_does_not_show_complete_or_reuse_prior_healthy_identity(self):
        self.open_firmware()
        expect(self.page.locator('#firmware-boot-health')).to_contain_text('Запуск підтверджено')
        checking = dict(active=True, phase='boot_check', error=None, version='14', release=23,
                        port='COM7', boot_health=health('checking'))
        self.state['firmware'] = checking
        self.state.update(connected=False, session=None)
        self.page.evaluate('async () => { await readState(); render(); }')
        expect(self.page.locator('#firmware-progress')).to_have_text('Перевірка запуску прошивки…')
        expect(self.page.locator('#firmware-progress')).to_have_attribute('data-tone', 'muted')
        expect(self.page.locator('#firmware-progress')).not_to_contain_text('Оновлено')
        expect(self.page.locator('#firmware-boot-health')).to_have_text('Перевіряємо запуск прошивки…')
        expect(self.page.locator('#firmware-boot-health')).not_to_contain_text('підтверджено')
        self.assertEqual(self.page_errors, [])

    def test_healthy_completion_reports_both_update_and_startup_confirmation(self):
        self.state['firmware'] = dict(active=False, phase='complete', error=None, version='14', release=23,
                                      port='COM7', boot_health=health())
        self.open_firmware()
        expect(self.page.locator('#firmware-progress')).to_have_text('Оновлено · версія 14 · запуск підтверджено')
        expect(self.page.locator('#firmware-progress')).to_have_attribute('data-tone', 'success')
        expect(self.page.locator('#firmware-boot-health')).to_have_text('Запуск підтверджено · самоперевірку пройдено')
        expect(self.page.locator('#firmware-boot-health')).to_have_attribute('data-tone', 'success')
        self.assertEqual(self.page_errors, [])

    def test_older_build_never_claims_startup_health_without_a_capability(self):
        self.identity.pop('boot_health')
        self.state['firmware'] = dict(active=False, phase='complete', error=None, version='14', release=23,
                                      port='COM7', boot_health=dict(supported=False, state='unsupported', rollback=None))
        self.open_firmware()
        expect(self.page.locator('#firmware-progress')).to_have_text('Оновлено · версія 14')
        expect(self.page.locator('#firmware-progress')).not_to_contain_text('запуск підтверджено')
        expect(self.page.locator('#firmware-boot-health')).to_have_text('Ця прошивка не надає підтвердження самоперевірки.')
        expect(self.page.locator('#firmware-boot-health')).to_have_attribute('data-tone', 'muted')
        self.assertEqual(self.page_errors, [])

    def test_failed_boot_check_remains_visible_after_the_maintenance_connection_closes(self):
        failure = health('failed', reason='LOCAL_INIT')
        self.state.update(connected=False, session=None)
        self.state['firmware'] = dict(active=False, phase='failed', error='C6 startup self-check failed.',
                                      version='14', release=23, port='COM7', boot_health=deepcopy(failure))
        self.open_firmware()
        expect(self.page.locator('#firmware-progress')).to_have_text('C6 startup self-check failed.')
        expect(self.page.locator('#firmware-progress')).to_have_attribute('data-tone', 'error')
        expect(self.page.locator('#firmware-boot-health')).to_have_text('Самоперевірку запуску не пройдено')
        expect(self.page.locator('#firmware-boot-health')).to_have_attribute('data-tone', 'error')
        expect(self.page.locator('#firmware-boot-health')).to_have_attribute('title', 'Не вдалося ініціалізувати локальні налаштування або виходи.')
        self.assertEqual(self.page_errors, [])

    def test_ordinary_startup_refreshes_checking_until_healthy_without_a_new_session(self):
        self.identity['boot_health'] = health('checking')
        session = self.state['session']
        self.open_firmware()
        expect(self.page.locator('#firmware-boot-health')).to_have_text('Перевіряємо запуск прошивки…')
        self.identity['boot_health'] = health()
        # Only the ordinary scheduled read may update this result: no manual
        # refresh, reconnect, maintenance worker, or page.evaluate state change.
        expect(self.page.locator('#firmware-boot-health')).to_contain_text('Запуск підтверджено', timeout=6000)
        self.assertEqual(self.state['session'], session)
        self.assertGreaterEqual(self.version_reads, 2)
        self.assertLessEqual(self.version_reads, 3)
        reads_after_confirmation = self.version_reads
        self.page.wait_for_timeout(1800)
        self.assertEqual(self.version_reads, reads_after_confirmation, 'Healthy identity must stop periodic health reads.')
        self.assertEqual(self.page_errors, [])
