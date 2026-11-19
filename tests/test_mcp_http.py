import base64
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, PropertyMock, patch

from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.http_proxy import HttpFlow, HttpProxySnapshot
from gui.mcp_research import ResearchQueries, HTTP_BODY_LIMIT, MAX_PAGE_BYTES
from gui.store import GuiStore, InstanceRecord


class HttpQueryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.store = GuiStore(self.root)
        self.instance = InstanceRecord('test', 'Test', str(self.root / 'device.json'))
        self.store.upsert_instance(self.instance)
        self.backend = EmulatorBackend(self.root, self.store)
        self.runtime = RuntimeSnapshot(True, pid=10, config=self.instance.config, bootstrap='Ready', process_started_at=100)
        self.backend.runtime_snapshot = Mock(side_effect=lambda: self.runtime)
        self.flow = HttpFlow(
            id='flow-1', started=100.0, completed=100.5, method='POST', scheme='https', host='test.invalid',
            port=443, path='/submit', url='https://test.invalid/submit', http_version='HTTP/2', status=200, reason='OK',
            request_headers=(('Authorization', 'Bearer SECRET'), ('Cookie', 'token=SECRET'), ('Accept', 'application/json')),
            response_headers=(('Set-Cookie', 'session=SECRET'), ('Content-Type', 'application/json')),
            request_body=b'PRIVATE REQUEST BODY', response_body=b'{"answer":"PRIVATE RESPONSE BODY"}',
            request_size=20, response_size=34, request_truncated=False, response_truncated=False,
            client='10.0.2.15:1234', server='1.1.1.1:443', error='')
        self.snapshot = HttpProxySnapshot(True, '0.0.0.0', 8080, '10.0.2.2:8080', (self.flow,), 1, 20, 34,
                                          '/private/ca.pem', '/private/session/flows.mitm', True, '')
        self.backend.http_proxy_snapshot = Mock(return_value=self.snapshot)
        self.research = ResearchQueries(self.backend)

    def collect(self, action, **arguments):
        with self.backend.device_session(self.runtime):
            return self.research.collect(action, 'test', self.runtime, arguments)

    def listing(self):
        result, _ = self.collect('http-flows')
        return {'snapshot_id': result['snapshot_id'], 'flow_id': result['entries'][0]['flow_id']}

    def section(self, result, name):
        rows = []
        offset = 0
        while True:
            page = self.research.page(result['snapshot_id'], 'test', section=name, offset=offset, limit=100)
            self.assertLessEqual(len(json.dumps(page, ensure_ascii=False).encode()), MAX_PAGE_BYTES)
            rows.extend(page['entries'])
            if page['next_offset'] is None:
                return rows
            offset = page['next_offset']

    def test_flow_listing_has_metadata_but_no_headers_bodies_or_host_paths(self):
        result, update = self.collect('http-flows', query='test.invalid', view='HTTPS')
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['entries'][0]['duration_ms'], 500)
        self.assertNotIn('SECRET', json.dumps(result))
        self.assertNotIn('PRIVATE REQUEST BODY', json.dumps(result))
        self.assertNotIn('/private/', json.dumps(result))
        self.assertIsNone(update)
        self.backend.http_proxy_snapshot.assert_called_once_with(expected_runtime=self.runtime)
        record = self.research.record(result['snapshot_id'], 'test')
        self.assertEqual(record.flow_ids, frozenset({'flow-1'}))
        self.assertEqual(self.collect('http-flows', view='HTTP')[0]['total'], 0)

    def test_details_hide_sensitive_headers_and_omit_bodies_by_default(self):
        result, update = self.collect('http-flow', **self.listing())
        request = self.section(result, 'request_headers')
        self.assertEqual(request[0]['value'], '[redacted]')
        self.assertTrue(request[1]['redacted'])
        self.assertEqual(request[2]['value'], 'application/json')
        self.assertEqual(self.section(result, 'response_headers')[0]['value'], '[redacted]')
        self.assertEqual(self.section(result, 'request_body'), [])
        self.assertFalse(result['metadata']['request_body']['included'])
        self.assertIsNone(update)

    def test_bodies_and_sensitive_headers_require_explicit_opt_in(self):
        result, _ = self.collect('http-flow', **self.listing(), include_bodies=True, include_sensitive_headers=True)
        self.assertEqual(self.section(result, 'request_headers')[0]['value'], 'Bearer SECRET')
        self.assertEqual(''.join(row['text'] for row in self.section(result, 'request_body')), self.flow.request_body.decode())
        self.assertEqual(result['metadata']['response_body']['encoding'], 'utf-8')

    def test_binary_or_content_encoded_previews_are_base64_not_fake_text(self):
        for body, headers in [(b'\xff\x00\x89', ()), (b'compressed bytes', (('Content-Encoding', 'gzip'),))]:
            with self.subTest(headers=headers):
                self.backend.http_proxy_snapshot.return_value = replace(self.snapshot, flows=(
                    replace(self.flow, response_body=body, response_headers=headers),))
                result, _ = self.collect('http-flow', **self.listing(), include_bodies=True)
                text = ''.join(row['text'] for row in self.section(result, 'response_body'))
                self.assertEqual(result['metadata']['response_body']['encoding'], 'base64')
                self.assertEqual(base64.b64decode(text), body)

    def test_body_limit_and_provider_truncation_are_explicit(self):
        self.backend.http_proxy_snapshot.return_value = replace(self.snapshot, flows=(
            replace(self.flow, response_body=b'a' * (HTTP_BODY_LIMIT + 100), request_truncated=True),))
        result, _ = self.collect('http-flow', **self.listing(), include_bodies=True)
        body = result['metadata']['response_body']
        self.assertEqual(body['preview_bytes'], HTTP_BODY_LIMIT)
        self.assertTrue(body['preview_truncated'])
        self.assertTrue(result['metadata']['request_body']['provider_truncated'])
        self.assertEqual(sum(len(row['text']) for row in self.section(result, 'response_body')), HTTP_BODY_LIMIT)

    def test_headers_keep_duplicates_and_report_clipping(self):
        headers = (('Set-Cookie', 'a=SECRET'), ('set-cookie', 'b=SECRET')) + (('X-Long', 'a' * 1000),) * 260
        self.backend.http_proxy_snapshot.return_value = replace(self.snapshot, flows=(replace(self.flow, response_headers=headers),))
        result, _ = self.collect('http-flow', **self.listing())
        rows = self.section(result, 'response_headers')
        self.assertEqual(len(rows), 256)
        self.assertEqual(rows[0]['value'], rows[1]['value'])
        self.assertIn('value', rows[2]['truncated_fields'])
        self.assertEqual(result['metadata']['response_headers_omitted'], 6)

    def test_new_proxy_session_or_cleared_flow_invalidates_details(self):
        arguments = self.listing()
        self.backend.http_proxy_snapshot.return_value = replace(self.snapshot, session_path='/other/session/flows.mitm')
        with self.assertRaisesRegex(RuntimeError, 'session changed'):
            self.collect('http-flow', **arguments)
        self.backend.http_proxy_snapshot.return_value = replace(self.snapshot, flows=())
        with self.assertRaisesRegex(ValueError, 'cleared or evicted'):
            self.collect('http-flow', **arguments)

    def test_unlisted_flow_or_wrong_snapshot_kind_cannot_be_read(self):
        arguments = self.listing()
        with self.assertRaises(ValueError):
            self.collect('http-flow', **{**arguments, 'flow_id': 'other'})
        record = self.research._records[arguments['snapshot_id']]
        self.research._records[arguments['snapshot_id']] = replace(record, kind='files')
        with self.assertRaises(ValueError):
            self.collect('http-flow', **arguments)

    def test_invalid_options_are_rejected_before_provider_access(self):
        for action, arguments in [('http-flows', {'view': 'Unknown'}),
                                  ('http-flow', {'snapshot_id': '/etc/passwd', 'flow_id': 'flow-1'}),
                                  ('http-flow', {'snapshot_id': 'a' * 32, 'flow_id': 'bad\x00id'}),
                                  ('http-flow', {'snapshot_id': 'a' * 32, 'flow_id': 'flow-1', 'include_bodies': 'yes'})]:
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                self.collect(action, **arguments)
        self.backend.http_proxy_snapshot.assert_not_called()

    def test_detail_pages_remain_frozen_when_provider_updates(self):
        result, _ = self.collect('http-flow', **self.listing(), include_bodies=True)
        self.backend.http_proxy_snapshot.return_value = replace(self.snapshot, flows=())
        text = ''.join(row['text'] for row in self.section(result, 'response_body'))
        self.assertEqual(text, self.flow.response_body.decode())

    def test_backend_rejects_flows_from_a_previous_runtime(self):
        self.backend._http_proxy = Mock()
        self.backend._http_proxy.snapshot.return_value = self.snapshot
        self.backend._http_proxy_runtime = replace(self.runtime, process_started_at=50)
        with self.assertRaisesRegex(RuntimeError, 'another runtime'):
            EmulatorBackend.http_proxy_snapshot(self.backend, expected_runtime=self.runtime)
        self.backend._http_proxy_runtime = self.runtime
        self.assertIs(EmulatorBackend.http_proxy_snapshot(self.backend, expected_runtime=self.runtime), self.snapshot)
        self.backend._http_proxy.start.assert_not_called()

    def test_backend_allows_empty_unstarted_proxy(self):
        self.backend._http_proxy = Mock()
        empty = replace(self.snapshot, running=False, flows=())
        self.backend._http_proxy.snapshot.return_value = empty
        self.assertIs(EmulatorBackend.http_proxy_snapshot(self.backend, expected_runtime=self.runtime), empty)

    def test_gui_proxy_start_records_its_runtime_after_success(self):
        binary = self.root / 'hdc'
        binary.touch()
        self.backend._http_proxy = Mock(running=False)
        self.backend._http_proxy.start.return_value = self.snapshot
        with patch.object(EmulatorBackend, 'hdc_binary', new_callable=PropertyMock, return_value=binary):
            result = self.backend.start_http_proxy(8080)
        self.assertIs(result, self.snapshot)
        self.assertIs(self.backend._http_proxy_runtime, self.runtime)
        self.backend._http_proxy.start.assert_called_once_with(8080, binary, self.runtime.hdc_port)

    def test_gui_cannot_silently_assign_a_running_proxy_to_another_runtime(self):
        binary = self.root / 'hdc'
        binary.touch()
        self.backend._http_proxy = Mock(running=True)
        self.backend._http_proxy_runtime = replace(self.runtime, process_started_at=50)
        with patch.object(EmulatorBackend, 'hdc_binary', new_callable=PropertyMock, return_value=binary):
            with self.assertRaisesRegex(RuntimeError, 'previous proxy session'):
                self.backend.start_http_proxy(8080)
        self.backend._http_proxy.start.assert_not_called()


if __name__ == '__main__':
    unittest.main()
