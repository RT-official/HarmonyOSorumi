from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.store import GuiStore, InstanceRecord


class DeviceAccessTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = GuiStore(self.root)
        self.instance = InstanceRecord('test', 'Test device', str(self.root / 'device.json'))
        self.store.upsert_instance(self.instance)
        self.backend = EmulatorBackend(self.root, self.store)
        self.runtime = RuntimeSnapshot(False)
        self.backend.runtime_snapshot = Mock(side_effect=lambda: self.runtime)
        self.backend.run_cli = Mock()

    def active_runtime(self):
        return RuntimeSnapshot(True, pid=10, config=self.instance.config, hdc_port=8713,
                               bootstrap='Ready', process_started_at=100)

    def test_start_holds_the_guard_until_completion(self):
        callback = Mock()
        self.backend.start(self.instance, callback)
        self.assertTrue(self.backend.device_busy)
        with self.assertRaisesRegex(RuntimeError, 'in progress'):
            self.backend.start(self.instance, Mock())
        with self.assertRaisesRegex(RuntimeError, 'in progress'):
            self.backend.stop(Mock())
        with self.assertRaisesRegex(RuntimeError, 'in progress'):
            with self.backend.device_access():
                pass
        self.assertEqual(self.backend.run_cli.call_args.kwargs['timeout'], 120.0)
        self.backend.run_cli.call_args.args[1](False, 'boot failed')
        callback.assert_called_once_with(False, 'boot failed')
        self.assertFalse(self.backend.device_busy)

    def test_start_continues_when_activity_history_cannot_be_written(self):
        callback = Mock()
        with patch.object(self.store, 'add_activity', side_effect=OSError('history unavailable')):
            self.backend.start(self.instance, callback)
            self.backend.run_cli.call_args.args[1](True, 'started')
        success, output = callback.call_args.args
        self.assertTrue(success)
        self.assertIn('history unavailable', output)
        self.assertFalse(self.backend.device_busy)

    def test_stop_continues_after_capture_cleanup_fails(self):
        callback = Mock()
        with patch.object(self.backend, 'stop_network_capture', side_effect=RuntimeError('QMP unavailable')), patch.object(
            self.backend, 'stop_syscall_trace'
        ) as stop_trace:
            self.backend.stop(callback)
        stop_trace.assert_called_once_with()
        arguments, complete = self.backend.run_cli.call_args.args
        self.assertEqual(arguments, ['stop'])
        complete(True, 'stopped')
        success, output = callback.call_args.args
        self.assertTrue(success)
        self.assertIn('QMP unavailable', output)
        self.assertFalse(self.backend.device_busy)

    def test_start_rejects_an_already_running_device(self):
        self.runtime = self.active_runtime()
        with self.assertRaisesRegex(RuntimeError, 'already running'):
            self.backend.start(self.instance, Mock())
        self.backend.run_cli.assert_not_called()
        self.assertFalse(self.backend.device_busy)

    def test_access_releases_the_guard_after_an_exception(self):
        with self.assertRaisesRegex(ValueError, 'failed'):
            with self.backend.device_access():
                self.assertTrue(self.backend.device_busy)
                raise ValueError('failed')
        self.assertFalse(self.backend.device_busy)

    def test_manual_device_actions_share_the_operation_guard(self):
        destination = self.root / 'screen.png'
        operations = [
            lambda: self.backend.inspect_arkui(),
            lambda: self.backend.perform_arkui_action(None, 'click'),
            lambda: self.backend.set_arkui_property(None, 'text', 'value'),
            lambda: self.backend.capture_arkui_node(None, destination),
            lambda: self.backend.replay_input_events([]),
            lambda: self.backend.capture_screen(destination),
            lambda: self.backend.create_snapshot('test', 'snapshot', ''),
            lambda: self.backend.restore_snapshot('test', None),
            lambda: self.backend.delete_snapshot('test', None),
            lambda: self.backend.apply_provisioning_profile(None),
        ]
        with patch.object(self.backend, 'arkui_inspector') as arkui, \
             patch.object(self.backend, 'input_recording') as recording, \
             patch.object(self.backend, 'snapshot_provider') as snapshots, \
             patch.object(self.backend, '_apply_provisioning_profile') as provisioning:
            with self.backend.device_access():
                for index, operation in enumerate(operations):
                    with self.subTest(operation=index), self.assertRaisesRegex(RuntimeError, 'in progress'):
                        operation()
        for provider in (arkui, recording, snapshots, provisioning):
            provider.assert_not_called()

    def test_synchronous_start_failure_releases_the_guard(self):
        self.backend.run_cli.side_effect = OSError('Cannot start CLI')
        with self.assertRaisesRegex(OSError, 'Cannot start CLI'):
            self.backend.start(self.instance, Mock())
        self.assertFalse(self.backend.device_busy)

    def test_history_write_failure_does_not_leave_the_device_locked(self):
        callback = Mock()
        self.backend.start(self.instance, callback)
        completed = self.backend.run_cli.call_args.args[1]
        with patch.object(self.store, 'mark_started', side_effect=OSError('disk full')):
            completed(True, 'started')
        self.assertTrue(callback.call_args.args[0])
        self.assertIn('disk full', callback.call_args.args[1])
        self.assertFalse(self.backend.device_busy)

    def test_duplicate_callback_cannot_release_a_new_operation(self):
        callback = Mock()
        self.backend.start(self.instance, callback)
        first = self.backend.run_cli.call_args.args[1]
        first(False, 'failed')
        self.backend.start(self.instance, Mock())
        second = self.backend.run_cli.call_args.args[1]
        first(False, 'duplicate')
        self.assertTrue(self.backend.device_busy)
        callback.assert_called_once_with(False, 'failed')
        second(False, 'failed')
        self.assertFalse(self.backend.device_busy)

    def test_stop_rejects_a_replaced_runtime_before_cleanup(self):
        expected = self.active_runtime()
        self.runtime = replace(expected, process_started_at=200)
        with patch.object(self.backend, 'stop_http_proxy') as stop_proxy:
            with self.assertRaisesRegex(RuntimeError, 'active device changed'):
                self.backend.stop(Mock(), expected_runtime=expected)
        stop_proxy.assert_not_called()
        self.backend.run_cli.assert_not_called()
        self.assertFalse(self.backend.device_busy)

    def test_runtime_identity_detects_each_target_change(self):
        expected = self.active_runtime()
        for changes in ({'pid': 11}, {'process_started_at': 200}, {'hdc_port': 8714},
                        {'config': str(self.root / 'another.json')}, {'running': False}):
            with self.subTest(changes=changes):
                self.runtime = replace(expected, **changes)
                with self.assertRaisesRegex(RuntimeError, 'active device changed'):
                    self.backend.require_runtime(expected)

    def test_device_session_checks_runtime_before_and_after_access(self):
        expected = self.active_runtime()
        with self.assertRaisesRegex(RuntimeError, 'active device changed'):
            with self.backend.device_session(expected):
                self.fail('Inactive runtime should not be accessed')
        self.assertFalse(self.backend.device_busy)
        self.runtime = expected
        with self.assertRaisesRegex(RuntimeError, 'active device changed'):
            with self.backend.device_session(expected):
                self.runtime = replace(expected, process_started_at=200)
        self.assertFalse(self.backend.device_busy)

    def test_runtime_identity_normalizes_config_paths(self):
        expected = self.active_runtime()
        self.runtime = replace(expected, config=str(self.root / 'nested' / '..' / 'device.json'))
        self.assertIs(self.backend.require_runtime(expected), self.runtime)

    def test_timeout_reports_failure_and_releases_the_guard(self):
        self.backend.run_cli = EmulatorBackend.run_cli.__get__(self.backend)
        completed, results = threading.Event(), []

        def callback(success, output):
            results.append((success, output))
            completed.set()

        with patch('gui.backend.subprocess.run', side_effect=subprocess.TimeoutExpired('harmony start', 120)) as run:
            self.backend.start(self.instance, callback)
            self.assertTrue(completed.wait(5), 'CLI timeout was not reported')
        self.assertFalse(results[0][0])
        self.assertEqual(run.call_args.kwargs['timeout'], 120.0)
        self.assertFalse(self.backend.device_busy)

    def test_snapshot_refreshes_a_reused_process_id(self):
        del self.backend.runtime_snapshot
        cached, current = Mock(), Mock()
        cached.is_running.return_value = False
        current.memory_info.return_value = SimpleNamespace(rss=1024)
        current.create_time.return_value = 200.0
        current.cpu_percent.return_value = 0.0
        self.backend._processes[10] = cached
        state = SimpleNamespace(pid=10, config_path=Path(self.instance.config), hdc_port=8713, qmp_port=9713)
        with patch('gui.backend.load_active_runtime_state', return_value=state), \
             patch('gui.backend.bootstrap_process_is_running', return_value=False), \
             patch('gui.backend.psutil.Process', return_value=current) as process:
            snapshot = self.backend.runtime_snapshot()
        process.assert_called_once_with(10)
        self.assertTrue(snapshot.running)
        self.assertEqual(snapshot.process_started_at, 200.0)
        self.assertIs(self.backend._processes[10], current)


if __name__ == '__main__':
    unittest.main()
