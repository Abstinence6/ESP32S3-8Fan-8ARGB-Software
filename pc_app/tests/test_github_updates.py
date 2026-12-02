"""Test component-specific GitHub releases, verified downloads and manual install."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import zipfile

from pc_app.github_updates import (
    FIRMWARE_ZIP, WINDOWS_ZIP,
    Release, Asset, latest_release, extract_verified_asset,
    download_release,
)


SOFTWARE_REPO = "Abstinence6/ESP32S3-8Fan-8ARGB-Software"
FIRMWARE_REPO = "Abstinence6/ESP32S3-8Fan-8ARGB-Firmware"


def fake_release(version="v1.2.3", repo=SOFTWARE_REPO, name=WINDOWS_ZIP):
    releases = f"https://github.com/{repo}/releases"
    return json.dumps({
        "tag_name": version, "html_url": f"{releases}/tag/{version}",
        "draft": False, "prerelease": False,
        "assets": [{
            "name": name, "browser_download_url": f"{releases}/download/{version}/{name}",
            "size": 3333,
        }],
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
    def test_independent_release_endpoints_versions_and_packages(self):
        responses = {
            f"https://api.github.com/repos/{SOFTWARE_REPO}/releases/latest": fake_release("v2.1.0"),
            f"https://api.github.com/repos/{FIRMWARE_REPO}/releases/latest": fake_release(
                "v1.3.7", FIRMWARE_REPO, FIRMWARE_ZIP),
        }

        def fetch(url, limit):
            self.assertIn(url, responses)
            return responses[url]

        windows = latest_release(fetch=fetch)
        firmware = latest_release(fetch=fetch, component="firmware")
        self.assertEqual((windows.tag, windows.package("windows").name), ("v2.1.0", WINDOWS_ZIP))
        self.assertEqual((firmware.tag, firmware.package("firmware").name), ("v1.3.7", FIRMWARE_ZIP))

    def test_missing_release_identifies_its_source_and_other_component_still_works(self):
        for missing, repo, label, available, other_repo, archive in (
            ("windows", SOFTWARE_REPO, "Windows", "firmware", FIRMWARE_REPO, FIRMWARE_ZIP),
            ("firmware", FIRMWARE_REPO, "прошивки", "windows", SOFTWARE_REPO, WINDOWS_ZIP),
        ):
            with self.subTest(missing=missing):
                missing_url = f"https://api.github.com/repos/{repo}/releases/latest"
                available_url = f"https://api.github.com/repos/{other_repo}/releases/latest"

                def open_api(request, timeout):
                    self.assertEqual(request.get_header("Accept"), "application/vnd.github+json")
                    if request.full_url == missing_url:
                        raise HTTPError(missing_url, 404, "Not Found", {}, None)
                    self.assertEqual(request.full_url, available_url)
                    return io.BytesIO(fake_release(repo=other_repo, name=archive))

                with patch("pc_app.github_updates.urlopen", side_effect=open_api) as network:
                    with self.assertRaises(ValueError) as error:
                        latest_release(component=missing)
                    self.assertIn(repo, str(error.exception))
                    self.assertIn(label, str(error.exception))
                    self.assertIn("немає", str(error.exception))
                    self.assertEqual(latest_release(component=available).package(available).name, archive)
                    self.assertEqual(network.call_count, 2)

    def test_api_rate_limit_message_for_each_repository(self):
        for component, repo in (("windows", SOFTWARE_REPO), ("firmware", FIRMWARE_REPO)):
            with self.subTest(component=component):
                url = f"https://api.github.com/repos/{repo}/releases/latest"
                headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1740000000"}
                error = HTTPError(url, 403, "Forbidden", headers, None)
                with patch("pc_app.github_updates.urlopen", side_effect=error):
                    with self.assertRaises(ValueError) as raised:
                        latest_release(component=component)
                self.assertIn(repo, str(raised.exception))
                self.assertRegex(str(raised.exception), r"Спробуй після \d\d:\d\d")

    def test_discovery_checks_release_page_and_archive_source_separately(self):
        monorepo = "Abstinence6/ESP32S3-8Fan-8ARGB"
        for component, repo, other, archive in (
            ("windows", SOFTWARE_REPO, FIRMWARE_REPO, WINDOWS_ZIP),
            ("firmware", FIRMWARE_REPO, SOFTWARE_REPO, FIRMWARE_ZIP),
        ):
            for wrong in (monorepo, other):
                for field in ("html_url", "browser_download_url"):
                    with self.subTest(component=component, wrong=wrong, field=field):
                        data = json.loads(fake_release(repo=repo, name=archive))
                        entry = data if field == "html_url" else data["assets"][0]
                        entry[field] = entry[field].replace(repo, wrong)
                        with self.assertRaises(ValueError):
                            latest_release(fetch=lambda *_: json.dumps(data).encode(),
                                           component=component)

    def test_same_tag_from_other_component_rejected_before_download(self):
        software = json.loads(fake_release())
        firmware = json.loads(fake_release(repo=FIRMWARE_REPO, name=FIRMWARE_ZIP))
        for origin, component, other, requested in (
            (software, "windows", firmware, "firmware"),
            (firmware, "firmware", software, "windows"),
        ):
            with self.subTest(component=component), tempfile.TemporaryDirectory() as folder:
                # The other component's asset has a valid URL and an identical tag.
                data = {**origin, "assets": origin["assets"] + other["assets"]}
                release = latest_release(fetch=lambda *_: json.dumps(data).encode(),
                                         component=component)
                destination = Path(folder) / ("image.bin" if requested == "firmware" else "app.exe")
                with self.assertRaises(ValueError):
                    download_release(release, requested, destination,
                                     fetch=lambda *_: self.fail("Unexpected archive download"))
                self.assertFalse(destination.exists())

    def test_version_order(self):
        from pc_app.github_updates import is_newer_release
        self.assertTrue(is_newer_release("v1.0.9", "v1.0.10"))
        self.assertFalse(is_newer_release("v1.0.10", "v1.0.9"))
        self.assertFalse(is_newer_release("v1.0.9", "v1.0.9"))
        self.assertFalse(is_newer_release("development", "v1.0.9"))
        self.assertFalse(is_newer_release("v1.0.9", "v1.1.0-beta"))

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
        self.assertEqual(release.package("windows").name, WINDOWS_ZIP)
        for version in ("latest", "v1.2.3/../../invalid", "v1.2.3-"):
            with self.assertRaises(ValueError):
                latest_release(fetch=lambda *_, v=version: fake_release(v))
        data = json.loads(fake_release())
        data["assets"][0]["browser_download_url"] = "https://evil.invalid/firmware.zip"
        with self.assertRaises(ValueError):
            latest_release(fetch=lambda *_: json.dumps(data).encode())

    def test_legacy_release_zip_not_discovered_as_prototype(self):
        old_zip = "ESP32S3-8Fan-8ARGB-firmware.zip"
        with self.assertRaises(ValueError):
            latest_release(fetch=lambda *_: fake_release(repo=FIRMWARE_REPO, name=old_zip),
                           component="firmware")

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
            with patch("pc_app.github_updates.urlopen", return_value=io.BytesIO(archive)) as network:
                digest, count = download_release(patched, "windows", dest)
            request = network.call_args.args[0]
            self.assertEqual(request.full_url, release.package("windows").url)
            self.assertEqual(request.get_header("Accept"), "application/octet-stream")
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
