from __future__ import annotations

from datetime import datetime
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.backend import RuntimeSnapshot
from gui.imgui_app import HarmonyEmulatorApp
from gui.qemu_devices import QemuDevice, QemuDeviceSnapshot
from gui.research_tools import RESEARCH_TOOL_BY_KEY
from gui.store import InstanceRecord
from gui.views import qemu_devices


class QemuDeviceViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.root = Path('/unused/project')
        self.app.dark = False
        self.instance = InstanceRecord('demo', 'Demo', '/unused/device.json')
        self.spec = RESEARCH_TOOL_BY_KEY['qemu-devices']
        self.app.status_snapshot = RuntimeSnapshot(True, config=self.instance.config)
        self.app.mcp_close_pending = False
        self.app.modal_payload = (self.spec, self.instance)
        self.app.research_filter = ''
        self.app.research_option = 0
        self.app.qemu_device_snapshot = None
        self.app.qemu_device_selected = None
        self.app.qemu_devices_filtered = ()
        self.app.qemu_devices_busy = False
        self.app.qemu_devices_error = ''
        self.app._refresh_qemu_devices = Mock()
        self.app._close_modal = Mock()
        self.devices = (
            QemuDevice('e1000', 'PCI', 'Online', '-', '11 (5)', 'Active', '00:03.0', 'Intel network adapter'),
            QemuDevice('virtio-blk', 'VirtIO', 'Online', '1', '10 (3)', 'Reads: 2', '00:04.0', 'drive=system'),
            QemuDevice('platform', 'Platform', 'Online', '-', '-', '-', 'platform:0', 'System platform'),
        )

    def load_snapshot(self):
        self.app.qemu_device_snapshot = QemuDeviceSnapshot('Running', '7.1.0', self.devices)
        self.app.qemu_devices_filtered = self.devices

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
                self.app._render_qemu_device_modal(self.spec, self.instance)
                imgui.render()
        finally:
            imgui.destroy_context()

    def click_button(self, suffix):
        button = imgui.button

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return label == suffix or label.endswith('  ' + suffix)

        return patch.object(imgui, 'button', side_effect=click)

    def test_coordinator_delegates_to_qemu_device_view(self):
        with patch.object(qemu_devices, 'render') as render:
            self.app._render_qemu_device_modal(self.spec, self.instance)
        render.assert_called_once_with(self.app, self.spec, self.instance)

    def test_closed_modal_does_not_render_or_query_devices(self):
        with patch.object(self.app, '_begin_modal', return_value=False), patch.object(imgui, 'begin_child') as child:
            self.app._render_qemu_device_modal(self.spec, self.instance)
        child.assert_not_called()
        self.app._refresh_qemu_devices.assert_not_called()

    def test_empty_busy_error_and_stopped_states_render_in_both_layouts(self):
        for active, busy, error in ((True, False, ''), (True, True, ''),
                                     (True, False, 'QMP unavailable'), (False, False, '')):
            for dark, size in ((False, (1400.0, 1000.0)), (True, (800.0, 700.0))):
                with self.subTest(active=active, busy=busy, error=error, dark=dark):
                    self.app.status_snapshot.running = active
                    self.app.qemu_devices_busy = busy
                    self.app.qemu_devices_error = error
                    self.app.dark = dark
                    self.render(size)
        self.app._refresh_qemu_devices.assert_not_called()

    def test_device_selection_keeps_identity_and_read_only_details(self):
        self.load_snapshot()
        selectable, multiline = imgui.selectable, imgui.input_text_multiline

        def select(label, *args, **kwargs):
            selectable(label, *args, **kwargs)
            return label.endswith('##qemu-device-1'), False

        with patch.object(imgui, 'selectable', side_effect=select), patch.object(imgui, 'input_text_multiline', wraps=multiline) as details:
            self.render()
        self.assertIs(self.app.qemu_device_selected, self.devices[1])
        self.assertEqual(details.call_args.args[:2], ('##qemu-device-details', self.devices[1].details))
        self.assertEqual(details.call_args.args[3], imgui.InputTextFlags_.read_only)

    def test_query_filters_match_name_address_and_details(self):
        self.load_snapshot()
        input_text = imgui.input_text_with_hint
        for query, expected in (('E1000', self.devices[:1]), ('00:04.0', self.devices[1:2]),
                                  ('drive=system', self.devices[1:2]), ('missing', ())):
            def filter_devices(*args, **kwargs):
                input_text(*args, **kwargs)
                return True, query

            with self.subTest(query=query), patch.object(imgui, 'input_text_with_hint', side_effect=filter_devices):
                self.render()
            self.assertEqual(self.app.qemu_devices_filtered, expected)
            self.assertIs(self.app.qemu_device_selected, expected[0] if expected else None)
        self.assertIs(self.app.qemu_device_snapshot.devices, self.devices)

    def test_bus_filters_keep_the_existing_selection_fallback(self):
        self.load_snapshot()
        self.app.qemu_device_selected = self.devices[0]
        for index, bus in enumerate(self.spec.options):
            with self.subTest(bus=bus), patch.object(imgui, 'combo', return_value=(True, index)):
                self.render()
            expected = tuple(device for device in self.devices if bus == 'All buses' or device.bus == bus)
            self.assertEqual(self.app.qemu_devices_filtered, expected)
            self.assertIn(self.app.qemu_device_selected, expected)

    def test_refresh_is_blocked_when_busy_or_stopped(self):
        for active, busy in ((True, False), (False, False), (True, True)):
            self.app.status_snapshot.running = active
            self.app.qemu_devices_busy = busy
            self.app._refresh_qemu_devices.reset_mock()
            with self.subTest(active=active, busy=busy), self.click_button('Refresh'):
                self.render()
            if active and not busy:
                self.app._refresh_qemu_devices.assert_called_with()
            else:
                self.app._refresh_qemu_devices.assert_not_called()

    def test_export_and_close_use_existing_dialog_routes(self):
        self.load_snapshot()
        with self.click_button('Export Snapshot'), patch.object(qemu_devices, 'datetime') as clock, patch.object(qemu_devices.pfd, 'save_file') as save:
            clock.now.return_value = datetime(2026, 11, 28, 12, 30, 0)
            self.render()
        save.assert_called_with('Export QEMU device snapshot', str(self.app.root / 'runtime' / 'gui' / 'exports' / 'qemu-devices-20261128-123000.json'))
        self.assertIs(self.app.file_dialog, save.return_value)
        self.assertEqual(self.app.file_dialog_target, ('qemu-devices', 'export'))
        with self.click_button('Close'):
            self.render()
        self.app._close_modal.assert_called_with()


if __name__ == '__main__':
    unittest.main()
