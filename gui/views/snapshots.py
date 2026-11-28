from __future__ import annotations

from typing import TYPE_CHECKING

from imgui_bundle import ImVec2, icons_fontawesome_4 as fa, imgui

from gui.imgui_theme import palette
from gui.views.common import TABLE_FLAGS, one_line

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp
    from gui.research_tools import ResearchToolSpec
    from gui.store import InstanceRecord


def render(app: HarmonyEmulatorApp, spec: ResearchToolSpec, instance: InstanceRecord,) -> None:

    if not app._begin_modal("Research Tool", (1060.0, 700.0)):

        return

    active = app._is_active(instance)
    selected = app.snapshot_selected

    imgui.text(spec.title)
    imgui.text_colored(

        palette(app.dark)["muted"],
        "Restore qcow2 disk state and reopen the foreground HarmonyOS application.",

    )
    imgui.begin_child(

        "snapshot-summary",
        (0.0, 70.0),
        imgui.ChildFlags_.borders,

    )
    values = (

        ("INSTANCE", instance.name),
        ("SNAPSHOTS", str(len(app.snapshots))),
        ("SELECTED", selected.name if selected is not None else "None"),
        ("RUNTIME", "Running" if active else "Stopped"),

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
    imgui.begin_disabled(app.snapshot_busy or not active)
    imgui.set_next_item_width(250.0)
    _, app.snapshot_name = imgui.input_text_with_hint(

        "##snapshot-name",
        "Snapshot name",
        app.snapshot_name,

    )
    imgui.same_line()
    imgui.set_next_item_width(-260.0)
    _, app.snapshot_description = imgui.input_text_with_hint(

        "##snapshot-description",
        "Description",
        app.snapshot_description,

    )
    imgui.same_line()

    if app._primary_button(f"{fa.ICON_FA_PLUS}  Create", (92.0, 0.0)):

        app._run_snapshot_operation("create", instance)

    imgui.same_line()

    if imgui.button(f"{fa.ICON_FA_SYNC}  Refresh", (94.0, 0.0)):

        app._run_snapshot_operation("refresh", instance)

    imgui.end_disabled()
    changed, app.research_filter = imgui.input_text_with_hint(

        "##snapshot-filter",
        spec.filter_hint,
        app.research_filter,

    )
    imgui.same_line()
    imgui.set_next_item_width(160.0)
    option_changed, app.research_option = imgui.combo(

        "##snapshot-state",
        app.research_option,
        spec.options,

    )

    if changed or option_changed:

        app._filter_snapshots(spec)

    if not active:

        imgui.text_colored(

            palette(app.dark)["error"],
            "Start this instance before managing snapshots.",

        )

    elif app.snapshot_error:

        imgui.text_colored(

            palette(app.dark)["error"],
            one_line(app.snapshot_error, 170),

        )

    elif app.snapshot_busy:

        imgui.text_colored(

            palette(app.dark)["muted"],
            app.snapshot_operation,

        )

    else:

        imgui.text_colored(

            palette(app.dark)["muted"],
            f"Showing {len(app.snapshots_filtered)} of {len(app.snapshots)} snapshots",

        )

    if imgui.begin_table("snapshots", 5, TABLE_FLAGS, (0.0, -58.0)):

        imgui.table_setup_scroll_freeze(0, 1)
        imgui.table_setup_column("NAME", imgui.TableColumnFlags_.width_stretch, 220.0)
        imgui.table_setup_column("CREATED", imgui.TableColumnFlags_.width_fixed, 190.0)
        imgui.table_setup_column("SIZE", imgui.TableColumnFlags_.width_fixed, 100.0)
        imgui.table_setup_column("STATE", imgui.TableColumnFlags_.width_fixed, 90.0)
        imgui.table_setup_column("DESCRIPTION", imgui.TableColumnFlags_.width_stretch, 300.0)
        imgui.table_headers_row()

        for index, snapshot in enumerate(app.snapshots_filtered):

            imgui.table_next_row()
            imgui.table_next_column()
            is_selected = selected is not None and snapshot.tag == selected.tag
            clicked, _ = imgui.selectable(

                f"{snapshot.name}##snapshot-{index}",
                is_selected,
                imgui.SelectableFlags_.span_all_columns,
                ImVec2(0.0, 24.0),

            )

            if clicked:

                app.snapshot_selected = snapshot
                app.snapshot_confirmation = ""

            imgui.table_next_column()
            imgui.text(snapshot.created_at)
            imgui.table_next_column()
            imgui.text(snapshot.size)
            imgui.table_next_column()
            imgui.text(snapshot.state)
            imgui.table_next_column()
            imgui.text(snapshot.description or "-")

            if imgui.is_item_hovered() and snapshot.description:

                imgui.set_tooltip(snapshot.description)

        imgui.end_table()

    selected = app.snapshot_selected
    imgui.begin_disabled(app.snapshot_busy or not active or selected is None)
    restore_key = f"restore:{selected.tag}" if selected is not None else ""
    restore_label = (

        "Confirm Restore"
        if app.snapshot_confirmation == restore_key
        else f"{fa.ICON_FA_UNDO}  Restore"

    )

    if app._primary_button(restore_label, (126.0, 30.0)) and selected is not None:

        if app.snapshot_confirmation == restore_key:

            app.snapshot_confirmation = ""
            app._run_snapshot_operation("restore", instance, selected)

        else:

            app.snapshot_confirmation = restore_key

    imgui.same_line()
    delete_key = f"delete:{selected.tag}" if selected is not None else ""
    delete_label = (

        "Confirm Delete"
        if app.snapshot_confirmation == delete_key
        else f"{fa.ICON_FA_TRASH}  Delete"

    )

    if imgui.button(delete_label, (118.0, 30.0)) and selected is not None:

        if app.snapshot_confirmation == delete_key:

            app.snapshot_confirmation = ""
            app._run_snapshot_operation("delete", instance, selected)

        else:

            app.snapshot_confirmation = delete_key

    imgui.end_disabled()
    imgui.same_line(app._right_x(78.0))

    if imgui.button("Close", (78.0, 30.0)):

        app._close_modal()

    imgui.end_popup()

