from __future__ import annotations

import ctypes
import importlib.util
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from harmony.device import DeviceImages, MachineOptions
from harmony.paths import ProjectPaths
from harmony.qemu import HDC_HOST, HDC_HOST_PORT, QMP_HOST, build_qemu_command, qmp_port_for_hdc
from harmony.state import RuntimeState, load_runtime_state, save_runtime_state


class RuntimePreparationError(RuntimeError):
    """Indica que os arquivos locais ainda não permitem iniciar o guest."""

QEMU_STARTUP_CHECK_SECONDS = 1.0
QEMU_STOP_TIMEOUT_SECONDS = 5.0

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


def windows_terminate_process(pid: int) -> bool:
    """Encerra o processo usando somente a permissão PROCESS_TERMINATE."""

    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

    handle = kernel32.OpenProcess(0x0001, False, pid)

    if not handle:

        return False

    try:

        return bool(kernel32.TerminateProcess(handle, 1))

    finally:

        kernel32.CloseHandle(handle)


def terminate_process(pid: int) -> bool:

    if pid <= 0:

        return False

    if os.name == "nt":

        return windows_terminate_process(pid)

    try:

        os.kill(pid, signal.SIGTERM)

    except (ProcessLookupError, PermissionError):

        return False

    return True


def wait_for_process_exit(pid: int, timeout: float = QEMU_STOP_TIMEOUT_SECONDS) -> bool:

    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:

        if not process_is_running(pid):

            return True

        time.sleep(min(0.1, deadline - time.monotonic()))

    return not process_is_running(pid)


def request_windows_qemu_shutdown(pid: int) -> bool:
    """Tenta encerrar o QEMU pelo fluxo normal da janela antes de forçá-lo."""

    from harmony.windows import WindowsInteractionError, close_qemu_window

    try:

        close_qemu_window(pid)

    except (OSError, WindowsInteractionError):

        return False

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


def bootstrap_process_is_running(state: RuntimeState,) -> bool:
    """Confirma que o PID auxiliar ainda pertence ao interpretador do projeto."""

    return (

        state.bootstrap_pid is not None
        and process_matches_binary(state.bootstrap_pid, Path(sys.executable))

    )


def load_active_runtime_state(paths: ProjectPaths) -> RuntimeState | None:
    """
    Retorna somente estados cujo PID ainda pertence ao QEMU do projeto.
    A leitura nao remove estado: outro processo pode estar publicando um boot.
    """

    state = load_runtime_state(paths.state_file)

    if state is None:

        return None

    if process_matches_binary(state.pid, paths.qemu_binary):

        return state

    return None


@contextmanager
def runtime_transition(paths: ProjectPaths):
    """Serialize CLI lifecycle changes for the same runtime directory."""
    lock_path = paths.state_file.with_name("runtime.lock")
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock = lock_path.open("a+b")
    except OSError as error:
        raise RuntimePreparationError(f"[X] unable to open runtime lock: {error}") from error
    with lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimePreparationError(f"[X] unable to acquire runtime lock; another operation may be in progress: {error}") from error
        yield


def require_qemu_binary(paths: ProjectPaths) -> Path:

    binary = paths.qemu_binary

    if not binary.is_file():

        raise RuntimePreparationError(f"[X] QEMU binary was not found: {binary}")

    if os.name != "nt" and not os.access(binary, os.X_OK):

        raise RuntimePreparationError(f"[X] QEMU binary is not executable: {binary}")

    return binary


def require_hdc_binary(paths: ProjectPaths) -> Path:

    binary = paths.hdc_binary

    if not binary.is_file():

        raise RuntimePreparationError(f"[X] HDC client was not found: {binary}")

    if os.name != "nt" and not os.access(binary, os.X_OK):

        raise RuntimePreparationError(f"[X] HDC client is not executable: {binary}")

    return binary


def require_hdc_port_available(port: int) -> None:

    try:

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:

            # O libslirp habilita SO_REUSEADDR nos hosts Unix para aceitar uma
            # porta que ainda possui conexões encerradas em TIME_WAIT. A
            # sondagem deve usar a mesma regra para não rejeitar uma porta que
            # o próprio backend do QEMU conseguiria reutilizar.
            if os.name != "nt":

                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

            probe.bind((HDC_HOST, port))

    except OSError as error:

        raise RuntimePreparationError(f"[X] HDC host port is unavailable: {HDC_HOST}:{port}") from error


def require_qmp_port_available(port: int) -> None:
    """Garante que o endpoint privado do monitor ainda pode ser reservado."""

    try:

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:

            if os.name != "nt":

                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

            probe.bind((QMP_HOST, port))

    except OSError as error:

        raise RuntimePreparationError(f"[X] QMP host port is unavailable: {QMP_HOST}:{port}") from error


