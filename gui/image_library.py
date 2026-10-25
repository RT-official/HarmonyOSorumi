from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from harmony.device import DeviceImages


LOCAL_SOURCE_CONFIG = Path("runtime/gui/local-image-source.json")
IMAGE_DIRECTORY_ENVIRONMENT = "HARMONY_LOCAL_IMAGE_DIRECTORY"
RUNTIME_RAMDISK_ENVIRONMENT = "HARMONY_LOCAL_RAMDISK"


@dataclass(frozen=True, slots=True)
class CatalogImage:

    identifier: str
    name: str
    version: str
    api: int
    architecture: str = "x86_64"
    available: bool = False


CATALOG = (

    CatalogImage("harmonyos-5.1.0-18-x86", "Huawei_Phone", "HarmonyOS 5.1.0(18)", 18, available=True),
    CatalogImage("harmonyos-5.0.5-17-x86", "Huawei_Phone", "HarmonyOS 5.0.5(17)", 17),
    CatalogImage("harmonyos-5.0.4-16-x86", "Huawei_Phone", "HarmonyOS 5.0.4(16)", 16),
    CatalogImage("harmonyos-5.0.3-15-x86", "Huawei_Phone", "HarmonyOS 5.0.3(15)", 15),
    CatalogImage("harmonyos-5.0.2-14-x86", "Huawei_Phone", "HarmonyOS 5.0.2(14)", 14),
    CatalogImage("harmonyos-5.0.1-13-x86", "Huawei_Phone", "HarmonyOS 5.0.1(13)", 13),

)


def local_package_paths(root: Path,) -> tuple[Path, Path]:

    configuration = root / LOCAL_SOURCE_CONFIG
    values: dict[str, str] = {}

    if configuration.is_file():

        try:

            content = json.loads(configuration.read_text(encoding="utf-8"))

        except (OSError, json.JSONDecodeError) as error:

            raise ValueError(f"Invalid local image source configuration: {configuration}") from error

        if isinstance(content, dict):

            values = {str(key): str(value) for key, value in content.items() if value}

    image_directory = os.environ.get(IMAGE_DIRECTORY_ENVIRONMENT) or values.get("image_directory")
    runtime_ramdisk = os.environ.get(RUNTIME_RAMDISK_ENVIRONMENT) or values.get("runtime_ramdisk")

    if not image_directory or not runtime_ramdisk:

        raise ValueError(

            f"Configure {configuration} or set {IMAGE_DIRECTORY_ENVIRONMENT} and "
            f"{RUNTIME_RAMDISK_ENVIRONMENT} before installing the local image"

        )

    return Path(image_directory).expanduser(), Path(runtime_ramdisk).expanduser()


def validate_local_package(directory: Path, runtime_ramdisk: Path,) -> dict[str, Path]:

    files = {

        "kernel": directory / "bzImage",
        "source_ramdisk": directory / "ramdisk.img",
        "system": directory / "system.img",
        "vendor": directory / "vendor.img",
        "sys_prod": directory / "sys_prod.img",
        "userdata": directory / "userdata.img",
        "runtime_ramdisk": runtime_ramdisk,

    }
    missing = [path.name for path in files.values() if not path.is_file()]

    if missing:

        raise ValueError(f"Local HarmonyOS package is incomplete: {', '.join(missing)}")

    return files


def qemu_img_binary(qemu_binary: Path,) -> Path:

    executable = "qemu-img.exe" if os.name == "nt" else "qemu-img"
    bundled = qemu_binary.with_name(executable)

    if bundled.is_file():

        return bundled

    system_binary = shutil.which(executable)

    if system_binary:

        return Path(system_binary)

    raise RuntimeError("qemu-img was not found")


def create_instance_disks(

    image: object,
    directory: Path,
    qemu_binary: Path,

) -> DeviceImages:

    destination = directory / "disks"
    destination.mkdir(parents=True, exist_ok=False)
    tool = qemu_img_binary(qemu_binary)
    sources = {

        "system": Path(str(getattr(image, "system"))),
        "vendor": Path(str(getattr(image, "vendor"))),
        "sys_prod": Path(str(getattr(image, "sys_prod"))),
        "userdata": Path(str(getattr(image, "userdata"))),

    }

    try:

        for name, source in sources.items():

            output = destination / f"{name}.img.qcow2"
            subprocess.run(

                [

                    str(tool),
                    "create",
                    "-f",
                    "qcow2",
                    "-F",
                    "raw",
                    "-b",
                    str(source.resolve()),
                    str(output),

                ],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,

            )

        userdata = destination / "userdata.img.qcow2"
        subprocess.run(

            [str(tool), "resize", str(userdata), "6G"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,

        )
        cache = destination / "cache.img.qcow2"
        subprocess.run(

            [str(tool), "create", "-f", "qcow2", str(cache), "66M"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,

        )

    except subprocess.CalledProcessError as error:

        output = (error.stdout or "").strip()

        raise RuntimeError(output or "qemu-img failed to prepare the instance disks") from error

    return DeviceImages(

        kernel=Path(str(getattr(image, "kernel"))),
        ramdisk=Path(str(getattr(image, "runtime_ramdisk"))),
        system=destination / "system.img.qcow2",
        vendor=destination / "vendor.img.qcow2",
        sys_prod=destination / "sys_prod.img.qcow2",
        userdata=userdata,
        cache=cache,

    )
