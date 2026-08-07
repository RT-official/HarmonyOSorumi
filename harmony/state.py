from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class RuntimeState:
    """
    Mantém somente os dados necessários para reencontrar o QEMU iniciado.
    Caminhos de imagens permanecem na configuração indicada pelo usuário.
    """

    pid: int
    config_path: Path
    hdc_port: int
