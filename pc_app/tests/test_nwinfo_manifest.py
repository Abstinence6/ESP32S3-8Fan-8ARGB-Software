import unittest
from pc_app.verify_nwinfo_manifest import check_manifest


class NwinfoManifestTests(unittest.TestCase):
    def test_standard_user_manifest(self):
        check_manifest(b'<assembly><requestedExecutionLevel level="asInvoker" uiAccess="false"/></assembly>')

    def test_original_require_administrator_manifest_rejected(self):
        for level in ("requireAdministrator", "highestAvailable", "RequireAdministrator"):
            with self.subTest(level=level), self.assertRaises(ValueError):
                check_manifest(f'<assembly><requestedExecutionLevel level="{level}" uiAccess="false"/></assembly>'.encode())

    def test_no_uiaccess_or_missing_manifest(self):
        with self.assertRaises(ValueError):
            check_manifest(b'<assembly><requestedExecutionLevel level="asInvoker" uiAccess="true"/></assembly>')
        with self.assertRaises(ValueError):
            check_manifest(b'<assembly/>')
