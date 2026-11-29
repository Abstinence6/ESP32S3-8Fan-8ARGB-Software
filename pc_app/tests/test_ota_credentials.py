import sys
import unittest
from unittest.mock import patch

from pc_app.ota_credentials import protect, unprotect


class OtaCredentialTests(unittest.TestCase):
    def test_protected_format_and_invalid_values(self):
        key = "12" * 32
        with patch("pc_app.ota_credentials._dpapi", side_effect=[b"protected", bytes.fromhex(key)]) as dpapi:
            stored = protect(key)
            self.assertNotIn(key, stored)
            self.assertEqual(unprotect(stored), key)
            dpapi.assert_any_call(bytes.fromhex(key), encrypt=True)
            dpapi.assert_any_call(b"protected", encrypt=False)
        for invalid in ("", "not base64!", "a" * 20000):
            with self.assertRaises(ValueError):
                unprotect(invalid)

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI required")
    def test_real_windows_user_scope_roundtrip(self):
        key = "ab" * 32
        protected = protect(key)
        self.assertNotIn(key, protected)
        self.assertEqual(unprotect(protected), key)
