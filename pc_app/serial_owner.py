"""Local loopback serial bridge: the headless agent owns COM; GUI is a TCP client.

The agent yields COM only for an exclusive firmware lease. Normal traffic is
raw bytes (ASCII control + binary RGB). Never bind externally.
"""
from __future__ import annotations

import re
import select
import socket
import time
from typing import Callable

HOST = "127.0.0.1"
PORT = 42386
# Winsock can take about two seconds to refuse an unused loopback port.
_CONNECT_TIMEOUT = 2.5
HANDSHAKE_PREFIX = "FANARGB-1 "
FLASH_PREFIX = "FANARGB-FLASH-1 "


class SerialPortLeasedError(ConnectionError):
    """The caller must not fall back to opening physical COM."""


class SerialPortUnownedError(ConnectionError):
    """The agent explicitly reports that it owns a different port."""


class SerialProxyClient:
    is_proxy = True

    def __init__(self, port_name: str, *, port: int = PORT) -> None:
        sock = socket.create_connection((HOST, port), timeout=_CONNECT_TIMEOUT)
        try:
            sock.settimeout(0.5)
            sock.sendall((HANDSHAKE_PREFIX + port_name + "\n").encode("ascii"))
            answer = b""
            while b"\n" not in answer and len(answer) < 128:
                block = sock.recv(128 - len(answer))
                if not block:
                    raise ConnectionError("Agent closed the control channel")
                answer += block
            response, separator, remainder = answer.partition(b"\n")
            if separator and response == b"BUSY":
                raise SerialPortLeasedError("USB COM-порт зайнятий оновленням прошивки")
            if separator and response == b"OTHER":
                raise SerialPortUnownedError("Background agent uses another COM port")
            if not separator or response != b"OK":
                raise ConnectionError("Фоновий агент не підтвердив доступ до USB COM-порту")
            # TCP is a byte stream: the agent's first telemetry may arrive
            # in the same recv() as OK. Do not discard those bytes.
            pending = remainder
            sock.setblocking(False)
        except (SerialPortLeasedError, SerialPortUnownedError):
            sock.close()
            raise
        except OSError as exc:
            sock.close()
            # An established TCP connection without an authoritative reply
            # could belong to an agent holding a firmware flash lease.
            raise SerialPortLeasedError("Фоновий агент не підтвердив доступ до USB COM-порту") from exc
        except BaseException:
            sock.close()
            raise
        self.port = port_name
        self.sock = sock
        self._pending = bytearray(pending)

    @property
    def in_waiting(self) -> int:
        if self._pending:
            return len(self._pending)
        if self.sock.fileno() < 0:
            raise OSError("Disconnected from background agent")
        readable, _, _ = select.select([self.sock], [], [], 0)
        return 4096 if readable else 0

    def read(self, size: int = 1) -> bytes:
        if size <= 0:
            return b""
        if self._pending:
            chunk = bytes(self._pending[:size])
            del self._pending[:size]
            return chunk
        try:
            data = self.sock.recv(size)
        except BlockingIOError:
            return b""
        if not data:
            raise OSError("Background agent disconnected")
        return data

    def write(self, payload: bytes) -> int:
        if not payload:
            return 0
        # A short timeout prevents UI deadlocks if the agent is wedged.
        self.sock.settimeout(0.2)
        try:
            self.sock.sendall(payload)
        finally:
            self.sock.setblocking(False)
        return len(payload)

    def close(self) -> None:
        self.sock.close()


class SerialFlashLease:
    """The agent keeps COM closed for the lifetime of this loopback socket."""

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock

    @classmethod
    def acquire(cls, port_name: str, *, required: bool, port: int = PORT) -> SerialFlashLease | None:
        try:
            sock = socket.create_connection((HOST, port), timeout=_CONNECT_TIMEOUT)
        except ConnectionRefusedError as exc:
            if not required:
                return None
            raise ConnectionError("Фоновий агент недоступний; USB-запис не розпочато") from exc
        try:
            sock.settimeout(1.0)
            sock.sendall((FLASH_PREFIX + port_name + "\n").encode("ascii"))
            with sock.makefile("rb") as response:
                answer = response.readline(32)
            if answer == b"FLASH-OK\n":
                return cls(sock)
            if answer == b"OTHER\n" and not required:
                sock.close()
                return None
            if answer == b"BUSY\n":
                raise SerialPortLeasedError("USB COM-порт зайнятий оновленням прошивки")
            raise ConnectionError("Фоновий агент не підтвердив звільнення USB COM-порту; онови або перезапусти програму й агент")
        except BaseException:
            sock.close()
            raise

    def close(self) -> None:
        self._sock.close()


