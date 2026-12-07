"""Read-only local IPC for the separately elevated sensor helper."""
from __future__ import annotations

import getpass
import hashlib
import json
import math
import os
import re
import time

from PySide6.QtCore import QObject, QTimer, QElapsedTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket

try:
    from .monitor import TemperatureSensor
    from .nwinfo_sensors import HardwareMetric, SensorBatch, NwinfoSensorSampler
except ImportError:
    from monitor import TemperatureSensor
    from nwinfo_sensors import HardwareMetric, SensorBatch, NwinfoSensorSampler


SCHEMA_VERSION = 1
MAX_MESSAGE_BYTES = 64 * 1024
MAX_SAMPLE_AGE_SECONDS = 5.0
MAX_TEMPERATURE_C = 125.0
PRIVILEGED_PROVIDERS = frozenset({"CPU", "DIMM", "INTEL", "ZEN"})
_METRIC_UNITS = {"%", "RPM", "IOPS", "ms", "MHz", "W", "V"}
_KIND_UNITS = {
    "load": {"%"}, "fan": {"RPM"}, "disk": {"IOPS", "ms"},
    "frequency": {"MHz"}, "power": {"W"}, "voltage": {"V"},
}
_SENSOR_ID = re.compile(r"^nwinfo/(?:cpu|dimm|intel|zen)/[a-z0-9%._~/-]{1,220}$")


def local_server_name() -> str:
    """Return a stable per-user endpoint name without storing credentials."""
    identity = "\\".join((os.environ.get("USERDOMAIN", ""), getpass.getuser()))
    suffix = hashlib.sha256(identity.casefold().encode("utf-8")).hexdigest()[:24]
    return f"FanARGB.SensorHelper.{suffix}.v1"


def _provider_for_sensor_id(sensor_id: str) -> str | None:
    parts = sensor_id.split("/", 2)
    if len(parts) != 3 or parts[0] != "nwinfo":
        return None
    provider = parts[1].upper()
    return provider if provider in PRIVILEGED_PROVIDERS else None


def _sensor_stamp(sampler: NwinfoSensorSampler, provider: str, metric: bool) -> float | None:
    source = sampler._metric_latest if metric else sampler._latest
    item = source.get(provider)
    return item[0] if item else None


