from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, PropertyMock, patch

from gui.application_manager import ApplicationEntry, ApplicationSnapshot, ApplicationDetails, ApplicationAbility, ApplicationModule
from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.filesystem_explorer import FileSystemEntry, FileSystemSnapshot
from gui.imgui_app import HarmonyEmulatorApp
from gui.mcp_guest import GuestOperations
from gui.mcp_research import ResearchQueries, MAX_PAGE_BYTES
from gui.memory_inspector import GuestProcess, MemoryRegion, MemoryMapSnapshot
from gui.network_monitor import NetworkSocket, NetworkSnapshot
from gui.process_explorer import ProcessEntry, ProcessSnapshot, ProcessDetails, ProcessThread, ProcessDescriptor
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.store import GuiStore, InstanceRecord
from gui.system_properties import SystemProperty, SystemPropertySnapshot
from gui.harmony_logs import HarmonyLogEvent, HarmonyLogSnapshot
from gui.syscall_trace import SyscallEvent, TraceSnapshot
from gui.kernel_events import KernelEvent, KernelEventSnapshot


class ResearchQueryTests(unittest.TestCase):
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
        self.process = ProcessEntry(1, 0, 0, 'root', 'init', 'S', 1024, 1, 0.5, '/system/bin/init')
        self.processes = ProcessSnapshot((self.process,), 1, 1024, 1)
        self.process_details = ProcessDetails(1, 'init', '/system/bin/init', '/system/bin/init', '/', 'kernel', 1,
                                              (ProcessThread(1, 'init', 'S', 0.5),),
                                              (ProcessDescriptor(0, '/dev/null'),))
        self.process_provider = Mock()
        self.process_provider.load.return_value = self.processes
        self.process_provider.details.return_value = self.process_details
        self.backend.process_explorer = Mock(return_value=self.process_provider)
        self.application = ApplicationEntry('test.app', '1.0', 1, 20000001, 'User', 'Running', 1024,
                                             True, True, 'test', '/data/app/test.app', (42,))
        self.applications = ApplicationSnapshot((self.application,), 1, 0, 1)
        ability = ApplicationAbility('MainAbility', 'entry', 'Page', True, True, True)
        module = ApplicationModule('entry', 'MainAbility', '/data/app/test.app/entry.hap', 1, (ability,))
        self.application_details = ApplicationDetails(
            application=self.application, app_id='app-id', app_identifier='identifier', compile_sdk='18',
            target_api=18, compatible_api=17, distribution='debug', privilege='normal',
            data_directory='/data/storage/el2/base', database_directory='/data/storage/el2/database',
            install_source='local', keep_alive=False, modules=(module,), abilities=(ability,),
            permissions=('ohos.permission.INTERNET',), raw={'internal_value': 'not exported'})
        self.application_provider = Mock()
        self.application_provider.load.return_value = self.applications
        self.application_provider.details.return_value = self.application_details
        self.backend.application_manager = Mock(return_value=self.application_provider)
        self.files = FileSystemSnapshot('/', (
            FileSystemEntry('/etc', 'etc', 'd', '755', '0:0', 4096, 0),
            FileSystemEntry('/link', 'link', 'l', '777', '0:0', 4, 0, '/etc'),
            FileSystemEntry('/file', 'file', 'f', '644', '0:0', 20, 0),
        ))
        self.file_provider = Mock()
        self.file_provider.list_directory.return_value = self.files
        self.backend.filesystem = Mock(return_value=self.file_provider)
        self.memory_process = GuestProcess(1, 'root', 'init')
        self.maps = MemoryMapSnapshot(self.memory_process, (
            MemoryRegion(0x100000000000001, 0x100000000001001, 'r-xp', 0, '00:01', 1, '/system/bin/init'),
            MemoryRegion(0x2000, 0x3000, 'rw-p', 0, '00:00', 0, ''),
        ))
        self.memory_provider = Mock()
        self.memory_provider.processes.return_value = (self.memory_process,)
        self.memory_provider.resolve_process.return_value = self.memory_process
        self.memory_provider.load_maps.return_value = self.maps
        self.backend.memory_inspector = Mock(return_value=self.memory_provider)
        self.sockets = NetworkSnapshot((
            NetworkSocket('TCP', '10.0.2.15:1234', '1.1.1.1:443', 1, 0, 'init', 'Established', 10, 20, 42),
            NetworkSocket('UNIX', '/dev/socket/test', '', 1, 0, 'init', 'Listening', 0, 0, 43),
        ), 1, 0, 1, 2, 'fixture')
        self.network_provider = Mock()
        self.network_provider.load.return_value = self.sockets
        self.backend.network_monitor = Mock(return_value=self.network_provider)
        self.properties = SystemPropertySnapshot((
            SystemProperty('System', 'const.product.name', 'emulator', 'param get'),
            SystemProperty('Security', 'SELINUX', 'Permissive', 'guest security state'),
        ), ('param get', 'guest security state'))
        self.backend.load_system_properties = Mock(return_value=self.properties)
        self.logs = HarmonyLogSnapshot('Running', (
            HarmonyLogEvent('11-18 12:00:00.000', 'Hilog', 'INFO', 1, 1, 'abc', 'init', 'ready'),
            HarmonyLogEvent('123.45', 'Kernel', 'ERROR', 2, 2, 'kmsg', 'test', 'failure'),
        ), 5, 3, ('Hilog', 'Kernel'), '')
        self.backend.harmony_log_snapshot = Mock(return_value=self.logs)
        self.syscall = SyscallEvent(123.5, 'init', 1, 1, 0, 0, 'read', (3, 0x100000000000001, 20),
                                    result=-9, duration_us=10.0)
        self.trace = TraceSnapshot('Paused', (self.syscall,), 4, 3, '')
        self.backend.syscall_trace_snapshot = Mock(return_value=self.trace)
        self.kernel_events = KernelEventSnapshot('Running', (
            KernelEvent(12.5, 'init', 1, 1, 0, 'Process', 'sched_process_exec', 'filename=/system/bin/sh'),
            KernelEvent(13.0, 'service', 2, 3, 1, 'IPC', 'binder_transaction', 'transaction=42'),
        ), 10, 8, ('sched/sched_process_exec', 'binder/binder_transaction'), '')
        self.backend.kernel_event_snapshot = Mock(return_value=self.kernel_events)
        self.research = ResearchQueries(self.backend)

    def collect(self, action, **arguments):
        with self.backend.device_session(self.runtime):
            return self.research.collect(action, 'test', self.runtime, arguments)

    def test_process_query_uses_the_existing_provider_and_filter(self):
        result, update = self.collect('processes', query='init', view='Sleeping')
        self.assertEqual(result['entries'][0]['pid'], 1)
        self.assertEqual(result['metadata']['source_total'], 1)
        self.assertIn('captured_at', result['metadata'])
        self.assertIs(update.snapshot, self.processes)
        self.assertEqual(self.collect('processes', query='missing')[0]['total'], 0)

    def test_application_query_preserves_provider_metadata(self):
        result, update = self.collect('applications', view='User')
        self.assertEqual(result['entries'][0]['bundle'], 'test.app')
        self.assertEqual(result['entries'][0]['version'], '1.0')
        self.assertIs(update.snapshot, self.applications)

    def test_directory_query_is_guest_only_and_uses_normalized_paths(self):
        result, _ = self.collect('files', path='/etc/', view='Links')
        self.file_provider.list_directory.assert_called_once_with('/etc')
        self.assertEqual(result['entries'][0]['link_target'], '/etc')
        self.assertEqual(result['metadata']['path'], '/')
        with self.assertRaises(ValueError):
            self.collect('files', path='relative/path')

    def test_invalid_arguments_fail_before_remote_calls(self):
        cases = [('files', {'path': '/etc\ninvalid'}), ('files', {'path': ''}), ('files', {'path': '   '}),
                 ('files', {'path': '/' + 'x' * 4096}), ('processes', {'query': 'x' * 513}),
                 ('applications', {'view': 'Unsupported'}), ('process-details', {'pid': True}),
                 ('process-details', {'pid': -1}), ('application-details', {'bundle': 'test; reboot'})]
        for action, arguments in cases:
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.collect(action, **arguments)
        self.file_provider.list_directory.assert_not_called()
        self.process_provider.load.assert_not_called()
        self.application_provider.load.assert_not_called()

    def test_process_details_are_paginated_without_a_raw_dump(self):
        result, _ = self.collect('process-details', pid=1)
        self.assertEqual(result['section'], 'threads')
        self.assertEqual(result['metadata']['pid'], 1)
        descriptors = self.research.page(result['snapshot_id'], 'test', section='descriptors')
        self.assertEqual(descriptors['entries'][0]['target'], '/dev/null')

    def test_missing_or_changed_process_is_rejected(self):
        with self.assertRaises(ValueError):
            self.collect('process-details', pid=999)
        self.process_provider.details.return_value = replace(self.process_details, command='/other')
        with self.assertRaisesRegex(RuntimeError, 'changed'):
            self.collect('process-details', pid=1)

    def test_application_details_do_not_export_raw_bundle_json(self):
        result, _ = self.collect('application-details', bundle='test.app')
        self.assertEqual(result['section'], 'abilities')
        self.assertEqual(result['entries'][0]['name'], 'MainAbility')
        self.assertNotIn('raw', result['metadata'])
        self.assertNotIn('internal_value', json.dumps(result))
        permissions = self.research.page(result['snapshot_id'], 'test', section='permissions')
        self.assertEqual(permissions['entries'][0]['name'], 'ohos.permission.INTERNET')
        modules = self.research.page(result['snapshot_id'], 'test', section='modules')
        self.assertEqual(modules['entries'][0]['ability_count'], 1)

    def test_missing_application_is_rejected(self):
        with self.assertRaises(ValueError):
            self.collect('application-details', bundle='missing.app')
        self.application_provider.details.assert_not_called()

    def test_memory_maps_preserve_addresses_and_filter_metadata_only(self):
        result, update = self.collect('memory-maps', pid=1, view='Executable', query='init')
        self.assertEqual(result['total'], 1)
        row = result['entries'][0]
        self.assertEqual(row['start'], '0x100000000000001')
        self.assertEqual(row['size'], 4096)
        self.assertEqual(result['metadata']['mapped_bytes'], 8192)
        self.assertIs(update.snapshot, self.maps)
        self.memory_provider.dump_region.assert_not_called()
        self.assertEqual(self.collect('memory-maps', pid=1, query='missing')[0]['total'], 0)

    def test_missing_or_changed_memory_process_is_rejected(self):
        self.memory_provider.resolve_process.side_effect = ValueError('Process 999 is not running')
        with self.assertRaises(ValueError):
            self.collect('memory-maps', pid=999)
        self.memory_provider.load_maps.assert_not_called()
        self.memory_provider.resolve_process.side_effect = [self.memory_process, replace(self.memory_process, name='other')]
        with self.assertRaisesRegex(RuntimeError, 'changed'):
            self.collect('memory-maps', pid=1)

    def test_sockets_use_provider_filters_without_starting_capture(self):
        result, update = self.collect('sockets', view='TCP', query='443')
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['entries'][0]['remote'], '1.1.1.1:443')
        self.assertEqual(result['metadata']['source_total'], 2)
        self.assertIs(update.snapshot, self.sockets)
        self.network_provider.start_capture.assert_not_called()
        self.assertEqual(self.collect('sockets', view='UDP')[0]['total'], 0)

    def test_properties_preserve_sources_and_namespace_filter(self):
        result, update = self.collect('properties', query='selinux', view='Security')
        self.assertEqual(result['entries'][0]['value'], 'Permissive')
        self.assertEqual(result['metadata']['sources'], list(self.properties.sources))
        self.assertIs(update.snapshot, self.properties)
        self.assertEqual(self.collect('properties', query='missing')[0]['total'], 0)

    def test_extended_queries_validate_before_using_providers(self):
        cases = [('memory-maps', {'pid': True}), ('memory-maps', {'pid': 0}),
                 ('memory-maps', {'pid': 1, 'view': 'Dump'}), ('sockets', {'view': 'QUIC'}),
                 ('properties', {'view': 'Write'}), ('properties', {'query': 'bad\x00value'})]
        for action, arguments in cases:
            with self.subTest(action=action, arguments=arguments), self.assertRaises(ValueError):
                self.collect(action, **arguments)
        self.backend.memory_inspector.assert_not_called()
        self.backend.network_monitor.assert_not_called()
        self.backend.load_system_properties.assert_not_called()

    def test_extended_queries_share_pagination_runtime_and_expiry(self):
        for action, arguments in [('memory-maps', {'pid': 1}), ('sockets', {}), ('properties', {})]:
            with self.subTest(action=action):
                result, _ = self.collect(action, **arguments)
                page = self.research.page(result['snapshot_id'], 'test', limit=1)
                self.assertEqual(page['next_offset'], 1)
                self.assertEqual(len(page['entries']), 1)
                self.research._records[result['snapshot_id']] = replace(
                    self.research._records[result['snapshot_id']], expires_at=0)
                with self.assertRaises(ValueError):
                    self.research.page(result['snapshot_id'], 'test')

    def test_extended_gui_updates_only_match_current_view_and_process(self):
        with (patch('gui.imgui_app.GuiStore', return_value=self.store),
              patch('gui.imgui_app.EmulatorBackend', return_value=self.backend),
              patch.object(HarmonyEmulatorApp, '_request_status')):
            app = HarmonyEmulatorApp()
        app.mcp_controller.guest.research = self.research
        app._toast = Mock()
        app.modal_name = 'Research Tool'
        for action, key, attribute, busy, arguments in [
            ('sockets', 'network', 'network_snapshot', 'network_busy', {}),
            ('properties', 'properties', 'property_snapshot', 'properties_busy', {}),
            ('memory-maps', 'memory', 'memory_snapshot', 'memory_busy', {'pid': 1}),
        ]:
            with self.subTest(action=action):
                result, update = self.collect(action, **arguments)
                app.modal_payload = (RESEARCH_TOOL_BY_KEY[key], self.instance)
                app.memory_processes = (self.memory_process,)
                app.memory_process_index = 0
                payload = {'instance_id': 'test', 'result': result}
                setattr(app, busy, True)
                app._apply_mcp_research(payload, update)
                self.assertIsNone(getattr(app, attribute))
                setattr(app, busy, False)
                app._apply_mcp_research(payload, update)
                self.assertIs(getattr(app, attribute), update.snapshot)
        result, update = self.collect('memory-maps', pid=1)
        app.memory_snapshot = None
        app.memory_processes = (replace(self.memory_process, pid=2),)
        app._apply_mcp_research({'instance_id': 'test', 'result': result}, update)
        self.assertIsNone(app.memory_snapshot)

    def test_logs_filter_buffered_events_without_changing_the_stream(self):
        result, update = self.collect('logs', source='Kernel', level='ERROR', query='failure')
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['entries'][0]['tag'], 'test')
        self.assertEqual(result['metadata']['provider_dropped'], 3)
        self.assertEqual(result['metadata']['state'], 'Running')
        self.assertEqual(result['metadata']['source_total'], 2)
        self.assertIsNone(update)
        self.backend.harmony_log_snapshot.assert_called_once_with(expected_runtime=self.runtime)
        self.assertEqual(self.collect('logs', source='Services')[0]['total'], 0)

    def test_syscalls_include_decoding_and_lossless_registers(self):
        result, update = self.collect('syscalls', category='File I/O', pid=1, query='read')
        row = result['entries'][0]
        self.assertEqual(row['raw_arguments'][1], '0x100000000000001')
        self.assertEqual(row['result'], '-9')
        self.assertIn('EBADF', row['decoded_result'])
        self.assertFalse(row['pending'])
        self.assertIn('fd=', row['arguments'])
        self.assertIsNone(update)
        self.assertEqual(self.collect('syscalls', pid=2)[0]['total'], 0)
        self.assertEqual(self.collect('syscalls', category='Network')[0]['total'], 0)
        self.backend.syscall_trace_snapshot.assert_called_with(expected_runtime=self.runtime)

    def test_kernel_event_query_uses_existing_filters_and_reports_enabled_events(self):
        result, update = self.collect('kernel-events', category='IPC', query='transaction')
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['entries'][0]['name'], 'binder_transaction')
        self.assertEqual(result['metadata']['enabled_events'], list(self.kernel_events.enabled_events))
        self.assertEqual(result['metadata']['provider_dropped'], 8)
        self.assertIsNone(update)
        self.backend.kernel_event_snapshot.assert_called_once_with(expected_runtime=self.runtime)
        self.assertEqual(self.collect('kernel-events', category='Memory')[0]['total'], 0)

    def test_kernel_event_window_and_pages_are_stable(self):
        self.backend.kernel_event_snapshot.return_value = replace(self.kernel_events, events=tuple(
            replace(self.kernel_events.events[0], timestamp=float(index)) for index in range(10005)))
        result, _ = self.collect('kernel-events')
        self.assertEqual(result['metadata']['window_omitted'], 5)
        self.assertEqual(result['entries'][0]['timestamp'], 5.0)
        self.backend.kernel_event_snapshot.return_value = replace(self.kernel_events, events=())
        page = self.research.page(result['snapshot_id'], 'test', offset=9999)
        self.assertEqual(page['entries'][0]['timestamp'], 10004.0)

    def test_unknown_kernel_category_is_rejected_before_reading_provider(self):
        with self.assertRaises(ValueError):
            self.collect('kernel-events', category='All syscalls')
        self.backend.kernel_event_snapshot.assert_not_called()

    def test_pending_syscalls_are_not_reported_as_successful(self):
        self.backend.syscall_trace_snapshot.return_value = replace(
            self.trace, events=(replace(self.syscall, result=None, duration_us=None),))
        result, _ = self.collect('syscalls')
        self.assertTrue(result['entries'][0]['pending'])
        self.assertIsNone(result['entries'][0]['result'])

    def test_stream_arguments_fail_before_snapshot_access(self):
        for action, arguments in [('logs', {'source': 'Shell'}), ('logs', {'level': 'TRACE'}),
                                  ('syscalls', {'category': 'Unknown'}), ('syscalls', {'pid': True}),
                                  ('syscalls', {'pid': -1})]:
            with self.subTest(action=action, arguments=arguments), self.assertRaises(ValueError):
                self.collect(action, **arguments)
        self.backend.harmony_log_snapshot.assert_not_called()
        self.backend.syscall_trace_snapshot.assert_not_called()

    def test_stream_snapshot_pages_do_not_change_when_provider_events_change(self):
        result, _ = self.collect('syscalls')
        self.syscall.result = 7
        self.syscall.arguments = (0, 0, 0)
        page = self.research.page(result['snapshot_id'], 'test')
        self.assertEqual(page['entries'][0]['result'], '-9')
        self.assertEqual(page['entries'][0]['raw_arguments'][0], '0x3')

    def test_stream_window_reports_omitted_events_and_keeps_latest_matches(self):
        self.backend.harmony_log_snapshot.return_value = replace(self.logs, events=tuple(
            replace(self.logs.events[0], message=f'entry {index}') for index in range(10_005)))
        result, _ = self.collect('logs')
        self.assertEqual(result['total'], 10_000)
        self.assertEqual(result['metadata']['matched'], 10_005)
        self.assertEqual(result['metadata']['window_omitted'], 5)
        self.assertEqual(result['entries'][0]['message'], 'entry 5')
        last = self.research.page(result['snapshot_id'], 'test', offset=9999)
        self.assertEqual(last['entries'][0]['message'], 'entry 10004')

    def test_backend_rejects_stream_buffers_from_another_runtime(self):
        for provider_name, runtime_name, method in [
            ('_harmony_logs', '_harmony_logs_runtime', EmulatorBackend.harmony_log_snapshot),
            ('_syscall_trace', '_syscall_trace_runtime', EmulatorBackend.syscall_trace_snapshot),
            ('_kernel_events', '_kernel_events_runtime', EmulatorBackend.kernel_event_snapshot),
        ]:
            with self.subTest(provider=provider_name):
                provider = Mock()
                setattr(self.backend, provider_name, provider)
                setattr(self.backend, runtime_name, replace(self.runtime, process_started_at=50))
                with self.assertRaisesRegex(RuntimeError, 'another runtime'):
                    method(self.backend, expected_runtime=self.runtime)
                provider.snapshot.assert_not_called()
                setattr(self.backend, runtime_name, self.runtime)
                self.assertIs(method(self.backend, expected_runtime=self.runtime), provider.snapshot.return_value)

    def test_unstarted_streams_return_stopped_empty_snapshots(self):
        for method in (EmulatorBackend.harmony_log_snapshot, EmulatorBackend.syscall_trace_snapshot, EmulatorBackend.kernel_event_snapshot):
            result = method(self.backend, expected_runtime=self.runtime)
            self.assertEqual(result.state, 'Stopped')
            self.assertEqual(result.events, ())

    def test_manual_stream_starts_record_the_runtime_origin(self):
        binary = self.root / 'hdc'
        binary.touch()
        for provider_class, method, origin, arguments in (
            ('HarmonyLogProvider', 'start_harmony_logs', '_harmony_logs_runtime', ('Kernel',)),
            ('TracefsProvider', 'start_syscall_trace', '_syscall_trace_runtime', ('', 'File I/O')),
            ('KernelEventProvider', 'start_kernel_events', '_kernel_events_runtime', ('', 'Process')),
        ):
            with self.subTest(provider=provider_class), \
                 patch.object(EmulatorBackend, 'hdc_binary', new_callable=PropertyMock, return_value=binary), \
                 patch('gui.backend.' + provider_class) as provider:
                getattr(self.backend, method)(*arguments, Mock())
                self.assertIs(getattr(self.backend, origin), self.runtime)
                provider.return_value.start.assert_called_once_with(*arguments)

    def test_legacy_gui_snapshot_calls_do_not_require_runtime_origin(self):
        for provider_name, method in (
            ('_harmony_logs', EmulatorBackend.harmony_log_snapshot),
            ('_syscall_trace', EmulatorBackend.syscall_trace_snapshot),
            ('_kernel_events', EmulatorBackend.kernel_event_snapshot),
        ):
            with self.subTest(provider=provider_name):
                provider = Mock()
                setattr(self.backend, provider_name, provider)
                self.assertIs(method(self.backend), provider.snapshot.return_value)


    def test_pagination_uses_one_stable_snapshot(self):
        self.process_provider.load.return_value = replace(self.processes, processes=tuple(replace(self.process, pid=n + 1) for n in range(105)))
        result, _ = self.collect('processes')
        self.assertEqual(len(result['entries']), 50)
        self.assertEqual(result['next_offset'], 50)
        last = self.research.page(result['snapshot_id'], 'test', offset=100)
        self.assertEqual(len(last['entries']), 5)
        self.assertIsNone(last['next_offset'])
        self.process_provider.load.assert_called_once()

    def test_page_size_is_bounded_even_with_multibyte_fields(self):
        process = replace(self.process, command='\U0001f600' * 1000, name='a' * 1000, user='b' * 1000)
        self.process_provider.load.return_value = replace(self.processes, processes=tuple(replace(process, pid=n + 1) for n in range(100)))
        result, _ = self.collect('processes')
        result = self.research.page(result['snapshot_id'], 'test', limit=100)
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False).encode()), MAX_PAGE_BYTES)
        self.assertLess(len(result['entries']), 100)
        self.assertIn('command', result['entries'][0]['truncated_fields'])
        self.assertEqual(result['next_offset'], len(result['entries']))

    def test_invalid_pagination_and_sections_are_rejected(self):
        result, _ = self.collect('processes')
        for arguments in ({'limit': 0}, {'limit': 101}, {'offset': -1}, {'limit': True}, {'section': 'raw'}):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                self.research.page(result['snapshot_id'], 'test', **arguments)

    def test_results_are_bound_to_instance_runtime_and_expiry(self):
        result, _ = self.collect('processes')
        key = result['snapshot_id']
        with self.assertRaises(ValueError):
            self.research.page(key, 'other-instance')
        self.runtime = replace(self.runtime, pid=11)
        with self.assertRaises(RuntimeError):
            self.research.page(key, 'test')
        self.research._records[key] = replace(self.research._records[key], expires_at=0)
        with self.assertRaises(ValueError):
            self.research.page(key, 'test')

    def test_result_cache_has_a_fixed_capacity(self):
        first, _ = self.collect('processes')
        for _ in range(6):
            self.collect('processes')
        self.assertEqual(len(self.research._records), 6)
        with self.assertRaises(ValueError):
            self.research.page(first['snapshot_id'], 'test')

    def test_results_above_the_entry_limit_are_not_cached(self):
        self.process_provider.load.return_value = replace(
            self.processes, processes=tuple(replace(self.process, pid=n + 1) for n in range(10_001)))
        with self.assertRaisesRegex(RuntimeError, 'entry limit'):
            self.collect('processes')
        self.assertEqual(len(self.research._records), 0)

    def test_clearing_results_invalidates_previously_returned_ids(self):
        result, _ = self.collect('processes')
        self.research.clear()
        with self.assertRaisesRegex(ValueError, 'expired'):
            self.research.page(result['snapshot_id'], 'test')

    def test_research_runs_through_the_guest_operation_queue(self):
        guest = GuestOperations(self.backend, self.store, Mock())
        try:
            operation = guest.submit('processes', 'test', query='init')
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                result = guest.operation(operation['operation_id'])
                if result['state'] != 'Running':
                    break
                time.sleep(0.005)
            self.assertEqual(result['state'], 'Succeeded', result['error'])
            self.assertEqual(result['result']['entries'][0]['pid'], 1)
        finally:
            guest.close()

    def test_gui_update_respects_current_target_and_busy_state(self):
        result, update = self.collect('processes')
        with (patch('gui.imgui_app.GuiStore', return_value=self.store),
              patch('gui.imgui_app.EmulatorBackend', return_value=self.backend),
              patch.object(HarmonyEmulatorApp, '_request_status')):
            app = HarmonyEmulatorApp()
        app.mcp_controller.guest.research = self.research
        app.modal_name = 'Research Tool'
        app.modal_payload = (RESEARCH_TOOL_BY_KEY['processes'], self.instance)
        payload = {'instance_id': 'test', 'result': result}
        app.process_busy = True
        app._apply_mcp_research(payload, update)
        self.assertIsNone(app.process_snapshot)
        app.process_busy = False
        app._apply_mcp_research({'instance_id': 'other', 'result': result}, update)
        self.assertIsNone(app.process_snapshot)
        app._apply_mcp_research(payload, update)
        self.assertIs(app.process_snapshot, self.processes)
        self.assertEqual(len(app.processes_filtered), 1)


if __name__ == '__main__':
    unittest.main()
