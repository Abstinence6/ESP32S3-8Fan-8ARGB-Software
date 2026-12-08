"""Bounded local history of distinct, measured PC sensor receipts."""
from __future__ import annotations

from contextlib import closing
import csv
from datetime import datetime, timezone
import io
import sqlite3
import time

RETENTION_SECONDS = 30 * 86400
MAX_ROWS = 500_000
GRAPH_SECONDS = 300
GRAPH_LIMIT = 8_000
CSV_LIMIT = 50_000
CSV_SECONDS = 86400


def safe_cell(value):
    return "'" + value if value[:1] in ('\t', '\r', '\n') or value.lstrip()[:1] in ('=', '+', '-', '@') else value


class SensorHistory:
    def __init__(self, path):
        self.path = path
        self.error = None
        self._last = {}
        self._next_prune = 0.0

    def __enter__(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(self._connect()) as db, db:
                db.execute('PRAGMA journal_mode=WAL')
                db.execute('CREATE TABLE IF NOT EXISTS samples ('
                           'ts REAL NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, '
                           'value REAL NOT NULL, unit TEXT NOT NULL)')
                db.execute('CREATE INDEX IF NOT EXISTS samples_ts ON samples(ts)')
                self._prune(db, time.time())
        except (OSError, sqlite3.Error):
            self.error = 'Could not open local sensor history.'
        return self

    def __exit__(self, *exc):
        pass  # Connections are scoped to each operation and never cross threads.

    def _connect(self):
        return sqlite3.connect(self.path, timeout=0.4)

    def _prune(self, db, now):
        db.execute('DELETE FROM samples WHERE ts < ?', (now - RETENTION_SECONDS,))
        db.execute('DELETE FROM samples WHERE rowid <= '
                   '(SELECT rowid FROM samples ORDER BY rowid DESC LIMIT 1 OFFSET ?)', (MAX_ROWS,))
        self._next_prune = now + 300

    def record(self, readings, stamps):
        if self.error:
            return
        wall, monotonic = time.time(), time.monotonic()
        rows = []
        accepted = {}
        for sensor_id, name, value, unit in readings:
            stamp = stamps.get(sensor_id)
            if stamp is None or not 0 <= monotonic - stamp < 8:
                continue
            if stamp - self._last.get(sensor_id, float('-inf')) < 4:
                continue
            accepted[sensor_id] = stamp
            rows.append((wall - (monotonic - stamp), sensor_id[:256], name[:256], value, unit[:20]))
        if not rows and wall < self._next_prune:
            return
        try:
            with closing(self._connect()) as db, db:
                db.executemany('INSERT INTO samples VALUES (?, ?, ?, ?, ?)', rows)
                if wall >= self._next_prune:
                    self._prune(db, wall)
        except (OSError, sqlite3.Error) as exc:
            # Another SQLite connection may briefly own the writer lock.
            # Do not mark receipts as recorded until the transaction succeeds.
            code = getattr(exc, 'sqlite_errorcode', 0) & 0xff
            if not isinstance(exc, sqlite3.Error) or code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                self.error = 'Could not save local sensor history.'
            return
        self._last.update(accepted)
        self._last = {key: ts for key, ts in self._last.items() if monotonic - ts < 60}

    def rows(self, span, ceiling):
        if self.error:
            raise OSError(self.error)
        end = time.time()
        try:
            with closing(self._connect()) as db:
                rows = db.execute('SELECT ts, id, name, value, unit FROM samples WHERE ts BETWEEN ? AND ? '
                                  'ORDER BY ts DESC, rowid DESC LIMIT ?', (end - span, end, ceiling + 1)).fetchall()
        except (OSError, sqlite3.Error) as exc:
            raise OSError('Could not read local sensor history.') from exc
        return end, rows[:ceiling][::-1], len(rows) > ceiling

    def graph(self):
        end, rows, truncated = self.rows(GRAPH_SECONDS, GRAPH_LIMIT)
        return dict(supported=True, end_ms=int(end * 1000), truncated=truncated,
                    rows=[dict(time_ms=int(ts * 1000), id=sensor_id, name=name, value=value, unit=unit)
                          for ts, sensor_id, name, value, unit in rows])

    def csv(self):
        _, rows, truncated = self.rows(CSV_SECONDS, CSV_LIMIT)
        output = io.StringIO(newline='')
        writer = csv.writer(output)
        writer.writerow(('observed_utc', 'sensor_id', 'name', 'value', 'unit'))
        for stamp, sensor_id, name, value, unit in rows:
            when = datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec='milliseconds')
            writer.writerow((when, safe_cell(sensor_id), safe_cell(name), value, safe_cell(unit)))
        return output.getvalue().encode('utf-8-sig'), truncated
