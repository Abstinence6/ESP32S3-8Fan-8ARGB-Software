"""Loopback OpenRGB-shaped UDP traffic through the real Light server and USB transport."""
import binascii
from contextlib import redirect_stderr
import http.client
from io import StringIO
import json
import socket
import threading
import time
import unittest
from unittest.mock import patch

from pc_app.light.__main__ import main
from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial
from pc_app.tests.test_light_transport import ControllerWire


# OpenRGB's E1.31 Controller initializes a 512-slot packet via libe131,
# then writes RGB at channel 1. Source info/CID remain zero in this sender.
# Source: CalcProgrammer1/OpenRGB@553b2e8365c29bea255c20e3886b420b79f3294d
OPENRGB_HEADER = bytes.fromhex(
    "001000004153432d45312e3137000000726e00000004" + "00" * 16
    + "725800000002" + "00" * 64 + "64000000000001" + "720b02a100000001020100"
)


def openrgb_packet(universe, pixels):
    packet = bytearray(OPENRGB_HEADER)
    packet[113:115] = universe.to_bytes(2, "big")
    return bytes(packet) + pixels.ljust(512, b"\x00")


class RgbWire(ControllerWire):
    def __init__(self):
        super().__init__()
        self.caps = b"FW VERSION=13 SERIAL=8 TARGET=ESP32C6_LIGHT USB_RGB=1\n"
        self.counts = b"LEDCOUNTS 2 0 0 0 0 0 0 1\n"
        self.frames = []
        self.short_write = False

    def write(self, payload):
        size = len(payload)
        if payload == b"VERSION?\n":
            self.commands.append("VERSION?")
            self.out.append(self.caps)
        elif payload == b"LEDS\n":
            self.commands.append("LEDS")
            self.out.append(self.counts)
        elif payload.startswith(b"\xa5\x5a"):
            if self.short_write:
                return len(payload) - 1
            while payload:
                assert payload.startswith(b"\xa5\x5a")
                n = int.from_bytes(payload[3:5], "little") * 3 + 7
                self.frames.append(payload[:n])
                payload = payload[n:]
            return size
        else:
            return super().write(payload)
        return len(payload)


