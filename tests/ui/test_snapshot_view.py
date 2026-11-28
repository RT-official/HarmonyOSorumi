from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.backend import RuntimeSnapshot
from gui.imgui_app import HarmonyEmulatorApp
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.snapshots import SnapshotEntry
from gui.store import InstanceRecord
from gui.views import snapshots


class SnapshotViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.dark = False
        self.instance = InstanceRecord('demo', 'Demo', '/unused/device.json')
        self.spec = RESEARCH_TOOL_BY_KEY['snapshots']
        self.app.status_snapshot = RuntimeSnapshot(True, config=self.instance.config)
        self.app.mcp_close_pending = False
        self.app.modal_payload = (self.spec, self.instance)
        self.app.research_filter = ''
        self.app.research_option = 0
        self.app.snapshots = ()
        self.app.snapshots_filtered = ()
        self.app.snapshot_selected = None
        self.app.snapshot_confirmation = ''
        self.app.snapshot_name = ''
        self.app.snapshot_description = ''
        self.app.snapshot_busy = False
        self.app.snapshot_error = ''
        self.app.snapshot_operation = 'Creating snapshot...'
        self.app._run_snapshot_operation = Mock()
        self.app._close_modal = Mock()
        self.entries = (
            SnapshotEntry('first', 'First checkpoint', '2026-11-28 12:00:00', '1 MiB', '00:00:10', 'Ready', 'Browser open'),
            SnapshotEntry('second', 'Second checkpoint', '2026-11-28 13:00:00', '2 MiB', '00:00:20', 'Invalid', 'Test checkpoint'),
        )

    def load_snapshots(self):
        self.app.snapshots = self.entries
        self.app.snapshots_filtered = self.entries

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
                self.app._render_snapshots_modal(self.spec, self.instance)
                imgui.render()
        finally:
            imgui.destroy_context()

    def click_button(self, suffix):
        button = imgui.button

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return label == suffix or label.endswith('  ' + suffix)

        return patch.object(imgui, 'button', side_effect=click)

    def test_coordinator_delegates_to_snapshot_view(self):
        with patch.object(snapshots, 'render') as render:
            self.app._render_snapshots_modal(self.spec, self.instance)
        render.assert_called_once_with(self.app, self.spec, self.instance)

    def test_closed_modal_does_not_render_or_run_operations(self):
        with patch.object(self.app, '_begin_modal', return_value=False), patch.object(imgui, 'begin_child') as child:
            self.app._render_snapshots_modal(self.spec, self.instance)
        child.assert_not_called()
        self.app._run_snapshot_operation.assert_not_called()

    def test_empty_busy_error_and_stopped_states_render_in_both_layouts(self):
        for active, busy, error in ((True, False, ''), (True, True, ''),
                                     (True, False, 'Checkpoint unavailable'), (False, False, '')):
            for dark, size in ((False, (1400.0, 1000.0)), (True, (900.0, 720.0))):
                with self.subTest(active=active, busy=busy, error=error, dark=dark):
                    self.app.status_snapshot.running = active
                    self.app.snapshot_busy = busy
                    self.app.snapshot_error = error
                    self.app.dark = dark
                    self.render(size)
        self.app._run_snapshot_operation.assert_not_called()

    def test_selection_clears_pending_confirmation(self):
        self.load_snapshots()
        self.app.snapshot_confirmation = 'restore:first'
        selectable = imgui.selectable

        def select(label, *args, **kwargs):
            selectable(label, *args, **kwargs)
            return label.endswith('##snapshot-1'), False

        with patch.object(imgui, 'selectable', side_effect=select):
            self.render()
        self.assertIs(self.app.snapshot_selected, self.entries[1])
        self.assertEqual(self.app.snapshot_confirmation, '')
        self.app._run_snapshot_operation.assert_not_called()

    def test_query_and_state_filters_keep_selection_and_confirmation_rules(self):
        self.load_snapshots()
        self.app.snapshot_selected = self.entries[0]
        self.app.snapshot_confirmation = 'delete:first'
        input_text = imgui.input_text_with_hint

        def filter_snapshots(label, hint, value, *args, **kwargs):
            input_text(label, hint, value, *args, **kwargs)
            return (True, 'second') if label == '##snapshot-filter' else (False, value)

        with patch.object(imgui, 'input_text_with_hint', side_effect=filter_snapshots):
            self.render()
        self.assertEqual(self.app.snapshots_filtered, self.entries[1:])
        self.assertIsNone(self.app.snapshot_selected)
        self.assertEqual(self.app.snapshot_confirmation, '')
        self.app.research_filter = ''
        for index, state in enumerate(self.spec.options):
            with self.subTest(state=state), patch.object(imgui, 'combo', return_value=(True, index)):
                self.render()
            expected = tuple(entry for entry in self.entries if state == 'All snapshots' or entry.state == state)
            self.assertEqual(self.app.snapshots_filtered, expected)
        self.assertIs(self.app.snapshots, self.entries)

    def test_form_create_refresh_and_close_keep_existing_callbacks(self):
        input_text = imgui.input_text_with_hint

        def edit(label, hint, value, *args, **kwargs):
            input_text(label, hint, value, *args, **kwargs)
            values = {'##snapshot-name': 'New checkpoint', '##snapshot-description': 'Browser open'}
            return label in values, values.get(label, value)

        with patch.object(imgui, 'input_text_with_hint', side_effect=edit), self.click_button('Create'):
            self.render()
        self.assertEqual(self.app.snapshot_name, 'New checkpoint')
        self.assertEqual(self.app.snapshot_description, 'Browser open')
        self.app._run_snapshot_operation.assert_called_with('create', self.instance)
        with self.click_button('Refresh'):
            self.render()
        self.app._run_snapshot_operation.assert_called_with('refresh', self.instance)
        with self.click_button('Close'):
            self.render()
        self.app._close_modal.assert_called_with()

    def test_restore_and_delete_require_separate_confirmation_clicks(self):
        self.load_snapshots()
        self.app.snapshot_selected = self.entries[0]
        for action, label in (('restore', 'Restore'), ('delete', 'Delete')):
            self.app._run_snapshot_operation.reset_mock()
            with self.subTest(action=action), self.click_button(label):
                self.render()
            self.assertEqual(self.app.snapshot_confirmation, f'{action}:first')
            self.app._run_snapshot_operation.assert_not_called()
            with self.click_button(f'Confirm {label}'):
                self.render()
            self.app._run_snapshot_operation.assert_called_once_with(action, self.instance, self.entries[0])
            self.assertEqual(self.app.snapshot_confirmation, '')

    def test_pending_confirmation_cannot_restore_another_snapshot(self):
        self.load_snapshots()
        self.app.snapshot_selected = self.entries[1]
        self.app.snapshot_confirmation = 'restore:first'
        with self.click_button('Restore'):
            self.render()
        self.assertEqual(self.app.snapshot_confirmation, 'restore:second')
        self.app._run_snapshot_operation.assert_not_called()

    def test_busy_stopped_and_missing_selection_disable_snapshot_controls(self):
        self.load_snapshots()
        begin_disabled, end_disabled, button = imgui.begin_disabled, imgui.end_disabled, imgui.button
        for active, busy, selected in ((False, False, True), (True, True, True), (True, False, False), (True, False, True)):
            self.app.status_snapshot.running = active
            self.app.snapshot_busy = busy
            self.app.snapshot_selected = self.entries[0] if selected else None
            stack, observed = [], {}

            def begin(disabled=True):
                stack.append(disabled)
                begin_disabled(disabled)

            def end():
                end_disabled()
                stack.pop()

            def observe(label, *args, **kwargs):
                for action in ('Create', 'Refresh', 'Restore', 'Delete'):
                    if label in {action, 'Confirm ' + action} or label.endswith('  ' + action):
                        observed[action] = any(stack)
                return button(label, *args, **kwargs)

            with self.subTest(active=active, busy=busy, selected=selected), patch.object(imgui, 'begin_disabled', side_effect=begin), patch.object(
                imgui, 'end_disabled', side_effect=end
            ), patch.object(imgui, 'button', side_effect=observe):
                self.render()
            blocked = busy or not active
            self.assertEqual(observed, {'Create': blocked, 'Refresh': blocked,
                                        'Restore': blocked or not selected, 'Delete': blocked or not selected})
            self.assertEqual(stack, [])
        self.app._run_snapshot_operation.assert_not_called()


if __name__ == '__main__':
    unittest.main()
