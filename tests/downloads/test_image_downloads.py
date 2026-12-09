from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

from gui.image_downloads import ImageDownloader, ReleaseSource, load_catalog, RUNTIME_RESERVE_BYTES
from gui.store import DownloadRecord, GuiStore, ImageRecord


class Response(io.BytesIO):
    def __init__(self, data, status=200, headers=None):
        super().__init__(data)
        self.status = status
        self.headers = headers or {}


class ImageDownloadTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = GuiStore(self.root)
        self.store.save_settings({'downloads_directory': str(self.root / 'downloads'),
                                  'images_directory': str(self.root / 'images')})
        archive = io.BytesIO()
        self.files = {f'phone/{name}': name.encode() for name in
                      ('bzImage', 'ramdisk.img', 'system.img', 'vendor.img', 'sys_prod.img', 'userdata.img')}
        with zipfile.ZipFile(archive, 'w') as package:
            for name, data in self.files.items():
                package.writestr(name, data)
        self.archive = archive.getvalue()
        self.parts = [self.archive[:len(self.archive) // 2], self.archive[len(self.archive) // 2:]]
        prefix = 'https://github.com/example/images/releases/download/images-v1/'
        self.document = {'schema_version': 1, 'images': [{
            'id': 'sample-image', 'name': 'Huawei_Phone', 'display_name': 'HarmonyOS test',
            'api': 18, 'architecture': 'x86_64', 'available': True,
            'release': {'repository': 'example/images', 'tag': 'images-v1'},
            'package': {'name': 'sample.zip', 'format': 'zip', 'assembly': 'concat',
                        'size': len(self.archive), 'sha256': hashlib.sha256(self.archive).hexdigest(),
                        'unpacked_size': sum(map(len, self.files.values()))},
            'parts': [{'order': i, 'name': f'sample.zip.part{i:03}', 'size': len(data),
                       'sha256': hashlib.sha256(data).hexdigest(), 'url': prefix + f'sample.zip.part{i:03}'}
                      for i, data in enumerate(self.parts, 1)],
            'layout': dict(zip(('kernel', 'source_ramdisk', 'system', 'vendor', 'sys_prod', 'userdata'), self.files)),
        }]}
        self.save_catalog()
        self.downloader = ImageDownloader(self.root, self.store)
        def prepare(source, system, destination, checkpoint):
            self.assertTrue(source.is_file())
            self.assertTrue(system.is_file())
            checkpoint()
            destination.write_bytes(b'runtime ramdisk')
            return destination
        self.prepare = self.enterContext(patch('gui.image_downloads.prepare_runtime_ramdisk', side_effect=prepare))

    def save_catalog(self):
        (self.root / 'downloads.json').write_text(json.dumps(self.document))

    def entry(self):
        self.save_catalog()
        return load_catalog(self.root)[0]

    def run_transfer(self, open_part=None, callback=None):
        entry = self.entry()
        done = threading.Event()
        def notify(record):
            if callback:
                callback(record)
            if record.status in {'Complete', 'Failed', 'Paused', 'Cancelled'}:
                done.set()
        def open_default(_source, _entry, part, offset=0):
            return Response(self.parts[part.order - 1][offset:], 206 if offset else 200,
                            {'Content-Range': f'bytes {offset}-{part.size - 1}/{part.size}'} if offset else {})
        with patch.object(ReleaseSource, 'open', open_part or open_default):
            record = self.downloader.start(entry, notify)
            self.assertTrue(done.wait(5), 'Download worker did not finish')
        return self.store.downloads()[0]

    def test_full_download_verifies_extracts_and_registers_image(self):
        record = self.run_transfer()
        self.assertEqual(record.status, 'Complete', record.error)
        image = self.store.images()[0]
        self.assertTrue(image.boot_supported)
        self.assertEqual(Path(image.runtime_ramdisk).read_bytes(), b'runtime ramdisk')
        for name, data in self.files.items():
            self.assertEqual((Path(image.directory) / name).read_bytes(), data)
        self.assertFalse((self.root / 'downloads/.sample-image-parts').exists())
        self.prepare.assert_called_once()
        self.assertFalse((self.root / 'assets/boot/ramdisk-generic.img').exists())

    def test_runtime_preparation_failure_does_not_publish_or_register_image(self):
        self.prepare.side_effect = ValueError('Unsupported ability library')
        record = self.run_transfer()
        self.assertEqual(record.status, 'Failed')
        self.assertIn('Unsupported ability library', record.error)
        self.assertEqual(self.store.images(), [])
        self.assertFalse((self.root / 'images/sample-image').exists())

    def test_existing_download_only_image_can_be_prepared_without_network(self):
        record = self.run_transfer()
        image = self.store.images()[0]
        Path(image.runtime_ramdisk).unlink()
        image.runtime_ramdisk, image.boot_supported = '', False
        self.store.upsert_image(image)
        finished, results = threading.Event(), []
        with patch.object(ReleaseSource, 'open') as network:
            self.downloader.prepare_installed(image.id, lambda success, message: (results.append((success, message)), finished.set()))
            self.assertTrue(finished.wait(5))
            network.assert_not_called()
        self.assertTrue(results[0][0], results[0][1])
        prepared = self.store.images()[0]
        self.assertTrue(prepared.boot_supported)
        self.assertEqual(Path(prepared.runtime_ramdisk).read_bytes(), b'runtime ramdisk')
        self.assertEqual(self.store.downloads()[0].status, record.status)

    def test_failed_preparation_preserves_existing_image_record(self):
        self.run_transfer()
        before = self.store.images()[0]
        self.prepare.side_effect = ValueError('Unsupported system')
        finished, results = threading.Event(), []
        self.downloader.prepare_installed(before.id, lambda success, message: (results.append((success, message)), finished.set()))
        self.assertTrue(finished.wait(5))
        self.assertEqual(results, [(False, 'Unsupported system')])
        self.assertEqual(self.store.images()[0], before)
        self.assertFalse(self.downloader.transfers)

    def test_preparation_cannot_replace_active_download(self):
        self.run_transfer()
        self.downloader.transfers['image-sample-image'] = threading.Event(), threading.Event()
        with self.assertRaisesRegex(ValueError, 'active operation'):
            self.downloader.prepare_installed('sample-image', lambda *_: None)

    def test_unsupported_images_do_not_enter_runtime_preparation(self):
        self.document['images'][0]['architecture'] = 'arm64'
        self.document['images'][0]['compatibility'] = {'boot_supported': False}
        self.save_catalog()
        with self.assertRaisesRegex(ValueError, 'no supported runtime'):
            self.downloader.prepare_installed('sample-image', lambda *_: None)

    def test_preparation_worker_start_failure_releases_operation(self):
        self.run_transfer()
        with patch('gui.image_downloads.threading.Thread.start', side_effect=RuntimeError('Worker failed')):
            with self.assertRaisesRegex(RuntimeError, 'Worker failed'):
                self.downloader.prepare_installed('sample-image', lambda *_: None)
        self.assertFalse(self.downloader.transfers)

    def test_cancellation_during_preparation_does_not_publish_image(self):
        def cancel(source, system, destination, checkpoint):
            self.downloader.control('image-sample-image', cancel=True)
            checkpoint()
        self.prepare.side_effect = cancel
        record = self.run_transfer()
        self.assertEqual(record.status, 'Cancelled')
        self.assertEqual(self.store.images(), [])
        self.assertFalse((self.root / 'images/sample-image').exists())

    def test_arm64_is_downloadable_but_not_offered_as_bootable(self):
        self.document['images'][0]['architecture'] = 'arm64'
        self.document['images'][0]['compatibility'] = {'boot_supported': False}
        record = self.run_transfer()
        self.assertEqual(record.status, 'Complete', record.error)
        self.assertFalse(self.store.images()[0].boot_supported)
        self.assertEqual(self.store.images()[0].runtime_ramdisk, '')
        self.prepare.assert_not_called()

    def test_part_hash_mismatch_does_not_register_an_image(self):
        self.document['images'][0]['parts'][0]['sha256'] = '0' * 64
        record = self.run_transfer()
        self.assertEqual(record.status, 'Failed')
        self.assertIn('SHA-256', record.error)
        self.assertEqual(self.store.images(), [])

    def test_archive_hash_is_verified_separately(self):
        self.document['images'][0]['package']['sha256'] = '0' * 64
        record = self.run_transfer()
        self.assertEqual(record.status, 'Failed')
        self.assertIn('Assembled archive', record.error)
        self.assertEqual(self.store.images(), [])

    def test_incomplete_download_can_be_resumed(self):
        def interrupted(_source, _entry, part, offset=0):
            return Response(self.parts[part.order - 1][:10])
        record = self.run_transfer(interrupted)
        self.assertEqual(record.status, 'Failed')
        seen = []
        def resumed(_source, _entry, part, offset=0):
            seen.append(offset)
            return Response(self.parts[part.order - 1][offset:], 206 if offset else 200,
                            {'Content-Range': f'bytes {offset}-{part.size - 1}/{part.size}'} if offset else {})
        record = self.run_transfer(resumed)
        self.assertEqual(record.status, 'Complete', record.error)
        self.assertEqual(seen[0], 10)

    def test_server_ignoring_range_restarts_part(self):
        cache = self.root / 'downloads/.sample-image-parts'
        cache.mkdir(parents=True)
        (cache / 'sample.zip.part001.partial').write_bytes(self.parts[0][:10])
        def full_response(_source, _entry, part, offset=0):
            return Response(self.parts[part.order - 1])
        record = self.run_transfer(full_response)
        self.assertEqual(record.status, 'Complete', record.error)
        self.assertEqual(record.downloaded, len(self.archive))

    def test_resume_keeps_partial_cache_after_download_directory_changes(self):
        def interrupted(_source, _entry, part, offset=0):
            return Response(self.parts[part.order - 1][:10])
        previous = self.run_transfer(interrupted)
        cache = Path(previous.cache_directory)
        self.assertEqual(previous.status, 'Failed')
        self.store.save_settings({'downloads_directory': str(self.root / 'changed-downloads')})
        offsets = []
        def resumed(_source, _entry, part, offset=0):
            offsets.append(offset)
            return Response(self.parts[part.order - 1][offset:], 206 if offset else 200,
                            {'Content-Range': f'bytes {offset}-{part.size - 1}/{part.size}'} if offset else {})
        record = self.run_transfer(resumed)
        self.assertEqual(record.status, 'Complete', record.error)
        self.assertEqual(offsets[0], 10)
        self.assertEqual(record.cache_directory, str(cache))
        self.assertEqual(record.created_at, previous.created_at)
        self.assertFalse(cache.exists())
        self.assertFalse((self.root / 'changed-downloads/.sample-image-parts').exists())

    def test_resume_keeps_verified_parts_after_restart_and_directory_change(self):
        cache = self.root / 'downloads/.sample-image-parts'
        cache.mkdir(parents=True)
        (cache / 'sample.zip.part001').write_bytes(self.parts[0])
        self.store.upsert_download(DownloadRecord(
            'image-sample-image', 'sample', '', str(self.root / 'images/sample-image'),
            status='Downloading', catalog_id='sample-image', cache_directory=str(cache),
        ))
        self.downloader = ImageDownloader(self.root, self.store)
        self.store.save_settings({'downloads_directory': str(self.root / 'changed-downloads')})
        requested = []
        def download(_source, _entry, part, offset=0):
            requested.append(part.order)
            return Response(self.parts[part.order - 1])
        record = self.run_transfer(download)
        self.assertEqual(record.status, 'Complete', record.error)
        self.assertEqual(requested, [2])
        self.assertFalse(cache.exists())

    def test_retry_with_missing_cache_uses_current_download_directory(self):
        previous, cache = self.pending_record('Failed')
        (cache / 'sample.zip.part001.partial').unlink()
        cache.rmdir()
        downloads = self.root / 'changed-downloads'
        self.store.save_settings({'downloads_directory': str(downloads)})
        record = self.run_transfer()
        self.assertEqual(record.status, 'Complete', record.error)
        self.assertEqual(record.cache_directory, str(downloads / '.sample-image-parts'))

    def test_image_registration_locks_reads_and_writes(self):
        original = self.store.images
        def checked_images():
            acquired = []
            def try_lock():
                available = self.store._records_lock.acquire(blocking=False)
                acquired.append(available)
                if available:
                    self.store._records_lock.release()
            thread = threading.Thread(target=try_lock)
            thread.start()
            thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(acquired, [False], 'Image registration read without holding its lock')
            return original()
        image = self.image_record('first')
        with patch.object(self.store, 'images', side_effect=checked_images):
            self.store.upsert_image(image)
            self.store.upsert_image(image)
        self.assertEqual([entry.id for entry in self.store.images()], ['first'])

    def image_record(self, identifier):
        values = {key: str(self.root / identifier / key) for key in
                  ('directory', 'kernel', 'source_ramdisk', 'runtime_ramdisk', 'system', 'vendor', 'sys_prod', 'userdata')}
        return ImageRecord(id=identifier, name=identifier, version='test', api=18, architecture='x86_64', **values)

    def test_concurrent_image_registrations_preserve_every_record(self):
        ready = threading.Barrier(2)
        errors = []
        def register(identifier):
            try:
                ready.wait(timeout=5)
                self.store.upsert_image(self.image_record(identifier))
            except Exception as error:
                errors.append(error)
        threads = [threading.Thread(target=register, args=(identifier,)) for identifier in ('first', 'second')]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual({entry.id for entry in self.store.images()}, {'first', 'second'})

    def test_verified_parts_are_reused(self):
        cache = self.root / 'downloads/.sample-image-parts'
        cache.mkdir(parents=True)
        (cache / 'sample.zip.part001').write_bytes(self.parts[0])
        seen = []
        def download(_source, _entry, part, offset=0):
            seen.append(part.order)
            return Response(self.parts[part.order - 1])
        self.assertEqual(self.run_transfer(download).status, 'Complete')
        self.assertEqual(seen, [2])

    def test_pause_and_cancel(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                def notify(record):
                    if record.status == 'Downloading':
                        self.downloader.control(record.id, cancel=cancel)
                record = self.run_transfer(callback=notify)
                self.assertEqual(record.status, 'Cancelled' if cancel else 'Paused')
                self.assertEqual(self.store.images(), [])

    def cancel_and_wait(self, record):
        finished = threading.Event()
        self.downloader.cancel(record.id, lambda entry: finished.set() if entry.status in {'Cancelled', 'Failed'} else None)
        self.assertTrue(finished.wait(5), 'Cancellation did not finish')
        return next(entry for entry in self.store.downloads() if entry.id == record.id)

    def pending_record(self, status):
        cache = self.root / 'downloads/.sample-image-parts'
        cache.mkdir(parents=True, exist_ok=True)
        (cache / 'sample.zip.part001.partial').write_bytes(b'partial')
        record = DownloadRecord('image-sample-image', 'sample', '', str(self.root / 'images/sample-image'),
                                status=status, catalog_id='sample-image', downloaded=7,
                                progress=.25, error='previous failure', cache_directory=str(cache))
        self.store.upsert_download(record)
        return record, cache

    def test_pending_cancel_never_announces_completion_before_persisting_it(self):
        record, _cache = self.pending_record('Paused')
        mutated, release, finished = threading.Event(), threading.Event(), threading.Event()
        notifications, workers = [], []
        finish = self.downloader._finish_cancellation
        start = threading.Thread.start

        def finish_before_persist(entry):
            finish(entry)
            mutated.set()
            release.wait(5)

        def start_and_wait(worker):
            workers.append(worker)
            start(worker)
            self.assertTrue(mutated.wait(5), 'Cleanup did not reach the persistence barrier')

        def notify(entry):
            saved = next(item for item in self.store.downloads() if item.id == entry.id)
            notifications.append((entry.status, saved.status))
            if saved.status == 'Cancelled':
                finished.set()

        with patch.object(self.downloader, '_finish_cancellation', side_effect=finish_before_persist), \
             patch.object(threading.Thread, 'start', start_and_wait):
            try:
                self.downloader.cancel(record.id, notify)
                self.assertEqual(notifications, [('Cancelling', 'Cancelling')])
                self.assertFalse(finished.is_set())
            finally:
                release.set()
                for worker in workers:
                    worker.join(5)
            self.assertTrue(finished.is_set())
            self.assertEqual(notifications[-1], ('Cancelled', 'Cancelled'))

    def test_cancel_paused_and_failed_downloads_removes_partial_files(self):
        for status in ('Paused', 'Failed'):
            with self.subTest(status=status):
                record, cache = self.pending_record(status)
                other = cache.parent / 'keep.txt'
                other.write_text('keep')
                result = self.cancel_and_wait(record)
                self.assertEqual(result.status, 'Cancelled', result.error)
                self.assertEqual((result.downloaded, result.progress, result.speed, result.error), (0, 0, 0, ''))
                self.assertFalse(cache.exists())
                self.assertEqual(other.read_text(), 'keep')

    def test_pending_cleanup_continues_when_initial_callback_raises(self):
        record, cache = self.pending_record('Paused')
        finished = threading.Event()

        def notify(entry):
            if entry.status == 'Cancelling':
                raise RuntimeError('Notification failed')
            finished.set()

        with self.assertRaisesRegex(RuntimeError, 'Notification failed'):
            self.downloader.cancel(record.id, notify)
        self.assertTrue(finished.wait(5), 'Cleanup did not finish after callback failure')
        self.assertEqual(self.store.downloads()[0].status, 'Cancelled')
        self.assertNotIn(record.id, self.downloader.transfers)
        self.assertFalse(cache.exists())

    def test_pending_cleanup_start_failure_releases_transfer(self):
        record, cache = self.pending_record('Paused')
        notifications = []
        with patch.object(threading.Thread, 'start', side_effect=RuntimeError('Cannot start worker')):
            with self.assertRaisesRegex(RuntimeError, 'Cannot start worker'):
                self.downloader.cancel(record.id, lambda entry: notifications.append(entry.status))
        self.assertEqual(notifications, ['Cancelling'])
        saved = self.store.downloads()[0]
        self.assertEqual(saved.status, 'Failed')
        self.assertEqual(saved.error, 'Could not start download cleanup')
        self.assertNotIn(record.id, self.downloader.transfers)
        self.assertTrue(cache.exists())

    def test_cancel_uses_recorded_cache_even_when_settings_change(self):
        record, cache = self.pending_record('Paused')
        self.store.save_settings({'downloads_directory': str(self.root / 'other-downloads')})
        self.assertEqual(self.cancel_and_wait(record).status, 'Cancelled')
        self.assertFalse(cache.exists())

    def test_cancel_recovers_legacy_cache_and_removes_abandoned_extraction(self):
        record, cache = self.pending_record('Paused')
        record.cache_directory = ''
        self.store.upsert_download(record)
        staging = self.root / 'images/.sample-image-extracting'
        staging.mkdir(parents=True)
        (staging / 'system.img').write_bytes(b'partially extracted')
        self.assertEqual(self.cancel_and_wait(record).status, 'Cancelled')
        self.assertFalse(cache.exists())
        self.assertFalse(staging.exists())

    def test_cancel_never_removes_completed_images(self):
        record, cache = self.pending_record('Complete')
        destination = Path(record.destination)
        destination.mkdir(parents=True)
        (destination / 'system.img').write_bytes(b'installed')
        self.downloader.cancel(record.id, lambda entry: self.fail('Completed downloads cannot be cancelled'))
        self.assertEqual((destination / 'system.img').read_bytes(), b'installed')
        self.assertTrue(cache.exists())
        self.assertEqual(self.store.downloads()[0].status, 'Complete')

    def test_cancel_does_not_follow_cache_symlinks(self):
        record, cache = self.pending_record('Paused')
        (cache / 'sample.zip.part001.partial').unlink()
        cache.rmdir()
        elsewhere = self.root / 'keep'
        elsewhere.mkdir()
        (elsewhere / 'keep.txt').write_text('keep')
        cache.symlink_to(elsewhere, target_is_directory=True)
        self.assertEqual(self.cancel_and_wait(record).status, 'Cancelled')
        self.assertFalse(cache.is_symlink())
        self.assertEqual((elsewhere / 'keep.txt').read_text(), 'keep')

    def test_cancel_reports_cleanup_failure_without_claiming_success(self):
        record, cache = self.pending_record('Paused')
        with patch('gui.image_downloads.shutil.rmtree', side_effect=PermissionError('permission denied')):
            result = self.cancel_and_wait(record)
        self.assertEqual(result.status, 'Failed')
        self.assertIn('Could not remove partial download', result.error)
        self.assertTrue(cache.exists())

    def test_cancel_during_network_failure_still_removes_partial_files(self):
        downloader = self.downloader
        class InterruptedResponse(Response):
            def read(self, size=-1):
                downloader.cancel('image-sample-image', lambda entry: None)
                raise OSError('connection closed')
        def response(_source, _entry, part, offset=0):
            return InterruptedResponse(b'')
        record = self.run_transfer(response)
        self.assertEqual(record.status, 'Cancelled', record.error)
        self.assertFalse((self.root / 'downloads/.sample-image-parts').exists())

    def test_remove_cancelled_download_deletes_only_its_record(self):
        record, cache = self.pending_record('Paused')
        self.cancel_and_wait(record)
        self.store.upsert_download(DownloadRecord('other-download', 'other', '', '', status='Complete'))
        self.downloader.remove(record.id)
        self.assertEqual([entry.id for entry in self.store.downloads()], ['other-download'])
        self.assertFalse(cache.exists())

    def test_remove_completed_download_preserves_installed_image(self):
        record = self.run_transfer()
        self.assertEqual(record.status, 'Complete')
        image = self.store.images()[0]
        kernel = Path(image.kernel).read_bytes()
        self.downloader.remove(record.id)
        self.assertEqual(self.store.downloads(), [])
        self.assertEqual(self.store.images()[0].id, image.id)
        self.assertEqual(Path(image.kernel).read_bytes(), kernel)

    def test_remove_requires_cancellation_before_discarding_partial_downloads(self):
        for status in ('Queued', 'Downloading', 'Paused', 'Failed', 'Cancelling'):
            with self.subTest(status=status):
                record, cache = self.pending_record(status)
                with self.assertRaisesRegex(ValueError, 'Cancel the download'):
                    self.downloader.remove(record.id)
                self.assertTrue(cache.exists())
                self.assertEqual(self.store.downloads()[0].status, status)

    def test_remove_waits_for_worker_cleanup_to_finish(self):
        record, cache = self.pending_record('Cancelled')
        self.downloader.transfers[record.id] = threading.Event(), threading.Event()
        with self.assertRaisesRegex(ValueError, 'Wait for the download'):
            self.downloader.remove(record.id)
        self.assertEqual(self.store.downloads()[0].id, record.id)

    def test_remove_missing_download_is_harmless(self):
        self.downloader.remove('missing')
        self.assertEqual(self.store.downloads(), [])

    def test_disk_space_checked_before_network(self):
        with patch('gui.image_downloads.shutil.disk_usage') as usage, patch.object(ReleaseSource, 'open') as network:
            usage.return_value.free = 0
            record = self.run_transfer()
        self.assertEqual(record.status, 'Failed')
        self.assertIn('free space', record.error)

    def test_resume_requires_space_only_for_remaining_bytes(self):
        for verified in (True, False):
            with self.subTest(verified=verified):
                cache = self.root / 'downloads/.sample-image-parts'
                cache.mkdir(parents=True, exist_ok=True)
                name = 'sample.zip.part001' + ('' if verified else '.partial')
                retained = self.parts[0] if verified else self.parts[0][:10]
                (cache / name).write_bytes(retained)
                entry = self.entry()
                remaining = entry.size * 2 + entry.unpacked_size + RUNTIME_RESERVE_BYTES - len(retained)
                with patch('gui.image_downloads.shutil.disk_usage') as usage:
                    usage.return_value.free = remaining
                    record = self.run_transfer()
                self.assertEqual(record.status, 'Complete', record.error)
                shutil.rmtree(Path(record.destination))

    def test_resume_checks_download_and_image_volumes_separately(self):
        cache = self.root / 'downloads/.sample-image-parts'
        cache.mkdir(parents=True)
        (cache / 'sample.zip.part001').write_bytes(self.parts[0])
        entry = self.entry()
        library = self.root / 'images'
        original_stat = Path.stat
        def separate_devices(path, *args, **kwargs):
            result = original_stat(path, *args, **kwargs)
            if path in (cache, library):
                values = list(result)
                values[2] = 10 if path == cache else 20
                return os.stat_result(values)
            return result
        def space(path):
            return type('Usage', (), {'free': entry.size * 2 - len(self.parts[0]) if path == cache
                                     else entry.unpacked_size + RUNTIME_RESERVE_BYTES})()
        with patch.object(Path, 'stat', separate_devices), patch('gui.image_downloads.shutil.disk_usage', side_effect=space):
            record = self.run_transfer()
        self.assertEqual(record.status, 'Complete', record.error)

    def test_registration_failure_cleans_up_the_unpublished_image(self):
        with patch.object(self.store, 'upsert_image', side_effect=OSError('Could not save image registry')):
            record = self.run_transfer()
        self.assertEqual(record.status, 'Failed')
        self.assertEqual(self.store.images(), [])
        self.assertFalse(Path(record.destination).exists())

    def test_activity_failure_after_publication_preserves_complete_state(self):
        with patch.object(self.store, 'add_activity', side_effect=OSError('History unavailable')):
            record = self.run_transfer()
        self.assertEqual(record.status, 'Complete', record.error)
        self.assertEqual(len(self.store.images()), 1)
        self.assertTrue(Path(record.destination).exists())

    def test_terminal_write_failure_releases_transfer_and_notifies(self):
        save = self.store.upsert_download
        completed = threading.Event()
        notifications = []

        def save_progress(record):
            if record.status == 'Complete':
                raise OSError('Download registry unavailable')
            save(record)

        def notify(record):
            if record.status == 'Complete':
                notifications.append(record.id)
                completed.set()

        def open_part(_source, _image, part, offset=0):
            return Response(self.parts[part.order - 1])

        with patch.object(self.store, 'upsert_download', side_effect=save_progress), patch.object(
            ReleaseSource, 'open', open_part
        ):
            record = self.downloader.start(self.entry(), notify)
            self.assertTrue(completed.wait(5))
        self.assertEqual(notifications, [record.id])
        self.assertNotIn(record.id, self.downloader.transfers)
        self.assertTrue(Path(record.destination).is_dir())
        self.assertEqual(len(self.store.images()), 1)
        self.assertEqual(GuiStore(self.root).downloads()[0].status, 'Complete')
        self.downloader.remove(record.id)
        self.assertEqual(self.store.downloads(), [])
        self.assertTrue(Path(record.destination).is_dir())

    def test_invalid_cache_is_not_credited_toward_free_space(self):
        cache = self.root / 'downloads/.sample-image-parts'
        cache.mkdir(parents=True)
        (cache / 'sample.zip.part001').write_bytes(b'x' * len(self.parts[0]))
        entry = self.entry()
        with patch('gui.image_downloads.shutil.disk_usage') as usage:
            usage.return_value.free = entry.size * 2 + entry.unpacked_size + RUNTIME_RESERVE_BYTES - 1
            record = self.run_transfer()
        self.assertEqual(record.status, 'Failed')
        self.assertIn('free space', record.error)
        self.assertFalse((cache / 'sample.zip.part001').exists())

    def test_sparse_partial_is_credited_only_for_allocated_bytes(self):
        cache = self.root / 'downloads/.sample-image-parts'
        cache.mkdir(parents=True)
        partial = cache / 'sample.zip.part001.partial'
        with partial.open('wb') as output:
            output.truncate(10)
        info = partial.stat()
        if not hasattr(info, 'st_blocks') or info.st_blocks:
            self.skipTest('Filesystem does not expose an unallocated sparse partial')
        entry = self.entry()
        with patch('gui.image_downloads.shutil.disk_usage') as usage:
            usage.return_value.free = entry.size * 2 + entry.unpacked_size + RUNTIME_RESERVE_BYTES - 1
            record = self.run_transfer()
        self.assertEqual(record.status, 'Failed')
        self.assertIn('free space', record.error)

    def test_accepted_cancel_after_preparation_prevents_publication(self):
        prepared, release, done = threading.Event(), threading.Event(), threading.Event()
        prepare = self.prepare.side_effect
        def hold(source, system, destination, checkpoint):
            prepare(source, system, destination, checkpoint)
            prepared.set()
            self.assertTrue(release.wait(5))
        self.prepare.side_effect = hold
        def part_response(_source, _entry, part, offset=0):
            return Response(self.parts[part.order - 1])
        notifications = []
        with patch.object(ReleaseSource, 'open', part_response):
            record = self.downloader.start(self.entry(), lambda entry: done.set() if entry.status in {'Complete', 'Failed', 'Cancelled'} else None)
            try:
                self.assertTrue(prepared.wait(5))
                self.downloader.cancel(record.id, lambda entry: notifications.append(entry.status))
            finally:
                release.set()
            self.assertTrue(done.wait(5))
        self.assertEqual(notifications, ['Cancelling'])
        self.assertEqual(self.store.downloads()[0].status, 'Cancelled')
        self.assertEqual(self.store.images(), [])
        self.assertFalse(Path(record.destination).exists())

    def test_cancel_waiting_for_publication_does_not_announce_cancelling(self):
        registering, release, done, attempted, cancelled = (threading.Event() for _ in range(5))
        register = self.store.upsert_image
        def hold(image):
            registering.set()
            self.assertTrue(release.wait(5))
            register(image)
        def part_response(_source, _entry, part, offset=0):
            return Response(self.parts[part.order - 1])
        notifications = []
        with patch.object(ReleaseSource, 'open', part_response), patch.object(self.store, 'upsert_image', side_effect=hold):
            record = self.downloader.start(self.entry(), lambda entry: done.set() if entry.status in {'Complete', 'Failed', 'Cancelled'} else None)
            def cancel():
                attempted.set()
                self.downloader.cancel(record.id, lambda entry: notifications.append(entry.status))
                cancelled.set()
            worker = threading.Thread(target=cancel)
            try:
                self.assertTrue(registering.wait(5))
                worker.start()
                self.assertTrue(attempted.wait(5))
                self.assertFalse(cancelled.wait(0.05))
            finally:
                release.set()
                if worker.ident is not None:
                    worker.join(5)
            self.assertTrue(done.wait(5))
        self.assertTrue(cancelled.is_set())
        self.assertEqual(notifications, [])
        self.assertEqual(self.store.downloads()[0].status, 'Complete')
        self.assertEqual(len(self.store.images()), 1)
        self.assertTrue(Path(record.destination).exists())

    def test_existing_destination_is_not_deleted(self):
        target = self.root / 'images/sample-image'
        target.mkdir(parents=True)
        (target / 'keep.txt').write_text('keep')
        self.assertEqual(self.run_transfer().status, 'Failed')
        self.assertEqual((target / 'keep.txt').read_text(), 'keep')

    def test_unsafe_archives_are_rejected(self):
        for path in ('../escape', '/escape', 'phone/../../escape', 'phone\\escape', 'phone/con.txt'):
            with self.subTest(path=path):
                archive = self.root / 'bad.zip'
                with zipfile.ZipFile(archive, 'w') as package:
                    package.writestr(path, b'bad')
                with self.assertRaises(ValueError):
                    self.downloader.extract(archive, self.root / 'extract', self.entry(), lambda: None)
                self.assertFalse((self.root / 'escape').exists())

    def test_duplicate_and_symlink_entries_are_rejected(self):
        for link in (False, True):
            archive = self.root / 'bad.zip'
            with zipfile.ZipFile(archive, 'w') as package:
                info = zipfile.ZipInfo('phone/link')
                info.external_attr = (0o120777 if link else 0o100644) << 16
                package.writestr(info, b'data')
                if not link:
                    package.writestr('PHONE/LINK', b'data')
            with self.assertRaises(ValueError):
                self.downloader.extract(archive, self.root / 'extract', self.entry(), lambda: None)

    def test_invalid_content_range_is_rejected(self):
        cache = self.root / 'downloads/.sample-image-parts'
        cache.mkdir(parents=True)
        (cache / 'sample.zip.part001.partial').write_bytes(self.parts[0][:10])
        def invalid(_source, _entry, part, offset=0):
            return Response(self.parts[0][10:], 206, {'Content-Range': 'bytes 0-10/20'})
        record = self.run_transfer(invalid)
        self.assertEqual(record.status, 'Failed')
        self.assertIn('Content-Range', record.error)

    def test_oversized_part_is_rejected(self):
        def oversized(_source, _entry, part, offset=0):
            return Response(self.parts[part.order - 1] + b'overflow')
        record = self.run_transfer(oversized)
        self.assertEqual(record.status, 'Failed')
        self.assertIn('expected size', record.error)

    def test_concurrent_download_of_same_image_is_rejected(self):
        self.downloader.transfers['image-sample-image'] = threading.Event(), threading.Event()
        with self.assertRaisesRegex(ValueError, 'active download'):
            self.downloader.start(self.entry(), lambda record: None)

    def test_interrupted_download_becomes_resumable_after_restart(self):
        self.store.upsert_download(DownloadRecord('image-sample-image', 'sample', '', '',
                                                 status='Extracting', catalog_id='sample-image'))
        ImageDownloader(self.root, self.store)
        self.assertEqual(self.store.downloads()[0].status, 'Paused')

    def test_missing_required_image_is_not_published(self):
        self.document['images'][0]['layout']['system'] = 'phone/missing.img'
        record = self.run_transfer()
        self.assertEqual(record.status, 'Failed')
        self.assertEqual(self.store.images(), [])
        self.assertFalse((self.root / 'images/sample-image').exists())

if __name__ == '__main__':
    unittest.main()
