"""The actual browser geometry editor verifies persistence before group apply."""
from copy import deepcopy
import unittest
from urllib.parse import urlsplit

from pc_app.case_layout import default_group
from pc_app.light import spatial3d
from pc_app.tests import test_light_browser as browser_fixture
from pc_app.tests.test_light_spatial3d import empty
from playwright.sync_api import expect


class SpatialBrowserTest(unittest.TestCase):
    setUpClass = classmethod(browser_fixture.LightBrowserSmoke.setUpClass.__func__)
    respond_to_wifi = browser_fixture.LightBrowserSmoke.respond_to_wifi
    respond_to_post = browser_fixture.LightBrowserSmoke.respond_to_post
    assert_page_fits = browser_fixture.LightBrowserSmoke.assert_page_fits
    open_geometry = browser_fixture.LightBrowserSmoke.open_geometry

    def setUp(self):
        browser_fixture.LightBrowserSmoke.setUp(self)
        self.spatial = empty()
        self.group = dict(slot=1, group={key: value for key, value in default_group().items() if key != 'fade'},
                          active_mask=0, positions=[[None, None, 0] for _ in range(8)])
        self.spatial_actions, self.mismatch = [], False

    def route(self, route):
        request = route.request
        if urlsplit(request.url).path == '/api/lighting' and request.method == 'POST':
            payload = request.post_data_json
            action, value = payload['action'], payload['value']
            if action in ('spatial_read', 'spatial_set'):
                self.spatial_actions.append((action, deepcopy(value)))
                spatial3d.validate(action, value)
                if action == 'spatial_set' and value['revision'] != self.spatial.get('revision'):
                    route.fulfill(status=409, json={'error': 'XYZ changed since it was read. Read it again.'})
                    return
                if action == 'spatial_set' and not self.mismatch:
                    self.spatial['box'] = list(value['box'])
                    for row in value['channels']:
                        self.spatial['channels'][row['channel'] - 1] = deepcopy(row)
                        self.spatial['mask'] |= 1 << (row['channel'] - 1)
                    self.spatial['revision'] = 0x1020304
                route.fulfill(json={'ok': True, 'result': self.spatial})
                return
            if action in ('group_get', 'group_set'):
                self.spatial_actions.append((action, deepcopy(value)))
                if action == 'group_set':
                    self.group = dict(slot=value['slot'], group={key: item for key, item in value['group'].items() if key != 'fade'},
                                      positions=value['positions'], active_mask=sum(1 << (ch - 1) for ch in value['group']['channels']))
                    if value['group']['layout'] >= 25:
                        self.group['spatial3d'] = deepcopy(self.spatial)
                result = dict(self.group, slot=value['slot'])
                route.fulfill(json={'ok': True, 'result': result})
                return
        return browser_fixture.LightBrowserSmoke.route(self, route)

    def test_geometry_editing_is_local_until_explicit_upload_and_readback(self):
        self.page.goto(browser_fixture.ORIGIN)
        self.open_geometry()
        expect(self.page.locator('#case-spatial-write')).to_be_disabled()
        self.page.locator('#case-spatial-read').click()
        expect(self.page.locator('#case-spatial-values')).to_contain_text('NONE')
        self.page.locator('#case-spatial-write').click()
        expect(self.page.locator('#case-spatial-status')).to_have_text('XYZ зони підтверджено контролером.')
        self.assertEqual(self.spatial['mask'], 1)
        self.assertEqual(self.spatial['channels'][0]['kind'], 'FAN')
        self.assertEqual([action for action, _ in self.spatial_actions if action.startswith('spatial_')], ['spatial_read', 'spatial_set'])
        self.assertEqual(self.spatial_actions[-1][1]['revision'], empty()['revision'])
        self.assertEqual(self.page_errors, [])

    def test_legacy_geometry_is_readable_and_atomic_write_controls_explain_upgrade(self):
        self.spatial = empty(legacy=True)
        self.page.goto(browser_fixture.ORIGIN)
        self.open_geometry()
        self.page.locator('#case-spatial-read').click()
        expect(self.page.locator('#case-spatial-values')).to_contain_text('NONE')
        expect(self.page.locator('#case-spatial-status')).to_contain_text('Оновіть прошивку')
        expect(self.page.locator('#case-spatial-write')).to_be_disabled()
        self.page.evaluate('''() => { caseGroup=0; draft.groups[0]={...groupDefaults(),channels:[1],layout:27}; renderCase(); }''')
        expect(self.page.locator('#case-group-apply')).to_be_disabled()
        expect(self.page.locator('#case-group-note')).to_contain_text('Оновіть прошивку')
        self.assertFalse(any(action == 'spatial_set' for action, _ in self.spatial_actions))
        self.assertEqual(self.page_errors, [])

    def test_background_read_cannot_rebase_unsaved_geometry_after_another_writer(self):
        self.page.goto(browser_fixture.ORIGIN)
        self.open_geometry()
        self.page.locator('#case-spatial-read').click()
        expect(self.page.locator('#case-spatial-values')).to_contain_text('NONE')
        original = self.spatial['revision']
        self.spatial['revision'] = 9
        self.page.evaluate('(value) => { confirmSpatial(value); renderCase(); }', self.spatial)
        expect(self.page.locator('#case-spatial-status')).to_contain_text('у контролері змінилося')
        self.page.locator('#case-spatial-write').click()
        expect(self.page.locator('#error')).to_contain_text('changed since')
        self.assertEqual(self.spatial_actions[-1][1]['revision'], original)
        self.assertEqual(self.spatial['mask'], 0)
        self.page.locator('#case-spatial-read').click()
        expect(self.page.locator('#case-spatial-status')).to_contain_text('відрізняється від макета')
        self.page.locator('#case-spatial-write').click()
        expect(self.page.locator('#case-spatial-status')).to_have_text('XYZ зони підтверджено контролером.')
        self.assertEqual(self.spatial_actions[-1][1]['revision'], 9)
        self.assertEqual(self.page_errors, [])

    def prepare_group(self):
        self.page.goto(browser_fixture.ORIGIN)
        self.page.evaluate('''() => { caseGroup = 0; draft.groups[0] = {...groupDefaults(), channels:[1], layout:27}; renderCase(); }''')

    def test_xyz_group_uploads_geometry_then_verifies_full_group(self):
        self.prepare_group()
        self.page.locator('#case-group-apply').click()
        expect(self.page.locator('#case-group-note')).to_contain_text('Застосовано')
        writes = [(action, value) for action, value in self.spatial_actions if action in ('spatial_set', 'group_set')]
        self.assertEqual([action for action, _ in writes], ['spatial_set', 'group_set'])
        self.assertEqual(writes[0][1]['channels'][0]['channel'], 1)
        self.assertEqual(writes[1][1]['group']['layout'], 27)
        expect(self.page.locator('#case-group-save')).to_be_enabled()
        self.page.evaluate('editCase(() => { draft.geometry.dimensions[0] += 10; })')
        expect(self.page.locator('#case-group-save')).to_be_disabled()
        expect(self.page.locator('#case-group-note')).to_contain_text('XYZ відрізняється')
        self.assertEqual(self.page_errors, [])

    def test_snapshot_version_and_revision_are_validated_in_the_browser(self):
        self.page.goto(browser_fixture.ORIGIN)
        result = self.page.evaluate('''(value) => {
          const valid = window.LightSpatial3D.validReadback;
          return [valid(value), valid({...value,revision:0}), valid({...value,revision:0xffffffff}),
            valid({...value,revision:-1}), valid({...value,revision:0x100000000}),
            valid({...value,revision:true}), valid({...value,revision:1.5}), valid({...value,version:1})];
        }''', empty())
        self.assertEqual(result, [True, True, True, False, False, False, False, False])

    def test_geometry_mismatch_prevents_group_mutation(self):
        self.mismatch = True
        self.prepare_group()
        self.page.locator('#case-group-apply').click()
        expect(self.page.locator('#error')).to_contain_text('геометрію XYZ')
        self.assertEqual([action for action, _ in self.spatial_actions if action.endswith('_set')], ['spatial_set'])
        self.assertEqual(self.page_errors, [])

    def test_all_eight_physical_fields_use_z_and_exact_led_geometry(self):
        self.page.goto(browser_fixture.ORIGIN)
        result = self.page.evaluate('''() => {
          const api = window.LightSpatial3D;
          const row = {channel:1,kind:'FAN',center:[200,100,150],u:[1000,0,0],v:[0,0,-1000],size:120};
          const outer = api.point(row,{ring:4,hub:4},8,0,0,false), inner = api.point(row,{ring:4,hub:4},8,4,0,false);
          const fields = Array.from({length:8},(_,i) => api.index(25+i,outer,[400,200,300],Math.SQRT1_2,Math.SQRT1_2));
          const low = api.index(27,[200,100,20],[400,200,300]), high = api.index(27,[200,100,280],[400,200,300]);
          const plan = {channel:1,kind:'STRIP',center:[200,100,150],u:[1000,0,0],v:[0,-1000,0],size:120};
          return {outer,inner,fields,low,high,ends:[api.point(plan,null,3,0),api.point(plan,null,3,2)],single:api.point(plan,null,1,0)};
        }''')
        self.assertAlmostEqual(result['outer'][2], 201.6)
        self.assertAlmostEqual(result['inner'][2], 160.8)
        self.assertEqual(result['ends'], [[140, 100, 150], [260, 100, 150]])
        self.assertEqual(result['single'], [200, 100, 150])
        self.assertTrue(all(type(value) is int and 0 <= value <= 255 for value in result['fields']))
        self.assertLess(result['low'], result['high'])
        self.assertEqual(self.page_errors, [])
