from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.crash_analyzer import CrashArtifact, CrashSnapshot, CrashReport, MAX_PREVIEW_BYTES
from gui.imgui_app import HarmonyEmulatorApp
from gui.mcp_research import ResearchQueries, MAX_PAGE_BYTES
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.store import GuiStore, InstanceRecord


class CrashQueryTests(unittest.TestCase):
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
        self.artifact = CrashArtifact('/data/log/faultlog/faultlogger/cppcrash-test', 'cppcrash-test',
                                      'Application', 100, 1000, 'test.app', 42)
        self.kernel = CrashArtifact('/sys/fs/pstore/console-ramoops-0', 'console-ramoops-0', 'Kernel', 99, 500)
        self.snapshot = CrashSnapshot((self.artifact, self.kernel), ('/data/log/faultlog/faultlogger', '/sys/fs/pstore'))
        self.report = CrashReport(replace(self.artifact, signal='SIGSEGV'), 'Reason: SIGSEGV\n\nBacktrace:\n#00 test\n', False)
        self.provider = Mock()
        self.provider.scan.return_value = self.snapshot
        self.provider.load_report.return_value = self.report
        self.backend.crash_analyzer = Mock(return_value=self.provider)
        self.research = ResearchQueries(self.backend)

    def collect(self, action, **arguments):
        with self.backend.device_session(self.runtime):
            return self.research.collect(action, 'test', self.runtime, arguments)

    def listing(self):
        result, _ = self.collect('crashes')
        return {'snapshot_id': result['snapshot_id'], 'artifact_id': result['entries'][0]['artifact_id']}

    def test_listing_uses_provider_filters_and_scoped_ids(self):
        result, update = self.collect('crashes', query='test.app', view='Application')
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['entries'][0]['remote_path'], self.artifact.remote_path)
        self.assertEqual(len(result['entries'][0]['artifact_id']), 32)
        self.assertEqual(result['metadata']['scan_limit'], 1000)
        self.assertIs(update.snapshot, self.snapshot)
        self.provider.load_report.assert_not_called()
        self.provider.receive_artifact.assert_not_called()
        self.assertEqual(self.collect('crashes', query='missing')[0]['total'], 0)

    def test_invalid_filters_and_ids_fail_before_guest_calls(self):
        for action, arguments in [('crashes', {'view': 'Delete'}),
                                  ('crash-report', {'snapshot_id': '/etc/passwd', 'artifact_id': 'a' * 32}),
                                  ('crash-report', {'snapshot_id': 'a' * 32, 'artifact_id': 'invalid'})]:
            with self.subTest(action=action, arguments=arguments), self.assertRaises(ValueError):
                self.collect(action, **arguments)
        self.backend.crash_analyzer.assert_not_called()

    def test_provider_paths_cannot_escape_crash_directories(self):
        for path in ('/etc/passwd', '/data/log/faultlog/temp/../../etc/passwd',
                     '/data/log/faultlog/temp/file\ninvalid', '/sys/fs/pstore-other/file'):
            with self.subTest(path=path):
                self.provider.scan.return_value = replace(self.snapshot, artifacts=(replace(self.artifact, remote_path=path),))
                with self.assertRaises(ValueError):
                    self.collect('crashes')
        self.provider.load_report.assert_not_called()

    def test_report_uses_registered_artifact_and_preserves_preview(self):
        arguments = self.listing()
        result, update = self.collect('crash-report', **arguments)
        self.assertEqual(result['section'], 'text')
        self.assertEqual(''.join(row['text'] for row in result['entries']), self.report.text)
        self.assertEqual(result['metadata']['artifact']['signal'], 'SIGSEGV')
        self.assertFalse(result['metadata']['preview_truncated'])
        self.assertIs(update.snapshot, self.report)
        self.provider.load_report.assert_called_once_with(self.artifact)
        self.provider.receive_artifact.assert_not_called()

    def test_unknown_or_wrong_listing_ids_are_rejected(self):
        arguments = self.listing()
        for invalid in ({**arguments, 'artifact_id': 'a' * 32}, {**arguments, 'snapshot_id': 'b' * 32}):
            with self.subTest(arguments=invalid), self.assertRaises(ValueError):
                self.collect('crash-report', **invalid)
        record = self.research._records[arguments['snapshot_id']]
        self.research._records[arguments['snapshot_id']] = replace(record, kind='files')
        with self.assertRaises(ValueError):
            self.collect('crash-report', **arguments)
        self.provider.load_report.assert_not_called()

    def test_listing_expiry_and_runtime_change_prevent_report_reads(self):
        arguments = self.listing()
        key = arguments['snapshot_id']
        record = self.research._records[key]
        self.research._records[key] = replace(record, expires_at=0)
        with self.assertRaises(ValueError):
            self.collect('crash-report', **arguments)
        self.research._records[key] = record
        self.runtime = replace(self.runtime, process_started_at=200)
        with self.assertRaises(RuntimeError):
            self.collect('crash-report', **arguments)
        self.provider.load_report.assert_not_called()

    def test_changed_or_removed_artifact_must_be_rescanned(self):
        arguments = self.listing()
        for artifacts in ((), (replace(self.artifact, size=1001),), (replace(self.artifact, modified=101),)):
            with self.subTest(artifacts=artifacts):
                self.provider.scan.return_value = replace(self.snapshot, artifacts=artifacts)
                with self.assertRaisesRegex(RuntimeError, 'changed or disappeared'):
                    self.collect('crash-report', **arguments)
        self.provider.load_report.assert_not_called()

    def test_provider_report_identity_must_match_selection(self):
        arguments = self.listing()
        self.provider.load_report.return_value = replace(self.report, artifact=self.kernel)
        with self.assertRaisesRegex(RuntimeError, 'did not match'):
            self.collect('crash-report', **arguments)

    def test_text_pages_preserve_long_lines_unicode_and_blank_lines(self):
        text = ('\u3042' * 2000 + '\n\n') * 30
        self.provider.load_report.return_value = replace(self.report, text=text)
        result, _ = self.collect('crash-report', **self.listing())
        rows = []
        offset = 0
        while True:
            page = self.research.page(result['snapshot_id'], 'test', section='text', offset=offset, limit=100)
            self.assertLessEqual(len(json.dumps(page, ensure_ascii=False).encode()), MAX_PAGE_BYTES)
            rows.extend(page['entries'])
            if page['next_offset'] is None:
                break
            offset = page['next_offset']
        self.assertEqual(''.join(row['text'] for row in rows), text)
        self.assertEqual([row['offset'] for row in rows], list(range(0, len(text), 512)))

    def test_preview_byte_limit_and_provider_truncation_are_explicit(self):
        arguments = self.listing()
        self.provider.load_report.return_value = replace(self.report, text='\u3042' * MAX_PREVIEW_BYTES)
        result, _ = self.collect('crash-report', **arguments)
        self.assertTrue(result['metadata']['preview_truncated'])
        self.assertLessEqual(result['metadata']['preview_utf8_bytes'], MAX_PREVIEW_BYTES)
        self.provider.load_report.return_value = replace(self.report, truncated=True)
        result, _ = self.collect('crash-report', **arguments)
        self.assertTrue(result['metadata']['preview_truncated'])

    def test_empty_report_has_no_spurious_text_rows(self):
        self.provider.load_report.return_value = replace(self.report, text='')
        result, _ = self.collect('crash-report', **self.listing())
        self.assertEqual(result['entries'], [])
        self.assertEqual(result['total'], 0)
        self.assertIsNone(result['next_offset'])

    def test_index_limits_are_enforced(self):
        self.provider.scan.return_value = replace(self.snapshot, artifacts=(self.artifact,) * 1001)
        with self.assertRaisesRegex(RuntimeError, 'provider limit'):
            self.collect('crashes')

    def test_gui_updates_do_not_trigger_extra_reads_or_replace_another_selection(self):
        with (patch('gui.imgui_app.GuiStore', return_value=self.store),
              patch('gui.imgui_app.EmulatorBackend', return_value=self.backend),
              patch.object(HarmonyEmulatorApp, '_request_status')):
            app = HarmonyEmulatorApp()
        app.mcp_controller.guest.research = self.research
        app.modal_name = 'Research Tool'
        app.modal_payload = (RESEARCH_TOOL_BY_KEY['crashes'], self.instance)
        result, update = self.collect('crashes')
        payload = {'instance_id': 'test', 'result': result}
        app.crash_busy = True
        app._apply_mcp_research(payload, update)
        self.assertIsNone(app.crash_snapshot)
        app.crash_busy = False
        app._apply_mcp_research(payload, update)
        self.assertIs(app.crash_snapshot, self.snapshot)
        self.assertIsNone(app.crash_selected)
        self.provider.load_report.assert_not_called()
        report_result, report_update = self.collect('crash-report', snapshot_id=result['snapshot_id'],
                                                    artifact_id=result['entries'][0]['artifact_id'])
        app.crash_selected = self.kernel
        payload = {'instance_id': 'test', 'result': report_result}
        app._apply_mcp_research(payload, report_update)
        self.assertIsNone(app.crash_report)
        app.crash_selected = self.artifact
        app._apply_mcp_research(payload, report_update)
        self.assertIs(app.crash_report, self.report)


if __name__ == '__main__':
    unittest.main()
