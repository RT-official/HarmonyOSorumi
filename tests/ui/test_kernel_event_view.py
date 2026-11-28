from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.backend import RuntimeSnapshot
from gui.imgui_app import HarmonyEmulatorApp
from gui.kernel_events import KernelEvent, KernelEventSnapshot
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.store import InstanceRecord
from gui.views import kernel_events


class KernelEventViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.root = Path('/unused/project')
        self.app.dark = False
        self.instance = InstanceRecord('demo', 'Demo', '/unused/device.json')
        self.spec = RESEARCH_TOOL_BY_KEY['kernel-events']
        self.app.status_snapshot = RuntimeSnapshot(True, config=self.instance.config)
        self.app.mcp_close_pending = False
        self.app.modal_payload = (self.spec, self.instance)
        self.app.research_filter = ''
        self.app.research_option = 0
        self.app.kernel_events = KernelEventSnapshot('Stopped', (), 0, 0, (), '')
        self.app.kernel_events_auto_scroll = False
        self.app.kernel_events_rendered_count = 0
        self.app.backend = Mock()
        self.app._start_kernel_events = Mock()
        self.app._stop_kernel_events = Mock()
        self.app._mark_kernel_events_dirty = Mock()
        self.app._close_modal = Mock()
        self.events = (
            KernelEvent(1.25, 'worker', 123, 124, 0, 'Process', 'sched_process_fork', 'child_pid=125'),
            KernelEvent(2.5, 'allocator', 456, 456, 1, 'Memory', 'mm_page_alloc', 'order=1'),
        )

    def load_snapshot(self, state='Stopped'):
        self.app.kernel_events = KernelEventSnapshot(state, self.events, 2, 0,
                                                     ('sched/sched_process_fork', 'kmem/mm_page_alloc'), '')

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
                self.app._render_kernel_event_modal(self.spec, self.instance)
                imgui.render()
        finally:
            imgui.destroy_context()

    def click_button(self, suffix):
        button = imgui.button

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return label == suffix or label.endswith('  ' + suffix)

        return patch.object(imgui, 'button', side_effect=click)

    def test_coordinator_delegates_to_kernel_event_view(self):
        with patch.object(kernel_events, 'render') as render:
            self.app._render_kernel_event_modal(self.spec, self.instance)
        render.assert_called_once_with(self.app, self.spec, self.instance)

    def test_closed_modal_does_not_render_or_start_capture(self):
        with patch.object(self.app, '_begin_modal', return_value=False), patch.object(imgui, 'begin_child') as child:
            self.app._render_kernel_event_modal(self.spec, self.instance)
        child.assert_not_called()
        self.app._start_kernel_events.assert_not_called()

    def test_capture_states_render_in_both_layouts_and_themes(self):
        for state in ('Stopped', 'Starting', 'Running', 'Paused', 'Stopping', 'Failed'):
            for active, dark, size in ((True, False, (1400.0, 1000.0)), (False, True, (800.0, 700.0))):
                with self.subTest(state=state, active=active):
                    self.load_snapshot(state)
                    if state == 'Failed':
                        self.app.kernel_events = replace(self.app.kernel_events, error='tracefs unavailable')
                    self.app.status_snapshot.running = active
                    self.app.dark = dark
                    self.render(size)
        self.app._start_kernel_events.assert_not_called()
        self.app._stop_kernel_events.assert_not_called()

    def test_query_and_category_filters_keep_matching_events(self):
        self.load_snapshot()
        text = imgui.text
        for query, option, expected in (('worker', 0, {'sched_process_fork'}), ('456', 0, {'mm_page_alloc'}),
                                         ('order=1', 0, {'mm_page_alloc'}), ('', 1, {'sched_process_fork'}),
                                         ('', 2, {'mm_page_alloc'}), ('missing', 0, set())):
            self.app.research_filter, self.app.research_option = query, option
            with self.subTest(query=query, option=option), patch.object(imgui, 'text', wraps=text) as rendered:
                self.render()
            names = {call.args[0] for call in rendered.call_args_list} & {event.name for event in self.events}
            self.assertEqual(names, expected)
        self.assertIs(self.app.kernel_events.events, self.events)

    def test_table_displays_only_the_last_five_thousand_events(self):
        events = tuple(replace(self.events[0], timestamp=float(index)) for index in range(5002))
        self.app.kernel_events = KernelEventSnapshot('Stopped', events, len(events), 0, (), '')
        text = imgui.text
        with patch.object(imgui, 'text', wraps=text) as rendered:
            self.render()
        values = {call.args[0] for call in rendered.call_args_list}
        self.assertIn('2.000000', values)
        self.assertNotIn('0.000000', values)
        self.assertNotIn('1.000000', values)
        self.assertIs(self.app.kernel_events.events, events)
        self.assertEqual(len(events), 5002)

    def test_capture_actions_keep_existing_callbacks(self):
        for state, action in (('Stopped', 'Start Monitor'), ('Running', 'Pause'),
                               ('Paused', 'Resume'), ('Running', 'Stop')):
            self.load_snapshot(state)
            with self.subTest(state=state, action=action), self.click_button(action):
                self.render()
            if action == 'Start Monitor':
                self.app._start_kernel_events.assert_called_with()
            elif action == 'Stop':
                self.app._stop_kernel_events.assert_called_with()
            else:
                getattr(self.app.backend, 'pause_kernel_events' if action == 'Pause' else 'resume_kernel_events').assert_called_with()
                self.app._mark_kernel_events_dirty.assert_called_with()

    def test_auto_scroll_consumes_new_event_count_without_repeating(self):
        self.load_snapshot('Running')
        self.app.kernel_events_auto_scroll = True
        scroll = imgui.set_scroll_here_y
        with patch.object(imgui, 'set_scroll_here_y', wraps=scroll) as scrolling:
            self.render()
        scrolling.assert_called_once_with(1.0)
        self.assertEqual(self.app.kernel_events_rendered_count, 2)
        with patch.object(imgui, 'set_scroll_here_y', wraps=scroll) as scrolling:
            self.render()
        scrolling.assert_not_called()

    def test_clear_export_and_close_keep_their_routes(self):
        self.load_snapshot()
        with self.click_button('Clear'):
            self.render()
        self.app.backend.clear_kernel_events.assert_called_with()
        self.app._mark_kernel_events_dirty.assert_called_with()
        with self.click_button('Export CSV'), patch.object(kernel_events, 'datetime') as clock, patch.object(kernel_events.pfd, 'save_file') as save:
            clock.now.return_value = datetime(2026, 11, 28, 12, 30, 0)
            self.render()
        save.assert_called_with('Export kernel events', str(self.app.root / 'runtime' / 'gui' / 'exports' / 'kernel-events-20261128-123000.csv'))
        self.assertIs(self.app.file_dialog, save.return_value)
        self.assertEqual(self.app.file_dialog_target, ('kernel-events', 'export'))
        with self.click_button('Close'):
            self.render()
        self.app._close_modal.assert_called_with()

    def test_capturing_disables_filters_and_stopped_instance_disables_start(self):
        begin_disabled, end_disabled = imgui.begin_disabled, imgui.end_disabled
        input_text, button = imgui.input_text_with_hint, imgui.button
        for state, active in (('Stopped', False), ('Starting', True), ('Running', True), ('Paused', True), ('Stopping', True)):
            self.load_snapshot(state)
            self.app.status_snapshot.running = active
            stack, filters, starts = [], [], []

            def begin(disabled=True):
                stack.append(disabled)
                begin_disabled(disabled)

            def end():
                end_disabled()
                stack.pop()

            def observe_filter(*args, **kwargs):
                filters.append(any(stack))
                return input_text(*args, **kwargs)

            def observe_button(label, *args, **kwargs):
                if label.endswith('Start Monitor'):
                    starts.append(any(stack))
                return button(label, *args, **kwargs)

            with self.subTest(state=state), patch.object(imgui, 'begin_disabled', side_effect=begin), patch.object(
                imgui, 'end_disabled', side_effect=end
            ), patch.object(imgui, 'input_text_with_hint', side_effect=observe_filter), patch.object(imgui, 'button', side_effect=observe_button):
                self.render()
            self.assertEqual(filters, [state != 'Stopped'] * 3)
            self.assertEqual(starts, [True] * 3 if state == 'Stopped' else [])
            self.assertEqual(stack, [])


if __name__ == '__main__':
    unittest.main()
