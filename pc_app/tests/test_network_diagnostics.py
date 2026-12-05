import unittest

from pc_app.network_diagnostics import NetworkDiagnostics


def wifi(**extra):
    fields = dict(ENABLED=1, CONNECTED=1, SSID_HEX="54657374", PASSWORD_SET=1,
                  IP="192.168.1.2", STATE="CONNECTED", RSSI=-62, CHANNEL=6,
                  REASON=0, DROPS=0, ATTEMPTS=1, UPTIME_MS=10000, RESET=1,
                  DEVICE_ID="aabbccddeeff")
    fields.update(extra)
    return "WIFI_CONFIG " + " ".join(f"{k}={v}" for k, v in fields.items())


class NetworkDiagnosticsTests(unittest.TestCase):
    def test_tcp_loss_preserves_observation_but_never_claims_radio_loss(self):
        diag = NetworkDiagnostics()
        diag.attach("LAN", now=10)
        diag.observe_wifi(wifi(), now=11)
        diag.protocol_reply(now=12)
        diag.transport_lost("Connection reset", now=20)
        self.assertEqual(diag.transport_state, "disconnected")
        self.assertTrue(diag.wifi.connected)
        self.assertEqual(diag.wifi_age(now=22), 11)
        self.assertIn("останні", diag.wifi_summary(now=22))
        self.assertNotIn("Wi-Fi відключено", diag.events[-1].message)

    def test_reopening_transport_does_not_advance_last_response(self):
        diag = NetworkDiagnostics()
        diag.attach("USB", now=1)
        diag.protocol_reply(now=2)
        stamp = diag.last_reply_at
        diag.transport_lost(now=3)
        diag.attach("USB", now=4)
        self.assertEqual(diag.protocol_state, "pending")
        self.assertEqual(diag.last_reply_at, stamp)
        self.assertIn("остання відповідь", diag.protocol_summary(now=5))

    def test_pong_does_not_extend_fan_telemetry_freshness(self):
        diag = NetworkDiagnostics()
        diag.attach("USB", now=1)
        diag.protocol_reply(now=2, fan_telemetry=True)
        self.assertIn("Свіжа", diag.telemetry_summary(now=3))
        diag.protocol_reply(now=20)
        self.assertIn("відповідає", diag.protocol_summary(now=20))
        self.assertIn("Застаріла", diag.telemetry_summary(now=20))
        diag.transport_lost(now=21)
        self.assertIn("Застаріла", diag.telemetry_summary(now=21))
        diag.attach("USB", now=22)
        self.assertIn("Ще не отримано", diag.telemetry_summary(now=22))

    def test_stale_wifi_does_not_display_live_radio_metrics(self):
        diag = NetworkDiagnostics()
        diag.attach("USB", now=10)
        diag.observe_wifi(wifi(), now=11)
        self.assertIn("-62 dBm", diag.wifi_summary(now=12))
        self.assertIn("робота 10 с", diag.controller_summary(now=12))
        self.assertNotIn("-62 dBm", diag.wifi_summary(now=30))
        self.assertIn("Застарілі", diag.wifi_summary(now=30))
        self.assertNotIn("робота 10 с", diag.controller_summary(now=30))

    def test_legacy_readback_has_unknown_counters_not_fabricated_zero(self):
        diag = NetworkDiagnostics()
        diag.observe_wifi("WIFI_CONFIG ENABLED=1 CONNECTED=0 SSID_HEX=54657374 "
                          "PASSWORD_SET=1 IP=-", now=10)
        self.assertIsNone(diag.wifi.drops)
        self.assertIsNone(diag.wifi.reason)
        self.assertIsNone(diag.wifi.uptime_ms)
        self.assertIsNone(diag.wifi.device_id)
        self.assertFalse(diag.wifi.connected)

    def test_uptime_wrap_is_not_a_reboot_but_reset_is(self):
        diag = NetworkDiagnostics()
        diag.observe_wifi(wifi(UPTIME_MS=0xfffffff0), now=10)
        before = len(diag.events)
        diag.observe_wifi(wifi(UPTIME_MS=984), now=11)
        self.assertEqual(len(diag.events), before)
        diag.observe_wifi(wifi(UPTIME_MS=100000), now=110)
        diag.observe_wifi(wifi(UPTIME_MS=500, RESET=3), now=111)
        self.assertTrue(any(e.layer == "Контролер" and "перезапуск" in e.message
                            for e in diag.events))

    def test_heartbeat_timeout_is_protocol_layer(self):
        diag = NetworkDiagnostics()
        diag.attach("USB", now=1)
        diag.protocol_timeout(now=20)
        self.assertEqual(diag.protocol_state, "unresponsive")
        self.assertEqual(diag.events[-1].layer, "Протокол")
        self.assertIsNone(diag.wifi)

    def test_history_is_bounded_and_repeated_readbacks_are_quiet(self):
        diag = NetworkDiagnostics(limit=4)
        diag.observe_wifi(wifi(), now=1)
        for value in range(100):
            diag.observe_wifi(wifi(UPTIME_MS=10000 + value, RSSI=-60 - value % 4), now=2 + value)
        self.assertEqual(len(diag.events), 1)
        for value in range(10):
            diag.transport_lost(str(value), now=200 + value)
        self.assertEqual(len(diag.events), 4)

    def test_new_session_does_not_show_previous_controller_radio_as_current(self):
        diag = NetworkDiagnostics()
        diag.observe_wifi(wifi(), now=1)
        diag.attach("LAN", now=2)
        self.assertIsNone(diag.wifi)
        self.assertEqual(diag.protocol_state, "pending")

    def test_controller_reboot_is_detected_after_tcp_loss_and_reattach(self):
        diag = NetworkDiagnostics()
        diag.attach("LAN", now=1)
        diag.observe_wifi(wifi(UPTIME_MS=90000), now=2)
        diag.transport_lost(now=3)
        diag.attach("LAN", now=4)
        self.assertIsNone(diag.wifi)
        diag.observe_wifi(wifi(UPTIME_MS=1500, RESET=3), now=5)
        self.assertTrue(any(e.layer == "Контролер" and "перезапуск" in e.message for e in diag.events))

    def test_different_or_unknown_controller_does_not_inherit_reboot_evidence(self):
        for identifier in ("001122334455", "bad"):
            with self.subTest(identifier=identifier):
                diag = NetworkDiagnostics()
                diag.observe_wifi(wifi(UPTIME_MS=90000), now=2)
                diag.transport_lost(now=3)
                diag.attach("LAN", now=4)
                diag.observe_wifi(wifi(UPTIME_MS=500, DEVICE_ID=identifier), now=5)
                self.assertFalse(any(e.layer == "Контролер" for e in diag.events))

    def test_uptime_wrap_across_reconnect_is_not_reported_as_reboot(self):
        diag = NetworkDiagnostics()
        diag.observe_wifi(wifi(UPTIME_MS=0xfffffff0), now=2)
        diag.transport_lost(now=2.2)
        diag.attach("LAN", now=2.5)
        diag.observe_wifi(wifi(UPTIME_MS=984), now=3)
        self.assertFalse(any(e.layer == "Контролер" for e in diag.events))

    def test_invalid_optional_data_is_not_trusted(self):
        diag = NetworkDiagnostics()
        diag.observe_wifi(wifi(RSSI=100, CHANNEL=99, DROPS="x", DEVICE_ID="bad"), now=1)
        self.assertIsNone(diag.wifi.rssi)
        self.assertIsNone(diag.wifi.channel)
        self.assertIsNone(diag.wifi.drops)
        self.assertIsNone(diag.wifi.device_id)


if __name__ == "__main__":
    unittest.main()
