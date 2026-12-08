"""Approved Light UI assets and console contract over the real loopback server."""
from contextlib import closing
from html.parser import HTMLParser
import http.client
import json
from threading import Thread
import unittest

from pc_app.light.server import STATIC, create_server
from pc_app.light.transport import LightSerial
from pc_app.tests.test_light_raw_console import Wire


class Dependencies(HTMLParser):
    def __init__(self):
        super().__init__()
        self.styles = []
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'script' and attrs.get('src'):
            self.scripts.append(attrs['src'])
        if tag == 'link' and attrs.get('rel') == 'stylesheet':
            self.styles.append(attrs['href'])


class LightUiHttpTest(unittest.TestCase):
    def setUp(self):
        self.wire = Wire()
        self.controller = LightSerial(lambda: [{'device': 'COM7'}], lambda _: self.wire, timeout=.02)
        self.server = create_server(self.controller, port=0)
        thread = Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01})
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.controller.disconnect)

    def request(self, path, body=None, *, headers_only=False, **headers):
        defaults = {'Origin': self.server.origin}
        payload = json.dumps(body).encode('utf-8') if body is not None else None
        if body is not None:
            defaults['Content-Type'] = 'application/json'
        if headers_only:
            # Session rejection must complete before the body is read. A late
            # body after HTTP/1.0 close can reset Windows TCP before readback.
            defaults['Content-Length'] = str(len(payload))
        with closing(http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=4)) as client:
            client.request('GET' if body is None else 'POST', path,
                           None if headers_only else payload,
                           {**defaults, **headers})
            response = client.getresponse()
            return response.status, dict(response.getheaders()), response.read()

    def connect(self):
        self.controller.connect('COM7')
        self.wire.commands.clear()
        return {'X-Light-USB-Session': self.controller.state()['session']}

    def test_actual_document_loads_the_entire_local_3d_ui_without_demo_adapters(self):
        status, _, html = self.request('/')
        self.assertEqual(status, 200)
        page = Dependencies()
        page.feed(html.decode('utf-8'))
        self.assertIn('/case-3d.css', page.styles)
        self.assertIn('/case-3d.js', page.scripts)
        self.assertLess(page.scripts.index('/case-3d.js'), page.scripts.index('/app.js'))
        self.assertFalse(any('demo-' in path for path in page.styles + page.scripts))
        for path in page.styles + page.scripts:
            with self.subTest(path=path):
                status, headers, body = self.request(path)
                self.assertEqual(status, 200)
                self.assertEqual(body, (STATIC / path.removeprefix('/')).read_bytes())
                self.assertEqual(headers['Content-Type'], 'text/css; charset=utf-8' if path.endswith('.css')
                                 else 'text/javascript; charset=utf-8')
                self.assertEqual(headers['Cache-Control'], 'no-store')
                self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(self.wire.commands, [])

    def test_static_routes_remain_fixed_and_same_origin(self):
        for path in ('/demo-core.js', '/demo-lighting.js', '/../server.py', '/case-3d.js?source=raw'):
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 404)
        self.assertEqual(self.request('/case-3d.js', Origin='https://example.test')[0], 403)
        self.assertEqual(self.wire.commands, [])

    def test_terminal_payload_returns_fenced_lines_and_leaves_typed_reads_usable(self):
        session = self.connect()
        status, _, body = self.request('/api/diagnostics/command', {'command': 'HELLO', 'confirm': True}, **session)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {'lines': ['first', 'ERR rejected', 'last']})
        self.assertEqual(self.wire.commands.count('HELLO'), 1)
        self.assertEqual(sum(command.startswith('CONSOLE_SYNC ') for command in self.wire.commands), 1)
        status, _, body = self.request('/api/diagnostics/console', {'operation': 'led_counts'}, **session)
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(body)['counts']), 8)

    def test_terminal_invalid_confirmation_line_and_session_never_reach_the_wire(self):
        session = self.connect()
        for payload in ({'command': 'HELLO', 'confirm': False},
                        {'command': 'HELLO\nPC FORCE', 'confirm': True},
                        {'command': 'HELLO', 'confirm': True, 'extra': 1}):
            with self.subTest(payload=payload):
                self.assertEqual(self.request('/api/diagnostics/command', payload, **session)[0], 400)
        payload = {'command': 'HELLO', 'confirm': True}
        self.assertEqual(self.request('/api/diagnostics/command', payload, headers_only=True)[0], 400)
        self.assertEqual(self.request('/api/diagnostics/command', payload, headers_only=True,
                                     **{'X-Light-USB-Session': 'a' * 32})[0], 409)
        # The server may independently poll lighting while processing HTTP.
        self.assertTrue(all(command == 'ARGBSTATE?' for command in self.wire.commands), self.wire.commands)


if __name__ == '__main__':
    unittest.main()
