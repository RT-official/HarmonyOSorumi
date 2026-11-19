from dataclasses import replace
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.imgui_app import HarmonyEmulatorApp
from gui.mcp_guest import GuestOperations
from gui.mcp_research import ResearchQueries, MAX_PAGE_BYTES
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.snapshots import SnapshotEntry, SnapshotProvider, SNAPSHOT_TIMEOUT_SECONDS
from gui.store import GuiStore, InstanceRecord


class SnapshotQueryTests(unittest.TestCase):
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
        self.entry = SnapshotEntry('checkpoint', 'Before test', '2026-11-18T12:00:00-03:00', '2 GiB',
                                    '00:00:03.000', 'Ready', 'Before inspection\n\nNotes')
        self.provider = Mock()
        self.provider.snapshots.return_value = (self.entry,)
        self.backend.snapshot_provider = Mock(return_value=self.provider)
        self.research = ResearchQueries(self.backend)

    def collect(self, action, **arguments):
        with self.backend.device_session(self.runtime):
            return self.research.collect(action, 'test', self.runtime, arguments)

    def listing(self):
        result, _ = self.collect('snapshots')
        return {'snapshot_id': result['snapshot_id'], 'checkpoint_id': result['entries'][0]['checkpoint_id']}

    def test_inventory_is_read_only_and_uses_a_short_query_timeout(self):
        result, update = self.collect('snapshots', query='inspection', view='Ready')
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['entries'][0]['size'], '2 GiB')
        self.assertEqual(result['metadata']['query_timeout_seconds'], 5)
        self.backend.snapshot_provider.assert_called_once_with('test', require_hdc=False)
        self.provider.snapshots.assert_called_once_with(timeout=5.0)
        for method in (self.provider.create, self.provider.restore, self.provider.delete):
            method.assert_not_called()
        self.assertEqual(update.snapshot, (self.entry,))
        self.assertEqual(self.collect('snapshots', view='Invalid')[0]['total'], 0)

    def test_empty_inventory_is_a_valid_observation(self):
        self.provider.snapshots.return_value = ()
        result, _ = self.collect('snapshots')
        self.assertEqual(result['total'], 0)
        self.assertIsNone(result['next_offset'])

    def test_inventory_limit_is_explicit(self):
        self.provider.snapshots.return_value = (self.entry,) * 1001
        with self.assertRaisesRegex(RuntimeError, '1,000 entries'):
            self.collect('snapshots')
        self.provider.create.assert_not_called()
        self.provider.restore.assert_not_called()
        self.provider.delete.assert_not_called()

    def test_unlisted_checkpoint_cannot_be_read(self):
        arguments = self.listing()
        with self.assertRaisesRegex(ValueError, 'not found'):
            self.collect('snapshot-info', **{**arguments, 'checkpoint_id': 'f' * 32})
        self.provider.snapshots.assert_called_once()

    def test_details_use_cached_metadata_without_requerying_qmp(self):
        result, update = self.collect('snapshot-info', **self.listing())
        self.assertEqual(result['metadata']['tag'], 'checkpoint')
        self.assertEqual(''.join(row['text'] for row in result['entries']), self.entry.description)
        self.assertIsNone(update)
        self.provider.snapshots.assert_called_once()

    def test_long_descriptions_are_bounded_and_paginated(self):
        self.provider.snapshots.return_value = (replace(self.entry, description='\u3042' * 30000),)
        result, _ = self.collect('snapshot-info', **self.listing())
        self.assertTrue(result['metadata']['description_truncated'])
        self.assertLessEqual(result['metadata']['description_utf8_bytes'], 65536)
        page = self.research.page(result['snapshot_id'], 'test', section='text', limit=100)
        self.assertLessEqual(len(json.dumps(page, ensure_ascii=False).encode()), MAX_PAGE_BYTES)

    def test_invalid_ids_and_filters_cannot_be_used_as_monitor_commands(self):
        for action, arguments in [('snapshots', {'view': 'Unknown'}),
                                  ('snapshot-info', {'snapshot_id': 'a' * 32, 'checkpoint_id': 'loadvm checkpoint'})]:
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                self.collect(action, **arguments)
        self.backend.snapshot_provider.assert_not_called()

    def test_reboot_or_expired_inventory_invalidates_checkpoint_ids(self):
        arguments = self.listing()
        record = self.research._records[arguments['snapshot_id']]
        self.research._records[arguments['snapshot_id']] = replace(record, expires_at=0)
        with self.assertRaises(ValueError):
            self.collect('snapshot-info', **arguments)
        self.research._records[arguments['snapshot_id']] = record
        self.runtime = replace(self.runtime, process_started_at=200)
        with self.assertRaises(RuntimeError):
            self.collect('snapshot-info', **arguments)

    def test_provider_keeps_existing_timeout_default_and_only_queries_info(self):
        provider = SnapshotProvider(self.root, 'test', 9713)
        with patch('gui.snapshots.QmpClient') as client:
            qmp = client.return_value.__enter__.return_value
            qmp.hmp.return_value = '1 checkpoint 0 B 2026-11-18 12:00:00 00:00:03.000\n'
            self.assertEqual(provider.snapshots()[0].tag, 'checkpoint')
            client.assert_called_with(9713, timeout=SNAPSHOT_TIMEOUT_SECONDS)
            provider.snapshots(timeout=5)
            client.assert_called_with(9713, timeout=5)
            self.assertTrue(all(call.args == ('info snapshots',) for call in qmp.hmp.call_args_list))

    def test_read_only_provider_can_be_created_without_hdc(self):
        provider = EmulatorBackend.snapshot_provider(self.backend, 'test', require_hdc=False)
        self.assertIsInstance(provider, SnapshotProvider)
        with self.assertRaisesRegex(RuntimeError, 'HDC client'):
            EmulatorBackend.snapshot_provider(self.backend, 'test')

    def test_query_is_allowed_during_guest_preparation(self):
        self.runtime = replace(self.runtime, bootstrap='Preparing')
        guest = GuestOperations(self.backend, self.store, Mock())
        try:
            operation = guest.submit('snapshots', 'test')
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                result = guest.operation(operation['operation_id'])
                if result['state'] != 'Running':
                    break
                time.sleep(0.005)
            self.assertEqual(result['state'], 'Succeeded', result['error'])
        finally:
            guest.close()

    def test_matching_gui_view_updates_without_starting_snapshot_operations(self):
        with (patch('gui.imgui_app.GuiStore', return_value=self.store),
              patch('gui.imgui_app.EmulatorBackend', return_value=self.backend),
              patch.object(HarmonyEmulatorApp, '_request_status')):
            app = HarmonyEmulatorApp()
        app._request_status = Mock()
        app.mcp_controller.guest.research = self.research
        app.modal_name = 'Research Tool'
        app.modal_payload = (RESEARCH_TOOL_BY_KEY['snapshots'], self.instance)
        result, update = self.collect('snapshots')
        payload = {'instance_id': 'test', 'result': result}
        app.snapshot_busy = True
        app._apply_mcp_research(payload, update)
        self.assertEqual(app.snapshots, ())
        app.snapshot_busy = False
        app._apply_mcp_research(payload, update)
        self.assertEqual(app.snapshots, (self.entry,))
        self.provider.create.assert_not_called()
        self.provider.restore.assert_not_called()
        self.provider.delete.assert_not_called()


if __name__ == '__main__':
    unittest.main()
