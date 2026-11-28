from __future__ import annotations

from typing import TYPE_CHECKING

from imgui_bundle import icons_fontawesome_4 as fa, imgui

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp


def render(app: HarmonyEmulatorApp,) -> None:

    if not app._begin_modal("Logs", (980.0, 680.0)):

        return

    sources = ("QEMU", "Serial", "Bootstrap")
    changed, app.log_source = imgui.combo("Source", app.log_source, sources)

    if changed:

        app._load_log()

    imgui.same_line()

    if imgui.button(f"{fa.ICON_FA_SYNC}  Refresh"):

        app._load_log()

    imgui.same_line()

    if imgui.button(f"{fa.ICON_FA_COPY}  Copy"):

        imgui.set_clipboard_text(app.log_text)
        app._toast("Log copied", "success")

    imgui.input_text_multiline(

        "##log-output",
        app.log_text,
        (-1.0, -48.0),
        imgui.InputTextFlags_.read_only,

    )

    if imgui.button("Close", (90.0, 32.0)):

        app._close_modal()

    imgui.end_popup()

