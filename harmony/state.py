from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class RuntimeState:
    """
    Mantém somente os dados necessários para reencontrar o QEMU iniciado.
    Caminhos de imagens permanecem na configuração indicada pelo usuário.
    """

    pid: int
    config_path: Path
    hdc_port: int


def load_runtime_state(path: Path) -> RuntimeState | None:
    """Reconstrói o estado salvo ou informa que nenhuma execução foi registrada."""

    if not path.is_file():

        return None

    content = json.loads(path.read_text(encoding="utf-8"))

    return RuntimeState(

        pid=content["pid"],
        config_path=Path(content["config"]),
        hdc_port=content["hdc_port"],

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

        },
        indent=2,

    )

    temporary.write_text(f"{content}\n", encoding="utf-8")
    temporary.replace(path)
