from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from imgui_bundle import ImVec2, icons_fontawesome_4 as fa, imgui, portable_file_dialogs as pfd

from gui.imgui_theme import palette
from gui.views.common import TABLE_FLAGS, format_bytes, one_line

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp
    from gui.research_tools import ResearchToolSpec
    from gui.store import InstanceRecord


def render(app: HarmonyEmulatorApp, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

    if not app._begin_modal("Research Tool", (1160.0, 760.0)):

        return

    active = app._is_active(instance)
    snapshot = app.process_snapshot

    imgui.text(spec.title)
    imgui.text_colored(

        palette(app.dark)["muted"],
        "Inspect guest processes and load thread or descriptor details through the active HDC endpoint.",

    )
    summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4
    summary_height = 120.0 if summary_columns == 2 else 72.0
    imgui.begin_child(

        "process-summary",
        (0.0, summary_height),
        imgui.ChildFlags_.borders,

    )
    values = (

        ("INSTANCE", instance.name),
        ("PROCESSES", f"{len(snapshot.processes):,}" if snapshot is not None else "-"),
        ("THREADS", f"{snapshot.total_threads:,}" if snapshot is not None else "-"),
        ("RESIDENT MEMORY", format_bytes(snapshot.total_rss) if snapshot is not None else "-"),

    )

    if imgui.begin_table("process-summary-values", summary_columns):

        for index, (label, value) in enumerate(values):

            if index % summary_columns == 0:

                imgui.table_next_row()

            imgui.table_set_column_index(index % summary_columns)
            imgui.text_colored(palette(app.dark)["muted"], label)
            imgui.text(one_line(value, 48))

        imgui.end_table()

    imgui.end_child()

    filter_width = max(180.0, imgui.get_content_region_avail().x - 306.0)
    imgui.set_next_item_width(filter_width)
    changed, app.research_filter = imgui.input_text_with_hint(

        "##process-filter",
        spec.filter_hint,
        app.research_filter,

    )
    imgui.same_line()
    imgui.set_next_item_width(180.0)
    option_changed, app.research_option = imgui.combo(

        "##process-state",
        app.research_option,
        spec.options,

    )
    imgui.same_line()
    imgui.begin_disabled(app.process_busy or not active)

    if imgui.button(f"{fa.ICON_FA_SYNC}  Refresh", (108.0, 0.0)):

        app._load_processes()

    imgui.end_disabled()

    if changed or option_changed:

        app._filter_processes(spec)

    table_height = max(200.0, imgui.get_content_region_avail().y - 246.0)

    if imgui.begin_table(

        "process-results",
        len(spec.columns),
        TABLE_FLAGS,
        (0.0, table_height),

    ):

        widths = (0.55, 0.9, 1.8, 0.7, 0.9, 0.7, 1.0)

        for column, column_width in zip(spec.columns, widths):

            imgui.table_setup_column(

                column,
                imgui.TableColumnFlags_.width_stretch,
                column_width,

            )

        imgui.table_headers_row()
        clipper = imgui.ListClipper()
        clipper.begin(len(app.processes_filtered))

        while clipper.step():

            for index in range(clipper.display_start, clipper.display_end):

                process = app.processes_filtered[index]
                imgui.table_next_row()
                imgui.table_next_column()
                selected = (

                    app.process_selected is not None
                    and app.process_selected.pid == process.pid

                )
                clicked, _ = imgui.selectable(

                    f"{process.pid}##process-{process.pid}",
                    selected,
                    imgui.SelectableFlags_.span_all_columns,
                    ImVec2(0.0, 24.0),

                )

                if clicked:

                    app.process_selected = process
                    app.process_details = None
                    app._load_process_details(process)

                imgui.table_next_column()
                imgui.text(process.user)
                imgui.table_next_column()
                imgui.text(process.name)

                if imgui.is_item_hovered():

                    imgui.set_tooltip(process.command)

                imgui.table_next_column()
                imgui.text(f"{process.cpu_percent:.1f}%")
                imgui.table_next_column()
                imgui.text(format_bytes(process.rss_bytes))
                imgui.table_next_column()
                imgui.text(str(process.threads))
                imgui.table_next_column()
                imgui.text(process.state_name)

        imgui.end_table()

    if app.process_error:

        imgui.text_colored(

            palette(app.dark)["error"],
            one_line(app.process_error, 160),

        )

    elif app.process_busy:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "Reading processes from the guest...",

        )

    elif snapshot is not None:

        imgui.text_colored(

            palette(app.dark)["muted"],
            f"Showing {len(app.processes_filtered):,} of {len(snapshot.processes):,} processes from {snapshot.users:,} users",

        )

    elif not active:

        imgui.text_colored(

            palette(app.dark)["error"],
            "Start this instance before inspecting processes.",

        )

    else:

        imgui.text_colored(palette(app.dark)["muted"], spec.empty_detail)

    app._render_process_details()

    selected = app.process_selected
    imgui.begin_disabled(

        selected is None
        or app.process_details_busy
        or not active

    )

    if imgui.button(f"{fa.ICON_FA_SEARCH}  Inspect", (94.0, 30.0)) and selected is not None:

        app._load_process_details(selected)

    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(snapshot is None or app.process_busy)

    if imgui.button("Export CSV", (92.0, 30.0)) and snapshot is not None:

        destination = Path.home() / "Downloads" / "harmony-processes.csv"
        app.file_dialog = pfd.save_file(

            "Export process listing",
            str(destination),

        )
        app.file_dialog_target = ("process-index", "export")

    imgui.end_disabled()
    imgui.same_line(app._right_x(78.0))

    if imgui.button("Close", (78.0, 30.0)):

        app._close_modal()

    imgui.end_popup()


