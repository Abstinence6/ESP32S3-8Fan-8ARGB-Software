"""Keyless, serial-compatible LAN v2 transport for a trusted local network."""
from __future__ import annotations
import select
import socket
import struct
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
    return (first in ("LAN","OTA") or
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
