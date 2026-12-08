from __future__ import annotations

import subprocess
import time
from pathlib import Path
from re import fullmatch

from harmony.qemu import HDC_HOST
from harmony.sceneboard import SceneBoardState, parse_window_manager_state


# O power-shell recebe o timeout em milissegundos com sinal de 32 bits. Este
# valor mantém a tela ativa durante a sessão sem depender de ajustes no host.
DISPLAY_TIMEOUT_MILLISECONDS = 2_147_483_647

# Esta consulta reproduz o hidumper usado durante a pesquisa e reduz sua saída
# aos identificadores, foco e ordem Z consumidos pelo parser do SceneBoard.
SCENEBOARD_STATE_COMMAND = (

    "hidumper -s WindowManagerService -a '-a' | "
    "grep -E 'SCBDesktop|SCBScreenLock|Focus window'"

)

ARKWEB_ENGINE_PATH = (

    "/data/app/el1/bundle/public/com.huawei.hmos.arkwebcore/"
    "libs/x86_64/libarkweb_engine.so"

)
ARKWEB_READY_MARKER = "ARKWEB_READY"
ARKWEB_MISSING_MARKER = "ARKWEB_MISSING"
ABILITY_IDENTIFIER_PATTERN = r"[A-Za-z0-9_.]+"

# O backend SLIRP do QEMU entrega esta topologia ao adaptador Express. O
# serviço de rede do guest pode remover a rota criada pelo ramdisk durante o
# boot, portanto o launcher a restaura depois que o sistema estiver pronto.
NETWORK_INTERFACE = "eth0"
NETWORK_GATEWAY = "10.0.2.2"
UNLOCK_SWIPE_COMMAND = "uitest uiInput swipe 672 2400 672 500 1200"
HDC_STALE_SESSION_ERRORS = (

    "bind tartget session is dead",
    "bind target session is dead",
    "not match target founded",
    "device not found or connected",

)


class HdcCommandError(RuntimeError):
    """Indica que o cliente oficial não concluiu a operação solicitada."""


def hdc_target(port: int) -> str:

    return f"{HDC_HOST}:{port}"


def command_output(result: subprocess.CompletedProcess[str]) -> str:

    return "\n".join(

        text.strip()
        for text in (result.stdout, result.stderr)
        if text and text.strip()

    )


def command_succeeded(result: subprocess.CompletedProcess[str]) -> bool:

    output = command_output(result).casefold()

    return (

        result.returncode == 0
        and "[fail]" not in output
        and "error:" not in output
        and "connect server failed" not in output

    )


def run_hdc(binary: Path, arguments: list[str], timeout: float | None = 20, capture_output: bool = True,) -> subprocess.CompletedProcess[str]:

    try:

        return subprocess.run(

            [str(binary), *arguments],
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=capture_output,
            timeout=timeout,
            check=False,

        )

    except (OSError, subprocess.TimeoutExpired) as error:

        raise HdcCommandError(f"[X] unable to execute HDC: {error}") from error


def connect_hdc(binary: Path, port: int, timeout: float = 20,) -> None:

    target = hdc_target(port)
    result = run_hdc(binary, ["tconn", target], timeout=timeout)

    if not command_succeeded(result):

        details = command_output(result) or f"exit code {result.returncode}"

        raise HdcCommandError(f"[X] unable to connect HDC to {target}: {details}")


def hdc_session_is_stale(result: subprocess.CompletedProcess[str],) -> bool:

    output = command_output(result).casefold()

    return any(message in output for message in HDC_STALE_SESSION_ERRORS)


def restart_hdc_server(binary: Path, timeout: float = 10,) -> None:
    """Reinicia o servidor oficial para descartar sessões de targets mortos."""

    result = run_hdc(binary, ["start", "-r"], timeout=timeout)

    if not command_succeeded(result):

        details = command_output(result) or f"exit code {result.returncode}"

        raise HdcCommandError(f"[X] unable to restart the HDC server: {details}")


