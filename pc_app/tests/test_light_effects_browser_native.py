"""Loopback HTTP + Chromium + pyserial into the production C6 console.

Run with LIGHT_C6_EFFECTS_ROOT pointing to the matching firmware tree.
Only the capture source, GPIO/NVS and NeoPixel are test doubles.
"""
import os
from threading import Thread
import time
import unittest
from unittest.mock import patch

from pc_app.light.lighting_inputs import LightingInputs
from pc_app.light.server import create_server
from pc_app.tests import test_light_c6_pty


@unittest.skipUnless(os.name == 'posix' and os.environ.get('LIGHT_C6_EFFECTS_ROOT'),
                     'set LIGHT_C6_EFFECTS_ROOT for the native effects test')
class C6EffectsBrowser(unittest.TestCase):
    def test_scene_save_and_opt_in_input_without_removed_budget_editor(self):
        from playwright.sync_api import expect, sync_playwright  # pyright: ignore[reportMissingImports]
        from serial import Serial

        commands = []
        replies = []

        class ObservedSerial(Serial):
            def write(self, data):
                commands.append(data.decode('ascii').strip())
                return super().write(data)

            def read_until(self, *args, **kwargs):
                result = super().read_until(*args, **kwargs)
                if result:
                    replies.append(result)
                return result

        class Capture:
            running = False
            error = ''
            starts = 0

            def start(self):
                self.starts += 1
                self.running = True

            def stop(self):
                self.running = False

            def read_latest(self):
                return (120, 30, 4, 90) if self.running else None

        readings = [dict(id='temp:nwinfo/cpu', name='Test CPU', unit='°C', value=55.3)]
        capture = Capture()
        with patch.dict(os.environ, LIGHT_C6_FIRMWARE_ROOT=os.environ['LIGHT_C6_EFFECTS_ROOT']), \
                test_light_c6_pty.C6PtyTest().controller(ObservedSerial, '--finite-cdc') as (wire, port), \
                create_server(controller=wire, port=0) as server, sync_playwright() as playwright:
            server.lighting_inputs = LightingInputs(lambda: readings, capture=capture)
            wire.connect(port)
            session = wire.state()['session']
            thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
            thread.start()
            try:
                browser = playwright.chromium.launch()
                page = browser.new_page(viewport={'width': 550, 'height': 900}, reduced_motion='reduce')
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(server.origin)
                expect(page.locator('#disconnect')).to_be_visible()
                select = page.locator('#case-effect')
                select.select_option('audio')
                expect(page.locator('#case-audio-controls')).to_be_visible()
                expect(page.locator('#case-reactive-controls')).not_to_be_visible()
                self.assertEqual(capture.starts, 0)
                self.assertFalse(any(c.startswith(('AUDIO ', 'RVAL ', 'FX SAVE', 'RGBBUDGET ')) for c in commands))
                page.locator('#case-apply-effect').click()
                try:
                    expect(page.locator('#case-effect-note')).to_contain_text('Немає сигналу')
                except AssertionError as exc:
                    self.fail(f"{page.locator('#error').text_content()}: {commands[-18:]!r}; {replies[-22:]!r}\n{exc}")
                page.locator('#case-scene-boot').check()
                with page.expect_response(lambda response: response.url.endswith('/api/lighting') and
                                          response.request.post_data_json.get('action') == 'audio_save') as audio_saved:
                    page.locator('#case-scene-save').click()
                self.assertEqual((audio_saved.value.json()['result']['saved'], audio_saved.value.json()['result']['boot']), (True, True))
                expect(page.locator('#case-effect-note')).to_contain_text('Немає сигналу')
                self.assertEqual(capture.starts, 0)
                page.locator('#case-audio-start').click()
                expect(page.locator('#case-audio-input-status')).to_contain_text('Звук підключено')
                deadline = time.monotonic() + 2
                while 'AUDIO 120 30 4 90' not in commands and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertIn('AUDIO 120 30 4 90', commands)
                page.locator('#case-audio-stop').click()
                expect(page.locator('#case-audio-input-status')).to_be_hidden()
                self.assertFalse(capture.running)
                select.select_option('sensors')
                expect(page.locator('#case-reactive-controls')).to_be_visible()
                self.assertEqual(page.evaluate('document.documentElement.scrollWidth'), 550)
                with page.expect_response(lambda response: response.url.endswith('/api/lighting/inputs') and
                                          response.request.post_data_json.get('action') == 'status') as refreshed:
                    page.locator('#case-reactive-refresh').click()
                self.assertEqual(refreshed.value.status, 200)
                expect(page.locator('#case-reactive-bind')).to_be_enabled()
                page.locator('#case-reactive-slot').select_option('3')
                page.locator('#case-reactive-source').select_option('temp:nwinfo/cpu')
                with page.expect_response(lambda response: response.url.endswith('/api/lighting/inputs') and
                                          response.request.post_data_json.get('action') == 'slot') as bound:
                    page.locator('#case-reactive-bind').click()
                self.assertEqual(bound.value.status, 200)
                self.assertEqual(bound.value.json()['result']['slots'][2], 'temp:nwinfo/cpu')
                # Binding is asynchronous; observe the actual transmitted sample
                # before asking the ESP to report whether that sample is fresh.
                deadline = time.monotonic() + 5
                while 'RVAL 3 553' not in commands and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertIn('RVAL 3 553', commands)
                with page.expect_response(lambda response: response.url.endswith('/api/lighting') and
                                          response.request.post_data_json.get('action') == 'reactive_set') as applied:
                    page.locator('#case-apply-effect').click()
                actual = applied.value.json()['result']
                self.assertTrue(actual['fresh'])
                self.assertEqual(actual['value'], 553)
                expect(page.locator('#case-effect-note')).not_to_contain_text('Немає сигналу')
                self.assertIn('RVAL 3 553', commands)
                readings.clear()
                page.wait_for_timeout(7400)
                page.locator('#case-scene-read').click()
                expect(page.locator('#case-effect-note')).to_contain_text('Немає сигналу')
                self.assertNotIn('RVAL 3 0', commands)
                select.select_option('native:1')
                page.locator('#case-scene-read').click()
                expect(page.locator('#case-scene-save')).to_be_enabled()
                page.locator('#case-scene-boot').check()
                with page.expect_response(lambda response: response.url.endswith('/api/lighting') and
                                          response.request.post_data_json.get('action') == 'effect_save') as saved:
                    page.locator('#case-scene-save').click()
                result = saved.value.json()['result']
                self.assertEqual((result['saved'], result['boot']), (True, True))
                expect(page.locator('#case-effect-note')).to_contain_text('Збережено')
                self.assertIn('FX SAVE 1 1', commands)
                self.assertNotIn('FX SAVE', commands)
                page.locator('[data-pane="lighting-channels"]').click()
                expect(page.locator('#channel-budget-form')).to_have_count(0)
                self.assertFalse(any(command.startswith('RGBBUDGET ') for command in commands))
                self.assertEqual(wire.state()['session'], session)
                self.assertEqual(errors, [])
                self.assertFalse(any(c.startswith(('FAN ', 'PUMP ', 'TEMP ')) for c in commands))
                browser.close()
            finally:
                server.shutdown()
                thread.join(3)
