from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.imgui_app import HarmonyEmulatorApp
from gui.store import ActivityRecord
from gui.views import activity
from gui.views.common import one_line, timestamp


class ActivityAboutViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.dark = False
        self.app.font_bold = None
        self.app.diagnostics = None
        self.app.activity_filter = 'All'
        self.app.activities = []
        self.app._ensure_diagnostics = Mock()
        self.app._open_modal = Mock()
        self.app._key_value_table = Mock()
        self.app._status_text = Mock(wraps=self.app._status_text)


    def render(self, callback, size=(1200.0, 800.0)):
        imgui.create_context()
        try:
            io = imgui.get_io()
            io.display_size = (1400.0, 900.0)
            io.delta_time = 1 / 60
            io.set_ini_filename('')
            io.backend_flags |= imgui.BackendFlags_.renderer_has_textures
            for _ in range(2):
                imgui.new_frame()
                imgui.set_next_window_size(size)
                imgui.begin('View test')
                callback()
                imgui.end()
                imgui.render()
        finally:
            imgui.destroy_context()


    def test_coordinator_methods_delegate_without_replacing_state(self):
        with patch.object(activity, 'render') as render:
            self.app._render_activity()
            render.assert_called_once_with(self.app)


    def test_empty_activity_view_renders_in_light_and_dark_themes(self):
        for dark in (False, True):
            self.app.dark = dark
            self.render(self.app._render_activity)
        self.app._status_text.assert_not_called()


    def test_filters_keep_matching_records_without_mutating_history(self):
        records = [ActivityRecord('2026-11-26T10:00:00+00:00', level, level + ' title', 'details')
                   for level in ('success', 'info', 'error')]
        self.app.activities = records
        for selection, expected in enumerate(({'Success', 'Info', 'Error'}, {'Success'}, {'Info'}, {'Error'})):
            with self.subTest(selection=selection):
                self.app._status_text.reset_mock()
                with patch.object(activity.imgui, 'combo', return_value=(True, selection)):
                    self.render(self.app._render_activity)
                self.assertEqual({call.args[0] for call in self.app._status_text.call_args_list}, expected)
                self.assertIs(self.app.activities, records)
                self.assertEqual(len(records), 3)


    def test_clear_requests_the_existing_confirmation_modal(self):
        history = self.app.activities
        with patch.object(activity.imgui, 'button', side_effect=lambda label: label == 'Clear'):
            self.render(self.app._render_activity)
        self.app._open_modal.assert_called_with('Clear Activity')
        self.assertIs(self.app.activities, history)


    def test_shared_text_helpers_keep_previous_app_exports(self):
        from gui.imgui_app import one_line as previous_one_line, timestamp as previous_timestamp

        self.assertIs(previous_one_line, one_line)
        self.assertIs(previous_timestamp, timestamp)
        self.assertEqual(one_line('line\nbreak'), 'line break')
        self.assertEqual(one_line('abcdef', 5), 'ab...')
        self.assertEqual(timestamp(''), 'Never')
        self.assertEqual(timestamp('not a timestamp'), 'not a timestamp')


if __name__ == '__main__':
    unittest.main()
