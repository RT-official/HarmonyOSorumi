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
from gui.qemu_devices import QemuDevice, QemuDeviceProvider, QemuDeviceSnapshot, MAX_DEVICE_DETAILS
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.store import GuiStore, InstanceRecord


class QemuQueryTests(unittest.TestCase):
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
        self.device = QemuDevice('virtio-net', 'VirtIO', 'Online', '2', '11 (42)', 'Active', '00:03.0',
                                 'Device properties\n\n  queue-size = 256\n')
        self.snapshot = QemuDeviceSnapshot('Running', '7.1.0', (self.device, replace(self.device, name='PCI bridge', bus='PCI')))
        self.backend.inspect_qemu_devices = Mock(return_value=self.snapshot)
        self.research = ResearchQueries(self.backend)

    def collect(self, action, **arguments):
        with self.backend.device_session(self.runtime):
            return self.research.collect(action, 'test', self.runtime, arguments)

    def listing(self):
        result, _ = self.collect('qemu-devices')
        return {'snapshot_id': result['snapshot_id'], 'device_id': result['entries'][0]['device_id']}

    def test_inventory_uses_provider_filters_and_excludes_details_from_list(self):
        result, update = self.collect('qemu-devices', query='virtio', view='VirtIO')
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['entries'][0]['name'], 'virtio-net')
        self.assertNotIn('details', result['entries'][0])
        self.assertEqual(result['metadata']['version'], '7.1.0')
        self.assertIs(update.snapshot, self.snapshot)
        self.assertEqual(self.collect('qemu-devices', view='Platform')[0]['total'], 0)

    def test_cached_details_preserve_text_without_a_second_qmp_query(self):
        arguments = self.listing()
        result, update = self.collect('qemu-device', **arguments)
        self.assertEqual(''.join(row['text'] for row in result['entries']), self.device.details)
        self.assertEqual(result['section'], 'text')
        self.assertIn('observed_at', result['metadata'])
        self.assertIsNone(update)
        self.backend.inspect_qemu_devices.assert_called_once()

    def test_preview_is_bounded_in_utf8_bytes_and_reports_clipping(self):
        self.backend.inspect_qemu_devices.return_value = replace(self.snapshot, devices=(replace(self.device, details='\u3042' * 20000),))
        result, _ = self.collect('qemu-device', **self.listing())
        self.assertTrue(result['metadata']['mcp_preview_truncated'])
        self.assertLessEqual(result['metadata']['preview_utf8_bytes'], MAX_DEVICE_DETAILS)
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False).encode()), MAX_PAGE_BYTES)

    def test_invalid_filters_or_ids_fail_before_provider_calls(self):
        for action, arguments in [('qemu-devices', {'view': 'Unknown'}),
                                  ('qemu-device', {'snapshot_id': 'a' * 32, 'device_id': 'info qtree'}),
                                  ('qemu-device', {'snapshot_id': '/etc/passwd', 'device_id': 'a' * 32})]:
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                self.collect(action, **arguments)
        self.backend.inspect_qemu_devices.assert_not_called()

    def test_unknown_device_expired_inventory_and_reboot_are_rejected(self):
        arguments = self.listing()
        with self.assertRaises(ValueError):
            self.collect('qemu-device', **{**arguments, 'device_id': 'a' * 32})
        record = self.research._records[arguments['snapshot_id']]
        self.research._records[arguments['snapshot_id']] = replace(record, expires_at=0)
        with self.assertRaises(ValueError):
            self.collect('qemu-device', **arguments)
        self.research._records[arguments['snapshot_id']] = record
        self.runtime = replace(self.runtime, process_started_at=200)
        with self.assertRaises(RuntimeError):
            self.collect('qemu-device', **arguments)

    def test_inventory_device_limit_is_explicit(self):
        self.backend.inspect_qemu_devices.return_value = replace(self.snapshot, devices=(self.device,) * 257)
        with self.assertRaisesRegex(RuntimeError, '256 devices'):
            self.collect('qemu-devices')

    def test_provider_uses_only_fixed_read_only_monitor_queries(self):
        qmp = Mock()
        qmp.__enter__ = Mock(return_value=qmp)
        qmp.__exit__ = Mock(return_value=False)
        qmp.execute.side_effect = lambda command: {'status': 'running'} if command == 'query-status' else []
        qmp.hmp.return_value = ''
        qmp.greeting = {'QMP': {'version': {'qemu': {'major': 7, 'minor': 1, 'micro': 0}}}}
        with patch('gui.qemu_devices.QmpClient', return_value=qmp):
            QemuDeviceProvider(9713).inspect()
        self.assertEqual([call.args[0] for call in qmp.execute.call_args_list], ['query-status', 'query-pci'])
        self.assertEqual([call.args[0] for call in qmp.hmp.call_args_list], ['info qtree', 'info irq', 'info blockstats'])

    def test_qmp_inspection_is_allowed_before_guest_preparation_finishes(self):
        self.runtime = replace(self.runtime, bootstrap='Preparing')
        guest = GuestOperations(self.backend, self.store, Mock())
        try:
            operation = guest.submit('qemu-devices', 'test')
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                result = guest.operation(operation['operation_id'])
                if result['state'] != 'Running':
                    break
                time.sleep(0.005)
            self.assertEqual(result['state'], 'Succeeded', result['error'])
            with self.assertRaisesRegex(RuntimeError, 'preparation'):
                guest.submit('processes', 'test')
        finally:
            guest.close()

    def test_gui_inventory_update_respects_busy_state(self):
        with (patch('gui.imgui_app.GuiStore', return_value=self.store),
              patch('gui.imgui_app.EmulatorBackend', return_value=self.backend),
              patch.object(HarmonyEmulatorApp, '_request_status')):
            app = HarmonyEmulatorApp()
        app.mcp_controller.guest.research = self.research
        app.modal_name = 'Research Tool'
        app.modal_payload = (RESEARCH_TOOL_BY_KEY['qemu-devices'], self.instance)
        result, update = self.collect('qemu-devices')
        payload = {'instance_id': 'test', 'result': result}
        app.qemu_devices_busy = True
        app._apply_mcp_research(payload, update)
        self.assertIsNone(app.qemu_device_snapshot)
        app.qemu_devices_busy = False
        app._apply_mcp_research(payload, update)
        self.assertIs(app.qemu_device_snapshot, self.snapshot)


if __name__ == '__main__':
    unittest.main()
