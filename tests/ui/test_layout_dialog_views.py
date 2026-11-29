from __future__ import annotations

from dataclasses import replace
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.store import InstanceRecord
from gui.views import dialogs, layout, notifications
from tests.ui.view_test_support import ViewTestCase


class LayoutDialogViewTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.asset = patch.object(layout.hello_imgui, 'image_from_asset', side_effect=lambda _name, size: imgui.dummy(size))
        self.asset.start()
        self.addCleanup(self.asset.stop)

    def test_layout_routes_pages_search_and_details_without_changing_state(self):
        methods = ('_render_overview', '_render_instances', '_render_images', '_render_downloads',
                   '_render_activity', '_render_research', '_render_settings', '_render_about',
                   '_render_search_results', '_render_instance_detail', '_render_placeholder')
        for method in methods:
            setattr(self.app, method, Mock(side_effect=lambda: imgui.dummy((10.0, 10.0))))
        for page, method in zip([name for name, _ in self.app.NAVIGATION], methods):
            self.app.page = page
            for dark, size in ((False, (1400.0, 1000.0)), (True, (800.0, 700.0))):
                self.app.dark = dark
                with self.subTest(page=page, dark=dark):
                    self.render(self.app._render_shell, size=size)
                getattr(self.app, method).assert_called_with()
        self.app.search = 'query'
        self.app.detail_instance_id = 'demo'
        self.render(self.app._render_shell)
        self.app._render_search_results.assert_called_with()
        self.app.search = ''
        self.render(self.app._render_shell)
        self.app._render_instance_detail.assert_called_with()
        self.app.detail_instance_id = ''
        self.app.page = 'Unknown'
        self.render(self.app._render_shell)
        self.app._render_placeholder.assert_called_with()

    def test_sidebar_selection_clears_search_and_details(self):
        self.app.search = 'query'
        self.app.detail_instance_id = 'demo'
        self.app._render_settings = Mock(side_effect=lambda: imgui.dummy((10.0, 10.0)))
        with self.click('Settings##nav-Settings'):
            self.render(self.app._render_shell)
        self.assertEqual(self.app.page, 'Settings')
        self.assertEqual(self.app.search, '')
        self.assertEqual(self.app.detail_instance_id, '')

    def test_topbar_actions_keep_callbacks_and_theme_persistence(self):
        self.app._reload_data = Mock()
        self.app._request_status = Mock()
        self.app._open_modal = Mock()
        self.app._set_appearance = Mock()
        for action, callback in (('refresh', '_reload_data'), ('logs', '_open_modal'),
                                  ('shell', '_open_modal'), ('theme', '_set_appearance')):
            with self.subTest(action=action), self.click('top-' + action):
                self.render(self.app._render_topbar)
            self.assertTrue(getattr(self.app, callback).called)
        self.app._open_modal.assert_any_call('Logs')
        self.app._open_modal.assert_any_call('HDC Shell')
        self.app._set_appearance.assert_called_with(True)
        self.app._request_status.assert_called_with(force=True)
        self.app.status_snapshot.running = False
        self.app._open_modal.reset_mock()
        with self.click('top-shell'):
            self.render(self.app._render_topbar)
        self.app._open_modal.assert_not_called()

    def test_notifications_remove_expired_entries_and_keep_full_messages(self):
        self.app.toasts = [(9.0, 'info', 'Expired'), (20.0, 'error', 'A long message ' * 20),
                           (20.0, 'success', 'Ready')]
        text = imgui.text_wrapped
        with patch.object(notifications.time, 'monotonic', return_value=10.0), patch.object(imgui, 'text_wrapped', wraps=text) as rendered:
            self.render(self.app._render_toasts, size=(600.0, 700.0))
        self.assertEqual(len(self.app.toasts), 2)
        rendered.assert_any_call('A long message ' * 20)
        rendered.assert_any_call('Ready')

    def test_modal_dispatch_preserves_pending_state_and_routes(self):
        for name, method in (('Instance', '_render_instance_modal'), ('Download Image', '_render_download_modal'),
                              ('Delete Instance', '_render_delete_modal'), ('Clear Activity', '_render_clear_activity_modal'),
                              ('Logs', '_render_logs_modal'), ('HDC Shell', '_render_shell_modal'),
                              ('Research Tool', '_render_research_modal')):
            self.app.modal_name, self.app.modal_pending = name, True
            with self.subTest(name=name), patch.object(self.app, method) as renderer, patch.object(imgui, 'open_popup') as popup:
                self.app._render_modals()
            renderer.assert_called_once_with()
            popup.assert_called_once_with(name)
            self.assertFalse(self.app.modal_pending)

    def test_mcp_pending_close_uses_existing_modal_callback(self):
        def render():
            self.app.mcp_close_pending = True
            self.assertFalse(self.app._begin_modal('Research Tool', (800.0, 600.0)))

        self.render(render, popup='Research Tool')
        self.app._close_modal.assert_called_with()
        self.assertFalse(self.app.mcp_close_pending)

    def test_titlebar_close_stops_active_recordings(self):
        self.app.modal_payload = (RESEARCH_TOOL_BY_KEY['recording'], self.instance)
        self.app.input_recording = replace(self.app.input_recording, state='Running')
        self.app.screen_recording = replace(self.app.screen_recording, state='Recording')
        self.app._stop_input_recording = Mock()
        self.app._stop_screen_recording = Mock()
        popup = imgui.begin_popup_modal

        def close(*args, **kwargs):
            visible, _ = popup(*args, **kwargs)
            return visible, False

        def render():
            if self.app._begin_modal('Research Tool', (800.0, 600.0)):
                imgui.end_popup()

        with patch.object(imgui, 'begin_popup_modal', side_effect=close):
            self.render(render, popup='Research Tool')
        self.app._stop_input_recording.assert_called_once_with()
        self.app._stop_screen_recording.assert_called_once_with()
        self.assertIsNone(self.app.modal_payload)

    def test_delete_dialog_keeps_active_instance_guard_and_confirmation_callback(self):
        self.app.modal_payload = self.instance
        self.backend.runtime_snapshot.return_value = self.app.status_snapshot
        self.app._delete_instance = Mock()
        with self.click('Delete'):
            self.render(self.app._render_delete_modal, popup='Delete Instance')
        self.app._delete_instance.assert_not_called()
        self.backend.runtime_snapshot.return_value = replace(self.app.status_snapshot, running=False)
        with self.click('Delete'):
            self.render(self.app._render_delete_modal, popup='Delete Instance')
        self.app._delete_instance.assert_called_with(self.instance)

    def test_instance_deletion_only_removes_managed_private_directory(self):
        self.app._reload_data = Mock()
        for managed in (True, False):
            directory = self.store.data_directory / 'instances' / 'demo' if managed else self.root / 'external'
            directory.mkdir(parents=True)
            config = directory / 'device.ini'
            config.touch()
            instance = InstanceRecord('demo', 'Demo', str(config))
            self.store.save_instances([instance])
            self.app._delete_instance(instance)
            self.assertEqual(directory.exists(), not managed)
            self.assertEqual(self.store.instances(), [])

    def test_clear_activity_dialog_delegates_and_callback_reloads_history(self):
        self.app._clear_activity = Mock()
        with self.click('Clear'):
            self.render(self.app._render_clear_activity_modal, popup='Clear Activity')
        self.app._clear_activity.assert_called_with()
        del self.app._clear_activity
        self.app._reload_data = Mock()
        self.store.add_activity('info', 'Test', 'Details')
        self.app._clear_activity()
        self.assertEqual(self.store.activities(), [])
        self.app._reload_data.assert_called_once_with()
        self.app._close_modal.assert_called_with()
