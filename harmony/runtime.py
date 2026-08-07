from __future__ import annotations

import os
from pathlib import Path

from harmony.paths import ProjectPaths


class RuntimePreparationError(RuntimeError):
    """Indica que os arquivos locais ainda não permitem iniciar o guest."""


def require_qemu_binary(paths: ProjectPaths) -> Path:

    binary = paths.qemu_binary

    if not binary.is_file():

        raise RuntimePreparationError(f"[X] QEMU binary was not found: {binary}")

    if os.name != "nt" and not os.access(binary, os.X_OK):

        raise RuntimePreparationError(f"[X] QEMU binary is not executable: {binary}")

    return binary


def prepare_runtime(paths: ProjectPaths) -> None:
    """
    Cria somente os diretórios destinados aos arquivos locais da execução.
    As imagens permanecem nos caminhos externos informados pelo usuário.
    """

    for directory in (paths.state_file.parent, paths.serial_log.parent):

        directory.mkdir(parents=True, exist_ok=True)
