"""Evidence-based network states; losing TCP never proves Wi-Fi went down."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
import re
import time

WIFI_OBSERVATION_TTL = 15.0  # Wi-Fi readback is polled every 5 s.


def device_id(value):
    return value.lower() if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{12}", value) else None


def _integer(fields, key, low=0, high=0xffffffff):
    raw = fields.get(key, "")
    if not re.fullmatch(r"-?[0-9]{1,10}", raw):
        return None
    value = int(raw)
    return value if low <= value <= high else None


@dataclass(frozen=True)
class WifiObservation:
    enabled: bool
    connected: bool
    state: str | None
    rssi: int | None
    channel: int | None
    reason: int | None
    drops: int | None
    attempts: int | None
    uptime_ms: int | None
    reset: int | None
    device_id: str | None
    observed_at: float


@dataclass(frozen=True)
class ConnectionEvent:
    time: str
    layer: str
    message: str


class NetworkDiagnostics:
    def __init__(self, *, limit=200, reply_ttl=18.0, fan_ttl=15.0):
        self.events = deque(maxlen=limit)
        self.revision = 0
        self.transport_kind = "—"
        self.transport_state = "disconnected"
        self.transport_detail = ""
        self.protocol_state = "unknown"
        self.last_reply_at: float | None = None
        self.last_reply_time = ""
        self.last_fan_status_at: float | None = None
        self.reply_ttl = reply_ttl
        self.fan_ttl = fan_ttl
        self.wifi: WifiObservation | None = None
        self._previous_wifi: WifiObservation | None = None

    def _event(self, layer, message):
        # Store descriptions generated locally, never raw command/credential data.
        event = ConnectionEvent(datetime.now().astimezone().strftime("%H:%M:%S"), layer, message[:240])
        if self.events and (self.events[-1].layer, self.events[-1].message) == (layer, event.message):
            return
        self.events.append(event)
        self.revision += 1

    def connecting(self, kind="LAN"):
        self.transport_kind = kind
        self.transport_state = "connecting"
        self.transport_detail = ""
        self.protocol_state = "pending"
        self._event("З'єднання", f"{kind}: підключення")

    def attach(self, kind, *, now=None):
        self.transport_kind = kind
        self.transport_state = "connected"
        self.transport_detail = ""
        self.protocol_state = "pending"
        self.last_fan_status_at = None
        if self.wifi is not None:
            self._previous_wifi = self.wifi
        self.wifi = None
        self._event("З'єднання", f"{kind}: канал відкрито; очікуємо відповідь ESP32")

    def transport_lost(self, detail="Канал закрито", *, now=None, manual=False):
        self.transport_state = "disconnected"
        self.transport_detail = ""
        if self.protocol_state != "unresponsive":
            self.protocol_state = "unknown"
        # Do not erase last observed Wi-Fi state: its age is shown explicitly.
        self._event("З'єднання", f"{self.transport_kind}: " +
                    ("відключено користувачем" if manual else str(detail)))

    def wait_for_usb(self, port, detail, *, leased=False):
        self.transport_kind = f"USB {port}"
        self.transport_state = "leased" if leased else "waiting"
        self.transport_detail = detail
        self.protocol_state = "unknown"
        self._event("З'єднання", self.transport_summary())

    def transport_summary(self):
        status = self.transport_detail or {
            "connected": "відкрито", "connecting": "підключення…", "disconnected": "закрито",
            "waiting": "очікуємо USB", "leased": "зарезервовано USB-оновленням",
        }[self.transport_state]
        return f"{self.transport_kind} · {status}"

    def protocol_reply(self, *, now=None, fan_telemetry=False):
        self.last_reply_at = time.monotonic() if now is None else now
        self.last_reply_time = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        if fan_telemetry:
            self.last_fan_status_at = self.last_reply_at
        if self.protocol_state != "ok":
            self._event("Протокол", "ESP32 відповідає")
        self.protocol_state = "ok"

    def responding(self, *, now=None):
        now = time.monotonic() if now is None else now
        return (self.transport_state == "connected" and self.protocol_state == "ok"
                and self.last_reply_at is not None and now - self.last_reply_at <= self.reply_ttl)

    def protocol_summary(self, *, now=None):
        now = time.monotonic() if now is None else now
        text = {
            "ok": "ESP32 відповідає" if self.responding(now=now) else "Немає свіжої відповіді ESP32",
            "pending": "Очікуємо відповідь ESP32",
            "unresponsive": "Відповідь не підтверджено",
            "unknown": "Поточний стан невідомий",
        }[self.protocol_state]
        if self.last_reply_at is None:
            return text
        age = max(0, now - self.last_reply_at)
        session = " (попередній сеанс)" if self.protocol_state == "pending" else ""
        return f"{text} · остання відповідь{session}: {self.last_reply_time} ({age:.0f} с тому)"

    def telemetry_summary(self, *, now=None):
        if self.last_fan_status_at is None:
            return "Ще не отримано даних FAN"
        now = time.monotonic() if now is None else now
        age = max(0, now - self.last_fan_status_at)
        fresh = self.transport_state == "connected" and age <= self.fan_ttl
        return f"{'Свіжа' if fresh else 'Застаріла'} · останні дані FAN {age:.0f} с тому"

    def protocol_timeout(self, *, now=None):
        self.protocol_state = "unresponsive"
        self._event("Протокол", "Немає відповіді PONG; стан радіоканалу не підтверджено")

    def protocol_error(self):
        self.protocol_state = "unresponsive"
        self._event("Протокол", "Некоректна відповідь або послідовність кадрів LAN")

    def observe_wifi(self, line, *, now=None):
        if not line.startswith("WIFI_CONFIG "):
            return False
        fields = dict(token.split("=", 1) for token in line.split()[1:] if "=" in token)
        if fields.get("ENABLED") not in ("0", "1") or fields.get("CONNECTED") not in ("0", "1"):
            return False
        now = time.monotonic() if now is None else now
        state = fields.get("STATE")
        if state not in ("DISABLED", "CONNECTING", "WAIT_IP", "CONNECTED", "BACKOFF"):
            state = None
        observation = WifiObservation(
            fields["ENABLED"] == "1", fields["CONNECTED"] == "1", state,
            _integer(fields, "RSSI", -127, -1), _integer(fields, "CHANNEL", 1, 14),
            _integer(fields, "REASON", high=65535), _integer(fields, "DROPS"),
            _integer(fields, "ATTEMPTS"), _integer(fields, "UPTIME_MS"),
            _integer(fields, "RESET", high=255), device_id(fields.get("DEVICE_ID")), now)
        previous = self.wifi
        if previous is not None and previous.device_id != observation.device_id:
            previous = None
        # Reboots normally tear down TCP. Retain comparison evidence across
        # sessions, but only a matching nonempty hardware ID may reuse it.
        baseline = previous
        if (baseline is None and observation.device_id is not None and
                self._previous_wifi is not None and
                observation.device_id == self._previous_wifi.device_id):
            baseline = self._previous_wifi
        if baseline is not None and baseline.uptime_ms is not None and observation.uptime_ms is not None:
            if observation.uptime_ms < baseline.uptime_ms:
                delta = (observation.uptime_ms - baseline.uptime_ms) & 0xffffffff
                elapsed_ms = max(0, now - baseline.observed_at) * 1000
                if delta > elapsed_ms + 10000:
                    self._event("Контролер", "Виявлено перезапуск ESP32; причина RESET=" +
                                (str(observation.reset) if observation.reset is not None else "невідома"))
        self.wifi = observation
        self._previous_wifi = observation
        summary = (observation.enabled, observation.connected, observation.state,
                   observation.reason, observation.drops, observation.attempts)
        old_summary = None if previous is None else (
            previous.enabled, previous.connected, previous.state,
            previous.reason, previous.drops, previous.attempts)
        if summary != old_summary:
            detail = self._wifi_state_text()
            if observation.drops is not None:
                detail += f" · втрат: {observation.drops}"
            if observation.reason not in (None, 0):
                detail += f" · причина: {observation.reason}"
            self._event("Wi-Fi ESP32", detail)
        return True

    def wifi_age(self, *, now=None):
        if self.wifi is None:
            return None
        now = time.monotonic() if now is None else now
        return max(0, now - self.wifi.observed_at)

    def _wifi_state_text(self):
        if self.wifi is None:
            return "Стан ще не отримано"
        if not self.wifi.enabled:
            return "Вимкнено на ESP32"
        return {
            "CONNECTING": "Підключення до точки доступу",
            "WAIT_IP": "Очікування IP-адреси",
            "BACKOFF": "Пауза перед повторним підключенням",
        }.get(self.wifi.state, "Підключено" if self.wifi.connected else "Немає підключення")

    def wifi_summary(self, *, now=None):
        age = self.wifi_age(now=now)
        if age is None or self.wifi is None:
            return "Невідомо · очікуємо WIFI CONFIG? від ESP32"
        text = self._wifi_state_text()
        if self.transport_state != "connected" or age > WIFI_OBSERVATION_TTL:
            text = f"Застарілі дані · останній стан: {text}"
        else:
            if self.wifi.rssi is not None:
                text += f" · {self.wifi.rssi} dBm"
            if self.wifi.channel is not None:
                text += f" · канал {self.wifi.channel}"
        return text + f" · останні дані {age:.0f} с тому"

    def controller_summary(self, *, now=None):
        data = self.wifi
        age = self.wifi_age(now=now)
        if age is None or data is None:
            return "Розширені дані ще не отримано"
        if self.transport_state != "connected" or age > WIFI_OBSERVATION_TTL:
            return "Розширені дані застаріли"
        values = []
        if data.device_id:
            values.append("ID " + data.device_id)
        if data.uptime_ms is not None:
            values.append(f"робота {data.uptime_ms // 1000} с")
        if data.reset is not None:
            values.append(f"RESET {data.reset}")
        if data.drops is not None:
            values.append(f"втрат Wi-Fi {data.drops}")
        if data.attempts is not None:
            values.append(f"спроб {data.attempts}")
        if data.reason not in (None, 0):
            values.append(f"причина Wi-Fi {data.reason}")
        return " · ".join(values) or "Ця прошивка не передає розширену діагностику мережі"