class SensorHelperServer(QObject):
    """Serve cached privileged readings; the protocol has no write commands."""

    def __init__(self, parent: QObject | None = None, sampler=None):
        super().__init__(parent)
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.newConnection.connect(self._serve_next)
        self.sampler = sampler or NwinfoSensorSampler()
        self.sampler.set_enabled(set(PRIVILEGED_PROVIDERS))
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._sample)
        self._cached = self._encode_snapshot()

    def start(self) -> bool:
        if os.name != "nt":
            return False
        try:
            from .autostart import is_elevated
        except ImportError:
            from autostart import is_elevated
        if not is_elevated():
            return False
        if not self.server.listen(local_server_name()):
            return False
        self._sample()
        self.timer.start()
        return True

    def stop(self) -> None:
        self.timer.stop()
        if self.server.isListening():
            self.server.close()
        self.server.removeServer(local_server_name())
        self.sampler.close()

    def _sample(self) -> None:
        self.sampler.poll()
        self._cached = self._encode_snapshot()

    def _encode_snapshot(self) -> bytes:
        now = time.monotonic()
        rows: list[dict[str, object]] = []
        for sensor in self.sampler._fresh_temperature_sensors(now):
            provider = _provider_for_sensor_id(sensor.sensor_id)
            stamp = _sensor_stamp(self.sampler, provider or "", False)
            if provider is None or stamp is None or not (0 <= now - stamp < MAX_SAMPLE_AGE_SECONDS):
                continue
            rows.append({
                "id": sensor.sensor_id, "name": sensor.name, "value": sensor.celsius,
                "unit": "C", "kind": "temperature", "sampled": stamp,
            })
        for metric in self.sampler._fresh_metrics(now):
            provider = _provider_for_sensor_id(metric.sensor_id)
            stamp = _sensor_stamp(self.sampler, provider or "", True)
            if provider is None or stamp is None or not (0 <= now - stamp < MAX_SAMPLE_AGE_SECONDS):
                continue
            rows.append({
                "id": metric.sensor_id, "name": metric.name, "value": metric.value,
                "unit": metric.unit, "kind": metric.kind, "sampled": stamp,
            })
        data = json.dumps({"v": SCHEMA_VERSION, "samples": rows},
                          ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        return data[:MAX_MESSAGE_BYTES] if len(data) <= MAX_MESSAGE_BYTES else b'{"v":1,"samples":[]}\n'

    def _serve_next(self) -> None:
        while self.server.hasPendingConnections():
            socket = self.server.nextPendingConnection()
            if socket is None:
                continue
            socket.setReadBufferSize(128)
            socket.setProperty("sensor_helper_request", b"")
            socket.readyRead.connect(lambda s=socket: self._read_request(s))
            socket.disconnected.connect(socket.deleteLater)
            QTimer.singleShot(3000, lambda s=socket: self._expire_socket(s))

    @staticmethod
    def _expire_socket(socket: QLocalSocket) -> None:
        try:
            if socket.state() != QLocalSocket.LocalSocketState.UnconnectedState:
                socket.abort()
        except RuntimeError:
            pass

    def _read_request(self, socket: QLocalSocket) -> None:
        request = bytes(socket.property("sensor_helper_request") or b"") + bytes(socket.readAll())
        if len(request) > MAX_MESSAGE_BYTES:
            socket.abort()
            socket.deleteLater()
            return
        if b"\n" not in request:
            socket.setProperty("sensor_helper_request", request)
            return
        if request != b"SNAPSHOT\n":
            socket.abort()
            socket.deleteLater()
            return
        socket.write(self._cached)
        socket.flush()
        socket.disconnectFromServer()


class SensorHelperClient:
    """Fetch one bounded, validated snapshot from the per-user helper."""

    def snapshot(self, timeout_ms: int = 250) -> SensorBatch:
        socket = QLocalSocket()
        socket.connectToServer(local_server_name())
        if not socket.waitForConnected(timeout_ms):
            raise RuntimeError("Сенсорний помічник не підключений")
        socket.write(b"SNAPSHOT\n")
        if not socket.waitForBytesWritten(timeout_ms):
            raise RuntimeError("Не вдалося надіслати запит сенсорному помічнику")
        timer = QElapsedTimer()
        timer.start()
        payload = bytearray()
        while b"\n" not in payload and timer.elapsed() < timeout_ms:
            if socket.bytesAvailable() == 0 and not socket.waitForReadyRead(max(1, timeout_ms - timer.elapsed())):
                break
            payload.extend(bytes(socket.readAll()))
            if len(payload) > MAX_MESSAGE_BYTES:
                break
        socket.disconnectFromServer()
        if len(payload) > MAX_MESSAGE_BYTES or not payload.endswith(b"\n"):
            raise RuntimeError("Некоректний розмір відповіді сенсорного помічника")
        try:
            message = json.loads(payload[:-1].decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("Некоректна відповідь сенсорного помічника") from exc
        if not isinstance(message, dict) or message.get("v") != SCHEMA_VERSION:
            raise RuntimeError("Непідтримувана версія сенсорного помічника")
        samples = message.get("samples")
        if not isinstance(samples, list) or len(samples) > 512:
            raise RuntimeError("Некоректний список датчиків помічника")
        now = time.monotonic()
        temperatures: dict[str, TemperatureSensor] = {}
        metrics: dict[str, HardwareMetric] = {}
        stamps = {}
        for row in samples:
            parsed = self._parse_sample(row, now)
            if parsed is None:
                continue
            provider, sensor, metric = parsed
            if metric is not None:
                metrics[metric.sensor_id] = metric
                stamps[metric.sensor_id] = float(row['sampled'])
            elif sensor is not None:
                temperatures[sensor.sensor_id] = sensor
                stamps[sensor.sensor_id] = float(row['sampled'])
        return SensorBatch(sorted(temperatures.values(), key=lambda s: s.name.casefold()),
                           sorted(metrics.values(), key=lambda m: (m.kind, m.name.casefold())), stamps=stamps)

    @staticmethod
    def _parse_sample(row, now):
        if not isinstance(row, dict):
            return None
        sensor_id, name = row.get("id"), row.get("name")
        provider = _provider_for_sensor_id(sensor_id) if isinstance(sensor_id, str) else None
        value, unit, kind, stamp = row.get("value"), row.get("unit"), row.get("kind"), row.get("sampled")
        if (provider is None or not isinstance(sensor_id, str) or not _SENSOR_ID.fullmatch(sensor_id)
                or not isinstance(name, str) or not name or len(name) > 180
                or not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(float(value)) or not isinstance(stamp, (int, float))
                or isinstance(stamp, bool) or not math.isfinite(float(stamp))
                or not (0 <= now - float(stamp) < MAX_SAMPLE_AGE_SECONDS)):
            return None
        if kind == "temperature" and unit == "C" and 5.0 <= float(value) <= MAX_TEMPERATURE_C:
            return provider, TemperatureSensor(sensor_id, name, float(value)), None
        if (kind in _KIND_UNITS and unit in _METRIC_UNITS and unit in _KIND_UNITS[kind]):
            limits = {"%": 100, "RPM": 30000, "IOPS": 100000000,
                      "ms": 60000, "MHz": 20000, "W": 3000, "V": 25}
            if 0 <= float(value) <= limits[unit]:
                return provider, None, HardwareMetric(sensor_id, name, float(value), unit, kind)
        return None
