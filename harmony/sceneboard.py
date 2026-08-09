from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class SceneBoardFocus(str, Enum):
    """Identifica a superfície que recebeu o foco do WindowManagerService."""

    DESKTOP = "desktop"
    LOCK_SCREEN = "lock_screen"
    UNLOCKED = "unlocked"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class SceneBoardState:
    """Representa o foco atual e a visibilidade da lock screen do SceneBoard."""

    focus: SceneBoardFocus
    lock_screen_visible: bool


def parse_window_manager_state(output: str) -> SceneBoardState:
    """
    Interpreta as linhas selecionadas do hidumper do WindowManagerService.
    O formato foi identificado durante a análise do emulador da Huawei. Nas
    entradas SCBDesktop e SCBScreenLock, o quarto campo contém o identificador
    da janela e o oitavo contém sua ordem Z. Uma ordem negativa indica que a
    superfície de bloqueio não está visível.
    """

    focus_id: int | None = None
    desktop_id: int | None = None
    lock_screen_id: int | None = None
    lock_screen_visible = False

    for line in output.splitlines():

        stripped = line.strip()

        if stripped.startswith("Focus window:"):

            try:

                focus_id = int(stripped.split(":", 1)[1].strip())

            except ValueError:

                pass

            continue

        fields = stripped.split()

        if len(fields) < 8:

            continue

        try:

            window_id = int(fields[3])
            z_order = int(fields[7])

        except ValueError:

            continue

        if fields[0].startswith("SCBDesktop"):

            desktop_id = window_id

        elif fields[0].startswith("SCBScreenLock"):

            lock_screen_id = window_id
            lock_screen_visible = z_order >= 0

    if focus_id is not None and focus_id == desktop_id:

        return SceneBoardState(SceneBoardFocus.DESKTOP, lock_screen_visible)

    if focus_id is not None and focus_id == lock_screen_id:

        return SceneBoardState(SceneBoardFocus.LOCK_SCREEN, True)

    if focus_id is not None and not lock_screen_visible:

        return SceneBoardState(SceneBoardFocus.UNLOCKED, False)

    return SceneBoardState(SceneBoardFocus.UNKNOWN, lock_screen_visible)
