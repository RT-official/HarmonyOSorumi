from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from harmony.device import DeviceImages


def validate_image_files(image: object,) -> dict[str, Path]:

    files = {
        key: Path(str(getattr(image, key)))
        for key in ("kernel", "source_ramdisk", "system", "vendor", "sys_prod", "userdata")
    }
    if getattr(image, "runtime_ramdisk", ""):
        files["runtime_ramdisk"] = Path(str(getattr(image, "runtime_ramdisk")))
    missing = [path.name for path in files.values() if not path.is_file()]

    if missing:

        raise ValueError(f"HarmonyOS package is incomplete: {', '.join(missing)}")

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


def clone_instance_disks(images: DeviceImages, directory: Path, qemu_binary: Path) -> DeviceImages:
    tool = qemu_img_binary(qemu_binary)
    destination = directory / "disks"
    destination.mkdir()
    disks = {}
    for name in ("system", "vendor", "sys_prod", "userdata", "cache"):
        output = destination / f"{name}.img.qcow2"
        result = subprocess.run(
            [str(tool), "convert", "-O", "qcow2", str(getattr(images, name)), str(output)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        if result.returncode:
            raise RuntimeError(result.stdout.strip() or f"Could not clone {name} disk")
        disks[name] = output
    return DeviceImages(kernel=images.kernel, ramdisk=images.ramdisk, **disks)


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
