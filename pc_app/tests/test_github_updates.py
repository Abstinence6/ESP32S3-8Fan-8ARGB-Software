"""Github Releases updater uses strict paired assets, integrity and manual install."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from pc_app.github_updates import (
    REPO, API_URL, FIRMWARE_ZIP, WINDOWS_ZIP, RELEASE_BASE,
    Release, Asset, latest_release, extract_verified_asset,
    download_release,
)


def fake_release(version="v1.2.3"):
    page = f"https://github.com/{REPO}/releases/tag/{version}"
    assets = [
        {
            "name": name,
            "browser_download_url": f"{RELEASE_BASE}{version}/{name}",
            "size": 3333,
        }
        for name in (WINDOWS_ZIP, FIRMWARE_ZIP)
    ]
    return json.dumps({
        "tag_name": version, "html_url": page, "assets": assets,
        "draft": False, "prerelease": False,
    }).encode()


def make_bundle(content, *, component="windows", corrupt=False, traversal=False):
    name = "FanARGBControl.exe"
    if component == "firmware":
        raise NotImplementedError("Use fixture-driven ESP tests for actual firmware")
    checksum = hashlib.sha256(content).hexdigest()
    manifest = {
        "schema": 1, "component": component,
        "source_commit": "a" * 40,
        "files": {name: {"sha256": checksum, "bytes": len(content)}},
    }
    sums = f"{checksum}  {name}\n".encode()
    if corrupt:
        sums = b"f" * 64 + f"  {name}\n".encode()
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, content)
        z.writestr("manifest.json", json.dumps(manifest))
        z.writestr("SHA256SUMS", sums)
        if traversal:
            z.writestr("../malicious.exe", b"bad")
    return stream.getvalue()


class GithubUpdateTests(unittest.TestCase):
    def test_version_order_and_independent_windows_discovery(self):
        from pc_app.github_updates import is_newer_release
        self.assertTrue(is_newer_release("v1.0.9", "v1.0.10"))
        self.assertFalse(is_newer_release("v1.0.10", "v1.0.9"))
        self.assertFalse(is_newer_release("v1.0.9", "v1.0.9"))
        self.assertFalse(is_newer_release("development", "v1.0.9"))
        self.assertFalse(is_newer_release("v1.0.9", "v1.1.0-beta"))
        data = json.loads(fake_release())
        data["assets"] = data["assets"][:1]
        release = latest_release(fetch=lambda *_: json.dumps(data).encode(), component="windows")
        self.assertEqual(release.package("windows").name, WINDOWS_ZIP)
        with self.assertRaises(ValueError):
            latest_release(fetch=lambda *_: json.dumps(data).encode(), component="firmware")

    def test_unknown_installed_build_is_not_reported_as_current(self):
        from pc_app.github_updates import update_status, build_identity, firmware_identity
        release = latest_release(fetch=lambda *_: fake_release("v1.0.20"), component="windows")
        self.assertEqual(update_status("development", release.tag), "unknown")
        self.assertEqual(update_status("", release.tag), "unknown")
        self.assertEqual(update_status("v1.0.19", release.tag), "newer")
        self.assertEqual(update_status("v1.0.20", release.tag), "current")
        self.assertEqual(update_status("v1.0.21", release.tag), "installed_newer")
        self.assertEqual(update_status("development", "v1.1.0-beta"), "invalid")
        self.assertEqual(build_identity("v1.0.20", "a"*40), "v1.0.20 · aaaaaaaa")
        self.assertEqual(firmware_identity({"VERSION":"13"}), "реліз невідомий")
        self.assertEqual(firmware_identity({"RELEASE":"development","BUILD":"b"*40}), "development · bbbbbbbb")
        self.assertEqual(firmware_identity({"RELEASE":"v1.0.20","BUILD":"c"*40}), "v1.0.20 · cccccccc")

    def test_discovery_only_exact_stable_project_release(self):
        release = latest_release(fetch=lambda *_: fake_release())
        self.assertEqual(release.tag, "v1.2.3")
        self.assertEqual(release.package("firmware").name, FIRMWARE_ZIP)
        for version in ("latest", "v1.2.3/../../invalid", "v1.2.3-"):
            with self.assertRaises(ValueError):
                latest_release(fetch=lambda *_, v=version: fake_release(v))
        data = json.loads(fake_release())
        data["assets"][0]["browser_download_url"] = "https://evil.invalid/firmware.zip"
        with self.assertRaises(ValueError):
            latest_release(fetch=lambda *_: json.dumps(data).encode())

    def test_legacy_release_zip_not_discovered_as_prototype(self):
        data = json.loads(fake_release())
        data["assets"][1]["name"] = "ESP32S3-8Fan-8ARGB-firmware.zip"
        data["assets"][1]["browser_download_url"] = RELEASE_BASE + data["tag_name"] + "/" + data["assets"][1]["name"]
        with self.assertRaises(ValueError):
            latest_release(fetch=lambda *_: json.dumps(data).encode())

    def test_verified_exe_download_is_only_saved_not_executed(self):
        content = b"MZ" + bytes(range(128))
        archive = make_bundle(content)
        source = fake_release()
        release = latest_release(fetch=lambda *_: source)
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder) / "new-FanARGBControl.exe"
            patched = Release(
                release.tag, release.page,
                {
                    **release.assets,
                    WINDOWS_ZIP: Asset(WINDOWS_ZIP, release.package("windows").url, len(archive))
                },
            )
            digest, count = download_release(
                patched, "windows", dest, fetch=lambda *_: archive
            )
            self.assertEqual(digest, hashlib.sha256(content).hexdigest())
            self.assertEqual(count, len(content))
            self.assertEqual(dest.read_bytes(), content)
            with self.assertRaises(FileExistsError):
                extract_verified_asset(archive, "windows", dest)

    def test_n16r8_full_release_download_checks_merged_layout(self):
        from pc_app.github_updates import FULL_FIRMWARE_IMAGE, FIRMWARE_FILES, FIRMWARE_TARGET
        from scripts.merge_flash_images import merge_images
        from scripts.build_manifest import generate_manifest
        from pc_app.firmware_update import inspect_flash_image
        from pc_app.tests.esp_image_fixture import make_test_image

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            payload = bytes(32) + bytes.fromhex("3254cdab") + FIRMWARE_TARGET.encode("ascii") + b"\0" + bytes(range(256)) * 9
            (root / "firmware.bin").write_bytes(make_test_image(content=payload))
            (root / "bootloader.bin").write_bytes(make_test_image())
            (root / "partitions.bin").write_bytes(b"\xAA\x50" + bytes(62))
            (root / "boot_app0.bin").write_bytes(b"OTA" * 32)
            merge_images(root, root / FULL_FIRMWARE_IMAGE)
            names = sorted(FIRMWARE_FILES | {FULL_FIRMWARE_IMAGE})
            generate_manifest(
                root, component="firmware",
                environment="esp32s3_n16r8_native_usb_prototype_dc_validated",
                commit="b" * 40, filenames=names,
            )
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as z:
                for name in names + ["manifest.json", "SHA256SUMS"]:
                    z.write(root / name, arcname=name)
                z.writestr("FLASH.txt", "Write at 0x0; NVS reset")
            output = root / "downloaded-full.bin"
            digest, size = extract_verified_asset(stream.getvalue(), "firmware", output)
            self.assertEqual((digest, size, "0x0"), inspect_flash_image(str(output)))
            self.assertEqual(output.read_bytes(), (root / FULL_FIRMWARE_IMAGE).read_bytes())
            output.unlink()
            app_output = root / "downloaded-application.bin"
            app_digest, app_size = extract_verified_asset(
                stream.getvalue(), "firmware", app_output, application=True
            )
            self.assertEqual((app_digest, app_size, "0x10000"),
                             inspect_flash_image(str(app_output)))
            self.assertEqual(app_output.read_bytes(), (root / "firmware.bin").read_bytes())
            app_output.unlink()
            # Even a hash-consistent package may not declare an older GPIO map
            # or a locked/PCB firmware environment.
            original = json.loads((root / "manifest.json").read_text())
            for field, value in (
                ("platformio_env", "esp32s3_n16r8_native_usb_dc_validated"),
                ("platformio_env", "esp32s3_n16r8_native_usb_prototype"),
                ("dc_pwm_unlocked", False),
                ("fan2_gpio_reroute", {"pwm": 18, "tach": 11, "argb": 17}),
                ("argb7_gpio", 46),
                ("gpio_map", {}),
            ):
                with self.subTest(field=field, value=value):
                    manifest = json.loads(json.dumps(original))
                    manifest["target"][field] = value
                    (root / "manifest.json").write_text(json.dumps(manifest))
                    stream = io.BytesIO()
                    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as z:
                        for name in names + ["manifest.json", "SHA256SUMS"]:
                            z.write(root / name, arcname=name)
                    with self.assertRaisesRegex(ValueError, "N16R8"):
                        extract_verified_asset(stream.getvalue(), "firmware", output)
                    self.assertFalse(output.exists())
            # An old application, even with a correctly generated R2 manifest,
            # cannot be accepted as a current R2 release.
            (root / "firmware.bin").write_bytes(make_test_image())
            merge_images(root, root / FULL_FIRMWARE_IMAGE)
            generate_manifest(root, component="firmware", environment="esp32s3_n16r8_native_usb_prototype_dc_validated",
                              commit="b"*40, filenames=names)
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as z:
                for name in names + ["manifest.json", "SHA256SUMS"]:
                    z.write(root / name, arcname=name)
            with self.assertRaisesRegex(ValueError, "PROTOTYPE-R2"):
                extract_verified_asset(stream.getvalue(), "firmware", output)
            self.assertFalse(output.exists())

    def test_crlf_sha256sums_from_windows_release_keeps_integrity_checks(self):
        payload = b"MZ" + bytes(range(128))
        original = make_bundle(payload)
        with zipfile.ZipFile(io.BytesIO(original)) as src:
            items = {name: src.read(name) for name in src.namelist()}
        # Old Windows runner wrote SHA256SUMS in text mode (CRLF).
        items["SHA256SUMS"] = items["SHA256SUMS"].replace(b"\n", b"\r\n")
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in items.items():
                z.writestr(name, data)
        with tempfile.TemporaryDirectory() as tmp:
            saved = Path(tmp) / "FanARGBControl.exe"
            digest, size = extract_verified_asset(archive.getvalue(), "windows", saved)
            self.assertEqual((digest, size),
                             (hashlib.sha256(payload).hexdigest(), len(payload)))
            self.assertEqual(saved.read_bytes(), payload)
            altered = bytearray(payload)
            altered[-1] ^= 1  # same file length; only the hash can detect this
            items["FanARGBControl.exe"] = bytes(altered)
            corrupt = io.BytesIO()
            with zipfile.ZipFile(corrupt, "w", zipfile.ZIP_DEFLATED) as z:
                for name, data in items.items():
                    z.writestr(name, data)
            with self.assertRaisesRegex(ValueError, "Контрольна сума"):
                extract_verified_asset(corrupt.getvalue(), "windows",
                                       Path(tmp) / "bad.exe")

    def test_hash_and_zip_traversal_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder) / "app.exe"
            for corrupt, traversal in ((True, False), (False, True)):
                with self.assertRaises(ValueError):
                    extract_verified_asset(
                        make_bundle(b"MZ" + bytes(20), corrupt=corrupt, traversal=traversal),
                        "windows", dest,
                    )
                self.assertFalse(dest.exists())


if __name__ == "__main__":
    unittest.main()
