from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from harmony.qemu import qmp_port_for_hdc


@dataclass(frozen=True, slots=True)
class RuntimeState:
    """
    Mantém somente os dados necessários para reencontrar o QEMU iniciado.
    Caminhos de imagens permanecem na configuração indicada pelo usuário.
    """

    pid: int
    config_path: Path
    hdc_port: int
    qmp_port: int
    bootstrap_pid: int | None = None


class RuntimeStateError(ValueError):
    """Indica que o estado persistido não pode identificar uma execução."""


def load_runtime_state(path: Path) -> RuntimeState | None:
    """Reconstrói o estado salvo ou informa que nenhuma execução foi registrada."""

    if not path.is_file():

        return None

    try:

        content = json.loads(path.read_text(encoding="utf-8"))

    except OSError as error:

        raise RuntimeStateError(f"[X] unable to read runtime state: {path}") from error

    except json.JSONDecodeError as error:

        raise RuntimeStateError(f"[X] invalid JSON in runtime state: {path}") from error

    if not isinstance(content, dict):

        raise RuntimeStateError("[X] runtime state must be a JSON object")

    if content.get("version") != 1:

        raise RuntimeStateError(f"[X] unsupported runtime state version: {content.get('version')}")

    pid = content.get("pid")
    config = content.get("config")
    hdc_port = content.get("hdc_port")
    qmp_port = content.get("qmp_port")
    bootstrap_pid = content.get("bootstrap_pid")

    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:

        raise RuntimeStateError(f"[X] invalid QEMU process identifier: {pid}")

    if not isinstance(config, str) or not config.strip():

        raise RuntimeStateError("[X] invalid device configuration in runtime state")

    if (
        not isinstance(hdc_port, int)
        or isinstance(hdc_port, bool)
        or not 1 <= hdc_port <= 65535
    ):

        raise RuntimeStateError(f"[X] invalid HDC port in runtime state: {hdc_port}")

    # Estados criados antes do Device Inspector não armazenam o endpoint QMP.
    # A mesma regra usada no boot permite reabri-los sem invalidar o runtime.
    if qmp_port is None:

        qmp_port = qmp_port_for_hdc(hdc_port)

    if (
        not isinstance(qmp_port, int)
        or isinstance(qmp_port, bool)
        or not 1 <= qmp_port <= 65535
    ):

        raise RuntimeStateError(f"[X] invalid QMP port in runtime state: {qmp_port}")

    if bootstrap_pid is not None and (

        not isinstance(bootstrap_pid, int)
        or isinstance(bootstrap_pid, bool)
        or bootstrap_pid <= 0

    ):

        raise RuntimeStateError(f"[X] invalid bootstrap process identifier: {bootstrap_pid}")

    return RuntimeState(

        pid=pid,
        config_path=Path(config),
        hdc_port=hdc_port,
        qmp_port=qmp_port,
        bootstrap_pid=bootstrap_pid,

    )


def save_runtime_state(path: Path, state: RuntimeState) -> None:
    """
    Substitui o estado somente depois que o JSON completo foi gravado.
    Isso evita deixar um arquivo parcial se a escrita for interrompida.
    """

    temporary = path.with_name(f"{path.name}.tmp")
    content = json.dumps(

        {

            "version": 1,
            "pid": state.pid,
            "config": str(state.config_path),
            "hdc_port": state.hdc_port,
            "qmp_port": state.qmp_port,
            "bootstrap_pid": state.bootstrap_pid,

        },
        indent=2,

    )

    temporary.write_text(f"{content}\n", encoding="utf-8")
    temporary.replace(path)
