from __future__ import annotations

from typing import TYPE_CHECKING

from imgui_bundle import icons_fontawesome_4 as fa, imgui, portable_file_dialogs as pfd

from gui.imgui_theme import palette
from gui.memory_inspector import MAX_DUMP_SIZE
from gui.views.common import TABLE_FLAGS, format_bytes

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp
    from gui.research_tools import ResearchToolSpec
    from gui.store import InstanceRecord


def render(app: HarmonyEmulatorApp, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

    if not app._begin_modal("Research Tool", (1180.0, 760.0)):

        return

    active = app._is_active(instance)
    snapshot = app.memory_snapshot
    process_name = snapshot.process.name if snapshot is not None else "Not loaded"
    regions = app.memory_filtered_regions

    imgui.text(spec.title)
    imgui.text_colored(

        palette(app.dark)["muted"],
        "Inspect Linux process mappings and extract individual readable regions through HDC.",

    )
    imgui.begin_child(

        "memory-summary",
        (0.0, 72.0),
        imgui.ChildFlags_.borders,

    )
    values = (

        ("INSTANCE", instance.name),
        ("PROCESS", process_name),
        ("MAPPINGS", f"{len(snapshot.regions):,}" if snapshot is not None else "0"),
        ("MAPPED", format_bytes(snapshot.mapped_bytes) if snapshot is not None else "0 B"),

    )
    summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4

    if imgui.begin_table("memory-summary-values", summary_columns):

        for index, (label, value) in enumerate(values):

            if index % summary_columns == 0:

                imgui.table_next_row()

            imgui.table_set_column_index(index % summary_columns)
            imgui.text_colored(palette(app.dark)["muted"], label)
            imgui.text(value)

        imgui.end_table()

    imgui.end_child()
    imgui.begin_disabled(app.memory_busy or not active)
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], "PROCESS")
    imgui.set_next_item_width(360.0)
    labels = (

        tuple(process.label() for process in app.memory_processes)
        or ("No processes loaded",)

    )
    changed, app.memory_process_index = imgui.combo(

        "##memory-process",
        app.memory_process_index,
        labels,

    )

    if changed and app.memory_processes:

        process = app.memory_processes[app.memory_process_index]
        app.research_filter = str(process.pid)
        app.memory_snapshot = None
        app.memory_filtered_regions = ()
        app.memory_selected_region = None

    imgui.end_group()
    imgui.same_line()
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], "PERMISSIONS")
    imgui.set_next_item_width(180.0)
    filter_changed, app.research_option = imgui.combo(

        "##memory-permissions",
        app.research_option,
        spec.options,

    )

    if filter_changed:

        app._filter_memory_regions(spec)

    imgui.end_group()
    imgui.same_line()

    if imgui.button(f"{fa.ICON_FA_SYNC}  Processes", (112.0, 0.0)):

        app._load_memory_processes()

    imgui.same_line()
    imgui.begin_disabled(not app.memory_processes)

    if app._primary_button(f"{fa.ICON_FA_SEARCH}  Load Maps", (112.0, 0.0)):

        app._load_memory_maps()

    imgui.end_disabled()
    imgui.end_disabled()

    if not active:

        imgui.text_colored(

            palette(app.dark)["error"],
            "Start this instance before inspecting process memory.",

        )

    elif app.memory_error:

        imgui.text_colored(palette(app.dark)["error"], app.memory_error)

    elif app.memory_busy:

        imgui.text_colored(palette(app.dark)["muted"], app.memory_operation)

    elif snapshot is not None:

        imgui.text_colored(

            palette(app.dark)["muted"],
            (

                f"Showing {len(regions):,} of {len(snapshot.regions):,} mappings  |  "
                f"Readable: {format_bytes(snapshot.readable_bytes)}"

            ),

        )

    else:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "Select a process and load its current memory map.",

        )

    table_height = max(250.0, imgui.get_content_region_avail().y - 92.0)

    if imgui.begin_table(

        "memory-regions",
        6,
        TABLE_FLAGS,
        (0.0, table_height),

    ):

        imgui.table_setup_scroll_freeze(0, 1)
        imgui.table_setup_column(

            "START",
            imgui.TableColumnFlags_.width_fixed,
            132.0,

        )
        imgui.table_setup_column(

            "END",
            imgui.TableColumnFlags_.width_fixed,
            132.0,

        )
        imgui.table_setup_column(

            "PERMS",
            imgui.TableColumnFlags_.width_fixed,
            68.0,

        )
        imgui.table_setup_column(

            "SIZE",
            imgui.TableColumnFlags_.width_fixed,
            92.0,

        )
        imgui.table_setup_column(

            "OFFSET",
            imgui.TableColumnFlags_.width_fixed,
            108.0,

        )
        imgui.table_setup_column(

            "MODULE",
            imgui.TableColumnFlags_.width_stretch,
            320.0,

        )
        imgui.table_headers_row()
        clipper = imgui.ListClipper()
        clipper.begin(len(regions))

        while clipper.step():

            for index in range(clipper.display_start, clipper.display_end):

                region = regions[index]
                selected = region == app.memory_selected_region
                imgui.table_next_row()
                imgui.table_next_column()
                clicked, _ = imgui.selectable(

                    f"0x{region.start:016x}##memory-{region.start:x}-{index}",
                    selected,
                    imgui.SelectableFlags_.span_all_columns,

                )

                if clicked:

                    app.memory_selected_region = region

                imgui.table_next_column()
                imgui.text(f"0x{region.end:016x}")
                imgui.table_next_column()
                imgui.text(region.permissions)
                imgui.table_next_column()
                imgui.text(format_bytes(region.size))
                imgui.table_next_column()
                imgui.text(f"0x{region.offset:x}")
                imgui.table_next_column()
                imgui.text(region.module)

                if imgui.is_item_hovered() and region.path:

                    imgui.set_tooltip(region.path)

        imgui.end_table()

    selected = app.memory_selected_region

    if selected is not None:

        imgui.text_colored(

            palette(app.dark)["muted"],
            (

                f"Selected 0x{selected.start:x}-0x{selected.end:x}  |  "
                f"{selected.permissions}  |  {format_bytes(selected.size)}"

            ),

        )

    else:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "Select a mapping to enable region extraction.",

        )

    imgui.same_line(app._right_x(300.0))
    imgui.begin_disabled(snapshot is None or app.memory_busy)

    if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export Maps", (112.0, 30.0)):

        process = snapshot.process if snapshot is not None else None
        destination = (

            app.root
            / "runtime"
            / "gui"
            / "exports"
            / f"memory-maps-{process.pid if process else 0}.csv"

        )
        app.file_dialog = pfd.save_file(

            "Export memory maps",
            str(destination),

        )
        app.file_dialog_target = ("memory-maps", "export")

    imgui.end_disabled()
    imgui.same_line()
    dump_disabled = (

        snapshot is None
        or selected is None
        or not selected.readable
        or selected.size > MAX_DUMP_SIZE
        or app.memory_busy

    )
    imgui.begin_disabled(dump_disabled)

    if imgui.button(f"{fa.ICON_FA_SAVE}  Dump Region", (112.0, 30.0)):

        assert snapshot is not None
        assert selected is not None
        destination = (

            app.root
            / "runtime"
            / "gui"
            / "exports"
            / f"memory-{snapshot.process.pid}-{selected.start:x}-{selected.end:x}.bin"

        )
        app.file_dialog = pfd.save_file(

            "Dump memory region",
            str(destination),

        )
        app.file_dialog_target = ("memory-dump", "dump")

    imgui.end_disabled()

    if imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled) and dump_disabled:

        if selected is None:

            reason = "Select a memory mapping first"

        elif not selected.readable:

            reason = "The selected mapping is not readable"

        elif selected.size > MAX_DUMP_SIZE:

            reason = f"Region dumps are limited to {MAX_DUMP_SIZE // (1024 * 1024)} MiB"

        else:

            reason = "Wait for the current memory operation to finish"

        imgui.set_tooltip(reason)

    imgui.same_line()

    if imgui.button("Close", (68.0, 30.0)):

        app._close_modal()

    imgui.end_popup()

