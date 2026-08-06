from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class DeviceImages:
    """
    Esta classe representa os artefatos fornecidos para uma imagem do HarmonyOS.
    Cada caminho é explícito para não depender da organização interna do SDK
    da Huawei nem de diretórios locais usados durante a pesquisa original e 
    refletir tanto no qcow como nos arquivos .img de imagem do sistema.
    """

    kernel: Path
    ramdisk: Path
    system: Path
    vendor: Path
    sys_prod: Path
    userdata: Path
    cache: Path


@dataclass(frozen=True, slots=True)
class MachineOptions:
    """
    Esta classe descreve os recursos entregues pelo QEMU ao dispositivo.
    O launcher do qemu da huawei usado na pesquisa executa o HarmonyOS com duas CPUs e 4096 MiB
    de memória. O acelerador e o modelo de CPU permanecem explícitos porque
    seus valores corretos dependem do host Linux ou Windows.
    """

    accelerator: str
    cpu: str
    cpus: int = 2
    memory_mib: int = 4096
