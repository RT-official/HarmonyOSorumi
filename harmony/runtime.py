from __future__ import annotations

import ctypes
import os
from pathlib import Path

from harmony.paths import ProjectPaths


class RuntimePreparationError(RuntimeError):
    """Indica que os arquivos locais ainda não permitem iniciar o guest."""


def windows_process_is_running(pid: int) -> bool:
    """Consulta o estado do processo sem solicitar permissão para encerrá-lo."""

    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

    handle = kernel32.OpenProcess(0x1000, False, pid)

    if not handle:

        return False

    try:

        exit_code = wintypes.DWORD()

        return bool(

            kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            and exit_code.value == 259

        )

    finally:

        kernel32.CloseHandle(handle)


def process_is_running(pid: int) -> bool:

    if pid <= 0:

        return False

    if os.name == "nt":

        return windows_process_is_running(pid)

    try:

        os.kill(pid, 0)

    except ProcessLookupError:

        return False

    except PermissionError:

        return True

    return True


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
