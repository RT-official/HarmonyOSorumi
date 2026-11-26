from __future__ import annotations

import json
from pathlib import Path
import queue
import tempfile
import unittest
from unittest.mock import Mock

from gui.store import DownloadRecord, GuiStore, ImageRecord


class ImageDownloadUiTests(unittest.TestCase):
    def test_gui_icons_exist_in_the_installed_font_library(self):
        from imgui_bundle import icons_fontawesome_4 as fa
        for name in ('ICON_FA_PAUSE', 'ICON_FA_TIMES', 'ICON_FA_SYNC', 'ICON_FA_TRASH'):
            self.assertTrue(hasattr(fa, name), name)

    def test_gui_hides_legacy_local_downloads_and_missing_images(self):
        from gui.imgui_app import HarmonyEmulatorApp
        from gui.backend import EmulatorBackend
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'downloads.json').write_text(json.dumps({'schema_version': 1, 'images': []}))
            store = GuiStore(root)
            store.upsert_download(DownloadRecord('local-sample', 'sample', 'local:///unused', '/unused'))
            values = {key: str(root / 'missing' / key) for key in
                      ('directory', 'kernel', 'source_ramdisk', 'runtime_ramdisk', 'system', 'vendor', 'sys_prod', 'userdata')}
            store.upsert_image(ImageRecord(id='missing', name='missing', version='test', api=18,
                                           architecture='x86_64', **values))
            app = object.__new__(HarmonyEmulatorApp)
            app.root, app.store = root, store
            app.backend = type('Backend', (), {'disk_usage': staticmethod(EmulatorBackend.disk_usage)})()
            app._reload_data()
            self.assertEqual(app.downloads, [])
            self.assertEqual(app.installed_images, [])
            self.assertEqual(app.bootable_images, [])
            self.assertEqual(app.image_catalog, ())

    def test_only_ready_images_are_offered_for_instance_creation(self):
        from gui.imgui_app import HarmonyEmulatorApp
        from gui.backend import EmulatorBackend
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'downloads.json').write_text(json.dumps({'schema_version': 1, 'images': []}))
            store = GuiStore(root)
            for identifier, architecture, supported, ramdisk_present in (
                ('ready', 'x86_64', True, True),
                ('no-runtime', 'x86_64', True, False),
                ('arm64', 'arm64', False, True),
            ):
                location = root / identifier
                location.mkdir()
                values = {'directory': str(location)}
                for key in ('kernel', 'source_ramdisk', 'runtime_ramdisk', 'system', 'vendor', 'sys_prod', 'userdata'):
                    path = location / key
                    if key != 'runtime_ramdisk' or ramdisk_present:
                        path.write_bytes(b'test image')
                    values[key] = str(path)
                store.upsert_image(ImageRecord(id=identifier, name=identifier, version='test', api=18,
                                               architecture=architecture, boot_supported=supported, **values))
            app = object.__new__(HarmonyEmulatorApp)
            app.root, app.store = root, store
            app.backend = type('Backend', (), {'disk_usage': staticmethod(EmulatorBackend.disk_usage)})()
            app._reload_data()
            self.assertEqual(app.present_image_ids, {'ready', 'no-runtime', 'arm64'})
            self.assertEqual([image.id for image in app.bootable_images], ['ready'])

    def app_with_download_controls(self):
        from gui.imgui_app import HarmonyEmulatorApp
        app = object.__new__(HarmonyEmulatorApp)
        app.backend = Mock()
        app.events = queue.SimpleQueue()
        app._toast = Mock()
        return app

    def test_cancel_queues_a_refresh_after_downloader_callback(self):
        app = self.app_with_download_controls()
        app._cancel_image_download('image-test')
        identifier, callback = app.backend.image_downloader.cancel.call_args.args
        self.assertEqual(identifier, 'image-test')
        self.assertTrue(app.events.empty())
        callback(None)
        self.assertEqual(app.events.get_nowait(), ('download', None))

    def test_removal_defers_list_refresh_until_after_rendering(self):
        app = self.app_with_download_controls()
        records = [DownloadRecord('image-test', 'test', '', '', status='Cancelled')]
        app.downloads = records
        app._remove_image_download('image-test')
        app.backend.image_downloader.remove.assert_called_once_with('image-test')
        self.assertIs(app.downloads, records)
        self.assertEqual(app.events.get_nowait(), ('download', None))

    def test_failed_removal_reports_an_error_without_refreshing(self):
        app = self.app_with_download_controls()
        app.backend.image_downloader.remove.side_effect = ValueError('Wait for cancellation')
        app._remove_image_download('image-test')
        app._toast.assert_called_once_with('Wait for cancellation', 'error')
        self.assertTrue(app.events.empty())

    def test_start_rejects_images_not_in_the_loaded_catalog(self):
        app = self.app_with_download_controls()
        app.image_catalog = ()
        app._start_image_download('unknown')
        app.backend.image_downloader.start.assert_not_called()
        self.assertIn('downloads.json', app.modal_error)
        app._toast.assert_called_once_with(app.modal_error, 'error')


if __name__ == '__main__':
    unittest.main()
