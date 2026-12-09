"""Production C++ XYZ parity and the real browser-to-C6 virtual serial path."""
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import Thread
import unittest

from pc_app.tests import test_light_c6_pty as pty_fixture
from pc_app.light.transport import RequestError

FIRMWARE = os.getenv('LIGHT_C6_FIRMWARE_ROOT')
STATIC = Path(__file__).resolve().parents[1] / 'light' / 'static'


@unittest.skipUnless(FIRMWARE and shutil.which('g++') and shutil.which('node'), 'Set LIGHT_C6_FIRMWARE_ROOT with g++ and Node for native XYZ parity')
class NativeSpatialMathTest(unittest.TestCase):
    def test_cpp_physical_points_and_all_eight_fields_match_shipped_javascript(self):
        source = r'''
#include "ArgbEffects.h"
#include <iostream>
#include <iomanip>
int main() {
  using namespace argbeffects;
  const uint16_t box[3]={391,205,325};
  std::cout << std::setprecision(10);
  for(int kind: {1,2}) for(int rotation: {0,90,359}) for(int reverse: {0,1})
  for(int tick: {0,127,256,791}) for(int direction: {0,1}) {
    SpatialGeometry geometry{}; geometry.kind=kind;geometry.size=120;
    geometry.center[0]=199;geometry.center[1]=99;geometry.center[2]=181;
    geometry.u[0]=707;geometry.u[2]=707;geometry.v[1]=-1000;
    FanGeometry fan{};fan.ring=9;fan.hub=4;
    const uint16_t count=kind==1?13:7;
    for(uint16_t led: {uint16_t(0),uint16_t(count/2),uint16_t(count-1)}) {
      float point[3];if(!spatialPoint3D(geometry,fan,count,led,rotation,reverse,point))return 2;
      const float phase=(direction?-6.28318530718f:6.28318530718f)*tick/1024.0f;
      std::cout << kind << ' ' << rotation << ' ' << reverse << ' ' << tick << ' ' << direction << ' ' << led;
      for(float number:point)std::cout << ' ' << number;
      for(uint8_t layout=25;layout<=32;++layout)std::cout << ' ' << spatialIndex3D(layout,point,box,cosf(phase),sinf(phase));
      std::cout << '\n';
    }
  }
}
'''
        with tempfile.TemporaryDirectory(prefix='light-xyz-parity-') as folder:
            path, binary = Path(folder) / 'xyz.cpp', Path(folder) / 'xyz'
            path.write_text(source)
            subprocess.run(['g++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-DFANARGB_LIGHT_C6=1',
                            '-I' + str(Path(FIRMWARE) / 'include'), str(path), '-o', str(binary)], check=True, timeout=45)
            output = subprocess.check_output([str(binary)], text=True, timeout=10)
        cases = [[float(value) for value in line.split()] for line in output.splitlines()]
        self.assertEqual(len(cases), 288)
        script = r'''
const fs=require('fs'),vm=require('vm');const context=vm.createContext({window:{}});
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),context);const api=context.window.LightSpatial3D;
const cases=JSON.parse(fs.readFileSync(0,'utf8'));
console.log(JSON.stringify(cases.map(entry=>{
  const [kind,rotation,reverse,tick,direction,led]=entry;
  const row={channel:1,kind:kind===1?'FAN':'STRIP',center:[199,99,181],u:[707,0,707],v:[0,-1000,0],size:120};
  const p=api.point(row,{ring:9,hub:4},kind===1?13:7,led,rotation,!!reverse);
  const phase=(direction?-2:2)*Math.PI*tick/1024;
  return [...p,...Array.from({length:8},(_,i)=>api.index(25+i,p,[391,205,325],Math.cos(phase),Math.sin(phase)))];
})));
'''
        result = subprocess.run(['node', '-e', script, str(STATIC / 'spatial3d.js')], input=json.dumps(cases),
                                capture_output=True, text=True, timeout=15, check=True)
        actual = json.loads(result.stdout)
        for case, values in zip(cases, actual):
            with self.subTest(inputs=case[:6]):
                for native, javascript in zip(case[6:9], values[:3]):
                    self.assertAlmostEqual(native, javascript, delta=.00015)
                for native, javascript in zip(case[9:], values[3:]):
                    self.assertLessEqual(abs(native - javascript), 1)  # C++ uses single precision.


