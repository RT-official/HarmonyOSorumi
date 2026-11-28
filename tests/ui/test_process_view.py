from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.backend import RuntimeSnapshot
from gui.imgui_app import HarmonyEmulatorApp
from gui.process_explorer import ProcessDescriptor, ProcessDetails, ProcessEntry, ProcessSnapshot, ProcessThread
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.store import InstanceRecord
from gui.views import processes


class ProcessViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.dark = False
        self.instance = InstanceRecord('demo', 'Demo', '/unused/device.json')
        self.spec = RESEARCH_TOOL_BY_KEY['processes']
        self.app.status_snapshot = RuntimeSnapshot(True, config=self.instance.config)
        self.app.mcp_close_pending = False
        self.app.modal_payload = (self.spec, self.instance)
        self.app.research_filter = ''
        self.app.research_option = 0
        self.app.process_snapshot = None
        self.app.processes_filtered = ()
        self.app.process_selected = None
        self.app.process_details = None
        self.app.process_busy = False
        self.app.process_details_busy = False
        self.app.process_error = ''
        self.app._load_processes = Mock()
        self.app._load_process_details = Mock()
        self.app._close_modal = Mock()
        self.process = ProcessEntry(123, 1, 0, 'root', 'test-process', 'R', 4096, 2, 1.5, '/system/bin/test')
        self.details = ProcessDetails(123, 'test-process', '/system/bin/test', '/system/bin/test', '/data',
                                      'u:r:test:s0', 8, (ProcessThread(124, 'worker', 'S', 0.125),),
                                      (ProcessDescriptor(3, '/data/example.txt'),))

    def load_snapshot(self):
        self.app.process_snapshot = ProcessSnapshot((self.process,), 1, 4096, 2)
        self.app.processes_filtered = (self.process,)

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
                    self.app._render_process_explorer_modal(self.spec, self.instance)
                    imgui.render()
        finally:
            imgui.destroy_context()

    def click_button(self, suffix):
        button = imgui.button

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return label.endswith(suffix)

        return patch.object(imgui, 'button', side_effect=click)

    def test_coordinator_methods_delegate_to_process_views(self):
        with patch.object(processes, 'render') as render:
            self.app._render_process_explorer_modal(self.spec, self.instance)
        render.assert_called_once_with(self.app, self.spec, self.instance)
        with patch.object(processes, 'render_details') as details:
            self.app._render_process_details()
        details.assert_called_once_with(self.app)

    def test_closed_modal_does_not_render_or_request_data(self):
        with patch.object(self.app, '_begin_modal', return_value=False), patch.object(imgui, 'begin_child') as child:
            self.app._render_process_explorer_modal(self.spec, self.instance)
        child.assert_not_called()
        self.app._load_processes.assert_not_called()
        self.app._load_process_details.assert_not_called()

    def test_empty_busy_error_and_stopped_states_render_in_both_layouts(self):
        for active, busy, error in ((True, False, ''), (True, True, ''),
                                     (True, False, 'Unable to read processes'), (False, False, '')):
            for size, dark in (((1400.0, 1000.0), False), ((800.0, 700.0), True)):
                with self.subTest(active=active, busy=busy, error=error, size=size):
                    self.app.status_snapshot.running = active
                    self.app.process_busy = busy
                    self.app.process_error = error
                    self.app.dark = dark
                    self.render(size=size)
        self.app._load_processes.assert_not_called()

    def test_selecting_a_process_clears_previous_details_and_requests_new_ones(self):
        self.load_snapshot()
        self.app.process_details = self.details
        selectable = imgui.selectable

        def select(*args, **kwargs):
            selectable(*args, **kwargs)
            return True, True

        with patch.object(imgui, 'selectable', side_effect=select):
            self.render()
        self.assertIs(self.app.process_selected, self.process)
        self.assertIsNone(self.app.process_details)
        self.app._load_process_details.assert_called_with(self.process)

    def test_filter_changes_use_existing_filter_and_clear_hidden_selection(self):
        self.load_snapshot()
        self.app.process_selected = self.process
        self.app.process_details = self.details
        input_text = imgui.input_text_with_hint

        def filter_processes(label, hint, value, *args, **kwargs):
            input_text(label, hint, value, *args, **kwargs)
            return True, 'absent'

        with patch.object(imgui, 'input_text_with_hint', side_effect=filter_processes):
            self.render()
        self.assertEqual(self.app.processes_filtered, ())
        self.assertIsNone(self.app.process_selected)
        self.assertIsNone(self.app.process_details)
        self.app.research_filter = ''
        with patch.object(imgui, 'combo', return_value=(True, 1)):
            self.render()
        self.assertEqual(self.app.processes_filtered, (self.process,))

    def test_details_render_summary_threads_descriptors_and_loading_states(self):
        self.load_snapshot()
        self.app.process_selected = self.process
        text = imgui.text
        for tab, expected in (('Summary', 'test-process  |  PID 123'), ('Threads (1)', 'worker'),
                               ('Descriptors (1)', '/data/example.txt')):
            self.app.process_details = self.details
            with self.subTest(tab=tab), patch.object(imgui, 'text', wraps=text) as rendered:
                self.render(tab=tab)
                self.assertTrue(any(expected in call.args[0] for call in rendered.call_args_list))
        self.app.process_details_busy = True
        self.render()
        self.app.process_details_busy = False
        self.app.process_details = None
        self.render()

    def test_refresh_inspect_and_close_use_existing_callbacks(self):
        self.load_snapshot()
        self.app.process_selected = self.process
        with self.click_button('Refresh'):
            self.render()
        self.app._load_processes.assert_called_with()
        with self.click_button('Inspect'):
            self.render()
        self.app._load_process_details.assert_called_with(self.process)
        with self.click_button('Close'):
            self.render()
        self.app._close_modal.assert_called_with()

    def test_busy_or_stopped_instance_disables_remote_controls(self):
        self.load_snapshot()
        begin_disabled = imgui.begin_disabled
        for active, busy in ((False, False), (True, True)):
            self.app.status_snapshot.running = active
            self.app.process_busy = busy
            with self.subTest(active=active, busy=busy), patch.object(imgui, 'begin_disabled', wraps=begin_disabled) as disabled:
                self.render()
            disabled.assert_any_call(True)
        self.app._load_processes.assert_not_called()
        self.app._load_process_details.assert_not_called()

    def test_export_requests_native_save_dialog_without_writing_files(self):
        self.load_snapshot()
        with self.click_button('Export CSV'), patch.object(processes.pfd, 'save_file') as save:
            self.render()
        save.assert_called_with('Export process listing', str(Path.home() / 'Downloads' / 'harmony-processes.csv'))
        self.assertIs(self.app.file_dialog, save.return_value)
        self.assertEqual(self.app.file_dialog_target, ('process-index', 'export'))


if __name__ == '__main__':
    unittest.main()
