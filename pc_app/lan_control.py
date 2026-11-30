"""Keyless, serial-compatible LAN v2 transport for a trusted local network."""
from __future__ import annotations
import select
import socket
import struct
from collections import deque, OrderedDict
import threading
try:
    from .lan_ota import address
except ImportError:
    from lan_ota import address
PORT=8766
HELLO=b"FANARGB-LAN-2\n"
LIMIT=1024
HEADER=struct.Struct("!HI")

def pack_record(sequence,payload):
    if not 1<=len(payload)<=LIMIT or not 1<=sequence<=0xffffffff:
        raise ValueError("Invalid LAN frame")
    return HEADER.pack(len(payload),sequence)+payload

class Decoder:
    def __init__(self):
        self.sequence=0
        self.wire=bytearray()

    def feed(self,data):
        self.wire.extend(data)
        if len(self.wire)>32768:raise OSError("LAN frame backlog")
        out=bytearray()
        while len(self.wire)>=HEADER.size:
            n,seq=HEADER.unpack(self.wire[:HEADER.size])
            if not 1<=n<=LIMIT or seq!=self.sequence+1:raise OSError("LAN sequence or length")
            end=HEADER.size+n
            if len(self.wire)<end:break
            out.extend(self.wire[HEADER.size:end])
            del self.wire[:end];self.sequence=seq
        return bytes(out)

def recv_exact(sock,size):
    result=bytearray()
    while len(result)<size:
        block=sock.recv(size-len(result))
        if not block:raise OSError("ESP32 closed LAN handshake")
        result.extend(block)
    return bytes(result)

def usb_only(command):
    words=command.strip().upper().split()
    if not words:return True
    first,*rest=words
    return (first in ("LAN","OTA","WEB") or
            first=="WIFI" and rest not in (["STATUS"],["CONFIG?"]) or
            first=="MQTT" and rest!=["CONFIG?"])

class LanPort:
    is_lan=True
    is_proxy=False
    def __init__(self,ip):
        self.ip=address(ip)
        sock=socket.create_connection((self.ip,PORT),timeout=1.5)
        try:
            sock.settimeout(1.5)
            hello=recv_exact(sock,len(HELLO))
            if hello!=HELLO:
                raise OSError("Потрібна нова прошивка ESP32 з LAN API 2 (без ключа)")
            sock.sendall(HELLO)
            sock.setblocking(False)
        except Exception:
            sock.close();raise
        self.sock=sock
        self.decoder=Decoder()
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
        frame=pack_record(self.sequence,payload)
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
    transport = LanPort(ip)
    if cancelled.is_set():
        transport.close()
        raise OSError("LAN connection cancelled")
    return BufferedLanPort(transport)
