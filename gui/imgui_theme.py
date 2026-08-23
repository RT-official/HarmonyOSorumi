from __future__ import annotations

from imgui_bundle import ImVec2, hello_imgui, imgui


Color = tuple[float, float, float, float]


def rgba(value: str, alpha: float = 1.0,) -> Color:

    value = value.lstrip("#")

    return (

        int(value[0:2], 16) / 255.0,
        int(value[2:4], 16) / 255.0,
        int(value[4:6], 16) / 255.0,
        alpha,

    )


LIGHT = {

    "background": rgba("#F7F9FD"),
    "surface": rgba("#FFFFFF"),
    "surface_low": rgba("#F2F4F8"),
    "surface_high": rgba("#E6E8EC"),
    "text": rgba("#191C1F"),
    "muted": rgba("#596373"),
    "outline": rgba("#DDC0BE"),
    "primary": rgba("#480008"),
    "primary_hover": rgba("#6B0D16"),
    "on_primary": rgba("#FFFFFF"),
    "selection": rgba("#D6E0F3"),
    "success": rgba("#16794A"),
    "warning": rgba("#9A5B00"),
    "error": rgba("#BA1A1A"),
    "info": rgba("#1D4B68"),

}


DARK = {

    "background": rgba("#0A0A0A"),
    "surface": rgba("#171717"),
    "surface_low": rgba("#111111"),
    "surface_high": rgba("#262626"),
    "text": rgba("#F5F5F5"),
    "muted": rgba("#A8ADB5"),
    "outline": rgba("#3A3A3A"),
    "primary": rgba("#F5F5F5"),
    "primary_hover": rgba("#D8D8D8"),
    "on_primary": rgba("#0A0A0A"),
    "selection": rgba("#2B2B2B"),
    "success": rgba("#4DD58A"),
    "warning": rgba("#F7B84B"),
    "error": rgba("#FF6B6B"),
    "info": rgba("#78A2C4"),

}


def palette(dark: bool,) -> dict[str, Color]:

    return DARK if dark else LIGHT


def apply_theme(dark: bool,) -> None:
    """Aplica as mesmas dimensões e contrastes nos dois modos da interface."""

    colors = palette(dark)
    hello_imgui.apply_theme(

        hello_imgui.ImGuiTheme_.darcula
        if dark
        else hello_imgui.ImGuiTheme_.material_flat

    )
    style = imgui.get_style()
    style.window_padding = ImVec2(10.0, 10.0)
    style.frame_padding = ImVec2(8.0, 5.0)
    style.cell_padding = ImVec2(8.0, 6.0)
    style.item_spacing = ImVec2(8.0, 7.0)
    style.item_inner_spacing = ImVec2(6.0, 5.0)
    style.window_rounding = 0.0
    style.child_rounding = 3.0
    style.frame_rounding = 3.0
    style.popup_rounding = 3.0
    style.scrollbar_rounding = 3.0
    style.grab_rounding = 3.0
    style.tab_rounding = 3.0
    style.window_border_size = 0.0
    style.child_border_size = 1.0
    style.frame_border_size = 1.0
    style.popup_border_size = 1.0
    style.scrollbar_size = 12.0

    assignments = {

        imgui.Col_.text: colors["text"],
        imgui.Col_.text_disabled: colors["muted"],
        imgui.Col_.window_bg: colors["background"],
        imgui.Col_.child_bg: colors["surface"],
        imgui.Col_.popup_bg: colors["surface"],
        imgui.Col_.border: colors["outline"],
        imgui.Col_.frame_bg: colors["surface_low"],
        imgui.Col_.frame_bg_hovered: colors["surface_high"],
        imgui.Col_.frame_bg_active: colors["selection"],
        imgui.Col_.title_bg: colors["surface"],
        imgui.Col_.title_bg_active: colors["surface"],
        imgui.Col_.menu_bar_bg: colors["surface"],
        imgui.Col_.scrollbar_bg: colors["surface_low"],
        imgui.Col_.scrollbar_grab: colors["outline"],
        imgui.Col_.scrollbar_grab_hovered: colors["muted"],
        imgui.Col_.scrollbar_grab_active: colors["primary"],
        imgui.Col_.check_mark: colors["primary"],
        imgui.Col_.slider_grab: colors["primary"],
        imgui.Col_.slider_grab_active: colors["primary_hover"],
        imgui.Col_.button: colors["surface_low"],
        imgui.Col_.button_hovered: colors["surface_high"],
        imgui.Col_.button_active: colors["selection"],
        imgui.Col_.header: colors["selection"],
        imgui.Col_.header_hovered: colors["surface_high"],
        imgui.Col_.header_active: colors["selection"],
        imgui.Col_.separator: colors["outline"],
        imgui.Col_.separator_hovered: colors["muted"],
        imgui.Col_.separator_active: colors["primary"],
        imgui.Col_.resize_grip: colors["outline"],
        imgui.Col_.resize_grip_hovered: colors["muted"],
        imgui.Col_.resize_grip_active: colors["primary"],
        imgui.Col_.tab: colors["surface_low"],
        imgui.Col_.tab_hovered: colors["surface_high"],
        imgui.Col_.tab_selected: colors["selection"],
        imgui.Col_.table_header_bg: colors["surface_low"],
        imgui.Col_.table_border_strong: colors["outline"],
        imgui.Col_.table_border_light: colors["outline"],
        imgui.Col_.table_row_bg: colors["surface"],
        imgui.Col_.table_row_bg_alt: colors["surface_low"],
        imgui.Col_.text_selected_bg: colors["selection"],
        imgui.Col_.nav_cursor: colors["primary"],

    }

    for target, color in assignments.items():

        style.set_color_(target, color)
