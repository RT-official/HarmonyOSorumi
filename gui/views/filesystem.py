from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from imgui_bundle import ImVec2, icons_fontawesome_4 as fa, imgui, portable_file_dialogs as pfd

from gui.filesystem_explorer import FileSystemProvider
from gui.imgui_theme import palette
from gui.views.common import TABLE_FLAGS, format_bytes, one_line

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp
    from gui.research_tools import ResearchToolSpec
    from gui.store import InstanceRecord


def render(app: HarmonyEmulatorApp, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

    if not app._begin_modal("Research Tool", (1120.0, 720.0)):

        return

    active = app._is_active(instance)
    snapshot = app.filesystem_snapshot

    imgui.text(spec.title)
    imgui.text_colored(

        palette(app.dark)["muted"],
        "Browse guest directories and receive selected files through the active HDC endpoint.",

    )
    summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4
    summary_height = 120.0 if summary_columns == 2 else 72.0
    imgui.begin_child(

        "filesystem-summary",
        (0.0, summary_height),
        imgui.ChildFlags_.borders,

    )
    values = (

        ("INSTANCE", instance.name),
        ("PATH", snapshot.path if snapshot is not None else app.filesystem_path),
        ("ENTRIES", str(len(snapshot.entries)) if snapshot is not None else "-"),
        ("HDC", f"127.0.0.1:{instance.hdc_port}" if active else "Stopped"),

    )

    if imgui.begin_table("filesystem-summary-values", summary_columns):

        for index, (label, value) in enumerate(values):

            if index % summary_columns == 0:

                imgui.table_next_row()

            imgui.table_set_column_index(index % summary_columns)
            imgui.text_colored(palette(app.dark)["muted"], label)
            imgui.text(one_line(value, 52))

        imgui.end_table()

    imgui.end_child()

    imgui.text_colored(palette(app.dark)["muted"], "GUEST PATH")
    imgui.begin_disabled(app.filesystem_busy or not active)
    imgui.set_next_item_width(-1.0)
    submitted, app.filesystem_path = imgui.input_text(

        "##filesystem-path",
        app.filesystem_path,
        imgui.InputTextFlags_.enter_returns_true,

    )

    if imgui.button(f"{fa.ICON_FA_ARROW_LEFT}  Parent", (88.0, 30.0)):

        current = snapshot.path if snapshot is not None else app.filesystem_path
        app._load_filesystem(FileSystemProvider.parent(current))

    imgui.same_line()

    if app._primary_button("Open Path", (88.0, 30.0)) or submitted:

        app._load_filesystem(app.filesystem_path)

    imgui.same_line()

    if imgui.button(f"{fa.ICON_FA_SYNC}  Refresh", (88.0, 30.0)):

        current = snapshot.path if snapshot is not None else app.filesystem_path
        app._load_filesystem(current)

    imgui.end_disabled()

    filter_width = max(180.0, imgui.get_content_region_avail().x - 228.0)
    imgui.set_next_item_width(filter_width)
    changed, app.research_filter = imgui.input_text_with_hint(

        "##filesystem-filter",
        spec.filter_hint,
        app.research_filter,

    )
    imgui.same_line()
    imgui.set_next_item_width(210.0)
    option_changed, app.research_option = imgui.combo(

        "##filesystem-view",
        app.research_option,
        spec.options,

    )

    if changed or option_changed:

        app._filter_filesystem(spec)

    table_height = max(210.0, imgui.get_content_region_avail().y - 112.0)

    if imgui.begin_table(

        "filesystem-results",
        len(spec.columns),
        TABLE_FLAGS,
        (0.0, table_height),

    ):

        widths = (2.4, 0.8, 0.9, 0.9, 0.8, 1.2)

        for column, column_width in zip(spec.columns, widths):

            imgui.table_setup_column(

                column,
                imgui.TableColumnFlags_.width_stretch,
                column_width,

            )

        imgui.table_headers_row()

        for entry in app.filesystem_entries:

            imgui.table_next_row()
            imgui.table_next_column()
            selected = (

                app.filesystem_selected is not None
                and app.filesystem_selected.path == entry.path

            )

            if imgui.selectable(

                f"{entry.name}##filesystem-{entry.path}",
                selected,
                imgui.SelectableFlags_.span_all_columns,
                ImVec2(0.0, 26.0),

            )[0]:

                app.filesystem_selected = entry

            imgui.table_next_column()
            imgui.text(entry.type_name)
            imgui.table_next_column()
            imgui.text(entry.permissions)
            imgui.table_next_column()
            imgui.text(entry.owner)
            imgui.table_next_column()
            imgui.text("-" if entry.directory else format_bytes(entry.size))
            imgui.table_next_column()
            imgui.text(entry.modified_at)

        imgui.end_table()

    selected = app.filesystem_selected

    if app.filesystem_error:

        imgui.text_colored(

            palette(app.dark)["error"],
            one_line(app.filesystem_error, 150),

        )

    elif selected is not None:

        detail = selected.path

        if selected.link_target:

            detail += f" -> {selected.link_target}"

        imgui.text_colored(

            palette(app.dark)["muted"],
            one_line(detail, 150),

        )

    elif app.filesystem_busy:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "Reading guest directory...",

        )

    else:

        imgui.text_colored(palette(app.dark)["muted"], spec.empty_detail)

    imgui.begin_disabled(

        selected is None
        or selected.kind == "f"
        or app.filesystem_busy
        or not active

    )

    if imgui.button("Open Entry", (92.0, 30.0)) and selected is not None:

        app._load_filesystem(selected.path)

    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(

        selected is None
        or selected.directory
        or app.filesystem_busy
        or not active

    )

    if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Receive", (94.0, 30.0)) and selected is not None:

        destination = Path.home() / "Downloads" / selected.name
        app.file_dialog = pfd.save_file(

            "Receive guest file",
            str(destination),

        )
        app.file_dialog_target = ("filesystem-file", "receive")

    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(snapshot is None or app.filesystem_busy)

    if imgui.button("Export CSV", (92.0, 30.0)) and snapshot is not None:

        destination = Path.home() / "Downloads" / "harmony-filesystem.csv"
        app.file_dialog = pfd.save_file(

            "Export guest directory listing",
            str(destination),

        )
        app.file_dialog_target = ("filesystem-index", "export")

    imgui.end_disabled()
    imgui.same_line(app._right_x(78.0))

    if imgui.button("Close", (78.0, 30.0)):

        app._close_modal()

    imgui.end_popup()

