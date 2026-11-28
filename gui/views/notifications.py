from __future__ import annotations

from typing import TYPE_CHECKING
import time

from imgui_bundle import imgui

from gui.imgui_theme import palette

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp


def render(app: HarmonyEmulatorApp,) -> None:

    now = time.monotonic()
    app.toasts = [toast for toast in app.toasts if toast[0] > now]

    if not app.toasts:

        return

    viewport = imgui.get_main_viewport()
    maximum_width = max(180.0, min(440.0, viewport.work_size.x - 36.0))
    content_width = max(

        imgui.calc_text_size(message).x for _expiration, _level, message in app.toasts

    )
    toast_width = min(maximum_width, max(280.0, content_width + 54.0))
    imgui.set_next_window_pos(

        (

            viewport.work_pos.x + viewport.work_size.x - 18.0,
            viewport.work_pos.y + 58.0,

        ),
        imgui.Cond_.always,
        (1.0, 0.0),

    )
    imgui.set_next_window_size((toast_width, 0.0), imgui.Cond_.always)
    imgui.set_next_window_bg_alpha(0.96)
    flags = (

        imgui.WindowFlags_.no_decoration
        | imgui.WindowFlags_.always_auto_resize
        | imgui.WindowFlags_.no_saved_settings
        | imgui.WindowFlags_.no_focus_on_appearing
        | imgui.WindowFlags_.no_nav

    )
    visible, _ = imgui.begin("##notifications", None, flags)

    if visible:

        for _expiration, level, message in app.toasts:

            color = (

                palette(app.dark)["success"]
                if level == "success"
                else palette(app.dark)["error"]
                if level == "error"
                else palette(app.dark)["info"]

            )
            imgui.text_colored(color, "*")
            imgui.same_line()
            imgui.text_wrapped(message)

    imgui.end()
