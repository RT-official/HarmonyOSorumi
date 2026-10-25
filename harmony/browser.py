from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from harmony.hdc import (

    HdcCommandError,
    command_output,
    command_succeeded,
    connect_hdc,
    hdc_target,
    install_hdc_package,
    run_hdc,
    start_harmony_ability,

)
from harmony.paths import ProjectPaths


BROWSERCE_BUNDLE = "org.ohosdev.browserce"
BROWSERCE_MODULE = "entry"
BROWSERCE_ABILITY = "MainAbility"
BROWSER_STABLE_CHECKS = 3
BROWSER_VERIFICATION_SECONDS = 20

# A saída nomeada evita depender da posição dos PIDs retornados pelo pidof.
BROWSER_RUNTIME_COMMAND = (

    "printf 'wms=%s\\n' \"$(param get bootevent.wms.ready)\"; "
    "printf 'sceneboard=%s\\n' \"$(pidof com.ohos.sceneboard)\"; "
    "printf 'composer=%s\\n' \"$(pidof composer_host)\"; "
    f"printf 'browser=%s\\n' \"$(pidof {BROWSERCE_BUNDLE})\""

)


@dataclass(frozen=True, slots=True)
class BrowserRuntimeState:
    """Representa os serviços gráficos observados antes e depois do BrowserCE."""

    window_manager_ready: bool
    sceneboard_processes: tuple[int, ...]
    composer_processes: tuple[int, ...]
    browser_processes: tuple[int, ...]

    @property
    def composer_pid(self) -> int | None:

        return self.composer_processes[-1] if self.composer_processes else None

    @property
    def browser_running(self) -> bool:

        return bool(self.browser_processes)

    @property
    def graphical_services_ready(self) -> bool:

        return self.window_manager_ready and bool(self.sceneboard_processes) and self.composer_pid is not None


class BrowserLaunchError(RuntimeError):
    """Essa classe indica que o BrowserCE não alcançou um estado gráfico estável."""


class BrowserPreparationError(RuntimeError):
    """Indica que o pacote BrowserCE não pôde ser preparado no guest."""


def browserce_is_installed(binary: Path, port: int, timeout: float = 20,) -> bool:
    connect_hdc(binary, port)
    result = run_hdc(

        binary,
        ["-t", hdc_target(port), "shell", f"bm dump -n {BROWSERCE_BUNDLE}"],
        timeout=timeout,

    )
    output = command_output(result)

    if "failed to get information" in output.casefold():

        return False

    if not command_succeeded(result):

        details = output or f"exit code {result.returncode}"

        raise BrowserPreparationError(f"[X] unable to inspect BrowserCE: {details}")

    if (
        f"{BROWSERCE_BUNDLE}:" in output
        or f'"bundleName": "{BROWSERCE_BUNDLE}"' in output
    ):

        return True

    raise BrowserPreparationError(f"[X] BrowserCE probe returned an unknown response: {output or '(empty)'}")


def ensure_browserce(paths: ProjectPaths, binary: Path, port: int, timeout: float = 180,) -> bool:

    if browserce_is_installed(binary, port):

        return False

    package = paths.browserce_hap

    if not package.is_file():

        raise BrowserPreparationError(f"[X] BrowserCE package was not found: {package}")

    try:

        install_hdc_package(binary, port, package, timeout)

    except HdcCommandError as error:

        raise BrowserPreparationError(f"[X] unable to install BrowserCE: {error}") from error

    if not browserce_is_installed(binary, port):

        raise BrowserPreparationError("[X] BrowserCE installation was not published by Bundle Manager")

    return True


def parse_process_identifiers(value: str,) -> tuple[int, ...]:

    return tuple(int(token) for token in value.split() if token.isdigit() and int(token) > 0)


