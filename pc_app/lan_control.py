"""Keyless, serial-compatible LAN v2 transport for a trusted local network."""
from __future__ import annotations
import select
import socket
import struct
from collections import deque, OrderedDict
import threading
import time
try:
    from .lan_endpoint import address, LEGACY_TARGETS
    from .network_diagnostics import device_id
except ImportError:
    from lan_endpoint import address, LEGACY_TARGETS
    from network_diagnostics import device_id
PORT=8766
# C6 uses the same identity field shape but does not speak legacy OTA.
C6_TARGETS = ("FANARGB-OTA-V1:ESP32C6-LIGHT-CDC", "FANARGB-OTA-V1:ESP32C6-LIGHT-UART")
TARGETS = LEGACY_TARGETS + C6_TARGETS
HELLO=b"FANARGB-LAN-2\n"
LIMIT=1024
HEADER=struct.Struct("!HI")


class LanProtocolError(OSError):
    """TCP may be healthy while the peer sends an incompatible protocol."""


def pack_record(sequence,payload,*,limit=LIMIT):
    if not 1<=len(payload)<=limit or not 1<=sequence<=0xffffffff:
        raise ValueError("Invalid LAN frame")
    return HEADER.pack(len(payload),sequence)+payload

class Decoder:
    def __init__(self,*,limit=LIMIT):
        self.limit=limit
        self.sequence=0
        self.wire=bytearray()

    def feed(self,data):
        self.wire.extend(data)
        if len(self.wire)>32768:raise LanProtocolError("LAN frame backlog")
        out=bytearray()
        while len(self.wire)>=HEADER.size:
            n,seq=HEADER.unpack(self.wire[:HEADER.size])
            if not 1<=n<=self.limit or seq!=self.sequence+1:raise LanProtocolError("LAN sequence or length")
            end=HEADER.size+n
            if len(self.wire)<end:break
            out.extend(self.wire[HEADER.size:end])
            del self.wire[:end];self.sequence=seq
        return bytes(out)

def recv_exact(sock,size,*,deadline=None):
    result=bytearray()
    while len(result)<size:
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("LAN greeting timed out")
            sock.settimeout(remaining)
        block=sock.recv(size-len(result))
        if not block:raise OSError("ESP32 closed LAN handshake")
        result.extend(block)
    return bytes(result)

def usb_only(command):
    words=command.strip().upper().split()
    if not words:return True
    first,*rest=words
    return (first in ("LAN","OTA","WEB","PUMP") or
            first=="WIFI" and rest not in (["STATUS"],["CONFIG?"]) or
            first=="MQTT" and rest!=["CONFIG?"])

class LanPort:
    is_lan=True
    is_proxy=False
    device_id: str | None = None
    target: str | None = None
    def __init__(self,ip,*,limit=LIMIT,connect_timeout=1.5):
        if limit not in (LIMIT,2048):raise ValueError("Invalid LAN frame limit")
        self.limit=limit
        self.ip=address(ip)
        sock=socket.create_connection((self.ip,PORT),timeout=connect_timeout)
        try:
            hello=recv_exact(sock,len(HELLO),deadline=time.monotonic()+connect_timeout)
            if hello!=HELLO:
                raise LanProtocolError("Потрібна нова прошивка ESP32 з LAN API 2 (без ключа)")
            sock.sendall(HELLO)
            sock.setblocking(False)
        except Exception:
            sock.close();raise
        self.sock=sock
        self.decoder=Decoder(limit=limit)
        self.sequence=0
        self.pending=bytearray()
    @property
    def in_waiting(self):
        if self.pending:return min(2048,len(self.pending))
        if self.sock.fileno()<0:raise OSError("LAN disconnected")
        if select.select([self.sock],[],[],0)[0]:
            try: block=self.sock.recv(4096)
            except BlockingIOError:return 0
            if not block:raise OSError("LAN disconnected")
            self.pending.extend(self.decoder.feed(block))
        return min(2048,len(self.pending))
    def read(self,size=1):
        data=bytes(self.pending[:size]);del self.pending[:size];return data
    def write(self,payload):
        if not payload:return 0
        self.sequence+=1
        frame=pack_record(self.sequence,payload,limit=self.limit)
        self.sock.settimeout(.3)
        try:self.sock.sendall(frame)
        finally:self.sock.setblocking(False)
        return len(payload)
    def close(self):
        self.sock.close()


