"""Regression coverage for v6.1 safety and reliability hardening."""
import tempfile
from pathlib import Path
import unittest

from pc_app.firmware_update import flash_preflight, inspect_firmware
from pc_app.tests.esp_image_fixture import make_test_image
from pc_app.smart_control import AutoProfileSelector
from pc_app.tray_monitor import FaultNotificationGate


class SafetyUpgrades(unittest.TestCase):
    def test_unknown_or_disabled_pc_needs_no_stand_text_dialog(self):
        # Unknown state cannot verify physical isolation. The UI shows an
        # inline caution and flashing still requires an explicit button click.
        for state in ("unknown", "disabled", "invalid", ""):
            with self.subTest(state=state):
                flash_preflight(state, is_proxy=False)

    def test_known_power_on_and_serial_proxy_still_block_flash(self):
        with self.assertRaisesRegex(ValueError, "ПК увімкнений"):
            flash_preflight("on", is_proxy=False)
        flash_preflight("off", is_proxy=False)
        with self.assertRaisesRegex(ValueError, "фоновий агент"):
            flash_preflight("off", is_proxy=True)

    def test_changed_firmware_image_does_not_match_selected_digest(self):
        with tempfile.TemporaryDirectory() as temp:
            firmware = Path(temp) / "firmware.bin"
            firmware.write_bytes(make_test_image())
            old, _ = inspect_firmware(str(firmware))
            firmware.write_bytes(make_test_image(content=bytes(32) + bytes.fromhex("3254cdab") + bytes([2]) * 2304))
            new, _ = inspect_firmware(str(firmware))
            self.assertNotEqual(old, new)

    def test_missing_gpu_telemetry_does_not_write_a_silent_curve(self):
        selector = AutoProfileSelector(dwell_seconds=20)
        self.assertIsNone(selector.recommend(None, 23))
        self.assertIsNone(selector.consider(None, 23, 100))
        self.assertIsNone(selector.consider(None, 23, 200))
        self.assertIsNone(selector.recommend(float("nan"), 2))
        self.assertIsNone(selector.consider(85, 12, 210))  # valid again; start dwell
        self.assertEqual(selector.consider(85, 12, 235), "Performance")
        selector.applied("Performance", 235)
        self.assertIsNone(selector.consider(None, 23, 1000))

    def test_fan_fault_messages_once_per_transition_and_limited(self):
        gate = FaultNotificationGate(cooldown=60)
        self.assertIn("авар", gate.observe(2, fault=True, fresh=True, now=5).lower())
        self.assertIsNone(gate.observe(2, fault=True, fresh=True, now=6))
        self.assertIsNone(gate.observe(2, fault=False, fresh=True, now=7))
        self.assertIsNone(gate.observe(2, fault=True, fresh=True, now=8))  # rate limited
        self.assertIsNone(gate.observe(2, fault=False, fresh=True, now=65))
        self.assertIn("авар", gate.observe(2, fault=True, fresh=True, now=66).lower())
        self.assertIn("температур", gate.observe(2, fault=False, fresh=False, now=67).lower())


if __name__ == "__main__":
    unittest.main()