class LightOpenRgbTest(unittest.TestCase):
    def setUp(self):
        self.wire = RgbWire()
        self.serial = LightSerial(lambda: [{"device": "COM7"}], lambda _: self.wire, timeout=0.05)
        self.addCleanup(self.serial.disconnect)

    def start(self):
        self.server = create_server(self.serial, port=0, openrgb_port=0)
        self.addCleanup(self.server.server_close)
        bridge = self.server.openrgb
        assert bridge is not None
        self.target = bridge.address
        self.assertEqual(self.target[0], "127.0.0.1")
        self.sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(self.sender.close)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, path, data=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=2)
        try:
            conn.request("POST" if data is not None else "GET", path,
                         json.dumps(data) if data is not None else None,
                         {"Origin": self.server.origin, "Content-Type": "application/json"})
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            return json.loads(response.read())
        finally:
            conn.close()

    def wait_for(self, predicate):
        deadline = time.monotonic() + 2
        while not predicate():
            self.assertLess(time.monotonic(), deadline, "bridge did not process UDP")
            time.sleep(.01)

    def send(self, universe, pixels):
        self.sender.sendto(openrgb_packet(universe, pixels), self.target)

    def assert_frame(self, frame, ch, rgb):
        payload = bytes((ch, len(rgb) // 3, 0)) + rgb
        self.assertEqual(frame, b"\xa5\x5a" + payload + binascii.crc_hqx(payload, 0xffff).to_bytes(2, "little"))

    def test_openrgb_dmx_pixels_pass_through_light_usb_on_configured_outputs(self):
        self.start()
        self.request("/api/connect", {"port": "COM7"})
        rgb = b"\x01\x02\x03\xa5\x5a\x0a"
        self.send(1, rgb)
        self.send(2, b"\xff" * 6)  # output disabled in the USB LED count record
        self.send(8, b"\x80\x00\xff")
        self.wait_for(lambda: len(self.wire.frames) >= 2)
        first, last = self.wire.frames
        self.assert_frame(first, 1, rgb)
        self.assert_frame(last, 8, b"\x80\x00\xff")
        self.assertTrue(self.request("/api/state")["connected"])
        self.assertEqual(self.wire.commands.count("VERSION?"), 1)
        self.assertIn("LEDS", self.wire.commands)

    def test_opt_in_flag_enables_standard_udp_port(self):
        with redirect_stderr(StringIO()), patch("pc_app.light.__main__.create_server", side_effect=OSError("occupied")) as start:
            self.assertEqual(main(["--no-browser"]), 1)
            start.assert_called_once()
            self.assertIsNone(start.call_args.kwargs["openrgb_port"])
            start.reset_mock()
            self.assertEqual(main(["--no-browser", "--openrgb"]), 1)
            start.assert_called_once()
            self.assertEqual(start.call_args.kwargs["openrgb_port"], 5568)

    def test_udp_listener_requires_opt_in_and_existing_owner_is_not_replaced(self):
        with create_server(port=0) as server:
            self.assertIsNone(server.openrgb)
        self.start()
        with self.assertRaisesRegex(OSError, "OpenRGB could not bind"):
            create_server(port=0, openrgb_port=self.target[1])

    def test_text_only_firmware_keeps_manual_usb_working_without_sending_binary(self):
        self.wire.caps = b"FW VERSION=13 SERIAL=8 TARGET=ESP32C6_LIGHT ARGB_RGB=1\n"
        self.start()
        self.request("/api/connect", {"port": "COM7"})
        with redirect_stderr(StringIO()) as log:
            self.send(1, b"\xff" * 6)
            self.wait_for(lambda: "does not advertise USB RGB" in log.getvalue())
        self.request("/api/argb", {"channel": 1, "kind": "power", "value": False})
        self.assertNotIn("LEDS", self.wire.commands)
        self.assertIn("OFF 1", self.wire.commands)
        self.assertEqual(self.wire.frames, [])

    def test_short_binary_write_disconnects_instead_of_retrying(self):
        self.wire.short_write = True
        self.start()
        self.request("/api/connect", {"port": "COM7"})
        with redirect_stderr(StringIO()) as log:
            self.send(1, b"\xff" * 6)
            self.wait_for(lambda: "Incomplete USB write." in log.getvalue())
        self.assertTrue(self.wire.closed)
        state = self.request("/api/state")
        self.assertFalse(state["connected"])
        self.assertEqual(state["error"], "Incomplete USB write.")

    def test_invalid_and_stale_packets_do_not_drive_usb(self):
        self.server = create_server(self.serial, port=0, openrgb_port=0)
        with self.server, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            bridge = self.server.openrgb
            assert bridge is not None
            target = bridge.address
            sender.sendto(openrgb_packet(1, b"\xff" * 6), target)
            self.serial.connect("COM7")
            bridge.reset()
            malformed = bytearray(openrgb_packet(1, b"\xff" * 6))
            truncated = malformed[:-1]
            malformed[112] = 0x80  # preview frame
            for packet in (malformed, truncated, openrgb_packet(9, b"\xff" * 6),
                           b"OFF 1\n", b"\x00" * 8192):
                sender.sendto(packet, target)
            bridge.poll(self.serial)
            self.assertEqual(self.wire.commands, ["PING", "ARGBSTATE?"])

    def test_one_cycle_forwards_only_the_latest_frame_per_output(self):
        self.serial.connect("COM7")
        with create_server(self.serial, port=0, openrgb_port=0) as server, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            bridge = server.openrgb
            assert bridge is not None
            for rgb in (b"\xff" * 6, b"\x01\x02\x03\x04\x05\x06"):
                sender.sendto(openrgb_packet(1, rgb), bridge.address)
            sender.sendto(openrgb_packet(8, b"\x07\x08\x09"), bridge.address)
            server.service_actions()
        self.assertEqual(len(self.wire.frames), 2)
        self.assert_frame(self.wire.frames[0], 1, b"\x01\x02\x03\x04\x05\x06")
        self.assert_frame(self.wire.frames[1], 8, b"\x07\x08\x09")

    def test_legacy_usb_count_refresh_prevents_sending_old_geometry(self):
        self.wire.caps = b"FW VERSION=13 SERIAL=8 TARGB_FULL=1\n"
        self.start()
        self.request("/api/connect", {"port": "COM7"})
        self.send(1, b"\x01\x02\x03\x04\x05\x06")
        self.wait_for(lambda: len(self.wire.frames) == 1)
        self.wire.counts = b"LEDCOUNTS 1 0 0 0 0 0 0 0\n"
        self.send(1, b"\x09\x08\x07\x06\x05\x04")
        self.wait_for(lambda: len(self.wire.frames) == 2)
        self.assert_frame(self.wire.frames[1], 1, b"\x09\x08\x07")


if __name__ == "__main__":
    unittest.main()
