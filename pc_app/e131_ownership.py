"""Nonblocking foreground lease for the single localhost E1.31 UDP socket.

This lease is independent of the serial proxy: a GUI using LAN still owns its
E1.31 receiver. No UDP reuse flags are used, and an occupied UDP port never
stops the background temperature agent. The OS releases sockets on process exit.
"""
from __future__ import annotations

import errno
import select
import socket
import time

try:
    from .sacn_bridge import E131Listener, SACN_PORT
except ImportError:
    from sacn_bridge import E131Listener, SACN_PORT

LEASE_PORT = 42387
HELLO = b"FANARGB-E131-1\n"
ACK = b"OK\n"
RETRY_SECONDS = 1.0
HANDSHAKE_SECONDS = 1.0


class AgentE131Listener(E131Listener):
    def __init__(self, *, port=SACN_PORT, lease_port=LEASE_PORT):
        super().__init__(port=port)
        self.lease_port = lease_port
        self.server = None
        self._server_retry_at = 0.0
        self._peer = None
        self._header = bytearray()
        self._deadline = 0.0
        self._retry_at = 0.0
        self.leased = False
        self.error = ""

    def _open_server(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            # Exclusive even on Windows, where SO_REUSEADDR permits hijacking.
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind(("127.0.0.1", self.lease_port))
            server.listen(1)
            server.setblocking(False)
        except BaseException:
            server.close()
            raise
        self.server = server

    def _drop(self):
        if self._peer is not None:
            self._peer.close()
        self._peer = None
        self._header.clear()
        self.leased = False
        self._retry_at = 0.0

    def _poll_lease(self, now):
        if self._peer is None:
            try:
                self._peer, _ = self.server.accept()
            except BlockingIOError:
                return
            self._peer.setblocking(False)
            self._header.clear()
            self._deadline = now + HANDSHAKE_SECONDS
        if not self.leased and now >= self._deadline:
            self._drop()
            return
        try:
            data = self._peer.recv(len(HELLO) + 1)
            if not data or self.leased:
                self._drop()  # EOF, or unexpected data on an idle lease.
                return
            self._header.extend(data)
            if not HELLO.startswith(self._header):
                self._drop()
                return
            if self._header == HELLO:
                # The ordering is the guarantee: UDP is free BEFORE ACK.
                super().stop()
                if self._peer.send(ACK) != len(ACK):
                    self._drop()
                    return
                self.leased = True
        except BlockingIOError:
            pass
        except OSError:
            self._drop()

    def maintain(self, enabled: bool, *, now=None):
        now = time.monotonic() if now is None else now
        if self.server is None:
            if now < self._server_retry_at:
                return
            self._server_retry_at = now + RETRY_SECONDS
            try:
                self._open_server()
            except OSError as exc:
                self.error = "E1.31 ownership service: " + str(exc)
                return
        self._poll_lease(now)
        if not enabled or self.leased:
            super().stop()
            self.error = ""
            return
        if self.sock is None and now >= self._retry_at:
            self._retry_at = now + RETRY_SECONDS
            try:
                super().start()
                self.error = ""
            except OSError as exc:
                self.error = str(exc)

    def close(self):
        super().stop()
        self._drop()
        if self.server is not None:
            self.server.close()
            self.server = None


class ForegroundE131Listener(E131Listener):
    def __init__(self, *, port=SACN_PORT, lease_port=LEASE_PORT):
        super().__init__(port=port)
        self.lease_port = lease_port
        self.enabled = False
        self.leased = False
        self.error = ""
        self._lease = None
        self._stage = "absent"
        self._sent = 0
        self._reply = bytearray()
        self._deadline = 0.0
        self._retry_at = 0.0
        self._bind_retry_at = 0.0

    def _drop_lease(self, now):
        if self._lease is not None:
            self._lease.close()
        self._lease = None
        self.leased = False
        self._stage = "absent"
        self._retry_at = now + RETRY_SECONDS

    def start(self):
        self.enabled = True
        self.maintain()

    def stop(self):
        self.enabled = False
        # The agent must not reclaim while the GUI still owns UDP.
        super().stop()
        self._drop_lease(time.monotonic())
        self._retry_at = 0.0
        self._bind_retry_at = 0.0
        self.error = ""

    def _poll_lease(self, now):
        if self._lease is None and now >= self._retry_at:
            lease = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            lease.setblocking(False)
            try:
                result = lease.connect_ex(("127.0.0.1", self.lease_port))
            except OSError:
                lease.close()
                self._retry_at = now + RETRY_SECONDS
                return
            if result not in (0, errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY,
                              getattr(errno, "WSAEWOULDBLOCK", 10035)):
                lease.close()
                self._retry_at = now + RETRY_SECONDS
                return
            self._lease = lease
            self._stage = "connecting"
            self._sent = 0
            self._reply.clear()
            self._deadline = now + HANDSHAKE_SECONDS
        if self._lease is None:
            return
        if not self.leased and now >= self._deadline:
            self._drop_lease(now)
            return
        try:
            readable, writable, failed = select.select(
                [self._lease], [self._lease] if self._stage != "ready" else [],
                [self._lease], 0)
            if failed:
                self._drop_lease(now)
                return
            if self._stage == "connecting" and writable:
                if self._lease.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR):
                    self._drop_lease(now)
                    return
                self._stage = "hello"
            if self._stage == "hello" and writable:
                self._sent += self._lease.send(HELLO[self._sent:])
                if self._sent == len(HELLO):
                    self._stage = "waiting"
            if readable:
                data = self._lease.recv(len(ACK) + 1)
                if not data or self.leased:
                    self._drop_lease(now)
                    return
                self._reply.extend(data)
                if not ACK.startswith(self._reply):
                    self._drop_lease(now)
                    return
                if self._reply == ACK:
                    self.leased = True
                    self._stage = "ready"
                    self._bind_retry_at = 0.0
        except BlockingIOError:
            pass
        except OSError:
            self._drop_lease(now)

    def maintain(self, *, now=None):
        if not self.enabled:
            return
        now = time.monotonic() if now is None else now
        self._poll_lease(now)
        if self.sock is None and (self.leased or self._lease is None):
            if now >= self._bind_retry_at:
                self._bind_retry_at = now + RETRY_SECONDS
                try:
                    super().start()
                    self.error = ""
                except OSError as exc:
                    self.error = str(exc)

