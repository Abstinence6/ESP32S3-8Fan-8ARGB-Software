"""Expose fresh NWinfo/optional helper readings without coupling them to USB."""
from __future__ import annotations

from collections.abc import Callable
import json
import math
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
import time
from threading import Condition, Event, Thread

from ..nwinfo_sensors import NwinfoSensorSampler, SENSOR_POLL_KEY, SENSOR_POLL_MS_OPTIONS, sensor_poll_interval_ms


def _load_interval(path):
    if path is not None:
        try:
            with path.open('rb') as source:
                data = json.loads(source.read(513))
                if source.tell() <= 512 and isinstance(data, dict):
                    return sensor_poll_interval_ms(data.get(SENSOR_POLL_KEY))
        except (OSError, ValueError, RecursionError):
            pass
    return sensor_poll_interval_ms(None)


def _save_interval(path, interval):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False)
    temporary = Path(temp.name)
    try:
        with temp:
            json.dump({SENSOR_POLL_KEY: interval}, temp)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


class LightSensors:
    def __init__(self, *, platform=sys.platform, sampler_factory: Callable[[], NwinfoSensorSampler] = NwinfoSensorSampler,
                 settings: Path | None = None, history=None):
        self._supported = platform == "win32"
        self._sampler_factory = sampler_factory
        self._settings = settings
        self._history = history
        self._interval_ms = _load_interval(settings)
        self._changed = Condition()
        self._stop = False
        self._running = False
        self._retry = False
        self.ready = Event()
        self._result = ([], "NWinfo only supports Windows." if not self._supported else None)
        self._updated_at = None
        self._polled_at_ms = None
        self._helper_connected = None
        self._reactive_rows = []
        self._worker = None

    def __enter__(self):
        if self._supported:
            self._running = True
            self._worker = Thread(target=self._run, name="LightSensors")
            self._worker.start()
        return self

    def __exit__(self, *exc):
        with self._changed:
            self._stop = True
            self._changed.notify()
        if self._worker is not None:
            self._worker.join()

    def snapshot(self):
        rows, error, _ = self.readback()
        return rows, error

    def reactive_snapshot(self):
        with self._changed:
            now = time.monotonic()
            fresh_for = max(3, 2 * self._interval_ms / 1000)
            return [row for stamp, row in self._reactive_rows if 0 <= now - stamp < fresh_for]

    def readback(self):
        with self._changed:
            rows, error = self._result
            stale = self._updated_at is not None and time.monotonic() - self._updated_at > max(3, 2 * self._interval_ms / 1000)
            if stale:
                rows, error = [], "NWinfo sampling is temporarily unavailable."
            status = dict(supported=self._supported, running=self._running, interval_ms=self._interval_ms,
                          last_poll_ms=self._polled_at_ms, stale=stale,
                          helper_connected=self._helper_connected if not stale and self._running else None)
            return rows, error, status

    def set_interval(self, interval):
        if type(interval) is not int or interval not in SENSOR_POLL_MS_OPTIONS:
            raise ValueError("Unsupported PC sensor polling interval.")
        with self._changed:
            if not self._supported or self._settings is None:
                raise OSError("PC sensor settings are unavailable.")
            _save_interval(self._settings, interval)
            self._interval_ms = interval
            self._changed.notify()

    def retry(self):
        with self._changed:
            if not self._running or self._stop:
                raise OSError("PC sensor sampler is unavailable.")
            self._retry = True
            self._changed.notify()

    def _publish(self, rows, error, *, reactive_rows=(), polled=True, helper_connected=None):
        with self._changed:
            self._result = rows, error
            self._reactive_rows = list(reactive_rows)
            if polled:
                self._updated_at = time.monotonic()
                self._polled_at_ms = time.time_ns() // 1_000_000
            else:
                self._running = False
            self._helper_connected = helper_connected
        self.ready.set()

    def _run(self):
        try:
            try:
                sampler = self._sampler_factory()
            except ImportError:
                self._publish([], "Install the Windows sensor dependencies (PySide6 and psutil).", polled=False)
                return
            except (OSError, RuntimeError) as exc:
                self._publish([], str(exc), polled=False)
                return
            try:
                self._poll(sampler)
            finally:
                sampler.close()
        finally:
            with self._changed:
                self._running = False

    def _poll(self, sampler):
        started = float('-inf')
        applied_interval = None
        while True:
            with self._changed:
                while not self._stop and not self._retry:
                    delay = started + self._interval_ms / 1000 - time.monotonic()
                    if delay <= 0:
                        break
                    self._changed.wait(delay)
                if self._stop:
                    return
                interval, retry = self._interval_ms, self._retry
                self._retry = False
            started = time.monotonic()
            try:
                if interval != applied_interval:
                    sampler.set_poll_interval_ms(interval)
                    applied_interval = interval
                if retry:
                    sampler.refresh_all()
                temperatures = sampler.poll(now=started) or []
                readings = {item.sensor_id: ("temp", item.name, item.celsius, "°C") for item in temperatures}
                readings.update({item.sensor_id: ("metric", item.name, item.value, item.unit)
                                 for item in sampler.metrics if item.kind != "fan"})
                valid = sorted(((sensor_id, kind, name, value, unit)
                                for sensor_id, (kind, name, value, unit) in readings.items()
                                if type(value) in (int, float) and math.isfinite(value)),
                               key=lambda row: row[2].casefold())
                rows = [dict(name=name, value=value, unit=unit, **({'id': sensor_id} if self._history else {}))
                        for sensor_id, _, name, value, unit in valid]
                warning = "; ".join(f"{provider}: {error}" for provider, error in sorted(sampler.problems.items()))
                helper = sampler.helper_connected if sampler.unprivileged else None
                stamps = sampler.sample_stamps(time.monotonic()) if valid else {}
                reactive_rows = [(stamps[sensor_id], dict(id=f'{kind}:{sensor_id}', name=name, value=value, unit=unit))
                                 for sensor_id, kind, name, value, unit in valid if sensor_id in stamps]
                if self._history is not None:
                    self._history.record([(sensor_id, name, value, unit) for sensor_id, _, name, value, unit in valid], stamps)
                self._publish(rows, warning or None, reactive_rows=reactive_rows, helper_connected=helper)
            except (OSError, RuntimeError) as exc:
                self._publish([], str(exc))
