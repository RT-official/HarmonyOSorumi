from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.imgui_app import HarmonyEmulatorApp
from gui.views import settings


class SettingsViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.dark = False
        self.app.settings = {
            'appearance': 'Light', 'default_cpus': 4, 'default_memory_mib': 4096,
            'default_hdc_port': 8711, 'downloads_directory': '/unused/downloads',
        }
        self.app.store = Mock()
        self.app.diagnostics = None
        self.app._ensure_diagnostics = Mock()
        self.app._save_settings = Mock()
        self.app.mcp = Mock(active=False, state='Stopped', endpoint='http://127.0.0.1:18765/mcp',
                            token='test-token', error='')
        self.app.mcp_port = 18765
        self.app.mcp_allow_control = False
        self.app.mcp_allow_guest = False
        self.app.mcp_allow_workspace = False
        self.app.mcp_error = ''
        self.app.mcp_last_operation = None
        self.app.mcp_controller = SimpleNamespace(guest=SimpleNamespace(current=None))

    def render(self, callback):
        imgui.create_context()
        try:
            io = imgui.get_io()
            io.display_size = (1400.0, 1000.0)
            io.delta_time = 1 / 60
            io.set_ini_filename('')
            io.backend_flags |= imgui.BackendFlags_.renderer_has_textures
            for _ in range(2):
                imgui.new_frame()
                imgui.set_next_window_size((1200.0, 950.0))
                imgui.begin('Settings view test')
                callback()
                imgui.end()
                imgui.render()
        finally:
            imgui.destroy_context()

    def test_coordinator_delegates_to_settings_views(self):
        for method, view in (('_render_settings', 'render'), ('_render_mcp_settings', 'render_mcp')):
            with self.subTest(method=method), patch.object(settings, view) as render:
                getattr(self.app, method)()
                render.assert_called_once_with(self.app)

    def test_defaults_are_initialized_once_without_saving(self):
        self.render(self.app._render_settings)
        self.assertEqual(self.app.settings_form['default_cpus'], 4)
        self.app.settings_form['default_cpus'] = 8
        self.render(self.app._render_settings)
        self.assertEqual(self.app.settings_form['default_cpus'], 8)
        self.app.store.save_settings.assert_not_called()
        self.app._save_settings.assert_not_called()
        self.app.mcp.start.assert_not_called()
        self.app._ensure_diagnostics.assert_called_with()

    def test_theme_changes_apply_and_persist_the_selected_theme(self):
        for dark in (True, False):
            with self.subTest(dark=dark), patch.object(imgui, 'combo', return_value=(True, int(dark))), patch(
                'gui.imgui_app.apply_theme'
            ) as apply_theme:
                self.render(self.app._render_settings)
                self.assertEqual(self.app.dark, dark)
                self.assertEqual(self.app.settings['appearance'], 'Dark' if dark else 'Light')
                apply_theme.assert_called_with(dark)
                self.app.store.save_settings.assert_called_with(self.app.settings)

    def test_save_button_keeps_existing_validation_callback(self):
        button = imgui.button

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return label == 'Save Settings'

        with patch.object(imgui, 'button', side_effect=click):
            self.render(self.app._render_settings)
        self.app._save_settings.assert_called_with()
        self.app.store.save_settings.assert_not_called()

    def test_mcp_toggle_uses_current_port_and_permissions(self):
        self.app.mcp_allow_control = True
        self.app.mcp_allow_guest = True
        checkbox = imgui.checkbox
        for enabled in (True, False):
            def toggle(label, value):
                checkbox(label, value)
                return (True, enabled) if label == 'Enable local MCP' else (False, value)

            with self.subTest(enabled=enabled), patch.object(imgui, 'checkbox', side_effect=toggle):
                self.render(self.app._render_mcp_settings)
            self.app.store.add_activity.assert_called_with('info', 'Local MCP', 'Enabled' if enabled else 'Disabled')
        self.app.mcp.start.assert_called_with(18765, True, True, False)
        self.app.mcp.stop.assert_called_with()

    def test_mcp_errors_are_reported_without_logging_success(self):
        for error in (OSError('Port busy'), RuntimeError('Unavailable'), ValueError('Invalid port')):
            with self.subTest(error=error):
                self.app.mcp.start.side_effect = error
                self.app._set_mcp_enabled(True)
                self.assertEqual(self.app.mcp_error, str(error))
                self.app.store.add_activity.assert_not_called()
        self.app.mcp.start.side_effect = None
        self.app._set_mcp_enabled(True)
        self.assertEqual(self.app.mcp_error, '')

    def test_mcp_permissions_update_bridge_without_restarting_server(self):
        checkbox = imgui.checkbox

        def toggle(label, value):
            checkbox(label, value)
            return (True, True) if label.startswith('Allow ') else (False, value)

        with patch.object(imgui, 'checkbox', side_effect=toggle):
            self.render(self.app._render_mcp_settings)
        self.assertTrue(self.app.mcp.bridge.control_enabled)
        self.assertTrue(self.app.mcp.bridge.guest_enabled)
        self.assertTrue(self.app.mcp.bridge.workspace_enabled)
        self.app.mcp.start.assert_not_called()
        self.app.mcp.stop.assert_not_called()

    def test_diagnostics_operations_errors_and_clipboard_controls_render(self):
        self.app.diagnostics = {'Platform': 'Linux', 'QEMU': '7.1.0'}
        self.app.mcp.active = True
        self.app.mcp_error = 'Test error'
        self.app.mcp_last_operation = {'action': 'inspect', 'state': 'Complete', 'operation_id': '1234567890'}
        button = imgui.button

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return 'Copy ' in label

        with patch.object(imgui, 'button', side_effect=click), patch.object(imgui, 'set_clipboard_text') as copy:
            self.render(self.app._render_settings)
        copy.assert_any_call(self.app.mcp.endpoint)
        copy.assert_any_call(self.app.mcp.token)
        self.app.mcp.start.assert_not_called()


if __name__ == '__main__':
    unittest.main()
