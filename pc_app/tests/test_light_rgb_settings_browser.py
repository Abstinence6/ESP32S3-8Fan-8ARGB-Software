"""Chromium exercises explicit OpenRGB permissions independently of USB/LAN."""
import unittest

from pc_app.tests import test_light_browser as fixture

expect = fixture.expect


class RgbSettingsBrowserTests(unittest.TestCase):
    route = fixture.LightBrowserSmoke.route
    respond_to_wifi = fixture.LightBrowserSmoke.respond_to_wifi
    assert_page_fits = fixture.LightBrowserSmoke.assert_page_fits

    @classmethod
    def setUpClass(cls):
        fixture.LightBrowserSmoke.setUpClass.__func__(cls)

    def setUp(self):
        fixture.LightBrowserSmoke.setUp(self)
        self.state['rgb'] = dict(
            owner=None, error=None, sdk_allowed=False, e131_allowed=False,
            sdk_address=None, e131_address=None, channels=[], studio_modes=['Static'],
            permissions=dict(sdk=False, e131=False, saved=True, error=None))
        self.reply = 'success'
        self.write_headers = []

    def open_network(self):
        self.page.goto(fixture.ORIGIN)
        self.page.get_by_role('navigation', name='Light', exact=True).get_by_role(
            'button', name='OpenRGB / мережа', exact=True).click()

    def respond_to_post(self, route, path, payload):
        if path == '/api/rgb/settings':
            self.write_headers.append(route.request.all_headers())
            if self.reply == 'error':
                route.fulfill(status=503, json={'error': 'Fixture could not save preferences'})
            elif self.reply == 'mismatch':
                route.fulfill(json=dict(sdk=not payload['sdk'], e131=payload['e131'], saved=True, error=None))
            else:
                policy = dict(sdk=payload['sdk'], e131=payload['e131'], saved=True, error=None)
                self.state['rgb'].update(permissions=policy, sdk_allowed=policy['sdk'], e131_allowed=policy['e131'])
                route.fulfill(json=policy)
            return
        if path == '/api/rgb':
            self.write_headers.append(route.request.all_headers())
            self.state['rgb'].update(owner=payload['source'], sdk_address=['127.0.0.1', 6743])
            route.fulfill(json=self.state['rgb'])
            return
        fixture.LightBrowserSmoke.respond_to_post(self, route, path, payload)

    def test_offline_save_is_explicit_host_only_and_never_starts_streaming(self):
        self.state.update(connected=False, port=None, session=None, channels=[])
        self.open_network()
        expect(self.page.locator('#rgb-sdk-enabled')).to_be_enabled()
        expect(self.page.locator('#rgb-e131-enabled')).to_be_enabled()
        self.assertEqual(self.posts, [])
        self.page.locator('#rgb-sdk-enabled').check()
        self.page.locator('#rgb-e131-enabled').check()
        self.page.locator('#rgb-permissions-save').click()
        expect(self.page.locator('#rgb-permissions-status')).to_contain_text('Дозволи збережено')
        self.assertEqual(self.posts, [('/api/rgb/settings', dict(sdk=True, e131=True, confirm=True))])
        self.assertNotIn('x-light-usb-session', self.write_headers[0])
        self.assertNotIn('x-light-lan-session', self.write_headers[0])
        expect(self.page.locator('#rgb-sdk-start')).to_be_disabled()
        expect(self.page.locator('#rgb-e131-start')).to_be_disabled()
        self.assertIsNone(self.state['rgb']['owner'])
        self.assertEqual(self.page_errors, [])

    def test_draft_survives_poll_and_failed_save_without_false_success(self):
        self.open_network()
        self.page.locator('#rgb-sdk-enabled').check()
        self.page.evaluate('async () => { await readState(); render(); }')
        expect(self.page.locator('#rgb-sdk-enabled')).to_be_checked()
        expect(self.page.locator('#rgb-permissions-status')).to_contain_text('незбережені')
        self.reply = 'error'
        self.page.locator('#rgb-permissions-save').click()
        self.page.wait_for_function("!busy && actionError.includes('Fixture could not save')")
        expect(self.page.locator('#rgb-sdk-enabled')).to_be_checked()
        expect(self.page.locator('#rgb-permissions-save')).to_be_enabled()
        expect(self.page.locator('#rgb-permissions-status')).not_to_contain_text('Дозволи збережено')
        expect(self.page.locator('#rgb-sdk-start')).to_be_disabled()
        self.assertEqual(self.page_errors, [])

    def test_confirmation_must_match_and_start_still_needs_separate_click(self):
        self.open_network()
        self.page.locator('#rgb-sdk-enabled').check()
        self.reply = 'mismatch'
        self.page.locator('#rgb-permissions-save').click()
        self.page.wait_for_function("!busy && actionError.includes('не підтвердив')")
        expect(self.page.locator('#rgb-sdk-start')).to_be_disabled()
        self.reply = 'success'
        self.page.locator('#rgb-permissions-save').click()
        expect(self.page.locator('#rgb-sdk-start')).to_be_enabled()
        self.assertEqual([path for path, _ in self.posts], ['/api/rgb/settings', '/api/rgb/settings'])
        self.page.locator('#rgb-sdk-start').click()
        expect(self.page.locator('#rgb-owner')).to_contain_text('OpenRGB SDK активний')
        self.assertEqual(self.posts[-1], ('/api/rgb', dict(action='start', source='sdk', config={})))
        self.assertEqual(self.write_headers[-1].get('x-light-usb-session'), fixture.USB_SESSION)
        self.assertEqual(self.page_errors, [])

    def test_corrupt_policy_can_be_repaired_and_controls_fit_mobile(self):
        self.state['rgb']['permissions'].update(saved=False, error='Fixture damaged preferences')
        self.open_network()
        expect(self.page.locator('#rgb-permissions-save')).to_be_enabled()
        expect(self.page.locator('#rgb-permissions-status')).to_contain_text('Fixture damaged')
        self.assert_page_fits()
        self.page.locator('#rgb-permissions-save').click()
        expect(self.page.locator('#rgb-permissions-status')).to_contain_text('Дозволи збережено')
        expect(self.page.locator('#rgb-permissions-save')).to_be_disabled()
        self.assert_page_fits()
        self.assertEqual(self.posts, [('/api/rgb/settings', dict(sdk=False, e131=False, confirm=True))])
        self.assertEqual(self.page_errors, [])
