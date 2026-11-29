"""Authenticated, replay-protected serial-compatible LAN transport."""
from __future__ import annotations
import hashlib
import hmac
import select
import socket
import struct
try:
    from .lan_ota import address,key_bytes
except ImportError:
    from lan_ota import address,key_bytes
PORT=8766
HELLO=b"FANARGB-LAN-1\n"
LIMIT=1024
HEADER=struct.Struct("!HI")

def proof(key,nonce,direction,body=b""):
    return hmac.new(key,nonce+bytes([direction])+body,hashlib.sha256).digest()

def pack_record(key,nonce,direction,sequence,payload):
    if not 1<=len(payload)<=LIMIT or not 1<=sequence<=0xffffffff:
        raise ValueError("Invalid LAN frame")
    body=HEADER.pack(len(payload),sequence)+payload
    return body+proof(key,nonce,direction,body)

class Decoder:
    def __init__(self,key,nonce,direction):
        self.key,self.nonce,self.direction=key,nonce,direction
        self.sequence=0
        self.wire=bytearray()
    def feed(self,data):
        self.wire.extend(data)
        if len(self.wire)>32768:raise OSError("LAN frame backlog")
        out=bytearray()
        while len(self.wire)>=6:
            n,seq=HEADER.unpack(self.wire[:6])
            if not 1<=n<=LIMIT or seq!=self.sequence+1:raise OSError("LAN sequence or length")
            end=6+n+32
            if len(self.wire)<end:break
            body=bytes(self.wire[:6+n]);mac=self.wire[6+n:end]
            if not hmac.compare_digest(proof(self.key,self.nonce,self.direction,body),mac):
                raise OSError("LAN authentication failed")
            out.extend(body[6:])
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
    def __init__(self,ip,key):
        self.ip=address(ip)
        self.key=key_bytes(key)
        sock=socket.create_connection((self.ip,PORT),timeout=1.5)
        try:
            sock.settimeout(1.5)
            hello=recv_exact(sock,len(HELLO)+32)
            if not hello.startswith(HELLO):raise OSError("Не підтримується LAN API")
            self.nonce=hello[len(HELLO):]
            sock.sendall(proof(self.key,self.nonce,ord("C")))
            if not hmac.compare_digest(recv_exact(sock,32),proof(self.key,self.nonce,ord("S"))):
                raise OSError("ESP32 не підтвердив LAN ключ")
            sock.setblocking(False)
        except Exception:
            sock.close();raise
        self.sock=sock
        self.decoder=Decoder(self.key,self.nonce,2)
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
        frame=pack_record(self.key,self.nonce,1,self.sequence,payload)
        self.sock.settimeout(.3)
        try:self.sock.sendall(frame)
        finally:self.sock.setblocking(False)
        return len(payload)
    def close(self):
        self.sock.close()
        self.key=b""
        self.decoder.key=b""
