from __future__ import annotations

from typing import TYPE_CHECKING

from imgui_bundle import imgui

from gui.imgui_theme import palette

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp


def render(app: HarmonyEmulatorApp,) -> None:

    if not app._begin_modal("HDC Shell", (960.0, 700.0)):

        return

    connected = app.tool_status["hdc"]
    color = (

        palette(app.dark)["success"]
        if connected in {"Connected", "Ready"}
        else palette(app.dark)["warning"]
        if connected in {"Starting", "Waiting"}
        else palette(app.dark)["error"]

    )
    imgui.text_colored(color, f"*  {connected.upper()}")
    imgui.same_line()
    imgui.text_colored(

        palette(app.dark)["muted"],
        f"TARGET  127.0.0.1:{app.status_snapshot.hdc_port}",

    )
    imgui.same_line(app._right_x(220.0))
    imgui.text(f"CWD  {app.shell_cwd}")
    output_height = max(260.0, imgui.get_content_region_avail().y - 112.0)
    imgui.push_style_color(imgui.Col_.child_bg, (0.025, 0.03, 0.035, 1.0))
    imgui.push_style_color(imgui.Col_.text, (0.92, 0.94, 0.96, 1.0))
    imgui.begin_child(

        "##shell-output",
        (-1.0, output_height),
        imgui.ChildFlags_.borders,
        imgui.WindowFlags_.horizontal_scrollbar,

    )
    imgui.text_unformatted(app.shell_output[-app.MAX_SHELL_OUTPUT:])

    if app.shell_scroll_pending:

        imgui.set_scroll_here_y(1.0)
        app.shell_scroll_pending = False

    imgui.end_child()
    imgui.pop_style_color(2)
    imgui.text_colored(

        palette(app.dark)["success"],
        f"root@harmony:{app.shell_cwd} #",

    )
    imgui.same_line()
    imgui.set_next_item_width(-78.0)
    imgui.begin_disabled(app.shell_busy)
    submitted, app.shell_command = imgui.input_text_with_hint(

        "##shell-command",
        "Enter an HDC shell command",
        app.shell_command,
        imgui.InputTextFlags_.enter_returns_true,

    )
    imgui.same_line()
    run = app._primary_button("Run", (68.0, 0.0))
    imgui.end_disabled()

    if run or submitted:

        app._run_shell()

    if imgui.button("Clear"):

        app.shell_output = ""

    imgui.same_line()

    if imgui.button("Copy Output"):

        imgui.set_clipboard_text(app.shell_output)
        app._toast("Shell output copied", "success")

    imgui.same_line()

    if imgui.button("Close"):

        app._close_modal()

    if app.shell_busy:

        imgui.same_line()
        imgui.text_colored(palette(app.dark)["muted"], "Running command...")

    imgui.end_popup()

