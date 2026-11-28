from __future__ import annotations

from typing import TYPE_CHECKING

from imgui_bundle import imgui

from gui.imgui_theme import palette
from gui.research_tools import ResearchToolSpec
from gui.store import InstanceRecord
from gui.views.common import TABLE_FLAGS

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp


def render(app: HarmonyEmulatorApp,) -> None:

    spec, instance = app.modal_payload
    assert isinstance(spec, ResearchToolSpec)
    assert isinstance(instance, InstanceRecord)

    if spec.key == "syscalls":

        app._render_syscall_trace_modal(spec, instance)

        return

    if spec.key == "processes":

        app._render_process_explorer_modal(spec, instance)

        return

    if spec.key == "applications":

        app._render_application_manager_modal(spec, instance)

        return

    if spec.key == "logs":

        app._render_harmony_logs_modal(spec, instance)

        return

    if spec.key == "network":

        app._render_network_monitor_modal(spec, instance)

        return

    if spec.key == "http-proxy":

        app._render_http_proxy_modal(spec, instance)

        return

    if spec.key == "filesystem":

        app._render_filesystem_modal(spec, instance)

        return

    if spec.key == "memory":

        app._render_memory_inspector_modal(spec, instance)

        return

    if spec.key == "crashes":

        app._render_crash_analyzer_modal(spec, instance)

        return

    if spec.key == "kernel-events":

        app._render_kernel_event_modal(spec, instance)

        return

    if spec.key == "qemu-devices":

        app._render_qemu_device_modal(spec, instance)

        return

    if spec.key == "properties":

        app._render_system_property_modal(spec, instance)

        return

    if spec.key == "arkui":

        app._render_arkui_inspector_modal(spec, instance)

        return

    if spec.key == "recording":

        app._render_input_recording_modal(spec, instance)

        return

    if spec.key == "snapshots":

        app._render_snapshots_modal(spec, instance)

        return

    if spec.key == "provisioning":

        app._render_provisioning_modal(spec, instance)

        return

    if spec.key == "workspace":

        app._render_research_workspace_modal(spec, instance)

        return

    if not app._begin_modal("Research Tool", (1060.0, 700.0)):

        return

    active = app._is_active(instance)
    imgui.text(spec.title)
    imgui.text_colored(palette(app.dark)["muted"], spec.description)
    summary_columns = 2 if imgui.get_content_region_avail().x < 820.0 else 4
    summary_height = 120.0 if summary_columns == 2 else 70.0
    imgui.begin_child(

        "research-summary",
        (0.0, summary_height),
        imgui.ChildFlags_.borders,

    )
    values = (

        ("INSTANCE", instance.name),
        ("ARCHITECTURE", instance.architecture),
        ("RUNTIME", "Running" if active else "Stopped"),
        ("DATA SOURCE", "Mock provider"),

    )
    if imgui.begin_table("research-summary-values", summary_columns):

        for index, (label, value) in enumerate(values):

            if index % summary_columns == 0:

                imgui.table_next_row()

            imgui.table_set_column_index(index % summary_columns)
            imgui.text_colored(palette(app.dark)["muted"], label)
            imgui.text(value)

        imgui.end_table()

    imgui.end_child()
    control_width = imgui.get_content_region_avail().x
    compact_controls = control_width < 820.0
    filter_width = (

        max(180.0, control_width * 0.56)
        if compact_controls
        else max(260.0, control_width * 0.52)

    )
    option_width = (

        max(150.0, control_width - filter_width - 12.0)
        if compact_controls
        else 220.0

    )
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], spec.filter_label.upper())
    imgui.set_next_item_width(filter_width)
    _, app.research_filter = imgui.input_text_with_hint(

        "##research-filter",
        spec.filter_hint,
        app.research_filter,

    )
    imgui.end_group()
    imgui.same_line()
    imgui.begin_group()
    imgui.text_colored(palette(app.dark)["muted"], spec.option_label.upper())
    imgui.set_next_item_width(option_width)
    _, app.research_option = imgui.combo(

        "##research-option",
        app.research_option,
        spec.options,

    )
    imgui.end_group()

    if compact_controls:

        imgui.set_cursor_pos_x(app._right_x(126.0))

    else:

        imgui.same_line()

    imgui.begin_disabled()
    app._primary_button(spec.action, (126.0, 0.0))
    imgui.end_disabled()
    table_height = max(140.0, imgui.get_content_region_avail().y - 88.0)

    if imgui.begin_table(

        "research-results",
        len(spec.columns),
        TABLE_FLAGS,
        (0.0, table_height),

    ):

        for column in spec.columns:

            imgui.table_setup_column(

                column,
                imgui.TableColumnFlags_.width_stretch,

            )

        imgui.table_headers_row()
        imgui.end_table()

    imgui.text(spec.empty_title)
    imgui.text_colored(palette(app.dark)["muted"], spec.empty_detail)
    imgui.text_colored(

        palette(app.dark)["muted"],
        "MOCK BACKEND  |  NOT CONNECTED",

    )
    imgui.same_line(app._right_x(170.0))
    imgui.begin_disabled()
    imgui.button("Export", (78.0, 30.0))
    imgui.end_disabled()
    imgui.same_line()

    if imgui.button("Close", (78.0, 30.0)):

        app._close_modal()

    imgui.end_popup()