class BufferedLanPort:
    """Single owner for LAN socket I/O; the GUI never waits on TCP.

    Control messages are ordered and bounded; RGB is replaceable per zone.
    Transport errors are reported on the next GUI poll, not treated as ACKs.
    """
    is_lan = True
    is_proxy = False

    def __init__(self, transport):
        self.ip = transport.ip
        self.device_id = getattr(transport, "device_id", None)
        self.target = getattr(transport, "target", None)
        self._transport = transport
        self._control = deque()
        self._rgb = OrderedDict()
        self._rx = bytearray()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._closed = False
        self._error = None
        self._thread = threading.Thread(target=self._run, name="FanARGB-LAN", daemon=True)
        self._thread.start()

    def _check(self):
        if self._error is not None:
            if isinstance(self._error, LanProtocolError):
                raise LanProtocolError("LAN: " + str(self._error))
            raise OSError("LAN: " + str(self._error))
        if self._closed:
            raise OSError("LAN disconnected")

    def _run(self):
        try:
            while True:
                with self._lock:
                    if self._closed:
                        break
                    packet = (self._control.popleft() if self._control else
                              self._rgb.popitem(last=False)[1] if self._rgb else None)
                if packet is not None:
                    self._transport.write(packet)
                count = self._transport.in_waiting
                if count:
                    data = self._transport.read(count)
                    with self._lock:
                        if len(self._rx) + len(data) > 65536:
                            raise OSError("LAN receive queue full")
                        self._rx.extend(data)
                if packet is None and not count:
                    self._wake.wait(0.005)
                    self._wake.clear()
        except (OSError, ValueError) as exc:
            with self._lock:
                self._error = exc
        finally:
            try:
                self._transport.close()
            except OSError:
                pass
            with self._lock:
                self._closed = True
                self._control.clear()
                self._rgb.clear()

    @property
    def in_waiting(self):
        with self._lock:
            self._check()
            return min(len(self._rx), 8192)

    def read(self, size=1):
        with self._lock:
            self._check()
            result = bytes(self._rx[:size])
            del self._rx[:size]
            return result

    def write(self, payload):
        if not payload:
            return 0
        if not isinstance(payload, bytes) or len(payload) > LIMIT:
            raise ValueError("Invalid LAN payload")
        with self._lock:
            self._check()
            if payload.startswith(b"\xA5\x5A") and len(payload) >= 3 and 1 <= payload[2] <= 8:
                self._rgb[payload[2]] = payload
            else:
                if len(self._control) >= 256:
                    raise OSError("LAN control queue full")
                self._control.append(payload)
        self._wake.set()
        return len(payload)

    def discard_rgb(self, channels=None):
        with self._lock:
            if channels is None:
                self._rgb.clear()
            else:
                for ch in channels:
                    self._rgb.pop(ch, None)

    def close(self):
        with self._lock:
            self._closed = True
            self._control.clear()
            self._rgb.clear()
        self._wake.set()


def open_buffered_lan(ip, cancelled):
    if cancelled.is_set():
        raise OSError("LAN connection cancelled")
    transport = LanPort(ip)
    if cancelled.is_set():
        transport.close()
        raise OSError("LAN connection cancelled")
    return BufferedLanPort(transport)


