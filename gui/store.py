from __future__ import annotations

import json
import os
import platform
import re
import tempfile
import threading
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar


T = TypeVar("T")


def current_time() -> str:
    """Retorna um horário que pode ser preservado sem perder o fuso do host."""

    return datetime.now().astimezone().isoformat(timespec="seconds")


def instance_identifier(name: str) -> str:
    """Transforma o nome visível em um identificador apropriado para os arquivos locais."""

    identifier = re.sub(r"[^a-zA-Z0-9_-]+", "-", name.strip()).strip("-").lower()

    return identifier or "harmony-device"


@dataclass(slots=True)
class InstanceRecord:
    """Descreve uma instância sem incorporar as imagens do sistema ao projeto."""

    id: str
    name: str
    config: str
    version: str = "HarmonyOS NEXT"
    architecture: str = "x86_64"
    resolution: str = "456x976"
    cpus: int = 4
    memory_mib: int = 4096
    accelerator: str = "Auto"
    disk_size: str = "Auto"
    hdc_port: int = 8711
    created_at: str = ""
    last_run: str = ""


@dataclass(slots=True)
class ActivityRecord:
    """Mantém uma operação apresentada no histórico do gerenciador."""

    timestamp: str
    level: str
    title: str
    detail: str
    instance_id: str = ""


@dataclass(slots=True)
class DownloadRecord:
    """Mantém o progresso necessário para reconstruir a tela de downloads."""

    id: str
    name: str
    url: str
    destination: str
    status: str = "Queued"
    progress: float = 0.0
    downloaded: int = 0
    total: int = 0
    error: str = ""
    created_at: str = ""
    catalog_id: str = ""
    speed: float = 0.0
    cache_directory: str = ""


@dataclass(slots=True)
class ImageRecord:
    """Relaciona uma imagem instalada aos arquivos raw compartilhados."""

    id: str
    name: str
    version: str
    api: int
    architecture: str
    directory: str
    kernel: str
    source_ramdisk: str
    runtime_ramdisk: str
    system: str
    vendor: str
    sys_prod: str
    userdata: str
    installed_at: str = ""
    boot_supported: bool = True


DEFAULT_SETTINGS: dict[str, Any] = {

    "appearance": "System",
    "instances_directory": "runtime/gui/instances",
    "images_directory": "runtime/gui/images",
    "downloads_directory": str(Path.home() / "Downloads" / "HarmonyOS"),
    "default_cpus": 4,
    "default_memory_mib": 4096,
    "default_accelerator": "Auto",
    "default_hdc_port": 8711,
    "confirm_disk_deletion": True,
    "auto_refresh_seconds": 2,

}


