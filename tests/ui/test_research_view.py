from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.imgui_app import HarmonyEmulatorApp
from gui.research_tools import RESEARCH_TOOLS
from gui.store import InstanceRecord
from gui.views import research


class ResearchViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.dark = False
        self.app.instances = [InstanceRecord('first', 'First device', '/unused/first.json'),
                              InstanceRecord('second', 'Second device', '/unused/second.json')]
        self.app.research_target = 0
        self.app.research_category = 'Runtime'
        self.app._open_research_tool = Mock()
        self.app._empty_state = Mock(wraps=self.app._empty_state)

    def render(self, callback, width=1200.0):
        imgui.create_context()
        try:
            io = imgui.get_io()
            io.display_size = (1400.0, 1200.0)
            io.delta_time = 1 / 60
            io.set_ini_filename('')
            io.backend_flags |= imgui.BackendFlags_.renderer_has_textures
            for _ in range(2):
                imgui.new_frame()
                imgui.set_next_window_size((width, 1100.0))
                imgui.begin('Research view test')
                callback()
                imgui.end()
                imgui.render()
        finally:
            imgui.destroy_context()

    def test_coordinator_delegates_to_research_view(self):
        with patch.object(research, 'render') as render:
            self.app._render_research()
        render.assert_called_once_with(self.app)

    def test_empty_view_does_not_open_tools_or_change_target(self):
        self.app.instances = []
        self.app.research_target = 4
        self.render(self.app._render_research)
        self.app._empty_state.assert_called_with(
            'No instances', 'Create an instance before opening the research tools.')
        self.app._open_research_tool.assert_not_called()
        self.assertEqual(self.app.research_target, 4)

    def test_categories_render_only_their_tools_in_both_layouts_and_themes(self):
        text = imgui.text
        for category in ('Runtime', 'Analysis', 'Workflow'):
            for width in (680.0, 1200.0):
                for dark in (False, True):
                    with self.subTest(category=category, width=width, dark=dark):
                        self.app.research_category = category
                        self.app.dark = dark
                        with patch.object(imgui, 'text', wraps=text) as rendered:
                            self.render(self.app._render_research, width)
                        titles = {call.args[0] for call in rendered.call_args_list}
                        self.assertEqual(titles, {tool.title for tool in RESEARCH_TOOLS if tool.category == category})
        self.app._open_research_tool.assert_not_called()

    def test_category_buttons_update_the_selected_category(self):
        button = imgui.button
        for category in ('Analysis', 'Workflow', 'Runtime'):
            def click(label, *args, **kwargs):
                button(label, *args, **kwargs)
                return label == f'{category}##nav-research-{category}'

            with self.subTest(category=category), patch.object(imgui, 'button', side_effect=click):
                self.render(self.app._render_research)
            self.assertEqual(self.app.research_category, category)
        self.app._open_research_tool.assert_not_called()

    def test_target_selection_and_removed_target_keep_instance_identity(self):
        records = self.app.instances
        with patch.object(imgui, 'combo', return_value=(True, 1)) as combo:
            self.render(self.app._render_research)
        combo.assert_called_with('##research-target', 1, ['First device  [first]', 'Second device  [second]'])
        self.assertEqual(self.app.research_target, 1)
        self.assertIs(self.app.instances, records)
        self.app.instances = records[:1]
        self.render(self.app._render_research)
        self.assertEqual(self.app.research_target, 0)

    def test_every_open_button_dispatches_its_tool_and_selected_instance(self):
        self.app.research_target = 1
        button = imgui.button

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return label == 'Open'

        for category in ('Runtime', 'Analysis', 'Workflow'):
            with self.subTest(category=category):
                self.app.research_category = category
                self.app._open_research_tool.reset_mock()
                with patch.object(imgui, 'button', side_effect=click):
                    self.render(self.app._render_research)
                tools = [tool.key for tool in RESEARCH_TOOLS if tool.category == category]
                calls = self.app._open_research_tool.call_args_list
                self.assertEqual([call.args[0] for call in calls], tools * 2)
                self.assertTrue(all(call.args[1] is self.app.instances[1] for call in calls))


if __name__ == '__main__':
    unittest.main()
