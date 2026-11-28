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

    if not app._begin_modal("Research Tool", (1100.0, 700.0)):

        return

    active = app._is_active(instance)
    snapshot = app.property_snapshot

    imgui.text(spec.title)
    imgui.text_colored(

        palette(app.dark)["muted"],
        "Inspect HarmonyOS parameters, registered system abilities, mounts and security state.",

    )
    imgui.begin_child(

        "property-summary",
        (0.0, 72.0),
        imgui.ChildFlags_.borders,

    )
    values = (

        ("INSTANCE", instance.name),
        (

            "PROPERTIES",
            f"{len(snapshot.properties):,}"
            if snapshot is not None
            else "0",

        ),
        (

            "SOURCES",
            f"{len(snapshot.sources):,}"
            if snapshot is not None
            else "0",

        ),
        ("SECURITY", app._property_security_state(snapshot)),

    )
    summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4

    if imgui.begin_table("property-summary-values", summary_columns):

        for index, (label, value) in enumerate(values):

            if index % summary_columns == 0:

                imgui.table_next_row()

            imgui.table_set_column_index(index % summary_columns)
            imgui.text_colored(palette(app.dark)["muted"], label)
            imgui.text(value)

        imgui.end_table()

    imgui.end_child()
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], spec.filter_label.upper())
    imgui.set_next_item_width(430.0)
    changed, app.research_filter = imgui.input_text_with_hint(

        "##property-filter",
        spec.filter_hint,
        app.research_filter,

    )

    if changed:

        app._filter_system_properties(spec)

    imgui.end_group()
    imgui.same_line()
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], spec.option_label.upper())
    imgui.set_next_item_width(180.0)
    changed, app.research_option = imgui.combo(

        "##property-namespace",
        app.research_option,
        spec.options,

    )

    if changed:

        app._filter_system_properties(spec)

    imgui.end_group()
    imgui.same_line()

    if app._primary_button(

        f"{fa.ICON_FA_SYNC}  Load Properties",
        (142.0, 0.0),
        disabled=app.properties_busy or not active,

    ):

        app._load_system_properties()

    if not active:

        imgui.text_colored(

            palette(app.dark)["error"],
            "Start this instance before loading system properties.",

        )

    elif app.properties_error:

        imgui.text_colored(palette(app.dark)["error"], app.properties_error)

    elif app.properties_busy:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "Collecting guest parameters and runtime state...",

        )

    elif snapshot is not None:

        imgui.text_colored(

            palette(app.dark)["muted"],
            f"Showing {len(app.properties_filtered):,} of {len(snapshot.properties):,} entries",

        )

    table_height = max(260.0, imgui.get_content_region_avail().y - 42.0)

    if imgui.begin_table(

        "property-results",
        4,
        TABLE_FLAGS,
        (0.0, table_height),

    ):

        imgui.table_setup_scroll_freeze(0, 1)
        imgui.table_setup_column("NAMESPACE", imgui.TableColumnFlags_.width_fixed, 104.0)
        imgui.table_setup_column("KEY", imgui.TableColumnFlags_.width_stretch, 310.0)
        imgui.table_setup_column("VALUE", imgui.TableColumnFlags_.width_stretch, 480.0)
        imgui.table_setup_column("SOURCE", imgui.TableColumnFlags_.width_fixed, 150.0)
        imgui.table_headers_row()
        clipper = imgui.ListClipper()
        clipper.begin(len(app.properties_filtered))

        while clipper.step():

            for index in range(clipper.display_start, clipper.display_end):

                item = app.properties_filtered[index]
                imgui.table_next_row()
                imgui.table_next_column()
                imgui.text(item.namespace)
                imgui.table_next_column()
                imgui.text(item.key)

                if imgui.is_item_hovered():

                    imgui.set_tooltip(item.key)

                imgui.table_next_column()
                imgui.text(item.value)

                if imgui.is_item_hovered():

                    imgui.set_tooltip(item.value)

                imgui.table_next_column()
                imgui.text(item.source)

        imgui.end_table()

    imgui.begin_disabled(snapshot is None or app.properties_busy)

    if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export CSV", (108.0, 30.0)):

        destination = (

            app.root
            / "runtime"
            / "gui"
            / "exports"
            / f"system-properties-{datetime.now():%Y%m%d-%H%M%S}.csv"

        )
        app.file_dialog = pfd.save_file(

            "Export system properties",
            str(destination),

        )
        app.file_dialog_target = ("system-properties", "export")

    imgui.end_disabled()
    imgui.same_line(app._right_x(78.0))

    if imgui.button("Close", (78.0, 30.0)):

        app._close_modal()

    imgui.end_popup()

