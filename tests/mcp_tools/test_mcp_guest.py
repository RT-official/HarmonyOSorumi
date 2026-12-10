from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from gui.arkui_inspector import ArkUiBounds, ArkUiNode, ArkUiSnapshot
from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.mcp_guest import GuestOperations
from gui.store import GuiStore, InstanceRecord


class GuestTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.store = GuiStore(self.root)
        self.instance = InstanceRecord('test', 'Test device', str(self.root / 'test.ini'))
        self.store.upsert_instance(self.instance)
        self.backend = EmulatorBackend(self.root, self.store)
        self.runtime = RuntimeSnapshot(True, pid=10, config=self.instance.config, bootstrap='Ready', process_started_at=100)
        self.backend.runtime_snapshot = Mock(side_effect=lambda: self.runtime)
        self.node = ArkUiNode('0', '', 0, 0, 'TextInput', 'search', '', 'Search', 'test.app', '1',
                              ArkUiBounds(0, 0, 100, 40), True, True, True, False, False,
                              False, False, False, False, {})
        self.snapshot = ArkUiSnapshot('now', 'test.app', 1, (self.node,), {})
        self.provider = Mock()
        self.provider.inspect.return_value = self.snapshot
        self.backend.arkui_inspector = Mock(return_value=self.provider)
        self.capture = Mock()
        def screenshot(path):
            Image.new('RGB', (456, 976), '#cc1234').save(path)
            return path
        self.capture.capture_screen.side_effect = screenshot
        self.backend.input_recording = Mock(return_value=self.capture)
        self.completed = Mock()
        self.guest = GuestOperations(self.backend, self.store, self.completed)

    def tearDown(self):
        self.guest.close()
        deadline = time.monotonic() + 3
        while self.guest.busy and time.monotonic() < deadline:
            time.sleep(0.01)
        self.directory.cleanup()

    def wait(self, operation):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            result = self.guest.operation(operation['operation_id'])
            if result['state'] != 'Running':
                return result
            time.sleep(0.005)
        self.fail('Guest operation did not complete')

    def inspect(self):
        result = self.wait(self.guest.submit('inspect', 'test'))
        self.assertEqual(result['state'], 'Succeeded', result['error'])
        return result['result']['snapshot_id']

    def test_capture_returns_an_image_without_accepting_host_paths(self):
        result = self.wait(self.guest.submit('capture', 'test'))
        self.assertEqual(result['state'], 'Succeeded', result['error'])
        self.assertEqual(result['result']['width'], 456)
        self.assertNotIn('data', result['result'])
        image = self.guest.screenshot(result['operation_id'])
        self.assertTrue(image['data'].startswith(b'\x89PNG'))
        self.assertEqual(list((self.root / 'runtime/gui/mcp').iterdir()), [])
        with self.assertRaises(ValueError):
            self.guest.screenshot('/etc/passwd')

    def test_wrong_instance_is_rejected_before_any_guest_access(self):
        self.runtime = replace(self.runtime, config=str(self.root / 'other.ini'))
        for action in ('capture', 'inspect', 'stop'):
            with self.subTest(action=action), self.assertRaises(RuntimeError):
                self.guest.submit(action, 'test')
        self.capture.capture_screen.assert_not_called()
        self.provider.inspect.assert_not_called()

    def test_boot_preparation_blocks_ui_operations(self):
        self.runtime = replace(self.runtime, bootstrap='Preparing')
        with self.assertRaisesRegex(RuntimeError, 'preparation'):
            self.guest.submit('inspect', 'test')

    def test_node_pages_and_query_have_limits(self):
        self.provider.inspect.return_value = replace(self.snapshot, nodes=tuple(replace(self.node, key=str(n)) for n in range(105)))
        identifier = self.inspect()
        page = self.guest.nodes(identifier, 'test')
        self.assertEqual(len(page['nodes']), 50)
        self.assertEqual(page['next_offset'], 50)
        self.assertEqual(len(self.guest.nodes(identifier, 'test', 100)['nodes']), 5)
        self.assertEqual(self.guest.nodes(identifier, 'test', query='no-match')['total'], 0)
        for kwargs in ({'offset': -1}, {'limit': 101}, {'limit': True}, {'query': 'x' * 513}):
            with self.assertRaises(ValueError):
                self.guest.nodes(identifier, 'test', **kwargs)

    def test_layout_expires_after_its_deadline(self):
        identifier = self.inspect()
        self.guest._layouts[identifier] = replace(self.guest._layouts[identifier], expires_at=0)
        with self.assertRaisesRegex(ValueError, 'expired'):
            self.guest.nodes(identifier, 'test')

    def test_layout_is_bound_to_the_runtime_generation(self):
        identifier = self.inspect()
        self.runtime = replace(self.runtime, process_started_at=101)
        with self.assertRaisesRegex(RuntimeError, 'changed'):
            self.guest.nodes(identifier, 'test')

    def test_ui_action_rechecks_the_node_and_invalidates_the_tree(self):
        identifier = self.inspect()
        result = self.wait(self.guest.submit('ui-action', 'test', snapshot_id=identifier,
                                           node_key='0', action='input-text', text='hello'))
        self.assertEqual(result['state'], 'Succeeded', result['error'])
        self.provider.perform.assert_called_once_with(self.node, 'input-text', 'hello')
        self.assertEqual(self.provider.inspect.call_count, 2)
        with self.assertRaises(ValueError):
            self.guest.nodes(identifier, 'test')

    def test_changed_node_is_never_clicked(self):
        identifier = self.inspect()
        self.provider.inspect.return_value = replace(self.snapshot, nodes=(replace(self.node, text='Different component'),))
        result = self.wait(self.guest.submit('ui-action', 'test', snapshot_id=identifier, node_key='0', action='click'))
        self.assertEqual(result['state'], 'Failed')
        self.assertIn('component changed', result['error'])
        self.provider.perform.assert_not_called()

    def test_disabled_node_is_not_clicked(self):
        self.provider.inspect.return_value = replace(self.snapshot, nodes=(replace(self.node, enabled=False),))
        identifier = self.inspect()
        result = self.wait(self.guest.submit('ui-action', 'test', snapshot_id=identifier, node_key='0', action='click'))
        self.assertEqual(result['state'], 'Failed')
        self.provider.perform.assert_not_called()

    def test_text_cannot_be_entered_into_noneditable_nodes(self):
        self.provider.inspect.return_value = replace(self.snapshot, nodes=(replace(self.node, node_type='Text'),))
        identifier = self.inspect()
        result = self.wait(self.guest.submit('ui-action', 'test', snapshot_id=identifier,
                                           node_key='0', action='input-text', text='hello'))
        self.assertEqual(result['state'], 'Failed')
        self.provider.perform.assert_not_called()

    def test_invalid_actions_are_rejected_before_queueing(self):
        for arguments in ({'action': 'shell'}, {'action': 'input-text', 'text': ''},
                          {'action': 'input-text', 'text': 'x' * 4097}, {'action': 'click', 'text': '\x00'}):
            with self.subTest(action=arguments['action'], text_size=len(arguments.get('text', ''))), self.assertRaises(ValueError):
                self.guest.submit('ui-action', 'test', **arguments)
        self.assertFalse(self.guest.busy)

    def test_concurrent_guest_operations_are_rejected(self):
        entered, release = threading.Event(), threading.Event()
        def inspect(*_):
            entered.set()
            release.wait(2)
            return self.snapshot
        self.provider.inspect.side_effect = inspect
        operation = self.guest.submit('inspect', 'test')
        self.assertTrue(entered.wait(1))
        try:
            with self.assertRaisesRegex(RuntimeError, 'in progress'):
                self.guest.submit('capture', 'test')
            with self.assertRaisesRegex(RuntimeError, 'in progress'):
                self.backend.stop(Mock())
        finally:
            release.set()
        self.assertEqual(self.wait(operation)['state'], 'Succeeded')

    def test_capture_failure_is_reported_and_temporary_files_are_removed(self):
        self.capture.capture_screen.side_effect = RuntimeError('HDC disconnected')
        result = self.wait(self.guest.submit('capture', 'test'))
        self.assertEqual(result['state'], 'Failed')
        self.assertEqual(result['error'], 'HDC disconnected')
        self.assertFalse(self.guest.busy)
        self.assertEqual(list((self.root / 'runtime/gui/mcp').iterdir()), [])

    def test_first_incomplete_screenshot_is_retried_without_reusing_the_file(self):
        attempts = []
        def capture(path):
            attempts.append(path)
            if len(attempts) == 1:
                path.touch()
            else:
                Image.new('RGB', (20, 20)).save(path)
            return path
        self.capture.capture_screen.side_effect = capture
        result = self.wait(self.guest.submit('capture', 'test'))
        self.assertEqual(result['state'], 'Succeeded', result['error'])
        self.assertEqual(len(attempts), 2)
        self.assertNotEqual(attempts[0], attempts[1])

    def test_invalid_screenshots_have_a_bounded_retry_count(self):
        def capture(path):
            path.touch()
            return path
        self.capture.capture_screen.side_effect = capture
        result = self.wait(self.guest.submit('capture', 'test'))
        self.assertEqual(result['state'], 'Failed')
        self.assertEqual(self.capture.capture_screen.call_count, 3)

    def test_completion_waits_for_history_before_releasing_the_operation(self):
        recording, release = threading.Event(), threading.Event()
        original = self.store.add_activity
        def add_activity(*arguments):
            if arguments[1] == 'MCP guest operation completed':
                recording.set()
                if not release.wait(3):
                    raise RuntimeError('Test did not release history write')
            return original(*arguments)
        with patch.object(self.store, 'add_activity', side_effect=add_activity):
            operation = self.guest.submit('inspect', 'test')
            try:
                self.assertTrue(recording.wait(2))
                self.assertTrue(self.guest.busy)
                self.assertEqual(self.guest.operation(operation['operation_id'])['state'], 'Running')
                with self.assertRaisesRegex(RuntimeError, 'in progress'):
                    self.guest.submit('inspect', 'test')
            finally:
                release.set()
                result = self.wait(operation)
            self.assertEqual(result['state'], 'Succeeded')

    def test_completed_operations_are_bounded(self):
        for _ in range(18):
            self.wait(self.guest.submit('inspect', 'test'))
        self.assertEqual(len(self.guest._jobs), 16)
        self.assertEqual(len(self.guest._layouts), 4)

    def test_start_and_stop_report_real_completion(self):
        self.runtime = RuntimeSnapshot(False)
        def run_cli(arguments, callback, **_):
            self.runtime = RuntimeSnapshot(True, pid=12, config=self.instance.config, bootstrap='Preparing') if arguments[0] == 'start' else RuntimeSnapshot(False)
            callback(True, 'done')
        self.backend.run_cli = Mock(side_effect=run_cli)
        start = self.wait(self.guest.submit('start', 'test'))
        self.assertEqual(start['state'], 'Succeeded', start['error'])
        self.assertFalse(start['result']['bootstrap_complete'])
        stop = self.wait(self.guest.submit('stop', 'test'))
        self.assertEqual(stop['state'], 'Succeeded', stop['error'])
        self.assertFalse(stop['result']['running'])

    def test_ready_bootstrap_does_not_claim_guest_boot_completion(self):
        self.runtime = RuntimeSnapshot(False)
        def run_cli(arguments, callback, **_):
            self.runtime = RuntimeSnapshot(True, pid=12, config=self.instance.config, bootstrap='Ready')
            callback(True, 'done')
        self.backend.run_cli = Mock(side_effect=run_cli)
        start = self.wait(self.guest.submit('start', 'test'))
        self.assertEqual(start['state'], 'Succeeded', start['error'])
        self.assertTrue(start['result']['bootstrap_complete'])
        self.assertNotIn('boot_complete', start['result'])

    def test_stop_cannot_target_a_replaced_runtime(self):
        expected = self.runtime
        self.runtime = replace(self.runtime, pid=11)
        self.backend.stop_http_proxy = Mock()
        with self.assertRaises(RuntimeError):
            self.backend.stop(Mock(), expected_runtime=expected)
        self.backend.stop_http_proxy.assert_not_called()
        with self.backend.device_access():
            pass

    def test_start_guard_remains_held_until_the_callback(self):
        self.runtime = RuntimeSnapshot(False)
        self.backend.run_cli = Mock()
        callback = Mock()
        self.backend.start(self.instance, callback)
        with self.assertRaises(RuntimeError):
            self.backend.start(self.instance, Mock())
        with self.assertRaises(RuntimeError):
            with self.backend.device_access():
                pass
        completed = self.backend.run_cli.call_args.args[1]
        completed(False, 'boot failed')
        callback.assert_called_once_with(False, 'boot failed')
        with self.backend.device_access():
            pass

    def test_unknown_targets_and_closed_controller_are_rejected(self):
        with self.assertRaises(ValueError):
            self.guest.submit('capture', 'unknown')
        self.guest.close()
        with self.assertRaises(RuntimeError):
            self.guest.submit('capture', 'test')

    def test_record_write_failure_does_not_leave_the_device_locked(self):
        self.runtime = RuntimeSnapshot(False)
        self.backend.run_cli = Mock()
        callback = Mock()
        self.backend.start(self.instance, callback)
        completed = self.backend.run_cli.call_args.args[1]
        with patch.object(self.store, 'mark_started', side_effect=OSError('disk full')):
            completed(True, 'started')
        self.assertTrue(callback.call_args.args[0])
        self.assertIn('disk full', callback.call_args.args[1])
        with self.backend.device_access():
            pass

    def test_old_duplicate_callback_cannot_release_a_new_device_operation(self):
        self.runtime = RuntimeSnapshot(False)
        self.backend.run_cli = Mock()
        self.backend.start(self.instance, Mock())
        first = self.backend.run_cli.call_args.args[1]
        first(False, 'failed')
        self.backend.start(self.instance, Mock())
        second = self.backend.run_cli.call_args.args[1]
        first(False, 'duplicate')
        with self.assertRaises(RuntimeError):
            with self.backend.device_access():
                pass
        second(False, 'failed')
        with self.backend.device_access():
            pass

    def test_cli_timeout_reports_failure_and_releases_the_device_lock(self):
        import subprocess
        self.runtime = RuntimeSnapshot(False)
        completed = threading.Event()
        result = []
        def callback(success, output):
            result.append((success, output))
            completed.set()
        with patch('gui.backend.subprocess.run', side_effect=subprocess.TimeoutExpired('harmony start', 120)):
            self.backend.start(self.instance, callback)
            self.assertTrue(completed.wait(1))
        self.assertFalse(result[0][0])
        with self.backend.device_access():
            pass


if __name__ == '__main__':
    unittest.main()
