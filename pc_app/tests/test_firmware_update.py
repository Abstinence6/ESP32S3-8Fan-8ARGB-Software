import hashlib
import io
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pc_app.firmware_update import (
    inspect_firmware, inspect_flash_image, inspect_full_firmware,
    flash_command, flash_firmware, flash_preflight, verified_ota_slot,
)
from pc_app.tests.esp_image_fixture import make_test_image


def make_partition_table():
    import struct
    rows=b"".join(struct.pack("<HBBII16sI",0x50aa,kind,subtype,offset,size,name.encode(),0)
        for kind,subtype,offset,size,name in (
            (1,2,0x9000,0x5000,"nvs"),(1,0,0xe000,0x2000,"otadata"),
            (0,0x10,0x10000,0x400000,"app0"),(0,0x11,0x410000,0x400000,"app1"),
            (1,0x82,0x810000,0x100000,"spiffs")))
    return (rows+b"\xeb\xeb"+b"\xff"*14+hashlib.md5(rows).digest()).ljust(0x1000,b"\xff")


class FirmwareTests(unittest.TestCase):
    def test_verified_actual_active_slot_and_invalid_partition_tables(self):
        data=make_partition_table()
        self.assertEqual(verified_ota_slot(data,0x10000,2048),0x10000)
        self.assertEqual(verified_ota_slot(data,0x410000,2048),0x410000)
        for offset in (0,0x8000,0x9000,0x420000,0x810000):
            with self.assertRaises(ValueError):verified_ota_slot(data,offset,2048)
        for bad in (data[:128],bytes(0x1000),data[:33]+bytes([data[33]^1])+data[34:]):
            with self.assertRaises(ValueError):verified_ota_slot(bad,0x410000,2048)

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


class FirmwareFlashTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.image = self.root / "firmware.bin"
        payload = make_test_image()
        self.image.write_bytes(payload)
        self.digest = hashlib.sha256(payload).hexdigest()

    def test_automatic_usb_reads_partition_table_before_writing_active_slot(self):
        calls=[]
        def esptool_main(args):
            calls.append(args)
            if "read_flash" in args:Path(args[-1]).write_bytes(make_partition_table())
        with patch.dict(sys.modules,{"esptool":SimpleNamespace(main=esptool_main)}):
            flash_firmware("COM7",str(self.image),self.digest,active_offset=0x410000)
        self.assertEqual(calls[0][-4:-1],["read_flash","0x8000","0x1000"])
        self.assertEqual(calls[1][-3:-1],["write_flash","0x410000"])
        calls.clear()
        with patch.dict(sys.modules,{"esptool":SimpleNamespace(main=esptool_main)}):
            with self.assertRaises(ValueError):flash_firmware("COM7",str(self.image),self.digest,active_offset=0x9000)
        self.assertEqual(len(calls),1)

    def test_windowed_flash_supplies_missing_streams_and_restores_them(self):
        for stdout_missing, stderr_missing in ((True, True), (True, False),
                                                (False, True), (False, False)):
            with self.subTest(stdout_missing=stdout_missing, stderr_missing=stderr_missing):
                stdout = None if stdout_missing else io.StringIO()
                stderr = None if stderr_missing else io.StringIO()
                completed = []
                streams = []

                def write_flash(args):
                    streams.extend((sys.stdout, sys.stderr))
                    sys.stdout.write("Connecting...\n")
                    sys.stdout.flush()
                    sys.stderr.write("flasher diagnostic\n")
                    sys.stderr.flush()
                    completed.append(args)

                with (
                    patch.dict(sys.modules, {"esptool": SimpleNamespace(main=write_flash)}),
                    patch.object(sys, "stdout", stdout),
                    patch.object(sys, "stderr", stderr),
                ):
                    flash_firmware("COM7", str(self.image), self.digest)
                    self.assertIs(sys.stdout, stdout)
                    self.assertIs(sys.stderr, stderr)
                self.assertEqual(completed, [[
                    "--chip", "esp32s3", "--port", "COM7", "--baud", "460800",
                    "write_flash", "0x10000", str(self.image.resolve()),
                ]])
                for original, used, expected in zip(
                    (stdout, stderr), streams,
                    ("Connecting...\n", "flasher diagnostic\n"),
                ):
                    if original is None:
                        self.assertTrue(used.closed)
                    else:
                        self.assertIs(used, original)
                        self.assertEqual(original.getvalue(), expected)
                        self.assertFalse(original.closed)

    def test_windowed_flash_preserves_esptool_exceptions_and_restores_streams(self):
        for failure in (RuntimeError("device refused sync"), SystemExit(0),
                        SystemExit(None), SystemExit(2), SystemExit("invalid setting")):
            with self.subTest(failure=repr(failure)):
                streams = []

                def fail_flash(args):
                    streams.extend((sys.stdout, sys.stderr))
                    sys.stdout.flush()
                    sys.stderr.flush()
                    raise failure

                with (
                    patch.dict(sys.modules, {"esptool": SimpleNamespace(main=fail_flash)}),
                    patch.object(sys, "stdout", None),
                    patch.object(sys, "stderr", None),
                ):
                    with self.assertRaises(type(failure)) as caught:
                        flash_firmware("COM7", str(self.image), self.digest)
                    self.assertIs(caught.exception, failure)
                    self.assertIsNone(sys.stdout)
                    self.assertIsNone(sys.stderr)
                self.assertTrue(all(stream.closed for stream in streams))

    def test_windowed_full_flash_preserves_zero_address(self):
        from scripts.merge_flash_images import merge_images
        (self.root / "bootloader.bin").write_bytes(make_test_image())
        (self.root / "partitions.bin").write_bytes(b"\xAA\x50" + bytes(62))
        (self.root / "boot_app0.bin").write_bytes(b"OTA" * 32)
        full = self.root / "full.bin"
        merge_images(self.root, full)
        completed = []

        def write_flash(args):
            sys.stdout.flush()
            completed.append(args)

        with (
            patch.dict(sys.modules, {"esptool": SimpleNamespace(main=write_flash)}),
            patch.object(sys, "stdout", None),
            patch.object(sys, "stderr", None),
        ):
            flash_firmware("COM7", str(full), hashlib.sha256(full.read_bytes()).hexdigest())
        self.assertEqual(completed[0][-3:], ["write_flash", "0x0", str(full.resolve())])

    def test_invalid_image_hash_or_port_never_reaches_esptool(self):
        invalid = self.root / "invalid.bin"
        invalid.write_bytes(b"NO" + bytes(2200))

        def unexpected_flash(args):
            self.fail("Invalid firmware input reached esptool")

        for port, path, digest, message in (
            ("COM7", invalid, None, "ESP firmware image"),
            ("COM7", self.image, "0" * 64, "змінився"),
            ("not-a-port", self.image, self.digest, "Serial порт"),
        ):
            with (
                self.subTest(port=port, path=path, digest=digest),
                patch.dict(sys.modules, {"esptool": SimpleNamespace(main=unexpected_flash)}),
                patch.object(sys, "stdout", None),
                patch.object(sys, "stderr", None),
            ):
                with self.assertRaisesRegex(ValueError, message):
                    flash_firmware(port, str(path), digest)
                self.assertIsNone(sys.stdout)
                self.assertIsNone(sys.stderr)

    def test_real_esptool_reaches_connection_failure_without_console(self):
        try:
            import esptool
            import serial
        except ImportError:
            self.skipTest("Bundled esptool dependencies not yet installed")
        # Keep the real esptool CLI and ESPLoader.connect(), including the
        # sys.stdout.flush() that failed in the --windowed Windows EXE.
        # Replace only physical I/O with loopback and a failed device sync.
        port = serial.serial_for_url("loop://", do_not_open=True)
        self.addCleanup(port.close)
        with (
            patch.object(sys, "stdout", None),
            patch.object(sys, "stderr", None),
            patch("esptool.loader.serial.serial_for_url", return_value=port),
            patch.object(esptool.ESPLoader, "_construct_reset_strategy_sequence",
                         return_value=(None,)),
            patch.object(esptool.ESPLoader, "_connect_attempt",
                         return_value=esptool.FatalError("device refused sync")),
        ):
            with self.assertRaisesRegex(esptool.FatalError, "device refused sync"):
                flash_firmware("COM7", str(self.image), self.digest)
            self.assertIsNone(sys.stdout)
            self.assertIsNone(sys.stderr)
        self.assertFalse(port.is_open)

    def test_worker_preserves_success_and_error_outcomes_without_console(self):
        try:
            from pc_app.maintenance_ui import FlashWorker
        except ImportError:
            self.skipTest("GUI dependencies not yet installed")
        for failure, success, message in (
            (None, True, "Прошивку записано"),
            (SystemExit(0), True, "Прошивку записано"),
            (SystemExit(None), True, "Прошивку записано"),
            (SystemExit(2), False, "Помилка прошивання: 2"),
            (SystemExit("invalid setting"), False, "Помилка прошивання: invalid setting"),
            (RuntimeError("device refused sync"), False, "Помилка прошивання: device refused sync"),
        ):
            with self.subTest(failure=repr(failure)):
                def write_flash(args):
                    sys.stdout.flush()
                    sys.stderr.write("unrelated stderr diagnostic\n")
                    sys.stderr.flush()
                    if failure is not None:
                        raise failure

                worker = FlashWorker("COM7", str(self.image), self.digest)
                outcomes = []
                worker.outcome.connect(lambda ok, text: outcomes.append((ok, text)))
                with (
                    patch.dict(sys.modules, {"esptool": SimpleNamespace(main=write_flash)}),
                    patch.object(sys, "stdout", None),
                    patch.object(sys, "stderr", None),
                ):
                    worker.run()
                    self.assertIsNone(sys.stdout)
                    self.assertIsNone(sys.stderr)
                self.assertEqual(outcomes, [(success, message)])


if __name__ == "__main__":
    unittest.main()
