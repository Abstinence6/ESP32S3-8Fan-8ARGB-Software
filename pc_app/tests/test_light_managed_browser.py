"""New Temperature/presence controls on the shipped page, USB and paired LAN."""
from copy import deepcopy
import unittest
from urllib.parse import urlsplit
from playwright.sync_api import expect

from pc_app.tests import test_light_browser as fixture

LAN_SESSION = '2' * 32
POLICY = dict(enabled=True, timeout_ms=30000, startup='standalone', host_events=True, restore_stream=True)


class ManagedBrowserTest(unittest.TestCase):
    setUpClass = classmethod(fixture.LightBrowserSmoke.setUpClass.__func__)
    respond_to_wifi = fixture.LightBrowserSmoke.respond_to_wifi
    respond_to_post = fixture.LightBrowserSmoke.respond_to_post
    assert_page_fits = fixture.LightBrowserSmoke.assert_page_fits

    def setUp(self):
        fixture.LightBrowserSmoke.setUp(self)
        self.inputs = dict(slots=[''] * 8, sensors=[
            dict(id='temp:nwinfo/cpu', name='CPU Package', value=42.5, unit='°C'),
            dict(id='load:nwinfo/cpu', name='CPU Load', value=25, unit='%')],
            consent=False, capturing=False, error='')
        self.policy = POLICY.copy()
        self.feature_requests = []
        self.pairing = dict(supported=True, paired=False, remembered=False, key_id=None)
        self.scene = None

    def use_lan(self):
        channels = [dict(channel=i, available=i == 1, count=30 if i == 1 else 0, color='#010203',
                         brightness=64, effect='solid' if i == 1 else 'off', on=i == 1) for i in range(1, 9)]
        self.state.update(connected=False, port=None, session=None, channels=[])
        self.state['lan'] = dict(reserved=True, connecting=False, searching=False, search_error=None,
            candidates=[], error=None, identity=dict(ip='192.168.1.44', device_id='02a1b203dcfe',
            target='FANARGB-OTA-V1:ESP32C6-LIGHT-CDC'), remembered_identity=None,
            session=LAN_SESSION, channels=channels, advanced=True, authenticated=True,
            secure_supported=True, paired=True, stream_channels=[])

    def route(self, route):
        request = route.request
        path = urlsplit(request.url).path
        if request.method == 'POST' and path in ('/api/lighting/inputs', '/api/pc/presence/read',
                '/api/pc/presence/set', '/api/pairing/read', '/api/pairing/install'):
            body = request.post_data_json
            self.feature_requests.append((path, deepcopy(body), request.headers))
            if path == '/api/lighting/inputs':
                if body['action'] == 'slot':
                    self.inputs['slots'][body['value']['slot'] - 1] = body['value']['source']
                route.fulfill(json=dict(ok=True, result=self.inputs))
            elif path.startswith('/api/pc/presence/'):
                if path.endswith('/set'):
                    self.policy = body['policy']
                route.fulfill(json=dict(supported=True, policy=self.policy))
            else:
                if path.endswith('/install'):
                    self.pairing.update(paired=True, remembered=True, key_id='1234567890abcdef')
                route.fulfill(json=self.pairing)
            return
        if request.method == 'POST' and path in ('/api/lighting', '/api/lan/lighting'):
            body = request.post_data_json
            action, value = body['action'], body['value']
            if action == 'reactive_set':
                self.feature_requests.append((path, deepcopy(body), request.headers))
                self.scene = value['scene']
                route.fulfill(json=dict(ok=True, result=dict(channel=value['channel'], scene=self.scene,
                    boot=False, saved=False, active=True, fresh=True, value=425)))
                return
            if path == '/api/lan/lighting':
                if action == 'channel_get':
                    route.fulfill(json=dict(ok=True, result=dict(channel=value['channel'], count=30,
                                                               reverse=False, brightness=64, budget_ma=2000)))
                elif action == 'network':
                    route.fulfill(json=dict(ok=True, result=dict(enabled=True, connected=True, ip='192.168.1.44')))
                else:
                    route.fulfill(status=409, json={'error': 'Unavailable fixture scene.'})
                return
        if request.method == 'POST' and path == '/api/lan/gpio':
            route.fulfill(json=dict(ok=True, result=dict(supported=False)))
            return
        return fixture.LightBrowserSmoke.route(self, route)

    def open_temperature(self):
        self.page.goto(fixture.ORIGIN)
        self.page.get_by_label('Ефект', exact=True).select_option('temperature')
        expect(self.page.locator('#case-temperature-controls')).to_be_visible()
        expect(self.page.locator('#case-apply-effect')).to_be_disabled()
        self.page.locator('#case-reactive-refresh').click()
        expect(self.page.locator('#case-reactive-source option')).to_have_count(2)
        self.page.locator('#case-reactive-source').select_option('temp:nwinfo/cpu')
        self.page.locator('#case-reactive-bind').click()
        expect(self.page.locator('#case-apply-effect')).to_be_enabled()

    def test_temperature_uses_explicit_celsius_source_and_tenths_over_usb(self):
        self.open_temperature()
        self.page.locator('#case-temperature-low').fill('30.5')
        self.page.locator('#case-temperature-high').fill('88.2')
        self.page.locator('#case-apply-effect').click()
        self.page.wait_for_function("sceneReadbacks.has('reactive:1')")
        self.assertEqual({key: self.scene[key] for key in ('source', 'style', 'pattern', 'low', 'high', 'fallback')},
                         dict(source=25, style=1, pattern=1, low=305, high=882, fallback=0))
        request = next(row for row in self.feature_requests if row[1].get('action') == 'reactive_set')
        self.assertEqual(request[2]['x-light-usb-session'], fixture.USB_SESSION)
        self.assertNotIn('x-light-lan-session', request[2])
        self.assertFalse(any(row[0] == '/api/pc/presence/set' for row in self.feature_requests))
        self.assertEqual(self.page_errors, [])

    def test_temperature_and_inputs_use_current_authenticated_lan_session(self):
        self.use_lan()
        self.open_temperature()
        self.page.locator('#case-apply-effect').click()
        self.page.wait_for_function("sceneReadbacks.has('reactive:1')")
        writes = [row for row in self.feature_requests if row[1].get('action') == 'reactive_set']
        self.assertEqual(writes[0][0], '/api/lan/lighting')
        self.assertEqual(writes[0][1]['session'], LAN_SESSION)
        feeds = [row for row in self.feature_requests if row[0] == '/api/lighting/inputs']
        self.assertTrue(feeds)
        self.assertTrue(all(row[2].get('x-light-lan-session') == LAN_SESSION for row in feeds))
        self.assertTrue(all('x-light-usb-session' not in row[2] for row in feeds))
        self.state['lan']['session'] = '3' * 32
        self.page.evaluate('readState()')
        expect(self.page.locator('#case-apply-effect')).to_be_disabled()
        self.assertEqual(len([row for row in self.feature_requests if row[1].get('action') == 'reactive_set']), 1)
        self.assertEqual(self.page_errors, [])

    def test_wrong_unit_and_invalid_temperature_range_never_apply(self):
        self.inputs['slots'][0] = 'load:nwinfo/cpu'
        self.page.goto(fixture.ORIGIN)
        self.page.get_by_label('Ефект', exact=True).select_option('temperature')
        self.page.locator('#case-reactive-refresh').click()
        expect(self.page.locator('#case-apply-effect')).to_be_disabled()
        self.page.locator('#case-reactive-source').select_option('temp:nwinfo/cpu')
        self.page.locator('#case-reactive-bind').click()
        expect(self.page.locator('#case-apply-effect')).to_be_enabled()
        self.page.locator('#case-temperature-low').fill('90')
        self.page.locator('#case-temperature-high').fill('30')
        self.page.locator('#case-apply-effect').click()
        expect(self.page.locator('#case-effect-note')).to_contain_text('мінімум')
        self.assertIsNone(self.scene)
        self.assertEqual(self.page_errors, [])

    def test_live_frame_din_calibration_and_real_counts_override_draft(self):
        self.state.update(led_frame=True)
        frame = dict(calibration=1, channels=[dict(ring=34, rgb='404040' + '000000' * 39)] +
                     [dict(ring=0, rgb='') for _ in range(7)])
        requests = []
        def reply(route):
            requests.append(route.request.headers)
            route.fulfill(json=frame)
        self.page.route('**/api/lighting/frame', reply)
        self.page.goto(fixture.ORIGIN)
        dots = self.page.locator('#case-ring .preview-leds circle')
        expect(dots).to_have_count(40)
        expect(dots.first).to_have_attribute('fill', '#404040')
        expect(dots.last).to_have_attribute('fill', '#000000')
        expect(self.page.locator('#case-calibrate')).to_have_text('Зупинити калібрування LED')
        self.assertEqual(self.page.evaluate('case3DViewer.colors[1][0]'), [64/255]*3)
        self.assertEqual(self.page.evaluate('case3DViewer.scene.zones[0].ledCounts'), dict(ring=34,hub=6))
        fixture.LightBrowserSmoke.open_geometry(self)
        self.page.get_by_label('Тип ARGB', exact=True).select_option('strip')
        expect(dots).to_have_count(40)
        frame.update(calibration=0)
        frame['channels'][0]['rgb'] = '000000' * 39 + 'ab1729'
        expect(dots.last).to_have_attribute('fill', '#ab1729')
        expect(dots.last).to_have_attribute('fill-opacity', '1')
        expect(self.page.locator('#case-calibrate')).to_have_text('Калібрування LED')
        self.assertEqual(self.page.evaluate('case3DViewer.colors[1][39]'), [171/255,23/255,41/255])
        self.assertTrue(all(h.get('x-light-usb-session') == fixture.USB_SESSION for h in requests))
        self.page.get_by_role('button', name='Налаштування', exact=True).click()
        self.page.wait_for_function('!frameTimer && !frameRead')
        self.assertIsNone(self.page.evaluate('liveOutput()'))
        self.assertEqual(self.page_errors, [])

    def test_live_lan_rejects_bad_frame_and_recovers(self):
        self.use_lan()
        self.state['lan'].update(led_frame=True)
        requests = []
        def reply(route):
            requests.append(route.request.headers)
            route.fulfill(json=dict(calibration=0, channels=[] if len(requests)==1 else
                         [dict(ring=1, rgb='123456') for _ in range(8)]))
        self.page.route('**/api/lighting/frame', reply)
        self.page.goto(fixture.ORIGIN)
        expect(self.page.locator('#case-ring .preview-leds circle').first).to_have_attribute('fill', '#123456')
        self.assertTrue(all(h.get('x-light-lan-session') == LAN_SESSION for h in requests))
        self.assertGreaterEqual(len(requests), 2)
        self.assertEqual(self.page_errors, [])

    def open_gpio(self):
        self.page.goto(fixture.ORIGIN)
        self.page.get_by_role('button', name='Налаштування', exact=True).click()
        self.page.get_by_role('button', name='GPIO', exact=True).click()
        expect(self.page.locator('#light-pairing')).to_be_visible()
        expect(self.page.locator('#light-presence')).to_be_hidden()

    def test_policy_lan_read_then_explicit_verified_save_and_no_usb_pairing(self):
        self.use_lan()
        self.page.goto(fixture.ORIGIN)
        self.assertEqual(self.feature_requests, [])
        expect(self.page.locator('#pairing-read')).to_be_disabled()
        expect(self.page.locator('#light-presence')).to_be_hidden()
        self.page.get_by_role('button', name='Налаштування', exact=True).click()
        self.page.get_by_role('button', name='Присутність ПК', exact=True).click()
        expect(self.page.locator('#presence-source')).to_be_disabled()
        expect(self.page.locator('#presence-form')).to_be_visible()
        self.page.locator('#presence-timeout').fill('7')
        self.page.locator('#presence-startup').select_option('wait')
        self.page.locator('#presence-restore').uncheck()
        self.page.locator('#presence-save').click()
        expect(self.page.locator('#presence-status')).to_contain_text('підтверджено')
        self.assertEqual(self.policy, dict(POLICY, timeout_ms=7000, startup='wait', restore_stream=False))
        self.assertEqual([row[0] for row in self.feature_requests], ['/api/pc/presence/read', '/api/pc/presence/set'])
        self.assertTrue(all(row[2].get('x-light-lan-session') == LAN_SESSION for row in self.feature_requests))
        for width in (360, 1440):
            self.page.set_viewport_size(dict(width=width, height=900))
            self.assert_page_fits()
        self.assertEqual(self.page_errors, [])

    def test_usb_presence_reads_on_open_and_never_saves_without_explicit_action(self):
        self.policy.update(source='light', ip='')
        self.page.goto(fixture.ORIGIN)
        expect(self.page.locator('#light-presence')).to_be_hidden()
        self.page.get_by_role('button', name='Налаштування', exact=True).click()
        self.page.get_by_role('button', name='Присутність ПК', exact=True).click()
        expect(self.page.locator('#presence-source')).to_be_enabled()
        expect(self.page.locator('#presence-status')).to_contain_text('підтверджено')
        self.page.locator('#presence-source').select_option('usb_or_ping')
        expect(self.page.locator('#presence-ip')).to_be_visible()
        self.page.locator('#presence-ip').fill('8.8.8.8')
        self.page.locator('#presence-save').click()
        expect(self.page.locator('#presence-error')).to_be_visible()
        self.page.locator('#presence-ip').fill('192.168.1.42')
        self.page.evaluate('readState()')
        expect(self.page.locator('#presence-ip')).to_have_value('192.168.1.42')
        self.assertEqual([r[0] for r in self.feature_requests], ['/api/pc/presence/read'])
        self.page.locator('#presence-save').click()
        expect(self.page.locator('#presence-status')).to_contain_text('підтверджено')
        self.assertEqual(self.policy, dict(POLICY, source='usb_or_ping', ip='192.168.1.42'))
        self.assertEqual(self.feature_requests[-1][2]['x-light-usb-session'], fixture.USB_SESSION)
        self.policy.update(source='usb', ip='')
        self.state['session'] = '4' * 32
        self.page.evaluate('readState().then(() => readAutomatically())')
        expect(self.page.locator('#presence-source')).to_have_value('usb')
        expect(self.page.locator('#presence-ip')).to_be_hidden()
        self.assertEqual([r[0] for r in self.feature_requests],
                         ['/api/pc/presence/read', '/api/pc/presence/set', '/api/pc/presence/read'])
        self.assertEqual(self.page_errors, [])

    def test_pairing_install_requires_usb_read_and_explicit_confirmation(self):
        self.open_gpio()
        expect(self.page.locator('#pairing-install')).to_be_disabled()
        self.page.locator('#pairing-read').click()
        expect(self.page.locator('#pairing-install')).to_be_enabled()
        self.page.once('dialog', lambda dialog: dialog.dismiss())
        self.page.locator('#pairing-install').click()
        self.assertEqual(len(self.feature_requests), 1)
        self.page.once('dialog', lambda dialog: dialog.accept())
        self.page.locator('#pairing-install').click()
        expect(self.page.locator('#pairing-status')).to_contain_text('Цей ПК сполучено')
        self.assertEqual(self.feature_requests[-1][1], dict(confirm=True))
        self.assertEqual(self.feature_requests[-1][2]['x-light-usb-session'], fixture.USB_SESSION)
        expect(self.page.locator('#pairing-install')).to_be_disabled()
        self.assertEqual(self.page_errors, [])
