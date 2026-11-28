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

    if not app._begin_modal("Research Tool", (1080.0, 700.0)):

        return

    active = app._is_active(instance)
    snapshot = app.qemu_device_snapshot
    selected = app.qemu_device_selected

    imgui.text(spec.title)
    imgui.text_colored(

        palette(app.dark)["muted"],
        "Inspect emulated PCI and VirtIO devices through the private QEMU Machine Protocol endpoint.",

    )
    imgui.begin_child(

        "qemu-device-summary",
        (0.0, 72.0),
        imgui.ChildFlags_.borders,

    )
    values = (

        ("INSTANCE", instance.name),
        ("QEMU", snapshot.version if snapshot is not None else "-"),
        (

            "RUNTIME",
            snapshot.status
            if snapshot is not None
            else "Running"
            if active
            else "Stopped",

        ),
        ("DEVICES", f"{len(snapshot.devices):,}" if snapshot is not None else "0"),

    )
    summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4

    if imgui.begin_table("qemu-device-summary-values", summary_columns):

        for index, (label, value) in enumerate(values):

            if index % summary_columns == 0:

                imgui.table_next_row()

            imgui.table_set_column_index(index % summary_columns)
            imgui.text_colored(palette(app.dark)["muted"], label)

            if label == "RUNTIME":

                app._status_text(value)

            else:

                imgui.text(value)

        imgui.end_table()

    imgui.end_child()
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], spec.filter_label.upper())
    imgui.set_next_item_width(430.0)
    changed, app.research_filter = imgui.input_text_with_hint(

        "##qemu-device-filter",
        spec.filter_hint,
        app.research_filter,

    )

    if changed:

        app._filter_qemu_devices(spec)

    imgui.end_group()
    imgui.same_line()
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], spec.option_label.upper())
    imgui.set_next_item_width(180.0)
    changed, app.research_option = imgui.combo(

        "##qemu-device-bus",
        app.research_option,
        spec.options,

    )

    if changed:

        app._filter_qemu_devices(spec)

    imgui.end_group()
    imgui.same_line()

    if app._primary_button(

        f"{fa.ICON_FA_SYNC}  Refresh",
        (112.0, 0.0),
        disabled=app.qemu_devices_busy or not active,

    ):

        app._refresh_qemu_devices()

    if not active:

        imgui.text_colored(

            palette(app.dark)["error"],
            "Start this instance before inspecting QEMU devices.",

        )

    elif app.qemu_devices_error:

        imgui.text_colored(palette(app.dark)["error"], app.qemu_devices_error)

    elif app.qemu_devices_busy:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "Querying the QEMU device tree and runtime counters...",

        )

    elif snapshot is not None:

        imgui.text_colored(

            palette(app.dark)["muted"],
            f"Showing {len(app.qemu_devices_filtered):,} of {len(snapshot.devices):,} devices",

        )

    table_height = min(250.0, max(180.0, imgui.get_content_region_avail().y * 0.48))

    if imgui.begin_table(

        "qemu-device-results",
        6,
        TABLE_FLAGS,
        (0.0, table_height),

    ):

        imgui.table_setup_scroll_freeze(0, 1)
        imgui.table_setup_column("DEVICE", imgui.TableColumnFlags_.width_stretch, 260.0)
        imgui.table_setup_column("BUS", imgui.TableColumnFlags_.width_fixed, 92.0)
        imgui.table_setup_column("STATE", imgui.TableColumnFlags_.width_fixed, 82.0)
        imgui.table_setup_column("QUEUES", imgui.TableColumnFlags_.width_fixed, 92.0)
        imgui.table_setup_column("IRQS", imgui.TableColumnFlags_.width_fixed, 100.0)
        imgui.table_setup_column("ACTIVITY", imgui.TableColumnFlags_.width_stretch, 220.0)
        imgui.table_headers_row()
        clipper = imgui.ListClipper()
        clipper.begin(len(app.qemu_devices_filtered))

        while clipper.step():

            for index in range(clipper.display_start, clipper.display_end):

                device = app.qemu_devices_filtered[index]
                is_selected = (

                    selected is not None
                    and device.address == selected.address

                )
                imgui.table_next_row()
                imgui.table_next_column()
                clicked, _ = imgui.selectable(

                    f"{device.name}##qemu-device-{index}",
                    is_selected,
                    imgui.SelectableFlags_.span_all_columns,

                )

                if clicked:

                    app.qemu_device_selected = device

                if imgui.is_item_hovered():

                    imgui.set_tooltip(device.address)

                imgui.table_next_column()
                imgui.text(device.bus)
                imgui.table_next_column()
                imgui.text(device.state)
                imgui.table_next_column()
                imgui.text(device.queues)
                imgui.table_next_column()
                imgui.text(device.irqs)
                imgui.table_next_column()
                imgui.text(device.activity)

        imgui.end_table()

    selected = app.qemu_device_selected

    if selected is not None:

        imgui.text_colored(

            palette(app.dark)["muted"],
            f"{selected.name}  |  {selected.address}  |  {selected.bus}",

        )
        imgui.input_text_multiline(

            "##qemu-device-details",
            selected.details,
            (-1.0, max(96.0, imgui.get_content_region_avail().y - 42.0)),
            imgui.InputTextFlags_.read_only,

        )

    else:

        imgui.begin_child(

            "qemu-device-empty",
            (0.0, max(96.0, imgui.get_content_region_avail().y - 42.0)),
            imgui.ChildFlags_.borders,

        )
        imgui.text_colored(

            palette(app.dark)["muted"],
            spec.empty_detail
            if snapshot is not None
            else "Refresh the active instance to load its QEMU devices.",

        )
        imgui.end_child()

    imgui.begin_disabled(snapshot is None or app.qemu_devices_busy)

    if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export Snapshot", (132.0, 30.0)):

        destination = (

            app.root
            / "runtime"
            / "gui"
            / "exports"
            / f"qemu-devices-{datetime.now():%Y%m%d-%H%M%S}.json"

        )
        app.file_dialog = pfd.save_file(

            "Export QEMU device snapshot",
            str(destination),

        )
        app.file_dialog_target = ("qemu-devices", "export")

    imgui.end_disabled()
    imgui.same_line(app._right_x(78.0))

    if imgui.button("Close", (78.0, 30.0)):

        app._close_modal()

    imgui.end_popup()