class SerialOwnerServer:
    """Runs in the agent's already-existing polling loop, without threads."""
    def __init__(self, serial_port: str, *, port: int = PORT) -> None:
        self.serial_port = serial_port
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((HOST, port))
        listener.listen(1)
        listener.setblocking(False)
        self.listener = listener
        self.client: socket.socket | None = None
        self._flash_client: socket.socket | None = None
        self._pending_client: socket.socket | None = None
        self._pending_header = bytearray()
        self._handshake_deadline = 0.0

    @property
    def has_client(self) -> bool:
        return self.client is not None

    @property
    def flash_leased(self) -> bool:
        return self._flash_client is not None

    def _drop(self) -> None:
        if self.client is not None:
            self.client.close()
        self.client = None

    def _drop_pending(self) -> None:
        if self._pending_client is not None:
            self._pending_client.close()
        self._pending_client = None
        self._pending_header.clear()

    def _drop_flash(self) -> None:
        if self._flash_client is not None:
            self._flash_client.close()
        self._flash_client = None

    def _poll_handshake(self, serial, release_for_flash: Callable[[], None] | None) -> None:
        # An unresponsive local client must never stall temperature polling or
        # the serial writer: process the handshake incrementally.
        if self._pending_client is None:
            try:
                peer, _ = self.listener.accept()
            except BlockingIOError:
                return
            peer.setblocking(False)
            self._pending_client = peer
            self._handshake_deadline = time.monotonic() + 0.2
            return

        peer = self._pending_client
        if time.monotonic() >= self._handshake_deadline:
            self._drop_pending()
            return
        try:
            chunk = peer.recv(128 - len(self._pending_header))
        except BlockingIOError:
            return
        except OSError:
            self._drop_pending()
            return
        if not chunk:
            self._drop_pending()
            return
        self._pending_header.extend(chunk)
        if b"\n" not in self._pending_header:
            if len(self._pending_header) >= 128:
                self._drop_pending()
            return

        header, _, remainder = bytes(self._pending_header).partition(b"\n")
        mode, _, requested = header.partition(b" ")
        target = self.serial_port.encode("ascii")
        matches = requested == target or (
            re.fullmatch(rb"COM[1-9][0-9]*", target, re.IGNORECASE) and requested.upper() == target.upper()
        )
        if mode + b" " == FLASH_PREFIX.encode("ascii"):
            if not matches:
                answer = b"OTHER\n"
            elif self.flash_leased:
                answer = b"BUSY\n"
            elif release_for_flash is None or remainder:
                answer = b"ERR\n"
            else:
                try:
                    release_for_flash()
                except OSError:
                    answer = b"ERR\n"
                else:
                    self._drop()
                    answer = b"FLASH-OK\n"
        elif mode + b" " != HANDSHAKE_PREFIX.encode("ascii"):
            answer = b"ERR\n"
        elif not matches:
            answer = b"OTHER\n"
        elif self.flash_leased:
            answer = b"BUSY\n"
        elif serial is None or self.has_client:
            answer = b"ERR\n"
        else:
            answer = b"OK\n"

        if answer == b"FLASH-OK\n":
            self._flash_client = peer
        elif answer == b"OK\n":
            self.client = peer
        if self.client is peer or self._flash_client is peer:
            self._pending_client = None
        try:
            if peer.send(answer) != len(answer):
                raise OSError("Partial loopback handshake reply")
            if answer == b"OK\n" and remainder and serial is not None:
                # Raw commands can be coalesced with the GUI handshake.
                serial.write(remainder)
        except (OSError, ValueError):
            if self._flash_client is peer:
                self._drop_flash()
            elif self.client is peer:
                self._drop()
        finally:
            self._drop_pending()

    def poll(self, serial, *, release_for_flash: Callable[[], None] | None = None) -> None:
        if self._flash_client is not None:
            try:
                if not self._flash_client.recv(128):
                    self._drop_flash()
                    return  # Let the agent reopen COM before servicing new clients.
            except BlockingIOError:
                pass
            except OSError:
                self._drop_flash()
                return
        # A lease request must be serviceable while a GUI proxy is connected.
        self._poll_handshake(serial, release_for_flash)
        if self.client is None:
            return
        if serial is None:
            self._drop()
            return
        try:
            data = self.client.recv(4096)
            if data:
                serial.write(data)
            else:
                self._drop()
        except BlockingIOError:
            return
        except OSError:
            self._drop()

    def forward(self, data: bytes) -> None:
        if self.client is None or not data:
            return
        try:
            # Keep serial loop responsive, including under GUI back-pressure.
            self.client.settimeout(0.02)
            self.client.sendall(data)
            self.client.setblocking(False)
        except OSError:
            self._drop()

    def close(self) -> None:
        self._drop()
        self._drop_pending()
        self._drop_flash()
        self.listener.close()
