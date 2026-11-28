from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.imgui_app import HarmonyEmulatorApp
from gui.store import ActivityRecord
from gui.views import about, activity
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
        for method, view in (('_render_activity', activity), ('_render_about', about)):
            with self.subTest(method=method), patch.object(view, 'render') as render:
                getattr(self.app, method)()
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

    def test_about_preserves_diagnostics_and_brand_asset(self):
        for diagnostics in (None, {'Platform': 'Linux', 'QEMU': '7.1.0'}):
            for dark, size in ((False, (1200.0, 800.0)), (True, (900.0, 650.0))):
                with self.subTest(diagnostics=diagnostics, dark=dark):
                    self.app.dark = dark
                    self.app.diagnostics = diagnostics
                    self.app._key_value_table.reset_mock()
                    with patch.object(about.hello_imgui, 'image_from_asset', side_effect=lambda _asset, size, *_uv: imgui.dummy(size)) as image:
                        self.render(self.app._render_about, size)
                    self.app._ensure_diagnostics.assert_called_with()
                    self.assertEqual(image.call_args.args[0], 'kurumi-about.jpeg')
                    self.assertIs(self.app.diagnostics, diagnostics)
                    if diagnostics is None:
                        self.app._key_value_table.assert_not_called()
                    else:
                        self.app._key_value_table.assert_called_with('about-environment', tuple(diagnostics.items()))

    def test_about_asset_failure_keeps_the_existing_fallback(self):
        button = imgui.button
        with patch.object(about.hello_imgui, 'image_from_asset', side_effect=RuntimeError('Missing asset')), patch.object(
            about.imgui, 'button', wraps=button
        ) as fallback:
            self.render(self.app._render_about)
        self.assertEqual(fallback.call_args.args[0], 'HarmonyOS Emulator Kurumi')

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
