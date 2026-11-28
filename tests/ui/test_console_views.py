from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.backend import RuntimeSnapshot
from gui.imgui_app import HarmonyEmulatorApp
from gui.views import runtime_logs, shell


class ConsoleViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.dark = False
        self.app.mcp_close_pending = False
        self.app.modal_payload = None
        self.app.log_source = 0
        self.app.log_text = 'QEMU started\nSerial output\n'
        self.app.tool_status = {'hdc': 'Connected'}
        self.app.status_snapshot = RuntimeSnapshot(True, hdc_port=8822)
        self.app.shell_cwd = '/data'
        self.app.shell_output = 'root@harmony:/data# pwd\n/data\n'
        self.app.shell_command = ''
        self.app.shell_scroll_pending = False
        self.app.shell_busy = False
        self.app._load_log = Mock()
        self.app._run_shell = Mock()
        self.app._close_modal = Mock()
        self.app._toast = Mock()

    def render(self, name, callback):
        imgui.create_context()
        try:
            io = imgui.get_io()
            io.display_size = (1400.0, 1000.0)
            io.delta_time = 1 / 60
            io.set_ini_filename('')
            io.backend_flags |= imgui.BackendFlags_.renderer_has_textures
            for _ in range(2):
                imgui.new_frame()
                imgui.begin('Console view test')
                imgui.open_popup(name)
                callback()
                imgui.end()
                imgui.render()
        finally:
            imgui.destroy_context()

    def click_button(self, suffix):
        button = imgui.button

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return label.endswith(suffix)

        return patch.object(imgui, 'button', side_effect=click)

    def test_coordinator_methods_delegate_to_console_views(self):
        for method, module in (('_render_logs_modal', runtime_logs), ('_render_shell_modal', shell)):
            with self.subTest(method=method), patch.object(module, 'render') as render:
                getattr(self.app, method)()
                render.assert_called_once_with(self.app)

    def test_inactive_modals_return_without_accessing_widgets(self):
        with patch.object(self.app, '_begin_modal', return_value=False), patch.object(imgui, 'begin_child') as child:
            self.app._render_logs_modal()
            self.app._render_shell_modal()
        child.assert_not_called()
        self.app._load_log.assert_not_called()
        self.app._run_shell.assert_not_called()

    def test_log_sources_use_existing_loader_and_keep_read_only_output(self):
        multiline = imgui.input_text_multiline
        for source in range(3):
            with self.subTest(source=source), patch.object(imgui, 'combo', return_value=(True, source)), patch.object(
                imgui, 'input_text_multiline', wraps=multiline
            ) as output:
                self.render('Logs', self.app._render_logs_modal)
                self.assertEqual(self.app.log_source, source)
                self.app._load_log.assert_called_with()
                output.assert_called_with('##log-output', self.app.log_text, (-1.0, -48.0),
                                          imgui.InputTextFlags_.read_only)

    def test_log_refresh_copy_and_close_keep_existing_callbacks(self):
        for action in ('Refresh', 'Copy', 'Close'):
            with self.subTest(action=action), self.click_button(action), patch.object(imgui, 'set_clipboard_text') as copy:
                self.render('Logs', self.app._render_logs_modal)
                if action == 'Refresh':
                    self.app._load_log.assert_called_with()
                elif action == 'Copy':
                    copy.assert_called_with(self.app.log_text)
                    self.app._toast.assert_called_with('Log copied', 'success')
                else:
                    self.app._close_modal.assert_called_with()

    def test_shell_connection_states_and_themes_render_without_commands(self):
        for dark in (False, True):
            for status in ('Connected', 'Ready', 'Starting', 'Waiting', 'Missing'):
                with self.subTest(dark=dark, status=status):
                    self.app.dark = dark
                    self.app.tool_status['hdc'] = status
                    self.render('HDC Shell', self.app._render_shell_modal)
        self.app._run_shell.assert_not_called()

    def test_shell_output_is_bounded_and_pending_scroll_is_consumed(self):
        self.app.shell_output = 'prefix' + 'X' * self.app.MAX_SHELL_OUTPUT
        self.app.shell_scroll_pending = True
        original = self.app.shell_output
        text = imgui.text_unformatted
        scroll = imgui.set_scroll_here_y
        with patch.object(imgui, 'text_unformatted', wraps=text) as output, patch.object(
            imgui, 'set_scroll_here_y', wraps=scroll
        ) as scrolling:
            self.render('HDC Shell', self.app._render_shell_modal)
        output.assert_called_with(original[-self.app.MAX_SHELL_OUTPUT:])
        scrolling.assert_called_once_with(1.0)
        self.assertFalse(self.app.shell_scroll_pending)
        self.assertEqual(self.app.shell_output, original)

    def test_shell_run_and_enter_dispatch_through_existing_callback(self):
        self.app.shell_command = 'pwd'
        with self.click_button('Run'):
            self.render('HDC Shell', self.app._render_shell_modal)
        self.app._run_shell.assert_called_with()
        self.app._run_shell.reset_mock()
        input_text = imgui.input_text_with_hint

        def submit(*args, **kwargs):
            input_text(*args, **kwargs)
            return True, 'pwd'

        with patch.object(imgui, 'input_text_with_hint', side_effect=submit):
            self.render('HDC Shell', self.app._render_shell_modal)
        self.app._run_shell.assert_called_with()
        self.assertEqual(self.app.shell_command, 'pwd')

    def test_busy_shell_disables_command_controls(self):
        self.app.shell_busy = True
        begin_disabled = imgui.begin_disabled
        with patch.object(imgui, 'begin_disabled', wraps=begin_disabled) as disabled:
            self.render('HDC Shell', self.app._render_shell_modal)
        disabled.assert_any_call(True)
        self.app._run_shell.assert_not_called()

    def test_shell_clear_copy_and_close_keep_their_behavior(self):
        original = self.app.shell_output
        with self.click_button('Copy Output'), patch.object(imgui, 'set_clipboard_text') as copy:
            self.render('HDC Shell', self.app._render_shell_modal)
        copy.assert_called_with(original)
        self.app._toast.assert_called_with('Shell output copied', 'success')
        with self.click_button('Clear'):
            self.render('HDC Shell', self.app._render_shell_modal)
        self.assertEqual(self.app.shell_output, '')
        with self.click_button('Close'):
            self.render('HDC Shell', self.app._render_shell_modal)
        self.app._close_modal.assert_called_with()
        self.app._run_shell.assert_not_called()


if __name__ == '__main__':
    unittest.main()