def verify_lan_identity(transport, cancelled, identifier, target, *, timeout=2.5,
                        allowed_targets=TARGETS, replay_readback=True):
    """Read-only proof before exposing a discovered/reconnected socket to GUI."""
    if (identifier is None) != (target is None) or (identifier is not None and
            (device_id(identifier) != identifier or target not in allowed_targets)):
        raise ValueError("Некоректний ID або апаратний варіант контролера")
    if cancelled.is_set():
        raise OSError("LAN connection cancelled")
    transport.write(b"VERSION?\n")
    transport.write(b"WIFI CONFIG?\n")
    deadline = time.monotonic() + timeout
    consumed = bytearray()
    lines = bytearray()
    version, wifi = None, None
    while time.monotonic() < deadline:
        if cancelled.is_set():
            raise OSError("LAN connection cancelled")
        size = transport.in_waiting
        if not size:
            cancelled.wait(.01)
            continue
        block = transport.read(size)
        consumed.extend(block)
        lines.extend(block)
        if len(consumed) > 16384:
            raise LanProtocolError("Завелика відповідь перевірки LAN")
        while b"\n" in lines:
            raw, _, remainder = lines.partition(b"\n")
            lines = bytearray(remainder)
            text = raw.decode("ascii", "strict").strip()
            if not text.startswith(("FW VERSION=", "WIFI_CONFIG ")):
                continue
            tokens = [token.split("=", 1) for token in text.split() if "=" in token]
            fields = dict(tokens)
            if len(tokens) != len(fields):
                raise LanProtocolError("Duplicate LAN identity field")
            if text.startswith("FW VERSION="):
                if version is not None:
                    raise LanProtocolError("Duplicate LAN version readback")
                version = fields
            else:
                if wifi is not None:
                    raise LanProtocolError("Duplicate LAN Wi-Fi readback")
                wifi = fields
        if version is not None and wifi is not None:
            if identifier is None:
                identifier, target = version.get("DEVICE_ID"), version.get("TARGET")
            if (version.get("LAN_API") != "2" or version.get("DEVICE_ID") != identifier or
                    not identifier or device_id(identifier) != identifier or target not in allowed_targets or
                    wifi.get("DEVICE_ID") != identifier or version.get("TARGET") != target or
                    wifi.get("CONNECTED") != "1" or wifi.get("IP") != transport.ip):
                raise LanProtocolError("ID, мережа або апаратний варіант ESP32 не збігається з вибраним контролером")
            try:
                if int(version.get("VERSION", "0")) < 1 or int(version.get("SERIAL", "0")) < 1:
                    raise ValueError
            except ValueError:
                raise LanProtocolError("Некоректна версія протоколу ESP32") from None
            # The dashboard still receives normal capability/config readbacks.
            if replay_readback:
                transport.pending[:0] = consumed
            transport.device_id = identifier
            transport.target = target
            return version
    raise LanProtocolError("ESP32 не підтвердив свій ID; підключення скасовано")


def open_verified_lan(ip, cancelled, identifier, target, *, rediscover=False):
    """Verify a stable identity; re-resolve it after DHCP changes when requested."""
    if cancelled.is_set():
        raise OSError("LAN connection cancelled")

    def connect(host, expected_target):
        transport = LanPort(host)
        try:
            verify_lan_identity(transport, cancelled, identifier, expected_target)
            if cancelled.is_set():
                raise OSError("LAN connection cancelled")
            return BufferedLanPort(transport)
        except BaseException:
            transport.close()
            raise

    try:
        return connect(ip, target)
    except (OSError, ValueError):
        if not rediscover or cancelled.is_set():
            raise
    try:
        from .lan_discovery import discover_controllers, find_identity
    except ImportError:
        from lan_discovery import discover_controllers, find_identity
    candidate = find_identity(discover_controllers(cancelled), identifier)
    if candidate is None:
        raise OSError("Контролер із збереженим ID не знайдено в локальній мережі")
    if candidate.target != target:
        raise LanProtocolError("Апаратний варіант збереженого контролера змінився; вибери його повторно")
    return connect(candidate.ip, target)
