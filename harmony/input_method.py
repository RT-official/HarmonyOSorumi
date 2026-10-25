from __future__ import annotations

import time
from pathlib import Path

from harmony.hdc import HdcCommandError, command_output, open_hdc_shell, start_harmony_ability


INPUT_METHOD_BUNDLE = "com.huawei.hmos.inputmethod"
INPUT_METHOD_MODULE = "default"
INPUT_METHOD_ABILITY = "MainAbility"
INPUT_METHOD_SETTINGS = (

    "/data/app/el1/100/base/com.huawei.hmos.inputmethod/"
    "preferences/setting.xml"

)
INPUT_METHOD_PROJECT_MARKER = "/data/local/tmp/.harmony-virtual-keyboard-ready"
INPUT_METHOD_READY_MARKER = 'key="is_privacy_agree" value="true"'
INPUT_METHOD_STARTED_MARKER = 'key="hasResetKdbHeightFlag" value="true"'


class InputMethodPreparationError(RuntimeError):
    """Indica que o teclado virtual oficial não concluiu sua configuração inicial."""


def virtual_keyboard_is_initialized(binary: Path, port: int,) -> bool:
    """Confirma o consentimento e a inicialização feita pelo gerenciador."""

    result = open_hdc_shell(

        binary,
        port,
        [
            f"if test -f {INPUT_METHOD_PROJECT_MARKER} && "
            f"test -f {INPUT_METHOD_SETTINGS} && "
            f"grep -q '{INPUT_METHOD_READY_MARKER}' {INPUT_METHOD_SETTINGS}; then "
            "echo KEYBOARD_READY; else echo KEYBOARD_PENDING; fi"
        ],

    )
    output = command_output(result)

    if "KEYBOARD_READY" in output:

        return True

    if "KEYBOARD_PENDING" in output:

        return False

    raise InputMethodPreparationError(
        f"[X] virtual keyboard probe returned an unknown response: {output or '(empty)'}"
    )


def virtual_keyboard_privacy_is_accepted(binary: Path, port: int,) -> bool:
    """Consulta somente o consentimento persistido pelo aplicativo oficial."""

    result = open_hdc_shell(

        binary,
        port,
        [
            f"if test -f {INPUT_METHOD_SETTINGS} && "
            f"grep -q '{INPUT_METHOD_READY_MARKER}' {INPUT_METHOD_SETTINGS}; then "
            "echo KEYBOARD_PRIVACY_ACCEPTED; else echo KEYBOARD_PRIVACY_PENDING; fi"
        ],

    )
    output = command_output(result)

    if "KEYBOARD_PRIVACY_ACCEPTED" in output:

        return True

    if "KEYBOARD_PRIVACY_PENDING" in output:

        return False

    raise InputMethodPreparationError(
        f"[X] virtual keyboard privacy probe returned an unknown response: {output or '(empty)'}"
    )


def virtual_keyboard_setup_is_visible(binary: Path, port: int,) -> bool:
    """Detecta a preferência criada assim que a tela inicial do Celia está pronta."""

    result = open_hdc_shell(

        binary,
        port,
        [
            f"if test -f {INPUT_METHOD_SETTINGS} && "
            f"grep -q '{INPUT_METHOD_STARTED_MARKER}' {INPUT_METHOD_SETTINGS}; then "
            "echo KEYBOARD_SETUP_VISIBLE; else echo KEYBOARD_SETUP_PENDING; fi"
        ],

    )
    output = command_output(result)

    if "KEYBOARD_SETUP_VISIBLE" in output:

        return True

    if "KEYBOARD_SETUP_PENDING" in output:

        return False

    raise InputMethodPreparationError(
        f"[X] virtual keyboard setup probe returned an unknown response: {output or '(empty)'}"
    )


def ensure_virtual_keyboard(binary: Path, port: int, timeout: float = 45,) -> bool:
    """Executa uma vez a configuração exigida pelo teclado pré-instalado."""

    if timeout <= 0:

        raise InputMethodPreparationError(f"[X] invalid virtual keyboard timeout: {timeout}")

    try:

        if virtual_keyboard_is_initialized(binary, port):

            return False

        start_harmony_ability(

            binary,
            port,
            INPUT_METHOD_BUNDLE,
            INPUT_METHOD_MODULE,
            INPUT_METHOD_ABILITY,
            min(timeout, 30),

        )
        deadline = time.monotonic() + timeout

        while time.monotonic() < deadline:

            if virtual_keyboard_privacy_is_accepted(binary, port):

                open_hdc_shell(

                    binary,
                    port,
                    [f"touch {INPUT_METHOD_PROJECT_MARKER}; uitest uiInput keyEvent 1"],

                )

                return True

            if virtual_keyboard_setup_is_visible(binary, port):

                # O consentimento exibido pelo Celia deve ser confirmado pelo usuário.
                return True

            time.sleep(min(1, max(0, deadline - time.monotonic())))

    except HdcCommandError as error:

        raise InputMethodPreparationError(
            f"[X] unable to initialize the virtual keyboard: {error}"
        ) from error

    raise InputMethodPreparationError(
        f"[X] virtual keyboard initialization did not finish in {timeout:g} seconds"
    )
