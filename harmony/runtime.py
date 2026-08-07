from __future__ import annotations

from harmony.paths import ProjectPaths


def prepare_runtime(paths: ProjectPaths) -> None:
    """
    Cria somente os diretórios destinados aos arquivos locais da execução.
    As imagens permanecem nos caminhos externos informados pelo usuário.
    """

    for directory in (paths.state_file.parent, paths.serial_log.parent):

        directory.mkdir(parents=True, exist_ok=True)
