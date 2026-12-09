from __future__ import annotations

from pathlib import Path
import queue
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from imgui_bundle import imgui

from gui.backend import EmulatorBackend
from gui.imgui_app import HarmonyEmulatorApp
from gui.store import GuiStore, InstanceRecord
from gui.views import instances


class InstanceOperationTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.store = GuiStore(Path(directory))
        self.app.cloning_instance_id = None
        self.app.clone_worker = None
        self.app.events = queue.SimpleQueue()
        self.app._toast = Mock()
        self.app._close_modal = Mock()
        self.app._reload_data = Mock()
        self.app._is_active = Mock(return_value=False)
        self.config = self.app.store.data_directory / 'instances/demo/device.json'
        self.config.parent.mkdir(parents=True)
        self.config.write_text('{}')
        self.instance = self.app.store.create_instance('Demo', self.config)

    def test_delete_preserves_disks_if_registry_write_fails(self):
        with patch.object(self.app.store, 'delete_instance', side_effect=OSError('registry unavailable')):
            self.app._delete_instance(self.instance)
        self.assertTrue(self.config.is_file())
        self.assertEqual(self.app.store.instances(), [self.instance])

    def test_delete_removes_record_if_managed_directory_is_already_missing(self):
        self.config.unlink()
        self.config.parent.rmdir()
        self.app._delete_instance(self.instance)
        self.assertEqual(self.app.store.instances(), [])

    def test_clone_runs_in_background_and_rejects_a_second_request(self):
        entered, release = Event(), Event()

        def prepare(instance):
            entered.set()
            release.wait(5)
            self.app.events.put(('clone-ready', (instance, None, 'Stopped test clone')))

        with patch.object(self.app, '_prepare_instance_clone', side_effect=prepare) as worker:
            self.app._clone_instance(self.instance)
            try:
                self.assertTrue(entered.wait(5))
                self.app._clone_instance(self.instance)
                worker.assert_called_once_with(self.instance)
                self.assertEqual(self.app.cloning_instance_id, self.instance.id)
            finally:
                release.set()
            _, payload = self.app.events.get(timeout=5)
        self.app._finish_instance_clone(*payload)
        self.assertIsNone(self.app.cloning_instance_id)

    def test_last_run_update_does_not_overwrite_a_concurrent_instance(self):
        store = self.app.store
        saving, release, creating, created = Event(), Event(), Event(), Event()
        save = store.save_instances

        def hold_last_run(records):
            if len(records) == 1:
                saving.set()
                release.wait(5)
            save(records)

        def create():
            creating.set()
            store.create_instance('Second', self.config)
            created.set()

        with patch.object(store, 'save_instances', side_effect=hold_last_run):
            starter = Thread(target=store.mark_started, args=(self.instance.id,))
            creator = Thread(target=create)
            starter.start()
            try:
                self.assertTrue(saving.wait(5))
                creator.start()
                self.assertTrue(creating.wait(5))
                self.assertFalse(created.wait(0.1))
            finally:
                release.set()
                starter.join(5)
                if creator.ident is not None:
                    creator.join(5)
        first, second = store.instances()
        self.assertTrue(first.last_run)
        self.assertEqual(second.name, 'Second')

    def test_clone_uses_same_lock_as_backend_start(self):
        backend = object.__new__(EmulatorBackend)
        backend._device_lock = Lock()
        backend.runtime_snapshot = Mock(return_value=SimpleNamespace(running=False))
        backend.paths = SimpleNamespace(qemu_binary=Path('/unused/qemu'))
        self.app.backend = backend

        def convert(images, directory, binary):
            with self.assertRaisesRegex(RuntimeError, 'Another device operation'):
                backend.start(self.instance, Mock())
            return images

        with patch('gui.imgui_app.load_device_images'), patch('gui.imgui_app.write_device_config'), patch(
            'gui.imgui_app.clone_instance_disks', side_effect=convert
        ) as clone:
            self.app._prepare_instance_clone(self.instance)
        clone.assert_called_once()
        event, (_, config, error) = self.app.events.get_nowait()
        self.assertEqual(event, 'clone-ready')
        self.assertIsNotNone(config, error)
        self.assertFalse(backend.device_busy)

    def test_exit_registers_pending_clone(self):
        clone_config = self.config.parent.with_name('demo-copy') / 'device.json'
        clone_config.parent.mkdir()
        clone_config.write_text('{}')
        self.app.clone_worker = Thread(
            target=lambda: self.app.events.put(('clone-ready', (self.instance, clone_config, '')))
        )
        self.app.clone_worker.start()
        self.app._finish_clone_before_exit()
        self.assertIsNone(self.app.clone_worker)
        self.assertIn(str(clone_config), [record.config for record in self.app.store.instances()])


