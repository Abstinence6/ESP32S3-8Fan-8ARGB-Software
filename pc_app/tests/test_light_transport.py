"""Exercise the production Light serial transport against intercepted firmware bytes."""
import unittest
from collections import deque
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from pc_app.light.transport import LightSerial, RequestError, open_port


class ControllerWire:
    def __init__(self):
        self.out = deque()
        self.commands = []
        self.mode, self.brightness, self.color = 1, 70, (1, 2, 3)
        self.drop_end = False
        self.fail_brightness = False
        self.closed = False

    def reset_input_buffer(self):
        self.out.clear()

    def write(self, payload):
        text = payload.decode("ascii")
        assert text.endswith("\n") and text.count("\n") == 1
        self.commands.append(text[:-1])
        verb, *args = text.split()
        if verb == "PING":
            self.out.append(b"PONG 5\r\n")
        elif verb == "LEDS":
            self.out.append(b"LEDCOUNTS 30 0 0 0 0 0 0 0\r\n")
        elif text == "VERSION?\n":
            self.out.append(b"FW VERSION=7 SERIAL=8\r\n")
        elif verb == "CONSOLE_SYNC":
            self.out.append((text[:-1] + "\r\n").encode("ascii"))
        elif verb == "STRIPCFG?":
            assert args == ["1"]
            self.out.append(b"ERR unknown command\r\n")
        elif verb == "ARGBSTATE?":
            rgb = ",".join(map(str, self.color))
            self.out.append(f"ARGBZONE CH=1 MODE={self.mode} BRIGHT={self.brightness} LEDS=30 GROUP=0 RGB={rgb}\r\n".encode())
            self.out.extend(f"ARGBZONE CH={ch} MODE=0 BRIGHT=255 LEDS=0 GROUP=0\r\n".encode() for ch in range(2, 9))
            if not self.drop_end:
                self.out.append(b"ARGBSTATE_END\r\n")
        else:
            assert args[0] == "1"
            if verb == "LED":
                self.mode, self.color = 1, tuple(map(int, args[1:]))
            elif verb == "BRIGHT":
                if not self.fail_brightness:
                    self.brightness = int(args[1])
            elif verb == "OFF":
                self.mode = 0
            elif verb == "RAINBOW":
                self.mode = 2
            else:
                raise AssertionError(f"Unapproved wire command: {verb}")
            self.out.append(b"OK\r\n")
        return len(payload)

    def read_until(self, expected=b"\n", size=None):
        return self.out.popleft() if self.out else b""

    def close(self):
        self.closed = True


