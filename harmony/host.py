from __future__ import annotations

import os
import sys

from harmony.device import MachineOptions


class UnsupportedHostError(RuntimeError):
    """Esta classe indicar que o projeto não possui uma configuração para o host atual."""


def default_machine_options() -> MachineOptions:
    """
    Seleciona a combinação de acelerador e CPU validada durante a pesquisa no emulador da huawei.

    O WHPX não expõe o modelo `host` usado pelo KVM. Por isso, o Windows usa
    `qemu64`, enquanto o Linux usa `host` com KVM e `max` ao recorrer ao TCG. mas tudo isso foi confirmado
    a partir de testes de emulação do emulador oficial da huawei para Windows e portado as cegas para Linux
    mas sendo eventualmente maravilhosamente sucedido.
    """

    if os.name == "nt":

        return MachineOptions(accelerator="whpx", cpu="qemu64")

    if sys.platform.startswith("linux"):

        if os.access("/dev/kvm", os.R_OK | os.W_OK):

            return MachineOptions(accelerator="kvm", cpu="host")

        return MachineOptions(accelerator="tcg", cpu="max")

    raise UnsupportedHostError(f"[X] unsupported host platform: {sys.platform}")
