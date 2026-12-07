"""Optional PTY integration against the actual firmware SerialConsole.

Run with LIGHT_FIRMWARE_ROOT pointing to a checkout with test/native/mock.
No ESP, device node, broker or pyserial dependency is required.
"""
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import unittest

from pc_app.case_layout import DEFAULT_POSITIONS, default_group
from pc_app.light import layout as portable
from pc_app.light.server import create_server
from pc_app.light.transport import LightSerial, RequestError
from pc_app.tests.test_light_layout import MetadataWire, saved_record
from pc_app.tests.test_light_openrgb import openrgb_packet


DRIVER = r'''
#include <cassert>
#include <fstream>
#include <iostream>
#include <iterator>
#include <set>
#include "PinMapSettings.h"
#include "SerialConsole.h"

int main(int argc, char** argv) {
    assert(argc == 2);
    FanController fans;
    ArgbController leds;
    assert(fans.begin() && leds.begin());
    CoolingController cooling(fans, Serial);
    assert(cooling.begin());
    NetworkRgbBridge wifi(leds);
    SerialConsole console(Serial, fans, leds, cooling, &wifi);
    console.begin();
    Serial.out.clear();
    std::ifstream input(argv[1], std::ios::binary);
    const std::string seed((std::istreambuf_iterator<char>(input)), {});
    assert(seed.size() > 96 && seed.size() <= PortableMetadata::Capacity);
    auto* bytes = reinterpret_cast<const uint8_t*>(seed.data());
    const auto checksum = PortableMetadata::crc32(bytes, seed.size());
    auto& metadata = console.metadata();
    assert(metadata.start(0, seed.size(), checksum, millis(), PortableMetadata::Owner::Web));
    for (size_t i = 0; i < seed.size(); i += 96) {
        assert(metadata.append(checksum, i, bytes + i, std::min<size_t>(96, seed.size() - i),
                               millis(), PortableMetadata::Owner::Web));
    }
    assert(metadata.commit(checksum, millis(), PortableMetadata::Owner::Web));
    unsigned initial[8];
    for (unsigned ch = 0; ch < 8; ++ch) initial[ch] = fans.getPercent(ch);
    const std::set<std::string> allowed = {"PING", "ARGBSTATE?", "VERSION?", "LEDS", "META?", "META", "FX?", "FX",
        "FXGROUP?", "FXGROUP", "LEDCAL", "IDENTIFY", "STRIPCFG?", "ARGBSTATUS", "STRIP", "REVERSE", "BRIGHT", "WIFI"};
    unsigned begins = 0;
    for (int head; (head = std::cin.peek()) != EOF;) {
        if (head == 0xa5) {
            char header[5];
            assert(std::cin.read(header, sizeof(header)));
            assert(static_cast<uint8_t>(header[1]) == 0x5a && header[2] == 3);
            const auto count = static_cast<uint8_t>(header[3]) | (static_cast<uint8_t>(header[4]) << 8);
            assert(count == leds.pixelCount(2) && count >= 2 && count <= 170);
            std::string packet(header, sizeof(header));
            packet.resize(7 + count * 3);
            assert(std::cin.read(&packet[5], 2 + count * 3));
            Serial.send(packet);
            console.poll();
            assert(Serial.out.empty());
            assert(leds.getMode(2) == ArgbController::Mode::External);
            for (uint32_t delta = 6; delta <= 6 * 8; delta += 6) leds.update(millis() + delta);
            const auto& pixels = Adafruit_NeoPixel::shown(pinmap::argbPin(2));
            assert(pixels[0] == 0x010203 && pixels[1] == 0x020304 && pixels[2] == 0);
            for (unsigned ch = 0; ch < 8; ++ch) assert(fans.getPercent(ch) == initial[ch]);
            continue;
        }
        std::string line;
        if (!std::getline(std::cin, line)) break;
        assert(allowed.count(line.substr(0, line.find(' '))) && !line.empty());
        if (line.rfind("WIFI", 0) == 0) assert(line == "WIFI CONFIG?");
        if (line.rfind("META ", 0) == 0) {
            const auto verb = line.substr(5, line.find(' ', 5) - 5);
            assert(verb == "READ" || verb == "BEGIN" || verb == "CHUNK" || verb == "COMMIT");
        }
        const bool competingWeb = line.rfind("META BEGIN ", 0) == 0 && ++begins == 2;
        if (competingWeb) assert(metadata.start(metadata.crc(), seed.size(), checksum, millis(), PortableMetadata::Owner::Web));
        Serial.send(line + '\n');
        console.poll();
        if (competingWeb) metadata.cancelOwner(PortableMetadata::Owner::Web);
        for (unsigned ch = 0; ch < 8; ++ch) assert(fans.getPercent(ch) == initial[ch]);
        std::cout << Serial.out << std::flush;
        Serial.out.clear();
    }
}
'''


