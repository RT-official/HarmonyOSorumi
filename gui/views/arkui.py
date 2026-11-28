from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING

from imgui_bundle import icons_fontawesome_4 as fa, imgui, portable_file_dialogs as pfd

from gui.imgui_theme import palette
from gui.views.common import TABLE_FLAGS, one_line

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp
    from gui.research_tools import ResearchToolSpec
    from gui.store import InstanceRecord


def render(app: HarmonyEmulatorApp, spec: ResearchToolSpec, instance: InstanceRecord) -> None:
    if not app._begin_modal("Research Tool", (1180.0, 760.0)):
        return
    active = app._is_active(instance)
    snapshot = app.arkui_snapshot
    selected = app.arkui_selected

    imgui.text(spec.title)
    imgui.text_colored(
        palette(app.dark)["muted"],
        "Inspect the active component hierarchy and perform coordinate-based uitest actions.",
    )
    imgui.begin_child("arkui-summary", (0.0, 66.0), imgui.ChildFlags_.borders)
    values = (
        ("INSTANCE", instance.name),
        ("BUNDLE", snapshot.bundle if snapshot is not None and snapshot.bundle else "All windows"),
        ("WINDOWS", str(snapshot.windows) if snapshot is not None else "0"),
        ("NODES", f"{len(snapshot.nodes):,}" if snapshot is not None else "0"),
    )
    width = max(180.0, imgui.get_content_region_avail().x / 4.0)
    for index, (label, value) in enumerate(values):
        imgui.begin_group()
        imgui.text_colored(palette(app.dark)["muted"], label)
        imgui.text(value)
        imgui.end_group()
        if index < 3:
            imgui.same_line((index + 1) * width)
    imgui.end_child()

    imgui.set_next_item_width(270.0)
    changed, app.research_filter = imgui.input_text_with_hint(
        "##arkui-filter",
        spec.filter_hint,
        app.research_filter,
    )
    imgui.same_line()
    imgui.set_next_item_width(160.0)
    view_changed, app.research_option = imgui.combo("##arkui-view", app.research_option, spec.options)
    if changed or view_changed:
        app._filter_arkui(spec)
    imgui.same_line()
    imgui.set_next_item_width(220.0)
    _, app.arkui_bundle = imgui.input_text_with_hint(
        "##arkui-bundle",
        "Optional bundle filter",
        app.arkui_bundle,
    )
    imgui.same_line()
    _, app.arkui_separate_windows = imgui.checkbox("Separate windows", app.arkui_separate_windows)
    imgui.same_line()
    _, app.arkui_include_fonts = imgui.checkbox("Fonts", app.arkui_include_fonts)
    imgui.same_line()
    _, app.arkui_live_refresh = imgui.checkbox("Live", app.arkui_live_refresh)
    imgui.same_line()
    imgui.begin_disabled(app.arkui_busy or not active)

    if app._primary_button(f"{fa.ICON_FA_SYNC}  Refresh", (96.0, 0.0)):
        app._load_arkui()

    imgui.end_disabled()

    if not active:
        imgui.text_colored(palette(app.dark)["error"], "Start this instance before inspecting ArkUI.")
    elif app.arkui_error:
        imgui.text_colored(palette(app.dark)["error"], app.arkui_error)
    elif app.arkui_busy:
        imgui.text_colored(palette(app.dark)["muted"], "Collecting the active ArkUI hierarchy...")
    elif snapshot is not None:
        imgui.text_colored(
            palette(app.dark)["muted"],
            f"Showing {len(app.arkui_filtered):,} of {len(snapshot.nodes):,} components captured at {snapshot.captured_at}",
        )

    table_height = max(230.0, imgui.get_content_region_avail().y - 250.0)
    if imgui.begin_table("arkui-results", 5, TABLE_FLAGS, (0.0, table_height)):
        imgui.table_setup_scroll_freeze(0, 1)
        imgui.table_setup_column("COMPONENT", imgui.TableColumnFlags_.width_stretch, 250.0)
        imgui.table_setup_column("ID", imgui.TableColumnFlags_.width_stretch, 220.0)
        imgui.table_setup_column("TEXT", imgui.TableColumnFlags_.width_stretch, 260.0)
        imgui.table_setup_column("BOUNDS", imgui.TableColumnFlags_.width_fixed, 150.0)
        imgui.table_setup_column("STATE", imgui.TableColumnFlags_.width_fixed, 100.0)
        imgui.table_headers_row()
        clipper = imgui.ListClipper()
        clipper.begin(len(app.arkui_filtered))
        while clipper.step():
            for index in range(clipper.display_start, clipper.display_end):
                node = app.arkui_filtered[index]
                imgui.table_next_row()
                imgui.table_next_column()
                label = f"{'  ' * min(node.depth, 12)}{node.node_type}##arkui-{node.key}"
                if imgui.selectable(
                    label,
                    selected is not None and selected.key == node.key,
                    imgui.SelectableFlags_.span_all_columns,
                )[0]:
                    app.arkui_selected = node
                    selected = node
                    app.arkui_edit_key = node.key
                    app.arkui_input_text = node.text
                imgui.table_next_column(); imgui.text(node.component_id or "-")
                imgui.table_next_column(); imgui.text(one_line(node.text or node.description or "-", 80))
                imgui.table_next_column(); imgui.text(node.bounds.text if node.bounds is not None else "-")
                imgui.table_next_column(); imgui.text(node.state)
        imgui.end_table()

    selected = app.arkui_selected
    imgui.begin_child("arkui-details", (0.0, 120.0), imgui.ChildFlags_.borders)
    if selected is None:
        app._empty_state("No component selected", "Select a hierarchy node to inspect its properties and actions.")
    else:
        imgui.text(f"{selected.node_type}  |  {selected.component_id or 'No component ID'}")
        imgui.text_colored(
            palette(app.dark)["muted"],
            f"Bundle: {selected.bundle or '-'}  |  Window: {selected.window_id or '-'}  |  Bounds: {selected.bounds.text if selected.bounds else '-'}",
        )
        details = json.dumps(selected.attributes, indent=2, ensure_ascii=False, default=str)
        imgui.input_text_multiline(
            "##arkui-attributes",
            details,
            (-1.0, 58.0),
            imgui.InputTextFlags_.read_only,
        )
    imgui.end_child()

    imgui.begin_disabled(selected is None or app.arkui_busy or not active)
    if imgui.button(f"{fa.ICON_FA_MOUSE_POINTER}  Click", (84.0, 30.0)) and selected is not None:
        app._run_arkui_action(selected, "click")
    imgui.same_line()
    if imgui.button("Double Click", (100.0, 30.0)) and selected is not None:
        app._run_arkui_action(selected, "double-click")
    imgui.same_line()
    if imgui.button("Long Click", (92.0, 30.0)) and selected is not None:
        app._run_arkui_action(selected, "long-click")
    imgui.same_line()
    if imgui.button(f"{fa.ICON_FA_CAMERA}  Capture", (92.0, 30.0)):
        destination = app.root / "runtime" / "gui" / "captures" / f"arkui-{datetime.now():%Y%m%d-%H%M%S}.png"
        app.file_dialog = pfd.save_file("Save highlighted ArkUI component", str(destination))
        app.file_dialog_target = ("arkui-capture", "save")
    imgui.end_disabled()

    imgui.begin_disabled(selected is None or app.arkui_busy or not active)
    imgui.set_next_item_width(280.0)
    _, app.arkui_input_text = imgui.input_text_with_hint(
        "##arkui-input-text",
        "Editable text value",
        app.arkui_input_text,
    )
    imgui.same_line()
    editable_text = selected is not None and selected.node_type in {"TextInput", "TextArea", "Search"}
    imgui.begin_disabled(not editable_text)
    if imgui.button("Apply Text", (88.0, 30.0)) and selected is not None:
        app._set_arkui_property(selected, "text", app.arkui_input_text)
    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(selected is None or not selected.checkable)
    if imgui.button("Toggle Checked", (112.0, 30.0)) and selected is not None:
        app._set_arkui_property(selected, "checked", str(not selected.checked))
    imgui.end_disabled()
    imgui.same_line()
    if imgui.button("Focus", (68.0, 30.0)) and selected is not None:
        app._set_arkui_property(selected, "focused", "true")
    imgui.same_line()
    if imgui.button("Toggle Selected", (118.0, 30.0)) and selected is not None:
        app._set_arkui_property(selected, "selected", str(not selected.selected))
    imgui.end_disabled()
    imgui.same_line(app._right_x(190.0))
    imgui.begin_disabled(snapshot is None or app.arkui_busy)
    if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Export JSON", (110.0, 30.0)):
        destination = app.root / "runtime" / "gui" / "exports" / f"arkui-{datetime.now():%Y%m%d-%H%M%S}.json"
        app.file_dialog = pfd.save_file("Export ArkUI hierarchy", str(destination))
        app.file_dialog_target = ("arkui-export", "save")
    imgui.end_disabled()
    imgui.same_line()
    if imgui.button("Close", (72.0, 30.0)):
        app._close_modal()
    imgui.end_popup()

