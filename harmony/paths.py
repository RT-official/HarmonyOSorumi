from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ProjectPaths:
    """
    Essa classe vai centralizar somente os caminhos controlados pelo projeto.
    As imagens do HarmonyOS não fazem parte desta estrutura. Elas serão informadas pelo usuário quando um dispositivo for configurado 
    a partir dos arquivos .img de imagens do harmony os vindo lá do repositório do github ou dos arquivos qcow extraídos
    por um emulador oficial da huawei e assim por diante.
    """

    root: Path

    @classmethod
    def discover(cls) -> ProjectPaths:

        return cls(root=Path(__file__).resolve().parent.parent)

    @property
    def workspace(self) -> Path:

        return self.root / "workspace"

    @property
    def runtime(self) -> Path:

        return self.root / "runtime"

    @property
    def shared_runtime(self) -> Path:
        """Agrupa artefatos derivados que podem ser reutilizados pelos hosts."""

        return self.runtime / "shared"

    @property
    def arkweb_module_image(self) -> Path:
        """Mantém a imagem ext4 oficial recebida do guest pelo HDC."""

        return self.shared_runtime / "arkweb-module.img"

    @property
    def arkweb_hap(self) -> Path:
        """Mantém o ArkWebCore extraído localmente da imagem de módulo."""

        return self.shared_runtime / "ArkWebCore.hap"

    @property
    def kurumi_browser_hap(self) -> Path:
        """Localiza o navegador pré-compilado distribuído com o projeto."""

        return self.root / "assets" / "browser" / "KurumiBrowser.hap"

    @property
    def wallpaper_assets(self) -> Path:
        """Localiza os wallpapers preparados a partir dos arquivos da pesquisa."""

        return self.root / "research_ida_idbs" / "wpp"

    @property
    def wallpaper_runtime(self) -> Path:
        """Mantém as variantes ajustadas para a resolução do device Teleport."""

        return self.shared_runtime / "wallpapers"

    @property
    def logs(self) -> Path:

        return self.root / "logs"

    @property
    def state_file(self) -> Path:

        return self.runtime / "state.json"

    @property
    def serial_log(self) -> Path:

        return self.logs / "harmony-serial.log"

    @property
    def qemu_console_log(self) -> Path:

        return self.logs / "harmony-qemu-console.log"

    @property
    def bootstrap_log(self) -> Path:

        return self.logs / "harmony-bootstrap.log"

    @property
    def qemu_worktree(self) -> Path:

        return self.workspace / "qemu-7.1"

    @property
    def qemu_build(self) -> Path:

        return self.qemu_worktree / "build"

    @property
    def qemu_binary(self) -> Path:

        executable = "qemu-system-x86_64.exe" if os.name == "nt" else "qemu-system-x86_64"

        return self.qemu_build / executable

    @property
    def hdc_binary(self) -> Path:

        platform_name = "windows" if os.name == "nt" else "linux"
        executable = "hdc.exe" if os.name == "nt" else "hdc"

        return self.root / "hdc" / "bin" / platform_name / executable