class GuiStore:
    """Centraliza os arquivos locais usados pela interface gráfica."""

    def __init__(self, root: Path,) -> None:

        self.root = root.resolve()
        self.data_directory = self.root / "runtime" / "gui"
        self.data_directory.mkdir(parents=True, exist_ok=True)

        self.instances_path = self.data_directory / "instances.json"
        self.activity_path = self.data_directory / "activity.json"
        self.downloads_path = self.data_directory / "downloads.json"
        self.images_path = self.data_directory / "images.json"
        self.settings_path = self.data_directory / "settings.json"
        self._records_lock = threading.RLock()

        self._import_existing_configuration()

    def _read(self, path: Path, default: T,) -> T:

        if not path.is_file():

            return default

        try:

            return json.loads(path.read_text(encoding="utf-8"))

        except (OSError, json.JSONDecodeError):

            return default

    def _write(self, path: Path, content: Any,) -> None:
        """Publica o JSON somente depois que todo o conteúdo foi gravado."""

        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(

            prefix=f".{path.name}.",
            dir=path.parent,

        )
        temporary = Path(temporary_name)

        try:

            with os.fdopen(descriptor, "w", encoding="utf-8") as output:

                json.dump(content, output, indent=2)
                output.write("\n")

            temporary.replace(path)

        except Exception:

            temporary.unlink(missing_ok=True)

            raise

    @staticmethod
    def _records(values: Any, record_type: type[T],) -> list[T]:
        """Ignora registros inválidos e campos criados por versões mais recentes."""

        if not isinstance(values, list):

            return []

        allowed_fields = {field.name for field in fields(record_type)}
        records: list[T] = []

        for value in values:

            if not isinstance(value, dict):

                continue

            try:

                records.append(

                    record_type(

                        **{

                            key: item
                            for key, item in value.items()
                            if key in allowed_fields

                        }

                    )

                )

            except TypeError:

                continue

        return records

    def _import_existing_configuration(self,) -> None:
        """Expõe um device.json existente como a primeira instância da GUI."""

        if self.instances_path.exists():

            return

        config_path = self.root / "device.json"
        records: list[dict[str, Any]] = []

        if config_path.is_file():

            records.append(

                asdict(

                    InstanceRecord(

                        id="harmonyos-next-device",
                        name="HarmonyOS NEXT Device",
                        config=str(config_path),
                        created_at=current_time(),

                    )

                )

            )

        self._write(self.instances_path, records)

    def instances(self,) -> list[InstanceRecord]:

        return self._records(self._read(self.instances_path, []), InstanceRecord)

    def save_instances(self, records: list[InstanceRecord],) -> None:

        self._write(self.instances_path, [asdict(record) for record in records])

    def upsert_instance(self, record: InstanceRecord,) -> InstanceRecord:

        with self._records_lock:
            records = self.instances()

            for index, current in enumerate(records):

                if current.id != record.id:

                    continue

                records[index] = record

                break

            else:

                if not record.created_at:

                    record.created_at = current_time()

                records.append(record)

            self.save_instances(records)

            return record

    def create_instance(self, name: str, config: Path, **metadata: Any,) -> InstanceRecord:

        with self._records_lock:
            base_identifier = instance_identifier(name)
            identifiers = {record.id for record in self.instances()}
            identifier = base_identifier
            suffix = 2

            while identifier in identifiers:

                identifier = f"{base_identifier}-{suffix}"
                suffix += 1

            record = InstanceRecord(

                id=identifier,
                name=name.strip() or "HarmonyOS Device",
                config=str(config.expanduser().resolve()),
                created_at=current_time(),
                **metadata,

            )

            return self.upsert_instance(record)

    def delete_instance(self, identifier: str,) -> InstanceRecord | None:

        with self._records_lock:
            records = self.instances()
            removed = next((record for record in records if record.id == identifier), None)

            if removed is not None:

                self.save_instances([record for record in records if record.id != identifier])

            return removed

    def mark_started(self, identifier: str,) -> None:

        with self._records_lock:
            records = self.instances()

            for record in records:

                if record.id == identifier:

                    record.last_run = current_time()

                    break

            self.save_instances(records)

    def activities(self, limit: int | None = None,) -> list[ActivityRecord]:

        records = self._records(self._read(self.activity_path, []), ActivityRecord)

        return records[:limit] if limit is not None else records

    def add_activity(

        self,
        level: str,
        title: str,
        detail: str,
        instance_id: str = "",

    ) -> None:

        with self._records_lock:

            records = self.activities()
            records.insert(

                0,
                ActivityRecord(current_time(), level, title, detail, instance_id),

            )

            self._write(self.activity_path, [asdict(record) for record in records[:500]])

    def clear_activity(self,) -> None:

        with self._records_lock:

            self._write(self.activity_path, [])

    def downloads(self,) -> list[DownloadRecord]:

        records = self._records(self._read(self.downloads_path, []), DownloadRecord)
        if any(record.status in {"Preparing", "Extracting", "Paused"} for record in records):
            installed = {(image.id, image.directory) for image in self.images()}
            for record in records:
                if (record.status in {"Preparing", "Extracting", "Paused"}
                        and (record.catalog_id, record.destination) in installed):
                    record.status = "Complete"
                    record.progress = 1.0
                    record.downloaded = record.total
                    record.speed = 0.0
                    record.error = ""
        return records

    def images(self,) -> list[ImageRecord]:

        return self._records(self._read(self.images_path, []), ImageRecord)

    def save_images(self, records: list[ImageRecord],) -> None:

        with self._records_lock:

            self._write(self.images_path, [asdict(record) for record in records])

    def upsert_image(self, record: ImageRecord,) -> None:

        with self._records_lock:

            records = self.images()

            for index, current in enumerate(records):

                if current.id == record.id:

                    records[index] = record

                    break

            else:

                records.append(record)

            self.save_images(records)

    def save_downloads(self, records: list[DownloadRecord],) -> None:

        with self._records_lock:

            self._write(self.downloads_path, [asdict(record) for record in records])

    def upsert_download(self, record: DownloadRecord,) -> None:

        with self._records_lock:

            records = self.downloads()

            for index, current in enumerate(records):

                if current.id != record.id:

                    continue

                records[index] = record

                break

            else:

                records.insert(0, record)

            self.save_downloads(records[:200])

    def remove_download(self, identifier: str,) -> None:

        with self._records_lock:

            self.save_downloads([record for record in self.downloads() if record.id != identifier])

    def settings(self,) -> dict[str, Any]:

        content = self._read(self.settings_path, {})
        settings = dict(DEFAULT_SETTINGS)

        if isinstance(content, dict):

            settings.update(content)

        return settings

    def save_settings(self, settings: dict[str, Any],) -> None:

        content = dict(DEFAULT_SETTINGS)
        content.update(settings)

        self._write(self.settings_path, content)

    def diagnostic_data(self,) -> dict[str, str]:

        return {

            "Platform": platform.platform(),
            "Architecture": platform.machine(),
            "Python": platform.python_version(),
            "Project": str(self.root),

        }
