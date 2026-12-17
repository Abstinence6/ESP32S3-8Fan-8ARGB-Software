"""Offline release catalog and trust-boundary checks."""
from hashlib import sha256
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

from pc_app.light import release_updates as releases
from pc_app.tests.test_light_firmware_update import app, ELF


def bare_pe():
    data = bytearray(1024)
    data[:2] = b'MZ'
    struct.pack_into('<I', data, 0x3c, 128)
    struct.pack_into('<4sHH12xHHH', data, 128, b'PE\0\0', 0x8664, 1, 240, 2, 0x20b)
    return bytes(data)


def pe(version='2.0.0', commit='a' * 40):
    """Minimal x64 fixture with a standard resource tree; never executable."""
    def wide(text):
        return (text + '\0').encode('utf-16-le')

    def pad(data):
        return data + b'\0' * (-len(data) % 4)

    def block(key, value=b'', children=b'', text=False):
        payload = pad(b'\0' * 6 + wide(key)) + pad(value) + children
        return struct.pack('<HHH', len(payload), len(value) // (2 if text else 1), int(text)) + payload[6:]

    major, minor, patch = map(int, version.split('.'))
    ms, ls = major << 16 | minor, patch << 16
    fixed = struct.pack('<13I', 0xFEEF04BD, 0x10000, ms, ls, ms, ls, 0x3f, 0, 0x40004, 1, 0, 0, 0)
    strings = b''.join(block(key, wide(value), text=True) for key, value in {
        'ProductName': 'FanARGBLight', 'OriginalFilename': 'FanARGBLight.exe',
        'FileVersion': version, 'ProductVersion': version, 'SourceCommit': commit,
    }.items())
    body = block('VS_VERSION_INFO', fixed, block('StringFileInfo', children=block('040904B0', children=strings, text=True), text=True))
    data = bytearray(bare_pe().ljust(2048, b'\0'))
    struct.pack_into('<II', data, 128 + 24 + 32, 0x1000, 512)  # alignment
    struct.pack_into('<II', data, 128 + 24 + 56, 0x2000, 512)  # image and headers
    struct.pack_into('<I', data, 128 + 24 + 108, 16)
    struct.pack_into('<II', data, 128 + 24 + 112 + 16, 0x1000, 88 + len(body))
    struct.pack_into('<8s6I2HI', data, 128 + 264, b'.rsrc', 1536, 0x1000, 1536, 512, 0, 0, 0, 0, 0x40000040)
    for offset, id_, child in ((0, 16, 24), (24, 1, 48), (48, 1033, 72)):
        struct.pack_into('<IIHHHHII', data, 512 + offset, 0, 0, 0, 0, 0, 1, id_, child | (0x80000000 if offset < 48 else 0))
    struct.pack_into('<IIII', data, 512 + 72, 0x1000 + 88, len(body), 1200, 0)
    data[512 + 88:512 + 88 + len(body)] = body
    return bytes(data)


def fixture(channel, version, data, **fields):
    tag = channel.prefix + version
    base = f'https://github.com/{channel.repo}/releases'
    manifest = {'schema': 1, 'repo': channel.repo, 'tag': tag, 'component': channel.key,
                'version': version, 'commit': 'a' * 40, 'file': channel.asset,
                'size': len(data), 'sha256': sha256(data).hexdigest(), 'board': channel.board,
                'transport': channel.transport, **fields}
    manifest = json.dumps(manifest).encode()
    def asset(name, raw):
        return {'name': name, 'size': len(raw), 'state': 'uploaded',
                'browser_download_url': f'{base}/download/{tag}/{name}'}
    release = {'tag_name': tag, 'html_url': f'{base}/tag/{tag}', 'draft': False,
               'prerelease': False, 'published_at': '2026-12-06T12:00:00Z',
               'assets': [asset(channel.asset, data), asset(channel.manifest, manifest)]}
    return release, {item['browser_download_url']: raw for item, raw in zip(release['assets'], (data, manifest))}


class Catalog(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.channel = releases.WINDOWS
        self.calls = []
        self.values = {}
        self.rows = []

    def add(self, version, data=None, **fields):
        row, blobs = fixture(self.channel, version, data or pe(version), **fields)
        self.rows.append(row)
        self.values.update(blobs)
        return row

    def fetch(self, url, limit, deadline):
        self.calls.append(url)
        return json.dumps(self.rows).encode() if url.startswith('https://api.github.com/') else self.values[url]

    def check(self, current='1.0.0'):
        return releases.discover(self.channel, current, self.path, fetch=self.fetch)

    def test_selects_newest_compatible_stable_not_first_or_s3_and_reuses_cache(self):
        self.rows.append({'tag_name': 'v99.0.0'})
        self.add('2.0.0')
        self.add('1.10.0')
        self.add('10.0.0')['prerelease'] = True
        first = self.check()
        assert first is not None
        self.assertEqual(first.release.version, '2.0.0')
        self.assertEqual(first.path.read_bytes(), pe())
        self.calls.clear()
        cached = self.check()
        assert cached is not None
        self.assertEqual(cached.path, first.path)
        self.assertFalse(any(url.endswith('.exe') for url in self.calls))

    def test_wrong_url_cannot_be_requested(self):
        row = self.add('2.0.0')
        row['assets'][0]['browser_download_url'] = 'https://example.invalid/FanARGBLight.exe'
        self.assertIsNone(self.check())
        self.assertEqual(self.calls, [self.channel.api])

    def test_invalid_highest_hash_is_not_published_or_downgraded(self):
        bad = self.add('3.0.0')
        self.values[bad['assets'][0]['browser_download_url']] = pe('3.0.0')[:-1] + b'x'
        self.add('2.0.0')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            self.check()
        self.assertFalse(list(self.path.glob('*.exe')))

    def test_api_asset_digest_must_agree_with_manifest_when_present(self):
        row = self.add('2.0.0')
        row['assets'][0]['digest'] = 'sha256:' + '1' * 64
        with self.assertRaisesRegex(ValueError, 'checksum'):
            self.check()
        self.assertFalse(any(url.endswith('.exe') for url in self.calls))

    def test_known_floor_and_persistent_replay_protection(self):
        self.add('3.0.0')
        self.assertIsNone(self.check('3.0.0'))
        result = self.check()
        assert result is not None
        self.assertEqual(result.release.version, '3.0.0')
        self.rows.clear()
        self.add('2.0.0')
        self.assertIsNone(self.check())
        self.rows.clear()
        self.add('3.0.0', pe('3.0.0')[:-1] + b'x')
        with self.assertRaisesRegex(ValueError, 'replaced'):
            self.check()

    def test_unknown_build_and_unsafe_redirects_fail_closed(self):
        self.add('3.0.0')
        self.assertIsNone(self.check('development'))
        self.assertEqual(self.calls, [])
        for url in ('http://release-assets.githubusercontent.com/github-production-release-asset/a',
                    'https://release-assets.githubusercontent.com.evil.example/github-production-release-asset/a',
                    'https://release-assets.githubusercontent.com:443/github-production-release-asset/a',
                    'https://api.github.com/repos/other/private'):
            self.assertFalse(releases.asset_redirect(url), url)
        self.assertTrue(releases.asset_redirect('https://release-assets.githubusercontent.com/github-production-release-asset/a?sig=xyz'))

    def test_zip_never_downloaded_or_extracted(self):
        self.add('2.0.0', b'PK\x03\x04../../outside'.ljust(1024, b'\0'))
        with self.assertRaisesRegex(ValueError, 'x64 Windows EXE'):
            self.check()
        self.assertFalse(list(self.path.glob('*.exe')))

    def test_correct_hash_does_not_make_wrong_windows_resource_eligible(self):
        self.add('2.0.0', pe('2.0.0', commit='b' * 40))
        with self.assertRaisesRegex(ValueError, 'native Light identity'):
            self.check()
        self.assertFalse(list(self.path.glob('*.exe')))

    def test_waveshare_app_identity_connector_signature_and_counter(self):
        from pc_app.light import firmware_update as firmware
        self.channel = channel = releases.FIRMWARE['native_usb']
        key = ec.generate_private_key(ec.SECP256R1())
        publisher = key.public_key().public_bytes(serialization.Encoding.X962,
                                                  serialization.PublicFormat.UncompressedPoint).hex()

        def add(raw, signature_valid=True):
            self.rows.clear()
            r, s = utils.decode_dss_signature(key.sign(raw if signature_valid else b'wrong', ec.ECDSA(hashes.SHA256())))
            self.add('4', raw, elf=ELF, pin_map='ff' * 8, signature=f'{r:064x}{s:064x}', image='app-only')

        raw = app(release=4, board=firmware.BOARD_MARKER)

        def discover(current='3'):
            return releases.discover(channel, current, self.path, pin_map='ff' * 8, publisher=publisher, fetch=self.fetch)

        # A generic C6 can carry the same legacy connector, GPIO map and release counter.
        add(app(release=4))
        with self.assertRaisesRegex(ValueError, 'board/connector'):
            discover()
        add(app('uart', release=4, board=firmware.BOARD_MARKER))
        with self.assertRaisesRegex(ValueError, 'board/connector'):
            discover()
        add(raw, signature_valid=False)
        with self.assertRaisesRegex(ValueError, 'signature does not verify'):
            discover()
        add(raw)
        result = discover()
        assert result is not None
        self.assertEqual(result.path.read_bytes(), raw)
        self.assertIsNone(discover('4'))


    def test_unsigned_c6_release_needs_no_publisher_but_checks_identity(self):
        from pc_app.light import firmware_update as firmware
        self.channel = channel = releases.FIRMWARE['native_usb']
        raw = app(release=4, board=firmware.BOARD_MARKER)
        self.add('4', raw, elf=ELF, pin_map='ff' * 8, signature='', image='app-only')
        result = releases.discover(channel, '3', self.path, pin_map='ff' * 8, publisher='', fetch=self.fetch)
        self.assertEqual(result.path.read_bytes(), raw)
        self.assertIsNone(releases.discover(channel, '4', self.path, pin_map='ff' * 8, publisher='', fetch=self.fetch))
        with self.assertRaises(ValueError):
            releases.verify(channel, result.release, raw[:-1] + bytes([raw[-1] ^ 1]))


class ReleaseWorkflow(unittest.TestCase):
    def test_stalled_fetch_enters_unavailable_and_does_not_admit_late_result(self):
        from threading import Event
        from unittest.mock import patch

        started, finish = Event(), Event()
        root = Path(self.enterContext(TemporaryDirectory()))
        row, assets = fixture(releases.WINDOWS, '2.0.0', pe())

        def fetch(url, limit, deadline):
            if url == releases.WINDOWS.api:
                started.set()
                if not finish.wait(3):
                    raise TimeoutError
                return json.dumps([row]).encode()
            return assets[url]

        poll = releases.ReleasePoll(releases.WINDOWS, root, fetch)
        target = ('1.0.0',)
        poll.poll(target)
        worker = poll.worker
        assert worker is not None
        try:
            self.assertTrue(started.wait(2))
            self.assertEqual(poll.status()['state'], 'checking')
            with patch.object(releases.time, 'monotonic', return_value=poll.worker_deadline):
                poll.poll(target)
            self.assertEqual(poll.status()['state'], 'unavailable')
        finally:
            finish.set()
            worker.join(3)
        self.assertIsNone(poll.available())
        self.assertEqual(poll.status()['state'], 'unavailable')
        self.assertFalse((root / releases.WINDOWS.asset).exists())

    def test_loopback_windows_only_stages_after_same_origin_exact_confirmation(self):
        from http.client import HTTPConnection
        from threading import Event, Thread
        from pc_app.light.server import create_server
        from pc_app.light.transport import LightSerial
        from pc_app.light.update_flow import Updates
        from pc_app.tests.test_light_firmware_update import UpdateWire

        root = Path(self.enterContext(TemporaryDirectory()))
        candidate = pe('2.2.0')
        row, assets = fixture(releases.WINDOWS, '2.2.0', candidate)
        fetched, launched = Event(), Event()

        def fetch(url, limit, deadline):
            if url == releases.WINDOWS.api:
                fetched.set()
                return json.dumps([row]).encode()
            return assets[url]

        def prepare(target, copy):
            return root, copy(root / 'staged.exe')

        def launch(stage, target, digest, *, restart_args):
            self.assertEqual(restart_args, ('--openrgb',))
            self.assertEqual((stage / 'staged.exe').read_bytes(), candidate)
            self.assertEqual(digest, sha256(candidate).hexdigest())
            launched.set()

        updates = Updates(root, fetch=fetch, current=lambda: '1.0.0', prepare=prepare, launch=launch,
                          restart_args=('--openrgb',))
        controller = LightSerial(lambda: [{'device': 'COM7'}], lambda _: UpdateWire())
        controller.connect('COM7')
        self.addCleanup(controller.disconnect)
        with create_server(controller, port=0, updates=updates) as server:
            worker = Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
            worker.start()

            def call(path, payload=None, origin=None, *, headers_only=False):
                conn = HTTPConnection('127.0.0.1', server.server_port, timeout=3)
                try:
                    body = payload.encode('utf-8') if isinstance(payload, str) else payload
                    headers = {'Origin': origin or server.origin, 'Content-Type': 'application/json'}
                    if headers_only:
                        # Header rejection must not wait for a body. Sending it
                        # after HTTP/1.0 close can reset Windows TCP readback.
                        headers['Content-Length'] = str(len(body))
                    conn.request('GET' if payload is None else 'POST', path,
                                 None if headers_only else body, headers)
                    response = conn.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    conn.close()

            try:
                self.assertTrue(fetched.wait(3))
                state = {}
                for _ in range(50):
                    status, state = call('/api/state')
                    self.assertEqual(status, 200)
                    if state['updates']['windows']['state'] == 'ready':
                        break
                self.assertEqual(state['updates']['windows']['state'], 'ready')
                self.assertFalse((root / 'staged.exe').exists())
                accepted = json.dumps({'version': '2.2.0', 'digest': sha256(candidate).hexdigest()})
                self.assertEqual(call('/api/releases/windows', accepted, 'http://other.test',
                                      headers_only=True)[0], 403)
                self.assertEqual(call('/api/releases/windows', accepted.replace('2.2.0', '9.0.0'))[0], 409)
                self.assertFalse(launched.is_set())
                try:
                    from playwright.sync_api import expect, sync_playwright  # pyright: ignore[reportMissingImports]
                except ImportError:
                    self.assertEqual(call('/api/releases/windows', accepted)[0], 202)
                else:
                    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
                        page = browser.new_page()
                        page.goto(server.origin)
                        button = page.locator('#windows-update-install')
                        expect(button).to_be_enabled()
                        page.once('dialog', lambda dialog: dialog.dismiss())
                        button.click()
                        self.assertFalse(launched.is_set())
                        page.once('dialog', lambda dialog: dialog.accept())
                        with page.expect_response(lambda res: res.url.endswith('/api/releases/windows')) as response:
                            button.click()
                        self.assertEqual(response.value.status, 202)
                        self.assertNotIn('x-light-usb-session', response.value.request.all_headers())
                self.assertTrue(launched.wait(3))
                worker.join(3)
                self.assertFalse(worker.is_alive())
            finally:
                if worker.is_alive():
                    server.shutdown()
                    worker.join(3)

    def test_startup_ack_requires_exact_content_on_real_loopback(self):
        from threading import Thread
        from unittest.mock import patch
        from pc_app.light.server import ASSETS, STATIC, create_server
        from pc_app.light.update_flow import prove_startup

        with create_server(port=0) as server:
            thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
            thread.start()
            try:
                assets = {route: (STATIC / name).read_bytes() for route, (name, _) in ASSETS.items()}
                with patch('pc_app.windows_updater.acknowledge_startup') as ack:
                    self.assertFalse(prove_startup(server.origin, Path('stage'), 'nonce', {'/': b'not our HTML'}, lambda: None))
                    ack.assert_not_called()
                    self.assertFalse(prove_startup(server.origin, Path('stage'), 'nonce',
                                                   {**assets, '/case-3d.js': b'not our renderer'}, lambda: None))
                    ack.assert_not_called()
                    self.assertTrue(prove_startup(server.origin, Path('stage'), 'nonce', assets, lambda: None))
                    ack.assert_called_once()
            finally:
                server.shutdown()
                thread.join(3)

    def test_startup_proof_persists_failed_route_for_recovery(self):
        from threading import Thread
        from unittest.mock import Mock, patch
        from pc_app.light.server import create_server
        from pc_app.light.update_flow import prove_startup
        from pc_app.light.transport import LightSerial

        with TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / 'FanARGBLight.exe'
            target.write_bytes(b'MZ-test')
            stage = root / '.fanargb-update-abcdefgh'
            stage.mkdir()
            with create_server(LightSerial(Mock(return_value=[]), Mock()), port=0) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    shutdown = Mock()
                    with patch('pc_app.light.update_flow.sys.executable', str(target)):
                        self.assertFalse(prove_startup(server.origin, stage, 'nonce',
                                                       {'/app.js': b'incorrect'}, shutdown))
                    shutdown.assert_called_once()
                    self.assertIn('/app.js', (stage / 'startup-error.txt').read_text(encoding='utf-8'))
                finally:
                    server.shutdown()
                    thread.join(3)

    def test_verification_is_not_blocked_by_background_device_service(self):
        from contextlib import closing
        from http.client import HTTPConnection
        from threading import Event, Thread
        from unittest.mock import Mock, patch
        from pc_app.light.server import ASSETS, STATIC, create_server
        from pc_app.light.transport import LightSerial
        from pc_app.light.update_flow import prove_startup

        # Real HTTP owner, with the USB/LAN service delayed beyond the proof's
        # per-request timeout. The old loop attempts that service between assets.
        release_service, service_called = Event(), Event()
        def slow_service():
            service_called.set()
            release_service.wait(8)

        with create_server(LightSerial(Mock(return_value=[]), Mock()), port=0) as server:
            server.verifying_startup = True
            with patch.object(server.lan, 'service', side_effect=slow_service), \
                 patch('pc_app.windows_updater.acknowledge_startup') as ack:
                thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
                thread.start()
                try:
                    assets = {route: (STATIC / name).read_bytes() for route, (name, _) in ASSETS.items()}
                    self.assertTrue(prove_startup(server.origin, Path('stage'), 'nonce', assets, lambda: None),
                                    'replacement startup proof timed out while device service was blocked')
                    ack.assert_called_once()
                    self.assertFalse(service_called.is_set())
                    with closing(HTTPConnection('127.0.0.1', server.server_port, timeout=3)) as connection:
                        connection.request('POST', '/api/connect', '{}',
                                           {'Origin': server.origin, 'Content-Type': 'application/json'})
                        response = connection.getresponse()
                        self.assertEqual(response.status, 409)
                        response.read()
                    release_service.set()
                    server.verifying_startup = False
                    self.assertTrue(service_called.wait(1), 'normal device service did not resume')
                finally:
                    release_service.set()
                    server.shutdown()
                    thread.join(3)

    def test_chromium_signed_release_usb_and_ota_only_after_confirmation(self):
        from contextlib import ExitStack
        from threading import Thread
        from unittest.mock import patch
        from pc_app.light import firmware_update as firmware
        from pc_app.light.server import create_server
        from pc_app.light.transport import LightSerial
        from pc_app.light.update_flow import Updates
        from pc_app.tests.test_light_firmware_update import UpdateWire
        try:
            from playwright.sync_api import expect, sync_playwright  # pyright: ignore[reportMissingImports]
        except ImportError:
            self.skipTest('Playwright is not installed')

        for method in ('usb', 'ota'):
            with self.subTest(method=method), ExitStack() as stack:
                root = Path(stack.enter_context(TemporaryDirectory()))
                # Fake serial handles cannot toggle DTR. The actual 18 s boot
                # window and reopen exclusion have separate maintenance tests.
                boot_wait = stack.enter_context(patch.object(firmware, 'wait_usb_boot_window'))
                key = ec.generate_private_key(ec.SECP256R1())
                public = key.public_key().public_bytes(serialization.Encoding.X962,
                                                       serialization.PublicFormat.UncompressedPoint).hex()
                raw = app(release=2, board=firmware.BOARD_MARKER)
                r, s = utils.decode_dss_signature(key.sign(raw, ec.ECDSA(hashes.SHA256())))
                signature = f'{r:064x}{s:064x}'
                channel = releases.FIRMWARE['native_usb']
                row, assets = fixture(channel, '2', raw, elf=ELF, pin_map='ff' * 8,
                                      signature=signature, image='app-only')
                first = UpdateWire(elf='ab' * 32, trusted=True, ota_ip='192.168.44.14')
                new_slot = '0x10000' if method == 'ota' else '0x150000'
                second = UpdateWire(running=new_slot, trusted=True, ota_ip='192.168.44.14')
                for wire in (first, second):
                    wire.ota += f' BOARD={releases.BOARD} PUBLISHER={public}'
                ports = iter((first, second))
                controller = LightSerial(lambda: [{'device': 'COM7', 'label': 'Fixture'}], lambda _: next(ports),
                                         timeout=.03, firmware_reconnect_timeout=1)
                controller.connect('COM7')
                stack.callback(controller.disconnect)
                stack.callback(controller.wait_for_firmware)
                writes = []

                def fetch(url, limit, deadline):
                    return json.dumps([row]).encode() if url == channel.api else assets[url]

                def flash(port, target, image, phase):
                    writes.append(('usb', port, target.board, image.data))

                def send(address, image, sig, window):
                    writes.append(('ota', str(address), sig, image.data))

                server = stack.enter_context(create_server(controller, port=0, usb_flash=flash, ota_send=send,
                                                           updates=Updates(root, fetch=fetch, current=lambda: None)))
                thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
                thread.start()
                stack.callback(thread.join, 3)
                stack.callback(server.shutdown)
                browser = stack.enter_context(sync_playwright()).chromium.launch()
                stack.callback(browser.close)
                page = browser.new_page(viewport={'width': 375, 'height': 800})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(server.origin)
                page.get_by_role('button', name='Налаштування', exact=True).click()
                page.get_by_role('button', name='Прошивка', exact=True).click()
                button = page.locator(f'#firmware-release-{method}')
                expect(button).to_be_enabled(timeout=7000)
                expect(page.locator('#firmware-file')).not_to_be_visible()
                expect(page.locator('#firmware-sha')).not_to_be_visible()
                self.assertEqual(writes, [])
                self.assertNotIn('OTA ARM', first.commands)
                inspect_path = f'{server.origin}/api/releases/firmware/inspect'
                apply_path = f'{server.origin}/api/releases/firmware/apply'
                state = page.request.get(f'{server.origin}/api/state').json()
                session = state['usb_session']
                self.assertRegex(session, r'^[0-9a-f]{32}$')
                headers = {'Origin': server.origin, 'X-Light-USB-Session': session}
                offer = page.request.post(inspect_path, headers=headers, data={'method': method})
                self.assertEqual(offer.status, 200)
                selection = {'token': offer.json()['token']}
                stale = ('1' if session[0] == '0' else '0') + session[1:]
                rejected = page.request.post(apply_path, headers={**headers, 'X-Light-USB-Session': stale}, data=selection)
                self.assertEqual(rejected.status, 409)
                self.assertIn('USB connection changed', rejected.json()['error'])
                cache_file, = root.rglob(channel.asset)
                cache_file.write_bytes(b'not the verified image')
                rejected = page.request.post(apply_path, headers=headers, data=selection)
                self.assertEqual(rejected.status, 409)
                self.assertIn('failed re-verification', rejected.json()['error'])
                cache_file.write_bytes(raw)
                self.assertEqual(page.request.post(apply_path, headers=headers, data=selection).status, 409)
                self.assertEqual(writes, [])
                self.assertNotIn('OTA ARM', first.commands)
                with page.expect_request(lambda req: req.url.endswith('/firmware/inspect')):
                    page.once('dialog', lambda dialog: dialog.dismiss())
                    button.click()
                expect(button).to_be_enabled()
                self.assertEqual(writes, [])
                self.assertNotIn('OTA ARM', first.commands)
                with page.expect_request(lambda req: req.url.endswith('/firmware/apply')) as accepted:
                    page.once('dialog', lambda dialog: dialog.accept())
                    button.click()
                self.assertEqual(set(accepted.value.post_data_json), {'token'})
                self.assertEqual(accepted.value.all_headers()['x-light-usb-session'], session)
                expect(page.locator('#firmware-progress')).to_have_text('Оновлено · версія 14', timeout=8000)
                expected = ('usb', 'COM7', releases.BOARD, raw) if method == 'usb' else ('ota', '192.168.44.14', signature, raw)
                self.assertEqual(writes, [expected])
                self.assertEqual(first.commands.count('OTA ARM'), int(method == 'ota'))
                if method == 'ota':
                    boot_wait.assert_called_once_with()
                else:
                    boot_wait.assert_not_called()
                self.assertEqual(errors, [])
