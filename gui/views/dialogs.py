from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Callable

from imgui_bundle import imgui

from gui.imgui_theme import palette
from gui.research_tools import ResearchToolSpec
from gui.store import InstanceRecord

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp


def render(app: HarmonyEmulatorApp,) -> None:

    if app.modal_name is None:

        return

    if app.modal_pending:

        imgui.open_popup(app.modal_name)
        app.modal_pending = False

    renderers: dict[str, Callable[[], None]] = {

        "Instance": app._render_instance_modal,
        "Download Image": app._render_download_modal,
        "Delete Instance": app._render_delete_modal,
        "Clear Activity": app._render_clear_activity_modal,
        "Logs": app._render_logs_modal,
        "HDC Shell": app._render_shell_modal,
        "Research Tool": app._render_research_modal,

    }
    renderer = renderers.get(app.modal_name)

    if renderer is not None:

        renderer()


def begin(app: HarmonyEmulatorApp, name: str, size: tuple[float, float],) -> bool:

    viewport = imgui.get_main_viewport()
    available_width = max(1.0, viewport.work_size.x - 32.0)
    available_height = max(1.0, viewport.work_size.y - 32.0)
    modal_size = (

        min(size[0], available_width),
        min(size[1], available_height),

    )
    imgui.set_next_window_size(modal_size, imgui.Cond_.appearing)
    visible, opened = imgui.begin_popup_modal(

        name,
        True,
        imgui.WindowFlags_.no_collapse,

    )

    if visible and app.mcp_close_pending and name == 'Research Tool':
        app.mcp_close_pending = False
        app._close_modal()
        imgui.end_popup()
        return False

    if opened is False:

        payload = app.modal_payload

        if (

            name == "Research Tool"
            and isinstance(payload, tuple)
            and bool(payload)
            and isinstance(payload[0], ResearchToolSpec)
            and payload[0].key == "recording"

        ):

            if app.input_recording.state in {"Starting", "Running", "Stopping"}:

                app._stop_input_recording()

            if app.screen_recording.state in {"Starting", "Recording", "Stopping"}:

                app._stop_screen_recording()

        app.modal_name = None
        app.modal_payload = None

    return visible


def render_delete(app: HarmonyEmulatorApp,) -> None:

    if not app._begin_modal("Delete Instance", (470.0, 220.0)):

        return

    instance: InstanceRecord = app.modal_payload
    imgui.text("Delete instance")
    imgui.separator()
    imgui.text_wrapped(

        f"Delete '{instance.name}' and its private QCOW2 disks? The installed HarmonyOS image will be preserved."

    )
    runtime = app.backend.runtime_snapshot()
    app.status_snapshot = runtime
    active = (

        runtime.running
        and Path(runtime.config).resolve() == Path(instance.config).resolve()

    )

    if active:

        imgui.text_colored(

            palette(app.dark)["error"],
            "Stop this instance before deleting it.",

        )

    imgui.set_cursor_pos_y(

        max(imgui.get_cursor_pos_y(), imgui.get_window_height() - 64.0)

    )

    if imgui.button("Cancel", (90.0, 32.0)):

        app._close_modal()

    imgui.same_line()
    imgui.begin_disabled(active)

    if app._primary_button("Delete", (90.0, 32.0)):

        app._delete_instance(instance)

    imgui.end_disabled()

    if app.modal_error:

        imgui.text_colored(palette(app.dark)["error"], app.modal_error)

    imgui.end_popup()


def render_clear_activity(app: HarmonyEmulatorApp,) -> None:

    if not app._begin_modal("Clear Activity", (430.0, 190.0)):

        return

    imgui.text("Clear activity history?")
    imgui.text_colored(

        palette(app.dark)["muted"],
        "This removes the local event list from the manager.",

    )
    imgui.set_cursor_pos_y(

        max(imgui.get_cursor_pos_y(), imgui.get_window_height() - 64.0)

    )

    if imgui.button("Cancel", (90.0, 32.0)):

        app._close_modal()

    imgui.same_line()

    if app._primary_button("Clear", (90.0, 32.0)):

        app._clear_activity()

    imgui.end_popup()
