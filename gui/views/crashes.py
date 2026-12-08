from __future__ import annotations

from typing import TYPE_CHECKING

from imgui_bundle import icons_fontawesome_4 as fa, imgui, portable_file_dialogs as pfd

from gui.imgui_theme import palette
from gui.views.common import TABLE_FLAGS, format_bytes

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp
    from gui.research_tools import ResearchToolSpec
    from gui.store import InstanceRecord


def render(app: HarmonyEmulatorApp, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

    if not app._begin_modal("Research Tool", (1040.0, 680.0)):

        return

    active = app._is_active(instance)
    snapshot = app.crash_snapshot
    selected = app.crash_selected
    report = app.crash_report

    imgui.text(spec.title)
    imgui.text_colored(

        palette(app.dark)["muted"],
        "Inspect FaultLogger reports, native tombstones and persistent kernel crash artifacts.",

    )
    imgui.begin_child(

        "crash-summary",
        (0.0, 64.0),
        imgui.ChildFlags_.borders,

    )
    values = (

        ("INSTANCE", instance.name),
        ("ARTIFACTS", f"{len(snapshot.artifacts):,}" if snapshot is not None else "0"),
        ("SOURCES", f"{len(snapshot.scanned_roots):,}" if snapshot is not None else "0"),
        ("SELECTED", selected.kind if selected is not None else "None"),

    )
    summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4

    if imgui.begin_table("crash-summary-values", summary_columns):

        for index, (label, value) in enumerate(values):

            if index % summary_columns == 0:

                imgui.table_next_row()

            imgui.table_set_column_index(index % summary_columns)
            imgui.text_colored(palette(app.dark)["muted"], label)
            imgui.text(value)

        imgui.end_table()

    imgui.end_child()
    imgui.begin_disabled(app.crash_busy or not active)
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], spec.filter_label.upper())
    imgui.set_next_item_width(420.0)
    changed, app.research_filter = imgui.input_text_with_hint(

        "##crash-filter",
        spec.filter_hint,
        app.research_filter,

    )

    if changed:

        app._filter_crashes(spec)

    imgui.end_group()
    imgui.same_line()
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], spec.option_label.upper())
    imgui.set_next_item_width(180.0)
    filter_changed, app.research_option = imgui.combo(

        "##crash-kind",
        app.research_option,
        spec.options,

    )

    if filter_changed:

        app._filter_crashes(spec)

    imgui.end_group()
    imgui.same_line()

    if app._primary_button(f"{fa.ICON_FA_SEARCH}  Scan Crashes", (128.0, 0.0)):

        app._scan_crashes()

    imgui.end_disabled()

    if not active:

        imgui.text_colored(

            palette(app.dark)["error"],
            "Start this instance before scanning crash artifacts.",

        )

    elif app.crash_error:

        imgui.text_colored(palette(app.dark)["error"], app.crash_error.splitlines()[0][:280])

    elif app.crash_busy:

        imgui.text_colored(palette(app.dark)["muted"], app.crash_operation)

    elif snapshot is not None:

        imgui.text_colored(

            palette(app.dark)["muted"],
            f"Showing {len(app.crash_filtered):,} of {len(snapshot.artifacts):,} artifacts",

        )

    else:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "Scan the active instance for crash artifacts.",

        )

    if imgui.begin_table(

        "crash-artifacts",
        6,
        TABLE_FLAGS,
        (0.0, 210.0),

    ):

        imgui.table_setup_scroll_freeze(0, 1)
        imgui.table_setup_column(

            "TIME",
            imgui.TableColumnFlags_.width_fixed,
            150.0,

        )
        imgui.table_setup_column(

            "PROCESS",
            imgui.TableColumnFlags_.width_stretch,
            210.0,

        )
        imgui.table_setup_column(

            "PID",
            imgui.TableColumnFlags_.width_fixed,
            72.0,

        )
        imgui.table_setup_column(

            "SIGNAL",
            imgui.TableColumnFlags_.width_fixed,
            92.0,

        )
        imgui.table_setup_column(

            "THREAD",
            imgui.TableColumnFlags_.width_stretch,
            170.0,

        )
        imgui.table_setup_column(

            "ARTIFACT",
            imgui.TableColumnFlags_.width_stretch,
            260.0,

        )
        imgui.table_headers_row()
        clipper = imgui.ListClipper()
        clipper.begin(len(app.crash_filtered))

        while clipper.step():

            for index in range(clipper.display_start, clipper.display_end):

                artifact = app.crash_filtered[index]
                is_selected = (

                    selected is not None
                    and artifact.remote_path == selected.remote_path

                )
                imgui.table_next_row()
                imgui.table_next_column()
                clicked, _ = imgui.selectable(

                    f"{artifact.timestamp}##crash-{index}",
                    is_selected,
                    imgui.SelectableFlags_.span_all_columns,

                )

                if clicked:

                    app.crash_selected = artifact
                    app.crash_report = None
                    app._load_crash_report(artifact)

                imgui.table_next_column()
                imgui.text(artifact.process)
                imgui.table_next_column()
                imgui.text(str(artifact.pid or "-"))
                imgui.table_next_column()
                imgui.text(artifact.signal)
                imgui.table_next_column()
                imgui.text(artifact.thread)
                imgui.table_next_column()
                imgui.text(artifact.name)

                if imgui.is_item_hovered():

                    imgui.set_tooltip(artifact.remote_path)

        imgui.end_table()

    if (

        report is not None
        and selected is not None
        and report.artifact.remote_path == selected.remote_path

    ):

        status = (

            f"{report.artifact.process}  |  PID {report.artifact.pid or '-'}  |  "
            f"{report.artifact.signal}  |  {format_bytes(report.artifact.size)}"

        )
        imgui.text_colored(palette(app.dark)["muted"], status)

        if report.truncated:

            imgui.same_line()
            imgui.text_colored(

                palette(app.dark)["warning"],
                "Preview truncated to 256 KB",

            )

        preview_height = max(

            100.0,
            min(160.0, imgui.get_content_region_avail().y - 42.0),

        )
        imgui.input_text_multiline(

            "##crash-preview",
            report.text,
            (-1.0, preview_height),
            imgui.InputTextFlags_.read_only,

        )

    else:

        preview_height = max(

            100.0,
            min(160.0, imgui.get_content_region_avail().y - 42.0),

        )
        imgui.begin_child(

            "crash-preview-empty",
            (0.0, preview_height),
            imgui.ChildFlags_.borders,

        )
        detail = (

            "Select an artifact to load its report preview."
            if snapshot and snapshot.artifacts
            else spec.empty_detail

        )
        imgui.text_colored(palette(app.dark)["muted"], detail)
        imgui.end_child()

    imgui.begin_disabled(

        snapshot is None
        or not snapshot.artifacts
        or app.crash_busy

    )

    if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export Index", (112.0, 30.0)):

        destination = (

            app.root
            / "runtime"
            / "gui"
            / "exports"
            / "crash-artifacts.csv"

        )
        app.file_dialog = pfd.save_file(

            "Export crash artifact index",
            str(destination),

        )
        app.file_dialog_target = ("crash-index", "export")

    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(selected is None or app.crash_busy)

    if imgui.button(f"{fa.ICON_FA_SAVE}  Save Artifact", (118.0, 30.0)):

        assert selected is not None
        destination = (

            app.root
            / "runtime"
            / "gui"
            / "exports"
            / selected.name

        )
        app.file_dialog = pfd.save_file(

            "Save crash artifact",
            str(destination),

        )
        app.file_dialog_target = ("crash-artifact", "save")

    imgui.end_disabled()
    imgui.same_line(app._right_x(78.0))

    if imgui.button("Close", (78.0, 30.0)):

        app._close_modal()

    imgui.end_popup()

