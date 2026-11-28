from __future__ import annotations

from typing import TYPE_CHECKING

from imgui_bundle import ImVec2, hello_imgui, imgui

from gui.imgui_theme import palette

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp


def render(app: HarmonyEmulatorApp,) -> None:

    app._ensure_diagnostics()
    available = imgui.get_content_region_avail()
    image_width = max(280.0, available.x - 24.0)
    image_height = min(300.0, max(210.0, available.y * 0.42))
    source_aspect = 1264.0 / 848.0
    target_aspect = image_width / image_height
    visible_height = min(1.0, source_aspect / target_aspect)
    crop_top = (1.0 - visible_height) * 0.34
    crop_bottom = crop_top + visible_height
    brand_height = image_height + 76.0
    imgui.begin_child("about-brand", (0.0, brand_height), imgui.ChildFlags_.borders)
    title = "HarmonyOS Emulator Kurumi"
    imgui.set_cursor_pos_y(imgui.get_cursor_pos_y() + 8.0)
    imgui.push_font(app.font_bold, 18.0)
    title_width = imgui.calc_text_size(title).x
    imgui.set_cursor_pos_x(max(12.0, (imgui.get_content_region_avail().x - title_width) * 0.5))
    imgui.text(title)
    imgui.pop_font()
    imgui.spacing()
    imgui.separator()
    imgui.spacing()
    imgui.set_cursor_pos_x(max(12.0, (imgui.get_content_region_avail().x - image_width) * 0.5))

    try:

        hello_imgui.image_from_asset(

            "kurumi-about.jpeg",
            (image_width, image_height),
            ImVec2(0.0, crop_top),
            ImVec2(1.0, crop_bottom),

        )

    except RuntimeError:

        imgui.button("HarmonyOS Emulator Kurumi", (image_width, image_height))

    imgui.end_child()
    imgui.spacing()
    imgui.begin_child("about-diagnostics", (0.0, 0.0), imgui.ChildFlags_.borders)
    app._section_header("Environment")

    if app.diagnostics is None:

        imgui.text_colored(

            palette(app.dark)["muted"],
            "Collecting runtime information...",

        )

    else:

        app._key_value_table("about-environment", tuple(app.diagnostics.items()))

    imgui.end_child()
