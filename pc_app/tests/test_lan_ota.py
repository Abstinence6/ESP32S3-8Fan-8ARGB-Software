import hashlib
import hmac
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from pc_app.lan_ota import address, key_bytes, signature, perform, TARGETS
from pc_app.tests.esp_image_fixture import make_test_image

class LanOtaTests(unittest.TestCase):
    def test_lc25_application_target_is_distinct_from_prototypes(self):
        from pc_app.lan_ota import inspect_ota
        lc25_targets = ("FANARGB-OTA-V1:N16R8-LC25-LOCKED", "FANARGB-OTA-V1:N16R8-LC25-DC")
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "firmware.bin"
            for target in lc25_targets:
                payload = bytes(32) + bytes.fromhex("3254cdab") + bytes(2048) + target.encode("ascii") + b"\0"
                data = make_test_image(content=payload)
                image.write_bytes(data)
                with self.subTest(target=target):
                    self.assertEqual(inspect_ota(str(image), target), (data, hashlib.sha256(data).hexdigest()))
                    for other in TARGETS:
                        if other != target:
                            with self.assertRaisesRegex(ValueError, "апаратному варіанту"):
                                inspect_ota(str(image), other)

    def test_lc25_challenge_accepts_exact_image_and_blocks_legacy_before_post(self):
        from unittest.mock import Mock
        target = "FANARGB-OTA-V1:N16R8-LC25-LOCKED"
        challenge = json.dumps({"nonce": "ab"*32, "target": target, "max": 4194304}).encode()
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "firmware.bin"
            for marker in (target, "FANARGB-OTA-V1:N16R8-PROTO2-DC", "FANARGB-OTA-V1:N16R8-LC25-DC"):
                data = make_test_image(content=bytes(32) + bytes.fromhex("3254cdab") + bytes(2048) + marker.encode("ascii") + b"\0")
                image.write_bytes(data)
                request = Mock(side_effect=[challenge, b"UPDATE_ACCEPTED"])
                with self.subTest(marker=marker):
                    if marker == target:
                        perform("192.168.1.4", "12"*32, str(image), request=request)
                        self.assertEqual(request.call_count, 2)
                        args = request.call_args.args
                        self.assertEqual(args[:4], ("192.168.1.4", "POST", "/ota/upload", data))
                        self.assertEqual(args[4]["X-OTA-MAC"], signature(bytes.fromhex("12"*32), "ab"*32, "upload", target, len(data), hashlib.sha256(data).hexdigest()))
                    else:
                        with self.assertRaisesRegex(ValueError, "апаратному варіанту"):
                            perform("192.168.1.4", "12"*32, str(image), request=request)
                        request.assert_called_once_with("192.168.1.4", "GET", "/ota/challenge")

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

    def test_challenge_transport_error_is_not_hidden(self):
        from unittest.mock import Mock
        for message in ("OTA HTTP 404: NOT_FOUND", "OTA 192.168.1.4:8765: з'єднання відхилено"):
            request = Mock(side_effect=ValueError(message))
            with self.assertRaises(ValueError) as error:
                perform("192.168.1.4", "12"*32, "firmware.bin", request=request)
            self.assertEqual(str(error.exception), message)
            request.assert_called_once_with("192.168.1.4", "GET", "/ota/challenge")

    def test_invalid_challenge_still_rejected_before_upload(self):
        from unittest.mock import Mock
        request = Mock(return_value=b"not JSON")
        with self.assertRaisesRegex(ValueError, "сумісний OTA API"):
            perform("192.168.1.4", "12"*32, "firmware.bin", request=request)
        request.assert_called_once()

    def test_changed_verified_digest_is_rejected_before_post(self):
        from unittest.mock import Mock
        request=Mock(return_value=json.dumps({"nonce":"ab"*32,"target":TARGETS[0],"max":4194304}).encode())
        with patch("pc_app.lan_ota.inspect_ota",return_value=(b"app","12"*32)):
            with self.assertRaisesRegex(ValueError,"SHA-256"):
                perform("192.168.1.4","34"*32,"firmware.bin",request=request,expected_sha256="56"*32)
        request.assert_called_once_with("192.168.1.4","GET","/ota/challenge")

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
