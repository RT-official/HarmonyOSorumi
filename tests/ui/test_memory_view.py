from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.backend import RuntimeSnapshot
from gui.imgui_app import HarmonyEmulatorApp
from gui.memory_inspector import MAX_DUMP_SIZE, GuestProcess, MemoryMapSnapshot, MemoryRegion
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.store import InstanceRecord
from gui.views import memory


class MemoryViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.root = Path('/unused/project')
        self.app.dark = False
        self.instance = InstanceRecord('demo', 'Demo', '/unused/device.json')
        self.spec = RESEARCH_TOOL_BY_KEY['memory']
        self.app.status_snapshot = RuntimeSnapshot(True, config=self.instance.config)
        self.app.mcp_close_pending = False
        self.app.modal_payload = (self.spec, self.instance)
        self.app.research_filter = ''
        self.app.research_option = 0
        self.app.memory_snapshot = None
        self.app.memory_processes = ()
        self.app.memory_process_index = 0
        self.app.memory_filtered_regions = ()
        self.app.memory_selected_region = None
        self.app.memory_busy = False
        self.app.memory_error = ''
        self.app.memory_operation = 'Loading memory maps...'
        self.app._load_memory_processes = Mock()
        self.app._load_memory_maps = Mock()
        self.app._close_modal = Mock()
        self.processes = (GuestProcess(123, 'root', 'first'), GuestProcess(456, 'root', 'second'))
        self.regions = (
            MemoryRegion(0x1000, 0x2000, 'r-xp', 0, '00:00', 0, '/system/bin/example'),
            MemoryRegion(0x2000, 0x3000, 'rw-p', 0, '00:00', 0, '[heap]'),
            MemoryRegion(0x3000, 0x4000, '---p', 0, '00:00', 0, ''),
        )

    def load_snapshot(self):
        self.app.memory_processes = self.processes
        self.app.memory_snapshot = MemoryMapSnapshot(self.processes[0], self.regions)
        self.app.memory_filtered_regions = self.regions

    def render(self, size=(1400.0, 1000.0)):
        imgui.create_context()
        try:
            io = imgui.get_io()
            io.display_size = size
            io.delta_time = 1 / 60
            io.set_ini_filename('')
            io.backend_flags |= imgui.BackendFlags_.renderer_has_textures
            for _ in range(3):
                imgui.new_frame()
                imgui.open_popup('Research Tool')
                self.app._render_memory_inspector_modal(self.spec, self.instance)
                imgui.render()
        finally:
            imgui.destroy_context()

    def click_button(self, suffix):
        button = imgui.button

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return label == suffix or label.endswith('  ' + suffix)

        return patch.object(imgui, 'button', side_effect=click)

    def test_coordinator_delegates_to_memory_view(self):
        with patch.object(memory, 'render') as render:
            self.app._render_memory_inspector_modal(self.spec, self.instance)
        render.assert_called_once_with(self.app, self.spec, self.instance)

    def test_closed_modal_does_not_render_or_request_data(self):
        with patch.object(self.app, '_begin_modal', return_value=False), patch.object(imgui, 'begin_child') as child:
            self.app._render_memory_inspector_modal(self.spec, self.instance)
        child.assert_not_called()
        self.app._load_memory_processes.assert_not_called()
        self.app._load_memory_maps.assert_not_called()

    def test_empty_busy_error_and_stopped_states_render_in_both_layouts(self):
        for active, busy, error in ((True, False, ''), (True, True, ''),
                                     (True, False, 'Memory unavailable'), (False, False, '')):
            for dark, size in ((False, (1400.0, 1000.0)), (True, (800.0, 700.0))):
                with self.subTest(active=active, busy=busy, error=error, dark=dark):
                    self.app.status_snapshot.running = active
                    self.app.memory_busy = busy
                    self.app.memory_error = error
                    self.app.dark = dark
                    self.render(size)
        self.app._load_memory_maps.assert_not_called()

    def test_process_selection_clears_stale_mappings_without_loading(self):
        self.load_snapshot()
        self.app.memory_selected_region = self.regions[0]
        combo = imgui.combo

        def select_process(label, selected, choices, *args, **kwargs):
            combo(label, selected, choices, *args, **kwargs)
            return (True, 1) if label == '##memory-process' else (False, selected)

        with patch.object(imgui, 'combo', side_effect=select_process):
            self.render()
        self.assertEqual(self.app.memory_process_index, 1)
        self.assertEqual(self.app.research_filter, '456')
        self.assertIsNone(self.app.memory_snapshot)
        self.assertEqual(self.app.memory_filtered_regions, ())
        self.assertIsNone(self.app.memory_selected_region)
        self.app._load_memory_maps.assert_not_called()

    def test_permission_filters_use_existing_matching_and_clear_hidden_selection(self):
        self.load_snapshot()
        combo = imgui.combo
        for option, permission in enumerate(self.spec.options):
            self.app.memory_selected_region = self.regions[2]

            def select_permission(label, selected, choices, *args, **kwargs):
                combo(label, selected, choices, *args, **kwargs)
                return (True, option) if label == '##memory-permissions' else (False, selected)

            with self.subTest(permission=permission), patch.object(imgui, 'combo', side_effect=select_permission):
                self.render()
            expected = tuple(region for region in self.regions if region.matches(permission))
            self.assertEqual(self.app.memory_filtered_regions, expected)
            if self.regions[2] not in expected:
                self.assertIsNone(self.app.memory_selected_region)

    def test_mapping_selection_keeps_region_identity(self):
        self.load_snapshot()
        selectable = imgui.selectable

        def select(label, *args, **kwargs):
            selectable(label, *args, **kwargs)
            return '##memory-2000-1' in label, False

        with patch.object(imgui, 'selectable', side_effect=select):
            self.render()
        self.assertIs(self.app.memory_selected_region, self.regions[1])

    def test_process_refresh_load_maps_and_close_use_existing_callbacks(self):
        self.load_snapshot()
        with self.click_button('Processes'):
            self.render()
        self.app._load_memory_processes.assert_called_with()
        with self.click_button('Load Maps'):
            self.render()
        self.app._load_memory_maps.assert_called_with()
        with self.click_button('Close'):
            self.render()
        self.app._close_modal.assert_called_with()

    def test_dump_and_export_request_existing_dialog_paths_without_writes(self):
        self.load_snapshot()
        self.app.memory_selected_region = self.regions[0]
        for action, title, filename, target in (
            ('Export Maps', 'Export memory maps', 'memory-maps-123.csv', ('memory-maps', 'export')),
            ('Dump Region', 'Dump memory region', 'memory-123-1000-2000.bin', ('memory-dump', 'dump')),
        ):
            with self.subTest(action=action), self.click_button(action), patch.object(memory.pfd, 'save_file') as save:
                self.render()
            save.assert_called_with(title, str(self.app.root / 'runtime' / 'gui' / 'exports' / filename))
            self.assertIs(self.app.file_dialog, save.return_value)
            self.assertEqual(self.app.file_dialog_target, target)

    def test_dump_controls_keep_readability_size_and_busy_guards(self):
        self.load_snapshot()
        begin_disabled, end_disabled, button = imgui.begin_disabled, imgui.end_disabled, imgui.button
        for selected, busy, expected in (
            (None, False, True), (self.regions[2], False, True), (self.regions[0], True, True),
            (replace(self.regions[0], end=0x1000 + MAX_DUMP_SIZE + 1), False, True),
            (replace(self.regions[0], end=0x1000 + MAX_DUMP_SIZE), False, False),
        ):
            self.app.memory_selected_region = selected
            self.app.memory_busy = busy
            stack, observed = [], []

            def begin(disabled=True):
                stack.append(disabled)
                begin_disabled(disabled)

            def end():
                end_disabled()
                stack.pop()

            def observe(label, *args, **kwargs):
                if label.endswith('Dump Region'):
                    observed.append(any(stack))
                return button(label, *args, **kwargs)

            with self.subTest(selected=selected, busy=busy), patch.object(imgui, 'begin_disabled', side_effect=begin), patch.object(
                imgui, 'end_disabled', side_effect=end
            ), patch.object(imgui, 'button', side_effect=observe):
                self.render()
            self.assertEqual(observed, [expected] * 3)
            self.assertEqual(stack, [])


if __name__ == '__main__':
    unittest.main()
