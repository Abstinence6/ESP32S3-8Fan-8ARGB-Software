"""Explicit first portable-layout saves on the shipped USB and paired-LAN UI."""
from copy import deepcopy
from hashlib import sha256
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import expect

from pc_app.tests import test_light_browser as fixture
from pc_app.tests import test_light_managed_browser as managed_fixture


EMPTY_REVISION = sha256(b'').hexdigest()
SAVED_REVISION = sha256(b'confirmed portable layout').hexdigest()
LAYOUT_FIELDS = {'geometry', 'positions', 'sizes', 'groups', 'group_names', 'argb_mask', 'argb_names'}


def record(layout, *, empty=True, revision=None):
    return dict(supported=True, writable=True, empty=empty,
                revision=revision or (EMPTY_REVISION if empty else SAVED_REVISION),
                layout=deepcopy(layout), reason=None)


class EmptyLayoutBrowserTest(unittest.TestCase):
    setUpClass = classmethod(fixture.LightBrowserSmoke.setUpClass.__func__)
    respond_to_wifi = fixture.LightBrowserSmoke.respond_to_wifi
    respond_to_post = fixture.LightBrowserSmoke.respond_to_post
    open_geometry = fixture.LightBrowserSmoke.open_geometry
    use_lan = managed_fixture.ManagedBrowserTest.use_lan

    def setUp(self):
        fixture.LightBrowserSmoke.setUp(self)
        self.layout_record = None
        self.layout_reads = []
        self.layout_writes = []
        self.held_reads = []
        self.save_response = 'confirmed'
        self.omit_saved_empty = False

    def route(self, route):
        request = route.request
        path = urlsplit(request.url).path
        if path == '/api/layout':
            if request.method == 'GET':
                self.layout_reads.append(request.headers)
                if self.layout_record is None:
                    self.held_reads.append(route)
                else:
                    route.fulfill(json=self.layout_record)
                return
            body = request.post_data_json
            self.layout_writes.append((deepcopy(body), request.headers))
            if body['revision'] != self.layout_record['revision']:
                route.fulfill(status=409, json={'error': 'ESP layout changed; reload before saving.'})
                return
            layout = deepcopy(self.layout_record['layout'])
            for key, value in body['layout'].items():
                if key != 'geometry':
                    layout[key] = deepcopy(value)
                else:
                    for field, rows in value.items():
                        if field == 'fans':
                            layout['geometry'][field] = [dict(old, **new)
                                for old, new in zip(layout['geometry']['fans'], rows)]
                        else:
                            layout['geometry'][field] = deepcopy(rows)
            self.layout_record = record(layout, empty=False)
            if self.omit_saved_empty:
                self.layout_record.pop('empty')
            response = deepcopy(self.layout_record)
            if self.save_response == 'still-empty':
                response.update(empty=True, revision=EMPTY_REVISION)
            elif self.save_response == 'wrong-layout':
                response['layout']['positions'][0][2] = (response['layout']['positions'][0][2] + 1) % 360
            elif self.save_response == 'empty-revision':
                response['revision'] = EMPTY_REVISION
            route.fulfill(json=response)
            return
        if request.method == 'POST' and path == '/api/lan/lighting':
            body = request.post_data_json
            if body['action'] == 'channel_get':
                route.fulfill(json=dict(ok=True, result=dict(channel=body['value']['channel'], count=30,
                    reverse=False, brightness=64, budget_ma=2000)))
            else:
                route.fulfill(status=409, json={'error': 'Unavailable fixture readback.'})
            return
        return fixture.LightBrowserSmoke.route(self, route)

    def open_waiting_for_layout(self):
        with self.page.expect_request('**/api/layout'):
            self.page.goto(fixture.ORIGIN)
        draft = self.page.evaluate('structuredClone(draft)')
        self.assertEqual(len(self.held_reads), 1)
        return draft

    def reply_to_layout(self, value):
        self.layout_record = deepcopy(value)
        held, self.held_reads = self.held_reads, []
        for route in held:
            route.fulfill(json=value)

    def assert_creation_ready(self):
        expect(self.page.locator('#case-save-esp')).to_be_enabled()
        expect(self.page.locator('#case-use-esp')).to_be_hidden()
        expect(self.page.locator('#case-source')).to_contain_text('Макет ще не збережений у контролері')

    def assert_complete_projection(self, body, draft):
        self.assertEqual(set(body), {'revision', 'layout'})
        self.assertEqual(body['revision'], EMPTY_REVISION)
        self.assertEqual(set(body['layout']), LAYOUT_FIELDS)
        for field in LAYOUT_FIELDS - {'geometry'}:
            self.assertEqual(body['layout'][field], draft[field])
        geometry = body['layout']['geometry']
        self.assertEqual(set(geometry), {'dimensions', 'fans', 'strips'})
        self.assertEqual(geometry['dimensions'], draft['geometry']['dimensions'])
        self.assertEqual(geometry['strips'], draft['geometry']['strips'])
        self.assertEqual(len(geometry['fans']), 8)
        for sent, local in zip(geometry['fans'], draft['geometry']['fans']):
            self.assertEqual(set(sent), {'plane', 'xyz', 'rotation'})
            self.assertEqual(sent, {key: local[key] for key in sent})

    def test_unchanged_default_layout_is_created_only_after_explicit_usb_save(self):
        draft = self.open_waiting_for_layout()
        expect(self.page.locator('#case-save-esp')).to_be_disabled()
        self.reply_to_layout(record(draft))
        self.assert_creation_ready()
        self.page.wait_for_timeout(250)
        self.assertEqual(self.layout_writes, [])
        self.page.locator('#case-save-esp').click()
        expect(self.page.locator('#case-source')).to_have_text('Збережено')
        expect(self.page.locator('#case-save-esp')).to_be_disabled()
        self.assertEqual(len(self.layout_writes), 1)
        body, headers = self.layout_writes[0]
        self.assert_complete_projection(body, draft)
        self.assertEqual(headers['x-light-usb-session'], fixture.USB_SESSION)
        self.assertNotIn('x-light-lan-session', headers)
        self.assertEqual(self.page.evaluate('draft'), draft)
        self.assertEqual(self.page_errors, [])

    def test_empty_server_template_does_not_replace_untouched_local_default(self):
        draft = self.open_waiting_for_layout()
        template = deepcopy(draft)
        template['geometry']['dimensions'] = [450, 210, 450]
        template['positions'][0][2] = 10
        self.reply_to_layout(record(template))
        self.assert_creation_ready()
        self.assertEqual(self.page.evaluate('draft'), draft)
        self.assertEqual(self.layout_writes, [])
        self.assertEqual(self.page_errors, [])

    def save_customized_draft(self, *, lan=False):
        if lan:
            self.use_lan()
        template = self.open_waiting_for_layout()
        self.page.evaluate('''() => editCase(() => {
          draft.positions[0][2]=177; draft.argb_names[0]='Передня зона'; draft.argb_mask=5;
          draft.geometry.dimensions=[410,220,350]; draft.group_names[0]='Контур';
          draft.groups[0]={...groupDefaults(),channels:[1,3],layout:27};
        })''')
        self.reply_to_layout(record(template))
        self.assert_creation_ready()
        self.page.wait_for_function('!autoReading && !reading')
        self.page.evaluate('''() => editCase(() => {
          draft.geometry.fans[0].airflow='in';
          draft.geometry.fans[0].led_counts={ring:9,hub:3};
          draft.geometry.fans[1].led_layout='ring';
          draft.geometry.components={gpu:[1,2,3]};
        })''')
        draft = self.page.evaluate('structuredClone(draft)')
        self.assertEqual(self.layout_writes, [])
        self.page.locator('#case-save-esp').click()
        expect(self.page.locator('#case-source')).to_have_text('Збережено')
        self.assertEqual(len(self.layout_writes), 1)
        body, headers = self.layout_writes[0]
        self.assert_complete_projection(body, draft)
        self.assertEqual(headers['x-light-lan-session' if lan else 'x-light-usb-session'],
                         managed_fixture.LAN_SESSION if lan else fixture.USB_SESSION)
        self.assertNotIn('x-light-usb-session' if lan else 'x-light-lan-session', headers)
        self.assertEqual(self.page.evaluate('draft'), draft)
        self.assertEqual(self.page.evaluate('draft.geometry.fans[0].airflow'), 'in')
        self.assertEqual(self.page_errors, [])

    def test_customized_first_save_preserves_local_only_fields_over_usb(self):
        self.save_customized_draft()

    def test_customized_first_save_uses_current_paired_lan_session(self):
        self.save_customized_draft(lan=True)

    def test_another_writer_conflicts_without_replay_or_replacing_the_draft(self):
        template = self.open_waiting_for_layout()
        self.reply_to_layout(record(template))
        self.assert_creation_ready()
        self.page.evaluate("editCase(() => { draft.positions[0][2]=177; draft.argb_names[0]='Мій макет'; })")
        draft = self.page.evaluate('structuredClone(draft)')
        other = deepcopy(template)
        other['argb_names'][0] = 'Інший запис'
        self.layout_record = record(other, empty=False, revision='b' * 64)
        self.page.locator('#case-save-esp').click()
        expect(self.page.locator('#error')).to_contain_text('ESP layout changed')
        expect(self.page.locator('#case-use-esp')).to_be_visible()
        expect(self.page.locator('#case-save-esp')).to_be_disabled()
        self.page.wait_for_timeout(250)
        self.assertEqual(len(self.layout_writes), 1)
        self.assertEqual(self.layout_record['layout'], other)
        self.assertEqual(self.page.evaluate('draft'), draft)
        self.assertEqual(self.page_errors, [])

    def test_empty_or_mismatching_confirmation_never_reports_saved_or_replays(self):
        template = self.open_waiting_for_layout()
        self.reply_to_layout(record(template))
        for mode in ('still-empty', 'wrong-layout', 'empty-revision'):
            with self.subTest(mode=mode):
                self.save_response = mode
                if self.layout_writes:
                    self.layout_record = record(template)
                    self.page.reload()
                self.assert_creation_ready()
                draft = self.page.evaluate('structuredClone(draft)')
                count = len(self.layout_writes)
                self.page.locator('#case-save-esp').click()
                expect(self.page.locator('#error')).to_contain_text('не підтвердив')
                expect(self.page.locator('#case-source')).not_to_have_text('Збережено')
                self.page.wait_for_timeout(250)
                self.assertEqual(len(self.layout_writes), count + 1)
                self.assertEqual(self.page.evaluate('draft'), draft)
        self.assertEqual(self.page_errors, [])

    def test_existing_snapshot_keeps_diff_saves_and_accepts_legacy_response_shape(self):
        template = self.open_waiting_for_layout()
        saved = record(template, empty=False, revision='a' * 64)
        saved.pop('empty')
        self.omit_saved_empty = True
        self.reply_to_layout(saved)
        self.page.wait_for_function('espLayout?.revision === "a".repeat(64)')
        expect(self.page.locator('#case-save-esp')).to_be_disabled()
        self.assertEqual(self.layout_writes, [])
        self.open_geometry()
        self.page.get_by_label('Поворот LED, градуси', exact=True).fill('177')
        self.page.get_by_label('Поворот LED, градуси', exact=True).press('Tab')
        self.page.locator('#case-save-esp').click()
        expect(self.page.locator('#case-source')).to_have_text('Збережено')
        self.assertEqual(len(self.layout_writes), 1)
        self.assertEqual(self.layout_writes[0][0], {'revision': 'a' * 64, 'layout': {'positions': [
            [*template['positions'][0][:2], 177], *template['positions'][1:]]}})
        self.assertEqual(self.page_errors, [])

    def test_unsupported_corrupt_and_invalid_empty_storage_never_enable_creation(self):
        template = self.open_waiting_for_layout()
        cases = [dict(supported=False, writable=False, revision=None, layout=None, reason='Немає сховища.'),
                 dict(supported=True, writable=False, revision=None, layout=None, reason='Пошкоджений запис.'),
                 {**record(template), 'revision': 'a' * 64},
                 {**record(template), 'writable': 'true'},
                 {**record(template), 'empty': 'true'},
                 {**record(template), 'layout': {}}]
        for index, value in enumerate(cases):
            with self.subTest(index=index):
                if index:
                    self.layout_record = value
                    self.page.reload()
                else:
                    self.reply_to_layout(value)
                self.page.wait_for_function('readbacks.has("layout") && !readbacks.get("layout").pending')
                expect(self.page.locator('#case-save-esp')).to_be_disabled()
                expect(self.page.locator('#case-use-esp')).to_be_hidden()
                self.assertEqual(self.page.evaluate('draft'), template)
                self.assertEqual(self.layout_writes, [])
        self.assertEqual(self.page_errors, [])

    def test_late_empty_read_from_previous_session_cannot_arm_creation(self):
        template = self.open_waiting_for_layout()
        previous = self.held_reads.pop()
        self.layout_record = dict(supported=False, writable=False, revision=None, layout=None,
                                  reason='Новий контролер не має сховища.')
        self.state['session'] = '3' * 32
        self.page.evaluate('async () => { await readState(); render(); }')
        previous.fulfill(json=record(template))
        expect(self.page.locator('#case-source')).to_have_text('Новий контролер не має сховища.')
        expect(self.page.locator('#case-save-esp')).to_be_disabled()
        self.assertIsNone(self.page.evaluate('espLayout'))
        self.assertIsNone(self.page.evaluate('layoutReadyRevision'))
        self.assertEqual(self.layout_writes, [])
        self.assertEqual(self.page_errors, [])

    def test_session_switch_while_save_waits_for_reads_sends_no_seed_to_new_device(self):
        template = self.open_waiting_for_layout()
        self.reply_to_layout(record(template))
        self.assert_creation_ready()
        self.page.wait_for_function('!autoReading && !reading')
        self.page.evaluate('() => { reading = new Promise(resolve => { window.releaseLayoutRead = resolve; }); }')
        self.page.locator('#case-save-esp').click()
        self.state['session'] = '3' * 32
        self.page.evaluate('async () => { await readState(); window.releaseLayoutRead(); reading=null; }')
        expect(self.page.locator('#error')).to_contain_text('Ціль дії більше недоступна')
        self.page.wait_for_function('!busy')
        self.assertEqual(self.layout_writes, [])
        self.assertEqual(self.page.evaluate('draft'), template)
        self.assertEqual(self.page_errors, [])
