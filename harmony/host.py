from __future__ import annotations

import ctypes
import os
import sys

from harmony.device import MachineOptions


class UnsupportedHostError(RuntimeError):
    """Esta classe indicar que o projeto não possui uma configuração para o host atual."""


def windows_hypervisor_is_available() -> bool:
    """Confirma que a Windows Hypervisor Platform pode criar partições."""

    if os.name != "nt":

        return False

    try:

        platform = ctypes.WinDLL("WinHvPlatform.dll")

    except OSError:

        return False

    capability = ctypes.c_uint64()
    written = ctypes.c_uint32()
    get_capability = platform.WHvGetCapability
    get_capability.argtypes = (

        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),

    )
    get_capability.restype = ctypes.c_long
    result = get_capability(

        0,
        ctypes.byref(capability),
        ctypes.sizeof(capability),
        ctypes.byref(written),

    )

    return result == 0 and written.value > 0 and bool(capability.value)


def default_machine_options() -> MachineOptions:
    """
    Seleciona a combinação de acelerador e CPU validada durante a pesquisa no emulador da huawei.

    O WHPX não expõe o modelo `host` usado pelo KVM. Por isso, o Windows usa
    `qemu64`, enquanto o Linux usa `host` com KVM e `max` ao recorrer ao TCG. mas tudo isso foi confirmado
    a partir de testes de emulação do emulador oficial da huawei para Windows e portado as cegas para Linux
    mas sendo eventualmente maravilhosamente sucedido.
    """

    if os.name == "nt":

        if windows_hypervisor_is_available():

            return MachineOptions(accelerator="whpx", cpu="qemu64")

        return MachineOptions(accelerator="tcg", cpu="max")

    if sys.platform.startswith("linux"):

        if os.access("/dev/kvm", os.R_OK | os.W_OK):

            return MachineOptions(accelerator="kvm", cpu="host")

        return MachineOptions(accelerator="tcg", cpu="max")

    raise UnsupportedHostError(f"[X] unsupported host platform: {sys.platform}")
