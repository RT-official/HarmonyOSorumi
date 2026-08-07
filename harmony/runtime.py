from __future__ import annotations

import ctypes
import os
from pathlib import Path

from harmony.paths import ProjectPaths
from harmony.state import RuntimeState, load_runtime_state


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


def windows_process_path(pid: int) -> Path | None:
    """Obtém o executável associado ao PID sem depender de ferramentas externas."""

    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

    handle = kernel32.OpenProcess(0x1000, False, pid)

    if not handle:

        return None

    try:

        buffer = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buffer))

        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):

            return None

        return Path(buffer.value)

    finally:

        kernel32.CloseHandle(handle)


def process_matches_binary(pid: int, binary: Path) -> bool:

    if not process_is_running(pid):

        return False

    if os.name == "nt":

        process_path = windows_process_path(pid)

        if process_path is None:

            return False

        return str(process_path.resolve()).casefold() == str(binary.resolve()).casefold()

    try:

        process_path = Path(f"/proc/{pid}/exe").resolve(strict=True)

    except OSError:

        return False

    return process_path == binary.resolve()


def load_active_runtime_state(paths: ProjectPaths) -> RuntimeState | None:
    """
    Retorna somente estados cujo PID ainda pertence ao QEMU do projeto.
    Um estado válido, porém antigo, é removido para liberar o próximo boot.
    """

    state = load_runtime_state(paths.state_file)

    if state is None:

        return None

    if process_matches_binary(state.pid, paths.qemu_binary):

        return state

    paths.state_file.unlink(missing_ok=True)

    return None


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
