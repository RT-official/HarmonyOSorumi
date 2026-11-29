from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from imgui_bundle import icons_fontawesome_4 as fa, imgui, portable_file_dialogs as pfd

from gui.imgui_theme import palette
from gui.views.common import TABLE_FLAGS, one_line

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp
    from gui.research_tools import ResearchToolSpec
    from gui.store import InstanceRecord


def render(app: HarmonyEmulatorApp, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

    display = imgui.get_io().display_size
    size = (

        min(1180.0, max(760.0, display.x - 32.0)),
        min(760.0, max(620.0, display.y - 48.0)),

    )

    if not app._begin_modal("Research Tool", size):

        return

    active = app._is_active(instance)
    snapshot = app.harmony_logs
    levels = ("All levels", "DEBUG", "INFO", "WARN", "ERROR", "FATAL")

    imgui.text(spec.title)
    imgui.text_colored(

        palette(app.dark)["muted"],
        "Stream application, service and kernel messages through the active HDC endpoint.",

    )
    imgui.begin_child("harmony-log-summary", (0.0, 72.0), imgui.ChildFlags_.borders)
    values = (

        ("INSTANCE", instance.name),
        ("STATE", snapshot.state),
        ("RECEIVED", f"{snapshot.received:,}"),
        ("DROPPED", f"{snapshot.dropped:,}"),

    )
    width = max(170.0, imgui.get_content_region_avail().x / 4.0)

    for index, (label, value) in enumerate(values):

        imgui.begin_group()
        imgui.text_colored(palette(app.dark)["muted"], label)
        imgui.text(value)
        imgui.end_group()

        if index < 3:

            imgui.same_line((index + 1) * width)

    imgui.end_child()

    available = imgui.get_content_region_avail().x
    imgui.set_next_item_width(max(220.0, available - 554.0))
    changed, app.research_filter = imgui.input_text_with_hint(

        "##harmony-log-filter",
        spec.filter_hint,
        app.research_filter,

    )
    imgui.same_line()
    imgui.set_next_item_width(142.0)
    source_changed, app.research_option = imgui.combo(

        "##harmony-log-source",
        app.research_option,
        spec.options,

    )
    imgui.same_line()
    imgui.set_next_item_width(126.0)
    level_changed, app.harmony_log_level = imgui.combo(

        "##harmony-log-level",
        app.harmony_log_level,
        levels,

    )
    imgui.same_line()

    if snapshot.state in {"Stopped", "Failed"}:

        imgui.begin_disabled(not active)

        if app._primary_button(f"{fa.ICON_FA_PLAY}  Start", (82.0, 0.0)):

            app._start_harmony_logs(spec.options[app.research_option])

        imgui.end_disabled()

    elif snapshot.state == "Paused":

        if app._primary_button(f"{fa.ICON_FA_PLAY}  Resume", (92.0, 0.0)):

            app.backend.resume_harmony_logs()
            app.harmony_logs_dirty = True

    else:

        if imgui.button(f"{fa.ICON_FA_PAUSE}  Pause", (88.0, 0.0)):

            app.backend.pause_harmony_logs()
            app.harmony_logs_dirty = True

    imgui.same_line()
    imgui.begin_disabled(snapshot.state in {"Stopped", "Stopping"})

    if imgui.button(f"{fa.ICON_FA_STOP}  Stop", (78.0, 0.0)):

        app._stop_harmony_logs()

    imgui.end_disabled()

    if changed or source_changed or level_changed:

        app._filter_harmony_logs(spec, levels)

    if not active:

        imgui.text_colored(

            palette(app.dark)["error"],
            "Start this instance before streaming HarmonyOS logs.",

        )

    elif snapshot.error or app.harmony_log_error:

        imgui.text_colored(

            palette(app.dark)["error"],
            one_line(snapshot.error or app.harmony_log_error, 170),

        )

    else:

        sources = ", ".join(snapshot.sources) if snapshot.sources else "No active source"
        imgui.text_colored(

            palette(app.dark)["muted"],
            f"Showing {len(app.harmony_logs_filtered):,} events  |  {sources}",

        )

    table_height = max(260.0, imgui.get_content_region_avail().y - 80.0)

    if imgui.begin_table("harmony-log-events", 5, TABLE_FLAGS, (0.0, table_height)):

        imgui.table_setup_scroll_freeze(0, 1)
        imgui.table_setup_column("TIME", imgui.TableColumnFlags_.width_fixed, 150.0)
        imgui.table_setup_column("LEVEL", imgui.TableColumnFlags_.width_fixed, 72.0)
        imgui.table_setup_column("PID", imgui.TableColumnFlags_.width_fixed, 72.0)
        imgui.table_setup_column("TAG", imgui.TableColumnFlags_.width_stretch, 160.0)
        imgui.table_setup_column("MESSAGE", imgui.TableColumnFlags_.width_stretch, 520.0)
        imgui.table_headers_row()
        clipper = imgui.ListClipper()
        clipper.begin(len(app.harmony_logs_filtered))

        while clipper.step():

            for index in range(clipper.display_start, clipper.display_end):

                event = app.harmony_logs_filtered[index]
                imgui.table_next_row()
                imgui.table_next_column()
                imgui.text(event.timestamp)
                imgui.table_next_column()
                app._harmony_log_level_text(event.level)
                imgui.table_next_column()
                imgui.text(str(event.pid) if event.pid else "-")
                imgui.table_next_column()
                imgui.text(f"{event.source}/{event.tag}")

                if imgui.is_item_hovered():

                    imgui.set_tooltip(f"{event.domain}  |  TID {event.tid}")

                imgui.table_next_column()
                imgui.text(one_line(event.message, 240))

                if imgui.is_item_hovered():

                    imgui.set_tooltip(event.message)

        if app.harmony_logs_auto_scroll and len(app.harmony_logs_filtered) > app.harmony_logs_rendered_count:

            imgui.set_scroll_here_y(1.0)

        app.harmony_logs_rendered_count = len(app.harmony_logs_filtered)
        imgui.end_table()

    _, app.harmony_logs_auto_scroll = imgui.checkbox("Auto-scroll", app.harmony_logs_auto_scroll)
    imgui.same_line()

    if imgui.button("Clear", (72.0, 30.0)):

        app.backend.clear_harmony_logs()
        app.harmony_logs_dirty = True

    imgui.same_line()
    imgui.begin_disabled(not app.harmony_logs_filtered)

    if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export CSV", (108.0, 30.0)):

        destination = Path.home() / "Downloads" / "harmony-logs.csv"
        app.file_dialog = pfd.save_file("Export HarmonyOS logs", str(destination))
        app.file_dialog_target = ("harmony-logs", "export")

    imgui.end_disabled()
    imgui.same_line(app._right_x(78.0))

    if imgui.button("Close", (78.0, 30.0)):

        app._close_modal()

    imgui.end_popup()


def render_level(app: HarmonyEmulatorApp, level: str,) -> None:

    colors = {

        "DEBUG": palette(app.dark)["muted"],
        "INFO": palette(app.dark)["info"],
        "WARN": palette(app.dark)["warning"],
        "ERROR": palette(app.dark)["error"],
        "FATAL": palette(app.dark)["error"],

    }
    imgui.text_colored(colors.get(level, palette(app.dark)["text"]), level)
