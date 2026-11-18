from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

from gui.input_recording import InputRecordingProvider


class InputRecordingTests(unittest.TestCase):
    def setUp(self):
        self.provider = InputRecordingProvider(Path('hdc'), 8713)

    def test_native_keys_are_keyboard_events_without_touch_coordinates(self):
        for action in ('key', 'KEY', 'back', 'home', 'power', 'keyevent', 'inputtext', 'text'):
            with self.subTest(action=action):
                event = self.provider._event(1, {'OP_TYPE': action, 'keyItemsCount': '1', 'KeyCode1': '2001'})
                self.assertEqual(event.kind, 'Keyboard')
                self.assertIsNone(event.start_x)
                self.assertIsNone(event.start_y)
                self.assertTrue(event.matches('', 'Keyboard only'))
                self.assertFalse(event.matches('', 'Touch only'))
        with self.assertRaisesRegex(RuntimeError, 'not supported'):
            self.provider._event(1, {'OP_TYPE': 'key', 'KeyCode1': '2001'}).replay_command()

    def test_native_click_preserves_coordinates_and_touch_filtering(self):
        event = self.provider._event(1, {'OP_TYPE': 'click', 'duration': 100_000_000,
                                        'fingerList': [{'X_POSI': 300, 'Y_POSI': 1600}]})
        self.assertEqual(event.kind, 'Touch')
        self.assertEqual((event.start_x, event.start_y), (300, 1600))
        self.assertEqual(event.duration_ms, 100.0)
        self.assertTrue(event.matches('', 'Touch only'))
        self.assertFalse(event.matches('', 'Keyboard only'))
        self.assertEqual(event.replay_command(), 'uitest uiInput click 300 1600')

    def test_recorder_uses_point_mode_and_reads_events_on_stop(self):
        self.provider._stop.set()
        recorder = Mock(stdout=io.StringIO(''))
        recorder.poll.return_value = None
        with patch('gui.input_recording.connect_hdc'), \
             patch('gui.input_recording.open_hdc_shell'), \
             patch('gui.input_recording.subprocess.Popen', return_value=recorder) as launch, \
             patch.object(self.provider, '_terminate_recorder') as terminate, \
             patch.object(self.provider, '_read_events') as read:
            self.provider._run()
        self.assertEqual(launch.call_args.args[0][-2:], ['shell', 'uitest uiRecord record point'])
        terminate.assert_called_once_with(recorder)
        read.assert_called_once_with()
        self.assertEqual(self.provider.snapshot().state, 'Stopped')

    def test_saved_native_keys_and_clicks_are_read_once(self):
        records = [{'OP_TYPE': 'key', 'keyItemsCount': '1', 'KeyCode1': '2001'},
                   {'OP_TYPE': 'click', 'fingerList': [{'X_POSI': 300, 'Y_POSI': 1600}]}]
        output = 'Started Recording Successfully...\n' + '\n'.join(json.dumps(row) for row in records)
        completed = subprocess.CompletedProcess([], 0, stdout=output)
        with patch('gui.input_recording.subprocess.run', return_value=completed):
            self.provider._read_events()
            self.provider._read_events()
        events = self.provider.snapshot().events
        self.assertEqual([(event.sequence, event.kind, event.action) for event in events],
                         [(1, 'Keyboard', 'key'), (2, 'Touch', 'click')])


if __name__ == '__main__':
    unittest.main()
