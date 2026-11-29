from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.backend import RuntimeSnapshot
from gui.harmony_logs import HarmonyLogSnapshot
from gui.http_proxy import HttpProxySnapshot
from gui.imgui_app import HarmonyEmulatorApp
from gui.input_recording import RecordingSnapshot
from gui.kernel_events import KernelEventSnapshot
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.screen_recording import ScreenRecordingSnapshot
from gui.store import GuiStore, InstanceRecord
from gui.syscall_trace import TraceSnapshot


class ViewTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = GuiStore(self.root)
        self.backend = Mock(qemu_binary=self.root / 'qemu', hdc_binary=self.root / 'hdc')
        self.backend.detect_accelerator.return_value = 'KVM'
        self.backend.harmony_log_snapshot.return_value = HarmonyLogSnapshot('Stopped', (), 0, 0, (), '')
        self.backend.http_proxy_snapshot.return_value = HttpProxySnapshot(False, '127.0.0.1', 8080, '10.0.2.2:8080', (), 0, 0, 0, '', '', False, '')
        self.backend.kernel_event_snapshot.return_value = KernelEventSnapshot('Stopped', (), 0, 0, (), '')
        self.backend.input_recording_snapshot.return_value = RecordingSnapshot('Stopped', (), 0, '')
        self.backend.screen_recording_snapshot.return_value = ScreenRecordingSnapshot('Stopped', None, 0, 0, 0, 30, 0, '')
        self.backend.syscall_trace_snapshot.return_value = TraceSnapshot('Stopped', (), 0, 0, '')
        with patch('gui.imgui_app.GuiStore', return_value=self.store), patch(
            'gui.imgui_app.EmulatorBackend', return_value=self.backend
        ), patch.object(HarmonyEmulatorApp, '_reload_data'), patch.object(HarmonyEmulatorApp, '_request_status'):
            self.app = HarmonyEmulatorApp()
        self.app.root = self.root
        self.app.dark = False
        self.instance = InstanceRecord('demo', 'Demo', str(self.root / 'device.ini'))
        self.app.instances = [self.instance]
        self.app.installed_images = []
        self.app.downloads = []
        self.app.activities = []
        self.app.used_space = 0
        self.app.status_snapshot = RuntimeSnapshot(True, config=self.instance.config)
        self.app._close_modal = Mock()

    def render(self, callback, *, popup=None, tab=None, size=(1400.0, 1000.0)):
        begin_tab_item = imgui.begin_tab_item

        def select_tab(label, *args, **kwargs):
            if label == tab:
                kwargs['flags'] = imgui.TabItemFlags_.set_selected
            return begin_tab_item(label, *args, **kwargs)

        imgui.create_context()
        try:
            io = imgui.get_io()
            io.display_size = size
            io.delta_time = 1 / 60
            io.set_ini_filename('')
            io.backend_flags |= imgui.BackendFlags_.renderer_has_textures
            with patch.object(imgui, 'begin_tab_item', side_effect=select_tab):
                for _ in range(3):
                    imgui.new_frame()
                    imgui.set_next_window_size(size)
                    imgui.begin('View regression test')
                    if popup:
                        imgui.open_popup(popup)
                    callback()
                    imgui.end()
                    imgui.render()
        finally:
            imgui.destroy_context()

    def render_tool(self, key, **kwargs):
        self.app.modal_payload = (RESEARCH_TOOL_BY_KEY[key], self.instance)
        self.render(self.app._render_research_modal, popup='Research Tool', **kwargs)

    @contextmanager
    def click(self, label):
        button, begin_disabled, end_disabled = imgui.button, imgui.begin_disabled, imgui.end_disabled
        stack = []

        def begin(disabled=True):
            stack.append(disabled)
            begin_disabled(disabled)

        def end():
            end_disabled()
            stack.pop()

        def click(current, *args, **kwargs):
            button(current, *args, **kwargs)
            matches = current == label or current.endswith('  ' + label) or current.endswith('##' + label)
            return matches and not any(stack)

        with patch.object(imgui, 'begin_disabled', side_effect=begin), patch.object(
            imgui, 'end_disabled', side_effect=end
        ), patch.object(imgui, 'button', side_effect=click):
            yield
        self.assertEqual(stack, [])