def parse_browser_runtime_state(output: str,) -> BrowserRuntimeState:
    """Interpreta a resposta nomeada produzida pela consulta do guest."""

    values: dict[str, str] = {}

    for line in output.splitlines():

        key, separator, value = line.partition("=")

        if separator:

            values[key.strip()] = value.strip()

    return BrowserRuntimeState(

        window_manager_ready=values.get("wms", "").casefold() == "true",
        sceneboard_processes=parse_process_identifiers(values.get("sceneboard", "")),
        composer_processes=parse_process_identifiers(values.get("composer", "")),
        browser_processes=parse_process_identifiers(values.get("browser", "")),

    )


def read_browser_runtime_state(binary: Path, port: int, timeout: float = 15,) -> BrowserRuntimeState:
    """Consulta pelo HDC os processos necessários para iniciar o BrowserCE."""

    connect_hdc(binary, port)
    result = run_hdc(

        binary,
        ["-t", hdc_target(port), "shell", BROWSER_RUNTIME_COMMAND],
        timeout=timeout,

    )

    if not command_succeeded(result):

        details = command_output(result) or f"exit code {result.returncode}"

        raise HdcCommandError(f"[X] unable to inspect the BrowserCE runtime: {details}")

    return parse_browser_runtime_state(command_output(result))


def launch_browserce(binary: Path, port: int, timeout: float = 180, stable_checks: int = BROWSER_STABLE_CHECKS,) -> BrowserRuntimeState:
    """
    Aguarda os serviços gráficos, inicia a ability e confirma seu processo.
    O compositor precisa permanecer com o mesmo PID antes e depois da
    inicialização. Isso evita aceitar um BrowserCE aberto durante a janela em
    que o composer_host reinicia e ainda pode corromper o scanout Teleport.
    """

    if timeout <= 0:

        raise BrowserLaunchError(f"[X] invalid BrowserCE startup timeout: {timeout}")

    if stable_checks <= 0:

        raise BrowserLaunchError(f"[X] invalid BrowserCE stability checks: {stable_checks}")

    deadline = time.monotonic() + timeout
    stable_composer: int | None = None
    consecutive_checks = 0
    last_state = BrowserRuntimeState(False, (), (), ())
    last_error: HdcCommandError | None = None

    while time.monotonic() < deadline:

        try:

            state = read_browser_runtime_state(binary, port)
            last_state = state
            last_error = None

            if state.graphical_services_ready and state.browser_running:

                return state

            if state.graphical_services_ready:

                if state.composer_pid == stable_composer:

                    consecutive_checks += 1

                else:

                    stable_composer = state.composer_pid
                    consecutive_checks = 1

                if consecutive_checks >= stable_checks:

                    start_harmony_ability(

                        binary,
                        port,
                        BROWSERCE_BUNDLE,
                        BROWSERCE_MODULE,
                        BROWSERCE_ABILITY,

                    )
                    verification_deadline = min(deadline, time.monotonic() + BROWSER_VERIFICATION_SECONDS)

                    while time.monotonic() < verification_deadline:

                        running = read_browser_runtime_state(binary, port)
                        last_state = running

                        if running.browser_running and running.composer_pid == stable_composer:

                            return running

                        if running.composer_pid != stable_composer:

                            break

                        time.sleep(min(2, max(0, verification_deadline - time.monotonic())))

                    stable_composer = None
                    consecutive_checks = 0

            else:

                stable_composer = None
                consecutive_checks = 0

        except HdcCommandError as error:

            last_error = error
            stable_composer = None
            consecutive_checks = 0

        time.sleep(min(2, max(0, deadline - time.monotonic())))

    if last_error is not None:

        details = str(last_error)

    else:

        details = (

            f"wms={last_state.window_manager_ready}, "
            f"sceneboard={last_state.sceneboard_processes}, "
            f"composer={last_state.composer_processes}, "
            f"browser={last_state.browser_processes}"

        )

    raise BrowserLaunchError(f"[X] BrowserCE did not start in {timeout:g} seconds: {details}")
