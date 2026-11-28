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


def render(app: HarmonyEmulatorApp, spec: ResearchToolSpec, instance: InstanceRecord) -> None:
    display = imgui.get_io().display_size
    modal_size = (min(1180.0, max(760.0, display.x - 32.0)), min(760.0, max(620.0, display.y - 48.0)))
    if not app._begin_modal("Research Tool", modal_size):
        return
    active = app._is_active(instance)
    snapshot = app.application_snapshot
    selected = app.application_selected
    details = app.application_details

    imgui.text(spec.title)
    imgui.text_colored(palette(app.dark)["muted"], "Inspect installed bundles, abilities and permissions through the HarmonyOS Bundle Manager.")
    imgui.begin_child("application-summary", (0.0, 72.0), imgui.ChildFlags_.borders)
    values = (
        ("INSTANCE", instance.name),
        ("APPLICATIONS", f"{len(snapshot.applications):,}" if snapshot is not None else "-"),
        ("RUNNING", f"{snapshot.running:,}" if snapshot is not None else "-"),
        ("USED SPACE", format_bytes(sum(item.size for item in snapshot.applications)) if snapshot is not None else "-"),
    )
    width = max(170.0, imgui.get_content_region_avail().x / 4.0)
    for index, (label, value) in enumerate(values):
        imgui.begin_group(); imgui.text_colored(palette(app.dark)["muted"], label); imgui.text(value); imgui.end_group()
        if index < 3:
            imgui.same_line((index + 1) * width)
    imgui.end_child()

    imgui.set_next_item_width(max(280.0, imgui.get_content_region_avail().x - 474.0))
    changed, app.research_filter = imgui.input_text_with_hint("##application-filter", spec.filter_hint, app.research_filter)
    imgui.same_line()
    imgui.set_next_item_width(170.0)
    option_changed, app.research_option = imgui.combo("##application-view", app.research_option, spec.options)
    imgui.same_line()
    imgui.begin_disabled(app.application_busy or not active)
    if imgui.button(f"{fa.ICON_FA_SYNC}  Refresh", (102.0, 0.0)):
        app._load_applications()
    imgui.same_line()
    if app._primary_button(f"{fa.ICON_FA_PLUS}  Install", (94.0, 0.0)):
        app.file_dialog = pfd.open_file("Install HarmonyOS package")
        app.file_dialog_target = ("application-install", "package")
    imgui.end_disabled()
    if changed or option_changed:
        app._filter_applications(spec)

    table_height = max(210.0, imgui.get_content_region_avail().y - 308.0)
    if imgui.begin_table("application-results", len(spec.columns), TABLE_FLAGS, (0.0, table_height)):
        widths = (2.4, 1.0, 0.8, 0.8, 0.8, 0.8)
        for column, column_width in zip(spec.columns, widths):
            imgui.table_setup_column(column, imgui.TableColumnFlags_.width_stretch, column_width)
        imgui.table_headers_row()
        clipper = imgui.ListClipper()
        clipper.begin(len(app.applications_filtered))
        while clipper.step():
            for index in range(clipper.display_start, clipper.display_end):
                application = app.applications_filtered[index]
                imgui.table_next_row()
                imgui.table_next_column()
                is_selected = selected is not None and selected.bundle == application.bundle
                clicked, _ = imgui.selectable(
                    f"{application.bundle}##application-{application.bundle}",
                    is_selected,
                    imgui.SelectableFlags_.span_all_columns,
                    ImVec2(0.0, 24.0),
                )
                if clicked:
                    app.application_selected = application
                    app.application_details = None
                    app.application_confirmation = ""
                    app._load_application_details(application)
                imgui.table_next_column(); imgui.text(application.version)
                imgui.table_next_column(); imgui.text(str(application.uid) if application.uid else "-")
                imgui.table_next_column(); imgui.text(application.kind)
                imgui.table_next_column(); imgui.text(application.state)
                imgui.table_next_column(); imgui.text(format_bytes(application.size))
        imgui.end_table()

    if app.application_error:
        imgui.text_colored(palette(app.dark)["error"], one_line(app.application_error, 170))
    elif app.application_busy:
        imgui.text_colored(palette(app.dark)["muted"], app.application_operation or "Reading installed applications...")
    elif snapshot is not None:
        imgui.text_colored(palette(app.dark)["muted"], f"Showing {len(app.applications_filtered):,} of {len(snapshot.applications):,} installed bundles")
    elif not active:
        imgui.text_colored(palette(app.dark)["error"], "Start this instance before managing applications.")
    else:
        imgui.text_colored(palette(app.dark)["muted"], spec.empty_detail)

    app._render_application_details()

    selected = app.application_selected
    details = app.application_details
    operation_disabled = selected is None or app.application_busy or app.application_details_busy or not active
    current = details.application if details is not None else selected
    running = current is not None and current.state == "Running"
    keep_alive = details.keep_alive if details is not None else False
    imgui.begin_disabled(operation_disabled or details is None or details.launch_ability is None or running)
    if app._primary_button(f"{fa.ICON_FA_PLAY}  Start", (84.0, 30.0)) and details is not None:
        app._run_application_operation("Starting application", lambda: app.backend.start_application(details))
    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(operation_disabled or not running or keep_alive)
    if imgui.button(f"{fa.ICON_FA_STOP}  Stop", (78.0, 30.0)) and selected is not None:
        app._run_application_operation("Stopping application", lambda: app.backend.stop_application(selected))
    imgui.end_disabled()
    if imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled) and keep_alive:
        imgui.set_tooltip("HarmonyOS marks this application as keep alive")
    imgui.same_line()
    enabled = details.application.enabled if details is not None else selected.enabled if selected is not None else True
    imgui.begin_disabled(operation_disabled or details is None or (enabled and keep_alive))
    toggle_label = "Disable" if enabled else "Enable"
    if imgui.button(toggle_label, (78.0, 30.0)) and selected is not None:
        if enabled:
            app.application_confirmation = "disable"
        else:
            app._run_application_operation("Enabling application", lambda: app.backend.set_application_enabled(selected, True))
    imgui.end_disabled()
    imgui.same_line()
    removable = details.application.removable if details is not None else False
    imgui.begin_disabled(operation_disabled or not removable)
    if imgui.button(f"{fa.ICON_FA_TRASH}  Uninstall", (104.0, 30.0)):
        app.application_confirmation = "uninstall"
    imgui.end_disabled()
    imgui.same_line()
    imgui.begin_disabled(snapshot is None or app.application_busy)
    if imgui.button("Export CSV", (92.0, 30.0)) and snapshot is not None:
        destination = Path.home() / "Downloads" / "harmony-applications.csv"
        app.file_dialog = pfd.save_file("Export application listing", str(destination))
        app.file_dialog_target = ("application-index", "export")
    imgui.end_disabled()
    imgui.same_line(app._right_x(78.0))
    if imgui.button("Close", (78.0, 30.0)):
        app._close_modal()
    imgui.end_popup()