def windows_qemu_environment(environment: dict[str, str]) -> dict[str, str]:

    configured_root = environment.get("MSYS2_ROOT")
    candidates = [Path(configured_root)] if configured_root else []
    candidates.extend((Path(r"C:\msys64"), Path(r"C:\tools\msys64")))
    msys2_root: Path | None = None

    for candidate in candidates:

        if all(

            path.is_dir()
            for path in (candidate / "mingw64" / "bin", candidate / "usr" / "bin")

        ):

            msys2_root = candidate
            break

    if msys2_root is None:

        searched = ", ".join(str(candidate) for candidate in candidates)

        raise RuntimePreparationError(f"[X] MSYS2 runtime was not found in: {searched}")

    runtime_paths = (

        msys2_root / "mingw64" / "bin",
        msys2_root / "usr" / "bin",

    )

    environment["PATH"] = os.pathsep.join(

        [*(str(path) for path in runtime_paths), environment.get("PATH", "")]

    )

    return environment


def build_qemu_environment() -> dict[str, str]:

    environment = os.environ.copy()
    root = Path(__file__).resolve().parents[1]
    environment["TELEPORT_BOOT_SPLASH"] = str(
        root / "assets" / "boot" / "splash.bmp"
    )
    environment["KURUMI_WINDOW_ICON"] = str(root / "gui" / "assets" / "harmony-emulator.bmp")

    if os.name == "nt":

        return windows_qemu_environment(environment)

    environment["SDL_VIDEO_X11_WMCLASS"] = "kurumi"
    environment["SDL_VIDEO_WAYLAND_WMCLASS"] = "kurumi"

    # O preview SDL do overlay executa o gesto de desbloqueio no Linux quando
    # esta variável está presente. No Windows, o gesto usa a janela nativa.
    environment["TELEPORT_AUTO_UNLOCK"] = "1"

    return environment


def start_bootstrap_process(paths: ProjectPaths, state: RuntimeState,) -> RuntimeState:
    """Inicia a preparação em segundo plano e persiste o PID do helper."""

    prepare_runtime(paths)

    if state.bootstrap_pid is not None and process_is_running(state.bootstrap_pid):

        raise RuntimePreparationError(f"[X] HarmonyOS bootstrap is already running with PID {state.bootstrap_pid}")

    command = [sys.executable, "-u", "-m", "harmony", "prepare"]
    creation_flags = (

        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        | getattr(subprocess, "DETACHED_PROCESS", 0)

    )

    try:

        with paths.bootstrap_log.open("wb") as bootstrap_log:

            process = subprocess.Popen(

                command,
                cwd=paths.root,
                stdin=subprocess.DEVNULL,
                stdout=bootstrap_log,
                stderr=subprocess.STDOUT,
                creationflags=creation_flags,
                start_new_session=os.name != "nt",
                close_fds=True,

            )

    except OSError as error:

        raise RuntimePreparationError(f"[X] unable to start the HarmonyOS bootstrap: {error}") from error

    updated = replace(state, bootstrap_pid=process.pid)

    try:

        save_runtime_state(paths.state_file, updated)

    except OSError as error:

        process.terminate()

        raise RuntimePreparationError(f"[X] unable to save the HarmonyOS bootstrap state: {error}") from error

    return updated


def wait_for_bootstrap_process(paths: ProjectPaths, state: RuntimeState, timeout: float,) -> RuntimeState:
    """Aguarda o helper atual e remove seu PID sem sobrescrever outro runtime."""

    if timeout <= 0:

        raise RuntimePreparationError(f"[X] invalid bootstrap wait timeout: {timeout}")

    bootstrap_pid = state.bootstrap_pid

    if bootstrap_pid is None:

        return state

    if process_matches_binary(bootstrap_pid, Path(sys.executable)) and not wait_for_process_exit(bootstrap_pid, timeout):

        raise RuntimePreparationError(f"[X] bootstrap process {bootstrap_pid} did not exit in {timeout:g} seconds")

    with runtime_transition(paths):
        current = load_active_runtime_state(paths)
        if current is None or current.pid != state.pid:
            raise RuntimePreparationError("[X] HarmonyOS runtime changed while waiting for bootstrap")
        if current.bootstrap_pid != bootstrap_pid:
            return current
        updated = replace(current, bootstrap_pid=None)
        try:
            save_runtime_state(paths.state_file, updated)
        except OSError as error:
            raise RuntimePreparationError(f"[X] unable to clear the HarmonyOS bootstrap state: {error}") from error
        return updated


