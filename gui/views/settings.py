from __future__ import annotations

from typing import TYPE_CHECKING

from imgui_bundle import icons_fontawesome_4 as fa, imgui

from gui.imgui_theme import palette

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp


def render(app: HarmonyEmulatorApp,) -> None:

    settings = app.settings
    imgui.begin_child("appearance-settings", (0.0, 86.0), imgui.ChildFlags_.borders)
    app._section_header("Appearance")
    choices = ("Light", "Dark")
    current = 1 if app.dark else 0
    imgui.set_next_item_width(180.0)
    changed, current = imgui.combo("Application theme", current, choices)

    if changed:

        app._set_appearance(current == 1)

    imgui.end_child()

    if not hasattr(app, "settings_form"):

        app.settings_form = {

            "default_cpus": int(settings["default_cpus"]),
            "default_memory_mib": int(settings["default_memory_mib"]),
            "default_hdc_port": int(settings["default_hdc_port"]),
            "downloads_directory": str(settings["downloads_directory"]),

        }

    imgui.begin_child("emulator-defaults", (0.0, 230.0), imgui.ChildFlags_.borders)
    app._section_header("Emulator defaults")
    _, app.settings_form["default_cpus"] = imgui.input_int(

        "Virtual CPUs",
        app.settings_form["default_cpus"],

    )
    _, app.settings_form["default_memory_mib"] = imgui.input_int(

        "Memory (MiB)",
        app.settings_form["default_memory_mib"],
        256,
        1024,

    )
    _, app.settings_form["default_hdc_port"] = imgui.input_int(

        "HDC host port",
        app.settings_form["default_hdc_port"],

    )
    _, app.settings_form["downloads_directory"] = imgui.input_text(

        "Downloads directory",
        app.settings_form["downloads_directory"],

    )

    if app._primary_button("Save Settings"):

        app._save_settings()

    imgui.end_child()
    imgui.spacing()
    app._render_mcp_settings()
    imgui.spacing()
    app._ensure_diagnostics()
    imgui.begin_child("runtime-diagnostics", (0.0, 0.0), imgui.ChildFlags_.borders)
    app._section_header("Runtime diagnostics")

    if app.diagnostics is None:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "Collecting runtime information...",

        )

    elif imgui.begin_table(

        "diagnostics-table",
        2,
        imgui.TableFlags_.row_bg | imgui.TableFlags_.borders_inner_h,

    ):

        imgui.table_setup_column("KEY", imgui.TableColumnFlags_.width_fixed, 150.0)
        imgui.table_setup_column("VALUE", imgui.TableColumnFlags_.width_stretch)

        for label, value in app.diagnostics.items():

            imgui.table_next_row()
            imgui.table_next_column()
            imgui.text_colored(palette(app.dark)["muted"], label.upper())
            imgui.table_next_column()
            imgui.text_wrapped(value)

        imgui.end_table()

    imgui.end_child()


def render_mcp(app: HarmonyEmulatorApp) -> None:

    service = app.mcp
    imgui.begin_child('local-mcp-settings', (0.0, 210.0), imgui.ChildFlags_.borders)
    app._section_header('Model Context Protocol')
    changed, enabled = imgui.checkbox('Enable local MCP', service.active)
    if changed:
        app._set_mcp_enabled(enabled)
    imgui.same_line()
    _, app.mcp_allow_control = imgui.checkbox('Allow GUI control', app.mcp_allow_control)
    service.bridge.control_enabled = app.mcp_allow_control
    imgui.same_line()
    imgui.text_colored(palette(app.dark)['muted'], service.state)
    _, app.mcp_allow_guest = imgui.checkbox('Allow guest access', app.mcp_allow_guest)
    if imgui.is_item_hovered():
        imgui.set_tooltip('Read guest Research data, control log/trace collection and instances, capture the display and interact with ArkUI')
    service.bridge.guest_enabled = app.mcp_allow_guest
    _, app.mcp_allow_workspace = imgui.checkbox('Allow workspace access', app.mcp_allow_workspace)
    if imgui.is_item_hovered():
        imgui.set_tooltip('Read local Research Workspace sessions, artifact metadata and verified notes without a running instance')
    service.bridge.workspace_enabled = app.mcp_allow_workspace
    imgui.begin_disabled(service.active)
    imgui.set_next_item_width(130.0)
    _, app.mcp_port = imgui.input_int('Local port', app.mcp_port, 0, 0)
    imgui.end_disabled()
    imgui.same_line()
    imgui.text(service.endpoint)
    imgui.begin_disabled(not service.active)
    if imgui.button(f'{fa.ICON_FA_COPY}  Copy endpoint'):
        imgui.set_clipboard_text(service.endpoint)
    imgui.same_line()
    if imgui.button(f'{fa.ICON_FA_KEY}  Copy token'):
        imgui.set_clipboard_text(service.token)
    imgui.end_disabled()
    operation = app.mcp_controller.guest.current or app.mcp_last_operation
    if operation is not None:
        imgui.text(f"{operation['action']} | {operation['state']} | {operation['operation_id'][:8]}")
    error = app.mcp_error or service.error
    if error:
        imgui.push_style_color(imgui.Col_.text, palette(app.dark)['error'])
        imgui.text_wrapped(error)
        imgui.pop_style_color()
    imgui.end_child()

