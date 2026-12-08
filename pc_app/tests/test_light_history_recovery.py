"""Regression coverage for transient SQLite writer contention."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from pc_app.light.history import SensorHistory


class LightHistoryRecoveryTest(unittest.TestCase):
    def test_busy_writer_recovers_without_losing_deduplication(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'history.sqlite3'
            with SensorHistory(path) as history, closing(sqlite3.connect(path)) as blocker:
                readings = [('gpu', 'GPU', 42.5, 'C')]
                stamps = {'gpu': time.monotonic()}
                blocker.execute('BEGIN IMMEDIATE')
                try:
                    history.record(readings, stamps)
                    self.assertIsNone(history.error)
                    self.assertEqual(history.graph()['rows'], [])
                finally:
                    blocker.rollback()
                history.record(readings, stamps)
                history.record(readings, stamps)
                self.assertEqual([row['value'] for row in history.graph()['rows']], [42.5])

    def test_permanent_write_failure_still_reports_error(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'history.sqlite3'
            with SensorHistory(path) as history:
                with patch.object(history, '_connect', side_effect=OSError('fixture')):
                    history.record([('gpu', 'GPU', 42.5, 'C')], {'gpu': time.monotonic()})
                self.assertEqual(history.error, 'Could not save local sensor history.')
                with self.assertRaises(OSError):
                    history.graph()