def render_details(app: HarmonyEmulatorApp) -> None:
    imgui.begin_child("application-details", (0.0, 196.0), imgui.ChildFlags_.borders)
    selected = app.application_selected
    details = app.application_details
    if app.application_confirmation and selected is not None:
        if app.application_confirmation == "uninstall":
            imgui.text_colored(palette(app.dark)["error"], f"Uninstall {selected.bundle} from this guest?")
            imgui.text_wrapped("The package will be removed from HarmonyOS. Application data is deleted unless Keep data is selected.")
            _, app.application_keep_data = imgui.checkbox("Keep application data", app.application_keep_data)
            if app._primary_button("Confirm Uninstall", (138.0, 30.0)):
                keep_data = app.application_keep_data
                app.application_confirmation = ""
                app._run_application_operation(
                    "Uninstalling application",
                    lambda: app.backend.uninstall_application(selected, keep_data),
                )
        else:
            imgui.text_colored(palette(app.dark)["error"], f"Disable {selected.bundle}?")
            imgui.text_wrapped("HarmonyOS may prevent this application and its abilities from running until it is enabled again.")
            if app._primary_button("Confirm Disable", (128.0, 30.0)):
                app.application_confirmation = ""
                app._run_application_operation(
                    "Disabling application",
                    lambda: app.backend.set_application_enabled(selected, False),
                )
        imgui.same_line()
        if imgui.button("Cancel", (78.0, 30.0)):
            app.application_confirmation = ""
        imgui.end_child()
        return
    if app.application_details_busy:
        imgui.text_colored(palette(app.dark)["muted"], "Loading bundle metadata...")
    elif details is None:
        message = "Select an application to inspect its manifest, abilities and requested permissions."
        if selected is not None:
            message = f"No metadata loaded for {selected.bundle}."
        imgui.text_colored(palette(app.dark)["muted"], message)
    elif imgui.begin_tab_bar("application-detail-tabs"):
        visible, _ = imgui.begin_tab_item("Summary")
        if visible:
            application = details.application
            app._key_value_table("application-summary-table", (
                ("Bundle", application.bundle),
                ("Version", f"{application.version} ({application.version_code})"),
                ("UID", application.uid),
                ("Type", f"{application.kind}  |  {'Enabled' if application.enabled else 'Disabled'}  |  {'Removable' if application.removable else 'Protected'}  |  {'Keep alive' if details.keep_alive else 'On demand'}"),
                ("Vendor", application.vendor),
                ("Code path", application.code_path),
                ("Data path", details.data_directory or details.database_directory or "Unavailable"),
            ))
            imgui.end_tab_item()
        visible, _ = imgui.begin_tab_item(f"Abilities ({len(details.abilities):,})")
        if visible:
            if imgui.begin_table("application-abilities", 5, TABLE_FLAGS, (0.0, 132.0)):
                for column in ("ABILITY", "MODULE", "TYPE", "VISIBLE", "LAUNCHER"):
                    imgui.table_setup_column(column, imgui.TableColumnFlags_.width_stretch)
                imgui.table_headers_row()
                for ability in details.abilities:
                    imgui.table_next_row()
                    imgui.table_next_column(); imgui.text(ability.name)
                    imgui.table_next_column(); imgui.text(ability.module)
                    imgui.table_next_column(); imgui.text(ability.kind)
                    imgui.table_next_column(); imgui.text("Yes" if ability.visible else "No")
                    imgui.table_next_column(); imgui.text("Yes" if ability.launcher else "No")
                imgui.end_table()
            imgui.end_tab_item()
        visible, _ = imgui.begin_tab_item(f"Modules ({len(details.modules):,})")
        if visible:
            if imgui.begin_table("application-modules", 4, TABLE_FLAGS, (0.0, 132.0)):
                for column in ("MODULE", "MAIN ABILITY", "TYPE", "HAP PATH"):
                    imgui.table_setup_column(column, imgui.TableColumnFlags_.width_stretch)
                imgui.table_headers_row()
                for module in details.modules:
                    imgui.table_next_row()
                    imgui.table_next_column(); imgui.text(module.name)
                    imgui.table_next_column(); imgui.text(module.main_ability or "-")
                    imgui.table_next_column(); imgui.text(str(module.module_type))
                    imgui.table_next_column(); imgui.text(one_line(module.hap_path, 72))
                imgui.end_table()
            imgui.end_tab_item()
        visible, _ = imgui.begin_tab_item(f"Permissions ({len(details.permissions):,})")
        if visible:
            for permission in details.permissions:
                imgui.bullet_text(permission)
            if not details.permissions:
                imgui.text_colored(palette(app.dark)["muted"], "No requested permissions were reported.")
            imgui.end_tab_item()
        imgui.end_tab_bar()
    imgui.end_child()

