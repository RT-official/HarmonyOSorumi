from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.backend import RuntimeSnapshot
from gui.image_downloads import ACTIVE_DOWNLOAD_STATES
from gui.imgui_app import HarmonyEmulatorApp
from gui.store import ActivityRecord, DownloadRecord, InstanceRecord
from gui.views import overview
from gui.views.common import format_duration


class OverviewViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.dark = False
        self.app.page = 'Overview'
        self.app.instances = []
        self.app.activities = []
        self.app.downloads = []
        self.app.installed_images = []
        self.app.used_space = 0
        self.app.tool_status = {'accelerator': 'KVM'}
        self.app.status_snapshot = RuntimeSnapshot(False)
        self.app._metric = Mock(wraps=self.app._metric)
        self.app._status_text = Mock(wraps=self.app._status_text)
        self.app._empty_state = Mock(wraps=self.app._empty_state)

    def render(self, width=1200.0):
        imgui.create_context()
        try:
            io = imgui.get_io()
            io.display_size = (1400.0, 1100.0)
            io.delta_time = 1 / 60
            io.set_ini_filename('')
            io.backend_flags |= imgui.BackendFlags_.renderer_has_textures
            for _ in range(2):
                imgui.new_frame()
                imgui.set_next_window_size((width, 1000.0))
                imgui.begin('Overview view test')
                self.app._render_overview()
                imgui.end()
                imgui.render()
        finally:
            imgui.destroy_context()

    def test_coordinator_delegates_to_overview_view(self):
        with patch.object(overview, 'render') as render:
            self.app._render_overview()
        render.assert_called_once_with(self.app)

    def test_empty_overview_renders_both_layouts_and_themes(self):
        for width in (700.0, 1200.0):
            for dark in (False, True):
                with self.subTest(width=width, dark=dark):
                    self.app.dark = dark
                    self.app._empty_state.reset_mock()
                    self.render(width)
                    self.app._empty_state.assert_any_call(
                        'No instances', 'Create an instance from a compatible HarmonyOS image set.')
                    self.app._empty_state.assert_any_call(
                        'No activity', 'Runtime and image operations will appear here.')
        self.assertEqual(self.app.page, 'Overview')

    def test_metrics_count_active_downloads_and_installed_images(self):
        self.app.instances = [InstanceRecord('demo', 'Demo', '/unused/device.json')]
        self.app.installed_images = [Mock(), Mock()]
        statuses = sorted(ACTIVE_DOWNLOAD_STATES) + ['Complete', 'Cancelled', 'Error']
        self.app.downloads = [DownloadRecord(str(index), status, '', '', status=status)
                              for index, status in enumerate(statuses)]
        self.app.used_space = 2 * 1024 ** 3
        for running in (False, True):
            with self.subTest(running=running):
                self.app.status_snapshot = RuntimeSnapshot(running)
                self.app._metric.reset_mock()
                self.render()
                metrics = {call.args[1]: (call.args[2], call.args[3])
                           for call in self.app._metric.call_args_list}
                self.assertEqual(metrics, {
                    'Total instances': ('1', ''), 'Running': ('1' if running else '0', ''),
                    'Configured': ('2', 'image sets'), 'Active downloads': (str(len(ACTIVE_DOWNLOAD_STATES)), ''),
                    'Used space': ('2.0 GB', ''), 'Accelerator': ('KVM', ''),
                })

    def test_runtime_summary_uses_the_current_snapshot(self):
        self.app.status_snapshot = RuntimeSnapshot(
            True, hdc_port=8822, bootstrap='Ready', cpu_percent=12.5,
            memory_bytes=1024 ** 3, uptime_seconds=3661)
        text = imgui.text
        with patch.object(imgui, 'text', wraps=text) as rendered:
            self.render()
        values = {call.args[0] for call in rendered.call_args_list}
        self.assertTrue({'12.5%', '1.0 GB', '01:01:01', '127.0.0.1:8822', 'Ready'} <= values)

    def test_recent_lists_keep_the_first_six_records_and_active_state(self):
        self.app.instances = [InstanceRecord(str(index), f'Device {index}', f'/unused/{index}.json')
                              for index in range(8)]
        self.app.activities = [ActivityRecord('', ('info', 'error', 'success')[index % 3], f'Event {index}', '')
                               for index in range(8)]
        records, history = self.app.instances, self.app.activities
        self.app.status_snapshot = RuntimeSnapshot(True, config='/unused/1.json')
        selectable, text = imgui.selectable, imgui.text
        with patch.object(imgui, 'selectable', wraps=selectable) as selected, patch.object(
            imgui, 'text', wraps=text
        ) as rendered:
            self.render()
        self.assertEqual([call.args[0] for call in selected.call_args_list],
                         [f'Device {index}' for index in range(6)] * 2)
        titles = {call.args[0] for call in rendered.call_args_list if call.args[0].startswith('Event ')}
        self.assertEqual(titles, {f'Event {index}' for index in range(6)})
        self.app._status_text.assert_any_call('Running')
        self.app._status_text.assert_any_call('Stopped')
        self.assertIs(self.app.instances, records)
        self.assertIs(self.app.activities, history)

    def test_toolbar_buttons_navigate_without_creating_or_downloading(self):
        button = imgui.button
        for label, page in (('Download Image', 'Downloads'), ('Create Instance', 'Instances')):
            def click(current, *args, **kwargs):
                button(current, *args, **kwargs)
                return current.endswith(label)

            with self.subTest(label=label), patch.object(imgui, 'button', side_effect=click):
                self.render()
            self.assertEqual(self.app.page, page)

    def test_view_all_links_and_recent_instance_selection_navigate(self):
        header = self.app._section_header
        for section, page in (('Recent Instances', 'Instances'), ('Recent Activity', 'Activity')):
            def click(title, action='', callback=None):
                header(title, action, callback)
                if title == section:
                    callback()

            with self.subTest(section=section), patch.object(self.app, '_section_header', side_effect=click):
                self.render()
            self.assertEqual(self.app.page, page)
        self.app.instances = [InstanceRecord('demo', 'Demo', '/unused/device.json')]
        selectable = imgui.selectable

        def select(*args, **kwargs):
            selectable(*args, **kwargs)
            return True, True

        self.app.page = 'Overview'
        with patch.object(imgui, 'selectable', side_effect=select):
            self.render()
        self.assertEqual(self.app.page, 'Instances')

    def test_duration_helper_preserves_the_previous_import_and_format(self):
        from gui.imgui_app import format_duration as previous_format_duration

        self.assertIs(previous_format_duration, format_duration)
        for seconds, expected in ((-1, '00:00:00'), (0, '00:00:00'), (59, '00:00:59'),
                                  (60, '00:01:00'), (3661, '01:01:01'), (360000, '100:00:00')):
            with self.subTest(seconds=seconds):
                self.assertEqual(format_duration(seconds), expected)


if __name__ == '__main__':
    unittest.main()
