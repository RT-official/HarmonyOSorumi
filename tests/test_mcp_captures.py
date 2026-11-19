from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock

from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.harmony_logs import HarmonyLogSnapshot
from gui.mcp_guest import GuestOperations
from gui.store import GuiStore, InstanceRecord
from gui.syscall_trace import TraceSnapshot
from gui.kernel_events import KernelEventSnapshot


class CaptureTests(unittest.TestCase):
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
        self.changed = Mock()
        self.providers = {}

        def start(kind, callback):
            snapshot = {'logs': HarmonyLogSnapshot('Starting', (), 0, 0, ('Hilog',), ''),
                        'syscalls': TraceSnapshot('Starting', (), 0, 0, ''),
                        'kernel-events': KernelEventSnapshot('Starting', (), 0, 0, (), '')}[kind]
            provider = Mock()
            provider.snapshot.side_effect = lambda: snapshot
            def state(value):
                nonlocal snapshot
                snapshot = replace(snapshot, state=value)
                callback()
            provider.pause.side_effect = lambda: state('Paused')
            provider.resume.side_effect = lambda: state('Running')
            provider.stop.side_effect = lambda: state('Stopped')
            provider.set_state = state
            self.providers[kind] = provider
            attribute = {'logs': '_harmony_logs', 'syscalls': '_syscall_trace', 'kernel-events': '_kernel_events'}[kind]
            setattr(self.backend, attribute, provider)
            setattr(self.backend, f'{attribute}_runtime', self.runtime)

        self.backend._start_harmony_logs = Mock(side_effect=lambda source, callback: start('logs', callback))
        self.backend._start_syscall_trace = Mock(side_effect=lambda process, category, callback: start('syscalls', callback))
        self.backend._start_kernel_events = Mock(side_effect=lambda process, category, callback: start('kernel-events', callback))

    def control(self, kind, action, **arguments):
        if kind == 'kernel-events' and action == 'start':
            arguments.setdefault('category', 'All events')
        with self.backend.device_session(self.runtime):
            return self.backend.control_research_capture(kind, action, self.runtime, self.changed, **arguments)

    def test_start_returns_session_but_does_not_claim_provider_is_ready(self):
        for kind in ('logs', 'syscalls', 'kernel-events'):
            with self.subTest(kind=kind):
                result = self.control(kind, 'start')
                self.assertEqual(len(result['session_id']), 32)
                self.assertEqual(result['state'], 'Starting')
                self.assertEqual(result['kind'], kind)

    def test_owned_session_pause_resume_stop_and_idempotent_stop(self):
        for kind in ('logs', 'syscalls', 'kernel-events'):
            with self.subTest(kind=kind):
                session = self.control(kind, 'start')['session_id']
                provider = self.providers[kind]
                provider.set_state('Running')
                self.assertEqual(self.control(kind, 'pause', session_id=session)['state'], 'Paused')
                self.assertEqual(self.control(kind, 'resume', session_id=session)['state'], 'Running')
                self.assertEqual(self.control(kind, 'stop', session_id=session)['state'], 'Stopped')
                self.assertEqual(self.control(kind, 'stop', session_id=session)['state'], 'Stopped')
                provider.stop.assert_called_once()
                self.assertEqual(self.control(kind, 'status', session_id=session)['state'], 'Stopped')

    def test_start_does_not_replace_an_active_manual_session(self):
        self.backend.start_harmony_logs('Hilog', self.changed)
        original = self.providers['logs']
        with self.assertRaisesRegex(RuntimeError, 'already active'):
            self.control('logs', 'start')
        self.assertIs(self.backend._harmony_logs, original)
        original.stop.assert_not_called()
        with self.assertRaises(ValueError):
            self.control('logs', 'stop', session_id='a' * 32)
        original.stop.assert_not_called()

    def test_unknown_session_or_replaced_provider_is_never_controlled(self):
        session = self.control('logs', 'start')['session_id']
        original = self.providers['logs']
        with self.assertRaises(ValueError):
            self.control('logs', 'stop', session_id='b' * 32)
        self.backend.start_harmony_logs('Kernel', self.changed)
        replacement = self.providers['logs']
        with self.assertRaises(ValueError):
            self.control('logs', 'stop', session_id=session)
        original.stop.assert_not_called()
        replacement.stop.assert_not_called()

    def test_runtime_generation_and_kind_are_bound_to_session(self):
        session = self.control('syscalls', 'start')['session_id']
        with self.assertRaises(ValueError):
            self.control('logs', 'stop', session_id=session)
        self.runtime = replace(self.runtime, process_started_at=200)
        with self.assertRaisesRegex(RuntimeError, 'another runtime'):
            self.control('syscalls', 'stop', session_id=session)
        self.providers['syscalls'].stop.assert_not_called()

    def test_new_session_rotates_id_and_invalidates_old_controls(self):
        old = self.control('logs', 'start')['session_id']
        self.control('logs', 'stop', session_id=old)
        current = self.control('logs', 'start')['session_id']
        self.assertNotEqual(old, current)
        replacement = self.providers['logs']
        with self.assertRaises(ValueError):
            self.control('logs', 'stop', session_id=old)
        replacement.stop.assert_not_called()

    def test_invalid_state_transitions_do_not_touch_provider(self):
        session = self.control('syscalls', 'start')['session_id']
        for action in ('pause', 'resume'):
            with self.subTest(action=action), self.assertRaises(RuntimeError):
                self.control('syscalls', action, session_id=session)
        self.providers['syscalls'].pause.assert_not_called()
        self.providers['syscalls'].resume.assert_not_called()

    def test_failed_session_exposes_error_in_status(self):
        session = self.control('logs', 'start')['session_id']
        self.providers['logs'].snapshot.side_effect = lambda: HarmonyLogSnapshot('Failed', (), 0, 0, (), 'HDC disconnected')
        result = self.control('logs', 'status', session_id=session)
        self.assertEqual(result['state'], 'Failed')
        self.assertEqual(result['error'], 'HDC disconnected')

    def test_capture_lock_rejects_concurrent_gui_start_without_blocking(self):
        held, release = threading.Event(), threading.Event()
        def owner():
            with self.backend.capture_access():
                held.set()
                release.wait(3)
        thread = threading.Thread(target=owner)
        thread.start()
        try:
            self.assertTrue(held.wait(2))
            with self.assertRaisesRegex(RuntimeError, 'capture operation'):
                self.backend.start_harmony_logs('Hilog', self.changed)
            with self.assertRaisesRegex(RuntimeError, 'capture operation'):
                self.control('syscalls', 'start')
            self.backend._start_harmony_logs.assert_not_called()
        finally:
            release.set()
            thread.join(3)

    def test_capture_arguments_are_validated_before_queueing(self):
        guest = GuestOperations(self.backend, self.store, Mock())
        self.addCleanup(guest.close)
        cases = [('start-logs', {'source': 'Shell'}), ('start-syscalls', {'category': 'Unknown'}),
                 ('start-kernel-events', {'category': 'All syscalls'}), ('start-kernel-events', {'process_filter': '0'}),
                 ('start-syscalls', {'process_filter': '1\nreboot'}), ('start-syscalls', {'process_filter': '0'}),
                 ('start-syscalls', {'process_filter': 'a' * 257}),
                 ('control-capture', {'kind': 'logs', 'action': 'clear', 'session_id': 'a' * 32}),
                 ('control-capture', {'kind': 'logs', 'action': 'stop', 'session_id': 'unknown'})]
        for action, arguments in cases:
            with self.subTest(action=action, arguments=arguments), self.assertRaises(ValueError):
                guest.submit(action, 'test', **arguments)
        self.assertFalse(guest.busy)
        self.backend._start_harmony_logs.assert_not_called()
        self.backend._start_syscall_trace.assert_not_called()
        self.backend._start_kernel_events.assert_not_called()

    def test_guest_queue_returns_session_and_notifies_gui(self):
        guest = GuestOperations(self.backend, self.store, Mock(), self.changed)
        try:
            operation = guest.submit('start-syscalls', 'test', process_filter='1', category='File I/O')
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                result = guest.operation(operation['operation_id'])
                if result['state'] != 'Running':
                    break
                time.sleep(0.005)
            self.assertEqual(result['state'], 'Succeeded', result['error'])
            self.assertEqual(result['result']['state'], 'Starting')
            self.assertTrue(result['result']['session_id'])
            self.changed.assert_called_with('syscalls')
            self.assertEqual(self.backend._start_syscall_trace.call_args.args[:2], ('1', 'File I/O'))
        finally:
            guest.close()


if __name__ == '__main__':
    unittest.main()
