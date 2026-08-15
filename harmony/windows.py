from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes
from dataclasses import dataclass


QEMU_WINDOW_TITLE = "HarmonyOS Next - Keowu.re@Huawei"
WM_CLOSE = 0x0010
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
MK_LBUTTON = 0x0001


class WindowsInteractionError(RuntimeError):
    """Essa classe indica que a janela nativa do QEMU não pôde ser utilizada."""


@dataclass(frozen=True, slots=True)
class NativeWindow:
    """Essa classe representa uma janela de nível superior pertencente ao QEMU gerenciado."""

    handle: int
    pid: int
    title: str
    visible: bool


def select_qemu_window(windows: list[NativeWindow], pid: int,) -> NativeWindow:
    """Seleciona a janela visível do display pertencente ao PID informado."""

    candidates = [

        window
        for window in windows
        if window.pid == pid
        and window.visible
        and (window.title == QEMU_WINDOW_TITLE or "QEMU" in window.title)

    ]
    candidates.sort(

        key=lambda window: (

            window.title != QEMU_WINDOW_TITLE,
            window.handle,

        )

    )

    if not candidates:

        raise WindowsInteractionError(f"[X] QEMU window was not found for PID {pid}")

    return candidates[0]


def list_process_windows(pid: int,) -> list[NativeWindow]:
    """Enumera as janelas de nível superior criadas pelo processo no Windows."""

    if os.name != "nt":

        raise WindowsInteractionError("[X] native QEMU windows are available only on Windows")

    user32 = ctypes.windll.user32
    windows: list[NativeWindow] = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = (

        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),

    )
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.IsWindowVisible.restype = wintypes.BOOL

    @callback_type
    def enum_callback(handle: int, _parameter: int,) -> bool:

        process_id = wintypes.DWORD()
        user32.GetWindowThreadProcessId(handle, ctypes.byref(process_id))

        if process_id.value != pid:

            return True

        length = user32.GetWindowTextLengthW(handle)
        buffer = ctypes.create_unicode_buffer(length + 1)

        if length:

            user32.GetWindowTextW(handle, buffer, length + 1)

        windows.append(

            NativeWindow(

                handle=int(handle),
                pid=int(process_id.value),
                title=buffer.value,
                visible=bool(user32.IsWindowVisible(handle)),

            )

        )

        return True

    if not user32.EnumWindows(enum_callback, 0):

        raise ctypes.WinError()

    return windows


def find_qemu_window(pid: int,) -> NativeWindow:
    """Localiza a janela de display associada ao QEMU gerenciado."""

    return select_qemu_window(list_process_windows(pid), pid)


def close_qemu_window(pid: int,) -> None:
    """Solicita o encerramento normal pela janela nativa do QEMU."""

    if os.name != "nt":

        raise WindowsInteractionError("[X] native QEMU windows are available only on Windows")

    window = find_qemu_window(pid)
    user32 = ctypes.windll.user32
    user32.PostMessageW.argtypes = (

        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,

    )
    user32.PostMessageW.restype = wintypes.BOOL

    if not user32.PostMessageW(window.handle, WM_CLOSE, 0, 0):

        raise ctypes.WinError()


def window_client_size(window: NativeWindow,) -> tuple[int, int]:
    """Obtém as dimensões da área que recebe os eventos de entrada do guest."""

    if os.name != "nt":

        raise WindowsInteractionError("[X] native QEMU windows are available only on Windows")

    user32 = ctypes.windll.user32
    user32.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    user32.GetClientRect.restype = wintypes.BOOL
    rectangle = wintypes.RECT()

    if not user32.GetClientRect(window.handle, ctypes.byref(rectangle)):

        raise ctypes.WinError()

    width = rectangle.right - rectangle.left
    height = rectangle.bottom - rectangle.top

    if width <= 0 or height <= 0:

        raise WindowsInteractionError("[X] QEMU window has no usable client area")

    return width, height


def post_mouse_message(window: NativeWindow, message: int, x: int, y: int, buttons: int = 0,) -> None:
    """Publica um evento em coordenadas da área cliente sem mover o cursor."""

    if os.name != "nt":

        raise WindowsInteractionError("[X] native QEMU input is available only on Windows")

    user32 = ctypes.windll.user32
    user32.PostMessageW.argtypes = (

        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,

    )
    user32.PostMessageW.restype = wintypes.BOOL
    position = ((y & 0xFFFF) << 16) | (x & 0xFFFF)

    if not user32.PostMessageW(window.handle, message, buttons, position):

        raise ctypes.WinError()


def swipe_window(window: NativeWindow, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 700, steps: int = 20,) -> None:
    """Envia à janela do QEMU um arraste gradual em coordenadas do cliente."""

    steps = max(2, steps)
    interval = max(0, duration_ms) / 1000 / steps
    post_mouse_message(window, WM_LBUTTONDOWN, x1, y1, MK_LBUTTON)

    for index in range(1, steps):

        x = x1 + (x2 - x1) * index // steps
        y = y1 + (y2 - y1) * index // steps
        time.sleep(interval)
        post_mouse_message(window, WM_MOUSEMOVE, x, y, MK_LBUTTON)

    time.sleep(interval)
    post_mouse_message(window, WM_LBUTTONUP, x2, y2)
