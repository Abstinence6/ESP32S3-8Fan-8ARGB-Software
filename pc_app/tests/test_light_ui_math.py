"""Dependency-free execution of the real Light UI geometry and state transitions.

The Node harnesses stub DOM, RAF and storage boundaries; application/renderer
functions are loaded from the packaged static files. No browser or device is used.
"""
import shutil
import subprocess
import unittest
from pathlib import Path


HARNESS = Path(__file__).with_name("light_ui")
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node.js is required for Light UI geometry/state checks")
class LightUiMathTest(unittest.TestCase):
    def run_harness(self, filename):
        result = subprocess.run(
            [NODE, str(HARNESS / filename)], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_fan_led_count_validation_persistence_and_scoped_save(self):
        self.run_harness("fan_led_counts.cjs")

    def test_fan_led_preview_indices_match_renderer(self):
        self.run_harness("fan_led_preview.cjs")

    def test_exact_fan_led_geometry(self):
        self.run_harness("fan_led_renderer.cjs")

    def test_drag_grid_mount_camera_and_cancel(self):
        self.run_harness("case_drag.cjs")

    def test_pc_components_persistence_and_esp_payload(self):
        self.run_harness("case_components.cjs")


if __name__ == "__main__":
    unittest.main()
