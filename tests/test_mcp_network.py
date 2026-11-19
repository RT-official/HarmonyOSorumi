from dataclasses import replace
import json
from pathlib import Path
import struct
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.mcp_guest import GuestOperations
from gui.mcp_research import ResearchQueries
from gui.network_monitor import NetworkMonitorProvider, NetworkPacket, PacketSnapshot
from gui.store import GuiStore, InstanceRecord
from gui.imgui_app import HarmonyEmulatorApp
from gui.research_tools import RESEARCH_TOOL_BY_KEY


class NetworkMcpTests(unittest.TestCase):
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
        self.provider = NetworkMonitorProvider(self.root / 'hdc', 8713, 9713, self.root / 'captures')
        self.backend._network_monitor = self.provider
        self.backend._network_monitor_runtime = self.runtime
        self.backend.network_monitor = Mock(return_value=self.provider)
        self.qmp = Mock()
        self.qmp.__enter__ = Mock(return_value=self.qmp)
        self.qmp.__exit__ = Mock(return_value=False)
        self.qmp_patch = patch('gui.network_monitor.QmpClient', return_value=self.qmp)
        self.qmp_patch.start()
        self.addCleanup(self.qmp_patch.stop)
        self.packet = NetworkPacket(1, '12:00:00.001', 'TCP', '10.0.2.15:1000', '1.1.1.1:443', 64,
                                    'test metadata', b'PRIVATE_PAYLOAD')

    def control(self, action, **arguments):
        with self.backend.device_session(self.runtime):
            return self.backend.control_network_capture(action, self.runtime, **arguments)

    def collect(self, **arguments):
        with self.backend.device_session(self.runtime):
            return ResearchQueries(self.backend).collect('packets', 'test', self.runtime, arguments)

    def test_network_session_starts_and_stops_without_exposing_host_path(self):
        result = self.control('start')
        self.assertEqual(result['state'], 'Running')
        self.assertEqual(len(result['session_id']), 32)
        self.assertNotIn(str(self.root), json.dumps(result))
        self.assertTrue(self.provider.capturing)
        session = result['session_id']
        self.assertEqual(self.control('status', session_id=session)['state'], 'Running')
        self.assertEqual(self.control('stop', session_id=session)['state'], 'Stopped')
        self.assertEqual(self.control('stop', session_id=session)['state'], 'Stopped')
        self.assertEqual([call.args[0] for call in self.qmp.execute.call_args_list], ['object-add', 'object-del'])

    def test_manual_capture_cannot_be_replaced_or_stopped_by_mcp(self):
        self.backend.start_network_capture()
        path = self.provider.capture_path
        with self.assertRaisesRegex(RuntimeError, 'already active'):
            self.control('start')
        with self.assertRaises(ValueError):
            self.control('stop', session_id='a' * 32)
        self.assertEqual(self.provider.capture_path, path)
        self.assertTrue(self.provider.capturing)

    def test_manual_restart_on_same_provider_invalidates_old_session(self):
        old = self.control('start')['session_id']
        old_path = self.provider.capture_path
        self.backend.stop_network_capture()
        self.backend.start_network_capture()
        self.assertNotEqual(old_path, self.provider.capture_path)
        with self.assertRaises(ValueError):
            self.control('stop', session_id=old)
        self.assertTrue(self.provider.capturing)

    def test_runtime_change_rejects_control_and_packet_reads(self):
        session = self.control('start')['session_id']
        self.runtime = replace(self.runtime, process_started_at=200)
        with self.assertRaisesRegex(RuntimeError, 'another runtime'):
            self.control('stop', session_id=session)
        with self.assertRaisesRegex(RuntimeError, 'another runtime'):
            self.backend.network_packets(expected_runtime=self.runtime)

    def test_failed_stop_does_not_claim_capture_has_stopped(self):
        session = self.control('start')['session_id']
        self.qmp.execute.side_effect = RuntimeError('QMP timeout')
        with self.assertRaisesRegex(RuntimeError, 'QMP timeout'):
            self.control('stop', session_id=session)
        self.assertTrue(self.provider.capturing)
        self.assertEqual(self.control('status', session_id=session)['state'], 'Running')
        self.qmp.execute.side_effect = None
        self.assertEqual(self.control('stop', session_id=session)['state'], 'Stopped')

    def test_network_capture_conflict_does_not_block_or_reach_qmp(self):
        held, release = threading.Event(), threading.Event()

        def owner():
            with self.backend._network_lock:
                held.set()
                release.wait(5)

        worker = threading.Thread(target=owner)
        worker.start()
        try:
            self.assertTrue(held.wait(5))
            with self.assertRaisesRegex(RuntimeError, 'network capture operation'):
                self.control('start')
            self.qmp.execute.assert_not_called()
        finally:
            release.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())

    def test_packet_queries_exclude_payload_and_path_and_use_filters(self):
        packets = PacketSnapshot((self.packet, replace(self.packet, number=2, protocol='UDP')), 5, 3, '/private/capture.pcap')
        self.provider.packets = Mock(return_value=packets)
        result, update = self.collect(protocol='TCP', query='1.1.1.1')
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['metadata']['provider_omitted'], 3)
        self.assertEqual(result['entries'][0]['number'], 1)
        self.assertNotIn('PRIVATE_PAYLOAD', json.dumps(result))
        self.assertNotIn('/private/capture.pcap', json.dumps(result))
        self.assertNotIn('payload', result['entries'][0])
        self.assertIsNone(update)
        self.provider.packets.assert_called_once_with(max_bytes=64 * 1024 * 1024)

    def test_invalid_filters_and_capture_arguments_fail_before_access(self):
        self.provider.packets = Mock()
        with self.assertRaises(ValueError):
            self.collect(protocol='Unknown')
        self.provider.packets.assert_not_called()
        guest = GuestOperations(self.backend, self.store, Mock())
        self.addCleanup(guest.close)
        for arguments in ({'action': 'pause', 'session_id': 'a' * 32}, {'action': 'stop', 'session_id': 'invalid'}):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                guest.submit('control-network', 'test', **arguments)
        self.qmp.execute.assert_not_called()

    def test_large_packet_window_reports_omissions(self):
        packets = tuple(replace(self.packet, number=index + 1) for index in range(10005))
        self.provider.packets = Mock(return_value=PacketSnapshot(packets, 10005, 0, ''))
        result, _ = self.collect()
        self.assertEqual(result['total'], 10000)
        self.assertEqual(result['metadata']['window_omitted'], 5)
        self.assertEqual(result['entries'][0]['number'], 6)

    def test_unstarted_capture_returns_empty_metadata(self):
        result, _ = self.collect()
        self.assertEqual(result['total'], 0)
        self.assertFalse(result['metadata']['capturing'])

    def test_network_capture_runs_through_guest_operation_queue(self):
        guest = GuestOperations(self.backend, self.store, Mock())
        try:
            operation = guest.submit('start-network', 'test')
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                result = guest.operation(operation['operation_id'])
                if result['state'] != 'Running':
                    break
                time.sleep(0.005)
            self.assertEqual(result['state'], 'Succeeded', result['error'])
            self.assertEqual(result['result']['state'], 'Running')
            self.assertTrue(result['result']['session_id'])
        finally:
            guest.close()

    def test_gui_state_tracks_provider_and_refreshes_matching_network_view(self):
        with (patch('gui.imgui_app.GuiStore', return_value=self.store),
              patch('gui.imgui_app.EmulatorBackend', return_value=self.backend),
              patch.object(HarmonyEmulatorApp, '_request_status')):
            app = HarmonyEmulatorApp()
        app._reload_data = Mock()
        app._request_status = Mock()
        app._toast = Mock()
        app._load_network_packets = Mock()
        app.modal_name = 'Research Tool'
        app.modal_payload = (RESEARCH_TOOL_BY_KEY['network'], self.instance)
        app._complete_mcp_operation({'action': 'start-network', 'state': 'Succeeded',
                                     'result': {'state': 'Running'}}, None)
        self.assertTrue(app.network_capturing)
        app._load_network_packets.assert_called_once()
        self.provider.capturing = False
        app._poll_network_capture()
        self.assertFalse(app.network_capturing)

    def pcap(self, tail=b''):
        path = self.root / 'test.pcap'
        path.write_bytes(struct.pack('<IHHIIII', 0xa1b2c3d4, 2, 4, 0, 0, 65535, 1) + tail)
        return path

    def test_pcap_analysis_budget_rejects_before_parsing(self):
        path = self.pcap(b'x' * 20)
        with self.assertRaisesRegex(RuntimeError, 'analysis limit'):
            NetworkMonitorProvider._read_pcap(path, max_bytes=24)

    def test_partial_or_oversized_packet_records_are_not_allocated(self):
        for tail in (b'partial', struct.pack('<IIII', 1, 0, 0xffffffff, 0xffffffff)):
            with self.subTest(tail=tail):
                packets, total = NetworkMonitorProvider._read_pcap(self.pcap(tail), max_bytes=1024)
                self.assertEqual(packets, [])
                self.assertEqual(total, 0)

    def test_complete_ethernet_frame_can_be_read_under_budget(self):
        frame = bytes.fromhex('00112233445566778899aabb1234') + b'data'
        path = self.pcap(struct.pack('<IIII', 1, 0, len(frame), len(frame)) + frame)
        packets, total = NetworkMonitorProvider._read_pcap(path, max_bytes=1024)
        self.assertEqual(total, 1)
        self.assertEqual(packets[0].protocol, 'EtherType 0x1234')

    def test_reader_stops_at_the_initial_file_size(self):
        frame = bytes.fromhex('00112233445566778899aabb1234') + b'data'
        record = struct.pack('<IIII', 1, 0, len(frame), len(frame)) + frame
        path = self.pcap(record + record)
        with patch('gui.network_monitor.os.fstat', return_value=SimpleNamespace(st_size=24 + len(record))):
            packets, total = NetworkMonitorProvider._read_pcap(path, max_bytes=1024)
        self.assertEqual(total, 1)
        self.assertEqual(len(packets), 1)
        self.assertEqual(NetworkMonitorProvider._read_pcap(path, max_bytes=1024)[1], 2)


if __name__ == '__main__':
    unittest.main()
