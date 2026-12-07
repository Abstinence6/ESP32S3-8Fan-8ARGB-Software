"""Conservative USB identity matching for automatic ESP32 reconnection.

Matches a known USB serial number when present. Without a USB serial
number, only the *same port path* and same VID/PID may reconnect; no
guessing among multiple serial devices or bootloader/unknown ports.
"""
from __future__ import annotations
from dataclasses import dataclass, asdict
import json
from ipaddress import IPv4Address
try:
    from .lan_control import TARGETS, address
    from .network_diagnostics import device_id
except ImportError:
    from lan_control import TARGETS, address
    from network_diagnostics import device_id

LAST_CONNECTION_KEY = "lastConnectionV1"
AUTO_CONNECT_KEY = "autoConnectEnabled"


@dataclass(frozen=True)
class LanIdentity:
    ip: str
    device_id: str
    target: str

    def __str__(self):
        return f"{self.device_id} · {self.ip}"


def auto_connect_enabled(value) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes")


def encode_last_connection(*, ip=None, identity=None) -> str:
    if ip is None and isinstance(identity, LanIdentity):
        if (not isinstance(identity.ip, str) or device_id(identity.device_id) is None or
                device_id(identity.device_id) != identity.device_id or identity.target not in TARGETS):
            raise ValueError("Invalid LAN identity")
        return json.dumps({"kind": "lan", "ip": address(identity.ip),
                           "device_id": identity.device_id, "target": identity.target})
    if ip is not None and identity is None:
        host = IPv4Address(ip)
        if host.is_unspecified or host.is_multicast or host.is_loopback or int(host) == 0xffffffff:
            raise ValueError("Invalid controller address")
        return json.dumps({"kind": "lan", "ip": str(host)})
    if ip is None and isinstance(identity, PortIdentity):
        if (not isinstance(identity.device, str) or not identity.device or len(identity.device) > 128
                or any(type(n) is not int or not 0 <= n <= 65535 for n in (identity.vid, identity.pid))
                or (identity.serial_number is not None and
                    (not isinstance(identity.serial_number, str) or len(identity.serial_number) > 256))):
            raise ValueError("USB identity unavailable")
        return json.dumps({"kind": "usb", "identity": asdict(identity)})
    raise ValueError("Invalid connection")


def decode_last_connection(raw: str):
    if not raw or len(raw) > 2048:
        return None
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        if data.get("kind") == "lan" and set(data) == {"kind", "ip", "device_id", "target"}:
            identity = LanIdentity(data["ip"], data["device_id"], data["target"])
            encode_last_connection(identity=identity)
            return ("lan", identity)
        if data.get("kind") == "lan" and set(data) == {"kind", "ip"}:
            return ("lan", json.loads(encode_last_connection(ip=data["ip"]))["ip"])
        if data.get("kind") == "usb" and set(data) == {"kind", "identity"}:
            identity = PortIdentity(**data["identity"])
            encode_last_connection(identity=identity)
            return ("usb", identity)
    except (ValueError, TypeError, KeyError):
        pass
    return None



@dataclass(frozen=True)
class PortIdentity:
    device: str
    vid: int | None = None
    pid: int | None = None
    serial_number: str | None = None

    @classmethod
    def from_port(cls, port):
        return cls(
            str(port.device), getattr(port, "vid", None),
            getattr(port, "pid", None),
            getattr(port, "serial_number", None) or None,
        )

    @classmethod
    def for_device(cls, ports, device: str) -> PortIdentity | None:
        seen = [cls.from_port(p) for p in ports]
        selected = [p for p in seen if p.device == device]
        if len(selected) != 1:
            return None
        identity = selected[0]
        return identity if sum(identity.matches(p) for p in seen) == 1 else None

    def matches(self, current: PortIdentity) -> bool:
        if self.vid is None or self.pid is None or (self.vid, self.pid) != (current.vid, current.pid):
            return False
        if self.serial_number:
            return current.serial_number == self.serial_number
        return current.device == self.device and not current.serial_number


class PortRecovery:
    def __init__(self):
        self.identity: PortIdentity | None = None

    def remember(self, ports, device: str) -> bool:
        identity = PortIdentity.for_device(ports, device)
        if identity is None:
            return False
        self.identity = identity
        return True

    def find(self, ports) -> str | None:
        original = self.identity
        if original is None:
            return None
        found = [p.device for p in ports if original.matches(PortIdentity.from_port(p))]
        return found[0] if len(found) == 1 else None


class SerialHeartbeat:
    """Monotonic PING/PONG liveness check; repeated sends never extend a timeout.

    The GUI only marks a pong from the same open serial session as valid.
    A silent still-open COM port must be closed before conservative
    PortRecovery attempts to reconnect the known physical device.
    """
    def __init__(self, timeout_seconds: float = 18.0):
        self.timeout_seconds = timeout_seconds
        self.pending_since: float | None = None

    def reset(self) -> None:
        self.pending_since = None

    def ping(self, now: float) -> None:
        if self.pending_since is None:
            self.pending_since = now

    def pong(self) -> None:
        self.pending_since = None

    def expired(self, now: float) -> bool:
        return (self.pending_since is not None and
                now - self.pending_since > self.timeout_seconds)
