"""The exact generated fan artwork must survive static and native packaging."""
from hashlib import sha256
from pathlib import Path
import struct
import unittest

from pc_app.light import verify_bundle as verify

STATIC = Path(__file__).resolve().parents[1] / 'light' / 'static'


class IconAssetsTest(unittest.TestCase):
    def setUp(self):
        self.png = (STATIC / 'fanargb-light.png').read_bytes()
        self.ico = (STATIC / 'favicon.ico').read_bytes()

    def test_exact_source_artwork_and_all_native_sizes(self):
        self.assertEqual(sha256(self.png).hexdigest(), '4590c714e244c66a589d7609f88b5668cc66a7068dde35f2f4ca9680034f0cf2')
        self.assertEqual(sha256(self.ico).hexdigest(), '4034cd1566879c6ac645d41fb15c4a082a6fa0fde56787c6040fb0ffc3ce82e2')
        self.assertEqual(tuple(verify.verify_icon_assets(self.png, self.ico)), verify.ICON_SIZES)

    def test_truncation_bad_crc_missing_sizes_or_overlap_is_rejected(self):
        variants = [self.ico[:-1], self.ico + b'extra']
        count = bytearray(self.ico); struct.pack_into('<H', count, 4, 8); variants.append(bytes(count))
        offset = bytearray(self.ico); struct.pack_into('<I', offset, 18, 0); variants.append(bytes(offset))
        payload = bytearray(self.ico); payload[-20] ^= 1; variants.append(bytes(payload))
        for ico in variants:
            with self.subTest(length=len(ico)), self.assertRaises((ValueError, struct.error)):
                verify.verify_icon_assets(self.png, ico)
        bad_png = bytearray(self.png); bad_png[29] ^= 1
        with self.assertRaises(ValueError):
            verify.verify_icon_assets(bytes(bad_png), self.ico)

    def test_assets_and_native_icon_are_required_by_build_and_verifier(self):
        for name in ('fanargb-light.png', 'favicon.ico', 'games.js', 'spatial3d.js', 'presence.js'):
            self.assertIn(f'pc_app/light/static/{name}', verify.REQUIRED_FILES)
        self.assertEqual(len(verify.ASSETS), 10)
        build = (STATIC.parents[1] / 'build_windows.ps1').read_text()
        self.assertIn('--icon $Icon', build)
        self.assertIn('light/static', build)

    def test_qt_application_and_tray_use_the_bundled_icon(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        try:
            from PySide6.QtWidgets import QApplication
            from pc_app.light.icons import application_icon, configure_application
        except ImportError as exc:
            self.skipTest(str(exc))
        app = QApplication.instance() or QApplication(['icon-test'])
        configure_application(app)
        self.assertFalse(application_icon().isNull())
        self.assertFalse(app.windowIcon().isNull())
        self.assertEqual(app.applicationDisplayName(), 'FanARGB Light')
