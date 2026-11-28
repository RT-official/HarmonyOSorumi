from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.backend import RuntimeSnapshot
from gui.crash_analyzer import CrashArtifact, CrashReport, CrashSnapshot
from gui.imgui_app import HarmonyEmulatorApp
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.store import InstanceRecord
from gui.views import crashes


class CrashViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.root = Path('/unused/project')
        self.app.dark = False
        self.instance = InstanceRecord('demo', 'Demo', '/unused/device.json')
        self.spec = RESEARCH_TOOL_BY_KEY['crashes']
        self.app.status_snapshot = RuntimeSnapshot(True, config=self.instance.config)
        self.app.mcp_close_pending = False
        self.app.modal_payload = (self.spec, self.instance)
        self.app.research_filter = ''
        self.app.research_option = 0
        self.app.crash_snapshot = None
        self.app.crash_filtered = ()
        self.app.crash_selected = None
        self.app.crash_report = None
        self.app.crash_busy = False
        self.app.crash_error = ''
        self.app.crash_operation = 'Reading crash report...'
        self.app._scan_crashes = Mock()
        self.app._load_crash_report = Mock()
        self.app._close_modal = Mock()
        self.artifacts = (
            CrashArtifact('/data/log/faultlog/demo', 'demo', 'Application', 0, 4096, 'demo', 123, 'SIGSEGV', 'main'),
            CrashArtifact('/data/tombstones/native', 'native', 'Tombstone', 1, 8192, 'native', 456, 'SIGABRT', 'worker'),
            CrashArtifact('/sys/fs/pstore/console-ramoops', 'console-ramoops', 'Kernel', 2, 1024),
        )

    def load_snapshot(self):
        self.app.crash_snapshot = CrashSnapshot(self.artifacts, ('/data/log/faultlog', '/data/tombstones', '/sys/fs/pstore'))
        self.app.crash_filtered = self.artifacts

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
                self.app._render_crash_analyzer_modal(self.spec, self.instance)
                imgui.render()
        finally:
            imgui.destroy_context()

    def click_button(self, suffix):
        button = imgui.button

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return label == suffix or label.endswith('  ' + suffix)

        return patch.object(imgui, 'button', side_effect=click)

    def test_coordinator_delegates_to_crash_view(self):
        with patch.object(crashes, 'render') as render:
            self.app._render_crash_analyzer_modal(self.spec, self.instance)
        render.assert_called_once_with(self.app, self.spec, self.instance)

    def test_closed_modal_does_not_render_or_request_data(self):
        with patch.object(self.app, '_begin_modal', return_value=False), patch.object(imgui, 'begin_child') as child:
            self.app._render_crash_analyzer_modal(self.spec, self.instance)
        child.assert_not_called()
        self.app._scan_crashes.assert_not_called()
        self.app._load_crash_report.assert_not_called()

    def test_empty_busy_error_and_stopped_states_render_in_both_layouts(self):
        for active, busy, error in ((True, False, ''), (True, True, ''),
                                     (True, False, 'FaultLogger unavailable'), (False, False, '')):
            for dark, size in ((False, (1400.0, 1000.0)), (True, (800.0, 700.0))):
                with self.subTest(active=active, busy=busy, error=error, dark=dark):
                    self.app.status_snapshot.running = active
                    self.app.crash_busy = busy
                    self.app.crash_error = error
                    self.app.dark = dark
                    self.render(size)
        self.app._scan_crashes.assert_not_called()

    def test_selection_requests_report_and_clears_previous_preview(self):
        self.load_snapshot()
        self.app.crash_report = CrashReport(self.artifacts[0], 'Old report', False)
        selectable = imgui.selectable

        def select(label, *args, **kwargs):
            selectable(label, *args, **kwargs)
            return label.endswith('##crash-1'), False

        with patch.object(imgui, 'selectable', side_effect=select):
            self.render()
        self.assertIs(self.app.crash_selected, self.artifacts[1])
        self.assertIsNone(self.app.crash_report)
        self.app._load_crash_report.assert_called_with(self.artifacts[1])

    def test_query_and_kind_filters_preserve_matching_and_selection_rules(self):
        self.load_snapshot()
        self.app.crash_selected = self.artifacts[0]
        self.app.crash_report = CrashReport(self.artifacts[0], 'Old report', False)
        input_text = imgui.input_text_with_hint
        for query in ('native', '456', 'SIGABRT', 'worker'):
            def filter_artifacts(*args, **kwargs):
                input_text(*args, **kwargs)
                return True, query

            with self.subTest(query=query), patch.object(imgui, 'input_text_with_hint', side_effect=filter_artifacts):
                self.render()
            self.assertEqual(self.app.crash_filtered, (self.artifacts[1],))
            self.assertIsNone(self.app.crash_selected)
            self.assertIsNone(self.app.crash_report)
        self.app.research_filter = ''
        for index, kind in enumerate(self.spec.options):
            with self.subTest(kind=kind), patch.object(imgui, 'combo', return_value=(True, index)):
                self.render()
            self.assertEqual(self.app.crash_filtered, tuple(artifact for artifact in self.artifacts
                                                          if kind == 'All artifacts' or artifact.kind == kind))

    def test_preview_remains_read_only_and_reports_truncation(self):
        self.load_snapshot()
        self.app.crash_selected = self.artifacts[0]
        multiline, text_colored = imgui.input_text_multiline, imgui.text_colored
        for truncated in (False, True):
            report = CrashReport(self.artifacts[0], 'FaultLogger report\nReason: SIGSEGV', truncated)
            self.app.crash_report = report
            with self.subTest(truncated=truncated), patch.object(imgui, 'input_text_multiline', wraps=multiline) as preview, patch.object(
                imgui, 'text_colored', wraps=text_colored
            ) as text:
                self.render()
            self.assertEqual(preview.call_args.args[0:2], ('##crash-preview', report.text))
            self.assertEqual(preview.call_args.args[3], imgui.InputTextFlags_.read_only)
            messages = [call.args[1] for call in text.call_args_list]
            self.assertEqual('Preview truncated to 256 KB' in messages, truncated)

    def test_mismatched_report_is_not_shown_for_another_artifact(self):
        self.load_snapshot()
        self.app.crash_selected = self.artifacts[1]
        self.app.crash_report = CrashReport(self.artifacts[0], 'Wrong report', False)
        multiline = imgui.input_text_multiline
        with patch.object(imgui, 'input_text_multiline', wraps=multiline) as preview:
            self.render()
        preview.assert_not_called()

    def test_scan_export_save_and_close_use_existing_callbacks_and_dialogs(self):
        self.load_snapshot()
        self.app.crash_selected = self.artifacts[0]
        with self.click_button('Scan Crashes'):
            self.render()
        self.app._scan_crashes.assert_called_with()
        for action, title, filename, target in (
            ('Export Index', 'Export crash artifact index', 'crash-artifacts.csv', ('crash-index', 'export')),
            ('Save Artifact', 'Save crash artifact', 'demo', ('crash-artifact', 'save')),
        ):
            with self.subTest(action=action), self.click_button(action), patch.object(crashes.pfd, 'save_file') as save:
                self.render()
            save.assert_called_with(title, str(self.app.root / 'runtime' / 'gui' / 'exports' / filename))
            self.assertIs(self.app.file_dialog, save.return_value)
            self.assertEqual(self.app.file_dialog_target, target)
        with self.click_button('Close'):
            self.render()
        self.app._close_modal.assert_called_with()

    def test_scan_export_and_save_keep_their_disabled_state_guards(self):
        begin_disabled, end_disabled, button = imgui.begin_disabled, imgui.end_disabled, imgui.button
        for loaded, active, busy, selected in (
            (False, True, False, False), (True, False, False, True),
            (True, True, True, True), (True, True, False, True),
        ):
            if loaded:
                self.load_snapshot()
            self.app.status_snapshot.running = active
            self.app.crash_busy = busy
            self.app.crash_selected = self.artifacts[0] if selected else None
            stack, observed = [], {}

            def begin(disabled=True):
                stack.append(disabled)
                begin_disabled(disabled)

            def end():
                end_disabled()
                stack.pop()

            def observe(label, *args, **kwargs):
                for action in ('Scan Crashes', 'Export Index', 'Save Artifact'):
                    if label.endswith(action):
                        observed[action] = any(stack)
                return button(label, *args, **kwargs)

            with self.subTest(loaded=loaded, active=active, busy=busy), patch.object(imgui, 'begin_disabled', side_effect=begin), patch.object(
                imgui, 'end_disabled', side_effect=end
            ), patch.object(imgui, 'button', side_effect=observe):
                self.render()
            self.assertEqual(observed, {'Scan Crashes': busy or not active,
                                        'Export Index': not loaded or busy, 'Save Artifact': not selected or busy})
            self.assertEqual(stack, [])


if __name__ == '__main__':
    unittest.main()
