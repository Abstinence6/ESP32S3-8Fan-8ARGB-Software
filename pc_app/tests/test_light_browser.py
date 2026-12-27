"""Light Chromium smoke tests; API and serial fixtures never touch hardware.

Run with Playwright and its Chromium installed:
    python -m unittest pc_app.tests.test_light_browser -v
"""
import json
import re
import unittest
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

try:
    from playwright.sync_api import expect, sync_playwright  # pyright: ignore[reportMissingImports]
except ImportError as exc:
    raise unittest.SkipTest('Playwright is required for the browser smoke tests') from exc


STATIC = Path(__file__).resolve().parents[1] / "light" / "static"
ORIGIN = "http://light.test"
USB_SESSION = "1" * 32
WIFI: dict[str, str | bool | None] = dict(
    ssid="Fixture", enabled=True, password_set=True, connected=True, ip="192.168.1.44")
ASSETS = {"/": ("index.html", "text/html"),
          "/app.css": ("app.css", "text/css"),
          "/app.js": ("app.js", "text/javascript"),
          "/case-3d.js": ("case-3d.js", "text/javascript"),
          "/case-3d.css": ("case-3d.css", "text/css"),
          "/presence.js": ("presence.js", "text/javascript"),
          "/spatial3d.js": ("spatial3d.js", "text/javascript"),
          "/fanargb-light.png": ("fanargb-light.png", "image/png"),
          "/favicon.ico": ("favicon.ico", "image/vnd.microsoft.icon")}


class LightBrowserSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        playwright = cls.enterClassContext(sync_playwright())
        cls.browser = playwright.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.state = {
            "connected": True, "port": "COM7", "error": None, "session": USB_SESSION,
            "ports": [{"device": "COM7", "label": "ESP32"}],
            "channels": [
                {"channel": 1, "available": True, "color": None,
                 "brightness": 0, "effect": None, "on": None},
                {"channel": 2, "available": False, "color": None,
                 "brightness": None, "effect": None, "on": None},
            ],
            "sensors": [{"name": "CPU · Package", "value": 42.5, "unit": "°C"},
                        {"name": "GPU · Hotspot", "value": None, "unit": "°C"}],
        }
        self.posts, self.unexpected, self.page_errors = [], [], []
        self.state_unavailable = False
        self.wifi_reads = []
        self.wifi = WIFI.copy()
        self.esp_layout = dict(supported=False, writable=False, reason='Не підтримується.')
        self.gpio_readback = dict(supported=False)
        self.context = self.browser.new_context(viewport={"width": 360, "height": 780})
        self.addCleanup(self.context.close)
        self.context.route("**/*", self.route)
        self.page = self.context.new_page()
        self.page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        self.page.set_default_timeout(2500)

    def test_3d_case_uses_real_geometry_and_fits_without_device_writes(self):
        self.page.goto(ORIGIN)
        self.page.get_by_label('Ракурс корпусу').select_option('iso')
        canvas = self.page.get_by_role('application', name='Тривимірний корпус')
        self.page.wait_for_function('case3DViewer?.ready && case3DViewer.geometry.solid.length > 0')
        self.assertTrue(self.page.evaluate('case3DViewer.geometry.solid.every(Number.isFinite)'))
        expect(self.page.locator('#case-3d-labels button[data-component=false]')).to_have_count(8)
        expect(self.page.locator('#case-drawing')).to_be_hidden()
        for viewport in ({'width': 360, 'height': 780}, {'width': 1440, 'height': 900}):
            self.page.set_viewport_size(viewport)
            expect(canvas).to_be_visible()
            self.assert_page_fits()
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_case_camera_views_keep_geometry_and_device_state_unchanged(self):
        self.page.goto(ORIGIN)
        self.page.wait_for_function('case3DViewer?.ready')
        geometry = self.page.evaluate('JSON.stringify(draft.geometry)')
        expected = ['iso', 'left', 'right', 'front', 'back', 'top', 'bottom', 'free']
        self.assertEqual(self.page.locator('#case-view option').evaluate_all('(nodes) => nodes.map(n => n.value)'), expected)
        for view in expected[:-1]:
            self.page.get_by_label('Ракурс корпусу').select_option(view)
            expect(self.page.locator('#case-view')).to_have_value(view)
            self.assertEqual(self.page.evaluate('JSON.stringify(draft.geometry)'), geometry)
            self.assertTrue(self.page.evaluate('case3DViewer.ready && case3DViewer.geometry.solid.length > 0'))
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def route(self, route):
        request = route.request
        url = urlsplit(request.url)
        if f"{url.scheme}://{url.netloc}" == ORIGIN:
            if request.method == "GET" and url.path in ASSETS:
                name, content_type = ASSETS[url.path]
                path = STATIC / name
                if path.is_file():
                    route.fulfill(path=path, content_type=f"{content_type}; charset=utf-8")
                else:
                    route.fulfill(status=404, body=f"Missing static asset: {name}")
                return
            if request.method == "GET" and url.path == "/api/state":
                if self.state_unavailable:
                    route.fulfill(status=503, json={"error": "Fixture state unavailable"})
                else:
                    route.fulfill(json=self.state)
                return
            if request.method == "GET" and url.path == "/api/layout" and self.esp_layout is not None:
                route.fulfill(json=self.esp_layout)
                return
            if request.method == "GET" and url.path == "/api/gpio" and self.gpio_readback is not None:
                route.fulfill(json=self.gpio_readback)
                return
            if request.method == "GET" and url.path in ("/api/firmware/version", "/api/firmware/compatibility", "/api/lighting/diagnostics"):
                route.fulfill(status=409, json={"error": "Не підтримується."})
                return
            if request.method == "POST" and url.path == "/api/mqtt/read":
                route.fulfill(status=409, json={"error": "Не підтримується."})
                return
            if request.method == "POST" and url.path == "/api/lighting":
                payload = request.post_data_json
                if payload.get("action") == "channel_get":
                    channel = payload['value']['channel']
                    live = next((row for row in self.state['channels'] if row['channel'] == channel), {})
                    if live.get('available'):
                        route.fulfill(json={'ok': True, 'result': dict(channel=channel, count=live.get('count', 30),
                            reverse=False, brightness=live.get('brightness') or 0, budget_ma=2000)})
                    else:
                        route.fulfill(status=409, json={"error": "Канал недоступний."})
                    return
                if payload.get("action") == "group_get":
                    route.fulfill(status=409, json={"error": "Не підтримується."})
                    return
            if request.method == "POST" and url.path == "/api/wifi/read":
                self.wifi_reads.append(json.loads(request.post_data))
                self.respond_to_wifi(route)
                return
            if request.method == "POST":
                self.posts.append((url.path, json.loads(request.post_data)))
                self.respond_to_post(route, url.path, self.posts[-1][1])
                return
        self.unexpected.append((request.method, request.url))
        route.abort()

    def respond_to_post(self, route, path, payload):
        route.fulfill(status=500, json={"error": "Неочікувана дія в тесті"})

    def respond_to_wifi(self, route):
        route.fulfill(json=self.wifi)

    def assert_page_fits(self):
        size = self.page.evaluate('({page: document.documentElement.scrollWidth, viewport: innerWidth})')
        if size['page'] > size['viewport']:
            overflow = self.page.evaluate('''() => [...document.querySelectorAll('body *')]
                .filter(node => node.getClientRects().length && node.getBoundingClientRect().right > innerWidth)
                .slice(0, 25).map(node => ({tag: node.tagName, id: node.id, classes: node.getAttribute('class'),
                    width: node.getBoundingClientRect().width, right: node.getBoundingClientRect().right,
                    minWidth: getComputedStyle(node).minWidth, overflowX: getComputedStyle(node).overflowX}))''')
            self.fail(f'Page overflow: {size}; elements: {json.dumps(overflow, ensure_ascii=False)}')

    def open_geometry(self):
        details = self.page.locator('#case-zone-inspector .placement-details')
        if details.get_attribute('open') is None:
            details.locator('summary').click()

    def select_zone(self, channel):
        self.page.get_by_role('navigation', name='Light', exact=True).get_by_role('button', name='Підсвітка', exact=True).click()
        self.page.get_by_label('Зона макета').select_option(str(channel))
        self.page.get_by_role('radio', name='Ця зона').check()

    def open(self):
        self.page.goto(ORIGIN)
        self.page.get_by_role("button", name="Канали ARGB", exact=True).click()
        expect(self.page.get_by_role("heading", name="ARGB", exact=True)).to_be_visible()

    def test_merged_controller_navigation_over_production_loopback(self):
        from pc_app.light.transport import LightSerial

        writes = []
        self.page.on('request', lambda request: writes.append(request.url) if request.method != 'GET' else None)
        self.serve_loopback(LightSerial(lambda: [], self.fail), lambda: (self.state['sensors'], None))
        sidebar = self.page.get_by_role('navigation', name='Light', exact=True)
        controller = sidebar.get_by_role('button', name='Налаштування', exact=True)
        sensors = sidebar.get_by_role('button', name='Датчики', exact=True)
        tabs = self.page.get_by_role('navigation', name='Налаштування', exact=True).get_by_role('button')
        panes = self.page.locator('#controller-workspace > section:visible')
        labels = ['Windows', 'Wi-Fi / LAN', 'MQTT / HA', 'GPIO', 'Присутність ПК', 'Прошивка', 'Графіки', 'Консоль']
        expect(sidebar.get_by_role('button')).to_have_text(
            ['Підсвітка', 'OpenRGB / мережа', 'Канали ARGB', 'Датчики', 'Налаштування'])
        for viewport in ({'width': 1440, 'height': 1000}, {'width': 390, 'height': 844}):
            with self.subTest(viewport=viewport):
                self.page.set_viewport_size(viewport)
                sidebar.get_by_role('button', name='Підсвітка', exact=True).click()
                expect(self.page.locator('#case-3d')).to_be_visible()
                controller.click()
                expect(panes).to_have_attribute('id', 'settings-windows')
                expect(tabs).to_have_text(labels)
                for tab in tabs.all():
                    tab.click()
                    expect(tabs.and_(self.page.locator('[aria-pressed=true]'))).to_have_count(1)
                    expect(tab).to_have_attribute('aria-pressed', 'true')
                    expect(panes).to_have_attribute('id', tab.get_attribute('aria-controls'))
                    self.assert_page_fits()
                self.page.get_by_role('button', name='Графіки', exact=True).click()
                expect(self.page.locator('#sensor-graph-value')).to_have_text('42,5 °C')
                sensors.click()
                expect(self.page.locator('#sensors')).to_be_visible()
                expect(panes).to_have_count(0)
                expect(sidebar.locator('[aria-pressed=true]')).to_have_count(1)
                expect(sensors).to_have_attribute('aria-pressed', 'true')
                controller.click()
                expect(panes).to_have_attribute('id', 'settings-graphs')
                expect(sidebar.locator('[aria-pressed=true]')).to_have_count(1)
                tabs.first.click()
        tabs.last.click()
        network = sidebar.get_by_role('button', name='OpenRGB / мережа', exact=True)
        network.click()
        expect(self.page.locator('#lighting-network')).to_be_visible()
        expect(panes).to_have_count(0)
        expect(network).to_have_attribute('aria-pressed', 'true')
        expect(sidebar.locator('[aria-pressed=true]')).to_have_count(1)
        self.page.get_by_role('button', name='Налаштування мережі', exact=True).click()
        expect(controller).to_have_attribute('aria-pressed', 'true')
        expect(network).to_have_attribute('aria-pressed', 'false')
        expect(sidebar.locator('[aria-pressed=true]')).to_have_count(1)
        expect(self.page.locator('#settings-wifi')).to_be_focused()
        expect(panes).to_have_attribute('id', 'settings-network')
        expect(self.page.locator('.switcher')).to_have_count(0)
        self.assertEqual(writes, [])
        self.assertEqual(self.page_errors, [])

    def test_unified_navigation_is_left_on_desktop_and_above_narrow_content(self):
        self.page.goto(ORIGIN)
        nav = self.page.get_by_role('navigation', name='Light', exact=True)
        expect(nav.get_by_role('button')).to_have_text(
            ['Підсвітка', 'OpenRGB / мережа', 'Канали ARGB', 'Датчики', 'Налаштування'])
        expect(self.page.get_by_role('navigation', name='Робоча область підсвітки', exact=True)).to_have_count(0)
        panels = self.page.locator(
            '#lighting-control:visible, #lighting-network:visible, #lighting-channels:visible, '
            '#sensors-workspace:visible, #controller-workspace:visible')
        for width in (320, 390, 833, 1000, 1280, 1440):
            with self.subTest(width=width):
                self.page.set_viewport_size({'width': width, 'height': 900})
                for tab in nav.get_by_role('button').all():
                    tab.click()
                    panel = self.page.locator('#' + tab.get_attribute('aria-controls'))
                    expect(panel).to_be_visible()
                    expect(tab).to_have_attribute('aria-pressed', 'true')
                    expect(nav.locator('[aria-pressed=true]')).to_have_count(1)
                    expect(panels).to_have_count(1)
                    nav_box, panel_box = nav.bounding_box(), panel.bounding_box()
                    self.assertIsNotNone(nav_box)
                    self.assertIsNotNone(panel_box)
                    if width > 800:
                        self.assertLessEqual(nav_box['x'] + nav_box['width'], panel_box['x'])
                    else:
                        self.assertLessEqual(nav_box['y'] + nav_box['height'], panel_box['y'])
                    self.assert_page_fits()
                    if panel.get_attribute('id') == 'lighting-control':
                        drawing = self.page.locator('#case-3d').bounding_box()
                        self.assertGreaterEqual(drawing['width'], min(280, panel_box['width'] - 48))
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_permanent_map_preview_and_theme_are_local(self):
        with self.page.expect_response('**/api/state'):
            self.page.goto(ORIGIN)
        theme = self.page.get_by_role('button', name='Світла тема')
        expect(theme).to_have_attribute('aria-pressed', 'false')
        theme.click()
        expect(theme).to_have_attribute('aria-pressed', 'true')
        expect(self.page.locator('html')).to_have_css('color-scheme', 'light')
        self.page.reload()
        expect(theme).to_have_attribute('aria-pressed', 'true')
        expect(self.page.get_by_role('checkbox', name='Передперегляд ефекту')).to_have_count(0)
        dots = self.page.locator('#case-ring .preview-leds')
        expect(dots).not_to_have_count(0)
        color = dots.locator('circle').nth(1)
        opaque = color.get_attribute('fill-opacity')
        self.page.get_by_label('Ефект', exact=True).select_option('static')
        self.page.locator('#case-effect-color').fill('#abcdef')
        expect(dots.locator('circle').nth(1)).to_have_attribute('fill', '#abcdef')
        self.assertIsNotNone(opaque)
        self.page.get_by_label('Ракурс корпусу').select_option('iso')
        expect(dots.locator('circle').nth(1)).to_have_attribute('fill', '#abcdef')
        self.page.reload()
        expect(dots).not_to_have_count(0)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_device_summary_and_visible_pane_read_without_read_buttons(self):
        calls = []

        def auto(route):
            path = urlsplit(route.request.url).path
            calls.append(path)
            self.assertEqual(route.request.headers.get('x-light-usb-session'), USB_SESSION)
            data = {'/api/firmware/version': dict(version='13', serial='8', target='ESP32C6_LIGHT',
                                                  usb='CDC', release=7),
                    '/api/gpio': dict(supported=False)}
            route.fulfill(json=data[path])

        self.page.route('**/api/firmware/version', auto)
        self.page.route('**/api/gpio', auto)
        self.page.goto(ORIGIN)
        expect(self.page.locator('#firmware-version')).to_contain_text('Версія 13')
        self.assertEqual(calls, ['/api/firmware/version'])
        self.page.get_by_role('button', name='Налаштування', exact=True).click()
        self.page.get_by_role('button', name='GPIO', exact=True).click()
        expect(self.page.locator('#gpio-state')).to_contain_text('не підтримується')
        for selector in ('#case-read-esp', '#case-group-read', '#channel-device-read', '#lighting-network-read',
                         '#firmware-version-read', '#firmware-inspect', '#settings-mqtt-read', '#gpio-read',
                         '#settings-console-refresh', '#lighting-diagnostics-read'):
            expect(self.page.locator(selector)).to_have_count(0)
        self.assertEqual(calls, ['/api/firmware/version', '/api/gpio'])
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_channel_table_reads_visible_available_rows_once_and_preserves_drafts(self):
        self.state['channels'][1]['available'] = True
        reads, held = [], []

        def reply(route):
            payload = route.request.post_data_json
            self.assertEqual(payload['action'], 'channel_get')
            channel = payload['value']['channel']
            reads.append(channel)
            data = dict(channel=channel, count=30 if channel == 1 else 40, reverse=False, brightness=80, budget_ma=2000)
            if len(reads) == 1:
                held.append((route, data))
            else:
                route.fulfill(json=dict(ok=True, result=data))

        self.page.route('**/api/lighting', reply)
        with self.page.expect_request('**/api/lighting'):
            self.page.goto(ORIGIN)
        self.page.get_by_role('button', name='Канали ARGB', exact=True).click()
        table = self.page.get_by_role('table', name='Канали ARGB', exact=True)
        expect(table.locator('tbody tr')).to_have_count(8)
        count = table.get_by_label('ARGB 02 · Кількість LED')
        expect(count).to_be_disabled()
        self.assertEqual(reads, [1])
        route, data = held[0]
        route.fulfill(json=dict(ok=True, result=data))
        expect(count).to_have_value('40')
        count.fill('41')
        expect(table.get_by_label('ARGB 01 · Кількість LED')).to_have_value('30')
        expect(table.get_by_label('ARGB 08 · Кількість LED')).to_be_disabled()
        self.page.get_by_role('button', name='Налаштування', exact=True).click()
        self.page.get_by_role('button', name='Підсвітка', exact=True).click()
        self.page.get_by_role('button', name='Канали ARGB', exact=True).click()
        expect(count).to_have_value('41')
        expect(table.locator('tbody tr').nth(1)).to_contain_text('Є зміни')
        self.assertEqual(self.page.evaluate('channelDevices.get(2).count'), 40)
        self.assertEqual(reads, [1, 2])
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_channel_table_drops_late_row_and_device_draft_on_same_port_replacement(self):
        self.state['channels'][1]['available'] = True
        held = []
        replacement = '2' * 32

        def reply(route):
            request = route.request
            session = request.headers['x-light-usb-session']
            channel = request.post_data_json['value']['channel']
            row = dict(channel=channel, count=30 + channel if session == USB_SESSION else 50 + channel,
                       reverse=False, brightness=80, budget_ma=2000)
            data = dict(ok=True, result=row)
            if session == USB_SESSION and channel == 2:
                held.append((route, data))
            else:
                route.fulfill(json=data)

        self.page.route('**/api/lighting', reply)
        self.page.clock.install()
        self.open()
        table = self.page.get_by_role('table', name='Канали ARGB', exact=True)
        first = table.get_by_label('ARGB 01 · Кількість LED')
        second = table.get_by_label('ARGB 02 · Кількість LED')
        expect(first).to_have_value('31')
        first.fill('45')
        expect(second).to_be_disabled()
        self.state.update(session=replacement)
        with self.page.expect_response('**/api/state'):
            self.page.clock.fast_forward(2500)
        expect(first).to_have_value('')
        route, data = held[0]
        route.fulfill(json=data)
        expect(first).to_have_value('51')
        expect(second).to_have_value('52')
        expect(self.page.locator('#channel-save-all')).to_be_disabled()
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_92_and_100_mm_fans_are_selectable_and_survive_reload(self):
        self.state.update(connected=False, port=None, session=None)
        self.page.goto(ORIGIN)
        self.open_geometry()
        size = self.page.locator('#case-size')
        self.assertEqual(size.locator('option').evaluate_all('(nodes) => nodes.map(n => Number(n.value))'),
                         [80, 92, 100, 120, 140])
        for channel, diameter in ((1, 92), (2, 100)):
            self.page.locator('#case-channel').select_option(str(channel))
            size.select_option(str(diameter))
            expect(size).to_have_value(str(diameter))
            self.assertEqual(self.page.evaluate(f"caseObject({channel - 1}, 'fan').half"),
                             [diameter / 2, diameter / 2, 12.5])
        self.page.reload()
        self.open_geometry()
        self.assertEqual(self.page.evaluate('draft.sizes.slice(0, 2)'), [92, 100])
        for channel, diameter in ((1, 92), (2, 100)):
            self.page.locator('#case-channel').select_option(str(channel))
            expect(size).to_have_value(str(diameter))
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_disconnected_case_editor_recovers_browser_draft_without_device_writes(self):
        self.state.update(connected=False, port=None)
        self.page.goto(ORIGIN)
        expect(self.page.get_by_role("heading", name="Корпус")).to_be_visible()
        self.open_geometry()
        self.page.get_by_label("Кріплення", exact=True).select_option("front")
        expect(self.page.locator("#case-x")).to_be_disabled()
        self.page.get_by_label("Поворот LED, градуси", exact=True).fill("135")
        self.page.get_by_role("button", name="Контур корпусу", exact=True).click()
        self.page.get_by_label("Глибина X, мм").fill("430")
        self.page.get_by_role("button", name="Змінити розміри", exact=True).click()
        expect(self.page.get_by_text("430 × 205 × 325 мм", exact=False)).to_be_visible()
        self.page.reload()
        expect(self.page.get_by_label("Поворот LED, градуси", exact=True)).to_have_value("135")
        self.open_geometry()
        expect(self.page.get_by_label("Кріплення", exact=True)).to_have_value("front")
        expect(self.page.get_by_text("430 × 205 × 325 мм", exact=False)).to_be_visible()
        self.page.get_by_role("button", name="Попередній", exact=True).click()
        expect(self.page.get_by_text("391 × 205 × 325 мм", exact=False)).to_be_visible()
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_fan_led_split_persists_exact_preview_and_rejects_invalid_total(self):
        self.state.update(connected=False, port=None, session=None)
        self.page.goto(ORIGIN)
        self.open_geometry()
        ring, hub = self.page.locator('#case-led-ring'), self.page.locator('#case-led-hub')
        ring.fill('12')
        ring.press('Tab')
        hub.fill('6')
        hub.press('Tab')
        expect(self.page.locator('#case-led-total')).to_have_text('Разом: 18 LED')
        expect(self.page.locator('#case-ring .preview-leds circle')).to_have_count(18)
        self.assertEqual(self.page.evaluate('draft.geometry.fans[0].led_counts'), {'ring': 12, 'hub': 6})
        hub.fill('170')
        hub.press('Tab')
        expect(self.page.locator('#case-led-error')).to_have_text('Разом — максимум 170 LED')
        expect(self.page.locator('#case-led-save')).to_be_disabled()
        expect(self.page.locator('#case-ring .preview-leds circle')).to_have_count(18)
        self.page.reload()
        self.open_geometry()
        expect(ring).to_have_value('12')
        expect(hub).to_have_value('6')
        ring.fill('0')
        ring.press('Tab')
        expect(self.page.locator('#case-ring .preview-leds circle')).to_have_count(6)
        self.assertEqual(self.page.evaluate('case3DViewer.scene.zones[0].ledCounts'), {'ring': 0, 'hub': 6})
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_case_map_drag_keeps_mount_normal_and_group_order_is_local(self):
        self.page.set_viewport_size({"width": 1200, "height": 1000})
        self.page.goto(ORIGIN)
        self.page.get_by_label('Ракурс корпусу').select_option('top')
        self.open_geometry()
        point = self.page.locator('#case-3d-labels button').filter(has_text=re.compile(r'^01$')).bounding_box()
        self.assertIsNotNone(point)
        before = float(self.page.locator('#case-x').input_value())
        x, y = point['x'] + point['width'] / 2, point['y'] + point['height'] / 2
        self.page.mouse.move(x, y)
        self.page.mouse.down()
        self.page.mouse.move(x + 40, y + 30, steps=4)
        self.page.mouse.up()
        self.assertNotEqual(float(self.page.locator('#case-x').input_value()), before)
        expect(self.page.locator('#case-z')).to_have_value('312')
        self.page.get_by_role("button", name="+ Група", exact=True).click()
        expect(self.page.get_by_label("Шаблон групи", exact=True)).to_have_count(0)
        self.page.get_by_label("Схема · LED", exact=True).select_option("11")
        self.page.get_by_role("combobox", name="Ефект групи", exact=True).select_option("7")
        expect(self.page.get_by_label("Схема · LED", exact=True)).to_have_value("11")
        expect(self.page.get_by_role("combobox", name="Ефект групи", exact=True)).to_have_value("7")
        self.page.get_by_label("Назва групи").fill("Контур")
        self.page.get_by_label("Назва групи").press("Tab")
        for channel in ("1", "3"):
            self.page.get_by_label("Канал для групи").select_option(channel)
            self.page.locator('#case-add-member').click()
        self.page.get_by_role("button", name="Посунути ARGB 03 вгору").click()
        expect(self.page.locator("#case-order li").first).to_contain_text("ARGB 03")
        self.page.reload()
        self.page.get_by_role("button", name="Контур", exact=True).click()
        expect(self.page.locator("#case-order li").first).to_contain_text("ARGB 03")
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_case_grid_preferences_do_not_change_layout_or_effect_coordinates(self):
        self.page.goto(ORIGIN)
        initial = self.page.evaluate('JSON.stringify(draft)')
        grid = self.page.get_by_label('Крок сітки, мм')
        grid.select_option('20')
        self.page.get_by_label('Сітка', exact=True).uncheck()
        self.assertEqual(self.page.evaluate('JSON.stringify(draft)'), initial)
        self.page.reload()
        expect(grid).to_have_value('20')
        expect(self.page.get_by_label('Сітка', exact=True)).not_to_be_checked()
        self.assertEqual(self.page.evaluate('JSON.stringify(draft)'), initial)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_case_order_and_map_selection_are_local_with_group_open(self):
        self.page.set_viewport_size({'width': 1440, 'height': 1000})
        self.page.goto(ORIGIN)
        self.page.get_by_role('button', name='+ Група', exact=True).click()
        panel = self.page.locator('#case-group-panel')
        self.page.locator('#case-group-name').fill('Контур')
        self.page.locator('#case-group-name').press('Tab')
        self.page.get_by_role('button', name='+ Додати перший канал', exact=True).click()
        self.page.get_by_label('Канал для групи').select_option('3')
        self.page.get_by_role('button', name='+ Додати', exact=True).click()
        order = self.page.locator('#case-order li')
        expect(order.first).to_contain_text('ARGB 01')
        order.nth(1).press('Alt+ArrowUp')
        expect(order.first).to_contain_text('ARGB 03')
        order.first.drag_to(order.nth(1))
        expect(order.first).to_contain_text('ARGB 01')
        self.assertEqual(self.page.evaluate('case3DViewer.scene.route'), [1, 3])
        self.page.get_by_label('Показати маршрут LED').uncheck()
        self.assertEqual(self.page.evaluate('case3DViewer.scene.route'), [])
        expect(order).to_have_count(2)
        self.page.get_by_label('Зона макета').select_option('3')
        expect(panel).to_be_visible()
        expect(self.page.get_by_role('button', name='Контур', exact=True)).to_have_attribute('aria-pressed', 'true')
        expect(self.page.get_by_label('Зона макета')).to_have_value('3')
        self.page.get_by_role('button', name='Повернутись до каналу', exact=True).click()
        expect(panel).to_be_hidden()
        expect(self.page.locator('#case-effect-panel')).to_be_visible()
        self.page.get_by_role('button', name='Контур', exact=True).click()
        expect(order.first).to_contain_text('ARGB 01')
        self.assertEqual(self.page.evaluate('case3DViewer.scene.route'), [])
        self.page.get_by_label('Реверс вибраної зони').check()
        expect(order.nth(1).get_by_role('checkbox')).to_be_checked()
        order.nth(1).press('Delete')
        expect(order).to_have_count(1)
        self.page.get_by_role('button', name='Додати до групи', exact=True).click()
        expect(order.nth(1).get_by_role('checkbox')).not_to_be_checked()
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_strip_replaces_fan_in_all_views_and_switching_back_restores_it(self):
        self.page.goto(ORIGIN)
        self.open_geometry()
        fan_before = self.page.evaluate('structuredClone(draft.geometry.fans[0])')
        self.page.get_by_label('Тип ARGB', exact=True).select_option('strip')
        self.page.get_by_label('Довжина планки, мм', exact=True).fill('273')
        self.page.get_by_label('Довжина планки, мм', exact=True).press('Tab')
        expect(self.page.get_by_label('Довжина планки, мм', exact=True)).to_have_value('273')
        expect(self.page.locator('#case-fan-leds')).to_be_hidden()
        for view in ('iso', 'left', 'right', 'front', 'back', 'top', 'bottom'):
            self.page.get_by_label('Ракурс корпусу').select_option(view)
            self.assertEqual(self.page.evaluate('case3DViewer.scene.zones.find(z => z.id === 1).kind'), 'strip')
            self.assertEqual(self.page.evaluate('case3DViewer.scene.zones.find(z => z.id === 2).kind'), 'fan')
        self.page.get_by_label('Тип ARGB', exact=True).select_option('ring')
        expect(self.page.locator('#case-fan-leds')).to_be_visible()
        self.assertEqual(self.page.evaluate('case3DViewer.scene.zones.find(z => z.id === 1).kind'), 'fan')
        self.assertEqual(self.page.evaluate('draft.geometry.fans[0]'), fan_before)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_esp_layout_round_trip_preserves_local_airflow_and_requires_matching_readback(self):
        held = []
        self.page.route('**/api/layout', lambda route: held.append(route) if route.request.method == 'GET' and not held else route.fallback())
        with self.page.expect_request('**/api/layout'):
            self.page.goto(ORIGIN)
        self.open_geometry()
        self.page.get_by_label("Поворот LED, градуси", exact=True).fill("46")
        layout = self.page.evaluate("JSON.parse(localStorage.getItem('light.case.v1')).draft")
        self.esp_layout = dict(supported=True, writable=True, revision="a" * 64, layout=layout, reason=None)
        save = self.page.get_by_role("button", name="Зберегти в ESP", exact=True)
        expect(save).to_be_disabled()
        remote = json.loads(json.dumps(layout))
        remote['positions'][0][2] = 51
        self.esp_layout['layout'] = remote
        held[0].fulfill(json=self.esp_layout)
        expect(self.page.locator("#case-source")).to_contain_text("Є зміни")
        expect(self.page.get_by_label("Поворот LED, градуси", exact=True)).to_have_value("46")
        expect(self.page.locator('#case-use-esp')).to_be_visible()
        expect(save).to_be_disabled()  # The fresh baseline must not arm an unrelated browser draft.
        self.page.locator('#case-use-esp').click()
        expect(self.page.get_by_label("Поворот LED, градуси", exact=True)).to_have_value("51")
        self.open_geometry()
        self.page.get_by_label("Потік", exact=True).select_option("in")
        expect(save).to_be_disabled()
        self.open_geometry()
        self.page.get_by_label("Поворот LED, градуси", exact=True).fill("177")
        self.respond_to_post = lambda route, path, payload: route.fulfill(json=self.esp_layout)
        save.click()
        expect(self.page.get_by_role("alert")).to_contain_text("не підтвердив")
        self.assertEqual(self.posts, [("/api/layout", {"revision": "a" * 64, "layout": {"positions": [
            [400, 40, 177], *layout["positions"][1:]]}})])
        expect(self.page.get_by_label("Поворот LED, градуси", exact=True)).to_have_value("177")
        expect(self.page.get_by_label("Потік", exact=True)).to_have_value("in")

    def test_identify_and_native_effect_use_exact_actions_and_report_readback(self):
        def respond(route, path, payload):
            if payload["action"] == "identify":
                result = {"channel": 1, "acknowledged": True}
            else:
                result = {"effects": [{**payload["value"], "active": True, "boot": False}]}
            route.fulfill(json={"ok": True, "result": result})

        self.respond_to_post = respond
        self.page.goto(ORIGIN)
        self.page.get_by_label("Ефект", exact=True).select_option("native:2")
        self.assertEqual(self.posts, [])
        self.page.get_by_role("button", name="Блимнути ARGB 01", exact=True).click()
        expect(self.page.locator("#case-action-status")).to_contain_text("Блимання надіслано")
        self.page.get_by_role("button", name="Застосувати ефект", exact=True).click()
        expect(self.page.locator("#case-effect-note")).to_contain_text("Застосовано")
        self.assertEqual(self.posts, [
            ("/api/lighting", {"action": "identify", "value": {"channel": 1}}),
            ("/api/lighting", {"action": "effect", "value": {"channel": 1, "mode": 2, "primary": [20, 160, 255],
                                                               "secondary": [255, 50, 140], "speed": 3,
                                                               "brightness": 64, "direction": 0}}),
        ])

    def test_settings_show_real_sensor_history_and_compact_status(self):
        self.page.goto(ORIGIN)
        self.page.get_by_role('button', name='Налаштування', exact=True).click()
        expect(self.page.get_by_role('heading', name='Windows / ПК', exact=True)).to_be_visible()
        expect(self.page.get_by_text('Інформація про середовище', exact=True)).to_have_count(0)
        self.page.get_by_role('button', name='GPIO', exact=True).click()
        expect(self.page.locator('#gpio-state')).to_have_text('GPIO не підтримується')
        self.page.get_by_role('button', name='Консоль', exact=True).click()
        expect(self.page.get_by_label('USB-команда ESP32')).to_be_visible()
        self.page.get_by_role('button', name='Графіки', exact=True).click()
        expect(self.page.get_by_label('Датчик для графіка')).to_have_value('CPU · Package')
        expect(self.page.locator('#sensor-graph-value')).to_have_text('42,5 °C')
        self.state['sensors'][0]['value'] = 43.5
        expect(self.page.locator('#sensor-graph-value')).to_have_text('43,5 °C')
        expect(self.page.locator('#sensor-plot polyline')).to_have_count(1)
        self.page.get_by_label('Датчик для графіка').select_option('GPU · Hotspot')
        expect(self.page.locator('#sensor-graph-value')).to_have_text('Невідомо')
        expect(self.page.locator('#sensor-plot polyline')).to_have_count(0)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_network_tab_shares_wifi_readback_and_refreshes_without_claiming_frames(self):
        self.page.clock.install()
        self.page.goto(ORIGIN)
        expect(self.page.locator('#settings-wifi-state')).to_have_attribute("title", re.compile('192.168.1.44'))
        with self.page.expect_response('**/api/state'):
            self.page.clock.fast_forward(3000)
        self.wifi["ip"] = "192.168.1.45"
        self.page.get_by_role("button", name="OpenRGB / мережа", exact=True).click()
        expect(self.page.locator("#lighting-network-status")).to_contain_text("192.168.1.45")
        expect(self.page.locator("#lighting-network-status")).to_have_text("192.168.1.45 · Wi-Fi")
        self.assertEqual(self.wifi_reads, [{"session": USB_SESSION}] * 2)
        self.assertEqual(self.posts, [])

    def test_wifi_automatically_reads_after_connect_and_discards_pending_reply_after_same_port_reconnect(self):
        self.state.update(connected=False, port=None, session=None)
        replacement = "2" * 32

        def connect_or_disconnect(route, path, payload):
            if path == "/api/connect" and payload == {"port": "COM7"}:
                session = USB_SESSION if len(self.posts) == 1 else replacement
                self.state.update(connected=True, port="COM7", session=session)
            elif path == "/api/disconnect" and payload == {}:
                self.state.update(connected=False, port=None, session=None)
            else:
                return self.fail(f"Unexpected connection payload: {path}, {payload!r}")
            route.fulfill(json={"ok": True})

        pending = []

        def wifi_reply(route):
            if self.wifi_reads[-1]["session"] == USB_SESSION:
                pending.append(route)
            else:
                route.fulfill(json={**WIFI, "ssid": "Replacement", "ip": "192.168.1.88"})

        self.respond_to_post = connect_or_disconnect
        self.respond_to_wifi = wifi_reply
        self.page.goto(ORIGIN)
        self.page.get_by_role("button", name="Налаштування", exact=True).click()
        self.page.get_by_role("button", name="Wi-Fi / LAN", exact=True).click()
        expect(self.page.get_by_role("button", name="Зчитати Wi-Fi ESP", exact=True)).to_have_count(0)
        expect(self.page.locator("#wifi-form")).to_be_hidden()
        self.assertEqual(self.wifi_reads, [])

        def connect():
            self.page.get_by_label("Порт або IP").select_option("COM7")
            self.page.get_by_role("button", name="Підключити", exact=True).click()

        with self.page.expect_request("**/api/wifi/read"):
            connect()
        self.page.get_by_role("button", name="Відключити", exact=True).click()
        expect(self.page.locator("#operation")).to_be_visible()
        self.assertEqual([path for path, _ in self.posts], ["/api/connect"])
        pending[0].fulfill(json=WIFI)
        expect(self.page.locator("#status")).to_have_text("Не підключено")
        expect(self.page.locator("#wifi-form")).to_be_hidden()
        connect()
        expect(self.page.locator("#settings-wifi-state")).to_have_attribute("title", re.compile('192.168.1.88'))
        self.page.get_by_label("Назва мережі (SSID)", exact=True).fill("new-session draft")
        expect(self.page.locator("#settings-wifi-state")).to_have_attribute("title", re.compile('Replacement'))
        expect(self.page.get_by_label("Назва мережі (SSID)", exact=True)).to_have_value("new-session draft")
        self.assertEqual(self.wifi_reads, [{"session": USB_SESSION}, {"session": replacement}])
        self.assertEqual([path for path, _ in self.posts], ["/api/connect", "/api/disconnect", "/api/connect"])
        self.assertEqual(self.page_errors, [])

    def test_network_pane_automatically_falls_back_to_legacy_status_only(self):
        self.respond_to_wifi = lambda route: route.fulfill(status=409, json={'error': 'NETCFG unavailable'})
        self.respond_to_post = lambda route, path, payload: route.fulfill(json={
            'ok': True, 'result': {'enabled': True, 'connected': True, 'ip': '192.0.2.9'}})
        self.page.goto(ORIGIN)
        expect(self.page.locator('#settings-wifi-state')).to_contain_text('NETCFG unavailable')
        self.assertEqual(self.posts, [])
        tab = self.page.get_by_role('button', name='OpenRGB / мережа', exact=True)
        tab.click()
        expect(self.page.locator('#lighting-network-status')).to_contain_text('192.0.2.9')
        tab.click()
        self.assertEqual(self.posts, [('/api/lighting', {'action': 'network', 'value': {}})])
        self.assertEqual(self.page_errors, [])

    def test_unattended_same_port_replacement_clears_old_argb_draft_and_reads_wifi(self):
        def read_channel(route):
            self.assertEqual(route.request.post_data_json,
                             {'action': 'channel_get', 'value': {'channel': 1}})
            route.fulfill(json=dict(ok=True, result=dict(channel=1, count=30, reverse=False,
                                                        brightness=70, budget_ma=2000)))

        self.page.route('**/api/lighting', read_channel)
        self.page.clock.install()
        self.open()
        expect(self.page.locator("#settings-wifi-state")).to_have_attribute("title", re.compile('Fixture'))
        count = self.page.get_by_label('ARGB 01 · Кількість LED')
        expect(count).to_have_value('30')
        count.fill('44')
        self.state.update(session="2" * 32)
        self.wifi["ssid"] = "Recovered"
        with self.page.expect_response("**/api/wifi/read"):
            self.page.clock.fast_forward(2500)
        expect(self.page.locator("#settings-wifi-state")).to_have_attribute("title", re.compile('Recovered'))
        expect(count).to_have_value('30')
        self.assertEqual(self.wifi_reads, [{"session": USB_SESSION}, {"session": "2" * 32}])
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_wifi_tab_polls_only_while_visible_and_preserves_a_dirty_draft(self):
        self.wifi.update(connected=False, ip=None)
        self.page.clock.install()
        self.page.goto(ORIGIN)
        expect(self.page.locator("#status")).to_have_text("Підключено")
        expect(self.page.locator("#settings-wifi-state")).to_have_attribute("title", re.compile('Fixture'))
        self.page.clock.fast_forward(10000)
        self.assertEqual(len(self.wifi_reads), 1)
        with self.page.expect_response("**/api/wifi/read"):
            self.page.get_by_role("button", name="Налаштування", exact=True).click()
            self.page.get_by_role("button", name="Wi-Fi / LAN", exact=True).click()
        expect(self.page.locator("#settings-wifi-state")).to_have_text("Без з’єднання")
        self.page.get_by_label("Назва мережі (SSID)", exact=True).fill("draft SSID")
        self.page.locator('#wifi-password-mode').select_option("set")
        self.page.locator('#wifi-password').fill("fixture draft password")
        self.wifi.update(ssid="Confirmed", connected=True, ip="192.168.1.55")
        with self.page.expect_response("**/api/wifi/read"):
            self.page.clock.fast_forward(2500)
        expect(self.page.locator("#settings-wifi-state")).to_have_attribute("title", re.compile('192.168.1.55'))
        expect(self.page.get_by_label("Назва мережі (SSID)", exact=True)).to_have_value("draft SSID")
        expect(self.page.locator('#wifi-password-mode')).to_have_value("set")
        expect(self.page.locator('#wifi-password')).to_have_value("fixture draft password")
        with self.page.expect_response("**/api/state"):
            self.page.clock.fast_forward(10000)
        self.assertEqual(self.wifi_reads, [{"session": USB_SESSION}] * 3)

        # A transient state failure is not proof that the USB session ended.
        self.state_unavailable = True
        with self.page.expect_response("**/api/state"):
            self.page.clock.fast_forward(2500)
        expect(self.page.locator("#status")).to_have_text("Стан невідомий")
        expect(self.page.locator("#wifi-form")).to_be_hidden()
        self.state_unavailable = False
        self.wifi["ip"] = "192.168.1.56"
        with self.page.expect_response("**/api/wifi/read"):
            self.page.clock.fast_forward(2500)
        expect(self.page.locator("#settings-wifi-state")).to_have_attribute("title", re.compile('192.168.1.56'))
        expect(self.page.get_by_label("Назва мережі (SSID)", exact=True)).to_have_value("draft SSID")
        expect(self.page.locator('#wifi-password')).to_have_value("fixture draft password")
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_wifi_pending_polls_have_one_bounded_budget_and_stop_on_leaving_the_tab(self):
        self.wifi.update(connected=False, ip=None)
        self.page.clock.install()
        self.page.goto(ORIGIN)
        state = self.page.locator("#settings-wifi-state")
        expect(state).to_have_attribute("title", re.compile("Fixture"))
        self.wifi["ssid"] = "tab read"
        self.page.get_by_role("button", name="Налаштування", exact=True).click()
        wifi_tab = self.page.get_by_role("button", name="Wi-Fi / LAN", exact=True)
        wifi_tab.click()
        expect(state).to_have_attribute("title", re.compile("tab read"))
        for attempt in range(6):
            ssid = f"check {attempt}"
            self.wifi["ssid"] = ssid
            with self.page.expect_response("**/api/wifi/read"):
                self.page.clock.fast_forward(2500)
            expect(state).to_have_attribute("title", re.compile(ssid))
        wifi_tab.click()  # Re-clicking an already open tab must not reset the budget.
        for _ in range(3):
            with self.page.expect_response("**/api/state"):
                self.page.clock.fast_forward(2500)
        self.assertEqual(self.wifi_reads, [{"session": USB_SESSION}] * 8)
        console = self.page.get_by_role("button", name="Консоль", exact=True)
        console.click()
        self.wifi["ssid"] = "reopened Wi-Fi"
        with self.page.expect_response("**/api/wifi/read"):
            wifi_tab.click()
        console.click()
        for _ in range(3):
            with self.page.expect_response("**/api/state"):
                self.page.clock.fast_forward(2500)
        self.assertEqual(self.wifi_reads, [{"session": USB_SESSION}] * 9)
        self.assertEqual(self.posts, [])

    def test_wifi_read_drains_before_gpio_and_stays_paused_during_firmware_maintenance(self):
        pending = []
        self.respond_to_wifi = lambda route: pending.append(route)
        self.gpio_readback = {"supported": False}
        self.page.clock.install()
        with self.page.expect_request("**/api/wifi/read"):
            self.page.goto(ORIGIN)
        self.page.get_by_role("button", name="Налаштування", exact=True).click()
        self.page.get_by_role("button", name="Wi-Fi / LAN", exact=True).click()
        with self.page.expect_response("**/api/state"):
            self.page.clock.fast_forward(2500)
        self.page.get_by_role("button", name="GPIO", exact=True).click()
        gpio_requests = []
        self.page.on("request", lambda r: gpio_requests.append(r.url) if r.url.endswith("/api/gpio") else None)
        expect(self.page.locator("#gpio-state")).to_contain_text("Зчитування…")
        expect(self.page.locator("#operation")).to_be_hidden()
        self.assertEqual(self.wifi_reads, [{"session": USB_SESSION}])
        self.assertEqual(gpio_requests, [])
        with self.page.expect_request("**/api/gpio"):
            pending[0].fulfill(json=WIFI)
        expect(self.page.locator("#gpio-state")).to_contain_text("не підтримується")
        expect(self.page.locator("#operation")).to_be_hidden()
        self.state.update(connected=False, port=None, session=None, firmware={"active": True, "phase": "upload"})
        with self.page.expect_response("**/api/state"):
            self.page.clock.fast_forward(2500)
        expect(self.page.locator("#status")).to_have_text("Оновлення прошивки")
        self.page.get_by_role("button", name="Wi-Fi / LAN", exact=True).click()
        with self.page.expect_response("**/api/state"):
            self.page.clock.fast_forward(7500)
        self.assertEqual(len(self.wifi_reads), 1)
        replacement = "2" * 32
        self.state.update(connected=True, port="COM7", session=replacement, firmware={"active": False})
        self.respond_to_wifi = lambda route: route.fulfill(json={**WIFI, "ssid": "After OTA"})
        with self.page.expect_response("**/api/wifi/read"):
            self.page.clock.fast_forward(2500)
        expect(self.page.locator("#settings-wifi-state")).to_have_attribute("title", re.compile('After OTA'))
        self.assertEqual(self.wifi_reads, [{"session": USB_SESSION}, {"session": replacement}])
        self.assertEqual(self.posts, [])

    def test_row_brightness_confirms_settings_and_keeps_other_drafts(self):
        self.state['channels'][0]['brightness'] = 70
        self.state['channels'][1].update(available=True, brightness=70)
        strip = dict(channel=1, count=30, reverse=False, brightness=70, budget_ma=2000)
        writes = []

        def respond(route):
            payload = route.request.post_data_json
            if payload['action'] == 'channel_set':
                writes.append(payload['value'])  # Acknowledge but report the original settings.
            route.fulfill(json=dict(ok=True, result={**strip, 'channel': payload['value']['channel']}))

        self.page.route('**/api/lighting', respond)
        self.open()
        row = self.page.get_by_role('row').filter(has=self.page.get_by_role('rowheader', name='ARGB 01'))
        expect(row.locator('[data-output]')).to_have_attribute('title', 'Яскравість ESP: 27%')
        self.assertEqual(self.page.evaluate('channelDevices.get(1).count'), 30)
        other_count = self.page.get_by_label('ARGB 02 · Кількість LED')
        expect(other_count).to_have_value('30')
        other_count.fill('44')
        brightness = row.get_by_role('slider')
        brightness.press('End')
        self.assertEqual(writes, [])
        self.page.once('dialog', lambda dialog: dialog.dismiss())
        save = row.get_by_role('button', name='Зберегти в ESP32')
        save.click()
        self.assertEqual(writes, [])
        self.page.once('dialog', lambda dialog: dialog.accept())
        with self.page.expect_response(lambda r: r.url.endswith('/api/lighting') and
                                       r.request.post_data_json['action'] == 'channel_set'):
            save.click()
        expect(self.page.locator('#channel-save-status')).to_contain_text('Запис зупинено на ARGB 01')
        expect(row.locator('[data-output]')).to_have_attribute('title', 'Яскравість ESP: 27%')
        self.assertEqual(self.page.evaluate('channelDevices.get(1).count'), 30)
        expect(row.locator('[data-output]')).to_contain_text('Є зміни')
        expect(brightness).to_have_value('100')
        expect(other_count).to_have_value('44')
        self.assertEqual(writes, [{'channel': 1, 'brightness': 255}])
        self.assertEqual(self.posts, [])

    def test_channel_table_omits_color_and_effect_controls_and_keeps_power_scoped(self):
        first, channel = self.state['channels']
        first.update(color='#010203', effect='solid', on=True)
        channel.update(available=True, color='#040506', effect='solid', on=True)

        def respond(route, path, payload):
            self.assertEqual((path, payload), ('/api/argb', {'channel': 2, 'kind': 'power', 'value': False}))
            channel['on'] = False
            route.fulfill(json={'ok': True})

        self.respond_to_post = respond
        self.open()
        pane = self.page.locator('#lighting-channels')
        rows = pane.get_by_role('table', name='Канали ARGB').locator('tbody tr')
        expect(rows).to_have_count(8)
        expect(pane.get_by_role('columnheader')).to_have_text(
            ['Канал', 'Назва', 'Видимість', 'LED, шт.', 'Реверс', 'Яскравість, %', 'Стан виходу', 'Керування'])
        expect(pane.locator('input[type=color]')).to_have_count(0)
        expect(pane.get_by_label(re.compile(r'ARGB \d+ · (Новий колір|Палітра кольорів|Новий ефект)'))).to_have_count(0)
        expect(pane.get_by_role('button', name=re.compile(r'Застосувати (колір|ефект)'))).to_have_count(0)
        expect(pane.get_by_text('Зміни для вибраного каналу')).to_have_count(0)
        expect(pane.get_by_role('slider')).to_have_count(8)
        expect(pane.get_by_role('button', name='Живлення виходу')).to_have_count(8)
        expect(pane.get_by_role('button', name='Розширені ефекти')).to_have_count(0)
        self.assertEqual(self.posts, [])
        with self.page.expect_response('**/api/argb'):
            rows.nth(1).get_by_role('button', name='Живлення виходу').click()
        expect(rows.nth(1).locator('[data-output]')).to_contain_text('Вимкнено')
        expect(rows.first.locator('[data-output]')).to_contain_text('Статичний колір')
        self.select_zone(2)
        expect(self.page.get_by_label('Зона макета')).to_have_value('2')
        expect(self.page.get_by_role('radio', name='Ця зона')).to_be_checked()
        expect(self.page.get_by_label('Ефект', exact=True)).to_be_visible()
        self.assertEqual(self.posts, [('/api/argb', {'channel': 2, 'kind': 'power', 'value': False})])
        self.assertEqual(self.page_errors, [])

    def test_advanced_preset_refreshes_row_brightness_without_discarding_count_draft(self):
        from pc_app.tests.test_light_lighting import LightingWire

        class PresetWire(LightingWire):
            def write(self, payload):
                if payload == b'BRIGHT 1 94\n':
                    self.commands.append('BRIGHT 1 94')
                    self.brightness = 94
                    self.strip = self.strip.replace('BRIGHT=70', 'BRIGHT=94')
                    self.out.append(b'OK\n')
                    return len(payload)
                return super().write(payload)

        wire = PresetWire()
        self.open_loopback(wire)
        tab = self.page.get_by_role('button', name='Канали ARGB', exact=True)
        tab.click()
        slider = self.page.get_by_label('ARGB 01 · Яскравість, %')
        count = self.page.get_by_label('ARGB 01 · Кількість LED')
        expect(count).to_have_value('30')
        expect(slider).to_have_value('27')
        count.fill('44')
        self.select_zone(1)
        sidebar = self.page.get_by_role('navigation', name='Light', exact=True)
        lighting = sidebar.get_by_role('button', name='Підсвітка', exact=True)
        expect(lighting).to_have_attribute('aria-pressed', 'true')
        expect(tab).to_have_attribute('aria-pressed', 'false')
        expect(sidebar.locator('[aria-pressed=true]')).to_have_count(1)
        expect(self.page.locator('#case-effect')).to_be_visible()
        self.page.get_by_label('Ефект', exact=True).select_option('static')
        self.page.locator('#case-effect-bright').evaluate("""input => {
          input.value = '37';
          input.dispatchEvent(new Event('input', {bubbles: true}));
        }""")
        expect(self.page.locator('#case-effect-bright')).to_have_attribute('aria-valuetext', '37%')
        self.page.get_by_role('button', name='Застосувати ефект', exact=True).click()
        expect(self.page.locator('#case-effect-note')).to_contain_text('Застосовано')
        tab.click()
        expect(tab).to_have_attribute('aria-pressed', 'true')
        expect(lighting).to_have_attribute('aria-pressed', 'false')
        expect(sidebar.locator('[aria-pressed=true]')).to_have_count(1)
        expect(slider).to_have_value('37')
        expect(count).to_have_value('44')
        self.assertEqual([cmd for cmd in wire.commands if cmd == 'STRIPCFG? 1'], ['STRIPCFG? 1'] * 2)
        self.assertEqual(self.page_errors, [])

    def test_connection_requires_explicit_actions_and_uses_readback(self):
        self.state.update(connected=False, port=None)

        def respond(route, path, payload):
            if path == "/api/connect" and payload == {"port": "COM7"}:
                self.state.update(connected=True, port="COM7")
            elif path == "/api/disconnect" and payload == {}:
                self.state.update(connected=False, port=None)
            else:
                return self.fail(f"Unexpected connection payload: {path}, {payload!r}")
            route.fulfill(json={"ok": True})

        self.respond_to_post = respond
        self.open()
        connect = self.page.get_by_role("button", name="Підключити", exact=True)
        expect(connect).to_be_disabled()
        self.page.get_by_label("Порт або IP").select_option("COM7")
        self.assertEqual(self.posts, [])
        connect.click()
        expect(self.page.locator('#status')).to_have_text('Підключено')
        expect(self.page.locator('#status')).to_be_visible()
        expect(self.page.get_by_text("COM7 · USB", exact=True)).to_be_visible()
        self.page.get_by_role("button", name="Відключити", exact=True).click()
        expect(self.page.get_by_text("Не підключено", exact=True)).to_be_visible()
        expect(self.page.get_by_role('button', name='ARGB 01 · Живлення виходу')).to_be_disabled()
        self.assertEqual(self.posts, [("/api/connect", {"port": "COM7"}), ("/api/disconnect", {})])

    def test_reports_sensor_and_action_errors_without_overwriting_readback(self):
        self.state['sensor_error'] = 'Немає доступу до джерела датчиків.'
        self.state['channels'][0].update(color='#123456', effect='solid', on=True)
        self.respond_to_post = lambda route, path, payload: route.fulfill(
            status=409, json={'error': 'Контролер не підтвердив зміну.'})
        self.open()
        self.page.get_by_role('button', name='Датчики', exact=True).click()
        expect(self.page.locator('#sensor-error')).to_have_text(self.state['sensor_error'])
        expect(self.page.locator('#sensor-error')).to_be_visible()
        self.page.get_by_role('button', name='Канали ARGB', exact=True).click()
        self.assertEqual(self.posts, [])
        power = self.page.get_by_role('button', name='ARGB 01 · Живлення виходу')
        power.click()
        expect(self.page.get_by_role('alert')).to_have_text('Контролер не підтвердив зміну.')
        expect(self.page.locator('#channel-table [data-output]').first).to_contain_text('Статичний колір')
        expect(power).to_have_text('Вимкнути')

    def test_live_readback_keeps_zero_distinct_from_unknown_and_fits_mobile(self):
        self.open()
        expect(self.page.locator("html")).to_have_attribute("lang", "uk")
        expect(self.page.locator('#status')).to_have_text('Підключено')
        expect(self.page.locator('#status')).to_be_visible()
        self.page.get_by_role("button", name="Датчики", exact=True).click()
        expect(self.page.get_by_text("CPU · Package", exact=True)).to_be_visible()
        expect(self.page.get_by_text("42,5 °C", exact=True)).to_be_visible()
        expect(self.page.locator('#sensors').get_by_text('Невідомо', exact=True)).to_be_visible()
        self.page.get_by_role('button', name='Канали ARGB', exact=True).click()
        expect(self.page.locator('[data-output]').first).to_contain_text('Режим невідомий')
        expect(self.page.locator('[data-output]').first).to_have_attribute('title', 'Яскравість ESP: 0%')
        expect(self.page.get_by_role('button', name='ARGB 02 · Живлення виходу')).to_be_disabled()
        for width in (320, 360, 833, 1024, 1280):
            with self.subTest(width=width):
                self.page.set_viewport_size({"width": width, "height": 900})
                self.assert_page_fits()
        expect(self.page.get_by_text("Вентилятори", exact=True)).to_have_count(0)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.unexpected, [])
        self.assertEqual(self.page_errors, [])

    def test_unavailable_row_keeps_its_own_draft_without_enabling_or_retargeting(self):
        self.state['channels'][1].update(available=True)

        def read_channel(route):
            payload = route.request.post_data_json
            self.assertEqual(payload['action'], 'channel_get')
            channel = payload['value']['channel']
            route.fulfill(json=dict(ok=True, result=dict(channel=channel, count=30, reverse=False,
                                                        brightness=70, budget_ma=2000)))

        self.page.route('**/api/lighting', read_channel)
        self.page.clock.install()
        self.open()
        first = self.page.get_by_label('ARGB 01 · Кількість LED')
        second = self.page.get_by_label('ARGB 02 · Кількість LED')
        expect(first).to_have_value('30')
        expect(second).to_have_value('30')
        first.fill('31')
        second.fill('41')
        self.state['channels'][0]['available'] = False
        with self.page.expect_response('**/api/state'):
            self.page.clock.fast_forward(2500)
        expect(first).to_be_disabled()
        save = self.page.get_by_role('button', name='ARGB 01 · Зберегти в ESP32', include_hidden=True)
        expect(save).to_be_hidden()
        expect(save).to_be_disabled()
        expect(second).to_be_enabled()
        expect(second).to_have_value('41')
        self.state['channels'][0]['available'] = True
        with self.page.expect_response('**/api/state'):
            self.page.clock.fast_forward(2500)
        expect(first).to_be_enabled()
        expect(first).to_have_value('31')
        expect(save).to_be_visible()
        expect(save).to_be_enabled()
        self.assertEqual(self.posts, [])

    def test_zero_leds_are_not_unconfigured_until_gpio_readback(self):
        self.state["channels"] = [{"channel": ch, "available": False} for ch in range(1, 9)]
        self.gpio_readback = dict(supported=True, writable=True, port='COM7', revision='sample',
                                  state='EMPTY', pending=False, allowed=[0, 18], configured=[-1] * 8,
                                  effective=[-1] * 8, verification=None, count=None, counts=[0] * 8)
        pending_gpio = []
        self.page.route('**/api/gpio', lambda route: pending_gpio.append(route))
        with self.page.expect_request('**/api/gpio'):
            self.open()
        expect(self.page.locator("#status")).to_have_text("Підключено")
        expect(self.page.locator("#channel-note")).to_contain_text("Вкажіть кількість LED")
        expect(self.page.get_by_role("button", name="Обрати підключення")).to_be_hidden()
        expect(self.page.locator('#channel-table [data-leds]:disabled')).to_have_count(8)
        expect(self.page.locator('#channel-table [data-power]:disabled')).to_have_count(8)
        pending_gpio[0].fulfill(json=self.gpio_readback)
        expect(self.page.locator('#channel-note')).to_have_text('Налаштуйте виходи GPIO')
        self.page.get_by_role("button", name="Налаштувати GPIO").click()
        expect(self.page.get_by_role("heading", name="GPIO", exact=True)).to_be_visible()
        gpio_tab = self.page.get_by_role("button", name="GPIO", exact=True)
        expect(gpio_tab).to_have_attribute("aria-pressed", "true")
        expect(gpio_tab).to_be_focused()
        expect(self.page.locator('#gpio-state')).to_contain_text('Призначте GPIO')
        expect(self.page.locator('#gpio-table tbody tr')).to_have_count(8)
        expect(self.page.get_by_label('ARGB 1 · DATA GPIO')).to_have_value('-1')
        expect(self.page.get_by_label('ARGB 8 · Кількість LED')).to_be_disabled()
        expect(self.page.locator('#gpio-effective-8')).to_have_text('—')
        self.page.get_by_role('button', name='Канали ARGB', exact=True).click()
        expect(self.page.locator('#channel-note')).to_have_text('Налаштуйте виходи GPIO')
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_active_default_gpio_with_zero_counts_offers_count_setup_without_pin_changes(self):
        self.state['channels'] = [{'channel': ch, 'available': False} for ch in range(1, 9)]
        defaults = [0, 1, 2, 3, 19, 20, 21, 22]
        self.gpio_readback = dict(supported=True, writable=True, port='COM7', revision='sample',
                                  state='VALID', pending=False, allowed=[*defaults, 18, 23],
                                  configured=defaults, effective=defaults, verification=None,
                                  count=None, counts=[0] * 8)
        self.open()
        self.page.get_by_role('button', name='Налаштувати GPIO').click()
        expect(self.page.locator('#gpio-effective-1')).to_have_text('GPIO 0')
        expect(self.page.locator('#gpio-effective-8')).to_have_text('GPIO 22')
        expect(self.page.get_by_label('ARGB 1 · DATA GPIO')).to_have_value('0')
        expect(self.page.locator('#gpio-state')).to_contain_text('Задайте кількість LED')
        count = self.page.get_by_label('ARGB 1 · Кількість LED')
        expect(count).to_have_value('0')
        save = self.page.get_by_role('button', name='ARGB 1 · Зберегти LED')
        expect(save).to_be_hidden()
        count.fill('171')
        expect(save).to_be_disabled()
        count.fill('12')
        expect(save).to_be_enabled()
        self.page.once('dialog', lambda dialog: dialog.dismiss())
        save.click()
        expect(count).to_have_value('12')
        expect(self.page.locator('#gpio-reboot-form')).to_be_hidden()
        self.page.get_by_role('button', name='Канали ARGB', exact=True).click()
        expect(self.page.locator('#channel-note')).to_contain_text('Вкажіть кількість LED')
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_connected_with_unknown_channels_does_not_assume_unconfigured_outputs(self):
        self.state["channels"] = [{"channel": ch, "available": None if ch == 8 else False}
                                  for ch in range(1, 9)]
        self.open()
        expect(self.page.locator("#status")).to_have_text("Підключено")
        expect(self.page.locator("#channel-note")).to_have_text("Канали недоступні")
        expect(self.page.get_by_role("button", name="Налаштувати GPIO")).to_be_hidden()
        expect(self.page.get_by_role("button", name="Обрати підключення")).to_be_hidden()
        expect(self.page.locator('#channel-table [data-leds]:disabled')).to_have_count(8)
        expect(self.page.locator('#channel-table [data-power]:disabled')).to_have_count(8)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_windows_host_and_persisted_graph_over_loopback(self):
        from tempfile import TemporaryDirectory
        import time
        from unittest.mock import Mock
        from pc_app.light.history import SensorHistory
        from pc_app.light.transport import LightSerial
        from pc_app.light.windows_host import WindowsHost

        self.page.set_viewport_size({'width': 390, 'height': 844})
        directory = self.enterContext(TemporaryDirectory())
        history = self.enterContext(SensorHistory(Path(directory) / 'samples.sqlite3'))
        history.record([('gpu', 'Saved GPU', 52.5, '°C')], {'gpu': time.monotonic() - 3})
        task = Mock(status=Mock(return_value='Ready'))
        host = self.enterContext(WindowsHost(task, helper_status=lambda: 'Ready'))
        host.wait()
        self.serve_loopback(LightSerial(lambda: [], self.fail), lambda: ([], None), history=history, host=host)
        self.page.get_by_role('button', name='Налаштування', exact=True).click()
        self.page.get_by_role('button', name='Windows', exact=True).click()
        expect(self.page.locator('#windows-host-logon')).to_have_text('Увімкнено')
        expect(self.page.locator('#windows-host-helper')).to_have_text('Встановлено')
        self.assert_page_fits()
        test = self.page.get_by_role('button', name='Перевірити запуск')
        self.page.once('dialog', lambda dialog: dialog.dismiss())
        test.click()
        task.change.assert_not_called()
        self.page.once('dialog', lambda dialog: dialog.accept())
        test.click()
        expect(self.page.locator('#windows-host-feedback')).to_contain_text('Запуск запитано')
        task.change.assert_called_once_with('test')
        self.page.get_by_role('button', name='Графіки', exact=True).click()
        expect(self.page.locator('#sensor-graph-select')).to_contain_text('Saved GPU')
        expect(self.page.locator('#sensor-plot circle')).to_have_count(1)
        expect(self.page.locator('#sensor-graph-value')).to_have_text('Невідомо')
        expect(self.page.locator('#sensor-csv')).to_be_visible()
        with self.page.expect_download() as saved:
            self.page.locator('#sensor-csv').click()
        self.assertEqual(saved.value.suggested_filename, 'fanargb-sensors.csv')
        self.assertIn('Saved GPU', saved.value.path().read_text(encoding='utf-8-sig'))
        self.page.reload()
        self.page.get_by_role('button', name='Налаштування', exact=True).click()
        self.page.get_by_role('button', name='Графіки', exact=True).click()
        expect(self.page.locator('#sensor-graph-select')).to_contain_text('Saved GPU')
        self.assertEqual(self.page_errors, [])

    def test_studio_controls_stream_only_after_start_over_real_loopback(self):
        import os
        from pc_app.light.transport import LightSerial
        from pc_app.tests.test_light_openrgb import RgbWire
        from pc_app.tests.test_light_rgb import LightRgbTest

        class BrowserWire(RgbWire):
            def write(self, payload):
                if payload == b'WIFI CONFIG?\n':
                    self.commands.append('WIFI CONFIG?')
                    self.out.append(b'WIFI_CONFIG ENABLED=0 CONNECTED=0 IP=-\n')
                    return len(payload)
                return super().write(payload)

        wire = BrowserWire()
        serial = LightSerial(lambda: self.state['ports'], lambda _: wire, timeout=.1)
        writes = []
        self.page.on('request', lambda request: writes.append(request.post_data_json)
                     if request.method == 'POST' and request.url.endswith('/api/rgb') else None)
        self.serve_loopback(serial, None, openrgb_native_port=0)
        self.page.get_by_label('Порт або IP').select_option('COM7')
        self.page.get_by_role('button', name='Підключити', exact=True).click()
        self.page.locator('#case-effect').select_option('studio')
        expect(self.page.locator('#case-studio-mode option')).to_have_count(31)
        self.page.locator('#case-studio-mode').select_option('Static')
        self.page.locator('#case-studio-primary').fill('#123456')
        self.page.locator('#case-studio-brightness').press('End')
        expect(self.page.locator('#case-studio-brightness')).to_have_value('100')
        expect(self.page.locator('#case-studio-brightness')).to_have_attribute('aria-valuetext', '100%')
        self.page.locator('#case-studio-save').click()
        self.page.locator('#case-studio-primary').fill('#654321')
        self.page.locator('#case-studio-load').click()
        expect(self.page.locator('#case-studio-primary')).to_have_value('#123456')
        evidence = os.environ.get('LIGHT_RGB_SCREENSHOTS')
        for width in (360, 1440):
            self.page.set_viewport_size({'width': width, 'height': 900})
            self.assert_page_fits()
            if evidence:
                self.page.locator('#case-effect-panel').screenshot(path=f'{evidence}/studio-{width}.png')
        self.assertEqual((writes, wire.frames), ([], []))
        self.page.locator('#case-studio-start').click()
        expect(self.page.locator('#case-studio-status')).to_have_text('Працює')
        self.assertEqual(writes[0]['config'], dict(channel=1, mode='Static',
                         colors=[[18, 52, 86], [255, 50, 140]], brightness=255, speed=50))
        self.page.wait_for_function('document.querySelector("#case-studio-stop").disabled === false')
        for _ in range(20):
            if wire.frames:
                break
            self.page.wait_for_timeout(20)
        self.assertEqual(wire.frames[0], LightRgbTest.frame(1, b'\x12\x34\x56' * 2))
        self.page.get_by_role('button', name='OpenRGB / мережа', exact=True).click()
        self.page.locator('#rgb-sdk-start').click()
        expect(self.page.locator('#rgb-owner')).to_contain_text('SDK')
        expect(self.page.locator('#rgb-sdk-address')).to_have_text(re.compile(r'127\.0\.0\.1:\d+/TCP'))
        for width in (360, 1440):
            self.page.set_viewport_size({'width': width, 'height': 900})
            self.assert_page_fits()
            if evidence:
                self.page.locator('#lighting-network .network-grid').screenshot(path=f'{evidence}/openrgb-{width}.png')
        self.page.locator('#rgb-stop').click()
        expect(self.page.locator('#rgb-owner')).to_have_text('Зупинено')
        self.assertEqual(self.page_errors, [])

    def serve_loopback(self, serial, sensors, *, history=None, host=None, **options):
        from pc_app.light.server import create_server

        self.addCleanup(serial.disconnect)
        server = create_server(serial, sensors, port=0, **options)
        server.history, server.windows_host = history, host
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_port}"
        self.context.unroute("**/*")
        self.context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())

        self.page.goto(origin)

    def open_loopback(self, wire):
        from pc_app.light.transport import LightSerial

        serial = LightSerial(lambda: self.state["ports"], lambda _: wire)
        self.serve_loopback(serial, lambda: (self.state["sensors"], None))
        self.page.get_by_label("Порт або IP").select_option("COM7")
        self.assertEqual(wire.commands, [])
        self.page.get_by_role("button", name="Підключити", exact=True).click()

    def test_pc_components_and_3d_assets_load_over_production_loopback(self):
        from pc_app.light.transport import LightSerial

        self.serve_loopback(LightSerial(lambda: [], self.fail), lambda: ([], None))
        self.page.wait_for_function('case3DViewer?.ready')
        self.assertEqual(self.page.evaluate('case3DViewer.scene.components.map(c => c.id)'), [101, 102, 103, 104, 105])
        expect(self.page.get_by_role('application', name='Тривимірний корпус')).to_be_visible()
        for viewport in ({'width': 1440, 'height': 1000}, {'width': 390, 'height': 844}):
            self.page.set_viewport_size(viewport)
            self.assert_page_fits()
        self.page.get_by_label('Ракурс корпусу').select_option('right')
        expect(self.page.locator('#case-view')).to_have_value('right')
        self.assertEqual(self.page_errors, [])

    def test_case_appearance_changes_rendering_without_moving_components_over_loopback(self):
        from pc_app.light.transport import LightSerial

        self.serve_loopback(LightSerial(lambda: [], self.fail), lambda: ([], None))
        self.page.emulate_media(reduced_motion='reduce')
        self.page.wait_for_function('case3DViewer?.ready')
        original = self.page.evaluate('JSON.stringify(draft.geometry)')
        for value in ('glass', 'schematic'):
            self.page.get_by_role('button', name='Контур корпусу', exact=True).click()
            self.page.get_by_label('Вигляд корпусу').select_option(value)
            self.page.get_by_role('button', name='Змінити розміри', exact=True).click()
            self.assertEqual(self.page.evaluate('case3DViewer.scene.appearance'), value)
            self.assertEqual(self.page.evaluate('JSON.stringify(draft.geometry)'), original)
        self.assertIsNone(self.page.evaluate("localStorage.getItem('light.case.v1')"))
        self.assertEqual(self.page_errors, [])

    def test_case_inspector_reads_verified_led_count_without_opening_channel_table(self):
        from pc_app.tests.test_light_transport import ControllerWire

        wire = ControllerWire()
        self.open_loopback(wire)
        expect(self.page.locator('#case-effect-readback')).to_contain_text('30 LED')
        expect(self.page.locator('#case-ring .preview-leds circle')).to_have_count(30)
        self.page.get_by_label('Зона макета').select_option('2')
        expect(self.page.locator('#case-effect-readback')).to_be_hidden()
        self.page.get_by_label('Зона макета').select_option('1')
        expect(self.page.locator('#case-effect-readback')).to_contain_text('30 LED')
        self.assertEqual(set(wire.commands), {'PING', 'ARGBSTATE?', 'VERSION?', 'STRIPCFG? 1'})
        self.assertEqual(self.page_errors, [])

    def test_native_draft_animates_existing_dots_and_stops_for_reduced_motion_over_loopback(self):
        from pc_app.light.transport import LightSerial

        self.serve_loopback(LightSerial(lambda: [], self.fail), lambda: ([], None))
        requests = []
        self.page.on('request', lambda req: requests.append(req.url) if req.method == 'POST' else None)
        self.page.locator('#case-effect').select_option(label='Wave')
        dots = self.page.locator('#case-ring .preview-leds circle')
        self.assertGreater(dots.count(), 1)
        first = dots.first.element_handle()
        self.page.wait_for_function('([dot, fill]) => dot.getAttribute("fill") !== fill',
                                    arg=[first, first.get_attribute('fill')])
        self.assertTrue(first.evaluate('(dot) => dot.isConnected'))
        self.page.emulate_media(reduced_motion='reduce')
        self.page.wait_for_timeout(100)  # allow the media-query change event and a frame
        fill = first.get_attribute('fill')
        self.page.wait_for_timeout(240)
        self.assertEqual(first.get_attribute('fill'), fill)
        self.page.get_by_role('radio', name='Усі зони').check()
        expect(self.page.locator('#case-ring .preview-leds')).to_have_count(1)
        self.assertEqual(self.page.evaluate('case3DViewer.scene.zones.length'), 8)
        expect(self.page.get_by_role('checkbox', name='Передперегляд ефекту')).to_have_count(0)
        self.page.get_by_role('button', name='Канали ARGB', exact=True).click()
        expect(self.page.locator('#case-3d')).to_be_hidden()
        self.page.get_by_role('button', name='Підсвітка', exact=True).click()
        expect(self.page.locator('#case-ring .preview-leds')).to_have_count(1)
        self.assertEqual(self.page.evaluate('case3DViewer.scene.zones.length'), 8)
        self.page.emulate_media(reduced_motion='no-preference')
        resumed = self.page.locator('#case-ring .preview-leds circle').first.element_handle()
        self.page.wait_for_function('([dot, fill]) => dot.getAttribute("fill") !== fill',
                                    arg=[resumed, resumed.get_attribute('fill')])
        self.assertEqual(requests, [])
        self.assertEqual(self.page_errors, [])

    def test_group_gradient_respects_order_gap_and_direction_without_writes(self):
        self.page.emulate_media(reduced_motion='reduce')
        self.page.goto(ORIGIN)
        self.page.get_by_role('button', name='+ Група', exact=True).click()
        for channel in ('1', '3'):
            self.page.locator('#case-member').select_option(channel)
            self.page.locator('#case-add-member').click()
        self.page.locator('#case-group-mode').select_option(label='Gradient')
        self.page.locator('#case-group-primary').fill('#ff0000')
        self.page.locator('#case-group-primary').press('Tab')
        self.page.locator('#case-group-secondary').fill('#0000ff')
        self.page.locator('#case-group-secondary').press('Tab')

        def color(channel, index=0):
            return self.page.evaluate('''([channel, index]) => {
                const g = case3DViewer.geometry;
                const ranges = g.lightRanges.filter(r => r.channel === channel);
                const r = index < 0 ? ranges.at(index) : ranges.find(r => r.sample === index);
                return [...g.leds.slice(r.start + 6, r.start + 9)];
            }''', [channel, index])

        before = color(3)
        self.page.locator('#case-group-gap').fill('24')
        self.page.locator('#case-group-gap').press('Tab')
        self.assertNotEqual(color(3), before)
        self.page.get_by_role('button', name='Посунути ARGB 03 вгору').click()
        first = color(3)
        self.assertGreater(first[0], first[2])
        self.page.locator('#case-group-direction').select_option('1')
        reversed_first = color(3)
        self.assertGreater(reversed_first[2], reversed_first[0])
        self.page.get_by_role('checkbox', name='Реверс LED ARGB 03').check()
        self.assertNotEqual(color(3), reversed_first)
        self.assertNotEqual(color(1), color(3))
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_top_level_sensors_poll_without_esp_over_loopback(self):
        from pc_app.light.transport import LightSerial

        opens, writes = [], []
        self.page.on("request", lambda request: writes.append(request.url) if request.method != "GET" else None)
        self.page.clock.install()
        warning = "NWinfo: Access denied."
        rows = [{"name": "CPU · Package", "value": 42.5, "unit": "°C"}]
        self.serve_loopback(LightSerial(lambda: [], opens.append), lambda: (rows, warning))
        expect(self.page.locator("#status")).to_have_text("Не підключено")

        nav = self.page.get_by_role("navigation", name="Light", exact=True)
        expect(nav.get_by_role("button")).to_have_text(
            ["Підсвітка", "OpenRGB / мережа", "Канали ARGB", "Датчики", "Налаштування"])
        lighting = nav.get_by_role("button", name="Підсвітка", exact=True)
        sensors = nav.get_by_role("button", name="Датчики", exact=True)
        readings = self.page.locator("#sensors")
        expect(readings).to_have_count(1)
        expect(self.page.locator("#lighting-workspace #sensors")).to_have_count(0)
        expect(readings).to_be_hidden()
        lighting.focus()
        for label in ("OpenRGB / мережа", "Канали ARGB", "Датчики"):
            self.page.keyboard.press("Tab")
            expect(nav.get_by_role("button", name=label, exact=True)).to_be_focused()
        self.page.keyboard.press("Enter")
        expect(sensors).to_have_attribute("aria-pressed", "true")
        expect(lighting).to_have_attribute("aria-pressed", "false")
        expect(self.page.get_by_role("region", name="Датчики", exact=True)).to_be_visible()
        expect(readings.get_by_text("42,5 °C", exact=True)).to_be_visible()
        expect(self.page.locator("#sensor-error")).to_have_text(warning)
        expect(self.page.locator("#sensor-error")).to_be_visible()

        nav.get_by_role("button", name="Налаштування", exact=True).click()
        self.page.get_by_role("button", name="Графіки", exact=True).click()
        expect(readings).to_be_hidden()
        rows = [{"name": "CPU · Package", "value": 43.5, "unit": "°C"}]
        with self.page.expect_response("**/api/state"):
            self.page.clock.fast_forward(3000)
        expect(self.page.locator("#sensor-graph-value")).to_have_text("43,5 °C")
        sensors.press("Space")
        expect(readings.get_by_text("43,5 °C", exact=True)).to_be_visible()
        rows = []
        with self.page.expect_response("**/api/state"):
            self.page.clock.fast_forward(3000)
        expect(self.page.locator("#sensor-note")).to_be_visible()
        expect(readings.locator("dd")).to_have_count(0)
        expect(self.page.locator("#sensor-error")).to_be_visible()
        self.assertEqual(opens, [])
        self.assertEqual(writes, [])
        self.assertEqual(self.page_errors, [])

    def test_windows_sensor_interval_is_saved_on_the_pc_without_esp(self):
        import re
        from tempfile import TemporaryDirectory
        from threading import Event
        from unittest.mock import Mock

        from pc_app.light.sensors import LightSensors
        from pc_app.light.transport import LightSerial
        from pc_app.monitor import TemperatureSensor

        class Sampler:
            metrics = []
            problems = {}
            unprivileged = True
            helper_connected = True

            def poll(self, now):
                return [TemperatureSensor('fixture/cpu/package', 'CPU · Package', 42.5)]

            def sample_stamps(self, now):
                return {'fixture/cpu/package': now}

            def set_poll_interval_ms(self, interval):
                pass

            def refresh_all(self):
                retried.set()

            def close(self):
                pass

        path = Path(self.enterContext(TemporaryDirectory())) / 'pc-sensors.json'
        retried = Event()
        opens, posts = [], []
        self.page.on('request', lambda request: posts.append((urlsplit(request.url).path, request.post_data_json))
                     if request.method == 'POST' else None)
        sensors = self.enterContext(LightSensors(platform='win32', sampler_factory=Mock(return_value=Sampler()), settings=path))
        self.assertTrue(sensors.ready.wait(2))
        self.serve_loopback(LightSerial(lambda: [], opens.append), sensors)

        def windows():
            self.page.get_by_role('button', name='Налаштування', exact=True).click()
            self.page.get_by_role('button', name='Windows', exact=True).click()

        windows()
        select = self.page.get_by_label('Інтервал опитування')
        expect(select).to_have_value('2000')
        expect(select.locator('option')).to_have_text(['0,5 с', '1 с', '1,5 с', '2 с', '3 с'])
        expect(self.page.locator('#pc-sensor-helper')).to_have_text('На зв’язку')
        expect(self.page.locator('#pc-sensor-last-poll time')).to_have_attribute('datetime', re.compile(r'.+Z'))
        select.select_option('500')
        expect(self.page.locator('#pc-sensor-feedback')).to_have_text('Інтервал збережено')
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'sensorPollIntervalMs': 500})
        self.page.reload()
        windows()
        expect(select).to_have_value('500')
        expect(self.page.locator('#status')).to_have_text('Не підключено')
        endpoint = self.page.url + 'api/pc-sensors/interval'
        self.assertEqual(self.page.request.post(endpoint, headers={'Origin': ORIGIN}, data={'interval_ms': 3000}).status, 403)
        origin = self.page.evaluate('location.origin')
        self.assertEqual(self.page.request.post(endpoint, headers={'Origin': origin}, data={'interval_ms': '3000'}).status, 400)
        expect(select).to_have_value('500')
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'sensorPollIntervalMs': 500})
        self.page.set_viewport_size({'width': 390, 'height': 844})
        self.assert_page_fits()
        self.assertTrue(select.evaluate('select => select.labels[0].getBoundingClientRect().bottom <= select.getBoundingClientRect().top'))
        self.assertTrue(select.evaluate('''select => {
            const style = getComputedStyle(select);
            const context = document.createElement('canvas').getContext('2d');
            context.font = `${style.fontSize} ${style.fontFamily}`;
            const longest = Math.max(...Array.from(select.options, option => context.measureText(option.text).width));
            return select.clientWidth >= longest + parseFloat(style.paddingLeft) + parseFloat(style.paddingRight) + 20;
        }'''), 'the longest interval label must fit next to the native select arrow')
        self.page.get_by_role('button', name='Оновити зараз').click()
        expect(self.page.locator('#pc-sensor-feedback')).to_have_text('Опитування заплановано')
        self.assertTrue(retried.wait(2))
        self.assertEqual(opens, [])
        self.assertEqual(posts, [('/api/pc-sensors/interval', {'interval_ms': 500}), ('/api/pc-sensors/retry', {})])
        self.assertEqual(self.page_errors, [])

    def test_channel_table_local_metadata_and_scoped_batch_over_loopback(self):
        from pc_app.tests.test_light_lighting import LightingWire

        class TwoChannelWire(LightingWire):
            other = 'LEDS=40 REVERSE=0 BRIGHT=91'
            hold_other = True

            def write(self, payload):
                if payload == b'STRIPCFG? 2\n' or payload == b'REVERSE 2 1\n':
                    self.commands.append(payload.decode().strip())
                    if payload.startswith(b'STRIPCFG'):
                        self.out.append(f'STRIPCFG CH=2 {self.other}\n'.encode())
                    else:
                        if not self.hold_other:
                            self.other = self.other.replace('REVERSE=0', 'REVERSE=1')
                        self.out.append(b'OK STRIP_SAVED\n')
                    return len(payload)
                size = super().write(payload)
                if payload == b'ARGBSTATE?\n':
                    self.out[-8] = b'ARGBZONE CH=2 MODE=0 BRIGHT=91 LEDS=40 GROUP=0 RGB=4,5,6\n'
                    self.out[-9] = self.out[-9].replace(b'LEDS=30', self.strip.split()[0].encode())
                return size

        wire = TwoChannelWire()
        self.open_loopback(wire)
        self.page.get_by_role('button', name='Канали ARGB', exact=True).click()
        table = self.page.get_by_role('table', name='Канали ARGB', exact=True)
        rows = table.locator('tbody tr')
        expect(rows).to_have_count(8)
        expect(rows.last.get_by_role('rowheader')).to_have_text('ARGB 08')
        first = table.get_by_label('ARGB 01 · Кількість LED')
        second = table.get_by_label('ARGB 02 · Реверс LED')
        expect(table.get_by_label('ARGB 01 · Яскравість, %')).to_have_value('27')
        expect(first).to_have_value('30')
        expect(second).to_be_enabled()
        expect(self.page.locator('#channel-budget')).to_have_count(0)
        expect(table.get_by_label('ARGB 03 · Кількість LED')).to_be_disabled()
        for width in (320, 360, 833, 1280, 1440, 1920):
            self.page.set_viewport_size({'width': width, 'height': 780})
            self.assert_page_fits()
            if width in (320, 1920):
                scroller = self.page.get_by_role('region', name='Канали ARGB', exact=True).filter(has=table).last
                self.assertTrue(scroller.evaluate('(node, narrow) => (node.scrollWidth > node.clientWidth) === narrow', width == 320))
        name = table.get_by_label('ARGB 02 · Назва')
        visibility = table.get_by_label('ARGB 02 · Показувати на макеті')
        name.fill('Rear strip')
        self.page.get_by_role('button', name='Зберегти назви', exact=True).click()
        visibility.uncheck()
        expect(self.page.locator('#channel-summary')).to_contain_text('На макеті: 7 / 8')
        expect(rows.nth(1)).to_contain_text('Приховано')
        self.assertEqual([cmd for cmd in wire.commands if cmd.startswith('STRIPCFG?')], ['STRIPCFG? 1', 'STRIPCFG? 2'])
        self.assertFalse(any(cmd.startswith(('STRIP ', 'REVERSE ', 'BRIGHT ', 'OFF ', 'LEDCFG ')) for cmd in wire.commands))

        first.fill('45')
        second.check()
        self.page.once('dialog', lambda dialog: dialog.accept())
        with self.page.expect_response(lambda r: r.url.endswith('/api/lighting') and
                                       r.request.post_data_json.get('action') == 'channel_set') as response:
            self.page.locator('#channel-save-all').click()
        self.assertEqual(response.value.status, 200)
        self.assertEqual(response.value.request.post_data_json['value'], {'channel': 1, 'count': 45})
        self.assertEqual(response.value.request.headers['origin'], self.page.evaluate('location.origin'))
        self.assertTrue(response.value.request.headers['x-light-usb-session'])
        expect(self.page.locator('#channel-save-status')).to_contain_text('Запис зупинено на ARGB 02')
        expect(first).to_have_value('45')
        self.assertEqual(self.page.evaluate('channelDevices.get(1).count'), 45)
        expect(first).to_have_value('45')
        expect(second).to_be_checked()
        expect(rows.nth(1)).to_contain_text('Є зміни')
        expect(table.get_by_role('button', name='ARGB 01 · Зберегти в ESP32')).to_be_hidden()
        self.assertEqual(wire.strip, 'LEDS=45 REVERSE=0 BRIGHT=70')
        self.assertEqual(wire.other, 'LEDS=40 REVERSE=0 BRIGHT=91')
        wire.hold_other = False
        save = table.get_by_role('button', name='ARGB 02 · Зберегти в ESP32')
        expect(save).to_be_enabled()
        self.page.once('dialog', lambda dialog: dialog.accept())
        with self.page.expect_response(lambda r: r.url.endswith('/api/lighting') and
                                       r.request.post_data_json.get('action') == 'channel_set') as retry:
            save.click()
        self.assertEqual(retry.value.request.post_data_json['value'], {'channel': 2, 'reverse': True})
        expect(self.page.locator('#channel-save-status')).to_have_text('Збережено · ARGB 02')
        self.assertEqual(wire.other, 'LEDS=40 REVERSE=1 BRIGHT=91')
        self.assertEqual([cmd for cmd in wire.commands if cmd.startswith(('STRIP ', 'REVERSE ', 'BRIGHT ', 'OFF '))],
                         ['STRIP 1 45', 'REVERSE 2 1', 'REVERSE 2 1'])
        with self.page.expect_response('**/api/argb') as power:
            table.get_by_role('button', name='ARGB 01 · Живлення виходу').click()
        self.assertEqual(power.value.status, 200)
        self.assertEqual(power.value.request.post_data_json, dict(channel=1, kind='power', value=False))
        expect(rows.first).to_contain_text('Вимкнено')
        expect(table.get_by_label('ARGB 01 · Показувати на макеті')).to_be_checked()
        self.page.reload()
        self.page.get_by_role('button', name='Канали ARGB', exact=True).click()
        expect(name).to_have_value('Rear strip')
        expect(visibility).not_to_be_checked()
        self.assertEqual(self.page_errors, [])

    def test_pc_power_buttons_require_confirmation_and_send_scoped_actions(self):
        defaults = [0, 1, 2, 3, 19, 20, 21, 22]
        self.gpio_readback = dict(supported=True, writable=True, port='COM7', revision='sample',
                                  state='VALID', pending=False, allowed=[*defaults, 18, 23],
                                  configured=defaults, effective=defaults, verification=None,
                                  count=None, counts=[30] * 8, pc_configured=[18, 23],
                                  pc_effective=[18, 23], pwr_led_level=None, power_pulse=True)
        calls = []
        def power(route):
            calls.append(route.request.post_data_json)
            route.fulfill(json={'accepted': True, 'milliseconds': 2000 if calls[-1]['action'] == 'force' else 500})
        self.context.route('**/api/pc-power', power)
        self.open()
        self.page.get_by_role('button', name='Налаштування', exact=True).click()
        self.page.get_by_role('button', name='GPIO', exact=True).click()
        press = self.page.locator('#pc-power-press')
        force = self.page.locator('#pc-power-force')
        expect(press).to_be_enabled()
        self.page.once('dialog', lambda dialog: dialog.dismiss())
        press.click()
        self.assertEqual(calls, [])
        self.page.once('dialog', lambda dialog: dialog.accept())
        press.click()
        expect(self.page.locator('#pc-power-status')).to_have_text('Імпульс надіслано')
        expect(self.page.locator('#pc-power-status')).to_have_attribute('title', 'Стан живлення ПК не підтверджено.')
        self.page.once('dialog', lambda dialog: dialog.accept())
        with self.page.expect_response('**/api/pc-power'):
            force.click()
        expect(self.page.locator('#pc-power-status')).to_have_text('Імпульс надіслано')
        expect(self.page.locator('#pc-power-status')).to_have_attribute('title', 'Стан живлення ПК не підтверджено.')
        self.assertEqual(calls, [{'action': 'press', 'confirm': True}, {'action': 'force', 'confirm': True}])
        self.assertEqual(self.page_errors, [])

    def test_pc_sense_polarity_uses_real_feedback_and_guards_force_off(self):
        defaults = [0, 1, 2, 3, 19, 20, 21, 22]
        self.gpio_readback = dict(supported=True, writable=True, port='COM7', revision='sample',
                                  state='VALID', pending=False, allowed=[*defaults, 18, 23],
                                  configured=defaults, effective=defaults, verification=None,
                                  count=None, counts=[30] * 8, pc_configured=[18, 23],
                                  pc_effective=[18, 23], pwr_led_level=1, power_pulse=True,
                                  power_force_ms=5000,
                                  pc_state=dict(polarity='none', state='unknown', level=1))
        state = dict(supported=True, polarity='none', state='unknown', level=1)
        reads, saves, pulses = [], [], []

        def read(route):
            self.assertEqual(route.request.post_data_json, {})
            self.assertEqual(route.request.all_headers()['x-light-usb-session'], USB_SESSION)
            reads.append(route.request.post_data_json)
            route.fulfill(json=state)

        def save(route):
            self.assertEqual(route.request.all_headers()['x-light-usb-session'], USB_SESSION)
            saves.append(route.request.post_data_json)
            self.assertEqual(saves[-1], {'polarity': 'low'})
            state.update(polarity='low', state='unknown', level=None)
            route.fulfill(json=state)

        def power(route):
            pulses.append(route.request.post_data_json)
            self.assertEqual(pulses[-1], {'action': 'force', 'confirm': True})
            state.update(state='unknown', level=None)
            route.fulfill(json={'accepted': True, 'milliseconds': 5000})

        self.context.route('**/api/pc/state/read', read)
        self.context.route('**/api/pc/state/polarity', save)
        self.context.route('**/api/pc-power', power)
        self.open()
        self.page.get_by_role('button', name='Налаштування', exact=True).click()
        self.page.get_by_role('button', name='GPIO', exact=True).click()
        field = self.page.locator('#pc-sense-polarity')
        force = self.page.locator('#pc-power-force')
        expect(field).to_have_value('none')
        expect(force).to_be_disabled()
        expect(self.page.locator('#pc-sense-state')).to_have_text('Стан ПК невідомий')
        self.assert_page_fits()
        field.select_option('low')
        self.assertEqual(saves, [])
        self.assertEqual(pulses, [])
        with self.page.expect_response('**/api/pc/state/polarity'):
            self.page.locator('#pc-sense-save').click()
        expect(self.page.locator('#pc-sense-feedback')).to_have_text('Збережено')
        expect(force).to_be_disabled()
        state.update(state='off', level=1)
        expect(self.page.locator('#pc-sense-state')).to_have_text('ПК вимкнено', timeout=5500)
        expect(force).to_be_disabled()
        state.update(state='on', level=0)
        expect(self.page.locator('#pc-sense-state')).to_have_text('ПК увімкнено', timeout=5500)
        expect(force).to_be_enabled()
        expect(force).to_have_text('Примусове вимкнення · 5 с')
        self.assertEqual(pulses, [])
        self.page.once('dialog', lambda dialog: dialog.accept())
        with self.page.expect_response('**/api/pc-power'):
            force.click()
        expect(force).to_be_disabled(timeout=5500)
        self.assertEqual(len(pulses), 1)
        self.assertTrue(reads)
        self.assertEqual(self.page_errors, [])

    def test_gpio_table_keeps_configured_power_role_when_sense_is_unknown(self):
        from pc_app.tests.test_light_gpio import PinWire

        wire = PinWire()
        wire.pc_roles = wire.saved = True
        wire.pc_configured = wire.pc_effective = [18, 23]
        self.open_loopback(wire)
        self.page.get_by_role('button', name='Налаштування', exact=True).click()
        with self.page.expect_response('**/api/gpio') as initial:
            self.page.get_by_role('button', name='GPIO', exact=True).click()
        self.assertEqual(initial.value.status, 200)
        self.assertIsNone(initial.value.json()['pwr_led_level'])
        table = self.page.get_by_role('table', name='GPIO', exact=True)
        expect(table.get_by_role('row').filter(has_text='PWR_LED')).to_contain_text('Рівень: невідомо')
        expect(table.get_by_role('row').filter(has_text='PWR_SW')).to_contain_text('Високий імпеданс')
        self.assertFalse(any(command.startswith(('PINCFG SET', 'PC ')) for command in wire.commands))
        self.assertEqual(self.page_errors, [])

    def test_gpio_table_shows_status_led_and_saves_disabled_role_with_all_assignments(self):
        from pc_app.tests.test_light_gpio import PinWire

        wire = PinWire()
        defaults = [0, 1, 2, 3, 19, 20, 21, 22]
        wire.configured = wire.effective = defaults
        wire.pc_roles = wire.status_roles = wire.saved = True
        self.open_loopback(wire)
        self.page.get_by_role('button', name='Налаштування', exact=True).click()
        with self.page.expect_response('**/api/gpio') as initial:
            self.page.get_by_role('button', name='GPIO', exact=True).click()
        self.assertEqual(initial.value.status, 200)
        table = self.page.get_by_role('table', name='GPIO', exact=True)
        expect(table.locator('tbody tr')).to_have_count(11)
        row = table.get_by_role('row').filter(has_text='STATUS_LED')
        expect(row).to_contain_text('Індикація ESP32')
        expect(self.page.locator('#gpio-effective-status_led')).to_have_text('GPIO 8')
        status = row.get_by_label('STATUS_LED · GPIO')
        expect(status).to_have_value('8')
        expect(status.locator('option[value="8"]')).to_have_count(1)
        first = table.get_by_label('ARGB 1 · DATA GPIO')
        expect(first.locator('option[value="8"]')).to_have_count(0)
        status.select_option('0')
        expect(status).to_have_attribute('aria-invalid', 'true')
        expect(first).to_have_attribute('aria-invalid', 'true')
        expect(self.page.locator('#gpio-confirm')).to_have_count(0)
        save = self.page.locator('#gpio-save')
        expect(save).to_be_disabled()
        status.select_option('18')
        table.get_by_label('PWR_SW · GPIO').select_option('18')
        expect(row).to_contain_text('Дубль GPIO')
        table.get_by_label('PWR_SW · GPIO').select_option('-1')
        status.select_option('-1')
        expect(status).to_have_attribute('aria-invalid', 'false')
        with self.page.expect_response('**/api/gpio/map') as saved:
            save.click()
        self.assertEqual(saved.value.status, 200)
        self.assertEqual(saved.value.request.post_data_json,
                         dict(revision=initial.value.json()['revision'], pins=[*defaults, -1, -1, -1], confirm=True))
        self.assertEqual(saved.value.json()['status_configured'], [-1])
        self.assertEqual(saved.value.json()['status_effective'], [8])
        expect(row).to_contain_text('Очікує перезапуску')
        expect(status).to_be_disabled()
        expect(self.page.locator('#gpio-effective-status_led')).to_have_text('GPIO 8')
        self.assertEqual([cmd for cmd in wire.commands if cmd.startswith('PINCFG SET')],
                         ['PINCFG SETALL 0 1 2 3 19 20 21 22 -1 -1 -1'])
        self.assertEqual(self.page_errors, [])

    def test_gpio_table_saves_scoped_counts_and_one_complete_map_over_loopback(self):
        from pc_app.tests.test_light_gpio import PinWire

        wire = PinWire()
        defaults = [0, 1, 2, 3, 19, 20, 21, 22]
        wire.configured = wire.effective = defaults
        wire.saved = True
        self.open_loopback(wire)
        self.page.get_by_role('button', name='Налаштування', exact=True).click()
        with self.page.expect_response(lambda r: r.url.endswith('/api/gpio')) as initial:
            self.page.get_by_role('button', name='GPIO', exact=True).click()
        origin = self.page.evaluate('location.origin')
        session = initial.value.request.headers['x-light-usb-session']
        self.assertTrue(origin.startswith('http://127.0.0.1:'))
        self.assertEqual(initial.value.json()['configured'], defaults)
        table = self.page.get_by_role('table', name='GPIO', exact=True)
        rows = table.locator('tbody tr')
        expect(rows).to_have_count(8)
        expect(rows.last.get_by_role('rowheader')).to_have_text('ARGB 8')
        first_pin = self.page.get_by_label('ARGB 1 · DATA GPIO')
        second_pin = self.page.get_by_label('ARGB 2 · DATA GPIO')
        first = self.page.get_by_label('ARGB 1 · Кількість LED')
        last = self.page.get_by_label('ARGB 8 · Кількість LED')
        expect(first).to_have_value('0')
        expect(last).to_have_value('0')
        first_pin.select_option('1')
        expect(first_pin).to_have_attribute('aria-invalid', 'true')
        expect(second_pin).to_have_attribute('aria-invalid', 'true')
        expect(rows.first).to_contain_text('Дубль GPIO')
        expect(self.page.locator('#gpio-confirm')).to_have_count(0)
        save_map = self.page.locator('#gpio-save')
        expect(save_map).to_be_disabled()
        second_pin.select_option('0')
        expect(second_pin).to_have_attribute('aria-invalid', 'false')
        expect(self.page.locator('#gpio-effective-1')).to_have_text('GPIO 0')
        expect(rows.first).to_contain_text('ESP: GPIO 0')
        first.fill('12')
        last.fill('17')
        save_first = self.page.get_by_role('button', name='ARGB 1 · Зберегти LED')
        for width in (320, 360, 833, 1280):
            with self.subTest(width=width):
                self.page.set_viewport_size({'width': width, 'height': 780})
                self.assert_page_fits()
                self.assertTrue(table.evaluate('(node) => node.scrollWidth <= node.clientWidth'))
                if width in (320, 1280):
                    self.assertTrue(table.evaluate('(node, narrow) => (node.parentElement.scrollWidth > node.parentElement.clientWidth) === narrow', width == 320))
        self.assertFalse(any(cmd.startswith(('PINCFG ', 'STRIP ')) for cmd in wire.commands))

        wire.false_ack = True
        self.page.once('dialog', lambda dialog: dialog.accept())
        with self.page.expect_response(lambda r: r.url.endswith('/api/gpio/count')) as refused:
            save_first.click()
        self.assertEqual(refused.value.status, 409)
        expect(self.page.locator('#gpio-feedback')).to_contain_text('did not confirm the LED count')
        expect(save_first).to_be_enabled()  # Automatic reread, not an automatic retry.
        expect(first).to_have_value('12')
        expect(last).to_have_value('17')
        expect(rows.first).to_contain_text('ESP: 0')

        wire.false_ack = False
        self.page.once('dialog', lambda dialog: dialog.accept())
        with self.page.expect_response(lambda r: r.url.endswith('/api/gpio/count')) as count:
            save_first.click()
        self.assertEqual(count.value.status, 200)
        self.assertEqual(count.value.request.post_data_json | {'revision': None},
                         dict(revision=None, count=12, channel=1, confirm=True))
        self.assertEqual(count.value.json()['counts'], [12] + [0] * 7)
        expect(self.page.locator('#gpio-feedback')).to_contain_text('ARGB 1 · 12 LED')
        expect(first_pin).to_have_value('1')
        expect(last).to_have_value('17')
        expect(save_first).to_be_hidden()

        swapped = [1, 0, *defaults[2:]]
        with self.page.expect_response(lambda r: r.url.endswith('/api/gpio/map')) as saved:
            save_map.click()
        self.assertEqual(saved.value.status, 200)
        self.assertEqual(saved.value.request.post_data_json,
                         dict(revision=count.value.json()['revision'], pins=swapped, confirm=True))
        for response in (refused.value, count.value, saved.value):
            self.assertEqual(response.request.headers['origin'], origin)
            self.assertEqual(response.request.headers['x-light-usb-session'], session)
        expect(rows.first).to_contain_text('Очікує перезапуску')
        expect(rows.nth(1)).to_contain_text('Очікує перезапуску')
        expect(self.page.locator('#gpio-effective-1')).to_have_text('GPIO 0')
        expect(self.page.locator('#gpio-effective-2')).to_have_text('GPIO 1')
        expect(first_pin).to_be_disabled()
        expect(last).to_be_disabled()
        expect(self.page.locator('#gpio-reboot')).to_be_disabled()
        self.assertEqual(saved.value.json()['counts'], [12] + [0] * 7)
        self.assertEqual([cmd for cmd in wire.commands if cmd.startswith(('PINCFG ', 'STRIP ', 'REVERSE ', 'BRIGHT '))],
                         ['STRIP 1 12', 'STRIP 1 12', 'PINCFG SET 1 0 2 3 19 20 21 22'])
        self.assertEqual(self.page_errors, [])

    def test_auto_wifi_read_follows_recovered_argb_poll(self):
        from pc_app.tests.test_light_lighting import LightingWire

        class TruncatedPollWire(LightingWire):
            def write(self, payload):
                size = super().write(payload)
                if self.commands == ["PING", "ARGBSTATE?", "ARGBSTATE?"]:
                    self.out[-1] = b"ARGBSTATE_E"
                    self.mode = 2
                return size

        wire = TruncatedPollWire()
        self.open_loopback(wire)
        self.page.get_by_role("button", name="Канали ARGB", exact=True).click()
        expect(self.page.locator('#channel-table [data-output]').first).to_contain_text('Веселка')
        expect(self.page.locator("#settings-wifi-state")).to_have_attribute("title", re.compile('192.0.2.10'))
        self.assertEqual(wire.commands[:5], ["PING", "ARGBSTATE?", "ARGBSTATE?", "LEDS", "ARGBSTATE?"])
        expect(self.page.get_by_label('ARGB 01 · Кількість LED')).to_have_value('30')
        self.assertEqual([cmd for cmd in wire.commands if cmd not in {"ARGBSTATE?", "VERSION?"}],
                         ["PING", "LEDS", "WIFI CONFIG?", "STRIPCFG? 1", "ARGBSTATUS"])
        self.assertFalse(wire.closed)
        self.assertEqual(self.page_errors, [])

    def test_incomplete_usb_readback_offers_reconnect_not_gpio_setup(self):
        from pc_app.tests.test_light_transport import ControllerWire

        class TruncatedWire(ControllerWire):
            def write(self, payload):
                size = super().write(payload)
                if payload == b"ARGBSTATE?\n":
                    self.out[-1] = b"ARGBSTATE_END"
                return size

        wire = TruncatedWire()
        self.open_loopback(wire)
        self.page.get_by_role("button", name="Канали ARGB", exact=True).click()
        # The initial read and its one fenced retry each allow five seconds.
        expect(self.page.get_by_role("alert")).to_contain_text(
            "Incomplete USB reply line during ARGB readback.", timeout=15_000
        )
        expect(self.page.locator("#status")).to_have_text("Не підключено")
        expect(self.page.locator("#channel-note")).to_contain_text("Incomplete USB reply line")
        expect(self.page.get_by_role("button", name="Налаштувати GPIO")).to_be_hidden()
        self.page.get_by_role("button", name="Обрати підключення").click()
        expect(self.page.get_by_label("Порт або IP")).to_be_focused()
        expect(self.page.locator('#channel-table [data-leds]:disabled')).to_have_count(8)
        expect(self.page.locator('#channel-table [data-power]:disabled')).to_have_count(8)
        self.assertEqual(wire.commands, ["PING", "ARGBSTATE?", "LEDS", "ARGBSTATE?"])
        self.assertTrue(wire.closed)
        self.assertEqual(self.page_errors, [])

    def test_console_keeps_terminal_history_and_commands_without_removed_export_blocks(self):
        from pc_app.tests.test_light_diagnostics import DiagnosticsWire, PATH, SESSION_HEADER

        wire = DiagnosticsWire()
        self.open_loopback(wire)
        self.page.get_by_role('button', name='Налаштування', exact=True).click()
        self.assertNotIn('STATUSLED?', wire.commands)
        with self.page.expect_response(lambda response: response.url.endswith(PATH)) as response:
            self.page.get_by_role('button', name='Консоль', exact=True).click()
        panel = self.page.locator('#settings-console')
        self.assertEqual(response.value.status, 200)
        self.assertEqual(response.value.request.method, 'GET')
        self.assertEqual(response.value.request.headers[SESSION_HEADER.lower()], response.value.json()['session'])
        expect(panel.locator('#lighting-diagnostics-results')).to_have_count(0)
        expect(panel.get_by_role('link', name='Пакет підтримки (ZIP)', exact=True)).to_have_count(0)
        expect(panel.get_by_label('USB-команда ESP32')).to_be_visible()
        expect(panel.get_by_role('button', name='Надіслати')).to_be_visible()
        expect(panel.locator('#console-output')).to_contain_text('USB підключено: COM7')
        self.page.get_by_role('button', name='Консоль', exact=True).click()
        self.assertEqual(wire.commands.count('STATUSLED?'), 1)
        requests = []

        def command(route):
            requests.append(route.request.post_data_json)
            route.fulfill(json={'lines': ['LEDS 30 0 0 0 0 0 0 0']})

        self.page.route('**/api/diagnostics/command', command)
        panel.get_by_role('button', name='LEDS', exact=True).click()
        expect(panel.locator('#console-output')).to_contain_text('LEDS 30 0 0 0 0 0 0 0')
        self.assertEqual(requests, [{'command': 'LEDS', 'confirm': True}])
        box = panel.get_by_label('USB-команда ESP32')
        box.press('ArrowUp')
        expect(box).to_have_value('LEDS')
        self.assertTrue(panel.evaluate('(node) => node.scrollWidth <= node.clientWidth'))
        self.assertEqual(self.page_errors, [])

    def test_firmware_summary_rejects_a_delayed_reply_after_same_port_reconnect(self):
        pending = []
        replacement = '2' * 32
        path = '/api/firmware/version'

        def reply(version):
            return dict(version=version, serial='8', target='ESP32C6_LIGHT', usb='CDC', release=7)

        def route_read(route):
            session = route.request.headers['x-light-usb-session']
            if session == USB_SESSION:
                pending.append(route)
            else:
                self.assertEqual(session, replacement)
                route.fulfill(json=reply('14'))

        self.context.route(f'**{path}', route_read)
        self.page.clock.install()
        with self.page.expect_request(f'**{path}'):
            self.page.goto(ORIGIN)
        summary = self.page.locator('#controller-summary')
        expect(summary).to_contain_text('Зчитування…')

        self.state.update(session=replacement)  # No disconnected state and no change in COM name.
        with self.page.expect_response('**/api/state'):
            self.page.clock.run_for(2500)
        expect(summary).not_to_contain_text('Прошивка: 13')
        with self.page.expect_response(f'**{path}'):
            pending[0].fulfill(json=reply('13'))
        self.page.clock.run_for(100)
        expect(summary).to_contain_text('Прошивка: 14')
        expect(summary).not_to_contain_text('Прошивка: 13')

        self.state_unavailable = True
        with self.page.expect_response('**/api/state'):
            self.page.clock.run_for(2500)
        expect(summary).not_to_contain_text('Прошивка:')
        expect(self.page.locator('#firmware-version')).not_to_contain_text('Версія 14')
        self.assertEqual(self.posts, [])
        self.assertEqual(self.page_errors, [])

    def test_chromium_row_power_readback_through_loopback_server(self):
        from pc_app.tests.test_light_transport import ControllerWire

        wire = ControllerWire()
        self.open_loopback(wire)
        self.page.get_by_role('button', name='Канали ARGB', exact=True).click()
        row = self.page.get_by_role('row').filter(has=self.page.get_by_role('rowheader', name='ARGB 01'))
        power = row.get_by_role('button', name='ARGB 01 · Живлення виходу')
        expect(row.locator('[data-output]')).to_contain_text('Статичний колір')
        expect(power).to_have_text('Вимкнути')
        self.assertNotIn('OFF 1', wire.commands)
        for value, state, label in [(False, 'Вимкнено', 'Увімкнути'), (True, 'Статичний колір', 'Вимкнути')]:
            with self.page.expect_response('**/api/argb') as response:
                power.click()
            request = response.value.request
            self.assertEqual(response.value.status, 200)
            self.assertEqual(request.headers['origin'], self.page.evaluate('location.origin'))
            self.assertTrue(request.headers['x-light-usb-session'])
            self.assertEqual(request.post_data_json, dict(channel=1, kind='power', value=value))
            expect(row.locator('[data-output]')).to_contain_text(state)
            expect(power).to_have_text(label)
        self.page.get_by_role('button', name='Датчики', exact=True).click()
        expect(self.page.get_by_text('42,5 °C', exact=True)).to_be_visible()
        self.assertEqual([command for command in wire.commands if command not in {'PING', 'ARGBSTATE?', 'VERSION?'}],
                         ['STRIPCFG? 1', 'OFF 1', 'LED 1 1 2 3'])
        self.assertEqual(self.page_errors, [])

    def test_layout_save_through_loopback_server_and_intercepted_metadata(self):
        import zlib
        from pc_app.tests.test_light_layout import MetadataWire

        wire = MetadataWire()
        self.open_loopback(wire)
        self.open_geometry()
        self.page.get_by_label("Поворот LED, градуси", exact=True).fill("126")
        self.page.locator('#case-use-esp').click()
        expect(self.page.locator("#case-source")).to_be_hidden()
        expect(self.page.get_by_text("450 × 210 × 450 мм", exact=False)).to_be_visible()
        angle = self.page.get_by_label("Поворот LED, градуси", exact=True)
        angle.fill("213")
        self.assertFalse(any(cmd.startswith("META BEGIN") for cmd in wire.commands))
        self.page.get_by_role("button", name="Зберегти в ESP", exact=True).click()
        expect(self.page.locator("#case-source")).to_contain_text("Збережено")
        self.assertEqual([cmd.split()[1] for cmd in wire.commands if cmd.startswith(("META BEGIN", "META COMMIT"))],
                         ["BEGIN", "COMMIT"])
        settings = json.loads(zlib.decompress(wire.data))["settings"]
        self.assertEqual(json.loads(settings["caseLayoutV1"])["positions"][0][2], 213)
        self.assertEqual(settings["futureCooling"], "leave this exactly intact")
        self.page.get_by_role("button", name="Попередній", exact=True).click()
        expect(angle).to_have_value("126")
        self.assertEqual(self.page_errors, [])

    def test_lighting_effect_and_wifi_through_loopback_server_and_intercepted_serial(self):
        from pc_app.tests.test_light_lighting import LightingWire

        class PercentLightingWire(LightingWire):
            def write(self, payload):
                if payload == b'FX SET 1 20 1 2 3 4 5 6 5 82 1\n':
                    self.commands.append(payload.decode('ascii').strip())
                    self.fx = 'MODE=20 R1=1,2,3 R2=4,5,6 SPEED=5 BRIGHT=82 DIR=1 BOOT=0 ACTIVE=1 GROUP=0'
                    self.out.append(b'OK FX\n')
                    return len(payload)
                return super().write(payload)

        # Exercise navigation within the 2.5-second Wi-Fi cache window even on
        # slow runners. The separate network-tab test advances past expiry.
        self.page.clock.set_fixed_time("2026-01-15T12:00:00Z")
        wire = PercentLightingWire()
        self.open_loopback(wire)
        self.page.get_by_role('radio', name='Усі зони').check()
        self.page.get_by_role('button', name='Канали ARGB', exact=True).click()
        count = self.page.get_by_label('ARGB 01 · Кількість LED')
        expect(count).to_have_value('30')
        count.fill('45')
        self.select_zone(2)
        expect(self.page.get_by_label('Зона макета')).to_have_value('2')
        expect(self.page.get_by_role('radio', name='Ця зона')).to_be_checked()
        expect(self.page.get_by_label('Ефект', exact=True)).to_be_visible()
        self.page.get_by_role('button', name='Канали ARGB', exact=True).click()
        expect(count).to_have_value('45')
        self.select_zone(1)
        expect(self.page.get_by_label('Зона макета')).to_have_value('1')
        self.assertFalse(any(cmd.startswith(('FX SET ', 'LED ', 'BRIGHT ')) for cmd in wire.commands))
        self.page.get_by_label("Ефект", exact=True).select_option("native:20")
        for key, value in (("primary", "#010203"), ("secondary", "#040506"), ("speed", "5")):
            self.page.locator(f"#case-native-{key}").fill(value)
        self.page.locator('#case-native-bright').evaluate("""input => {
          input.value = '32';
          input.dispatchEvent(new Event('input', {bubbles: true}));
        }""")
        expect(self.page.locator('#case-native-bright')).to_have_attribute('aria-valuetext', '32%')
        self.page.locator("#case-native-direction").select_option("1")
        expect(self.page.locator("#settings-wifi-state")).to_have_attribute("title", re.compile('192.0.2.10'))
        self.assertEqual([cmd for cmd in wire.commands if cmd.startswith("WIFI ")], ["WIFI CONFIG?"])
        self.assertNotIn("OTA?", wire.commands)
        self.page.get_by_role("button", name="Застосувати ефект", exact=True).click()
        expect(self.page.locator("#case-effect-note")).to_contain_text("Застосовано")
        self.assertIn("FX SET 1 20 1 2 3 4 5 6 5 82 1", wire.commands)
        self.page.get_by_role("button", name="OpenRGB / мережа", exact=True).click(timeout=10000)
        expect(self.page.locator("#lighting-network-status")).to_contain_text("192.0.2.10")
        self.assertEqual([cmd for cmd in wire.commands if cmd.startswith("WIFI ")], ["WIFI CONFIG?"])
        self.assertEqual(self.page_errors, [])

    def test_group_boot_stays_separate_from_live_apply(self):
        from pc_app.tests.test_light_lighting import LightingWire

        wire = LightingWire()
        self.open_loopback(wire)
        self.open_geometry()
        self.page.get_by_label("Поворот LED, градуси", exact=True).fill("0")
        add_group = self.page.get_by_role("button", name="+ Група", exact=True)
        add_group.click()
        add_group.click()
        expect(self.page.get_by_label("Назва групи")).to_have_value("Група 03")
        self.page.get_by_label("Схема · LED", exact=True).select_option("11")
        self.page.get_by_role("button", name="+ Додати перший канал", exact=True).click()
        self.page.locator('#case-group-boot').check()
        self.assertFalse(any(cmd.startswith("FXGROUP ") for cmd in wire.commands))
        self.page.locator('#case-group-apply').click()
        expect(self.page.locator("#case-group-note")).to_contain_text("Є зміни")
        self.assertFalse(any(cmd.startswith("FXGROUP SAVE ") for cmd in wire.commands))
        self.page.locator('#case-group-save').click()
        expect(self.page.locator("#case-group-note")).to_contain_text("Збережено")
        self.assertIn("FXGROUP SAVE 3 1", wire.commands)
        self.assertEqual(self.page_errors, [])


if __name__ == "__main__":
    unittest.main()