class PtyStream:
    def __init__(self, fd):
        self.fd = fd
        self.buffer = bytearray()
        self.commands = []

    def reset_input_buffer(self):
        import termios
        termios.tcflush(self.fd, termios.TCIFLUSH)

    def write(self, payload):
        self.commands.append(payload if payload.startswith(b'\xa5\x5a') else payload.decode('ascii').strip())
        return os.write(self.fd, payload)

    def read_until(self, size):
        import select
        while b'\n' not in self.buffer and len(self.buffer) < size:
            if not select.select([self.fd], [], [], .05)[0]:
                break
            chunk = os.read(self.fd, size - len(self.buffer))
            if not chunk:
                break
            self.buffer.extend(chunk)
        end = self.buffer.find(b'\n') + 1 or len(self.buffer)
        result = bytes(self.buffer[:end])
        del self.buffer[:end]
        return result

    def close(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


@unittest.skipUnless(os.name == 'posix' and os.environ.get('LIGHT_FIRMWARE_ROOT'),
                     'set LIGHT_FIRMWARE_ROOT for native firmware PTY coverage')
class FirmwarePtyTest(unittest.TestCase):
    def test_light_metadata_and_lighting_through_firmware_console(self):
        import pty
        import tty

        firmware = Path(os.environ['LIGHT_FIRMWARE_ROOT']).resolve()
        with tempfile.TemporaryDirectory(prefix='light-pty-') as tmp:
            build = Path(tmp)
            mock = build / 'mock'
            shutil.copytree(firmware / 'test/native/mock', mock)
            # The legacy host mock prints char as an integer via unary +. Real
            # Arduino prints commas and delimiters literally. Correct only the copy.
            header = mock / 'Arduino.h'
            source = header.read_text()
            if 'void print(char ' not in source:
                marker = '    void print(const char* s)'
                self.assertIn(marker, source)
                header.write_text(source.replace(marker, '    void print(char c) { emit(std::string(1,c)); }\n' + marker))
            driver = build / 'bridge.cpp'
            driver.write_text(DRIVER)
            exe = build / 'bridge'
            units = ['FanController', 'ArgbController', 'CoolingController', 'NetworkRgbBridge',
                     'MqttBridge', 'PcPowerController', 'HardwareTemperature', 'SerialConsole']
            subprocess.run(['g++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-I' + str(mock),
                            '-I' + str(firmware / 'include'), str(mock / 'Arduino.cpp'),
                            *(str(firmware / 'src' / (unit + '.cpp')) for unit in units),
                            str(driver), '-o', str(exe)], check=True, timeout=45)
            base = saved_record()
            store = build / 'metadata.bin'
            store.write_bytes(MetadataWire.encode(base))
            master, slave = pty.openpty()
            tty.setraw(slave)
            wire = PtyStream(slave)
            serial = LightSerial(lambda: [{'device': os.ttyname(slave)}], lambda _: wire)
            with subprocess.Popen([str(exe), str(store)], stdin=master, stdout=master, stderr=subprocess.PIPE) as proc:
                os.close(master)
                try:
                    serial.connect(os.ttyname(slave))
                    self.assertEqual(wire.commands, ['PING', 'ARGBSTATE?'])
                    old = serial.layout()
                    self.assertEqual(old['layout']['argb_names'][2], 'Strip')
                    saved = serial.save_layout(old['revision'], {'argb_mask': 42})
                    self.assertEqual(saved['layout']['argb_mask'], 42)
                    self.assertEqual(serial.layout(), saved)
                    with self.assertRaisesRegex(RequestError, 'changed'):
                        serial.save_layout(old['revision'], {'argb_mask': 43})
                    with self.assertRaisesRegex(RequestError, 'conflict'):
                        serial.save_layout(saved['revision'], {'argb_mask': 43})
                    base['settings']['installedArgbMaskV1'] = '42'
                    self.assertEqual(portable.decode(portable.read_snapshot(serial)), base)
                    group = {**default_group(), 'channels': [2, 1], 'layout': 12}
                    result = serial.lighting('group_set', dict(slot=3, group=group, positions=[list(p) for p in DEFAULT_POSITIONS]))
                    self.assertEqual(result['active_mask'], 3)
                    self.assertEqual(result['group']['channels'], [2, 1])
                    self.assertTrue(serial.lighting('group_save', {'slot': 3, 'boot': True})['group']['boot'])
                    self.assertEqual(serial.lighting('group_stop', {'slot': 3})['active_mask'], 0)
                    self.assertEqual(serial.lighting('group_start', {'slot': 3})['active_mask'], 3)
                    scene = dict(channel='all', mode=25, primary=[1, 2, 3], secondary=[4, 5, 6], speed=5,
                                 brightness=81, direction=1)
                    effects = serial.lighting('effect', scene)['effects']
                    self.assertEqual([row['channel'] for row in effects], list(range(1, 9)))
                    self.assertTrue(all(row['active'] and row['mode'] == 25 for row in effects))
                    config = serial.lighting('channel_get', {'channel': 1})
                    configured = serial.lighting('channel_set', dict(channel=1, count=37, reverse=True, brightness=44))
                    self.assertEqual(configured, dict(channel=1, count=37, reverse=True, brightness=44,
                                                      budget_ma=config['budget_ma']))
                    self.assertTrue(serial.lighting('identify', {'channel': 1})['acknowledged'])
                    self.assertTrue(serial.lighting('calibration', {'channel': 1, 'enabled': True})['acknowledged'])
                    self.assertTrue(serial.lighting('calibration', {'channel': 1, 'enabled': False})['acknowledged'])
                    self.assertEqual(serial.lighting('network', {}), dict(enabled=False, connected=False, ip=None))
                    with create_server(serial, port=0, openrgb_port=0) as server, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                        bridge = server.openrgb
                        assert bridge is not None
                        sender.sendto(openrgb_packet(3, bytes.fromhex('010203020304')), bridge.address)
                        server.service_actions()
                        state = serial.state()
                finally:
                    serial.disconnect()
                    wire.close()
                    _, error = proc.communicate(timeout=5)
                self.assertEqual(proc.returncode, 0, error.decode())
                self.assertEqual(state['channels'][2]['effect'], 'external', state['error'])
