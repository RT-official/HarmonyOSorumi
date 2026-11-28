from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.imgui_app import HarmonyEmulatorApp
from gui.store import ActivityRecord, DownloadRecord, InstanceRecord
from gui.views import search
from harmony.device import DeviceImages


class SearchViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.dark = False
        self.app.page = 'Overview'
        self.app.search = 'needle'
        self.app.detail_instance_id = ''
        self.app.research_category = 'Runtime'
        self.app.instances = [InstanceRecord('demo', 'Needle device', '/unused/device.json', version='5.1.0')]
        self.app.image_sets = [(self.app.instances[0], DeviceImages(
            **{key: Path('/unused') / f'{key}.img' for key, _ in self.app.IMAGE_FIELDS}), 0)]
        self.app.downloads = [DownloadRecord('download', 'Needle download', 'https://example.invalid/archive.zip',
                                              '/unused/download.zip', status='Downloading')]
        self.app.activities = [ActivityRecord('', 'info', 'Needle activity', 'Operation finished')]
        self.app._empty_state = Mock(wraps=self.app._empty_state)
        self.app._status_text = Mock(wraps=self.app._status_text)

    def render(self, width=1200.0):
        imgui.create_context()
        try:
            io = imgui.get_io()
            io.display_size = (1400.0, 1000.0)
            io.delta_time = 1 / 60
            io.set_ini_filename('')
            io.backend_flags |= imgui.BackendFlags_.renderer_has_textures
            for _ in range(2):
                imgui.new_frame()
                imgui.set_next_window_size((width, 900.0))
                imgui.begin('Search view test')
                self.app._render_search_results()
                imgui.end()
                imgui.render()
        finally:
            imgui.destroy_context()

    def test_coordinator_methods_delegate_to_search_views(self):
        with patch.object(search, 'render') as render:
            self.app._render_search_results()
        render.assert_called_once_with(self.app)
        with patch.object(search, 'render_metadata') as metadata:
            self.app._render_search_metadata('Downloading', status=True)
        metadata.assert_called_once_with(self.app, 'Downloading', True)

    def test_search_is_case_insensitive_and_preserves_source_records(self):
        records = (self.app.instances, self.app.image_sets, self.app.downloads, self.app.activities)
        selectable = imgui.selectable
        for query in ('needle', ' NEEDLE '):
            with self.subTest(query=query):
                self.app.search = query
                with patch.object(imgui, 'selectable', wraps=selectable) as results:
                    self.render()
                labels = {call.args[0] for call in results.call_args_list}
                self.assertEqual(labels, {
                    'Needle device##search-instance-demo', 'Needle device##search-images-demo',
                    'Needle download##search-download-download', 'Needle activity##search-activity-0',
                })
                self.assertEqual(self.app.search, query)
                for attribute, source in zip(('instances', 'image_sets', 'downloads', 'activities'), records):
                    self.assertIs(getattr(self.app, attribute), source)

    def test_existing_search_fields_keep_their_matches(self):
        selectable = imgui.selectable
        for query, expected in (
            ('x86_64', 'search-instance-demo'), ('5.1.0', 'search-images-demo'),
            ('device.json', 'search-instance-demo'), ('system.img', 'search-images-demo'),
            ('example.invalid', 'search-download-download'), ('download.zip', 'search-download-download'),
            ('Downloading', 'search-download-download'), ('Operation finished', 'search-activity-0'),
            ('info', 'search-activity-0'), ('Syscall', 'search-tool-syscalls'), ('Settings', 'search-section'),
        ):
            with self.subTest(query=query):
                self.app.search = query
                with patch.object(imgui, 'selectable', wraps=selectable) as results:
                    self.render()
                self.assertTrue(any(call.args[0].endswith(expected) for call in results.call_args_list))

    def test_no_matches_show_the_existing_empty_state(self):
        self.app.search = 'no-matching-resource-12345'
        selectable = imgui.selectable
        with patch.object(imgui, 'selectable', wraps=selectable) as results:
            self.render()
        results.assert_not_called()
        self.app._empty_state.assert_called_with(
            'No matching resources', 'Try an instance name, version, path, activity or section.')
        self.assertEqual(self.app.page, 'Overview')

    def test_each_result_keeps_its_navigation_destination(self):
        selectable = imgui.selectable
        for query, target, page in (
            ('needle', 'search-instance-demo', 'Overview'), ('needle', 'search-images-demo', 'Images'),
            ('needle', 'search-download-download', 'Downloads'), ('needle', 'search-activity-0', 'Activity'),
            ('Syscall', 'search-tool-syscalls', 'Research'), ('Settings', 'search-section', 'Settings'),
        ):
            self.app.page = 'Overview'
            self.app.search = query

            def select(label, *args, **kwargs):
                selectable(label, *args, **kwargs)
                selected = label == 'Settings##search-section' if target == 'search-section' else label.endswith(target)
                return selected, False

            with self.subTest(target=target), patch.object(imgui, 'selectable', side_effect=select):
                self.render()
            self.assertEqual(self.app.search, '')
            self.assertEqual(self.app.page, page)
            if target == 'search-instance-demo':
                self.assertEqual(self.app.detail_instance_id, 'demo')
            if target == 'search-tool-syscalls':
                self.assertEqual(self.app.research_category, 'Analysis')

    def test_activity_results_remain_limited_to_one_hundred(self):
        self.app.search = 'event'
        self.app.activities = [ActivityRecord('', 'info', f'Event {index}', '') for index in range(105)]
        selectable = imgui.selectable
        with patch.object(imgui, 'selectable', wraps=selectable) as results:
            self.render()
        labels = {call.args[0] for call in results.call_args_list if '##search-activity-' in call.args[0]}
        self.assertEqual(labels, {f'Event {index}##search-activity-{index}' for index in range(100)})
        self.assertEqual(len(self.app.activities), 105)

    def test_metadata_renders_in_both_layouts_and_themes(self):
        for width in (580.0, 1200.0):
            for dark in (False, True):
                with self.subTest(width=width, dark=dark):
                    self.app.dark = dark
                    self.app._status_text.reset_mock()
                    self.render(width)
                    self.app._status_text.assert_called_with('Downloading')


if __name__ == '__main__':
    unittest.main()
