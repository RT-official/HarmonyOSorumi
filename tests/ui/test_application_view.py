from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.application_manager import (
    ApplicationAbility, ApplicationDetails, ApplicationEntry, ApplicationModule, ApplicationSnapshot,
)
from gui.backend import RuntimeSnapshot
from gui.imgui_app import HarmonyEmulatorApp
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.store import InstanceRecord
from gui.views import applications


class ApplicationViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.dark = False
        self.instance = InstanceRecord('demo', 'Demo', '/unused/device.json')
        self.spec = RESEARCH_TOOL_BY_KEY['applications']
        self.app.status_snapshot = RuntimeSnapshot(True, config=self.instance.config)
        self.app.mcp_close_pending = False
        self.app.modal_payload = (self.spec, self.instance)
        self.app.research_filter = ''
        self.app.research_option = 0
        self.app.application_snapshot = None
        self.app.applications_filtered = ()
        self.app.application_selected = None
        self.app.application_details = None
        self.app.application_busy = False
        self.app.application_details_busy = False
        self.app.application_error = ''
        self.app.application_operation = ''
        self.app.application_confirmation = ''
        self.app.application_keep_data = True
        self.app.backend = Mock()
        self.app._load_applications = Mock()
        self.app._load_application_details = Mock()
        self.app._run_application_operation = Mock()
        self.app._close_modal = Mock()
        self.application = ApplicationEntry('org.example.demo', '1.0', 1, 2000, 'User', 'Stopped',
                                            4096, True, True, 'Example', '/data/demo', ())
        ability = ApplicationAbility('MainAbility', 'entry', 'page', True, True, True)
        module = ApplicationModule('entry', 'MainAbility', '/data/demo/entry.hap', 1, (ability,))
        self.details = ApplicationDetails(
            self.application, 'demo-id', 'demo', '5.1', 18, 18, 'debug', 'normal', '/data/demo', '',
            'local', False, (module,), (ability,), ('ohos.permission.INTERNET',), {})

    def load_snapshot(self, application=None):
        application = application or self.application
        self.app.application_snapshot = ApplicationSnapshot((application,), int(application.state == 'Running'), 0, 1)
        self.app.applications_filtered = (application,)

    def render(self, *, tab=None, size=(1400.0, 1000.0)):
        begin_tab_item = imgui.begin_tab_item

        def select_tab(label, *args, **kwargs):
            if label == tab:
                kwargs['flags'] = imgui.TabItemFlags_.set_selected
            return begin_tab_item(label, *args, **kwargs)

        imgui.create_context()
        try:
            io = imgui.get_io()
            io.display_size = size
            io.delta_time = 1 / 60
            io.set_ini_filename('')
            io.backend_flags |= imgui.BackendFlags_.renderer_has_textures
            with patch.object(imgui, 'begin_tab_item', side_effect=select_tab):
                for _ in range(3):
                    imgui.new_frame()
                    imgui.open_popup('Research Tool')
                    self.app._render_application_manager_modal(self.spec, self.instance)
                    imgui.render()
        finally:
            imgui.destroy_context()

    def click_button(self, suffix):
        button = imgui.button

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return label == suffix or label.endswith('  ' + suffix)

        return patch.object(imgui, 'button', side_effect=click)

    def test_coordinator_methods_delegate_to_application_views(self):
        with patch.object(applications, 'render') as render:
            self.app._render_application_manager_modal(self.spec, self.instance)
        render.assert_called_once_with(self.app, self.spec, self.instance)
        with patch.object(applications, 'render_details') as details:
            self.app._render_application_details()
        details.assert_called_once_with(self.app)

    def test_closed_modal_does_not_render_or_request_data(self):
        with patch.object(self.app, '_begin_modal', return_value=False), patch.object(imgui, 'begin_child') as child:
            self.render()
        child.assert_not_called()
        self.app._load_applications.assert_not_called()

    def test_empty_busy_error_and_stopped_states_render_in_both_themes(self):
        for active, busy, error in ((True, False, ''), (True, True, ''),
                                     (True, False, 'Metadata unavailable'), (False, False, '')):
            for dark, size in ((False, (1400.0, 1000.0)), (True, (900.0, 720.0))):
                with self.subTest(active=active, busy=busy, error=error, dark=dark):
                    self.app.status_snapshot.running = active
                    self.app.application_busy = busy
                    self.app.application_error = error
                    self.app.dark = dark
                    self.render(size=size)
        self.app._run_application_operation.assert_not_called()

    def test_selection_requests_metadata_and_clears_previous_confirmation(self):
        self.load_snapshot()
        self.app.application_details = self.details
        self.app.application_confirmation = 'disable'
        selectable = imgui.selectable

        def select(*args, **kwargs):
            selectable(*args, **kwargs)
            return True, True

        with patch.object(imgui, 'selectable', side_effect=select):
            self.render()
        self.assertIs(self.app.application_selected, self.application)
        self.assertIsNone(self.app.application_details)
        self.assertEqual(self.app.application_confirmation, '')
        self.app._load_application_details.assert_called_with(self.application)

    def test_filter_changes_keep_existing_matching_and_selection_rules(self):
        self.load_snapshot()
        self.app.application_selected = self.application
        self.app.application_details = self.details
        input_text = imgui.input_text_with_hint

        def filter_applications(*args, **kwargs):
            input_text(*args, **kwargs)
            return True, 'absent'

        with patch.object(imgui, 'input_text_with_hint', side_effect=filter_applications):
            self.render()
        self.assertEqual(self.app.applications_filtered, ())
        self.assertIsNone(self.app.application_selected)
        self.assertIsNone(self.app.application_details)
        self.app.research_filter = ''
        with patch.object(imgui, 'combo', return_value=(True, 2)):
            self.render()
        self.assertEqual(self.app.applications_filtered, (self.application,))

    def test_all_detail_tabs_and_metadata_loading_states_render(self):
        self.load_snapshot()
        self.app.application_selected = self.application
        self.app.application_details = self.details
        for tab in ('Summary', 'Abilities (1)', 'Modules (1)', 'Permissions (1)'):
            with self.subTest(tab=tab):
                self.render(tab=tab)
        self.app.application_details_busy = True
        self.render()
        self.app.application_details_busy = False
        self.app.application_details = None
        self.render()
        self.app.backend.assert_not_called()

    def test_refresh_install_export_and_close_use_existing_routes(self):
        self.load_snapshot()
        with self.click_button('Refresh'):
            self.render()
        self.app._load_applications.assert_called_with()
        with self.click_button('Install'), patch.object(applications.pfd, 'open_file') as browse:
            self.render()
        browse.assert_called_with('Install HarmonyOS package')
        self.assertEqual(self.app.file_dialog_target, ('application-install', 'package'))
        with self.click_button('Export CSV'), patch.object(applications.pfd, 'save_file') as save:
            self.render()
        save.assert_called_with('Export application listing', str(Path.home() / 'Downloads' / 'harmony-applications.csv'))
        self.assertEqual(self.app.file_dialog_target, ('application-index', 'export'))
        with self.click_button('Close'):
            self.render()
        self.app._close_modal.assert_called_with()

    def test_start_stop_and_enable_dispatch_through_operation_callback(self):
        for action, state, enabled, operation in (
            ('Start', 'Stopped', True, 'Starting application'),
            ('Stop', 'Running', True, 'Stopping application'),
            ('Enable', 'Stopped', False, 'Enabling application'),
        ):
            application = replace(self.application, state=state, enabled=enabled)
            self.load_snapshot(application)
            self.app.application_selected = application
            details = replace(self.details, application=application)
            self.app.application_details = details
            self.app._run_application_operation.reset_mock()
            with self.subTest(action=action), self.click_button(action):
                self.render()
            label, callback = self.app._run_application_operation.call_args.args
            self.assertEqual(label, operation)
            callback()
            if action == 'Start':
                self.app.backend.start_application.assert_called_with(details)
            elif action == 'Stop':
                self.app.backend.stop_application.assert_called_with(application)
            else:
                self.app.backend.set_application_enabled.assert_called_with(application, True)

    def test_disable_and_uninstall_require_confirmation_and_keep_data(self):
        self.load_snapshot()
        self.app.application_selected = self.application
        self.app.application_details = self.details
        for action, confirmation in (('Disable', 'disable'), ('Uninstall', 'uninstall')):
            with self.subTest(action=action), self.click_button(action):
                self.render()
            self.assertEqual(self.app.application_confirmation, confirmation)
            self.app._run_application_operation.assert_not_called()
            with self.click_button('Cancel'):
                self.render()
            self.assertEqual(self.app.application_confirmation, '')
        for confirmation, label in (('disable', 'Confirm Disable'), ('uninstall', 'Confirm Uninstall')):
            self.app.application_confirmation = confirmation
            with self.subTest(confirmation=confirmation), self.click_button(label):
                self.render()
            self.assertEqual(self.app.application_confirmation, '')
            operation, callback = self.app._run_application_operation.call_args.args
            self.assertEqual(operation, 'Disabling application' if confirmation == 'disable' else 'Uninstalling application')
            callback()
        self.app.backend.set_application_enabled.assert_called_with(self.application, False)
        self.app.backend.uninstall_application.assert_called_with(self.application, True)

    def test_busy_stopped_and_keep_alive_states_disable_controls(self):
        self.load_snapshot()
        self.app.application_selected = self.application
        self.app.application_details = replace(self.details, keep_alive=True)
        begin_disabled = imgui.begin_disabled
        for active, busy in ((False, False), (True, True), (True, False)):
            self.app.status_snapshot.running = active
            self.app.application_busy = busy
            with self.subTest(active=active, busy=busy), patch.object(imgui, 'begin_disabled', wraps=begin_disabled) as disabled:
                self.render()
            disabled.assert_any_call(True)
        self.app._run_application_operation.assert_not_called()


if __name__ == '__main__':
    unittest.main()
