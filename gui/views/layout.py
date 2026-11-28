from __future__ import annotations

from typing import TYPE_CHECKING

from imgui_bundle import ImVec2, ImVec4, hello_imgui, icons_fontawesome_4 as fa, imgui

from gui.imgui_theme import palette

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp


def render(app: HarmonyEmulatorApp,) -> None:

    available = imgui.get_content_region_avail()
    compact = available.x < 900.0
    sidebar_width = 68.0 if compact else 224.0
    status_height = 30.0

    imgui.push_style_color(imgui.Col_.child_bg, palette(app.dark)["surface_low"])
    imgui.begin_child(

        "##sidebar",
        (sidebar_width, -status_height),
        imgui.ChildFlags_.borders,

    )
    app._render_brand(compact)
    imgui.separator()

    for name, icon_value in app.NAVIGATION:

        label = icon_value if compact else f"{icon_value}  {name}"

        selected = app.page == name and not app.detail_instance_id

        if app._nav_button(label, selected, sidebar_width - 16.0, name):

            app.page = name
            app.detail_instance_id = ""
            app.search = ""

        if compact and imgui.is_item_hovered():

            imgui.set_tooltip(name)

    if not compact:

        imgui.set_cursor_pos_y(

            max(imgui.get_cursor_pos_y(), imgui.get_window_height() - 72.0)

        )

        imgui.text_colored(palette(app.dark)["muted"], f"QEMU  {app.tool_status['qemu']}")
        imgui.text_colored(palette(app.dark)["muted"], f"HDC   {app.tool_status['hdc']}")
        imgui.text_colored(

            palette(app.dark)["muted"],
            f"ACCEL {app.tool_status['accelerator']}",

        )

    imgui.end_child()
    imgui.pop_style_color()

    imgui.same_line(0.0, 0.0)
    imgui.begin_child("##main", (0.0, -status_height), 0)
    app._render_topbar()
    imgui.separator()
    imgui.begin_child("##content", (0.0, 0.0), 0)

    if app.search.strip():

        app._render_search_results()

    elif app.detail_instance_id:

        app._render_instance_detail()

    elif app.page == "Overview":

        app._render_overview()

    elif app.page == "Instances":

        app._render_instances()

    elif app.page == "Images":

        app._render_images()

    elif app.page == "Downloads":

        app._render_downloads()

    elif app.page == "Activity":

        app._render_activity()

    elif app.page == "Research":

        app._render_research()

    elif app.page == "Settings":

        app._render_settings()

    elif app.page == "About":

        app._render_about()

    else:

        app._render_placeholder()

    imgui.end_child()
    imgui.end_child()

    imgui.separator()
    runtime = (

        f"Running PID {app.status_snapshot.pid}"
        if app.status_snapshot.running
        else "Stopped"

    )
    imgui.text_colored(

        palette(app.dark)["muted"],
        (

            f"QEMU: {app.tool_status['qemu']}  |  "
            f"HDC: {app.tool_status['hdc']}  |  "
            f"{app.tool_status['accelerator']}  |  "
            f"Runtime: {runtime}  |  Instances: {len(app.instances)}"

        ),

    )


def render_brand(app: HarmonyEmulatorApp, compact: bool,) -> None:

    try:

        hello_imgui.image_from_asset("harmony-emulator.png", (42.0, 42.0))

    except RuntimeError:

        imgui.button("H", (42.0, 42.0))

    if compact:

        return

    imgui.same_line()
    imgui.begin_group()
    imgui.text("HarmonyOS")
    imgui.text_colored(palette(app.dark)["muted"], "Emulator Manager")
    imgui.end_group()


def render_topbar(app: HarmonyEmulatorApp,) -> None:

    imgui.begin_child(

        "##topbar",
        (0.0, 44.0),
        0,
        imgui.WindowFlags_.no_scrollbar | imgui.WindowFlags_.no_scroll_with_mouse,

    )
    imgui.set_cursor_pos_y(imgui.get_cursor_pos_y() + 5.0)
    marker = imgui.get_cursor_screen_pos()
    imgui.get_window_draw_list().add_rect_filled(

        marker,
        ImVec2(marker.x + 3.0, marker.y + 24.0),
        imgui.get_color_u32(ImVec4(*palette(app.dark)["primary"])),
        1.5,

    )
    imgui.set_cursor_pos_x(imgui.get_cursor_pos_x() + 12.0)
    imgui.align_text_to_frame_padding()

    if app.font_bold is not None:

        imgui.push_font(app.font_bold, 16.0)

    title = (

        "Search"
        if app.search.strip()
        else "Instance Details"
        if app.detail_instance_id
        else app.page

    )
    imgui.text(title)

    if app.font_bold is not None:

        imgui.pop_font()

    if imgui.get_window_width() >= 520.0 or app.search:

        imgui.same_line(132.0)
        remaining_width = imgui.get_content_region_avail().x
        search_width = max(80.0, min(360.0, remaining_width - 184.0))
        imgui.set_next_item_width(search_width)
        _, app.search = imgui.input_text_with_hint(

            "##global-search",
            "Search resources...",
            app.search,

        )

    imgui.same_line(app._right_x(152.0))

    if app._icon_button(fa.ICON_FA_SYNC, "Refresh", "refresh"):

        app._reload_data()
        app._request_status(force=True)
        app._toast("Interface data refreshed", "success")

    imgui.same_line()

    if app._icon_button("\uf15c", "System logs", "logs"):

        app._open_modal("Logs")

    imgui.same_line()

    if app._icon_button(fa.ICON_FA_TERMINAL, "HDC Shell", "shell"):

        if app.status_snapshot.running:

            app._open_modal("HDC Shell")

        else:

            app._toast(

                "Start an instance before opening the HDC shell",
                "error",

            )

    imgui.same_line()
    theme_icon = fa.ICON_FA_SUN if app.dark else fa.ICON_FA_MOON

    if app._icon_button(theme_icon, "Toggle appearance", "theme"):

        app._set_appearance(not app.dark)

    imgui.end_child()


def render_placeholder(app: HarmonyEmulatorApp,) -> None:

    imgui.spacing()
    imgui.text(app.page)
    imgui.text_colored(

        palette(app.dark)["muted"],
        "This view will use the emulator manager runtime.",

    )
