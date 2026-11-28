import tempfile
from pathlib import Path
import unittest

from pc_app.firmware_update import (
    inspect_firmware, inspect_flash_image, inspect_full_firmware,
    flash_command, flash_preflight,
)
from pc_app.tests.esp_image_fixture import make_test_image


class FirmwareTests(unittest.TestCase):
    def test_preflight_requires_direct_connection_and_blocks_known_powered_pc(self):
        with self.assertRaisesRegex(ValueError, "ПК увімкнений"):
            flash_preflight("on", is_proxy=False)
        for state in ("off", "unknown", "disabled"):
            with self.subTest(state=state):
                flash_preflight(state, is_proxy=False)
        with self.assertRaisesRegex(ValueError, "фоновий агент"):
            flash_preflight("off", is_proxy=True)

    def test_merged_n16r8_uses_zero_offset_and_rejects_corruption(self):
        from scripts.merge_flash_images import merge_images
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            app = make_test_image()
            (root / "firmware.bin").write_bytes(app)
            (root / "bootloader.bin").write_bytes(make_test_image())
            (root / "partitions.bin").write_bytes(b"\xAA\x50" + bytes(62))
            (root / "boot_app0.bin").write_bytes(b"OTA" * 32)
            full = root / "ESP32S3-N16R8-NativeUSB-DC-VALIDATED-FULL.bin"
            merge_images(root, full)
            digest, size = inspect_full_firmware(str(full))
            self.assertEqual((digest, size, "0x0"), inspect_flash_image(str(full)))
            self.assertEqual(flash_command("COM10", str(full))[-2], "0x0")
            self.assertEqual(flash_command("COM10", str(root / "firmware.bin"))[-2],
                             "0x10000")
            self.assertEqual(inspect_flash_image(str(root / "firmware.bin"))[2],
                             "0x10000")
            data = bytearray(full.read_bytes())
            for offset in (0x8000, 0x10000 + 55, 0xA000):
                with self.subTest(offset=hex(offset)):
                    bad = bytearray(data)
                    bad[offset] ^= 1
                    full.write_bytes(bad)
                    with self.assertRaises(ValueError):
                        inspect_full_firmware(str(full))
            full.write_bytes(data)

    def test_valid_esp_image_only_and_fixed_address(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "firmware.bin"
            payload = make_test_image()
            path.write_bytes(payload)
            digest, length = inspect_firmware(str(path))
            self.assertEqual(length, len(payload))
            self.assertEqual(len(digest), 64)
            cmd = flash_command("COM5", str(path))
            self.assertIn("esp32s3", cmd)
            self.assertEqual(cmd[-2], "0x10000")
            self.assertNotIn("erase_flash", cmd)
            path.write_bytes(b"NO" + bytes(2200))
            with self.assertRaises(ValueError):
                inspect_firmware(str(path))
            path.write_bytes(make_test_image(chip_id=0))
            with self.assertRaisesRegex(ValueError, "ESP32-S3"):
                inspect_firmware(str(path))
            path.write_bytes(make_test_image(content=bytes(range(256)) * 9))
            with self.assertRaisesRegex(ValueError, "descriptor"):
                inspect_firmware(str(path))
            # Descriptor-like bytes in an unrelated segment are not proof of an app.
            path.write_bytes(make_test_image(segment_address=0x3FC00020))
            with self.assertRaisesRegex(ValueError, "DROM"):
                inspect_firmware(str(path))
            # A stray signature late in DROM must not disguise a bootloader.
            path.write_bytes(make_test_image(content=bytes(128) + bytes.fromhex("3254cdab") + bytes(2200)))
            with self.assertRaisesRegex(ValueError, "DROM"):
                inspect_firmware(str(path))
            # The two known ESP-IDF app-descriptor layouts are supported.
            path.write_bytes(make_test_image(content=bytes.fromhex("3254cdab") + bytes(2300)))
            inspect_firmware(str(path))
            path.write_bytes(payload)
            damaged = bytearray(payload)
            damaged[100] ^= 1
            path.write_bytes(damaged)
            with self.assertRaises(ValueError):
                inspect_firmware(str(path))


if __name__ == "__main__":
    unittest.main()
