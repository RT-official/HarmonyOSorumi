from __future__ import annotations

import os
import time
from pathlib import Path

from harmony.hdc import HdcCommandError, read_sceneboard_state, swipe_harmony_lock_screen
from harmony.sceneboard import SceneBoardFocus, SceneBoardState
from harmony.windows import (

    WindowsInteractionError,
    find_qemu_window,
    swipe_window,
    window_client_size,

)


class SessionPreparationError(RuntimeError):
    """Indica que a sessão gráfica não alcançou um estado utilizável."""


def ensure_desktop_unlocked(binary: Path, port: int, pid: int, timeout: float = 45,) -> SceneBoardState:
    """
    Aguarda o desktop e dispensa a lock screen quando o host exige interação.
    O uitest executa o gesto dentro do guest nos dois hosts. No Windows, a
    janela nativa permanece como fallback caso a injeção do sistema falhe. O
    SceneBoard é consultado depois de cada tentativa para evitar assumir que um
    evento de entrada foi aceito pelo guest.
    """

    if timeout <= 0:

        raise SessionPreparationError(f"[X] invalid SceneBoard timeout: {timeout}")

    deadline = time.monotonic() + timeout
    last_state = SceneBoardState(SceneBoardFocus.UNKNOWN, False)
    last_error: Exception | None = None
    windows_swipe_attempted = False

    while time.monotonic() < deadline:

        delay = 2.0

        try:

            state = read_sceneboard_state(binary, port)
            last_state = state
            last_error = None

            if state.focus in (SceneBoardFocus.DESKTOP, SceneBoardFocus.UNLOCKED) and not state.lock_screen_visible:

                return state

            if state.lock_screen_visible or state.focus == SceneBoardFocus.LOCK_SCREEN:

                try:

                    swipe_harmony_lock_screen(binary, port)
                    delay = 3.0

                except HdcCommandError:

                    if os.name != "nt":

                        raise

                    window = find_qemu_window(pid)
                    width, height = window_client_size(window)
                    swipe_window(

                        window,
                        width // 2,
                        max(1, height * 9 // 10),
                        width // 2,
                        max(1, height // 4),

                    )
                    windows_swipe_attempted = True
                    delay = 3.0

        except (HdcCommandError, OSError, WindowsInteractionError) as error:

            last_error = error

        time.sleep(min(delay, max(0, deadline - time.monotonic())))

    if last_error is not None:

        details = str(last_error)

    else:

        details = f"focus={last_state.focus.value}, lock_screen_visible={last_state.lock_screen_visible}"

    if windows_swipe_attempted:

        details = f"Windows swipe was sent; {details}"

    raise SessionPreparationError(f"[X] HarmonyOS desktop did not unlock in {timeout:g} seconds: {details}")
