from dataclasses import replace
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.input_recording import InputEvent, InputRecordingProvider, RecordingSnapshot
from gui.mcp_research import ResearchQueries
from gui.screen_recording import ScreenRecordingSnapshot
from gui.store import GuiStore, InstanceRecord


class RecordingQueryTests(unittest.TestCase):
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
        self.touch = InputEvent(1, 'Touch', 'click', 20, 30, 20, 30, 50.0, 'Recorded', {'private': 'SECRET'})
        self.keyboard = InputEvent(2, 'Keyboard', 'home', None, None, None, None, 0.0, 'Recorded', {'text': 'PRIVATE INPUT'})
        self.input = RecordingSnapshot('Running', (self.touch, self.keyboard), time.monotonic() - 3, '')
        self.video = ScreenRecordingSnapshot('Recording', Path('/private/recording.mp4'), time.monotonic() - 3, 2.0, 60, 30, 1024, '')
        self.input_provider = Mock()
        self.input_provider.snapshot.return_value = self.input
        self.video_provider = Mock()
        self.video_provider.snapshot.return_value = self.video
        self.backend._input_recording = self.input_provider
        self.backend._screen_recording = self.video_provider
        self.backend._input_recording_runtime = self.runtime
        self.backend._screen_recording_runtime = self.runtime
        self.research = ResearchQueries(self.backend)

    def collect(self, action, **arguments):
        with self.backend.device_session(self.runtime):
            return self.research.collect(action, 'test', self.runtime, arguments)

    def test_state_is_read_only_and_excludes_output_path_and_raw_input(self):
        result, update = self.collect('recording-state')
        self.assertEqual([row['kind'] for row in result['entries']], ['input', 'screen'])
        self.assertEqual(result['entries'][0]['retained_events'], 2)
        self.assertEqual(result['entries'][1]['frames'], 60)
        self.assertNotIn('/private/', json.dumps(result))
        self.assertNotIn('SECRET', json.dumps(result))
        self.assertIsNone(update)
        self.input_provider.start.assert_not_called()
        self.input_provider.replay.assert_not_called()
        self.video_provider.start.assert_not_called()
        self.video_provider.export.assert_not_called()

    def test_event_modes_and_text_filters_use_normalized_fields(self):
        result, update = self.collect('input-events', query='click', mode='Touch only')
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['entries'][0]['start_x'], 20)
        self.assertNotIn('raw', result['entries'][0])
        self.assertNotIn('SECRET', json.dumps(result))
        self.assertFalse(result['metadata']['loss_statistics_available'])
        self.assertIsNone(update)
        self.assertEqual(self.collect('input-events', query='PRIVATE INPUT')[0]['total'], 0)
        self.assertEqual(self.collect('input-events', mode='Keyboard only')[0]['entries'][0]['action'], 'home')

    def test_unknown_mode_is_rejected_before_provider_access(self):
        with self.assertRaises(ValueError):
            self.collect('input-events', mode='Replay')
        self.input_provider.snapshot.assert_not_called()

    def test_native_key_records_are_not_reported_as_touch(self):
        provider = InputRecordingProvider(Path('hdc'), 8713)
        event = provider._event(1, {'OP_TYPE': 'key', 'keyItemsCount': '1', 'KeyCode1': '2001'})
        self.assertEqual(event.kind, 'Keyboard')
        self.assertIsNone(event.start_x)
        self.input_provider.snapshot.return_value = replace(self.input, events=(event,))
        self.assertEqual(self.collect('input-events', mode='Touch only')[0]['total'], 0)
        keyboard = self.collect('input-events', mode='Keyboard only')[0]
        self.assertEqual(keyboard['total'], 1)
        self.assertEqual(keyboard['entries'][0]['action'], 'key')
        self.assertNotIn('KeyCode1', json.dumps(keyboard))
        with self.assertRaisesRegex(RuntimeError, 'not supported'):
            event.replay_command()

    def test_native_click_records_keep_touch_classification(self):
        provider = InputRecordingProvider(Path('hdc'), 8713)
        event = provider._event(1, {'OP_TYPE': 'click', 'fingerList': [{'X_POSI': 300, 'Y_POSI': 1600}]})
        self.assertEqual(event.kind, 'Touch')
        self.assertTrue(event.matches('', 'Touch only'))
        self.assertFalse(event.matches('', 'Keyboard only'))

    def test_stale_input_is_unavailable_without_hiding_current_video_state(self):
        self.backend._input_recording_runtime = replace(self.runtime, process_started_at=50)
        result, _ = self.collect('recording-state')
        self.assertFalse(result['entries'][0]['available'])
        self.assertNotIn('retained_events', result['entries'][0])
        self.assertTrue(result['entries'][1]['available'])
        with self.assertRaisesRegex(RuntimeError, 'another runtime'):
            self.collect('input-events')

    def test_stale_video_is_not_assigned_to_a_new_runtime(self):
        self.backend._screen_recording_runtime = replace(self.runtime, process_started_at=50)
        result, _ = self.collect('recording-state')
        self.assertFalse(result['entries'][1]['available'])
        self.assertNotIn('frames', result['entries'][1])

    def test_unattributed_buffers_are_unavailable(self):
        self.backend._input_recording_runtime = None
        self.backend._screen_recording_runtime = None
        result, _ = self.collect('recording-state')
        self.assertTrue(all(not row['available'] for row in result['entries']))
        with self.assertRaisesRegex(RuntimeError, 'another runtime'):
            self.collect('input-events')

    def test_failed_starts_do_not_reassign_old_recordings(self):
        previous = replace(self.runtime, process_started_at=50)
        self.backend._input_recording_runtime = previous
        self.backend._screen_recording_runtime = previous
        self.backend.input_recording = Mock(return_value=self.input_provider)
        self.input_provider.start.side_effect = RuntimeError('Already running')
        self.video_provider.start.side_effect = RuntimeError('Already recording')
        with self.assertRaises(RuntimeError):
            self.backend.start_input_recording(Mock())
        with self.assertRaises(RuntimeError):
            self.backend.start_screen_recording(Mock())
        self.assertIs(self.backend._input_recording_runtime, previous)
        self.assertIs(self.backend._screen_recording_runtime, previous)

    def test_stopped_input_does_not_report_an_ever_growing_elapsed_time(self):
        self.input_provider.snapshot.return_value = replace(self.input, state='Stopped')
        result, _ = self.collect('recording-state')
        self.assertIsNone(result['entries'][0]['active_elapsed_seconds'])

    def test_empty_unstarted_providers_remain_valid_observations(self):
        self.backend._input_recording = None
        self.backend._input_recording_runtime = None
        self.backend._screen_recording_runtime = None
        self.video_provider.snapshot.return_value = ScreenRecordingSnapshot('Stopped', None, 0, 0, 0, 30, 0, '')
        result, _ = self.collect('recording-state')
        self.assertTrue(all(row['available'] and row['state'] == 'Stopped' for row in result['entries']))
        self.assertEqual(self.collect('input-events')[0]['total'], 0)

    def test_input_event_pages_are_stable_and_runtime_bound(self):
        self.input_provider.snapshot.return_value = replace(self.input, events=tuple(
            replace(self.touch, sequence=index + 1) for index in range(10005)))
        result, _ = self.collect('input-events')
        self.assertEqual(result['metadata']['window_omitted'], 5)
        self.assertEqual(result['entries'][0]['sequence'], 6)
        self.input_provider.snapshot.return_value = replace(self.input, events=())
        self.assertEqual(self.research.page(result['snapshot_id'], 'test', offset=9999)['entries'][0]['sequence'], 10005)
        self.runtime = replace(self.runtime, process_started_at=200)
        with self.assertRaises(RuntimeError):
            self.research.page(result['snapshot_id'], 'test')

    def test_normal_gui_start_methods_record_runtime_provenance(self):
        self.backend.input_recording = Mock(return_value=self.input_provider)
        self.backend._input_recording_runtime = None
        self.backend._screen_recording_runtime = None
        self.backend.start_input_recording(Mock())
        self.assertIs(self.backend._input_recording_runtime, self.runtime)
        self.backend.start_screen_recording(Mock(), fps=24)
        self.assertIs(self.backend._screen_recording_runtime, self.runtime)
        self.video_provider.start.assert_called_once_with(10, 24)


if __name__ == '__main__':
    unittest.main()
