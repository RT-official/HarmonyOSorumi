from __future__ import annotations

import json
from pathlib import Path

from harmony.device import DeviceImages


def resolve_image_path(config_path: Path, value: str) -> Path:

    path = Path(value).expanduser()

    if not path.is_absolute():
        path = config_path.parent / path

    return path.resolve()


def load_device_images(config_path: Path) -> DeviceImages:
    """Carrega os caminhos sem impor onde as imagens devem ser armazenadas."""

    config_path = config_path.expanduser().resolve()

    with config_path.open(encoding="utf-8") as config_file:
        config = json.load(config_file)

    images = config["images"]

    return DeviceImages(

        kernel=resolve_image_path(config_path, images["kernel"]),
        ramdisk=resolve_image_path(config_path, images["ramdisk"]),
        system=resolve_image_path(config_path, images["system"]),
        vendor=resolve_image_path(config_path, images["vendor"]),
        sys_prod=resolve_image_path(config_path, images["sys_prod"]),
        userdata=resolve_image_path(config_path, images["userdata"]),
        cache=resolve_image_path(config_path, images["cache"]),

    )
