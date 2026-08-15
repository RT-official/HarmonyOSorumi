from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from harmony.device import DeviceImages


IMAGE_NAMES = (

    "kernel",
    "ramdisk",
    "system",
    "vendor",
    "sys_prod",
    "userdata",
    "cache",

)

class DeviceConfigError(ValueError):
    """Classe de error que vai indica que a configuração não descreve um dispositivo utilizável."""


def resolve_image_path(config_path: Path, value: str) -> Path:

    path = Path(value).expanduser()

    if not path.is_absolute():
        path = config_path.parent / path

    return path.resolve()


def read_image_values(config: object) -> Mapping[str, str]:

    if not isinstance(config, Mapping):
        raise DeviceConfigError("[X] device configuration must be a JSON object")

    images = config.get("images")

    if not isinstance(images, Mapping):
        raise DeviceConfigError("[X] device configuration must contain an images object")

    missing = [name for name in IMAGE_NAMES if name not in images]

    if missing:
        raise DeviceConfigError(f"[X] missing image paths: {', '.join(missing)}")

    invalid = [
        name
        for name in IMAGE_NAMES
        if not isinstance(images[name], str) or not images[name].strip()
    ]

    if invalid:
        raise DeviceConfigError(f"[X] invalid image paths: {', '.join(invalid)}")

    return images


def validate_device_images(images: DeviceImages) -> None:

    missing = [
        f"{name}: {getattr(images, name)}"
        for name in IMAGE_NAMES
        if not getattr(images, name).is_file()
    ]

    if missing:
        details = "\n".join(f"- {item}" for item in missing)

        raise DeviceConfigError(f"[X] device image files were not found:\n{details}")


def write_device_config(config_path: Path, images: DeviceImages, overwrite: bool = False,) -> Path:
    """Grava uma configuração local somente depois de validar todas as imagens."""

    config_path = config_path.expanduser().resolve()
    validate_device_images(images)

    if config_path.exists() and not overwrite:

        raise DeviceConfigError(f"[X] device configuration already exists: {config_path}")

    config = {

        "images": {

            name: str(getattr(images, name).expanduser().resolve())
            for name in IMAGE_NAMES

        }

    }
    temporary = config_path.with_suffix(config_path.suffix + ".tmp")

    try:

        config_path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(

            json.dumps(config, indent=2) + "\n",
            encoding="utf-8",

        )
        temporary.replace(config_path)

    except OSError as error:

        temporary.unlink(missing_ok=True)

        raise DeviceConfigError(f"[X] unable to write device configuration: {config_path}") from error

    return config_path


def load_device_images(config_path: Path) -> DeviceImages:
    """Carrega os caminhos sem impor onde as imagens devem ser armazenadas."""

    config_path = config_path.expanduser().resolve()

    try:

        with config_path.open(encoding="utf-8") as config_file:
            config = json.load(config_file)

    except OSError as error:
        raise DeviceConfigError(
            f"[X] unable to read device configuration: {config_path}"
        ) from error
    except json.JSONDecodeError as error:
        raise DeviceConfigError(
            f"[X] invalid JSON in device configuration at line {error.lineno}, column {error.colno}"
        ) from error

    images = read_image_values(config)

    device_images = DeviceImages(

        kernel=resolve_image_path(config_path, images["kernel"]),
        ramdisk=resolve_image_path(config_path, images["ramdisk"]),
        system=resolve_image_path(config_path, images["system"]),
        vendor=resolve_image_path(config_path, images["vendor"]),
        sys_prod=resolve_image_path(config_path, images["sys_prod"]),
        userdata=resolve_image_path(config_path, images["userdata"]),
        cache=resolve_image_path(config_path, images["cache"]),

    )

    validate_device_images(device_images)

    return device_images
