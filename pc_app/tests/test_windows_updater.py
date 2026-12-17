from pathlib import Path
import hashlib
import tempfile
import unittest
from unittest.mock import Mock, ANY

from pc_app.windows_updater import (
    install_staged, cleanup_stage, UpdateUnconfirmed, wait_startup, record_startup_error,
)


class WindowsUpdaterTests(unittest.TestCase):
    def setup_stage(self, root):
        target = root / "Renamed Fan Control.exe"
        target.write_bytes(b"MZ-old")
        stage = root / ".fanargb-update-abc12345"
        stage.mkdir()
        (stage / "helper.exe").write_bytes(target.read_bytes())
        (stage / "new.exe").write_bytes(b"MZ-new")
        return stage, target, hashlib.sha256(b"MZ-new").hexdigest()

    def test_atomic_replace_and_restart_original_path(self):
        with tempfile.TemporaryDirectory() as folder:
            stage, target, sha = self.setup_stage(Path(folder))
            launch = Mock()
            confirm = Mock()
            install_staged(stage, target, sha, launch=launch, confirm=confirm)
            self.assertEqual(target.read_bytes(), b"MZ-new")
            launch.assert_called_once_with(target, "--fanargb-verify-update", str(stage), ANY)
            confirm.assert_called_once_with(launch.return_value, stage, ANY)
            self.assertTrue(cleanup_stage(stage, target))

    def test_bad_digest_and_locked_target_preserve_previous_exe(self):
        with tempfile.TemporaryDirectory() as folder:
            stage, target, sha = self.setup_stage(Path(folder))
            launch = Mock()
            with self.assertRaises(ValueError):
                install_staged(stage, target, "0"*64, launch=launch)
            replace = Mock(side_effect=PermissionError("locked"))
            with self.assertRaises(PermissionError):
                install_staged(stage, target, sha, replace=replace, launch=launch)
            self.assertEqual(target.read_bytes(), b"MZ-old")
            launch.assert_not_called()

    def test_failed_restart_rolls_back(self):
        with tempfile.TemporaryDirectory() as folder:
            stage, target, sha = self.setup_stage(Path(folder))
            with self.assertRaises(OSError):
                install_staged(stage, target, sha, launch=Mock(side_effect=OSError("cannot start")))
            self.assertEqual(target.read_bytes(), b"MZ-old")
            self.assertTrue((stage / "helper.exe").exists())

    def test_crash_before_ready_rolls_back(self):
        with tempfile.TemporaryDirectory() as folder:
            stage, target, sha = self.setup_stage(Path(folder))
            with self.assertRaises(OSError):
                install_staged(stage, target, sha, launch=Mock(),
                               confirm=Mock(side_effect=OSError("crashed before ready")))
            self.assertEqual(target.read_bytes(), b"MZ-old")

    def test_running_unconfirmed_process_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as folder:
            stage, target, sha = self.setup_stage(Path(folder))
            with self.assertRaises(UpdateUnconfirmed):
                install_staged(stage, target, sha, launch=Mock(),
                               confirm=Mock(side_effect=UpdateUnconfirmed("still running")))
            self.assertEqual(target.read_bytes(), b"MZ-new")
            self.assertEqual((stage / "helper.exe").read_bytes(), b"MZ-old")

    def test_verification_exit_during_gui_contention_preserves_both_binaries(self):
        with tempfile.TemporaryDirectory() as folder:
            stage, target, sha = self.setup_stage(Path(folder))
            # Exit status reserved for a verifier that could not own the GUI.
            process = Mock(poll=Mock(return_value=3))
            with self.assertRaises(UpdateUnconfirmed):
                install_staged(stage, target, sha, launch=Mock(return_value=process))
            self.assertEqual(target.read_bytes(), b"MZ-new")
            self.assertEqual((stage / "helper.exe").read_bytes(), b"MZ-old")
            self.assertFalse((stage / "confirmed").exists())

    def test_failed_startup_retains_diagnostic_and_reports_exit_code(self):
        with tempfile.TemporaryDirectory() as folder:
            stage, target, sha = self.setup_stage(Path(folder))
            record_startup_error(stage, target, 'Loopback verification /api/state: TimeoutError')
            process = Mock(poll=Mock(return_value=1))
            with self.assertRaisesRegex(OSError, r'(?s)код 1.*TimeoutError'):
                install_staged(stage, target, sha, launch=Mock(return_value=process))
            self.assertEqual(target.read_bytes(), b"MZ-old")
            self.assertIn('TimeoutError', (stage / 'startup-error.txt').read_text(encoding='utf-8'))
            self.assertTrue(cleanup_stage(stage, target))

    def test_unconfirmed_diagnostic_does_not_trigger_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            stage, target, sha = self.setup_stage(Path(folder))
            record_startup_error(stage, target, 'Startup still pending')
            process = Mock(poll=Mock(return_value=None))
            with self.assertRaises(UpdateUnconfirmed):
                install_staged(stage, target, sha, launch=Mock(return_value=process),
                               confirm=lambda child, stage, token: wait_startup(child, stage, token, timeout=0))
            self.assertEqual(target.read_bytes(), b"MZ-new")
            self.assertEqual((stage / 'helper.exe').read_bytes(), b"MZ-old")

    def test_cleanup_rejects_unrelated_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "app.exe"
            target.write_bytes(b"MZ-old")
            unrelated = root / "important"
            unrelated.mkdir()
            (unrelated / "helper.exe").write_bytes(b"important")
            self.assertFalse(cleanup_stage(unrelated, target))
            self.assertTrue((unrelated / "helper.exe").exists())
