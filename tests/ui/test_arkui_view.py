from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.arkui_inspector import ArkUiBounds, ArkUiNode, ArkUiSnapshot
from gui.backend import RuntimeSnapshot
from gui.imgui_app import HarmonyEmulatorApp
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.store import InstanceRecord
from gui.views import arkui


class ArkUiViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.root = Path('/unused/project')
        self.app.dark = False
        self.instance = InstanceRecord('demo', 'Demo', '/unused/device.json')
        self.spec = RESEARCH_TOOL_BY_KEY['arkui']
        self.app.status_snapshot = RuntimeSnapshot(True, config=self.instance.config)
        self.app.mcp_close_pending = False
        self.app.modal_payload = (self.spec, self.instance)
        self.app.research_filter = ''
        self.app.research_option = 0
        self.app.arkui_snapshot = None
        self.app.arkui_selected = None
        self.app.arkui_filtered = ()
        self.app.arkui_busy = False
        self.app.arkui_error = ''
        self.app.arkui_bundle = ''
        self.app.arkui_separate_windows = False
        self.app.arkui_include_fonts = False
        self.app.arkui_live_refresh = False
        self.app.arkui_input_text = ''
        self.app.arkui_edit_key = ''
        self.app._load_arkui = Mock()
        self.app._run_arkui_action = Mock()
        self.app._set_arkui_property = Mock()
        self.app._close_modal = Mock()
        node = ArkUiNode(
            key='input', parent='', depth=0, position=0, node_type='TextInput', component_id='search-field',
            text='Original text', description='Search', bundle='org.example.demo', window_id='1',
            bounds=ArkUiBounds(10, 20, 200, 80), enabled=True, visible=True, clickable=True,
            long_clickable=False, scrollable=False, checkable=True, checked=False,
            focused=False, selected=False, attributes={'text': 'Original text', 'enabled': True})
        self.nodes = (node, replace(node, key='label', node_type='Text', text='Label', component_id='label',
                                    clickable=False, checkable=False, enabled=False, visible=False))

    def load_snapshot(self):
        self.app.arkui_snapshot = ArkUiSnapshot('2026-11-28 12:30:00', 'org.example.demo', 1, self.nodes, {})
        self.app.arkui_filtered = self.nodes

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
                self.app._render_arkui_inspector_modal(self.spec, self.instance)
                imgui.render()
        finally:
            imgui.destroy_context()

    def click_button(self, suffix):
        button = imgui.button

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return label == suffix or label.endswith('  ' + suffix)

        return patch.object(imgui, 'button', side_effect=click)

    def test_coordinator_delegates_to_arkui_view(self):
        with patch.object(arkui, 'render') as render:
            self.app._render_arkui_inspector_modal(self.spec, self.instance)
        render.assert_called_once_with(self.app, self.spec, self.instance)

    def test_closed_modal_does_not_render_or_request_data(self):
        with patch.object(self.app, '_begin_modal', return_value=False), patch.object(imgui, 'begin_child') as child:
            self.app._render_arkui_inspector_modal(self.spec, self.instance)
        child.assert_not_called()
        self.app._load_arkui.assert_not_called()

    def test_empty_busy_error_and_stopped_states_render_in_both_layouts(self):
        for active, busy, error in ((True, False, ''), (True, True, ''),
                                     (True, False, 'uitest unavailable'), (False, False, '')):
            for dark, size in ((False, (1400.0, 1000.0)), (True, (900.0, 720.0))):
                with self.subTest(active=active, busy=busy, error=error, dark=dark):
                    self.app.status_snapshot.running = active
                    self.app.arkui_busy = busy
                    self.app.arkui_error = error
                    self.app.dark = dark
                    self.render(size)
        self.app._run_arkui_action.assert_not_called()

    def test_node_selection_initializes_text_editor_and_read_only_attributes(self):
        self.load_snapshot()
        selectable, multiline = imgui.selectable, imgui.input_text_multiline

        def select(label, *args, **kwargs):
            selectable(label, *args, **kwargs)
            return label.endswith('##arkui-input'), False

        with patch.object(imgui, 'selectable', side_effect=select), patch.object(imgui, 'input_text_multiline', wraps=multiline) as details:
            self.render()
        self.assertIs(self.app.arkui_selected, self.nodes[0])
        self.assertEqual(self.app.arkui_edit_key, 'input')
        self.assertEqual(self.app.arkui_input_text, 'Original text')
        self.assertEqual(json.loads(details.call_args.args[1]), self.nodes[0].attributes)
        self.assertEqual(details.call_args.args[3], imgui.InputTextFlags_.read_only)

    def test_query_and_view_filters_keep_existing_selection_fallback(self):
        self.load_snapshot()
        input_text = imgui.input_text_with_hint

        def filter_nodes(label, hint, value, *args, **kwargs):
            input_text(label, hint, value, *args, **kwargs)
            return (True, 'search-field') if label == '##arkui-filter' else (False, value)

        with patch.object(imgui, 'input_text_with_hint', side_effect=filter_nodes):
            self.render()
        self.assertEqual(self.app.arkui_filtered, self.nodes[:1])
        self.assertIs(self.app.arkui_selected, self.nodes[0])
        self.app.research_filter = ''
        for index, view in enumerate(self.spec.options):
            with self.subTest(view=view), patch.object(imgui, 'combo', return_value=(True, index)):
                self.render()
            self.assertEqual(self.app.arkui_filtered, tuple(node for node in self.nodes if node.matches('', view)))
        self.assertIs(self.app.arkui_snapshot.nodes, self.nodes)

    def test_collection_options_and_refresh_use_existing_state(self):
        checkbox = imgui.checkbox

        def enable(label, value):
            checkbox(label, value)
            return True, True

        with patch.object(imgui, 'checkbox', side_effect=enable), self.click_button('Refresh'):
            self.render()
        self.assertTrue(self.app.arkui_separate_windows)
        self.assertTrue(self.app.arkui_include_fonts)
        self.assertTrue(self.app.arkui_live_refresh)
        self.app._load_arkui.assert_called_with()

    def test_click_actions_dispatch_selected_node_without_guest_access(self):
        self.load_snapshot()
        self.app.arkui_selected = self.nodes[0]
        for label, action in (('Click', 'click'), ('Double Click', 'double-click'), ('Long Click', 'long-click')):
            with self.subTest(label=label), self.click_button(label):
                self.render()
            self.app._run_arkui_action.assert_called_with(self.nodes[0], action)

    def test_property_actions_use_text_and_current_node_state(self):
        self.load_snapshot()
        self.app.arkui_selected = self.nodes[0]
        self.app.arkui_input_text = 'Updated text'
        for label, name, value in (('Apply Text', 'text', 'Updated text'), ('Toggle Checked', 'checked', 'True'),
                                    ('Focus', 'focused', 'true'), ('Toggle Selected', 'selected', 'True')):
            with self.subTest(label=label), self.click_button(label):
                self.render()
            self.app._set_arkui_property.assert_called_with(self.nodes[0], name, value)
        self.assertEqual(self.nodes[0].text, 'Original text')

    def test_capture_export_and_close_keep_existing_dialog_routes(self):
        self.load_snapshot()
        self.app.arkui_selected = self.nodes[0]
        for action, title, directory, suffix, target in (
            ('Capture', 'Save highlighted ArkUI component', 'captures', 'png', ('arkui-capture', 'save')),
            ('Export JSON', 'Export ArkUI hierarchy', 'exports', 'json', ('arkui-export', 'save')),
        ):
            with self.subTest(action=action), self.click_button(action), patch.object(arkui, 'datetime') as clock, patch.object(arkui.pfd, 'save_file') as save:
                clock.now.return_value = datetime(2026, 11, 28, 12, 30, 0)
                self.render()
            save.assert_called_with(title, str(self.app.root / 'runtime' / 'gui' / directory / f'arkui-20261128-123000.{suffix}'))
            self.assertIs(self.app.file_dialog, save.return_value)
            self.assertEqual(self.app.file_dialog_target, target)
        with self.click_button('Close'):
            self.render()
        self.app._close_modal.assert_called_with()

    def test_edit_controls_keep_selection_runtime_and_node_type_guards(self):
        self.load_snapshot()
        begin_disabled, end_disabled, button = imgui.begin_disabled, imgui.end_disabled, imgui.button
        for selected, active, busy in ((None, True, False), (self.nodes[0], False, False),
                                        (self.nodes[0], True, True), (self.nodes[0], True, False),
                                        (self.nodes[1], True, False)):
            self.app.arkui_selected = selected
            self.app.status_snapshot.running = active
            self.app.arkui_busy = busy
            stack, observed = [], {}

            def begin(disabled=True):
                stack.append(disabled)
                begin_disabled(disabled)

            def end():
                end_disabled()
                stack.pop()

            def observe(label, *args, **kwargs):
                if label in {'Apply Text', 'Toggle Checked', 'Focus'}:
                    observed[label] = any(stack)
                return button(label, *args, **kwargs)

            with self.subTest(selected=selected, active=active, busy=busy), patch.object(imgui, 'begin_disabled', side_effect=begin), patch.object(
                imgui, 'end_disabled', side_effect=end
            ), patch.object(imgui, 'button', side_effect=observe):
                self.render()
            blocked = selected is None or busy or not active
            self.assertEqual(observed, {
                'Apply Text': blocked or selected.node_type not in {'TextInput', 'TextArea', 'Search'},
                'Toggle Checked': blocked or not selected.checkable, 'Focus': blocked,
            })
            self.assertEqual(stack, [])
        self.app._set_arkui_property.assert_not_called()


if __name__ == '__main__':
    unittest.main()