def render_details(app: HarmonyEmulatorApp,) -> None:

    imgui.begin_child(

        "process-details",
        (0.0, 154.0),
        imgui.ChildFlags_.borders,

    )
    details = app.process_details
    selected = app.process_selected

    if app.process_details_busy:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "Loading process details...",

        )

    elif details is None:

        message = "Select a process to inspect its threads and file descriptors."

        if selected is not None:

            message = f"No details loaded for {selected.name} ({selected.pid})."

        imgui.text_colored(palette(app.dark)["muted"], message)

    elif imgui.begin_tab_bar("process-detail-tabs"):

        visible, _ = imgui.begin_tab_item("Summary")

        if visible:

            imgui.text(

                f"{details.name}  |  PID {details.pid}  |  "
                f"{len(details.threads):,} threads  |  "
                f"{len(details.descriptors):,} descriptors  |  "
                f"{details.map_count:,} mappings"

            )
            imgui.separator()
            imgui.text_colored(palette(app.dark)["muted"], "COMMAND")
            imgui.text_wrapped(details.command or "Unavailable")
            imgui.text_colored(

                palette(app.dark)["muted"],
                f"Executable: {details.executable or 'Unavailable'}",

            )
            imgui.text_colored(

                palette(app.dark)["muted"],
                f"Working directory: {details.cwd or 'Unavailable'}",

            )
            imgui.text_colored(

                palette(app.dark)["muted"],
                f"Security context: {details.context or 'Unavailable'}",

            )
            imgui.end_tab_item()

        visible, _ = imgui.begin_tab_item(f"Threads ({len(details.threads):,})")

        if visible:

            if imgui.begin_table(

                "process-threads",
                4,
                TABLE_FLAGS,
                (0.0, 106.0),

            ):

                for column in ("TID", "NAME", "STATE", "CPU TIME"):

                    imgui.table_setup_column(

                        column,
                        imgui.TableColumnFlags_.width_stretch,

                    )

                imgui.table_headers_row()

                for thread in details.threads:

                    imgui.table_next_row()
                    imgui.table_next_column()
                    imgui.text(str(thread.tid))
                    imgui.table_next_column()
                    imgui.text(thread.name)
                    imgui.table_next_column()
                    imgui.text(thread.state_name)
                    imgui.table_next_column()
                    imgui.text(f"{thread.cpu_seconds:.3f} s")

                imgui.end_table()

            imgui.end_tab_item()

        visible, _ = imgui.begin_tab_item(

            f"Descriptors ({len(details.descriptors):,})"

        )

        if visible:

            if imgui.begin_table(

                "process-descriptors",
                2,
                TABLE_FLAGS,
                (0.0, 106.0),

            ):

                imgui.table_setup_column(

                    "FD",
                    imgui.TableColumnFlags_.width_fixed,
                    70.0,

                )
                imgui.table_setup_column(

                    "TARGET",
                    imgui.TableColumnFlags_.width_stretch,

                )
                imgui.table_headers_row()

                for descriptor in details.descriptors:

                    imgui.table_next_row()
                    imgui.table_next_column()
                    imgui.text(str(descriptor.number))
                    imgui.table_next_column()
                    imgui.text(one_line(descriptor.target, 160))

                    if imgui.is_item_hovered():

                        imgui.set_tooltip(descriptor.target)

                imgui.end_table()

            imgui.end_tab_item()

        imgui.end_tab_bar()

    imgui.end_child()

