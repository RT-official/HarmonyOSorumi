from __future__ import annotations

from harmony.device import DeviceImages, MachineOptions


KERNEL_COMMAND_LINE = (

    "console=ttyS0,115200 init=/init enforcing=0 "
    "initcall_blacklist=express_gps_probe,"
    "express_battery_probe,express_sensor_init,"
    "express_motion_init,express_camera_init,express_mic_init"

)


def build_machine_arguments(images: DeviceImages, options: MachineOptions,) -> list[str]:
    """
    Monta somente os argumentos que definem a virtual machine do Harmony OS e seu primeiro estágio.

    A linha de boot preserva o console serial e desativa algumas features de log do Express(Protocolo da comunicação Huawei com emulador e o Harmony OS) ausentes no dispositivo reproduzido a partir do emulador oficial da própria Huawi.
    """

    return [

        "-machine",
        f"pc,accel={options.accelerator}",
        "-cpu",
        options.cpu,
        "-smp",
        str(options.cpus),
        "-m",
        str(options.memory_mib),
        "-kernel",
        str(images.kernel),
        "-initrd",
        str(images.ramdisk),
        "-append",
        KERNEL_COMMAND_LINE,

    ]
