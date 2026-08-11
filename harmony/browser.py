from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from harmony.hdc import (

    HdcCommandError,
    command_output,
    command_succeeded,
    connect_hdc,
    hdc_target,
    run_hdc,

)


BROWSERCE_BUNDLE = "org.ohosdev.browserce"
BROWSERCE_MODULE = "entry"
BROWSERCE_ABILITY = "MainAbility"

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
