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

HDC_HOST = "127.0.0.1"
HDC_HOST_PORT = 8711
HDC_GUEST_PORT = 5555
QMP_HOST = "127.0.0.1"
QMP_PORT_OFFSET = 1000

def qmp_port_for_hdc(hdc_port: int) -> int:
    """
    Deriva uma porta estável para o QMP a partir da porta reservada ao HDC.
    O deslocamento mantém os dois serviços separados sem adicionar outra
    opção obrigatória à configuração de cada instância.
    """

    if not 1 <= hdc_port <= 65535:

        raise ValueError(f"[X] invalid HDC host port: {hdc_port}")

    if hdc_port <= 65535 - QMP_PORT_OFFSET:

        return hdc_port + QMP_PORT_OFFSET

    return hdc_port - QMP_PORT_OFFSET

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


def build_qmp_arguments(qmp_port: int) -> list[str]:
    """
    Expõe o QEMU Machine Protocol somente no loopback do host.
    Este canal permite inspecionar o estado interno do QEMU sem reativar o
    monitor interativo que permanece desabilitado na janela do emulador.
    """

    if not 1 <= qmp_port <= 65535:

        raise ValueError(f"[X] invalid QMP host port: {qmp_port}")

    return [

        "-qmp",
        f"tcp:{QMP_HOST}:{qmp_port},server=on,wait=off",

    ]


def build_network_arguments(hdc_port: int = HDC_HOST_PORT) -> list[str]:
    """
    Conecta o adaptador esperado pelo guest ao backend de rede do usuário.
    Esta topologia não depende de TAP, bridge ou privilégios administrativos
    no Linux e no Windows. O HDC permanece acessível somente pelo loopback do
    host e alcança a porta 5555 observada no guest oficial.
    """

    if not 1 <= hdc_port <= 65535:

        raise ValueError(f"[X] invalid HDC host port: {hdc_port}")

    return [

        "-netdev",
        f"user,id=net0,hostfwd=tcp:{HDC_HOST}:{hdc_port}-:{HDC_GUEST_PORT}",
        "-device",
        "e1000,netdev=net0",

    ]


def build_qemu_command(
    qemu_binary: Path,
    images: DeviceImages,
    options: MachineOptions,
    serial_log: Path,
    hdc_port: int = HDC_HOST_PORT,
    qmp_port: int | None = None,
) -> list[str]:
    """
    Reúne as partes do comando sem iniciar processos ou alterar o filesystem.
    Esta separação permite inspecionar a invocação completa antes do boot.
    """

    return [

        str(qemu_binary),
        *build_machine_arguments(images, options),
        *build_display_arguments(),
        *build_serial_arguments(serial_log),
        *build_qmp_arguments(qmp_port if qmp_port is not None else qmp_port_for_hdc(hdc_port)),
        *build_network_arguments(hdc_port),
        *build_disk_arguments(images),

    ]