def wait_for_hdc(binary: Path, port: int, timeout: float, interval: float = 1,) -> None:
    """Aguarda o serviço HDC do guest aceitar uma conexão dentro do limite."""

    if timeout <= 0:

        raise HdcCommandError(f"[X] invalid HDC wait timeout: {timeout}")

    if interval <= 0:

        raise HdcCommandError(f"[X] invalid HDC retry interval: {interval}")

    target = hdc_target(port)
    deadline = time.monotonic() + timeout
    last_error: HdcCommandError | None = None
    stale_session_recovered = False

    while True:

        remaining = deadline - time.monotonic()

        if remaining <= 0:

            break

        try:

            connect_hdc(binary, port, timeout=min(5, remaining))

            remaining = deadline - time.monotonic()

            if remaining <= 0:

                break

            probe = run_hdc(

                binary,
                ["-t", target, "shell", "echo HARMONY_READY"],
                timeout=min(5, remaining),

            )

            if command_succeeded(probe) and "HARMONY_READY" in command_output(probe):

                return

            if hdc_session_is_stale(probe) and not stale_session_recovered:

                restart_hdc_server(binary, timeout=min(10, remaining))
                stale_session_recovered = True

                continue

            details = command_output(probe) or f"exit code {probe.returncode}"
            last_error = HdcCommandError(f"[X] HDC readiness probe failed: {details}")

        except HdcCommandError as error:

            last_error = error

        time.sleep(min(interval, max(0, deadline - time.monotonic())))

    details = f": {last_error}" if last_error is not None else ""

    raise HdcCommandError(f"[X] HDC target {target} did not become ready in {timeout:g} seconds{details}")


def open_hdc_shell(binary: Path, port: int, command: list[str], *, success_marker: str = "") -> subprocess.CompletedProcess[str]:
    """Abre um terminal interativo ou executa argumentos diretamente no guest."""

    connect_hdc(binary, port)
    interactive = not command
    result = run_hdc(

        binary,
        ["-t", hdc_target(port), "shell", *command],
        timeout=None if interactive else 20,
        capture_output=not interactive,

    )

    def has_marker(result):
        return bool(success_marker and (result.stdout or "").endswith(success_marker))

    if not has_marker(result) and hdc_session_is_stale(result):

        restart_hdc_server(binary)
        connect_hdc(binary, port)
        result = run_hdc(

            binary,
            ["-t", hdc_target(port), "shell", *command],
            timeout=None if interactive else 20,
            capture_output=not interactive,

        )

    succeeded = result.returncode == 0 and has_marker(result) if success_marker else command_succeeded(result)
    if not succeeded:

        details = command_output(result) or f"exit code {result.returncode}"

        if success_marker:
            details = details.splitlines()[0][:240]
        raise HdcCommandError(f"[X] HDC shell failed: {details}")

    return result


def swipe_harmony_lock_screen(binary: Path, port: int, timeout: float = 15,) -> None:
    """Dispensa a lock screen pelas coordenadas nativas do display Teleport."""

    connect_hdc(binary, port)
    result = run_hdc(

        binary,
        ["-t", hdc_target(port), "shell", UNLOCK_SWIPE_COMMAND],
        timeout=timeout,

    )

    if not command_succeeded(result):

        details = command_output(result) or f"exit code {result.returncode}"

        raise HdcCommandError(f"[X] unable to swipe the HarmonyOS lock screen: {details}")


def _transfer_hdc_file(binary: Path, port: int, operation: str, source: str, destination: str, timeout: float = 180,) -> subprocess.CompletedProcess[str]:
    """Transfere um arquivo sem delegar a montagem do comando ao shell do host."""

    connect_hdc(binary, port)
    result = run_hdc(

        binary,
        ["-t", hdc_target(port), "file", operation, source, destination],
        timeout=timeout,

    )

    if hdc_session_is_stale(result):

        restart_hdc_server(binary)
        connect_hdc(binary, port)
        result = run_hdc(

            binary,
            ["-t", hdc_target(port), "file", operation, source, destination],
            timeout=timeout,

        )

    if not command_succeeded(result):

        details = command_output(result) or f"exit code {result.returncode}"

        raise HdcCommandError(f"[X] HDC file {operation} failed: {details}")

    return result


def send_hdc_file(binary: Path, port: int, source: Path, destination: str, timeout: float = 180,) -> subprocess.CompletedProcess[str]:
    """Envia um arquivo do host para o HarmonyOS."""

    return _transfer_hdc_file(binary, port, "send", str(source), destination, timeout)


def receive_hdc_file(binary: Path, port: int, source: str, destination: Path, timeout: float = 180,) -> subprocess.CompletedProcess[str]:
    """Recebe um arquivo do HarmonyOS no host."""

    return _transfer_hdc_file(binary, port, "recv", source, str(destination), timeout)


def install_hdc_package(binary: Path, port: int, package: Path, timeout: float = 180,) -> subprocess.CompletedProcess[str]:
    """Instala ou substitui um pacote HAP usando o cliente oficial do host."""

    connect_hdc(binary, port)
    result = run_hdc(

        binary,
        ["-t", hdc_target(port), "install", "-r", str(package)],
        timeout=timeout,

    )

    if not command_succeeded(result):

        details = command_output(result) or f"exit code {result.returncode}"

        raise HdcCommandError(f"[X] HDC package installation failed: {details}")

    return result