class TransportTest(unittest.TestCase):
    def setUp(self):
        self.wire = ControllerWire()
        self.serial = LightSerial(lambda: [{"device": "COM7", "label": "ESP32"}],
                                  lambda _: self.wire, timeout=0.02)
        self.addCleanup(self.serial.disconnect)

    def test_color_write_is_confirmed_by_a_fresh_complete_readback(self):
        self.serial.connect("COM7")
        self.assertEqual(self.serial.state()["channels"][0]["color"], "#010203")
        self.serial.apply(1, "rgb", "#00e1ff")
        state = self.serial.state()
        self.assertEqual(state["channels"][0], dict(channel=1, available=True, color="#00e1ff",
                                                    count=30, brightness=70, effect="solid", on=True))
        self.assertEqual(state["channels"][1], dict(channel=2, available=False, color=None,
                                                    count=0, brightness=None, effect=None, on=None))
        commands = self.wire.commands
        index = commands.index("LED 1 0 225 255")
        self.assertEqual(commands[index - 1:index + 2], ["ARGBSTATE?", "LED 1 0 225 255", "ARGBSTATE?"])

    def test_generic_ack_does_not_confirm_brightness(self):
        self.serial.connect("COM7")
        self.wire.fail_brightness = True
        with self.assertRaisesRegex(RequestError, "did not confirm"):
            self.serial.apply(1, "brightness", 0)
        self.assertEqual(self.serial.state()["channels"][0]["brightness"], 70)

    def test_incomplete_readback_closes_transport_and_never_writes(self):
        self.serial.connect("COM7")
        self.wire.drop_end = True
        with self.assertRaisesRegex(RequestError, "timed out"):
            self.serial.apply(1, "power", False)
        self.assertTrue(self.wire.closed)
        self.assertNotIn("OFF 1", self.wire.commands)
        self.assertFalse(self.serial.state()["connected"])
        self.assertIsNone(self.serial.state()["channels"][0]["color"])

    def test_poll_discards_late_complete_snapshot_before_retrying(self):
        self.serial.connect("COM7")
        write = self.wire.write
        late = []
        def interrupt(payload):
            size = write(payload)
            if payload == b"ARGBSTATE?\n" and not late:
                late.extend(self.wire.out)
                self.wire.out.clear()
            elif payload == b"LEDS\n":
                self.wire.out.extendleft(reversed(late))
                self.wire.color = (4, 5, 6)
            return size

        with patch.object(self.wire, "write", side_effect=interrupt):
            state = self.serial.state()
        self.assertTrue(state["connected"], state["error"])
        self.assertEqual(state["channels"][0]["color"], "#040506")
        self.assertEqual(self.wire.commands, ["PING", "ARGBSTATE?", "ARGBSTATE?", "LEDS", "ARGBSTATE?"])

    def test_poll_can_recover_when_truncated_tail_has_no_newline(self):
        write = self.wire.write
        def interrupt(payload):
            size = write(payload)
            if self.wire.commands == ["PING", "ARGBSTATE?"]:
                self.wire.out.clear()
                self.wire.out.append(b"ARGBZONE CH=")
            elif payload == b"LEDS\n":
                self.wire.out.appendleft(b"8 MODE=0" + self.wire.out.popleft())
            return size

        with patch.object(self.wire, "write", side_effect=interrupt):
            self.serial.connect("COM7")
        self.assertEqual(self.wire.commands, ["PING", "ARGBSTATE?", "LEDS", "ARGBSTATE?"])

    def test_poll_fails_closed_without_a_valid_fence(self):
        self.serial.connect("COM7")
        self.wire.drop_end = True
        write = self.wire.write
        def interrupt(payload):
            size = write(payload)
            if payload == b"LEDS\n":
                self.wire.out[-1] = b"LEDCOUNTS 30 0 0 0 0 0 0 999\r\n"
            else:
                self.wire.out.append(b"ARGBSTATE_E")
            return size

        with patch.object(self.wire, "write", side_effect=interrupt):
            state = self.serial.state()
        self.assertFalse(state["connected"])
        self.assertEqual(state["error"], "Incomplete USB reply line during ARGB readback.")
        self.assertTrue(all(not row["available"] and row["color"] is None for row in state["channels"]))
        self.assertEqual(self.wire.commands, ["PING", "ARGBSTATE?", "ARGBSTATE?", "LEDS"])

    def test_poll_retries_only_once_after_a_valid_fence(self):
        self.serial.connect("COM7")
        self.wire.drop_end = True
        state = self.serial.state()
        self.assertFalse(state["connected"])
        self.assertIsNone(state["channels"][0]["color"])
        self.assertEqual(self.wire.commands, ["PING", "ARGBSTATE?", "ARGBSTATE?", "LEDS", "ARGBSTATE?"])

    def test_version_recovers_a_truncated_reply_via_unique_fence(self):
        self.serial.connect("COM7")
        wire = self.wire
        write = wire.write
        version = b"FW VERSION=13 SERIAL=8 TARGET=ESP32C6_LIGHT CONSOLE_SYNC=1\r\n"
        versions = 0

        def interrupt(payload):
            nonlocal versions
            length = write(payload)
            if payload == b"VERSION?\n":
                versions += 1
                wire.out[-1] = version if versions != 2 else b"FW VERSION=13 SERIAL="
            elif payload.startswith(b"CONSOLE_SYNC "):
                # A late, long stale VERSION arrives before the unique fence.
                # The incomplete final line may be glued to the marker.
                wire.out.appendleft(b"FW VERSION=1 OLD=" + b"x" * 700 + b"\r\n")
                wire.out[-1] = b"truncated-tail " + wire.out[-1]
            return length

        with patch.object(wire, "write", side_effect=interrupt), \
                patch("pc_app.light.transport.token_hex", return_value="0123456789abcdef"):
            self.assertFalse(self.serial.gpio()["supported"])  # cache CONSOLE_SYNC
            self.assertFalse(self.serial.gpio()["supported"])  # recover VERSION
        self.assertEqual(versions, 3)
        self.assertEqual(wire.commands[-3:], ["VERSION?", "CONSOLE_SYNC 0123456789abcdef", "VERSION?"])
        self.assertTrue(self.serial.state()["connected"])
        self.assertIn("usb_readback_recovered", [row["event"] for row in self.serial.diagnostics_report()["journal"]])

    def test_version_uses_legacy_fence_only_once_and_fails_closed_on_second_timeout(self):
        self.serial.connect("COM7")
        write = self.wire.write

        def interrupt(payload):
            length = write(payload)
            if payload == b"VERSION?\n":
                self.wire.out[-1] = b"FW VERSION="
            return length

        with patch.object(self.wire, "write", side_effect=interrupt):
            with self.assertRaisesRegex(RequestError, "Incomplete USB reply line during VERSION"):
                self.serial.gpio()
        self.assertEqual(self.wire.commands[-3:], ["VERSION?", "LEDS", "VERSION?"])
        self.assertTrue(self.wire.closed)
        self.assertFalse(self.serial.state()["connected"])

    def test_version_does_not_retry_without_a_verified_fence(self):
        self.serial.connect("COM7")
        write = self.wire.write

        def interrupt(payload):
            length = write(payload)
            if payload == b"VERSION?\n":
                self.wire.out[-1] = b"FW VERSION="
            elif payload == b"LEDS\n":
                self.wire.out[-1] = b"LEDCOUNTS bad\r\n"
            return length

        with patch.object(self.wire, "write", side_effect=interrupt):
            with self.assertRaisesRegex(RequestError, "Incomplete USB reply line during VERSION"):
                self.serial.gpio()
        self.assertEqual(self.wire.commands[-2:], ["VERSION?", "LEDS"])
        self.assertTrue(self.wire.closed)

    def test_argb_post_write_readback_can_recover_without_replaying_mutation(self):
        self.serial.connect("COM7")
        write = self.wire.write
        dropped = False

        def interrupt(payload):
            nonlocal dropped
            length = write(payload)
            if payload == b"ARGBSTATE?\n" and "BRIGHT 1 80" in self.wire.commands and not dropped:
                self.wire.out[-1] = b"ARGBSTATE_E"
                dropped = True
            return length

        with patch.object(self.wire, "write", side_effect=interrupt):
            self.serial.apply(1, "brightness", 80)
        self.assertTrue(dropped)
        self.assertEqual(self.wire.commands.count("BRIGHT 1 80"), 1)
        self.assertEqual(self.wire.commands[-4:], ["BRIGHT 1 80", "ARGBSTATE?", "LEDS", "ARGBSTATE?"])
        self.assertEqual(self.serial.state()["channels"][0]["brightness"], 80)

    def test_unacknowledged_mutation_is_not_fenced_or_replayed(self):
        self.serial.connect("COM7")
        write = self.wire.write
        def interrupt(payload):
            size = write(payload)
            if payload == b"BRIGHT 1 80\n":
                self.wire.out.pop()
            return size

        with patch.object(self.wire, "write", side_effect=interrupt):
            with self.assertRaisesRegex(RequestError, "timed out during ARGB write"):
                self.serial.apply(1, "brightness", 80)
        self.assertEqual(self.wire.commands, ["PING", "ARGBSTATE?", "ARGBSTATE?", "BRIGHT 1 80"])
        self.assertFalse(self.serial.state()["connected"])

    def test_handshake_reassembles_split_crlf_across_empty_reads(self):
        enqueue = self.wire.write

        def write(payload):
            size = enqueue(payload)
            if payload == b"PING\n":
                pong = self.wire.out.pop()
                self.wire.out.extend((pong[:-1], b"", pong[-1:]))
            return size

        with patch.object(self.wire, "write", side_effect=write):
            self.serial.connect("COM7")
        self.assertTrue(self.serial.state()["connected"])

    def test_oversized_line_is_rejected_across_reads_even_with_newline(self):
        with patch.object(self.wire, "read_until", side_effect=[b"x" * 511, b"\n"]) as read:
            with self.assertRaisesRegex(RequestError, "Oversized USB reply line.*USB handshake"):
                self.serial.connect("COM7")
        self.assertEqual(read.call_args_list, [call(size=512), call(size=1)])
        self.assertTrue(self.wire.closed)
        self.assertEqual(self.wire.commands, ["PING"])

    def test_truncated_line_expires_at_operation_deadline_and_closes_transport(self):
        with patch("pc_app.light.transport.time.monotonic", return_value=0) as clock, \
                patch.object(self.wire, "read_until") as read:
            def read_fragment(*, size):
                if size == 512:
                    return b"PONG 5"
                clock.return_value = 1
                return b"\n"

            read.side_effect = read_fragment
            with self.assertRaisesRegex(RequestError, "Incomplete USB reply line.*USB handshake"):
                self.serial.connect("COM7")
        self.assertEqual(read.call_args_list, [call(size=512), call(size=506)])
        self.assertTrue(self.wire.closed)
        self.assertFalse(self.serial.state()["connected"])

    def test_rejects_nonallowlisted_input_without_serial_activity(self):
        self.serial.connect("COM7")
        count = len(self.wire.commands)
        for channel, kind, value in ((1, "rgb", "#000000\nFAN 1 0"), (True, "rgb", "#000000"),
                                     (1, "brightness", True), (9, "power", True), (1, "power", 1),
                                     (1, "effect", "FX SAVE"), (1, "FAN", 0)):
            with self.subTest(channel=channel, kind=kind, value=value), self.assertRaises(RequestError):
                self.serial.apply(channel, kind, value)
        self.assertEqual(len(self.wire.commands), count)

    def test_power_off_and_on_use_firmware_last_solid_color(self):
        self.serial.connect("COM7")
        self.serial.apply(1, "effect", "rainbow")
        self.assertEqual(self.serial.state()["channels"][0]["effect"], "rainbow")
        self.serial.apply(1, "power", False)
        self.assertFalse(self.serial.state()["channels"][0]["on"])
        self.serial.apply(1, "power", True)
        self.assertIn("LED 1 1 2 3", self.wire.commands)
        self.assertTrue(self.serial.state()["channels"][0]["on"])

    def test_unavailable_channel_cannot_be_written(self):
        self.serial.connect("COM7")
        with self.assertRaisesRegex(RequestError, "unavailable"):
            self.serial.apply(2, "brightness", 0)
        self.assertNotIn("BRIGHT 2 0", self.wire.commands)

    def test_connect_requires_a_currently_enumerated_device(self):
        with self.assertRaisesRegex(RequestError, "listed"):
            self.serial.connect("/dev/elsewhere")
        self.assertEqual(self.wire.commands, [])

    def test_pyserial_opener_allows_startup_after_dtr_reset(self):
        factory = Mock(return_value=self.wire)
        with patch.dict("sys.modules", {"serial": SimpleNamespace(Serial=factory)}), \
                patch("pc_app.light.transport.time.sleep") as settle:
            self.assertIs(open_port("COM7"), self.wire)
        self.assertEqual(factory.call_args.args, ("COM7", 921600))
        settle.assert_called_once_with(2.2)


if __name__ == "__main__":
    unittest.main()
