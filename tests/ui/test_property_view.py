from __future__ import annotations

from datetime import datetime
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.backend import RuntimeSnapshot
from gui.imgui_app import HarmonyEmulatorApp
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.store import InstanceRecord
from gui.system_properties import SystemProperty, SystemPropertySnapshot
from gui.views import properties


class PropertyViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.root = Path('/unused/project')
        self.app.dark = False
        self.instance = InstanceRecord('demo', 'Demo', '/unused/device.json')
        self.spec = RESEARCH_TOOL_BY_KEY['properties']
        self.app.status_snapshot = RuntimeSnapshot(True, config=self.instance.config)
        self.app.mcp_close_pending = False
        self.app.modal_payload = (self.spec, self.instance)
        self.app.research_filter = ''
        self.app.research_option = 0
        self.app.property_snapshot = None
        self.app.properties_filtered = ()
        self.app.properties_busy = False
        self.app.properties_error = ''
        self.app._load_system_properties = Mock()
        self.app._close_modal = Mock()
        self.items = (
            SystemProperty('System', 'const.product.name', 'DemoPhone', 'parameter get'),
            SystemProperty('Services', 'ability.100', 'Running', 'hidumper'),
            SystemProperty('Mounts', '/system', 'ext4 ro', '/proc/mounts'),
            SystemProperty('Security', 'SELINUX', 'Enforcing', 'guest security state'),
        )

    def load_snapshot(self):
        self.app.property_snapshot = SystemPropertySnapshot(self.items, tuple(item.source for item in self.items))
        self.app.properties_filtered = self.items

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
                self.app._render_system_property_modal(self.spec, self.instance)
                imgui.render()
        finally:
            imgui.destroy_context()

    def click_button(self, suffix):
        button = imgui.button

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return label == suffix or label.endswith('  ' + suffix)

        return patch.object(imgui, 'button', side_effect=click)

    def test_coordinator_delegates_to_property_view(self):
        with patch.object(properties, 'render') as render:
            self.app._render_system_property_modal(self.spec, self.instance)
        render.assert_called_once_with(self.app, self.spec, self.instance)

    def test_closed_modal_does_not_render_or_request_data(self):
        with patch.object(self.app, '_begin_modal', return_value=False), patch.object(imgui, 'begin_child') as child:
            self.app._render_system_property_modal(self.spec, self.instance)
        child.assert_not_called()
        self.app._load_system_properties.assert_not_called()

    def test_empty_busy_error_and_stopped_states_render_in_both_layouts(self):
        for active, busy, error in ((True, False, ''), (True, True, ''),
                                     (True, False, 'Parameters unavailable'), (False, False, '')):
            for dark, size in ((False, (1400.0, 1000.0)), (True, (800.0, 700.0))):
                with self.subTest(active=active, busy=busy, error=error, dark=dark):
                    self.app.status_snapshot.running = active
                    self.app.properties_busy = busy
                    self.app.properties_error = error
                    self.app.dark = dark
                    self.render(size)
        self.app._load_system_properties.assert_not_called()

    def test_query_and_namespace_filters_preserve_source_snapshot(self):
        self.load_snapshot()
        input_text = imgui.input_text_with_hint
        for query, expected in (('PRODUCT', self.items[:1]), ('demophone', self.items[:1]),
                                  ('hidumper', self.items[1:2]), ('Security', self.items[3:]), ('absent', ())):
            def filter_properties(*args, **kwargs):
                input_text(*args, **kwargs)
                return True, query

            with self.subTest(query=query), patch.object(imgui, 'input_text_with_hint', side_effect=filter_properties):
                self.render()
            self.assertEqual(self.app.properties_filtered, expected)
        self.app.research_filter = ''
        for index, namespace in enumerate(self.spec.options):
            with self.subTest(namespace=namespace), patch.object(imgui, 'combo', return_value=(True, index)):
                self.render()
            expected = tuple(item for item in self.items if namespace == 'All namespaces' or item.namespace == namespace)
            self.assertEqual(self.app.properties_filtered, expected)
        self.assertIs(self.app.property_snapshot.properties, self.items)

    def test_security_summary_keeps_missing_unknown_and_reported_states(self):
        text = imgui.text
        for snapshot, expected in ((None, '-'), (SystemPropertySnapshot(self.items[:1], ()), 'Unknown'),
                                     (SystemPropertySnapshot(self.items, ()), 'Enforcing')):
            self.app.property_snapshot = snapshot
            with self.subTest(expected=expected), patch.object(imgui, 'text', wraps=text) as rendered:
                self.render()
            self.assertIn(expected, {call.args[0] for call in rendered.call_args_list})

    def test_table_and_tooltips_keep_full_keys_and_values(self):
        self.load_snapshot()
        text, tooltip = imgui.text, imgui.set_tooltip
        with patch.object(imgui, 'text', wraps=text) as rendered, patch.object(imgui, 'is_item_hovered', return_value=True), patch.object(
            imgui, 'set_tooltip', wraps=tooltip
        ) as tooltips:
            self.render()
        values = {call.args[0] for call in rendered.call_args_list}
        for item in self.items:
            self.assertTrue({item.namespace, item.key, item.value, item.source} <= values)
            tooltips.assert_any_call(item.key)
            tooltips.assert_any_call(item.value)

    def test_load_is_blocked_when_busy_or_stopped(self):
        for active, busy in ((True, False), (False, False), (True, True)):
            self.app.status_snapshot.running = active
            self.app.properties_busy = busy
            self.app._load_system_properties.reset_mock()
            with self.subTest(active=active, busy=busy), self.click_button('Load Properties'):
                self.render()
            if active and not busy:
                self.app._load_system_properties.assert_called_with()
            else:
                self.app._load_system_properties.assert_not_called()

    def test_export_and_close_keep_existing_dialog_routes(self):
        self.load_snapshot()
        with self.click_button('Export CSV'), patch.object(properties, 'datetime') as clock, patch.object(properties.pfd, 'save_file') as save:
            clock.now.return_value = datetime(2026, 11, 28, 12, 30, 0)
            self.render()
        save.assert_called_with('Export system properties', str(self.app.root / 'runtime' / 'gui' / 'exports' / 'system-properties-20261128-123000.csv'))
        self.assertIs(self.app.file_dialog, save.return_value)
        self.assertEqual(self.app.file_dialog_target, ('system-properties', 'export'))
        with self.click_button('Close'):
            self.render()
        self.app._close_modal.assert_called_with()


if __name__ == '__main__':
    unittest.main()
