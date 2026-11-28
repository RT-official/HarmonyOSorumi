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
    snapshot = app.kernel_events
    capturing = snapshot.state in {"Starting", "Running", "Paused", "Stopping"}
    category = spec.options[app.research_option]
    rows = tuple(

        event
        for event in snapshot.events
        if event.matches(app.research_filter, category)

    )[-5000:]

    imgui.text(spec.title)
    imgui.text_colored(

        palette(app.dark)["muted"],
        "Stream process, memory, Binder IPC and driver tracepoints from an isolated tracefs instance.",

    )
    imgui.begin_child(

        "kernel-event-summary",
        (0.0, 72.0),
        imgui.ChildFlags_.borders,

    )
    values = (

        ("INSTANCE", instance.name),
        ("PROVIDER", f"tracefs / {len(snapshot.enabled_events)} tracepoints"),
        ("STATE", snapshot.state),
        ("EVENTS", f"{snapshot.received:,} received  |  {snapshot.dropped:,} dropped"),

    )
    summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4

    if imgui.begin_table("kernel-event-summary-values", summary_columns):

        for index, (label, value) in enumerate(values):

            if index % summary_columns == 0:

                imgui.table_next_row()

            imgui.table_set_column_index(index % summary_columns)
            imgui.text_colored(palette(app.dark)["muted"], label)

            if label == "STATE":

                app._status_text(value)

            else:

                imgui.text(value)

        imgui.end_table()

    imgui.end_child()
    imgui.begin_disabled(capturing)
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], "EVENT OR PROCESS")
    imgui.set_next_item_width(340.0)
    _, app.research_filter = imgui.input_text_with_hint(

        "##kernel-event-filter",
        "All events, PID or process name",
        app.research_filter,

    )
    imgui.end_group()
    imgui.same_line()
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], "CATEGORY")
    imgui.set_next_item_width(180.0)
    _, app.research_option = imgui.combo(

        "##kernel-event-category",
        app.research_option,
        spec.options,

    )
    imgui.end_group()
    imgui.end_disabled()
    imgui.same_line()

    if not capturing:

        imgui.begin_disabled(not active)

        if app._primary_button(f"{fa.ICON_FA_PLAY}  Start Monitor", (136.0, 0.0)):

            app._start_kernel_events()

        imgui.end_disabled()

    else:

        if snapshot.state == "Paused":

            if imgui.button(f"{fa.ICON_FA_PLAY}  Resume", (98.0, 0.0)):

                app.backend.resume_kernel_events()
                app._mark_kernel_events_dirty()

        elif snapshot.state == "Running":

            if imgui.button(f"{fa.ICON_FA_PAUSE}  Pause", (98.0, 0.0)):

                app.backend.pause_kernel_events()
                app._mark_kernel_events_dirty()

        else:

            imgui.begin_disabled()
            imgui.button(snapshot.state, (98.0, 0.0))
            imgui.end_disabled()

        imgui.same_line()

        if imgui.button(f"{fa.ICON_FA_STOP}  Stop", (82.0, 0.0)):

            app._stop_kernel_events()

    if not active and not capturing:

        imgui.text_colored(

            palette(app.dark)["error"],
            "Start this instance before opening a kernel event session.",

        )

    elif snapshot.error:

        imgui.text_colored(palette(app.dark)["error"], snapshot.error)

    else:

        imgui.text_colored(

            palette(app.dark)["muted"],
            f"Showing {len(rows):,} events. Numeric process filters are applied through set_event_pid.",

        )

    table_height = max(260.0, imgui.get_content_region_avail().y - 78.0)

    if imgui.begin_table(

        "kernel-event-results",
        7,
        TABLE_FLAGS,
        (0.0, table_height),

    ):

        imgui.table_setup_scroll_freeze(0, 1)
        imgui.table_setup_column("TIMESTAMP", imgui.TableColumnFlags_.width_fixed, 108.0)
        imgui.table_setup_column("CPU", imgui.TableColumnFlags_.width_fixed, 48.0)
        imgui.table_setup_column("PROCESS", imgui.TableColumnFlags_.width_fixed, 150.0)
        imgui.table_setup_column("PID / TID", imgui.TableColumnFlags_.width_fixed, 110.0)
        imgui.table_setup_column("CATEGORY", imgui.TableColumnFlags_.width_fixed, 84.0)
        imgui.table_setup_column("EVENT", imgui.TableColumnFlags_.width_fixed, 210.0)
        imgui.table_setup_column("DETAIL", imgui.TableColumnFlags_.width_stretch, 360.0)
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
                imgui.text(str(event.cpu))
                imgui.table_next_column()
                imgui.text(event.process)
                imgui.table_next_column()
                imgui.text(f"{event.pid} / {event.tid}")
                imgui.table_next_column()
                imgui.text(event.category)
                imgui.table_next_column()
                imgui.text(event.name)
                imgui.table_next_column()
                imgui.text(event.detail)

                if imgui.is_item_hovered():

                    imgui.set_tooltip(event.detail)

        if app.kernel_events_auto_scroll and len(snapshot.events) != app.kernel_events_rendered_count:

            imgui.set_scroll_here_y(1.0)
            app.kernel_events_rendered_count = len(snapshot.events)

        imgui.end_table()

    _, app.kernel_events_auto_scroll = imgui.checkbox(

        "Auto-scroll",
        app.kernel_events_auto_scroll,

    )
    imgui.same_line()

    if imgui.button("Clear"):

        app.backend.clear_kernel_events()
        app._mark_kernel_events_dirty()

    imgui.same_line(app._right_x(184.0))
    imgui.begin_disabled(not rows)

    if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export CSV", (104.0, 30.0)):

        destination = (

            app.root
            / "runtime"
            / "gui"
            / "exports"
            / f"kernel-events-{datetime.now():%Y%m%d-%H%M%S}.csv"

        )
        app.file_dialog = pfd.save_file("Export kernel events", str(destination))
        app.file_dialog_target = ("kernel-events", "export")

    imgui.end_disabled()
    imgui.same_line()

    if imgui.button("Close", (72.0, 30.0)):

        app._close_modal()

    imgui.end_popup()