class InstanceViewTests(unittest.TestCase):
    def setUp(self):
        self.app = object.__new__(HarmonyEmulatorApp)
        self.app.dark = False
        self.app.cloning_instance_id = None
        self.app.instances = [InstanceRecord('demo', 'Demo device', '/unused/device.json', version='5.1.0')]
        self.app.instance_filter = ''
        self.app.detail_instance_id = ''
        self.app.image_storage_rows = {}
        self.app.image_errors = {}
        self.app.bootable_images = []
        self.app.installed_images = []
        self.app.modal_error = ''
        self.app.modal_payload = None
        self.app.mcp_close_pending = False
        self.app._is_active = Mock(return_value=False)
        for method in ('_start_instance', '_stop_runtime', '_open_instance_modal', '_clone_instance',
                       '_open_research_tool', '_open_modal', '_close_modal', '_save_instance_form', '_toast'):
            setattr(self.app, method, Mock())
        self.app._status_text = Mock(wraps=self.app._status_text)
        self.app._key_value_table = Mock(wraps=self.app._key_value_table)
        self.app.instance_form = {
            'record': None, 'name': 'Demo', 'version': '5.1.0', 'architecture': 'x86_64',
            'resolution': '456x976', 'cpus': 4, 'memory_mib': 4096, 'hdc_port': 8711,
            'accelerator': 'Auto', 'image_id': 'manual',
            **{key: '' for key, _ in self.app.IMAGE_FIELDS},
        }

    def render(self, callback, *, dialog=False, tab=None, size=(1200.0, 800.0)):
        begin_tab_item = imgui.begin_tab_item

        def select_tab(label, *args, **kwargs):
            if label == tab:
                kwargs['flags'] = imgui.TabItemFlags_.set_selected
            return begin_tab_item(label, *args, **kwargs)

        imgui.create_context()
        try:
            io = imgui.get_io()
            io.display_size = (1400.0, 900.0)
            io.delta_time = 1 / 60
            io.set_ini_filename('')
            io.backend_flags |= imgui.BackendFlags_.renderer_has_textures
            with patch.object(imgui, 'begin_tab_item', side_effect=select_tab):
                for _ in range(3):
                    imgui.new_frame()
                    imgui.set_next_window_size(size)
                    imgui.begin('Instance view test')
                    if dialog:
                        imgui.open_popup('Instance')
                    callback()
                    imgui.end()
                    imgui.render()
        finally:
            imgui.destroy_context()

    def test_coordinator_delegates_keep_the_same_app(self):
        for method, view in (('_render_instances', 'render'), ('_render_instance_detail', 'render_detail'),
                             ('_render_instance_modal', 'render_dialog')):
            with self.subTest(method=method), patch.object(instances, view) as render:
                getattr(self.app, method)()
                render.assert_called_once_with(self.app)

    def test_empty_and_filtered_lists_do_not_mutate_instances(self):
        records = self.app.instances
        for needle, matches in (('', True), (' DEMO ', True), ('5.1.0', True), ('X86_64', True), ('absent', False)):
            with self.subTest(needle=needle):
                self.app.instance_filter = needle
                self.app._status_text.reset_mock()
                self.render(self.app._render_instances)
                self.assertEqual(self.app._status_text.called, matches)
                self.assertIs(self.app.instances, records)
        self.app.instances = []
        self.render(self.app._render_instances)

    def test_table_actions_use_existing_coordinator_callbacks(self):
        record = self.app.instances[0]
        for action in ('run', 'edit', 'clone', 'trace', 'open', 'delete'):
            with self.subTest(action=action), patch.object(
                self.app, '_icon_button', side_effect=lambda _icon, _label, identifier: identifier == action
            ):
                self.render(self.app._render_instances)
        self.app._start_instance.assert_called_with(record)
        self.app._open_instance_modal.assert_called_with(record)
        self.app._clone_instance.assert_called_with(record)
        self.app._open_research_tool.assert_called_with('syscalls', record)
        self.assertEqual(self.app.detail_instance_id, record.id)
        self.app._open_modal.assert_called_with('Delete Instance', record)
        self.app._is_active.return_value = True
        with patch.object(self.app, '_icon_button', side_effect=lambda _icon, _label, identifier: identifier == 'run'):
            self.render(self.app._render_instances)
        self.app._stop_runtime.assert_called_with()

    def test_toolbar_and_row_selection_preserve_navigation(self):
        button = imgui.button
        selectable = imgui.selectable

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return label.endswith('New Instance') or label.endswith('Stop Running')

        def select(label, *args, **kwargs):
            selectable(label, *args, **kwargs)
            return True, True

        with patch.object(imgui, 'button', side_effect=click), patch.object(imgui, 'selectable', side_effect=select):
            self.render(self.app._render_instances)
        self.app._open_instance_modal.assert_called_with(None)
        self.app._stop_runtime.assert_called_with()
        self.assertEqual(self.app.detail_instance_id, 'demo')

    def test_details_render_all_tabs_for_running_and_stopped_instances(self):
        self.app.detail_instance_id = 'demo'
        for active in (False, True):
            self.app._is_active.return_value = active
            for tab in ('Summary', 'Storage', 'Network'):
                for dark in (False, True):
                    self.app.dark = dark
                    self.render(self.app._render_instance_detail, tab=tab)
        self.app.image_storage_rows['demo'] = [('System', '/unused/system.img')]
        self.render(self.app._render_instance_detail, tab='Storage')
        self.app._key_value_table.assert_any_call('storage-table', self.app.image_storage_rows['demo'])
        self.app.detail_instance_id = 'removed'
        self.app._render_instance_detail()
        self.assertEqual(self.app.detail_instance_id, '')

    def test_instance_dialog_renders_each_tab_when_creating_or_editing(self):
        for record in (None, self.app.instances[0]):
            self.app.instance_form['record'] = record
            for tab in ('Identity', 'Images', 'Performance'):
                self.render(self.app._render_instance_modal, dialog=True, tab=tab, size=(900.0, 700.0))
                self.assertEqual(self.app.instance_tab, tab)
        self.app._save_instance_form.assert_not_called()

    def test_image_selection_updates_form_without_creating_disks(self):
        image = SimpleNamespace(id='installed', version='5.1.0(18)', architecture='x86_64', api=18,
                                directory='/unused/images')
        self.app.bootable_images = [image]
        self.app.installed_images = [image]
        combo = imgui.combo

        def choose_image(label, selected, choices, *args, **kwargs):
            combo(label, selected, choices, *args, **kwargs)
            return (True, 0) if label == 'System image' else (False, selected)

        with patch.object(imgui, 'combo', side_effect=choose_image):
            self.render(self.app._render_instance_modal, dialog=True, tab='Images')
        self.assertEqual(self.app.instance_form['image_id'], 'installed')
        self.assertEqual(self.app.instance_form['version'], image.version)
        self.app._key_value_table.assert_called_with('selected-image', (
            ('Version', image.version), ('API', '18'), ('Architecture', image.architecture),
            ('Location', image.directory)))
        self.app._save_instance_form.assert_not_called()

    def test_dialog_save_and_cancel_delegate_without_replacing_form(self):
        form = self.app.instance_form
        button = imgui.button

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return label in {'Save Instance', 'Cancel'}

        with patch.object(imgui, 'button', side_effect=click):
            self.render(self.app._render_instance_modal, dialog=True)
        self.app._close_modal.assert_called_with()
        self.app._save_instance_form.assert_called_with()
        self.assertIs(self.app.instance_form, form)

    def test_manual_image_browse_keeps_native_file_dialog_target(self):
        button = imgui.button

        def click(label, *args, **kwargs):
            button(label, *args, **kwargs)
            return label == 'Browse'

        with patch.object(imgui, 'button', side_effect=click), patch.object(instances.pfd, 'open_file') as browse:
            self.render(self.app._render_instance_modal, dialog=True, tab='Images')
        key, label = self.app.IMAGE_FIELDS[-1]
        browse.assert_called_with(f'Select {label}')
        self.assertEqual(self.app.file_dialog_target, key)
        self.assertIs(self.app.file_dialog, browse.return_value)


if __name__ == '__main__':
    unittest.main()
