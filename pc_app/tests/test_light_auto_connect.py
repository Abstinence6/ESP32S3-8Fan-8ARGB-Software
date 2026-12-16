"""Production HTTP and serial lifecycle with a mutable USB inventory; no hardware."""
import errno
import hashlib
import http.client
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch

from pc_app.light.connection import check_direct_usb
from pc_app.light.server import create_server
from pc_app.serial_owner import SerialPortLeasedError
from pc_app.light.transport import LightSerial
from pc_app.tests.test_light_firmware_update import UpdateWire, app
from pc_app.tests.test_light_gpio import PinWire
from pc_app.tests.test_light_lighting import LightingWire
from pc_app.tests.test_light_transport import ControllerWire


def usb(port="COM7", serial="unique-ESP32", *, pid=0xEA60):
    # Generic bridges require the initial manual choice; first-use native USB
    # discovery has separate tests with an explicit Espressif VID/PID.
    return dict(device=port, label="ESP32", vid=0x10C4, pid=pid, serial_number=serial)


class AutoConnectTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "usb.json"
        self.ports = [usb()]
        self.attempts = []
        self.open_error: OSError | None = None
        self.on_open = None
        self.wire_factory = ControllerWire
        self.enterContext(patch("pc_app.light.transport.AUTO_SCAN_SECONDS", 0.02))

    def open(self, port):
        self.attempts.append(port)
        if self.open_error:
            raise self.open_error
        self.wire = self.wire_factory()
        if self.on_open:
            self.on_open()
        return self.wire

    def serve(self, *, agent_probe=None, background_open=False, **kwargs):
        controller = LightSerial(lambda: self.ports, self.open, timeout=0.02,
                                 connection_settings=self.path, firmware_reconnect_timeout=0, agent_probe=agent_probe,
                                 background_open=background_open)
        server = self.enterContext(create_server(controller, port=0, **kwargs))
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(controller.disconnect)
        self.addCleanup(controller.wait_for_firmware)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server

    def request(self, server, path, body=None, *, origin=None, session=None, extra=None, headers_only=False):
        headers = {"Content-Type": "application/json", "Origin": origin or server.origin}
        if session is not None:
            headers["X-Light-USB-Session"] = session
        headers.update(extra or {})
        client = http.client.HTTPConnection(*server.server_address, timeout=3)
        try:
            payload = body if body is None or isinstance(body, bytes) else json.dumps(body).encode('utf-8')
            if headers_only:
                # Test early rejection before any payload arrives. Sending a
                # body after the server has closed can reset Windows TCP.
                headers['Content-Length'] = str(len(payload))
            client.request("GET" if body is None else "POST", path,
                           body=None if headers_only else payload, headers=headers)
            reply = client.getresponse()
            return reply.status, json.loads(reply.read())
        finally:
            client.close()

    def state(self, server):
        status, body = self.request(server, "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(body["usb_session"], body["session"])
        self.assertEqual(body["ports"], [{"device": item["device"], "label": item["label"]} for item in self.ports])
        return body

    def wait_for(self, condition):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            result = condition()
            if result:
                return result
            time.sleep(0.01)
        self.fail("USB fixture condition did not occur")

    def remember(self):
        first = self.serve()
        self.assertFalse(self.state(first)["connected"])
        self.assertEqual(self.request(first, "/api/connect", {"port": "COM7"})[0], 200)
        self.assertEqual(self.wire.commands, ["PING", "ARGBSTATE?"])
        self.assertEqual(self.request(first, "/api/disconnect", {})[0], 200)
        self.assertFalse(self.state(first)["auto_connect"]["armed"])
        first.shutdown()
        self.attempts.clear()

    def test_headless_startup_and_replug_use_only_the_confirmed_identity(self):
        self.remember()
        self.ports = [usb(serial="unrelated"), usb("COM22")]
        server = self.serve()
        # No browser request is needed for startup recovery.
        self.wait_for(lambda: self.attempts == ["COM22"])
        old = self.state(server)
        self.assertEqual(old["port"], "COM22")
        original = self.wire
        self.ports = [usb(serial="unrelated")]
        self.wait_for(lambda: original.closed)
        self.ports = [usb(serial="unrelated"), usb("COM27")]
        self.wait_for(lambda: self.attempts == ["COM22", "COM27"])
        new = self.state(server)
        self.assertEqual(new["port"], "COM27")
        self.assertNotEqual(old["usb_session"], new["usb_session"])
        self.assertEqual(self.request(server, "/api/disconnect", {})[0], 200)
        time.sleep(0.08)
        self.assertEqual(self.attempts, ["COM22", "COM27"])
        self.assertTrue(self.state(server)["auto_connect"]["enabled"])

    def test_busy_port_enters_backoff_and_replug_bypasses_wait(self):
        self.remember()
        self.open_error = OSError(errno.EBUSY, 'private driver detail')
        self.enterContext(patch('pc_app.light.transport.AUTO_BUSY_RETRY_SECONDS', .04))
        server = self.serve()
        self.wait_for(lambda: len(self.attempts) == 3)
        time.sleep(0.12)
        self.assertEqual(self.attempts, ["COM7"] * 3)
        self.assertFalse(self.state(server)["connected"])
        self.assertNotIn('private driver detail', self.state(server)['error'])
        self.open_error = None
        self.ports = []
        time.sleep(0.08)
        self.ports = [usb()]
        self.wait_for(lambda: len(self.attempts) == 4)
        self.assertTrue(self.state(server)["connected"])

    def test_manual_pause_cancels_pending_busy_retry(self):
        self.remember()
        self.open_error = OSError(errno.EBUSY, 'busy')
        self.enterContext(patch('pc_app.light.transport.AUTO_BUSY_RETRY_SECONDS', .25))
        server = self.serve()
        self.wait_for(lambda: len(self.attempts) == 1)
        self.assertEqual(self.request(server, '/api/disconnect', {})[0], 200)
        self.open_error = None
        time.sleep(.32)
        self.assertEqual(self.attempts, ['COM7'])

    def test_agent_lease_retries_only_the_probe_until_the_agent_refuses(self):
        self.remember()
        self.enterContext(patch('pc_app.light.transport.AUTO_BUSY_RETRY_SECONDS', .06))
        probe = self.enterContext(patch('pc_app.light.connection.SerialProxyClient',
                                        side_effect=[SerialPortLeasedError('BUSY'), ConnectionRefusedError()]))
        server = self.serve(agent_probe=check_direct_usb)
        self.wait_for(lambda: probe.call_count == 1)
        self.assertEqual(self.attempts, [])
        self.wait_for(lambda: self.attempts == ['COM7'])
        result = self.state(server)
        self.assertTrue(result['connected'])
        self.assertEqual([row['event'] for row in result['journal']], ['usb_busy_retry', 'usb_recovered'])

    def test_ambiguous_agent_handshake_does_not_authorize_direct_com(self):
        self.remember()
        err = SerialPortLeasedError('unconfirmed')
        err.__cause__ = TimeoutError()
        probe = self.enterContext(patch('pc_app.light.connection.SerialProxyClient', side_effect=err))
        server = self.serve(agent_probe=check_direct_usb)
        self.wait_for(lambda: probe.call_count == 1)
        time.sleep(.09)
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(self.attempts, [])
        self.assertFalse(self.state(server)['connected'])

    def test_preference_is_boolean_same_origin_and_persistent(self):
        self.remember()
        self.ports = []
        server = self.serve()
        route = "/api/auto-connect"
        saved = self.path.read_bytes()
        self.assertEqual(self.request(server, route, {"enabled": False}, origin="https://other.test",
                                      headers_only=True)[0], 403)
        self.assertEqual(self.path.read_bytes(), saved)
        self.assertTrue(server.controller.automatic_connection_policy()['enabled'])
        self.assertEqual(self.attempts, [])
        self.assertEqual(self.request(server, route, {"enabled": 0})[0], 400)
        self.assertEqual(self.request(server, route, {"enabled": False})[0], 200)
        server.shutdown()
        self.ports = [usb()]
        restarted = self.serve()
        time.sleep(0.08)
        self.assertEqual(self.attempts, [])
        self.assertFalse(self.state(restarted)["auto_connect"]["enabled"])
        self.assertEqual(self.request(restarted, route, {"enabled": True})[0], 200)
        self.wait_for(lambda: self.attempts == ["COM7"])
        self.assertTrue(self.state(restarted)["connected"])

    def test_ambiguity_and_path_recycling_do_not_admit_a_wire(self):
        self.remember()
        self.ports = [usb(), usb("COM9"), usb("COM10", pid=2)]
        server = self.serve()
        time.sleep(0.08)
        self.assertEqual(self.attempts, [])
        self.on_open = lambda: setattr(self, "ports", [usb(serial="replacement")])
        self.ports = [usb()]
        self.wait_for(lambda: self.attempts == ["COM7"])
        self.assertFalse(self.state(server)["connected"])
        self.assertEqual(self.wire.commands, [])
        self.assertTrue(self.wire.closed)

    def test_stale_session_at_same_com_fails_before_emitting_a_mutation(self):
        self.remember()
        server = self.serve()
        self.wait_for(lambda: self.attempts == ["COM7"])
        old = self.state(server)["usb_session"]
        original = self.wire
        self.ports = []
        self.wait_for(lambda: original.closed)
        self.ports = [usb()]
        self.wait_for(lambda: len(self.attempts) == 2)
        active = self.state(server)["usb_session"]
        self.assertNotEqual(old, active)
        body = {"channel": 1, "kind": "power", "value": False}
        count = len(self.wire.commands)
        self.assertEqual(self.request(server, "/api/argb", body, session=old)[0], 409)
        self.assertEqual(len(self.wire.commands), count)
        self.assertEqual(self.request(server, "/api/argb", body, session=active)[0], 200)
        self.assertIn("OFF 1", self.wire.commands)

    def test_windows_location_derived_identifier_is_not_remembered(self):
        self.ports = [usb(serial="5&16e6d554&0&4")]
        server = self.serve()
        self.assertEqual(self.request(server, "/api/connect", {"port": "COM7"})[0], 200)
        self.assertFalse(self.state(server)["auto_connect"]["remembered"])
        self.assertEqual(self.request(server, "/api/disconnect", {})[0], 200)
        server.shutdown()
        restarted = self.serve()
        self.assertFalse(self.state(restarted)["connected"])
        self.assertEqual(self.attempts, ["COM7"])

    def test_manual_open_without_complete_controller_reply_is_not_remembered(self):
        def broken_wire():
            wire = ControllerWire()
            wire.drop_end = True
            return wire

        self.wire_factory = broken_wire
        server = self.serve()
        self.assertEqual(self.request(server, "/api/connect", {"port": "COM7"})[0], 503)
        self.assertTrue(self.wire.closed)
        self.assertFalse(self.state(server)["auto_connect"]["remembered"])
        self.assertFalse(self.path.exists())

    def test_protocol_loss_recovers_without_replay_and_early_loss_does_not_spin(self):
        server = self.serve()
        self.assertEqual(self.request(server, "/api/connect", {"port": "COM7"})[0], 200)
        self.wire.drop_end = True
        body = {"channel": 1, "kind": "power", "value": False}
        self.assertEqual(self.request(server, "/api/argb", body)[0], 503)
        self.wait_for(lambda: len(self.attempts) == 2)
        self.assertTrue(self.state(server)["connected"])
        self.assertNotIn("OFF 1", self.wire.commands)
        self.wire.drop_end = True
        self.assertFalse(self.state(server)["connected"])
        time.sleep(0.08)
        self.assertEqual(self.attempts, ["COM7", "COM7"])

    def test_gpio_reboot_fences_automation_even_when_ack_is_lost(self):
        class NoRestartAck(PinWire):
            def write(self, payload):
                size = super().write(payload)
                if payload == b"PINCFG REBOOT\n":
                    self.out.pop()
                return size

        self.wire_factory = NoRestartAck
        server = self.serve()
        self.assertEqual(self.request(server, "/api/connect", {"port": "COM7"})[0], 200)
        current = self.request(server, "/api/gpio")[1]
        saved = self.request(server, "/api/gpio", dict(revision=current['revision'], channel=1, pin=0, confirm=True))[1]
        self.assertEqual(self.request(server, "/api/gpio/reboot", dict(revision=saved['revision'], confirm=True))[0], 503)
        self.assertTrue(self.wire.closed)
        self.ports = [usb("COM12")]
        self.assertEqual(self.request(server, "/api/auto-connect", {"enabled": True})[0], 200)
        time.sleep(0.08)
        self.assertEqual(self.attempts, ["COM7"])
        self.assertFalse(self.state(server)["auto_connect"]["armed"])
        self.assertEqual(self.request(server, "/api/connect", {"port": "COM12"})[0], 200)

    def test_firmware_worker_excludes_automation_and_failed_restore_stays_closed(self):
        self.wire_factory = lambda: UpdateWire(elf='ab' * 32)
        entered, release = Event(), Event()

        def flash(*_):
            entered.set()
            release.wait(2)

        server = self.serve(usb_flash=flash)
        self.addCleanup(release.set)
        self.assertEqual(self.request(server, "/api/connect", {"port": "COM7"})[0], 200)
        session = self.state(server)['session']
        status, offer = self.request(server, "/api/firmware/inspect", {})
        self.assertEqual(status, 200)
        image = app()
        headers = {"Content-Type": "application/octet-stream", "X-Light-USB-Confirm": offer['offer'],
                   "X-Light-Image-SHA256": hashlib.sha256(image).hexdigest()}
        self.assertEqual(self.request(server, "/api/firmware/usb", image, extra=headers)[0], 202)
        self.assertTrue(entered.wait(1))
        self.ports = [usb("COM12")]
        time.sleep(0.08)
        self.assertEqual(self.attempts, ["COM7"])
        self.assertTrue(self.state(server)["firmware"]["active"])
        self.assertEqual(self.request(server, "/api/disconnect", {})[0], 409)
        self.assertEqual(self.request(server, '/api/diagnostics/console', {'operation': 'version'}, session=session)[0], 409)
        status, snapshot = self.request(server, '/api/diagnostics/export')
        self.assertEqual(status, 200)
        self.assertFalse(snapshot['usb_connected'])
        self.assertEqual(snapshot['journal'][-1]['event'], 'maintenance_started')
        release.set()
        self.wait_for(lambda: self.state(server)["firmware"]["phase"] == "failed")
        time.sleep(0.08)
        self.assertFalse(self.state(server)["auto_connect"]["armed"])
        self.assertEqual(self.attempts, ["COM7"])

    def test_http_remains_responsive_and_disconnect_cancels_blocked_usb_open(self):
        self.remember()
        entered, release = Event(), Event()

        def block():
            entered.set()
            release.wait(5)

        self.on_open = block
        server = self.serve(background_open=True)
        self.addCleanup(release.set)
        self.assertTrue(entered.wait(2))
        self.assertTrue(self.state(server)['auto_connect']['opening'])
        self.assertEqual(self.request(server, '/api/disconnect', {})[0], 200)
        release.set()
        self.wait_for(lambda: not self.state(server)['auto_connect']['opening'])
        self.assertFalse(self.state(server)['connected'])
        self.assertTrue(self.wire.closed)
        self.assertEqual(self.wire.commands, [])

    def test_retry_api_advances_one_pending_attempt_and_cannot_reconnect_live_session(self):
        self.remember()
        self.open_error = OSError(errno.EBUSY, 'busy')
        self.enterContext(patch('pc_app.light.transport.AUTO_BUSY_RETRY_SECONDS', 60))
        server = self.serve(background_open=True)
        self.wait_for(lambda: self.state(server)['auto_connect']['can_retry'])
        path = '/api/reconnect'
        body = {'transport': 'usb'}
        self.assertEqual(self.request(server, path, body, origin='https://foreign.test', headers_only=True)[0], 403)
        self.assertEqual(self.request(server, path, {'transport': 'lan'})[0], 409)
        self.assertEqual(self.request(server, path, {'transport': 'invalid'})[0], 400)
        self.assertEqual(self.attempts, ['COM7'])
        self.open_error = None
        self.assertEqual(self.request(server, path, body)[0], 202)
        session = self.wait_for(lambda: self.state(server)['session'])
        self.assertEqual(self.request(server, path, body)[0], 409)
        self.assertEqual(self.state(server)['session'], session)
        self.assertEqual(self.attempts, ['COM7', 'COM7'])

    def test_real_browser_retry_countdown_and_immediate_verified_recovery(self):
        from playwright.sync_api import expect, sync_playwright

        self.remember()
        self.open_error = OSError(errno.EBUSY, 'busy')
        self.enterContext(patch('pc_app.light.transport.AUTO_BUSY_RETRY_SECONDS', 60))
        server = self.serve(background_open=True)
        self.wait_for(lambda: self.state(server)['auto_connect']['can_retry'])
        self.wire_factory = LightingWire
        with sync_playwright() as playwright, playwright.chromium.launch() as browser:
            page = browser.new_page(viewport={'width': 360, 'height': 780})
            page.goto(server.origin)
            expect(page.locator('#auto-connect-note')).to_contain_text('USB · наступна спроба через')
            retry = page.get_by_role('button', name='Повторити зараз', exact=True)
            expect(retry).to_be_enabled()
            self.open_error = None
            with page.expect_request('**/api/reconnect') as request:
                retry.click()
            self.assertEqual(request.value.post_data_json, {'transport': 'usb'})
            expect(page.locator('#connection-note')).to_have_text('COM7 · USB', timeout=10000)
            expect(retry).to_be_hidden()
            self.assertEqual(self.attempts, ['COM7', 'COM7'])

    def test_real_browser_preference_disconnect_and_session_header(self):
        try:
            from playwright.sync_api import expect, sync_playwright  # pyright: ignore[reportMissingImports]
        except ImportError:
            self.skipTest("Playwright is required for browser coverage")

        class TruncatedFirstFrame(LightingWire):
            def write(self, payload):
                size = super().write(payload)
                if self.commands == ["PING", "ARGBSTATE?"]:
                    self.out[-1] = b"ARGBSTATE_E"
                return size

        self.remember()
        self.wire_factory = TruncatedFirstFrame
        self.ports = [usb("COM12")]
        server = self.serve()
        with sync_playwright() as playwright, playwright.chromium.launch() as browser:
            page = browser.new_page(viewport={"width": 360, "height": 780})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(server.origin)
            preference = page.get_by_role("checkbox", name="Автопідключення", exact=True)
            expect(preference).to_be_checked()
            expect(page.locator("#connection-note")).to_have_text("COM12 · USB")
            expect(page.locator("#settings-wifi-state")).to_have_text("Підключено")
            self.assertIn("192.0.2.10", page.locator("#settings-wifi-state").get_attribute("title"))
            self.assertEqual(self.wire.commands[:4], ["PING", "ARGBSTATE?", "LEDS", "ARGBSTATE?"])
            expect(page.locator('#controller-summary')).to_contain_text('Прошивка: 13')
            self.assertEqual([cmd for cmd in self.wire.commands if cmd not in
                              {"ARGBSTATE?", "VERSION?", "STRIPCFG? 1", "ARGBSTATUS"}],
                             ["PING", "LEDS", "WIFI CONFIG?"])
            with page.expect_request("**/api/auto-connect") as request:
                preference.uncheck()
            self.assertEqual(request.value.post_data_json, {"enabled": False})
            expect(preference).not_to_be_checked()
            expect(page.locator("#status")).to_have_text("Підключено")
            page.get_by_role("button", name="Канали ARGB", exact=True).click()
            with page.expect_request("**/api/argb") as request:
                page.get_by_role('button', name='ARGB 01 · Живлення виходу').click()
            self.assertEqual(request.value.headers["x-light-usb-session"], self.state(server)["usb_session"])
            self.wait_for(lambda: "OFF 1" in self.wire.commands)
            preference.check()
            expect(preference).to_be_checked()
            page.get_by_role("button", name="Відключити", exact=True).click()
            expect(page.locator("#status")).to_have_text("Не підключено")
            self.assertEqual(self.attempts, ["COM12"])
            self.assertEqual(errors, [])
