import struct
import unittest
from unittest.mock import Mock, patch
from pc_app.lan_control import HELLO, PORT, pack_record, Decoder, LanPort, BufferedLanPort, usb_only
import threading
import time


class LanTests(unittest.TestCase):
    def test_fragmentation_and_coalesced_frames(self):
        packet=pack_record(1,b"STATUS\n")
        self.assertEqual(packet,bytes.fromhex("000700000001")+b"STATUS\n")
        decoder=Decoder()
        self.assertEqual(decoder.feed(packet[:5]),b"")
        self.assertEqual(decoder.feed(packet[5:]+pack_record(2,b"PING\n")),b"STATUS\nPING\n")
        with self.assertRaises(OSError):
            decoder.feed(packet)

    def test_lengths_and_sequences_are_bounded(self):
        for length,seq in ((0,1),(1025,1),(4,2)):
            with self.assertRaises(OSError):
                Decoder().feed(struct.pack("!HI",length,seq))
        for seq,payload in ((0,b"PING\n"),(1,b""),(1,b"x"*1025)):
            with self.assertRaises(ValueError):
                pack_record(seq,payload)

    def test_keyless_connection_and_version_check(self):
        sock=Mock()
        sock.recv.side_effect=[HELLO[:4],HELLO[4:]]
        with patch("pc_app.lan_control.socket.create_connection",return_value=sock) as connect:
            port=LanPort("192.168.1.9")
            connect.assert_called_once_with(("192.168.1.9",PORT),timeout=1.5)
            sock.sendall.assert_called_once_with(HELLO)
            self.assertEqual(port.write(b"PING\n"),5)
            self.assertEqual(sock.sendall.call_args.args[0],pack_record(1,b"PING\n"))
            port.close()
        old=Mock()
        old.recv.return_value=b"FANARGB-LAN-1\n"
        with patch("pc_app.lan_control.socket.create_connection",return_value=old):
            with self.assertRaisesRegex(OSError,"LAN API 2"):
                LanPort("192.168.1.9")
        old.close.assert_called_once()
        old.sendall.assert_not_called()

    def test_buffered_lan_accepts_writes_while_transport_is_blocked(self):
        started = threading.Event()
        release = threading.Event()
        port = Mock(ip="192.168.1.9", in_waiting=0)
        def blocked(payload):
            started.set()
            release.wait(2)
            return len(payload)
        port.write.side_effect = blocked
        buffered = BufferedLanPort(port)
        try:
            self.assertEqual(buffered.write(b"PING\n"), 5)
            self.assertTrue(started.wait(1))
            rgb = b"\xA5\x5A\x01" + b"x"*8
            buffered.write(rgb)
            buffered.discard_rgb((1,))
            self.assertEqual(buffered.write(b"STATUS\n"), 7)
            release.set()
            deadline = time.monotonic() + 2
            while port.write.call_count < 2 and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual([call.args[0] for call in port.write.call_args_list], [b"PING\n", b"STATUS\n"])
        finally:
            release.set()
            buffered.close()
            buffered._thread.join(2)

    def test_usb_only_configuration(self):
        for command in ("LAN ON","LAN OFF","LAN KEY OFF","OTA KEY OFF","WEB KEY "+"a"*32,"WEB OFF","WIFI SETHEX 00 00","MQTT TX AUTHHEX 00 00"):
            self.assertTrue(usb_only(command))
        for command in ("LAN?","OTA?","WEB?","WIFI STATUS","MQTT CONFIG?","STATUS","FXGROUP SET 1"):
            self.assertFalse(usb_only(command))
