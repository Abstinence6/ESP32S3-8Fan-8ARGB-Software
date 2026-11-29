import hashlib
import hmac
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from pc_app.lan_ota import address, key_bytes, signature, perform, TARGETS

class LanOtaTests(unittest.TestCase):
    def test_hmac_and_nonce_binding(self):
        key = bytes.fromhex("12"*32)
        nonce = "ab"*32
        digest = "cd"*32
        target = TARGETS[0]
        expected = hmac.new(key, f"FANARGB-OTA-1\n{nonce}\nupload\n{target}\n1024\n{digest}".encode(), hashlib.sha256).hexdigest()
        self.assertEqual(signature(key, nonce, "upload", target, 1024, digest), expected)
        self.assertNotEqual(signature(key, "ef"*32, "upload", target, 1024, digest), expected)
        self.assertNotEqual(signature(key, nonce, "upload", TARGETS[1], 1024, digest), expected)
        with self.assertRaises(ValueError):
            key_bytes("0"*64)

    def test_prototype_ota_marker_is_not_pcb_marker(self):
        from pc_app.lan_ota import inspect_ota
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "firmware.bin"
            for target in TARGETS:
                with self.subTest(target=target):
                    image.write_bytes(b"test" + target.encode("ascii") + b"\0")
                    with patch("pc_app.lan_ota._inspect_application_bytes", return_value=("a"*64, image.stat().st_size)):
                        self.assertEqual(inspect_ota(str(image), target)[0], image.read_bytes())
                        for other in TARGETS:
                            if other != target:
                                with self.assertRaises(ValueError):
                                    inspect_ota(str(image), other)

    def test_reject_public_and_loopback_addresses(self):
        for ip in ("8.8.8.8", "127.0.0.1", "0.0.0.0", "169.254.1.1", "http://192.168.1.4"):
            with self.assertRaises(ValueError):
                address(ip)
        self.assertEqual(address("192.168.1.4"), "192.168.1.4")

    def test_only_authenticated_exact_application_is_sent(self):
        calls = []
        image = b"app"
        digest = hashlib.sha256(image).hexdigest()
        def request(ip, method, path, body=None, headers=None):
            calls.append((method, path, body, headers))
            if method == "GET":
                return json.dumps({"nonce":"ab"*32,"target":TARGETS[0],"max":4194304}).encode()
            return b"UPDATE_ACCEPTED"
        with patch("pc_app.lan_ota.inspect_ota", return_value=(image,digest)) as inspect:
            perform("192.168.1.4", "12"*32, "firmware.bin", request=request)
            inspect.assert_called_once_with("firmware.bin", TARGETS[0])
        self.assertEqual(calls[1][2], image)
        self.assertEqual(calls[1][3]["X-OTA-SHA256"], digest)
        self.assertEqual(calls[1][3]["X-OTA-MAC"], signature(bytes.fromhex("12"*32), "ab"*32, "upload", TARGETS[0], len(image), digest))
        self.assertNotIn("12"*32, repr(calls))
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "FULL.bin"
            file.write_bytes(b"\xe9"+bytes(2048))
            with self.assertRaises(ValueError):
                perform("192.168.1.4", "12"*32, str(file), request=request)
        self.assertEqual(sum(1 for c in calls if c[0]=="POST"),1)