def start_device_toolbar(paths: ProjectPaths, state: RuntimeState) -> None:
    """Abre os controles opcionais do device em hosts Linux com X11."""

    if (
        not sys.platform.startswith("linux")
        or not os.environ.get("DISPLAY")
        or not shutil.which("wmctrl")
        or importlib.util.find_spec("imgui_bundle") is None
    ):
        return

    try:
        with (paths.logs / "device-toolbar.log").open("ab") as output:
            subprocess.Popen(
                [sys.executable, "-m", "gui.device_toolbar", "--pid", str(state.pid),
                 "--port", str(state.hdc_port)],
                cwd=paths.root,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
    except OSError as error:
        print(f"[!] Unable to start optional device controls: {error}", file=sys.stderr)


def start_qemu(paths: ProjectPaths, config_path: Path, images: DeviceImages, options: MachineOptions, hdc_port: int = HDC_HOST_PORT,) -> RuntimeState:
    """Inicia uma instância gerenciada e persiste os dados para outros comandos."""

    prepare_runtime(paths)
    binary = require_qemu_binary(paths)
    active = load_active_runtime_state(paths)

    if active is not None:

        raise RuntimePreparationError(f"[X] HarmonyOS is already running with PID {active.pid}")

    require_hdc_port_available(hdc_port)
    qmp_port = qmp_port_for_hdc(hdc_port)
    require_qmp_port_available(qmp_port)

    command = build_qemu_command(

        binary,
        images,
        options,
        paths.serial_log,
        hdc_port,
        qmp_port,

    )
    creation_flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0,)

    try:

        with paths.qemu_console_log.open("wb") as console_log:

            process = subprocess.Popen(

                command,
                cwd=binary.parent,
                env=build_qemu_environment(),
                stdin=subprocess.DEVNULL,
                stdout=console_log,
                stderr=subprocess.STDOUT,
                creationflags=creation_flags,
                start_new_session=os.name != "nt",
                close_fds=True,

            )

    except OSError as error:

        raise RuntimePreparationError(f"[X] unable to start QEMU: {error}") from error

    state = RuntimeState(

        pid=process.pid,
        config_path=config_path.expanduser().resolve(),
        hdc_port=hdc_port,
        qmp_port=qmp_port,

    )

    try:

        save_runtime_state(paths.state_file, state)

    except OSError as error:

        process.terminate()

        raise RuntimePreparationError(f"[X] unable to save runtime state: {error}") from error

    time.sleep(QEMU_STARTUP_CHECK_SECONDS)
    exit_code = process.poll()

    if exit_code is not None:

        paths.state_file.unlink(missing_ok=True)

        raise RuntimePreparationError(f"[X] QEMU exited during startup with code {exit_code} see {paths.qemu_console_log}")

    start_device_toolbar(paths, state)
    return state


def stop_qemu(paths: ProjectPaths) -> RuntimeState | None:
    """Encerra somente o processo cuja identidade corresponde ao estado salvo."""

    state = load_active_runtime_state(paths)

    if state is None:

        return None

    bootstrap_error: RuntimePreparationError | None = None

    if (

        state.bootstrap_pid is not None
        and process_matches_binary(state.bootstrap_pid, Path(sys.executable))

    ):

        if not terminate_process(state.bootstrap_pid):

            bootstrap_error = RuntimePreparationError(f"[X] unable to terminate bootstrap process {state.bootstrap_pid}")

        elif not wait_for_process_exit(state.bootstrap_pid):

            bootstrap_error = RuntimePreparationError(

                f"[X] bootstrap process {state.bootstrap_pid} did not exit within "
                f"{QEMU_STOP_TIMEOUT_SECONDS:g} seconds"

            )

    if (

        os.name == "nt"
        and request_windows_qemu_shutdown(state.pid)
        and wait_for_process_exit(state.pid)

    ):

        paths.state_file.unlink(missing_ok=True)

        if bootstrap_error is not None:

            raise bootstrap_error

        return state

    if not terminate_process(state.pid):

        raise RuntimePreparationError(f"[X] unable to terminate QEMU process {state.pid}")

    if not wait_for_process_exit(state.pid):

        raise RuntimePreparationError(f"[X] QEMU process {state.pid} did not exit within {QEMU_STOP_TIMEOUT_SECONDS:g} seconds")

    paths.state_file.unlink(missing_ok=True)

    if bootstrap_error is not None:

        raise bootstrap_error

    return state


def prepare_runtime(paths: ProjectPaths) -> None:
    """
    Cria somente os diretórios destinados aos arquivos locais da execução.
    As imagens permanecem nos caminhos externos informados pelo usuário.
    """

    for directory in (paths.state_file.parent, paths.serial_log.parent):

        directory.mkdir(parents=True, exist_ok=True)
