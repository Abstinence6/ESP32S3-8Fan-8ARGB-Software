"""Real loopback HTTP, with injected serial wires only; never touches hardware."""
import http.client
import json
import socket
import threading
import unittest
from unittest.mock import patch

from pc_app.light import layout
from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial
from pc_app.tests.test_light_layout import MetadataWire
from pc_app.tests.test_light_lighting import LightingWire
from pc_app.tests.test_light_transport import ControllerWire


class HttpTest(unittest.TestCase):
    def setUp(self):
        self.wire = ControllerWire()
        self.serial = LightSerial(lambda: [{"device": "COM7", "label": "ESP32"}], lambda _: self.wire)
        self.server = create_server(self.serial, lambda: ([{"name": "Package", "value": 52.0, "unit": "°C"}], None), port=0)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.serial.disconnect)

    def request(self, method, path, data=None, *, origin: str | None = "actual", headers=None, headers_only=False):
        request_headers = {"Content-Type": "application/json"}
        if origin == "actual":
            origin = f"http://127.0.0.1:{self.port}"
        if origin is not None:
            request_headers["Origin"] = origin
        request_headers.update(headers or {})
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            body = data if isinstance(data, bytes) else json.dumps(data).encode('utf-8') if data is not None else None
            if headers_only:
                # Advertise the real payload size but leave it unsent: these
                # failures must be returned from headers alone. A late body
                # after HTTP/1.0 close can reset Windows TCP before readback.
                request_headers['Content-Length'] = str(len(body))
            connection.request(method, path, None if headers_only else body, request_headers)
            response = connection.getresponse()
            payload = response.read()
            self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return response.status, json.loads(payload)
        finally:
            connection.close()

    def test_removed_game_routes_are_not_exposed(self):
        status, state = self.request("GET", "/api/state", origin=None)
        self.assertEqual(status, 200)
        self.assertNotIn("games", state)
        self.assertIsNone(state["rgb"]["owner"])
        for path in ("/api/games", "/api/games/config", "/games.js"):
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path, origin=None)[0], 404)
        for path, body in (
            ("/api/games", {"action": "start", "channels": [1], "brightness": 64, "confirm": True}),
            ("/api/games/config", {"confirm": True}),
        ):
            with self.subTest(path=path):
                self.assertEqual(self.request("POST", path, body, headers_only=True)[0], 404)
        self.assertEqual(self.wire.commands, [])
        self.assertIsNone(self.request("GET", "/api/state")[1]["rgb"]["owner"])

    def test_connect_write_read_disconnect(self):
        status, before = self.request("GET", "/api/state", origin=None)
        self.assertEqual(status, 200)
        self.assertFalse(before["connected"])
        self.assertEqual(before["sensors"], [{"name": "Package", "value": 52.0, "unit": "°C"}])
        self.assertEqual(self.request("POST", "/api/connect", {"port": "COM7"})[0], 200)
        self.assertEqual(self.request("POST", "/api/argb", {"channel": 1, "kind": "brightness", "value": 0})[0], 200)
        _, active = self.request("GET", "/api/state")
        self.assertEqual(active["port"], "COM7")
        self.assertEqual(active["channels"][0]["brightness"], 0)
        self.assertEqual(self.request("POST", "/api/disconnect", {})[0], 200)
        self.assertFalse(self.request("GET", "/api/state")[1]["connected"])
        self.assertIn("BRIGHT 1 0", self.wire.commands)
        self.assertTrue(self.wire.closed)

    def test_browser_rgb_triplet_uses_the_exact_lighting_wire_grammar(self):
        self.assertEqual(self.request("POST", "/api/connect", {"port": "COM7"})[0], 200)
        status, _ = self.request("POST", "/api/argb", {"channel": 1, "kind": "rgb", "value": [0, 128, 255]})
        self.assertEqual(status, 200)
        self.assertIn("LED 1 0 128 255", self.wire.commands)
        self.assertEqual(self.request("GET", "/api/state")[1]["channels"][0]["color"], "#0080ff")

    def test_foreign_missing_or_ambiguous_origin_and_host_fail_closed(self):
        for origin in (None, "null", "https://example.test", f"http://localhost:{self.port}",
                       f"http://127.0.0.1:{self.port}/", "http://127.0.0.1:1"):
            with self.subTest(origin=origin):
                self.assertEqual(self.request("POST", "/api/connect", {"port": "COM7"}, origin=origin,
                                              headers_only=True)[0], 403)
        self.assertEqual(self.request("POST", "/api/connect", {"port": "COM7"}, headers={"Host": "evil.test"},
                                      headers_only=True)[0], 403)
        self.assertEqual(self.request("OPTIONS", "/api/connect")[0], 405)
        self.assertEqual(self.wire.commands, [])

    def test_malformed_or_unapproved_requests_never_open_or_write(self):
        for data, status in ((b'{"port":"COM7","port":"COM7"}', 400), (b'{', 400),
                             ({"port": "COM7", "raw": "FAN 1 1"}, 400), (b"x" * 513, 413)):
            with self.subTest(data=data):
                self.assertEqual(self.request("POST", "/api/connect", data, headers_only=status == 413)[0], status)
        self.assertEqual(self.request("POST", "/api/connect", {"port": "COM7"}, headers={"Content-Type": "text/plain"},
                                      headers_only=True)[0], 415)
        self.assertEqual(self.request("POST", "/api/temp", {"channel": 1, "value": 50}, headers_only=True)[0], 404)
        self.assertEqual(self.request("POST", "/api/console", {"line": "FAN 1 0"}, headers_only=True)[0], 404)
        self.assertEqual(self.request("POST", "/api/argb", {"channel": 1, "kind": "brightness", "value": True})[0], 400)
        self.assertEqual(self.wire.commands, [])

    def test_additive_endpoints_reject_foreign_origins_and_raw_commands(self):
        self.assertEqual(self.request("GET", "/api/layout", origin="https://example.test")[0], 403)
        self.assertEqual(self.request("POST", "/api/layout", {}, origin=None, headers_only=True)[0], 403)
        self.assertEqual(self.request("POST", "/api/lighting", {}, origin=None, headers_only=True)[0], 403)
        self.assertEqual(self.request("GET", "/api/layout", origin=None)[0], 409)
        self.assertEqual(self.request("POST", "/api/lighting", {"action": "FAN", "value": {}})[0], 400)
        self.assertEqual(self.request("POST", "/api/lighting", {"action": "identify", "value": {"channel": 1}})[0], 409)
        self.assertEqual(self.wire.commands, [])

    def test_layout_get_and_post_roundtrip_return_fresh_device_revision(self):
        self.wire = MetadataWire()
        self.assertEqual(self.request("POST", "/api/connect", {"port": "COM7"})[0], 200)
        status, before = self.request("GET", "/api/layout", origin=None)
        self.assertEqual(status, 200)
        status, saved = self.request("POST", "/api/layout", {"revision": before["revision"], "layout": {"argb_mask": 9}})
        self.assertEqual(status, 200)
        self.assertEqual(saved["layout"]["argb_mask"], 9)
        self.assertNotEqual(saved["revision"], before["revision"])
        self.assertEqual(self.request("GET", "/api/layout", origin=None), (200, saved))

    def test_empty_layout_can_be_created_through_the_existing_session_bound_api(self):
        self.wire = MetadataWire()
        self.wire.data = b''
        self.assertEqual(self.request("POST", "/api/connect", {"port": "COM7"})[0], 200)
        session = self.request("GET", "/api/state")[1]["usb_session"]
        headers = {"X-Light-USB-Session": session}
        status, before = self.request("GET", "/api/layout", origin=None, headers=headers)
        self.assertEqual(status, 200)
        self.assertTrue(before["empty"])
        self.assertTrue(before["writable"])
        self.assertEqual(self.wire.data, b'')
        self.assertFalse(any(command.startswith('META BEGIN ') for command in self.wire.commands))
        status, saved = self.request("POST", "/api/layout", {
            "revision": before["revision"], "layout": {"argb_names": ["Передня зона"] + [""] * 7}
        }, headers=headers)
        self.assertEqual(status, 200)
        self.assertFalse(saved["empty"])
        self.assertEqual(saved["layout"]["argb_names"][0], "Передня зона")
        self.assertNotEqual(saved["revision"], before["revision"])
        self.assertEqual(layout.decode(self.wire.data)["scope"], "light")
        self.assertEqual(sum(command.startswith('META COMMIT ') for command in self.wire.commands), 1)
        self.assertEqual(self.request("GET", "/api/layout", origin=None, headers=headers), (200, saved))

    def test_stale_session_cannot_create_an_empty_layout_or_read_the_device(self):
        self.wire = MetadataWire()
        self.wire.data = b''
        self.assertEqual(self.request("POST", "/api/connect", {"port": "COM7"})[0], 200)
        _, before = self.request("GET", "/api/layout", origin=None)
        commands = self.wire.commands.copy()
        status, _ = self.request("POST", "/api/layout", {
            "revision": before["revision"], "layout": {"argb_mask": 255}
        }, headers={"X-Light-USB-Session": "0" * 32})
        self.assertEqual(status, 409)
        self.assertEqual(self.wire.commands, commands)
        self.assertEqual(self.wire.data, b'')

    def test_lighting_post_wraps_device_readback(self):
        self.wire = LightingWire()
        self.assertEqual(self.request("POST", "/api/connect", {"port": "COM7"})[0], 200)
        status, response = self.request("POST", "/api/lighting", {"action": "identify", "value": {"channel": 1}})
        self.assertEqual(status, 200)
        self.assertEqual(response, {"ok": True, "result": {"channel": 1, "acknowledged": True}})

    def test_listener_is_loopback_and_second_instance_fails_before_initializing_transport(self):
        self.assertEqual(self.server.server_address, ("127.0.0.1", self.port))
        self.assertEqual(self.server.socket.family, socket.AF_INET)
        with patch("pc_app.light.server.LightSerial") as controller:
            with self.assertRaises(OSError):
                create_server(port=self.port)
            controller.assert_not_called()
        self.assertEqual(self.wire.commands, [])


if __name__ == "__main__":
    unittest.main()
