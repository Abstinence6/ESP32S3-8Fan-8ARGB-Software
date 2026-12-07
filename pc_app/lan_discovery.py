"""Bounded mDNS browsing. Advertisements are candidates, not verified devices."""
from __future__ import annotations

from dataclasses import dataclass
import queue
import threading
import time

try:
    from .lan_control import TARGETS, address
    from .network_diagnostics import device_id
except ImportError:
    from lan_control import TARGETS, address
    from network_diagnostics import device_id

SERVICE_TYPE = "_fanargb._tcp.local."
MAX_SERVICES = 32


@dataclass(frozen=True)
class LanCandidate:
    device_id: str
    ip: str
    target: str
    version: str = ""

    @property
    def label(self):
        return f"{self.device_id} · {self.ip} · {self.target.removeprefix('FANARGB-OTA-V1:')}"


def candidate_from_service(info):
    if info is None or info.port != 8766 or info.type != SERVICE_TYPE:
        return None
    try:
        fields = {}
        for key in (b"id", b"api", b"target", b"version"):
            raw = info.properties.get(key, b"")
            if not isinstance(raw, bytes) or len(raw) > 96:
                return None
            value = raw.decode("ascii")
            if any(ord(ch) < 32 or ord(ch) > 126 for ch in value):
                return None
            fields[key] = value
        identifier = device_id(fields[b"id"])
        if identifier is None or fields[b"api"] != "2" or fields[b"target"] not in TARGETS:
            return None
        ips = set()
        for item in info.parsed_addresses():
            try:
                ips.add(address(item))
            except ValueError:
                pass
        # The ESP station has one IPv4. Do not guess between conflicting A records.
        if len(ips) != 1:
            return None
        return LanCandidate(identifier, ips.pop(), fields[b"target"], fields[b"version"])
    except (AttributeError, TypeError, UnicodeError, ValueError):
        return None


def find_identity(candidates, identifier):
    matches = {item for item in candidates if item.device_id == identifier}
    identities = {(item.ip, item.target) for item in matches}
    if len(identities) > 1:
        raise OSError("LAN: неоднозначна адреса контролера; знайдено кілька пристроїв з одним ID")
    return next(iter(matches), None)


def discover_controllers(cancelled: threading.Event, *, timeout=3.0):
    """Called from a worker, with bounded callbacks, DNS timeouts and lifetime."""
    if cancelled.is_set():
        return []
    if not 0 < timeout <= 10:
        raise ValueError("Invalid discovery interval")
    from zeroconf import Error as ZeroconfError, IPVersion, ServiceBrowser, ServiceStateChange, Zeroconf

    updates = queue.Queue(maxsize=MAX_SERVICES)

    def changed(zeroconf, service_type, name, state_change):
        if service_type != SERVICE_TYPE or len(name) > 255 or cancelled.is_set():
            return
        try:
            updates.put_nowait((name, state_change == ServiceStateChange.Removed))
        except queue.Full:
            pass

    try:
        zeroconf = Zeroconf(ip_version=IPVersion.V4Only)
    except ZeroconfError as exc:
        raise OSError("Пошук mDNS недоступний: " + str(exc)) from exc
    browser = None
    found = {}
    try:
        browser = ServiceBrowser(zeroconf, SERVICE_TYPE, handlers=[changed])
        deadline = time.monotonic() + timeout
        while not cancelled.is_set() and time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            try:
                name, removed = updates.get(timeout=max(.001, min(.05, remaining)))
            except queue.Empty:
                continue
            if removed:
                found.pop(name, None)
                continue
            if name not in found and len(found) >= MAX_SERVICES:
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            info = zeroconf.get_service_info(SERVICE_TYPE, name,
                                            timeout=max(1, min(250, int(remaining * 1000))))
            candidate = candidate_from_service(info)
            if candidate is not None:
                found[name] = candidate
        if cancelled.is_set():
            return []
        return sorted(set(found.values()), key=lambda item: (item.device_id, item.ip))
    except ZeroconfError as exc:
        raise OSError("Пошук mDNS перервано: " + str(exc)) from exc
    finally:
        try:
            if browser is not None:
                browser.cancel()
        finally:
            zeroconf.close()
