from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.backend import RuntimeSnapshot
from gui.filesystem_explorer import FileSystemEntry, FileSystemSnapshot
from gui.imgui_app import HarmonyEmulatorApp
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.store import InstanceRecord
from gui.views import filesystem


class FileSystemViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.dark = False
        self.instance = InstanceRecord('demo', 'Demo', '/unused/device.json')
        self.spec = RESEARCH_TOOL_BY_KEY['filesystem']
        self.app.status_snapshot = RuntimeSnapshot(True, config=self.instance.config)
        self.app.mcp_close_pending = False
        self.app.modal_payload = (self.spec, self.instance)
        self.app.research_filter = ''
        self.app.research_option = 0
        self.app.filesystem_snapshot = None
        self.app.filesystem_path = '/data/manual'
        self.app.filesystem_entries = ()
        self.app.filesystem_selected = None
        self.app.filesystem_busy = False
        self.app.filesystem_error = ''
        self.app._load_filesystem = Mock()
        self.app._close_modal = Mock()
        self.entries = (
            FileSystemEntry('/data/files', 'files', 'd', '0755', 'root', 0, 0),
            FileSystemEntry('/data/file.txt', 'file.txt', 'f', '0644', 'root', 4096, 0),
            FileSystemEntry('/data/link', 'link', 'l', '0777', 'root', 10, 0, '/data/files'),
        )

    def load_snapshot(self):
        self.app.filesystem_snapshot = FileSystemSnapshot('/data', self.entries)
        self.app.filesystem_entries = self.entries

    def render(self, size=(1400.0, 1000.0)):
        imgui.create_context()
        try:
            io = imgui.get_io()
            io.display_size = size
            io.delta_time = 1 / 60
            io.set_ini_filename('')
            io.backend_flags |= imgui.BackendFlags_.renderer_has_textures
            for _ in range(2):
                imgui.new_frame()
                imgui.open_popup('Research Tool')
                self.app._render_filesystem_modal(self.spec, self.instance)
                imgui.render()
        finally:
            imgui.destroy_context()

    def click_button(self, suffix):
        button = imgui.button

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return label == suffix or label.endswith('  ' + suffix)

        return patch.object(imgui, 'button', side_effect=click)

    def test_coordinator_delegates_to_filesystem_view(self):
        with patch.object(filesystem, 'render') as render:
            self.app._render_filesystem_modal(self.spec, self.instance)
        render.assert_called_once_with(self.app, self.spec, self.instance)

    def test_closed_modal_does_not_render_or_request_data(self):
        with patch.object(self.app, '_begin_modal', return_value=False), patch.object(imgui, 'begin_child') as child:
            self.app._render_filesystem_modal(self.spec, self.instance)
        child.assert_not_called()
        self.app._load_filesystem.assert_not_called()

    def test_empty_busy_error_and_stopped_states_render_in_both_layouts(self):
        for active, busy, error in ((True, False, ''), (True, True, ''),
                                     (True, False, 'Permission denied'), (False, False, '')):
            for dark, size in ((False, (1400.0, 1000.0)), (True, (800.0, 700.0))):
                with self.subTest(active=active, busy=busy, error=error, dark=dark):
                    self.app.status_snapshot.running = active
                    self.app.filesystem_busy = busy
                    self.app.filesystem_error = error
                    self.app.dark = dark
                    self.render(size)
        self.app._load_filesystem.assert_not_called()

    def test_parent_and_refresh_use_loaded_path_or_manual_path(self):
        for snapshot, parent, current in ((False, '/data', '/data/manual'), (True, '/', '/data')):
            if snapshot:
                self.load_snapshot()
            with self.subTest(snapshot=snapshot), self.click_button('Parent'):
                self.render()
            self.app._load_filesystem.assert_called_with(parent)
            with self.click_button('Refresh'):
                self.render()
            self.app._load_filesystem.assert_called_with(current)

    def test_open_path_and_enter_use_current_input(self):
        with self.click_button('Open Path'):
            self.render()
        self.app._load_filesystem.assert_called_with('/data/manual')
        input_text = imgui.input_text

        def submit(*args, **kwargs):
            input_text(*args, **kwargs)
            return True, '/system'

        with patch.object(imgui, 'input_text', side_effect=submit):
            self.render()
        self.app._load_filesystem.assert_called_with('/system')
        self.assertEqual(self.app.filesystem_path, '/system')

    def test_selecting_entries_and_opening_directories_or_links_keeps_identity(self):
        self.load_snapshot()
        selectable = imgui.selectable
        for entry in self.entries:
            def select(label, *args, **kwargs):
                selectable(label, *args, **kwargs)
                return label == f'{entry.name}##filesystem-{entry.path}', False

            with self.subTest(entry=entry.name), patch.object(imgui, 'selectable', side_effect=select):
                self.render()
            self.assertIs(self.app.filesystem_selected, entry)
            if entry.kind != 'f':
                with self.click_button('Open Entry'):
                    self.render()
                self.app._load_filesystem.assert_called_with(entry.path)

    def test_filter_changes_use_existing_name_and_type_matching(self):
        self.load_snapshot()
        self.app.filesystem_selected = self.entries[0]
        input_text = imgui.input_text_with_hint

        def filter_entries(*args, **kwargs):
            input_text(*args, **kwargs)
            return True, 'file.txt'

        with patch.object(imgui, 'input_text_with_hint', side_effect=filter_entries):
            self.render()
        self.assertEqual(self.app.filesystem_entries, (self.entries[1],))
        self.assertIsNone(self.app.filesystem_selected)
        self.app.research_filter = ''
        for option, kind in ((1, 'f'), (2, 'd'), (3, 'l')):
            with self.subTest(option=option), patch.object(imgui, 'combo', return_value=(True, option)):
                self.render()
            self.assertEqual(self.app.filesystem_entries, tuple(entry for entry in self.entries if entry.kind == kind))

    def test_receive_export_and_close_use_existing_dialog_routes(self):
        self.load_snapshot()
        for selected in self.entries[1:]:
            self.app.filesystem_selected = selected
            with self.subTest(selected=selected.name), self.click_button('Receive'), patch.object(filesystem.pfd, 'save_file') as save:
                self.render()
            save.assert_called_with('Receive guest file', str(Path.home() / 'Downloads' / selected.name))
            self.assertIs(self.app.file_dialog, save.return_value)
            self.assertEqual(self.app.file_dialog_target, ('filesystem-file', 'receive'))
        with self.click_button('Export CSV'), patch.object(filesystem.pfd, 'save_file') as save:
            self.render()
        save.assert_called_with('Export guest directory listing', str(Path.home() / 'Downloads' / 'harmony-filesystem.csv'))
        self.assertEqual(self.app.file_dialog_target, ('filesystem-index', 'export'))
        with self.click_button('Close'):
            self.render()
        self.app._close_modal.assert_called_with()

    def test_busy_and_stopped_instances_disable_remote_controls(self):
        self.load_snapshot()
        self.app.filesystem_selected = self.entries[1]
        begin_disabled = imgui.begin_disabled
        for active, busy in ((False, False), (True, True)):
            self.app.status_snapshot.running = active
            self.app.filesystem_busy = busy
            with self.subTest(active=active, busy=busy), patch.object(imgui, 'begin_disabled', wraps=begin_disabled) as disabled:
                self.render()
            disabled.assert_any_call(True)
        self.app._load_filesystem.assert_not_called()


if __name__ == '__main__':
    unittest.main()
