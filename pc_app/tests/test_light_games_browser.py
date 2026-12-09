"""The real Light page keeps game integration opt-in and transport scoped."""
from copy import deepcopy
import unittest
from urllib.parse import urlsplit

from pc_app.tests import test_light_browser as browser_fixture
from pc_app.light.game_protocols import catalog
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
                self.game.update({key: value[key] for key in ('game', 'port') if key in value})
                route.fulfill(json={'ok': True, 'games': self.game})
            else:
                route.fulfill(json=self.game)
            return
        if path == '/api/games/config':
            self.game_requests.append((request.post_data_json, request.headers))
            game = request.post_data_json.get('game', 'cs2')
            filename = ('gamestate_integration_fanargb_light.cfg' if game == 'cs2' else
                        'gamestate_integration_fanargb_light_dota2.cfg' if game == 'dota2' else f'fanargb_light_{game}_setup.txt')
            route.fulfill(json={'filename': filename, 'text': 'synthetic-local-config'})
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

    def test_real_catalog_defaults_to_dota_and_exports_selected_udp_port_without_start(self):
        self.game['catalog'] = catalog()
        self.open_games()
        expect(self.page.locator('#game-select')).to_have_value('dota2')
        self.assertEqual(self.page.locator('#game-select option').count(), 9)
        self.page.locator('#game-select').select_option('forza')
        expect(self.page.locator('#game-port')).to_have_value('20055')
        self.page.locator('#game-port').fill('24567')
        self.page.locator('#light-game-integration summary').click()
        expect(self.page.locator('#game-setup-text')).to_contain_text('Data Out')
        expect(self.page.locator('#game-titles')).to_contain_text('Forza Horizon 6')
        expect(self.page.locator('#game-endpoint')).to_contain_text('127.0.0.1:24567')
        with self.page.expect_download() as captured:
            self.page.locator('#game-config-export').click()
        self.assertEqual(captured.value.suggested_filename, 'fanargb_light_forza_setup.txt')
        self.assertEqual(self.game_requests[0][0], {'game': 'forza', 'port': 24567, 'confirm': True})
        self.assertFalse(self.game['enabled'])
        self.assertNotIn('synthetic-local-config', self.page.content())
        self.assertEqual(self.page_errors, [])

    def test_selected_game_version_and_custom_port_require_an_explicit_session_action(self):
        self.game['catalog'] = catalog()
        self.open_games()
        self.page.locator('#game-select').select_option('f1_26')
        self.page.locator('#game-port').fill('24568')
        self.assertEqual(self.game_requests, [])
        self.page.locator('#game-start').click()
        expect(self.page.locator('#game-stop')).to_be_enabled()
        body, headers = self.game_requests[0]
        self.assertEqual(body['game'], 'f1_26')
        self.assertEqual(body['port'], 24568)
        self.assertEqual(headers.get('x-light-usb-session'), browser_fixture.USB_SESSION)
        self.page.locator('#game-select').select_option('beamng')
        expect(self.page.locator('#game-port')).to_have_value('4444')
        self.assertEqual(len(self.game_requests), 1)
        self.page.locator('#game-stop').click()
        expect(self.page.locator('#game-status')).to_contain_text('вимкнено')
        self.assertEqual(self.game_requests[-1][0]['game'], 'f1_26')
        self.assertEqual(self.game_requests[-1][0]['port'], 24568)
        self.assertEqual(self.page_errors, [])

    def test_invalid_port_diagnostics_and_new_catalog_fit_small_screen(self):
        self.game.update(catalog=catalog(), received=12, rejected=3, ignored=4,
                         last_rejection='Unsupported F1 format, packet version, or session.')
        self.open_games()
        self.page.locator('#game-select').select_option('forza')
        for value in ('0', '5300', '65536', '1.5'):
            self.page.locator('#game-port').fill(value)
            expect(self.page.locator('#game-start')).to_be_disabled()
            expect(self.page.locator('#game-config-export')).to_be_disabled()
        self.page.locator('#game-port').fill('20055')
        expect(self.page.locator('#game-start')).to_be_enabled()
        expect(self.page.locator('#game-diagnostics')).to_contain_text('відхилено: 3')
        self.page.locator('#light-game-integration summary').click()
        for width in (360, 1440):
            self.page.set_viewport_size({'width': width, 'height': 900})
            self.assert_page_fits()
        self.assertEqual(self.game_requests, [])
        self.assertEqual(self.page_errors, [])