def start_harmony_ability(binary: Path, port: int, bundle: str, module: str, ability: str, timeout: float = 30,) -> subprocess.CompletedProcess[str]:
    """Solicita ao Ability Manager a inicialização de uma ability identificada."""

    identifiers = {

        "bundle": bundle,
        "module": module,
        "ability": ability,

    }
    invalid = [name for name, value in identifiers.items() if fullmatch(ABILITY_IDENTIFIER_PATTERN, value) is None]

    if invalid:

        raise HdcCommandError(f"[X] invalid HarmonyOS ability identifiers: {', '.join(invalid)}")

    command = f"aa start -a {ability} -b {bundle} -m {module}"
    connect_hdc(binary, port)
    result = run_hdc(

        binary,
        ["-t", hdc_target(port), "shell", command],
        timeout=timeout,

    )

    if not command_succeeded(result):

        details = command_output(result) or f"exit code {result.returncode}"

        raise HdcCommandError(f"[X] HarmonyOS ability startup failed: {details}")

    return result


def keep_harmony_display_awake(binary: Path, port: int, timeout: float = 15,) -> subprocess.CompletedProcess[str]:
    """Desativa o repouso da tela nesta sessão e solicita o wakeup do guest."""

    connect_hdc(binary, port)
    result = run_hdc(

        binary,
        [

            "-t",
            hdc_target(port),
            "shell",
            f"power-shell timeout -o {DISPLAY_TIMEOUT_MILLISECONDS}; power-shell wakeup",

        ],
        timeout=timeout,

    )

    if not command_succeeded(result):

        details = command_output(result) or f"exit code {result.returncode}"

        raise HdcCommandError(f"[X] unable to keep the HarmonyOS display awake: {details}")

    return result


def configure_harmony_network(binary: Path, port: int, timeout: float = 15,) -> subprocess.CompletedProcess[str]:
    """Restaura e confirma a rota padrão usada pela rede SLIRP do QEMU."""

    expected_route = f"default via {NETWORK_GATEWAY} dev {NETWORK_INTERFACE}"
    command = (

        f"ip route replace default via {NETWORK_GATEWAY} "
        f"dev {NETWORK_INTERFACE} && ip route show default"

    )
    connect_hdc(binary, port)
    result = run_hdc(

        binary,
        ["-t", hdc_target(port), "shell", command],
        timeout=timeout,

    )
    output = command_output(result)

    if not command_succeeded(result) or expected_route not in output:

        details = output or f"exit code {result.returncode}"

        raise HdcCommandError(f"[X] unable to configure the HarmonyOS network: {details}")

    return result


def read_sceneboard_state(binary: Path, port: int, timeout: float = 15,) -> SceneBoardState:
    """Consulta no guest o foco e a visibilidade da lock screen do SceneBoard."""

    connect_hdc(binary, port)
    result = run_hdc(

        binary,
        ["-t", hdc_target(port), "shell", SCENEBOARD_STATE_COMMAND],
        timeout=timeout,

    )

    if not command_succeeded(result):

        details = command_output(result) or f"exit code {result.returncode}"

        raise HdcCommandError(f"[X] unable to read the HarmonyOS SceneBoard state: {details}")

    return parse_window_manager_state(command_output(result))


def arkweb_core_is_ready(binary: Path, port: int, timeout: float = 20,) -> bool:
    """Confirma a presença da biblioteca instalada do engine ArkWeb x86_64."""

    command = (

        f"if test -f {ARKWEB_ENGINE_PATH}; then "
        f"echo {ARKWEB_READY_MARKER}; else echo {ARKWEB_MISSING_MARKER}; fi"

    )
    connect_hdc(binary, port)
    result = run_hdc(

        binary,
        ["-t", hdc_target(port), "shell", command],
        timeout=timeout,

    )

    if not command_succeeded(result):

        details = command_output(result) or f"exit code {result.returncode}"

        raise HdcCommandError(f"[X] unable to inspect the HarmonyOS ArkWebCore: {details}")

    output = command_output(result)

    if ARKWEB_READY_MARKER in output:

        return True

    if ARKWEB_MISSING_MARKER in output:

        return False

    raise HdcCommandError(f"[X] HarmonyOS ArkWebCore probe returned an unknown response: {output or '(empty)'}")