@unittest.skipUnless(os.name == 'posix' and FIRMWARE, 'Set LIGHT_C6_FIRMWARE_ROOT for production C6 browser/PTY XYZ checks')
class NativeSpatialUsbTest(unittest.TestCase):
    controller = pty_fixture.C6PtyTest.controller

    def test_atomic_usb_command_crosses_poll_budget_and_reads_back_through_finite_cdc_queue(self):
        from serial import Serial

        writes = []
        class ChunkedConsoleSerial(Serial):
            def write(self, payload):
                transmitted = payload
                if payload.startswith(b'SPATIAL3D APPLY '):
                    # Legal whitespace makes the command span more than one
                    # firmware 512-byte polling budget without changing values.
                    transmitted = payload.rstrip(b'\n').ljust(600, b' ') + b'\n'
                    writes.append(transmitted)
                count = super().write(transmitted)
                return len(payload) if count == len(transmitted) else 0

        with self.controller(ChunkedConsoleSerial, '--finite-cdc') as (controller, port):
            controller.connect(port)
            # The portable native driver has no ESP boot partition or ELF
            # identity. Its normal browser identity read must remain usable
            # without advertising a health capability it cannot substantiate.
            identity = controller.firmware_version()
            self.assertEqual(identity['target'], 'ESP32C6_LIGHT')
            self.assertNotIn('boot_health', identity)
            self.assertTrue(controller.state()['connected'])
            session = controller.state()['session']
            before = controller.lighting('spatial_read', {}, session=session)
            self.assertEqual(before['version'], 2)
            value = dict(revision=before['revision'], box=[391, 205, 325], channels=[
                dict(channel=1, kind='FAN', center=[199, 99, 181], u=[1000, 0, 0], v=[0, -1000, 0], size=120),
                dict(channel=2, kind='STRIP', center=[200, 100, 180], u=[0, 0, 1000], v=[0, -1000, 0], size=160)])
            actual = controller.lighting('spatial_set', value, session=session)
            self.assertEqual(actual['box'], value['box'])
            self.assertEqual(actual['channels'][:2], value['channels'])
            self.assertEqual(actual['channels'][2:], before['channels'][2:])
            self.assertNotEqual(actual['revision'], before['revision'])
            self.assertEqual(actual['mask'], 3)
            self.assertEqual(len(writes), 1)
            self.assertEqual(len(writes[0]), 601)
            self.assertEqual(len(writes[0].split()), 94)
            with self.assertRaisesRegex(RequestError, 'changed since'):
                controller.lighting('spatial_set', value, session=session)
            self.assertEqual(len(writes), 1)
            self.assertEqual(controller.lighting('spatial_read', {}, session=session), actual)


@unittest.skipUnless(os.name == 'posix' and FIRMWARE, 'Set LIGHT_C6_FIRMWARE_ROOT for production C6 browser/PTY XYZ checks')
class NativeSpatialBrowserTest(unittest.TestCase):
    controller = pty_fixture.C6PtyTest.controller

    def test_real_browser_commits_box_and_all_members_once_before_starting_xyz_group(self):
        from serial import Serial
        from playwright.sync_api import expect, sync_playwright
        from pc_app.light.server import create_server

        commands, errors = [], []
        class ObservedSerial(Serial):
            def write(self, payload):
                commands.append(payload.decode('ascii').strip())
                return super().write(payload)

        with self.controller(ObservedSerial) as (controller, port):
            controller.connect(port)
            with create_server(controller, port=0) as server:
                worker = Thread(target=server.serve_forever, kwargs={'poll_interval': .02})
                worker.start()
                try:
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch()
                        try:
                            page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                            page.on('pageerror', lambda error: errors.append(str(error)))
                            page.goto(server.origin)
                            page.wait_for_function('snapshot?.connected && channelAvailable(1) && channelAvailable(2)')
                            expected = page.evaluate('''() => {
                              draft.geometry.dimensions[0] += 10;
                              draft.geometry.strips[1] = {xyz:[200,100,180],size:[160,12,5],rotation:[0,90,0]};
                              caseGroup=0;draft.groups[0]={...groupDefaults(),channels:[1,2],layout:27};
                              renderCase();return spatialDraft([1,2]);
                            }''')
                            commands.clear()
                            page.locator('#case-group-apply').click()
                            expect(page.locator('#case-group-note')).to_contain_text('Застосовано', timeout=10000)
                            actual = page.evaluate('confirmedGroup.value.spatial3d')
                            self.assertEqual(actual['box'], expected['box'])
                            self.assertEqual(actual['channels'][:2], expected['channels'])
                            self.assertEqual(actual['mask'] & 3, 3)
                            writes = [command for command in commands if command.startswith(('SPATIAL3D APPLY ', 'SPATIAL3D BOX ', 'SPATIAL3D SET ', 'FXGROUP SET '))]
                            self.assertEqual(len(writes), 2, writes)
                            self.assertTrue(writes[0].startswith('SPATIAL3D APPLY '))
                            self.assertEqual(len(writes[0].split()), 94)
                            self.assertTrue(writes[1].startswith('FXGROUP SET 1 27 '))
                            self.assertEqual(commands[commands.index(writes[0]) + 1], 'SPATIAL3D SNAPSHOT')
                            self.assertEqual(actual['version'], 2)
                            self.assertIsInstance(actual['revision'], int)
                            self.assertEqual(errors, [])
                        finally:
                            browser.close()
                finally:
                    server.shutdown()
                    worker.join(5)
                    self.assertFalse(worker.is_alive())
