import socket
import threading
import time
import unittest
from unittest.mock import patch

from pc_app.lan_control import HELLO, HEADER, Decoder, pack_record, open_verified_lan

ID = "aabbccddeeff"
TARGET = "FANARGB-OTA-V1:N16R8-LC25-LOCKED"


class ControllerPeer:
    """A real TCP peer speaking the firmware's framed readback protocol."""
    def __init__(self, identifier=ID, target=TARGET, *, wifi_identifier=None, silent=False):
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.port = self.listener.getsockname()[1]
        self.commands = []
        self.closed = threading.Event()
        self.identifier, self.target = identifier, target
        self.wifi_identifier = wifi_identifier or identifier
        self.silent = silent
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        try:
            peer, _ = self.listener.accept()
            with peer:
                peer.settimeout(2)
                peer.sendall(HELLO)
                hello = bytearray()
                while len(hello) < len(HELLO):
                    block = peer.recv(len(HELLO) - len(hello))
                    if not block:
                        return
                    hello.extend(block)
                if hello != HELLO:
                    return
                decoder, pending, seq = Decoder(), b"", 0
                while True:
                    block = peer.recv(4096)
                    if not block:
                        return
                    pending += decoder.feed(block)
                    while b"\n" in pending:
                        command, pending = pending.split(b"\n", 1)
                        self.commands.append(command)
                        if self.silent:
                            continue
                        if command == b"VERSION?":
                            text = (f"FW VERSION=13 SERIAL=8 LAN_API=2 DEVICE_ID={self.identifier} "
                                    f"TARGET={self.target}\n")
                        elif command == b"WIFI CONFIG?":
                            text = (f"WIFI_CONFIG ENABLED=1 CONNECTED=1 IP=192.168.1.15 "
                                    f"DEVICE_ID={self.wifi_identifier}\n")
                        else:
                            text = "ERR\n"
                        seq += 1
                        packet = pack_record(seq, text.encode())
                        peer.sendall(packet[:3])
                        peer.sendall(packet[3:])
        except (OSError, ValueError):
            pass
        finally:
            self.closed.set()

    def close(self):
        self.listener.close()
        self.thread.join(3)


class LanIdentityTests(unittest.TestCase):
    def open_peer(self, peer, **kwargs):
        original = socket.create_connection
        with patch("pc_app.lan_control.socket.create_connection",
                   side_effect=lambda endpoint, timeout: original(("127.0.0.1", peer.port), timeout=timeout)):
            return open_verified_lan("192.168.1.15", threading.Event(), ID, TARGET, **kwargs)

    def test_read_only_verification_and_replayed_readbacks(self):
        peer = ControllerPeer()
        try:
            port = self.open_peer(peer)
            try:
                self.assertEqual(port.device_id, ID)
                self.assertEqual(port.target, TARGET)
                end = time.monotonic() + 1
                while not port.in_waiting and time.monotonic() < end:
                    time.sleep(.005)
                data = port.read(4096)
                self.assertIn(b"FW VERSION=13", data)
                self.assertIn(b"WIFI_CONFIG", data)
                self.assertEqual(peer.commands, [b"VERSION?", b"WIFI CONFIG?"])
            finally:
                port.close()
                port._thread.join(2)
        finally:
            peer.close()

    def test_c6_control_identity_does_not_expand_legacy_ota_targets(self):
        from pc_app.lan_ota import TARGETS as OTA_TARGETS
        from pc_app.port_recovery import LanIdentity, decode_last_connection, encode_last_connection
        for connector in ("CDC", "UART"):
            target = f"FANARGB-OTA-V1:ESP32C6-LIGHT-{connector}"
            with self.subTest(connector=connector):
                self.assertNotIn(target, OTA_TARGETS)
                peer = ControllerPeer(target=target)
                original = socket.create_connection
                try:
                    with patch("pc_app.lan_control.socket.create_connection",
                               side_effect=lambda endpoint, timeout: original(("127.0.0.1", peer.port), timeout=timeout)):
                        port = open_verified_lan("192.168.1.15", threading.Event(), ID, target)
                    try:
                        self.assertEqual(port.device_id, ID)
                        self.assertEqual(port.target, target)
                        identity = LanIdentity(port.ip, ID, target)
                        self.assertEqual(decode_last_connection(encode_last_connection(identity=identity)),
                                         ("lan", identity))
                        self.assertEqual(peer.commands, [b"VERSION?", b"WIFI CONFIG?"])
                    finally:
                        port.close()
                        port._thread.join(2)
                finally:
                    peer.close()

    def test_mismatched_identity_target_or_cross_readback_is_rejected(self):
        for kwargs in (dict(identifier="001122334455"), dict(target="FANARGB-OTA-V1:N16R8-PROTO2-DC"),
                       dict(wifi_identifier="001122334455")):
            with self.subTest(kwargs=kwargs):
                peer = ControllerPeer(**kwargs)
                try:
                    with self.assertRaises(OSError):
                        self.open_peer(peer)
                    self.assertTrue(peer.closed.wait(1))
                    self.assertTrue(set(peer.commands) <= {b"VERSION?", b"WIFI CONFIG?"})
                finally:
                    peer.close()

    def test_cancel_before_connect_has_no_socket_or_commands(self):
        cancelled = threading.Event()
        cancelled.set()
        with patch("pc_app.lan_control.LanPort") as port:
            with self.assertRaises(OSError):
                open_verified_lan("192.168.1.15", cancelled, ID, TARGET)
            port.assert_not_called()

    def test_dhcp_reconnect_finds_and_verifies_the_saved_id(self):
        from pc_app.lan_discovery import LanCandidate
        peer = ControllerPeer()
        original = socket.create_connection
        attempted = []
        def connect(endpoint, timeout):
            attempted.append(endpoint[0])
            if endpoint[0] == "192.168.1.14":
                raise ConnectionRefusedError("old DHCP address")
            return original(("127.0.0.1", peer.port), timeout=timeout)
        try:
            with patch("pc_app.lan_control.socket.create_connection", side_effect=connect), \
                    patch("pc_app.lan_discovery.discover_controllers",
                          return_value=[LanCandidate(ID, "192.168.1.15", TARGET)]):
                port = open_verified_lan("192.168.1.14", threading.Event(), ID, TARGET, rediscover=True)
                try:
                    self.assertEqual(port.ip, "192.168.1.15")
                    self.assertEqual(port.device_id, ID)
                    self.assertEqual(attempted, ["192.168.1.14", "192.168.1.15"])
                finally:
                    port.close()
                    port._thread.join(2)
        finally:
            peer.close()

    def test_verification_cancel_closes_socket_without_exposing_transport(self):
        peer = ControllerPeer(silent=True)
        cancelled = threading.Event()
        original = socket.create_connection
        timer = threading.Timer(.1, cancelled.set)
        timer.start()
        try:
            with patch("pc_app.lan_control.socket.create_connection",
                       side_effect=lambda endpoint, timeout: original(("127.0.0.1", peer.port), timeout=timeout)):
                before = time.monotonic()
                with self.assertRaisesRegex(OSError, "cancelled"):
                    open_verified_lan("192.168.1.15", cancelled, ID, TARGET)
                self.assertLess(time.monotonic() - before, .7)
                self.assertTrue(peer.closed.wait(1))
        finally:
            timer.cancel()
            peer.close()


if __name__ == "__main__":
    unittest.main()
