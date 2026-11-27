from __future__ import annotations

from pathlib import Path
import queue
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.imgui_app import HarmonyEmulatorApp
from gui.store import DownloadRecord, ImageRecord
from gui.views import downloads, images
from gui.views.common import format_bytes


class ImageViewTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.dark = False
        self.app.images_tab = 'Installed'
        self.app.downloads = []
        self.app.installed_images = []
        self.app.installed_image_sizes = {}
        self.app.image_catalog = ()
        self.app.present_image_ids = set()
        self.app.catalog_error = ''
        self.app.modal_error = ''
        self.app.modal_payload = None
        self.app.mcp_close_pending = False
        self.app.backend = Mock()
        self.app.events = queue.SimpleQueue()
        self.app._toast = Mock()
        self.app._icon_button = Mock(return_value=False)
        self.app._start_image_download = Mock()
        self.app._cancel_image_download = Mock()
        self.app._remove_image_download = Mock()

    def render(self, callback, popup=False):
        imgui.create_context()
        try:
            io = imgui.get_io()
            io.display_size = (1400.0, 900.0)
            io.delta_time = 1 / 60
            io.set_ini_filename('')
            io.backend_flags |= imgui.BackendFlags_.renderer_has_textures
            for _ in range(2):
                imgui.new_frame()
                if popup:
                    imgui.open_popup('Download Image')
                    callback()
                else:
                    imgui.set_next_window_size((1200.0, 800.0))
                    imgui.begin('Image view test')
                    callback()
                    imgui.end()
                imgui.render()
        finally:
            imgui.destroy_context()

    def image(self, supported=True, runtime=True):
        fields = {}
        for name in ('kernel', 'source_ramdisk', 'system', 'vendor', 'sys_prod', 'userdata', 'runtime_ramdisk'):
            path = self.root / name
            path.write_bytes(b'image fixture')
            fields[name] = str(path)
        if not runtime:
            fields['runtime_ramdisk'] = ''
        return ImageRecord(id='test', name='Test', version='HarmonyOS test', api=18,
                           architecture='x86_64' if supported else 'arm64', directory=str(self.root),
                           boot_supported=supported, **fields)

    def test_existing_app_entry_points_delegate_to_views(self):
        for method, module, function in (('_render_images', images, 'render'),
                                         ('_render_downloads', downloads, 'render'),
                                         ('_render_download_modal', downloads, 'render_dialog')):
            with self.subTest(method=method), patch.object(module, function) as render:
                getattr(self.app, method)()
                render.assert_called_once_with(self.app)
        with patch.object(downloads, 'render_text') as render:
            self.app._download_text('path', (1, 1, 1, 1))
            render.assert_called_once_with('path', (1, 1, 1, 1))

    def test_empty_and_installed_image_views_render(self):
        self.render(self.app._render_images)
        for supported, runtime in ((True, True), (True, False), (False, False)):
            with self.subTest(supported=supported, runtime=runtime):
                self.app.installed_images = [self.image(supported, runtime)]
                self.render(self.app._render_images)

    def test_catalog_and_catalog_error_render_in_both_views(self):
        self.app.images_tab = 'Available'
        self.app.image_catalog = tuple(SimpleNamespace(identifier=name, name=name, version='test',
                                                      architecture='x86_64', available=available)
                                       for name, available in (('ready', True), ('unavailable', False)))
        for error in ('', 'Cannot load image catalog'):
            self.app.catalog_error = error
            self.render(self.app._render_images)
            self.render(self.app._render_download_modal, popup=True)

    def test_download_controls_follow_each_transfer_state(self):
        self.render(self.app._render_downloads)
        for state in ('Queued', 'Downloading', 'Verifying', 'Extracting', 'Preparing', 'Paused',
                      'Failed', 'Cancelling', 'Cancelled', 'Complete'):
            with self.subTest(state=state):
                self.app._icon_button.reset_mock()
                self.app.downloads = [DownloadRecord('image-test', 'Test', '', str(self.root),
                                                     status=state, catalog_id='test', total=100, progress=0.5)]
                self.render(self.app._render_downloads)
                controls = {call.args[2]: call.kwargs for call in self.app._icon_button.call_args_list}
                if state in {'Complete', 'Cancelled'}:
                    self.assertIn('remove-download', controls)
                    self.assertNotIn('cancel-download', controls)
                elif state == 'Cancelling':
                    self.assertEqual(controls, {'cancel-download': {'disabled': True}})
                else:
                    self.assertIn('cancel-download', controls)
                    self.assertIn('retry-download' if state in {'Paused', 'Failed'} else 'pause-download', controls)

    def test_download_commands_keep_using_the_coordinator(self):
        for control, target in (('pause-download', self.app.backend.image_downloader.control),
                                ('retry-download', self.app._start_image_download),
                                ('cancel-download', self.app._cancel_image_download),
                                ('remove-download', self.app._remove_image_download)):
            with self.subTest(control=control):
                state = 'Paused' if control == 'retry-download' else 'Complete' if control == 'remove-download' else 'Downloading'
                self.app.downloads = [DownloadRecord('image-test', 'Test', '', '', status=state, catalog_id='test')]
                self.app._icon_button.side_effect = lambda _icon, _label, key, **_kw: key == control
                self.render(self.app._render_downloads)
                target.assert_called_with('test' if control == 'retry-download' else 'image-test')

    def test_preparation_callback_only_enqueues_the_result(self):
        self.app.installed_images = [self.image(runtime=False)]
        self.app.image_catalog = (SimpleNamespace(identifier='test', boot_supported=True, architecture='x86_64', api=18),)
        with patch.object(images.imgui, 'button', side_effect=lambda label, *args: 'Prepare image' in label):
            self.render(self.app._render_images)
        identifier, callback = self.app.backend.image_downloader.prepare_installed.call_args.args
        self.assertEqual(identifier, 'test')
        self.assertTrue(self.app.events.empty())
        callback(True, 'Prepared')
        self.assertEqual(self.app.events.get_nowait(), ('image-prepared', (True, 'Prepared')))

    def test_byte_formatting_remains_available_from_the_app_module(self):
        from gui.imgui_app import format_bytes as previous_entry_point
        self.assertIs(previous_entry_point, format_bytes)
        self.assertEqual(format_bytes(1024), '1.0 KB')


if __name__ == '__main__':
    unittest.main()
