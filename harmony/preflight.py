from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from harmony.config import load_device_images
from harmony.device import DeviceImages, MachineOptions
from harmony.host import default_machine_options
from harmony.paths import ProjectPaths
from harmony.runtime import (

    RuntimePreparationError,
    build_qemu_environment,
    load_active_runtime_state,
    require_hdc_binary,
    require_hdc_port_available,
    require_qemu_binary,

)


@dataclass(frozen=True, slots=True)
class RuntimeRequirements:
    """Reúne os arquivos e recursos selecionados antes de iniciar o QEMU."""

    images: DeviceImages
    options: MachineOptions
    qemu_binary: Path
    hdc_binary: Path
    hdc_port: int


def check_runtime_requirements(paths: ProjectPaths, config_path: Path, hdc_port: int,) -> RuntimeRequirements:
    """Valida o host e o dispositivo sem iniciar ou modificar a máquina virtual."""

    images = load_device_images(config_path)
    qemu_binary = require_qemu_binary(paths)
    hdc_binary = require_hdc_binary(paths)

    if load_active_runtime_state(paths) is not None:

        raise RuntimePreparationError("[X] HarmonyOS is already running")

    require_hdc_port_available(hdc_port)
    build_qemu_environment()
    options = default_machine_options()

    return RuntimeRequirements(

        images=images,
        options=options,
        qemu_binary=qemu_binary,
        hdc_binary=hdc_binary,
        hdc_port=hdc_port,

    )
