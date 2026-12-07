import json
import tempfile
import unittest
from pathlib import Path
from threading import Thread
from urllib.request import Request, urlopen

from pc_app.light import firmware_update as firmware, release_updates as releases
from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial
from pc_app.light.update_flow import Updates
from pc_app.tests.test_light_firmware_update import UpdateWire
from pc_app.tests.test_light_releases import app, fixture, ELF
from scripts.package_light_release import firmware_unsigned_package


class UnsignedRelease(unittest.TestCase):
    def test_producer_and_consumer_without_publisher_key(self):
        raw = app(release=2, board=firmware.BOARD_MARKER)
        channel, record = firmware_unsigned_package(raw, 'a' * 40)
        self.assertEqual(record.signature, '')
        self.assertEqual(releases.verify(channel, record, raw).data, raw)
        with self.assertRaises(ValueError):
            releases.verify(channel, record, raw[:-1] + bytes([raw[-1] ^ 1]))

    def test_unsigned_github_offer_confirmed_usb_update_no_key(self):
        raw = app(release=2, board=firmware.BOARD_MARKER)
        channel = releases.FIRMWARE['native_usb']
        row, assets = fixture(channel, '2', raw, elf=ELF, pin_map='ff' * 8, signature='', image='app-only')
        first = UpdateWire(elf='ab' * 32, trusted=False, ota_ip='192.168.44.14')
        second = UpdateWire(running='0x150000', trusted=False, ota_ip='192.168.44.14')
        for wire in (first, second):
            wire.ota += f' BOARD={releases.BOARD}'
        ports = iter((first, second))
        controller = LightSerial(lambda: [{'device': 'COM7', 'label': 'Fixture'}], lambda _: next(ports), timeout=.03, firmware_reconnect_timeout=1)
        controller.connect('COM7')
        writes = []
        def fetch(url, limit, deadline):
            return json.dumps([row]).encode() if url == channel.api else assets[url]
        def flash(port, target, image, phase):
            writes.append((port, image.data))
        with tempfile.TemporaryDirectory() as temp:
            updates = Updates(Path(temp), fetch=fetch, current=lambda: None)
            server = create_server(controller, port=0, usb_flash=flash, updates=updates)
            thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
            thread.start()
            try:
                import time
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    updates.observe(controller)
                    if updates.firmware and updates.firmware.available():
                        break
                    time.sleep(.03)
                offer = updates.inspect(controller, 'usb')
                self.assertFalse(offer['signed'])
                self.assertEqual(writes, [])
                updates.apply(server, offer['token'])
                controller.wait_for_firmware()
                self.assertEqual(writes, [('COM7', raw)])
            finally:
                server.shutdown()
                thread.join(3)
                server.server_close()
                controller.disconnect()


if __name__ == '__main__':
    unittest.main()
