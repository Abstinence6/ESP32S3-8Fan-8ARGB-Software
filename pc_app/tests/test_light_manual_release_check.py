"""Explicit release checks trigger a new discovery without installing anything."""
import tempfile
import unittest
from pathlib import Path
from pc_app.light.release_updates import ReleasePoll, WINDOWS
from pc_app.light.update_flow import Updates
from pc_app.light.transport import RequestError

class ManualCheckTest(unittest.TestCase):
    def test_manual_check_bypasses_interval_and_requeries(self):
        calls = []
        def fetch(url, limit, deadline):
            calls.append(url)
            return b'[]'
        with tempfile.TemporaryDirectory() as tmp:
            poll = ReleasePoll(WINDOWS, Path(tmp), fetch)
            self.assertFalse(poll.request_check())
            poll.poll(('1.0.1',))
            worker = poll.worker
            if worker is not None:
                worker.join(timeout=5)
            self.assertEqual(poll.status()['state'], 'none')
            self.assertEqual(len(calls), 1)
            poll.poll(('1.0.1',))
            self.assertEqual(len(calls), 1)
            self.assertTrue(poll.request_check())
            poll.poll(('1.0.1',))
            worker = poll.worker
            if worker is not None:
                worker.join(timeout=5)
            self.assertEqual(poll.status()['state'], 'none')
            self.assertEqual(len(calls), 2)
            poll.closed.set()
            self.assertFalse(poll.request_check())
    def test_manual_request_starts_discovery_without_service_tick(self):
        calls = []
        def fetch(url, limit, deadline):
            calls.append(url)
            return b'[]'
        with tempfile.TemporaryDirectory() as tmp:
            updates = Updates(cache=Path(tmp), current=lambda: '1.0.1', fetch=fetch)
            try:
                updates.windows.poll(('1.0.1',))
                worker = updates.windows.worker
                if worker is not None: worker.join(timeout=5)
                self.assertEqual(len(calls), 1)
                updates.check_now('windows')
                worker = updates.windows.worker
                if worker is not None: worker.join(timeout=5)
                self.assertEqual(len(calls), 2)
                self.assertEqual(updates.restart, 'idle')
            finally:
                updates.close()

    def test_disconnected_firmware_and_unknown_component_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            updates = Updates(cache=Path(tmp), current=lambda: '1.0.1')
            try:
                with self.assertRaises(RequestError): updates.check_now('firmware')
                with self.assertRaises(RequestError): updates.check_now('other')
            finally:
                updates.close()
