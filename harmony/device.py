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
