"""The real Light page keeps game integration opt-in and transport scoped."""
from copy import deepcopy
import unittest
from urllib.parse import urlsplit

from pc_app.tests import test_light_browser as browser_fixture
from playwright.sync_api import expect


class GamesBrowserTest(unittest.TestCase):
    setUpClass = classmethod(browser_fixture.LightBrowserSmoke.setUpClass.__func__)
    assert_page_fits = browser_fixture.LightBrowserSmoke.assert_page_fits
    respond_to_wifi = browser_fixture.LightBrowserSmoke.respond_to_wifi
    respond_to_post = browser_fixture.LightBrowserSmoke.respond_to_post

    def setUp(self):
        browser_fixture.LightBrowserSmoke.setUp(self)
        self.game = dict(game='cs2', enabled=False, listening=False, channels=[], brightness=64,
                         port=8767, fresh=False, theme=None, age_seconds=None, error=None)
        self.state['games'] = self.game
        self.game_requests = []

    def route(self, route):
        request = route.request
        path = urlsplit(request.url).path
        if path == '/api/games':
            if request.method == 'POST':
                value = request.post_data_json
                self.game_requests.append((value, request.headers))
                self.game.update(enabled=value['action'] == 'start', listening=value['action'] == 'start',
                                 channels=value['channels'], brightness=value['brightness'])
                route.fulfill(json={'ok': True, 'games': self.game})
            else:
                route.fulfill(json=self.game)
            return
        if path == '/api/games/config':
            self.game_requests.append((request.post_data_json, request.headers))
            route.fulfill(json={'filename': 'gamestate_integration_fanargb_light.cfg', 'text': 'synthetic-local-config'})
            return
        return browser_fixture.LightBrowserSmoke.route(self, route)

    def open_games(self):
        self.page.goto(browser_fixture.ORIGIN)
        self.page.get_by_role('button', name='OpenRGB / мережа', exact=True).click()
        expect(self.page.locator('#light-game-integration')).to_be_visible()

    def test_explicit_config_export_does_not_start_the_stream(self):
        self.open_games()
        expect(self.page.locator('#game-status')).to_contain_text('вимкнено')
        self.assertEqual(self.game_requests, [])
        self.page.locator('#light-game-integration summary').click()
        with self.page.expect_download() as captured:
            self.page.locator('#game-config-export').click()
        self.assertEqual(captured.value.suggested_filename, 'gamestate_integration_fanargb_light.cfg')
        self.assertEqual(self.game_requests[0][0], {'confirm': True})
        self.assertFalse(self.game['enabled'])
        self.assertNotIn('synthetic-local-config', self.page.content())
        self.assertEqual(self.page_errors, [])

    def test_start_and_stop_use_selected_available_channels_and_session(self):
        self.open_games()
        expect(self.page.locator('#game-channels input[value="1"]')).to_be_checked()
        expect(self.page.locator('#game-channels input[value="2"]')).to_be_disabled()
        self.page.locator('#game-brightness').fill('40')
        self.page.locator('#game-start').click()
        expect(self.page.locator('#game-stop')).to_be_enabled()
        body, headers = self.game_requests[0]
        self.assertEqual(body, dict(action='start', channels=[1], brightness=102, confirm=True))
        self.assertEqual(headers.get('x-light-usb-session'), browser_fixture.USB_SESSION)
        self.page.locator('#game-stop').click()
        expect(self.page.locator('#game-status')).to_contain_text('вимкнено')
        self.assertEqual(self.game_requests[-1][0]['action'], 'stop')
        self.assertEqual(self.page_errors, [])

    def test_stale_or_menu_status_does_not_start_itself_and_layout_fits(self):
        self.game.update(enabled=True, listening=True, age_seconds=6)
        self.open_games()
        expect(self.page.locator('#game-status')).to_contain_text('застаріли')
        self.game.update(age_seconds=.1)
        self.page.evaluate('readState()')
        expect(self.page.locator('#game-status')).to_contain_text('Меню')
        for width in (360, 1440):
            self.page.set_viewport_size({'width': width, 'height': 900})
            self.assert_page_fits()
        self.assertEqual(self.game_requests, [])
        self.assertEqual(self.page_errors, [])

    def test_disconnected_or_unpaired_lan_cannot_start_game(self):
        self.state.update(connected=False, port=None, session=None)
        self.state['lan'] = dict(connected=True, session='2' * 32, authenticated=False, advanced=True, reserved=True,
                                 candidates=[], searching=False, stream_channels=[1], capabilities={},
                                 channels=deepcopy(self.state['channels']),
                                 identity=dict(ip='192.0.2.10', device_id='aabbccddeeff', port=8766,
                                               target='FANARGB-OTA-V1:ESP32C6-LIGHT-CDC'))
        self.open_games()
        expect(self.page.locator('#game-start')).to_be_disabled()
        self.assertEqual(self.game_requests, [])
        self.state['lan']['authenticated'] = True
        self.page.evaluate('readState()')
        expect(self.page.locator('#game-start')).to_be_enabled()
        self.assertEqual(self.page_errors, [])
