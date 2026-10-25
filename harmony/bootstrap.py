from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from harmony.arkweb import ArkWebPreparationError, ensure_arkweb_core
from harmony.browser import BrowserPreparationError, ensure_browserce
from harmony.hdc import (

    HdcCommandError,
    configure_harmony_network,
    keep_harmony_display_awake,
    wait_for_hdc,

)
from harmony.input_method import InputMethodPreparationError, ensure_virtual_keyboard
from harmony.paths import ProjectPaths
from harmony.sceneboard import SceneBoardState
from harmony.session import SessionPreparationError, ensure_desktop_unlocked
from harmony.state import RuntimeState
from harmony.wallpaper import WallpaperPreparationError, ensure_harmony_wallpapers


class BootstrapError(RuntimeError):
    """Esta classe indica que o guest iniciou, mas sua preparação não foi concluída."""


@dataclass(frozen=True, slots=True)
class BootstrapResult:
    """Esta classe resume os efeitos confirmados durante a preparação do primeiro boot."""

    wallpapers_installed: bool
    arkweb_installed: bool
    browserce_installed: bool
    virtual_keyboard_initialized: bool
    scene_board: SceneBoardState


def prepare_harmony_guest(paths: ProjectPaths, binary: Path, state: RuntimeState, hdc_timeout: float = 180, transfer_timeout: float = 300, install_timeout: float = 180, arkweb_timeout: float = 30, unlock_timeout: float = 180,) -> BootstrapResult:
    """
    Prepara serviços e interface somente depois que o QEMU já foi iniciado.
    A ordem reproduz o fluxo estabilizado durante a pesquisa: o HDC deve estar
    funcional antes da instalação dos wallpapers e da preparação do ArkWeb. A
    tela é acordada somente depois da instalação; por fim, o SceneBoard confirma
    que o launcher pode receber interação do usuário e a rota de rede é
    restaurada depois que os serviços do sistema já estabilizaram.
    """

    try:

        wait_for_hdc(binary, state.hdc_port, hdc_timeout)
        wallpapers_installed = ensure_harmony_wallpapers(

            paths,
            binary,
            state.hdc_port,
            transfer_timeout,

        )
        keep_harmony_display_awake(binary, state.hdc_port)
        scene_board = ensure_desktop_unlocked(

            binary,
            state.hdc_port,
            state.pid,
            unlock_timeout,

        )
        arkweb_installed = ensure_arkweb_core(

            paths,
            binary,
            state.hdc_port,
            transfer_timeout,
            install_timeout,
            arkweb_timeout,

        )
        browserce_installed = ensure_browserce(

            paths,
            binary,
            state.hdc_port,
            install_timeout,

        )
        virtual_keyboard_initialized = ensure_virtual_keyboard(

            binary,
            state.hdc_port,
            unlock_timeout,

        )
        configure_harmony_network(binary, state.hdc_port)

    except (ArkWebPreparationError, BrowserPreparationError, HdcCommandError, InputMethodPreparationError, SessionPreparationError, WallpaperPreparationError) as error:

        raise BootstrapError(f"[X] unable to prepare the HarmonyOS guest: {error}") from error

    return BootstrapResult(

        wallpapers_installed=wallpapers_installed,
        arkweb_installed=arkweb_installed,
        browserce_installed=browserce_installed,
        virtual_keyboard_initialized=virtual_keyboard_initialized,
        scene_board=scene_board,

    )
