"""Hardware-free tests for the Light Windows package acceptance gates."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from pc_app.light import verify_bundle as verify


class LightPackageTest(unittest.TestCase):
    def setUp(self):
        self.modules = set(verify.REQUIRED_MODULES)
        self.entries = {name: "x" for name in verify.REQUIRED_FILES}
        self.entries.update({
            "light_entry": "s", "pyiboot01_bootstrap": "s", "pyi_rth_pyside6": "s",
            "nwinfo\\x64\\nwinfo.exe": "x",
            "PySide6\\QtCore.pyd": "b", "PySide6\\QtNetwork.pyd": "b",
            "PySide6\\Qt6Core.dll": "b", "PySide6\\Qt6Network.dll": "b",
            "PySide6\\QtGui.pyd": "b", "PySide6\\QtWidgets.pyd": "b",
            "PySide6\\Qt6Gui.dll": "b", "PySide6\\Qt6Widgets.dll": "b",
            "PySide6\\plugins\\platforms\\qwindows.dll": "b",
            "SensorHelper\\SensorHelper.exe": "x", "SensorHelper\\_internal\\nwinfo\\x64\\nwinfo.exe": "x",
            "SensorHelper\\_internal\\PySide6\\QtNetwork.pyd": "x",
            "SensorHelper\\_internal\\PySide6\\Qt6Network.dll": "x",
        })

    def test_expected_contents_pass_with_windows_separators(self):
        verify.verify_contents(self.modules, self.entries)

    def test_3d_renderer_and_styles_are_required_for_the_packaged_ui(self):
        for filename in ('case-3d.js', 'case-3d.css'):
            with self.subTest(filename=filename):
                entries = dict(self.entries)
                entries.pop(f'pc_app/light/static/{filename}')
                with self.assertRaisesRegex(ValueError, filename):
                    verify.verify_contents(self.modules, entries)

    def test_prototype_simulation_adapters_are_not_shipped_in_the_real_app(self):
        for filename in ('demo-core.js', 'demo-lighting.js', 'demo-profiles.js', 'demo-system.js'):
            with self.subTest(filename=filename), self.assertRaisesRegex(ValueError, 'Non-Light payload'):
                verify.verify_contents(self.modules, self.entries | {f'pc_app/light/static/{filename}': 'x'})

    def test_removed_game_integration_cannot_be_packaged(self):
        for module in ("pc_app.light.games", "pc_app.light.game_protocols"):
            with self.subTest(module=module), self.assertRaisesRegex(ValueError, "Non-Light payload"):
                verify.verify_contents(self.modules | {module}, self.entries)
        with self.assertRaisesRegex(ValueError, "Non-Light payload"):
            verify.verify_contents(self.modules, self.entries | {"pc_app/light/static/games.js": "x"})

    def test_network_settings_module_must_be_present_in_bundle(self):
        with self.assertRaisesRegex(ValueError, 'pc_app.light.network'):
            verify.verify_contents(self.modules - {'pc_app.light.network'}, self.entries)

    def test_c6_lan_requires_zeroconf_without_the_legacy_ota_uploader(self):
        for module in ('zeroconf', 'pc_app.light.lan', 'pc_app.lan_endpoint'):
            with self.subTest(module=module), self.assertRaisesRegex(ValueError, module):
                verify.verify_contents(self.modules - {module}, self.entries)
        with self.assertRaisesRegex(ValueError, 'pc_app.lan_ota'):
            verify.verify_contents(self.modules | {'pc_app.lan_ota'}, self.entries)

    def test_gpio_module_must_be_present_in_bundle(self):
        with self.assertRaisesRegex(ValueError, 'pc_app.light.gpio'):
            verify.verify_contents(self.modules - {'pc_app.light.gpio'}, self.entries)

    def test_connection_settings_module_must_be_present_in_bundle(self):
        with self.assertRaisesRegex(ValueError, 'pc_app.light.connection'):
            verify.verify_contents(self.modules - {'pc_app.light.connection'}, self.entries)

    def test_smoke_uses_a_fresh_local_settings_directory(self):
        def inspect_launch(*_, **kwargs):
            profile = Path(kwargs['env']['LOCALAPPDATA'])
            self.assertTrue(profile.is_dir())
            self.assertEqual(list(profile.iterdir()), [])
            raise OSError('Synthetic executable stop')

        with patch.object(verify.socket, 'socket'), patch.object(verify.subprocess, 'Popen', side_effect=inspect_launch):
            with self.assertRaisesRegex(OSError, 'Synthetic executable stop'):
                verify.smoke(Path(verify.EXE))

    def test_restart_smoke_requires_expected_image_error_and_verified_rollback(self):
        for code, restored, cleaned, message in (
            (193, True, True, None),
            (216, True, True, None),
            (216, False, True, 'did not roll back'),
            (216, True, False, 'Could not clean'),
            (5, True, True, 'did not roll back'),
        ):
            with self.subTest(code=code, restored=restored, cleaned=cleaned), TemporaryDirectory() as folder:
                executable = Path(folder) / verify.EXE
                executable.write_bytes(b'MZ-original image')
                updater = verify.windows_updater
                original_install = updater.install_staged
                original_cleanup = updater.cleanup_stage

                def install(stage, target, digest, **options):
                    if digest == updater.file_digest(executable):
                        original_cleanup(stage, target)
                        return

                    def reject_image(*_):
                        raise type('LoaderError', (OSError,), {'winerror': code})('Native loader refused test fixture')

                    try:
                        original_install(stage, target, digest, **dict(options, launch=reject_image))
                    finally:
                        if not restored:
                            target.write_bytes(b'MZ-wrong image')

                with patch.object(verify, 'os', SimpleNamespace(name='nt', environ=verify.os.environ)), \
                     patch.object(verify, '_smoke_origin'), patch.object(updater, 'install_staged', side_effect=install), \
                     patch.object(updater, 'cleanup_stage', side_effect=(original_cleanup if cleaned else [False])):
                    if message is None:
                        verify.smoke_restart(executable)
                    else:
                        with self.assertRaisesRegex(ValueError, message):
                            verify.smoke_restart(executable)

    def test_restart_smoke_checks_the_replacement_version_before_launch(self):
        old, new = Path('old') / verify.EXE, Path('new') / verify.EXE
        for current, candidate in (('development', '1.0.0'), ('1.0.0', '1.0.0'), ('2.0.0', '1.0.0')):
            with self.subTest(current=current, candidate=candidate), \
                    patch.object(verify.releases, 'read_asset', return_value=b'packed'), \
                    patch.object(verify, 'inspect_executable', side_effect=[
                        SimpleNamespace(version=current), SimpleNamespace(version=candidate)]):
                with self.assertRaisesRegex(ValueError, 'strictly newer'):
                    verify._check_upgrade(old, new)

    def test_restart_smoke_checks_the_two_actual_bundles(self):
        old, new = Path('old') / verify.EXE, Path('new') / verify.EXE
        with patch.object(verify.releases, 'read_asset', return_value=b'packed'), \
                patch.object(verify, 'inspect_executable', side_effect=[
                    SimpleNamespace(version='1.0.0'), SimpleNamespace(version='1.0.1')]) as inspect:
            verify._check_upgrade(old, new)
        self.assertEqual([call.args[0] for call in inspect.call_args_list], [old, new])

    def test_checks_asset_presence_and_detects_an_extra_application_entry(self):
        self.entries.pop("pc_app/light/static/app.js")
        with self.assertRaisesRegex(ValueError, "static/app.js"):
            verify.verify_contents(self.modules, self.entries)
        self.entries.update({"pc_app/light/static/app.js": "x", "main": "s"})
        with self.assertRaisesRegex(ValueError, "Expected only light_entry"):
            verify.verify_contents(self.modules, self.entries)

    def test_rejects_fan_desktop_and_updater_module_names(self):
        for module in ("pc_app.fan_groups", "fan_groups", "pc_app.main",
                       "pc_app.github_updates", "PySide6.QtWebEngineWidgets"):
            with self.subTest(module=module), self.assertRaisesRegex(ValueError, "Non-Light payload"):
                verify.verify_contents(self.modules | {module}, self.entries)

    def test_rejects_legacy_native_gui_and_stray_helper(self):
        for path in ("PySide6\\Qt6WebEngineCore.dll", "nwinfo/gnwinfo.exe", "misc/SensorHelper.exe"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "Non-Light payload"):
                verify.verify_contents(self.modules, self.entries | {path: "b"})

    def test_requires_audio_capture_runtime_without_legacy_controls(self):
        with self.assertRaisesRegex(ValueError, 'soundcard.mediafoundation'):
            verify.verify_contents(self.modules - {'soundcard.mediafoundation'}, self.entries)
        self.entries.pop('soundcard/mediafoundation.py.h')
        with self.assertRaisesRegex(ValueError, 'soundcard/mediafoundation.py.h'):
            verify.verify_contents(self.modules, self.entries)

    def test_requires_separate_helper_runtime(self):
        self.entries.pop('SensorHelper\\_internal\\nwinfo\\x64\\nwinfo.exe')
        with self.assertRaisesRegex(ValueError, 'SensorHelper'):
            verify.verify_contents(self.modules, self.entries)

    def test_zip_must_contain_only_the_exact_named_executable(self):
        with TemporaryDirectory() as directory:
            executable = Path(directory, verify.EXE)
            archive = Path(directory, verify.ZIP)
            executable.write_bytes(b"build output")
            with ZipFile(archive, "w") as bundle:
                bundle.write(executable, arcname=executable.name)
            verify.verify_archive(executable, archive)
            executable.write_bytes(b"different output")
            with self.assertRaisesRegex(ValueError, "differs"):
                verify.verify_archive(executable, archive)
            with ZipFile(archive, "a") as bundle:
                bundle.writestr("manifest.json", "{}")
            with self.assertRaisesRegex(ValueError, "must contain only"):
                verify.verify_archive(executable, archive)
