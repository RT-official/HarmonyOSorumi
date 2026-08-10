from __future__ import annotations

import time
from pathlib import Path

from harmony.ext4 import Ext4Image, Ext4ImageError
from harmony.hdc import (

    HdcCommandError,
    arkweb_core_is_ready,
    install_hdc_package,
    receive_hdc_file,

)
from harmony.paths import ProjectPaths


GUEST_ARKWEB_MODULE_PATH = "/system/module_update/ArkWebCore/module.img"
ARKWEB_HAP_IN_MODULE = "/app/com.huawei.hmos.arkwebcore/ArkWebCore.hap"


class ArkWebPreparationError(RuntimeError):
    """Esta classe indica que os artefatos locais do ArkWebCore não puderam ser preparados e faz error handling."""


def temporary_artifact(path: Path,) -> Path:

    return path.with_name(f"{path.name}.part")


def prepare_arkweb_hap(paths: ProjectPaths, binary: Path, port: int, transfer_timeout: float = 300,) -> Path:
    """
    Recebe a imagem de módulo oficial e extrai o HAP necessário no primeiro boot.
    Os arquivos temporários impedem que uma transferência ou extração
    interrompida seja reutilizada como artefato válido na próxima execução.
    """

    module = paths.arkweb_module_image
    hap = paths.arkweb_hap

    if hap.is_file() and hap.stat().st_size > 0:

        return hap

    paths.shared_runtime.mkdir(parents=True, exist_ok=True)

    if not module.is_file() or module.stat().st_size == 0:

        module_part = temporary_artifact(module)
        module_part.unlink(missing_ok=True)

        try:

            receive_hdc_file(

                binary,
                port,
                GUEST_ARKWEB_MODULE_PATH,
                module_part,
                transfer_timeout,

            )

            if not module_part.is_file() or module_part.stat().st_size == 0:

                raise ArkWebPreparationError("[X] HDC produced an empty ArkWeb module image")

            module_part.replace(module)

        except (ArkWebPreparationError, HdcCommandError, OSError) as error:

            module_part.unlink(missing_ok=True)

            if isinstance(error, ArkWebPreparationError):

                raise

            raise ArkWebPreparationError(f"[X] unable to receive the ArkWeb module image: {error}") from error

    hap_part = temporary_artifact(hap)
    hap_part.unlink(missing_ok=True)

    try:

        with Ext4Image(module) as image:

            image.extract(ARKWEB_HAP_IN_MODULE, hap_part)

        if not hap_part.is_file() or hap_part.stat().st_size == 0:

            raise ArkWebPreparationError("[X] the ArkWebCore package extracted from the module is empty")

        hap_part.replace(hap)

    except (ArkWebPreparationError, Ext4ImageError, FileNotFoundError, OSError) as error:

        hap_part.unlink(missing_ok=True)

        if isinstance(error, ArkWebPreparationError):

            raise

        raise ArkWebPreparationError(f"[X] unable to extract ArkWebCore from the module image: {error}") from error

    return hap


def ensure_arkweb_core(paths: ProjectPaths, binary: Path, port: int, transfer_timeout: float = 300, install_timeout: float = 180, verification_timeout: float = 30,) -> bool:
    """
    Instala o ArkWebCore somente quando a biblioteca do engine ainda não existe.
    O retorno indica se esta chamada realizou uma instalação. Após o HDC
    concluir o install, a biblioteca é consultada novamente porque o Bundle
    Manager pode levar alguns segundos para publicar os arquivos do pacote.
    """

    try:

        if arkweb_core_is_ready(binary, port):

            return False

        if verification_timeout <= 0:

            raise ArkWebPreparationError(f"[X] invalid ArkWebCore verification timeout: {verification_timeout}")

        hap = prepare_arkweb_hap(paths, binary, port, transfer_timeout)
        install_hdc_package(binary, port, hap, install_timeout)

    except HdcCommandError as error:

        raise ArkWebPreparationError(f"[X] unable to install ArkWebCore: {error}") from error

    deadline = time.monotonic() + verification_timeout
    last_error: HdcCommandError | None = None

    while time.monotonic() < deadline:

        try:

            if arkweb_core_is_ready(binary, port):

                return True

            last_error = None

        except HdcCommandError as error:

            last_error = error

        time.sleep(min(2, max(0, deadline - time.monotonic())))

    details = f": {last_error}" if last_error is not None else ""

    raise ArkWebPreparationError(f"[X] ArkWebCore was installed but its engine did not become ready{details}")
