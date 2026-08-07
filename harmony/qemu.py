from __future__ import annotations

from pathlib import Path

from harmony.device import DeviceImages, MachineOptions


KERNEL_COMMAND_LINE = (

    "console=ttyS0,115200 init=/init enforcing=0 "
    "initcall_blacklist=express_gps_probe,"
    "express_battery_probe,express_sensor_init,"
    "express_motion_init,express_camera_init,express_mic_init"

)


DISK_ORDER = (

    "system",
    "vendor",
    "sys_prod",
    "userdata",
    "cache",

)


def build_disk_arguments(images: DeviceImages) -> list[str]:
    """
    Preserva a ordem dos discos apresentada ao guest pelo emulador oficial.
    O HarmonyOS descobre estes volumes pelo barramento VirtIO. Alterar os
    índices modifica a associação entre partições durante o boot.
    """

    arguments: list[str] = []

    for index, name in enumerate(DISK_ORDER):

        path = getattr(images, name)
        node = f"disk{index}"

        arguments.extend(

            [

                "-drive",
                f"if=none,id={node},file={path},format=qcow2",
                "-device",
                f"virtio-blk-pci,drive={node}",

            ]

        )

    return arguments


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


def build_display_arguments() -> list[str]:
    """
    Entrega a saída gráfica exclusivamente ao dispositivo Teleport.
    O SDL fornece a janela nativa nos dois hosts e o OpenGL mantém o caminho
    de scanout usado pelo compositor do HarmonyOS.
    """

    return [

        "-display",
        "sdl,gl=on",
        "-monitor",
        "none",
        "-no-reboot",
        "-vga",
        "none",
        "-device",
        "teleport",

    ]


def build_serial_arguments(log_path: Path) -> list[str]:
    """
    Redireciona o console serial do kernel para um arquivo controlado pelo
    runtime sem ocupar a entrada e a saída do terminal do usuário.
    """

    return [

        "-serial",
        f"file:{log_path}",

    ]


def build_network_arguments() -> list[str]:
    """
    Conecta o adaptador esperado pelo guest ao backend de rede do usuário.
    Esta topologia não depende de TAP, bridge ou privilégios administrativos
    no Linux e no Windows.
    """

    return [

        "-netdev",
        "user,id=net0",
        "-device",
        "e1000,netdev=net0",

    ]
