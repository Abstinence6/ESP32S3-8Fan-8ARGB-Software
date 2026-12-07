"""Windows artifact producer and startup receipt invariants (no GitHub writes)."""
from hashlib import sha256
import errno
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pc_app.light import __main__ as entry, release_updates as releases, update_flow
from pc_app.light.server import create_server
from pc_app.tests.test_light_releases import bare_pe, pe
from scripts import package_light_release as producer


class LightReleaseProducer(unittest.TestCase):
    def test_release_tags_have_distinct_strict_names_and_native_version_bounds(self):
        self.assertEqual(producer.windows_tag('light-windows-v1.10.2'), '1.10.2')
        for tag in ('v1.10.2', 'light-waveshare-c6-zero-r10', 'light-windows-v1.01.2',
                    'light-windows-v1.2.65536', 'light-windows-v1.2.3-rc1'):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                producer.windows_tag(tag)

    def test_version_resource_contains_light_identity_not_main_identity(self):
        resource = producer.windows_resource('1.10.2', 'a' * 40)
        self.assertIn('filevers=(1, 10, 2, 0)', resource)
        self.assertIn("StringStruct('ProductName', 'FanARGBLight')", resource)
        self.assertIn("StringStruct('OriginalFilename', 'FanARGBLight.exe')", resource)
        self.assertIn("StringStruct('SourceCommit', '" + 'a' * 40 + "')", resource)
        self.assertIn('filevers=(0, 0, 0, 0)', producer.windows_resource('development', 'unknown'))

    def test_pe_without_native_light_identity_is_not_stageable(self):
        raw = bare_pe()
        release = releases.Release('1.2.3', 'a' * 40, len(raw), sha256(raw).hexdigest())
        with self.assertRaisesRegex(ValueError, 'native Light identity'):
            releases.verify_windows_identity(raw, release)

    def test_frozen_installed_identity_must_match_native_resource(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        identity, executable = root / 'light-build.json', root / 'FanARGBLight.exe'
        identity.write_text(json.dumps({'product': 'FanARGBLight', 'version': '1.2.3', 'commit': 'a' * 40}))
        executable.write_bytes(pe())
        with patch.object(update_flow, 'IDENTITY', identity), patch.object(update_flow.sys, 'executable', str(executable)), \
             patch.object(update_flow.windows_updater, 'supported', return_value=True):
            self.assertIsNone(update_flow.installed_version())
            executable.write_bytes(pe('1.2.3'))
            self.assertEqual(update_flow.installed_version(), '1.2.3')

    def test_startup_cleanup_only_after_helper_receipt(self):
        with patch.object(update_flow.windows_updater, 'startup_confirmed', side_effect=[False, True, True]), \
             patch.object(update_flow.windows_updater, 'cleanup_stage', side_effect=[False, True]) as cleanup:
            self.assertTrue(update_flow.finish_startup(Path('stage'), Path('target'), 'nonce', pause=lambda _: None))
        self.assertEqual(cleanup.call_count, 2)
        with patch.object(update_flow.windows_updater, 'startup_confirmed', return_value=False), \
             patch.object(update_flow.windows_updater, 'cleanup_stage') as cleanup:
            self.assertFalse(update_flow.finish_startup(Path('stage'), Path('target'), 'nonce', pause=lambda _: None))
        cleanup.assert_not_called()

    def test_replacement_retries_exclusive_bind_only_without_an_active_listener(self):
        blocked = OSError(errno.EADDRINUSE, 'busy')
        replacement = object()
        with patch.object(entry, 'create_server', side_effect=[blocked, replacement]) as create, \
             patch.object(entry.socket, 'create_connection', side_effect=ConnectionRefusedError), \
             patch.object(entry.time, 'sleep'):
            self.assertIs(entry.start_server(restarting=True), replacement)
        self.assertEqual(create.call_count, 2)

        with patch.object(entry, 'create_server', side_effect=blocked) as create, \
             patch.object(entry.socket, 'create_connection'):
            with self.assertRaises(entry.ListenerOccupied):
                entry.start_server(restarting=True)
            with self.assertRaises(OSError):
                entry.start_server(restarting=False)
        self.assertEqual(create.call_count, 2)

    def test_failed_bind_does_not_close_updates_owned_by_retrying_caller(self):
        updates = update_flow.Updates(current=lambda: None)
        with create_server(port=0) as existing:
            with self.assertRaises(OSError):
                create_server(port=existing.server_port, updates=updates)
        self.assertFalse(updates.closed)
        with create_server(port=0, updates=updates):
            pass
        self.assertTrue(updates.closed)
