from __future__ import annotations

import hashlib
import logging
import shutil
import stat
import threading
import time
import zipfile
from datetime import datetime
from dataclasses import replace
from pathlib import Path
from typing import Callable

from gui.image_catalog import CatalogImage, ReleaseSource, load_catalog, relative_path, safe_name
from gui.store import DownloadRecord, GuiStore, ImageRecord
from harmony.ramdisk import prepare_runtime_ramdisk
from gui.image_library import validate_image_files


ACTIVE_DOWNLOAD_STATES = {"Queued", "Downloading", "Verifying", "Extracting", "Preparing", "Cancelling"}
CHUNK_SIZE = 1024 * 1024
RUNTIME_RESERVE_BYTES = 128 * 1024 * 1024


class TransferStopped(Exception):
    pass


class ImageDownloader:
    def __init__(self, root: Path, store: GuiStore):
        self.root = root
        self.store = store
        self.lock = threading.Lock()
        self.transfers: dict[str, tuple[threading.Event, threading.Event]] = {}
        for record in store.downloads():
            if record.catalog_id and record.status in ACTIVE_DOWNLOAD_STATES:
                record.status = 'Paused'
                record.speed = 0.0
                self.store.upsert_download(record)

    def control(self, identifier: str, cancel: bool = False) -> None:
        with self.lock:
            transfer = self.transfers.get(identifier)
            if transfer:
                transfer[1 if cancel else 0].set()

    def pause_all(self) -> None:
        with self.lock:
            for pause, _cancel in self.transfers.values():
                pause.set()

    def cancel(self, identifier: str, callback: Callable[[DownloadRecord], None]) -> None:
        cleanup_pending = False
        with self.lock:
            record = next((entry for entry in self.store.downloads() if entry.id == identifier), None)
            if record is None or record.status in {'Complete', 'Cancelled', 'Cancelling'}:
                return
            safe_name(record.catalog_id)
            if record.id != f'image-{record.catalog_id}':
                raise ValueError('This record is not a catalog image download')
            transfer = self.transfers.get(identifier)
            record.status = 'Cancelling'
            record.error = ''
            record.speed = 0.0
            self.store.upsert_download(record)
            if transfer:
                transfer[1].set()
            else:
                pause, cancel = threading.Event(), threading.Event()
                cancel.set()
                self.transfers[identifier] = pause, cancel
                cleanup_pending = True
        # Notify before the worker can mutate the shared record to a terminal state.
        try:
            callback(record)
        finally:
            if cleanup_pending:
                try:
                    threading.Thread(target=self._cancel_pending, args=(record, callback), daemon=True,
                                     name=f'cancel-{record.catalog_id}').start()
                except Exception:
                    with self.lock:
                        self.transfers.pop(identifier, None)
                        record.status = 'Failed'
                        record.error = 'Could not start download cleanup'
                        self.store.upsert_download(record)
                    raise

    def remove(self, identifier: str) -> None:
        with self.lock:
            if identifier in self.transfers:
                raise ValueError('Wait for the download to finish cancelling before removing it')
            record = next((entry for entry in self.store.downloads() if entry.id == identifier), None)
            if record is None:
                return
            if record.status not in {'Cancelled', 'Complete'}:
                raise ValueError('Cancel the download before removing it')
            self.store.remove_download(identifier)

    def _remove_download_cache(self, record: DownloadRecord) -> None:
        name = f'.{safe_name(record.catalog_id)}-parts'
        if record.cache_directory:
            cache = Path(record.cache_directory)
            if cache.name != name or not cache.is_absolute():
                raise ValueError('Invalid download cache directory')
        else:
            directory = Path(str(self.store.settings()['downloads_directory'])).expanduser()
            cache = (directory if directory.is_absolute() else self.root / directory) / name
        if cache.is_symlink():
            cache.unlink()
        elif cache.exists():
            shutil.rmtree(cache)
        destination = Path(record.destination)
        if destination.name != record.catalog_id:
            raise ValueError('Invalid image destination for download cleanup')
        staging = destination.with_name(f'.{record.catalog_id}-extracting')
        if staging.is_symlink():
            staging.unlink()
        elif staging.exists():
            shutil.rmtree(staging)

    @staticmethod
    def _mark_cancelled(record: DownloadRecord) -> None:
        record.status = 'Cancelled'
        record.error = ''
        record.speed = 0.0
        record.progress = 0.0
        record.downloaded = 0

    def _finish_cancellation(self, record: DownloadRecord) -> None:
        try:
            self._remove_download_cache(record)
            self._mark_cancelled(record)
            self.store.add_activity('info', 'Download cancelled', record.name)
        except (OSError, ValueError) as error:
            record.status = 'Failed'
            record.error = f'Could not remove partial download: {error}'

    def _cancel_pending(self, record: DownloadRecord, callback: Callable[[DownloadRecord], None]) -> None:
        try:
            self._finish_cancellation(record)
        finally:
            self._finish_transfer(record, callback)

    def _finish_transfer(self, record: DownloadRecord, callback: Callable[[DownloadRecord], None]) -> None:
        with self.lock:
            try:
                self.store.upsert_download(record)
            except OSError as error:
                logging.getLogger(__name__).warning("Could not save download status: %s", error)
            finally:
                self.transfers.pop(record.id, None)
        callback(record)

    def start(self, image: CatalogImage, callback: Callable[[DownloadRecord], None]) -> DownloadRecord:
        # Resolve the identifier again so callers cannot supply an arbitrary URL.
        image = next((entry for entry in load_catalog(self.root) if entry.identifier == image.identifier), None)
        if image is None or not image.available:
            raise ValueError("This image is not available in downloads.json")
        identifier = f"image-{image.identifier}"
        settings = self.store.settings()
        library = Path(str(settings["images_directory"])).expanduser()
        downloads = Path(str(settings["downloads_directory"])).expanduser()
        library = library if library.is_absolute() else self.root / library
        downloads = downloads if downloads.is_absolute() else self.root / downloads
        record = DownloadRecord(
            id=identifier, name=f"{image.version} ({image.architecture})", url=image.parts[0].url,
            destination=str(library / image.identifier), total=image.size,
            catalog_id=image.identifier, created_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            cache_directory=str((downloads / f'.{image.identifier}-parts').absolute()),
        )
        with self.lock:
            if identifier in self.transfers:
                raise ValueError("This image already has an active download")
            previous = next((entry for entry in self.store.downloads() if entry.id == identifier), None)
            if previous is not None and previous.status in {'Paused', 'Failed'}:
                if previous.cache_directory:
                    cache = Path(previous.cache_directory)
                    if not cache.is_absolute() or cache.name != f'.{image.identifier}-parts':
                        raise ValueError('Invalid download cache directory')
                    if cache.is_dir():
                        downloads = cache.parent
                        record.cache_directory = str(cache)
                if previous.created_at:
                    record.created_at = previous.created_at
            pause, cancel = threading.Event(), threading.Event()
            self.transfers[identifier] = pause, cancel
        try:
            self.store.upsert_download(record)
            threading.Thread(target=self._worker, args=(image, record, downloads, callback, pause, cancel), daemon=True,
                             name=f"download-{image.identifier}").start()
        except Exception:
            with self.lock:
                self.transfers.pop(identifier, None)
            raise
        return record

    def _worker(self, image, record, downloads, callback, pause, cancel):
        cache = downloads / f".{image.identifier}-parts"
        destination = Path(record.destination)
        staging = destination.with_name(f".{image.identifier}-extracting")
        last_update = 0.0
        started = time.monotonic()
        received = 0
        published = False
        registered = False

        def checkpoint():
            if pause.is_set() or cancel.is_set():
                raise TransferStopped()

        def update(force=False):
            nonlocal last_update
            checkpoint()
            now = time.monotonic()
            if force or now - last_update >= 0.2:
                record.progress = record.downloaded / record.total if record.total else 0.0
                record.speed = received / max(now - started, 0.001) if record.status == "Downloading" else 0.0
                self.store.upsert_download(record)
                callback(record)
                last_update = now

        def digest_file(path):
            digest = hashlib.sha256()
            with path.open('rb') as stream:
                while chunk := stream.read(CHUNK_SIZE):
                    checkpoint()
                    digest.update(chunk)
            return digest.hexdigest()

        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            cache.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                raise ValueError("The image destination already exists; remove or import it before downloading again")
            # Rebuild assembly/extraction, but retain verified parts and resumable bytes.
            archive = cache / image.package_name
            archive.unlink(missing_ok=True)
            if staging.exists():
                shutil.rmtree(staging)
            verified_parts = set()
            cached_bytes = 0
            record.status = 'Verifying'
            update(True)
            for part in image.parts:
                checkpoint()
                target = cache / part.name
                partial = target.with_name(target.name + '.partial')
                retained = None
                if target.is_file():
                    if target.stat().st_size == part.size and digest_file(target) == part.sha256:
                        verified_parts.add(part.order)
                        retained = target
                        partial.unlink(missing_ok=True)
                    else:
                        target.unlink()
                if retained is None and partial.is_file():
                    if partial.stat().st_size <= part.size:
                        retained = partial
                    else:
                        partial.unlink()
                if retained is not None:
                    info = retained.stat()
                    allocated = getattr(info, 'st_blocks', (info.st_size + 511) // 512) * 512
                    cached_bytes += min(info.st_size, allocated)
            download_required = image.size * 2 - cached_bytes
            runtime_reserve = RUNTIME_RESERVE_BYTES if image.boot_supported and image.architecture == 'x86_64' and image.api == 18 else 0
            image_required = image.unpacked_size + runtime_reserve
            required = download_required + image_required
            if cache.stat().st_dev == destination.parent.stat().st_dev:
                if shutil.disk_usage(cache).free < required:
                    raise OSError("Not enough free space to download, verify and extract this image")
            elif (shutil.disk_usage(cache).free < download_required or
                  shutil.disk_usage(destination.parent).free < image_required):
                raise OSError("Not enough free space on the download or image volume")
            source = ReleaseSource()
            for part in image.parts:
                checkpoint()
                record.status = "Verifying"
                update(True)
                target = cache / part.name
                if part.order in verified_parts:
                    record.downloaded += part.size
                    update(True)
                    continue
                partial = target.with_name(target.name + '.partial')
                offset = partial.stat().st_size if partial.is_file() else 0
                if offset > part.size:
                    partial.unlink()
                    offset = 0
                record.status = "Downloading"
                if offset < part.size:
                    with source.open(image, part, offset) as response:
                        status = response.status
                        if status == 206:
                            content_range = response.headers.get('Content-Range', '')
                            if content_range != f'bytes {offset}-{part.size - 1}/{part.size}':
                                raise ValueError("Invalid Content-Range while resuming image download")
                        elif status == 200:
                            offset = 0
                        else:
                            raise OSError(f"Unexpected download response: HTTP {status}")
                        record.downloaded += offset
                        update(True)
                        count = offset
                        with partial.open('ab' if offset else 'wb') as output:
                            while chunk := response.read(CHUNK_SIZE):
                                checkpoint()
                                if count + len(chunk) > part.size:
                                    raise ValueError(f"Part exceeds its expected size: {part.name}")
                                output.write(chunk)
                                count += len(chunk)
                                received += len(chunk)
                                record.downloaded += len(chunk)
                                update()
                    if count != part.size:
                        raise OSError(f"Incomplete download: {part.name}")
                else:
                    record.downloaded += offset
                record.status = "Verifying"
                update(True)
                if digest_file(partial) != part.sha256:
                    partial.unlink()
                    raise ValueError(f"SHA-256 mismatch: {part.name}")
                partial.replace(target)
            archive = cache / image.package_name
            record.status = "Verifying"
            update(True)
            digest = hashlib.sha256()
            with archive.open('wb') as output:
                for part in image.parts:
                    with (cache / part.name).open('rb') as stream:
                        while chunk := stream.read(CHUNK_SIZE):
                            checkpoint()
                            digest.update(chunk)
                            output.write(chunk)
            if archive.stat().st_size != image.size or digest.hexdigest() != image.sha256:
                raise ValueError("Assembled archive does not match downloads.json")
            record.status = "Extracting"
            update(True)
            if staging.exists():
                shutil.rmtree(staging)
            staging.mkdir()
            self.extract(archive, staging, image, checkpoint)
            runtime_name = 'ramdisk-runtime.img'
            ready = image.boot_supported and image.architecture == 'x86_64' and image.api == 18
            if ready:
                record.status = 'Preparing'
                update(True)
                prepare_runtime_ramdisk(staging / image.layout['source_ramdisk'], staging / image.layout['system'],
                                        staging / runtime_name, checkpoint)
            installed = {key: str(destination / value) for key, value in image.layout.items()}
            image_record = ImageRecord(
                id=image.identifier, name=image.name, version=image.version, api=image.api,
                architecture=image.architecture, directory=str(destination),
                runtime_ramdisk=str(destination / runtime_name) if ready else "",
                boot_supported=ready, **installed,
                installed_at=datetime.now().astimezone().isoformat(timespec='seconds'),
            )
            # Cancellation and publication share this lock: an accepted cancel wins,
            # otherwise callers observe Complete after registration finishes.
            with self.lock:
                checkpoint()
                staging.rename(destination)
                published = True
                self.store.upsert_image(image_record)
                registered = True
                record.status = "Complete"
                record.progress = 1.0
                try:
                    self.store.upsert_download(record)
                except OSError as error:
                    logging.getLogger(__name__).warning("Could not save completed download: %s", error)
            try:
                self.store.add_activity('success', 'Image downloaded and verified', record.name)
            except (OSError, ValueError):
                logging.getLogger(__name__).warning('Image installed but activity history could not be saved')
            shutil.rmtree(cache, ignore_errors=True)
        except TransferStopped:
            record.status = 'Cancelled' if cancel.is_set() else 'Paused'
            if cancel.is_set():
                self._finish_cancellation(record)
        except Exception as error:
            if cancel.is_set():
                self._finish_cancellation(record)
            else:
                record.status = 'Failed'
                record.error = str(error)
                self.store.add_activity('error', 'Image download failed', f'{record.name}: {error}')
        finally:
            if published and not registered:
                shutil.rmtree(destination, ignore_errors=True)
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            record.speed = 0.0
            self._finish_transfer(record, callback)

    def prepare_installed(self, identifier: str, callback: Callable[[bool, str], None]) -> None:
        catalog = next((entry for entry in load_catalog(self.root) if entry.identifier == identifier), None)
        if catalog is None or not catalog.boot_supported or catalog.architecture != 'x86_64' or catalog.api != 18:
            raise ValueError('This image has no supported runtime preparation')
        image = next((entry for entry in self.store.images() if entry.id == identifier), None)
        if image is None:
            raise ValueError('Installed image was not found')
        validate_image_files(replace(image, runtime_ramdisk=''))
        key = f'image-{identifier}'
        with self.lock:
            if key in self.transfers:
                raise ValueError('This image already has an active operation')
            pause, cancel = threading.Event(), threading.Event()
            self.transfers[key] = pause, cancel

        def worker():
            success, message = False, ''
            try:
                def checkpoint():
                    if pause.is_set() or cancel.is_set():
                        raise TransferStopped('Image preparation stopped')
                destination = Path(image.directory) / 'ramdisk-runtime.img'
                prepare_runtime_ramdisk(Path(image.source_ramdisk), Path(image.system), destination, checkpoint)
                checkpoint()
                self.store.upsert_image(replace(image, runtime_ramdisk=str(destination), boot_supported=True))
                success, message = True, f'Prepared {image.version}'
            except Exception as error:
                message = str(error)
            finally:
                with self.lock:
                    self.transfers.pop(key, None)
            callback(success, message)

        try:
            threading.Thread(target=worker, name=f'prepare-{identifier}', daemon=True).start()
        except Exception:
            with self.lock:
                self.transfers.pop(key, None)
            raise

    @staticmethod
    def extract(archive, staging, image, checkpoint):
        with zipfile.ZipFile(archive) as package:
            members = package.infolist()
            names = set()
            total = 0
            for member in members:
                name = relative_path(member.filename)
                mode = member.external_attr >> 16
                if stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}):
                    raise ValueError("Package contains a link or special file")
                canonical = name.casefold()
                if canonical in names or member.flag_bits & 1:
                    raise ValueError("Package contains duplicate paths or encrypted files")
                names.add(canonical)
                total += member.file_size
            if total != image.unpacked_size:
                raise ValueError("Unpacked package size does not match downloads.json")
            actual_names = {relative_path(m.filename) for m in members if not m.is_dir()}
            if not set(image.layout.values()).issubset(actual_names):
                raise ValueError("Package is missing required images from downloads.json")
            for member in members:
                checkpoint()
                target = staging / relative_path(member.filename)
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with package.open(member) as source, target.open('xb') as output:
                        while chunk := source.read(CHUNK_SIZE):
                            checkpoint()
                            output.write(chunk)
