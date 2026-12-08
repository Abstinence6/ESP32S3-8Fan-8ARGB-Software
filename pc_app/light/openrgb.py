"""Opt-in, loopback-only OpenRGB E1.31 input for Light's existing controller owner."""
from __future__ import annotations

import socket
import sys
import time

from ..sacn_bridge import decode_sacn
from .transport import RequestError

# At 921600 baud, 20 Hz leaves USB headroom even for eight 170-pixel strips.
RGB_POLL_SECONDS = 0.05


class OpenRgbBridge:
    def __init__(self, port):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if exclusive is not None:
                sock.setsockopt(socket.SOL_SOCKET, exclusive, 1)
            sock.bind(("127.0.0.1", port))
            sock.setblocking(False)
        except BaseException:
            sock.close()
            raise
        self._socket = sock
        self.address = sock.getsockname()
        self._next_tick = 0.0
        self._discard = False
        self._last_error = None

    def close(self):
        self._socket.close()

    def _drain(self):
        latest = {}
        for _ in range(128):
            try:
                # Read the complete datagram even on Winsock; the decoder
                # then rejects anything outside the E1.31 data packet bound.
                packet, source = self._socket.recvfrom(65536)
            except BlockingIOError:
                return latest, True
            if (not self._discard and source[0] == "127.0.0.1"
                    and packet[2:4] == b"\0\0" and packet[109:111] == b"\0\0"):
                frame = decode_sacn(packet)
                if frame is not None and not packet[112] & 0x20:  # No synchronization mode.
                    channel, rgb = frame
                    latest[channel] = rgb
        return latest, False

    def reset(self):
        # Do not play queued UDP from before or during a controller connection change.
        self._discard = True
        _, empty = self._drain()
        self._discard = not empty

    def poll(self, controller):
        now = time.monotonic()
        if now < self._next_tick:
            return
        self._next_tick = now + RGB_POLL_SECONDS
        frames, empty = self._drain()
        if self._discard and empty:
            self._discard = False
        if not frames:
            return
        try:
            controller.stream_rgb(frames)
        except RequestError as exc:
            if str(exc) != self._last_error:
                print(f"OpenRGB controller: {exc}", file=sys.stderr, flush=True)
            self._last_error = str(exc)
        else:
            self._last_error = None
