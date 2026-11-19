from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock

from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.mcp_guest import GuestOperations, GuestOperation
from gui.mcp_research import ResearchQueries, ResearchRecord, MAX_PAGE_BYTES
from gui.store import GuiStore


class WorkspaceMcpTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.store = GuiStore(self.root)
        self.backend = EmulatorBackend(self.root, self.store)
        self.backend.runtime_snapshot = Mock(side_effect=AssertionError('Workspace must not query the guest'))
        self.session = self.backend.create_research_session('MCP test', 'Local research', 'review', '')
        self.note = self.backend.add_research_note(self.session, 'Observations', 'Local note\n\nDetails', 'note')
        source = self.root / 'private-source.log'
        source.write_text('log fixture')
        self.log = self.backend.import_research_artifact(self.session, source, 'Logs', 'log')
        self.research = ResearchQueries(self.backend)

    def collect(self, action, **arguments):
        return self.research.collect(action, '', None, arguments)

    def test_sessions_and_artifacts_are_available_without_a_guest(self):
        result, update = self.collect('workspace-sessions', query='research')
        self.assertEqual(result['entries'][0]['id'], self.session.id)
        self.assertIsNone(update)
        result, _ = self.collect('workspace-artifacts', session_id=self.session.id, kind='Notes')
        self.assertEqual(len(result['entries']), 1)
        self.assertEqual(result['entries'][0]['id'], self.note.id)
        self.assertNotIn('source', result['entries'][0])
        self.assertNotIn('path', result['entries'][0])
        self.assertNotIn(str(self.root), json.dumps(result))
        self.backend.runtime_snapshot.assert_not_called()

    def test_note_read_checks_size_and_hash_and_preserves_text(self):
        result, update = self.collect('workspace-note', session_id=self.session.id, artifact_id=self.note.id)
        text = ''.join(row['text'] for row in result['entries'])
        self.assertEqual(text, 'Local note\n\nDetails\n')
        self.assertEqual(result['metadata']['sha256'], hashlib.sha256(text.encode()).hexdigest())
        self.assertTrue(result['metadata']['integrity_verified'])
        self.assertIsNone(update)

    def test_non_notes_and_unknown_ids_cannot_be_read(self):
        for session_id, artifact_id in [(self.session.id, self.log.id), ('missing', self.note.id),
                                        (self.session.id, 'missing')]:
            with self.subTest(artifact_id=artifact_id), self.assertRaises(ValueError):
                self.collect('workspace-note', session_id=session_id, artifact_id=artifact_id)

    def test_modified_note_is_rejected_instead_of_claiming_original_integrity(self):
        self.backend.research_artifact_path(self.note).write_text('tampered')
        with self.assertRaisesRegex(RuntimeError, 'indexed size/hash'):
            self.collect('workspace-note', session_id=self.session.id, artifact_id=self.note.id)

    def test_notes_outside_session_or_workspace_are_rejected(self):
        original = self.backend.research_workspace()
        for path in ('../../etc/passwd', '/etc/passwd', 'sessions/another/note.txt'):
            with self.subTest(path=path):
                self.backend.research_workspace = Mock(return_value=replace(
                    original, artifacts=(replace(self.note, path=path),)))
                with self.assertRaises(ValueError):
                    self.collect('workspace-note', session_id=self.session.id, artifact_id=self.note.id)

    def test_symlink_to_file_outside_workspace_cannot_be_read(self):
        if os.name == 'nt':
            self.skipTest('Symlink creation requires extra privileges on Windows')
        path = self.backend.research_artifact_path(self.note)
        path.unlink()
        outside = self.root / 'outside.txt'
        outside.write_text('not workspace data')
        path.symlink_to(outside)
        with self.assertRaises(ValueError):
            self.collect('workspace-note', session_id=self.session.id, artifact_id=self.note.id)

    def test_oversized_or_non_utf8_notes_are_rejected(self):
        path = self.backend.research_artifact_path(self.note)
        path.write_bytes(b'a' * (256 * 1024 + 1))
        with self.assertRaisesRegex(ValueError, '256 KiB'):
            self.collect('workspace-note', session_id=self.session.id, artifact_id=self.note.id)
        path.write_bytes(b'\xff\xfe')
        snapshot = self.backend.research_workspace()
        self.backend.research_workspace = Mock(return_value=replace(snapshot, artifacts=(
            replace(self.note, size=2, sha256=hashlib.sha256(b'\xff\xfe').hexdigest()),)))
        with self.assertRaisesRegex(ValueError, 'UTF-8'):
            self.collect('workspace-note', session_id=self.session.id, artifact_id=self.note.id)

    def test_workspace_and_guest_result_scopes_do_not_overlap(self):
        result, _ = self.collect('workspace-sessions')
        with self.assertRaisesRegex(ValueError, 'scope'):
            self.research.page(result['snapshot_id'], '')
        page = self.research.page(result['snapshot_id'], '', workspace=True)
        self.assertEqual(page['total'], 1)
        self.research._records['guest'] = ResearchRecord('test', RuntimeSnapshot(True), 'files', {'entries': ()}, {}, time.monotonic() + 10)
        with self.assertRaisesRegex(ValueError, 'scope'):
            self.research.page('guest', 'test', workspace=True)

    def test_note_pages_are_bounded_and_frozen(self):
        note = self.backend.add_research_note(self.session, 'Large note', '\u3042' * 40000, '')
        result, _ = self.collect('workspace-note', session_id=self.session.id, artifact_id=note.id)
        self.backend.research_artifact_path(note).unlink()
        rows = []
        offset = 0
        while True:
            page = self.research.page(result['snapshot_id'], '', section='text', offset=offset, limit=100, workspace=True)
            self.assertLessEqual(len(json.dumps(page, ensure_ascii=False).encode()), MAX_PAGE_BYTES)
            rows.extend(page['entries'])
            if page['next_offset'] is None:
                break
            offset = page['next_offset']
        self.assertEqual(''.join(row['text'] for row in rows), '\u3042' * 40000 + '\n')

    def test_index_limits_are_explicit(self):
        snapshot = self.backend.research_workspace()
        for sessions, artifacts in [((self.session,) * 10001, ()), ((), (self.note,) * 10001)]:
            with self.subTest(sessions=len(sessions), artifacts=len(artifacts)):
                self.backend.research_workspace = Mock(return_value=replace(snapshot, sessions=sessions, artifacts=artifacts))
                with self.assertRaisesRegex(RuntimeError, '10,000'):
                    self.collect('workspace-sessions')

    def test_expired_pages_and_guest_scoped_workspace_queries_are_rejected(self):
        result, _ = self.collect('workspace-sessions')
        identifier = result['snapshot_id']
        self.research._records[identifier] = replace(self.research._records[identifier], expires_at=0)
        with self.assertRaisesRegex(ValueError, 'expired'):
            self.research.page(identifier, '', workspace=True)
        self.backend.research_workspace = Mock()
        with self.assertRaisesRegex(ValueError, 'local scope'):
            self.research.collect('workspace-sessions', 'test', RuntimeSnapshot(True), {})
        self.backend.research_workspace.assert_not_called()

    def test_invalid_ids_and_filters_fail_before_index_access(self):
        self.backend.research_workspace = Mock()
        for action, arguments in [('workspace-note', {'session_id': '../etc', 'artifact_id': 'note'}),
                                  ('workspace-artifacts', {'session_id': 'valid', 'kind': 'Unknown'})]:
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                self.collect(action, **arguments)
        self.backend.research_workspace.assert_not_called()

    def test_local_operation_queue_and_operation_scopes_are_separate(self):
        guest = GuestOperations(self.backend, self.store, Mock())
        try:
            operation = guest.submit_workspace('workspace-sessions')
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                result = guest.operation(operation['operation_id'], workspace=True)
                if result['state'] != 'Running':
                    break
                time.sleep(0.005)
            self.assertEqual(result['state'], 'Succeeded', result['error'])
            with self.assertRaisesRegex(ValueError, 'scope'):
                guest.operation(operation['operation_id'])
            guest._jobs['guest'] = GuestOperation('guest', 'capture', 'test')
            with self.assertRaisesRegex(ValueError, 'scope'):
                guest.operation('guest', workspace=True)
            self.backend.runtime_snapshot.assert_not_called()
        finally:
            guest.close()


if __name__ == '__main__':
    unittest.main()
