from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from imgui_bundle import icons_fontawesome_4 as fa, imgui, portable_file_dialogs as pfd

from gui.imgui_theme import palette
from gui.views.common import TABLE_FLAGS

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp
    from gui.research_tools import ResearchToolSpec
    from gui.store import InstanceRecord


def render(app: HarmonyEmulatorApp, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

    if not app._begin_modal("Research Tool", (1180.0, 760.0)):

        return

    active = app._is_active(instance)
    trace = app.syscall_trace
    capturing = trace.state in {"Starting", "Running", "Paused", "Stopping"}

    imgui.text(spec.title)
    imgui.text_colored(

        palette(app.dark)["muted"],
        "Stream Linux x86_64 syscall entry and exit events from the guest tracefs instance.",

    )
    imgui.begin_child(

        "syscall-summary",
        (0.0, 72.0),
        imgui.ChildFlags_.borders,

    )
    values = (

        ("INSTANCE", instance.name),
        ("PROVIDER", "tracefs / raw_syscalls / 362 signatures"),
        ("STATE", trace.state),
        ("EVENTS", f"{trace.received:,} received  |  {trace.dropped:,} dropped"),

    )
    width = max(180.0, imgui.get_content_region_avail().x / 4.0)

    for index, (label, value) in enumerate(values):

        imgui.begin_group()
        imgui.text_colored(palette(app.dark)["muted"], label)

        if label == "STATE":

            app._status_text(value)

        else:

            imgui.text(value)

        imgui.end_group()

        if index < 3:

            imgui.same_line((index + 1) * width)

    imgui.end_child()
    imgui.begin_disabled(capturing)
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], "PROCESS")
    imgui.set_next_item_width(300.0)
    _, app.research_filter = imgui.input_text_with_hint(

        "##syscall-process",
        "All processes, PID or process name",
        app.research_filter,

    )
    imgui.end_group()
    imgui.same_line()
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], "CATEGORY")
    imgui.set_next_item_width(190.0)
    _, app.research_option = imgui.combo(

        "##syscall-category",
        app.research_option,
        spec.options,

    )
    imgui.end_group()
    imgui.end_disabled()
    imgui.same_line()

    if not capturing:

        imgui.begin_disabled(not active)

        if app._primary_button(f"{fa.ICON_FA_PLAY}  Start Trace", (126.0, 0.0)) and active:

            app._start_syscall_trace()

        imgui.end_disabled()

    else:

        if trace.state == "Paused":

            if imgui.button(f"{fa.ICON_FA_PLAY}  Resume", (98.0, 0.0)):

                app.backend.resume_syscall_trace()
                app._mark_syscall_trace_dirty()

        elif trace.state == "Running":

            if imgui.button(f"{fa.ICON_FA_PAUSE}  Pause", (98.0, 0.0)):

                app.backend.pause_syscall_trace()
                app._mark_syscall_trace_dirty()

        else:

            imgui.begin_disabled()
            imgui.button(trace.state, (98.0, 0.0))
            imgui.end_disabled()

        imgui.same_line()

        if imgui.button(f"{fa.ICON_FA_STOP}  Stop", (82.0, 0.0)):

            app._stop_syscall_trace()

    if not active and not capturing:

        imgui.text_colored(

            palette(app.dark)["error"],
            "Start this instance before opening a trace session.",

        )

    elif trace.error:

        imgui.text_colored(palette(app.dark)["error"], trace.error)

    else:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "Known arguments, flags, pathnames, results and errno values are decoded. "
            "Hover arguments to inspect raw registers.",

        )

    rows = trace.events[-5000:]
    table_height = max(260.0, imgui.get_content_region_avail().y - 78.0)

    if imgui.begin_table(

        "syscall-results",
        7,
        TABLE_FLAGS,
        (0.0, table_height),

    ):

        imgui.table_setup_scroll_freeze(0, 1)
        imgui.table_setup_column(

            "TIMESTAMP",
            imgui.TableColumnFlags_.width_fixed,
            108.0,

        )
        imgui.table_setup_column(

            "PROCESS",
            imgui.TableColumnFlags_.width_fixed,
            150.0,

        )
        imgui.table_setup_column(

            "PID / TID",
            imgui.TableColumnFlags_.width_fixed,
            112.0,

        )
        imgui.table_setup_column(

            "SYSCALL",
            imgui.TableColumnFlags_.width_fixed,
            150.0,

        )
        imgui.table_setup_column(

            "ARGUMENTS",
            imgui.TableColumnFlags_.width_stretch,
            320.0,

        )
        imgui.table_setup_column(

            "RESULT",
            imgui.TableColumnFlags_.width_fixed,
            82.0,

        )
        imgui.table_setup_column(

            "DURATION",
            imgui.TableColumnFlags_.width_fixed,
            88.0,

        )
        imgui.table_headers_row()
        clipper = imgui.ListClipper()
        clipper.begin(len(rows))

        while clipper.step():

            for index in range(clipper.display_start, clipper.display_end):

                event = rows[index]
                imgui.table_next_row()
                imgui.table_next_column()
                imgui.text(f"{event.timestamp:.6f}")
                imgui.table_next_column()
                imgui.text(event.process)
                imgui.table_next_column()
                imgui.text(f"{event.pid} / {event.tid}")
                imgui.table_next_column()
                imgui.text(event.name)
                imgui.table_next_column()
                imgui.text(event.arguments_text())

                if imgui.is_item_hovered():

                    imgui.set_tooltip(

                        f"Decoded\n{event.arguments_text()}\n\n"
                        f"Raw registers\n{event.raw_arguments_text()}"

                    )

                imgui.table_next_column()
                imgui.text(event.result_text())
                imgui.table_next_column()
                imgui.text(

                    "..."
                    if event.duration_us is None
                    else f"{event.duration_us:.1f} us"

                )

        if app.syscall_auto_scroll and trace.received != app.syscall_rendered_count:

            imgui.set_scroll_here_y(1.0)
            app.syscall_rendered_count = trace.received

        imgui.end_table()

    _, app.syscall_auto_scroll = imgui.checkbox(

        "Auto-scroll",
        app.syscall_auto_scroll,

    )
    imgui.same_line()

    if imgui.button("Clear"):

        app.backend.clear_syscall_trace()
        app._mark_syscall_trace_dirty()

    imgui.same_line(app._right_x(184.0))
    imgui.begin_disabled(not trace.events)

    if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export CSV", (104.0, 30.0)):

        destination = (

            app.root
            / "runtime"
            / "gui"
            / "exports"
            / f"syscalls-{datetime.now():%Y%m%d-%H%M%S}.csv"

        )
        app.file_dialog = pfd.save_file(

            "Export syscall trace",
            str(destination),

        )
        app.file_dialog_target = ("syscalls", "export")

    imgui.end_disabled()
    imgui.same_line()

    if imgui.button("Close", (72.0, 30.0)):

        app._close_modal()

    imgui.end_popup()
