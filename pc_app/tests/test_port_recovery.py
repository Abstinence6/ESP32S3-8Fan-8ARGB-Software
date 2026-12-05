from types import SimpleNamespace
import unittest
from pc_app.port_recovery import (PortRecovery, SerialHeartbeat, PortIdentity, LanIdentity,
                                  encode_last_connection, decode_last_connection, auto_connect_enabled)


def port(name, serial=None, vid: int | None = 0x303A, pid: int | None = 0x1001):
    return SimpleNamespace(device=name, serial_number=serial, vid=vid, pid=pid)


class RecoveryTests(unittest.TestCase):
    def test_stable_lan_identity_roundtrip_and_validation(self):
        identity = LanIdentity("192.168.1.23", "aabbccddeeff", "FANARGB-OTA-V1:N16R8-LC25-LOCKED")
        self.assertEqual(decode_last_connection(encode_last_connection(identity=identity)), ("lan", identity))
        for invalid in (LanIdentity("192.168.1.23", "bad", identity.target),
                        LanIdentity("192.168.1.23", identity.device_id, "other"),
                        LanIdentity("8.8.8.8", identity.device_id, identity.target)):
            with self.assertRaises(ValueError):
                encode_last_connection(identity=invalid)

    def test_autoconnect_preference_accepts_qsettings_boolean_values(self):
        for value in (True, "true", "1", "yes"):
            self.assertTrue(auto_connect_enabled(value))
        for value in (False, "false", "0", "", None):
            self.assertFalse(auto_connect_enabled(value))

    def test_persistent_connection_is_validated_and_preserves_usb_identity(self):
        self.assertEqual(decode_last_connection(encode_last_connection(ip="192.168.1.23")),
                         ("lan", "192.168.1.23"))
        identity = PortIdentity("COM3", 0x303a, 0x1001, "ESP-S3-007")
        kind, saved = decode_last_connection(encode_last_connection(identity=identity))
        self.assertEqual((kind, saved), ("usb", identity))
        recovery = PortRecovery()
        recovery.identity = saved
        self.assertEqual(recovery.find([port("COM9", "ESP-S3-007")]), "COM9")
        self.assertIsNone(recovery.find([port("COM3", "different")]))
        for raw in ("", "null", "[]", '{"kind":"lan","ip":"bad"}',
                    '{"kind":"usb","identity":{"device":"COM1"}}'):
            self.assertIsNone(decode_last_connection(raw))
        with self.assertRaises(ValueError):
            encode_last_connection(identity=PortIdentity("COM1"))

    def test_heartbeat_detects_silent_port_without_infinite_retry_extension(self):
        h = SerialHeartbeat(timeout_seconds=18)
        self.assertFalse(h.expired(100))
        h.ping(100)
        h.ping(110)  # second PING must not reset original deadline
        self.assertFalse(h.expired(118))
        self.assertTrue(h.expired(119))
        h.pong()
        self.assertFalse(h.expired(1000))
        h.ping(1000)
        self.assertTrue(h.expired(1019))
        h.reset()
        self.assertFalse(h.expired(1019))

    def test_reconnect_by_unique_usb_serial_on_new_com(self):
        recovery = PortRecovery()
        self.assertTrue(recovery.remember([port("COM3", "ESP-S3-007")], "COM3"))
        self.assertEqual(recovery.find([
            port("COM9", "ESP-S3-007"), port("COM3", "another")
        ]), "COM9")
        self.assertIsNone(recovery.find([
            port("COM9", "ESP-S3-007"), port("COM10", "ESP-S3-007")
        ]))

    def test_no_vid_pid_is_not_a_usb_identity_even_on_the_same_com(self):
        recovery = PortRecovery()
        unidentified = port("COM3", "ESP-123", vid=None, pid=None)
        recovery.remember([unidentified], "COM3")
        self.assertIsNone(recovery.find([unidentified]))

    def test_a_manually_chosen_port_cannot_teach_an_ambiguous_usb_serial(self):
        recovery = PortRecovery()
        self.assertFalse(recovery.remember([port("COM3", "duplicate"), port("COM7", "duplicate")], "COM3"))
        self.assertIsNone(recovery.find([port("COM7", "duplicate")]))

    def test_without_serial_only_exact_port_and_vid_pid(self):
        recovery = PortRecovery()
        recovery.remember([port("COM3")], "COM3")
        self.assertIsNone(recovery.find([port("COM9")]))
        self.assertIsNone(recovery.find([port("COM3", vid=111, pid=222)]))
        self.assertEqual(recovery.find([port("COM3")]), "COM3")


if __name__ == "__main__":
    unittest.main()
