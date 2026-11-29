from __future__ import annotations

import ast
import inspect
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from gui.imgui_app import HarmonyEmulatorApp
from gui.backend import EmulatorBackend, RuntimeSnapshot
from gui.research_tools import RESEARCH_TOOLS
from gui.store import GuiStore, InstanceRecord
from imgui_bundle import imgui


class ResearchButtonTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.dark = False

    def test_enabled_button_keeps_its_click_and_size(self):
        with patch('gui.views.widgets.imgui') as imgui:
            imgui.button.return_value = True
            self.assertTrue(self.app._primary_button('Refresh', (112.0, 0.0)))
            imgui.button.assert_called_once_with('Refresh', (112.0, 0.0))
            imgui.begin_disabled.assert_called_once_with(False)
            imgui.end_disabled.assert_called_once_with()
            imgui.pop_style_color.assert_called_once_with(4)

    def test_disabled_button_does_not_dispatch_an_action(self):
        with patch('gui.views.widgets.imgui') as imgui:
            imgui.button.return_value = True
            self.assertFalse(self.app._primary_button('Start Input', disabled=True))
            imgui.begin_disabled.assert_called_once_with(True)
            imgui.end_disabled.assert_called_once_with()
            imgui.pop_style_color.assert_called_once_with(4)

    def test_button_restores_imgui_stacks_on_failure(self):
        with patch('gui.views.widgets.imgui') as imgui:
            imgui.button.side_effect = RuntimeError('render failed')
            with self.assertRaisesRegex(RuntimeError, 'render failed'):
                self.app._primary_button('Refresh', disabled=True)
            imgui.end_disabled.assert_called_once_with()
            imgui.pop_style_color.assert_called_once_with(4)

    def test_selected_packet_payload_can_be_rendered_through_the_app(self):
        self.assertEqual(
            self.app._packet_payload_text(b''),
            'No application payload in this packet.',
        )
        text = self.app._packet_payload_text(b'GET /\x00\xff')
        self.assertIn('47 45 54 20 2f 00 ff', text)
        self.assertTrue(text.endswith('GET /..'))
        self.assertIn('0010', self.app._packet_payload_text(b'A' * 17))

    def test_busy_device_command_reports_an_error_without_crashing(self):
        self.app._toast = Mock()
        operation = Mock(side_effect=RuntimeError('Another device operation is in progress'))
        self.app._run_backend('Starting device', operation)
        self.app._toast.assert_called_with('Another device operation is in progress', 'error')

    def test_internal_gui_calls_match_their_method_signatures(self):
        sources = [('coordinator', inspect.getsource(HarmonyEmulatorApp))]
        views = Path(inspect.getfile(HarmonyEmulatorApp)).parent / 'views'
        sources.extend((path.name, path.read_text(encoding='utf-8')) for path in sorted(views.glob('*.py')))
        for source, text in sources:
            for call in ast.walk(ast.parse(text)):
                if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
                    continue
                if not isinstance(call.func.value, ast.Name) or call.func.value.id not in {'self', 'app'}:
                    continue
                method = getattr(HarmonyEmulatorApp, call.func.attr, None)
                if not callable(method):
                    continue
                if any(isinstance(arg, ast.Starred) for arg in call.args):
                    continue
                if any(keyword.arg is None for keyword in call.keywords):
                    continue
                signature = inspect.signature(getattr(self.app, call.func.attr))
                with self.subTest(source=source, method=call.func.attr, line=call.lineno):
                    signature.bind(
                        *[Mock() for _ in call.args],
                        **{keyword.arg: Mock() for keyword in call.keywords},
                    )


class ResearchRenderTests(unittest.TestCase):
    def test_research_modals_render_with_running_and_stopped_instances(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = GuiStore(root)
            backend = EmulatorBackend(root, store)
            with (
                patch('gui.imgui_app.GuiStore', return_value=store),
                patch('gui.imgui_app.EmulatorBackend', return_value=backend),
                patch.object(HarmonyEmulatorApp, '_reload_data'),
                patch.object(HarmonyEmulatorApp, '_request_status'),
            ):
                app = HarmonyEmulatorApp()
            app.root = root
            instance = InstanceRecord('test', 'Test device', str(root / 'device.ini'))
            for active in (False, True):
                for spec in RESEARCH_TOOLS:
                    with self.subTest(tool=spec.key, active=active):
                        imgui.create_context()
                        try:
                            io = imgui.get_io()
                            io.display_size = (1400.0, 900.0)
                            io.delta_time = 1 / 60
                            io.set_ini_filename('')
                            io.backend_flags |= imgui.BackendFlags_.renderer_has_textures
                            app.status_snapshot = RuntimeSnapshot(active, config=instance.config)
                            app.modal_payload = (spec, instance)
                            app.research_filter = ''
                            app.research_option = 0
                            imgui.new_frame()
                            imgui.open_popup('Research Tool')
                            app._render_research_modal()
                            imgui.render()
                        finally:
                            imgui.destroy_context()


if __name__ == '__main__':
    unittest.main()
