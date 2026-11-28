from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from imgui_bundle import imgui

from gui.imgui_theme import palette

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp


def key_value_table(identifier: str, rows: Any,) -> None:

    flags = imgui.TableFlags_.row_bg | imgui.TableFlags_.borders_inner_h

    if imgui.begin_table(identifier, 2, flags):

        imgui.table_setup_column(

            "KEY",
            imgui.TableColumnFlags_.width_fixed,
            160.0,

        )
        imgui.table_setup_column("VALUE", imgui.TableColumnFlags_.width_stretch)

        for label, value in rows:

            imgui.table_next_row()
            imgui.table_next_column()
            imgui.text(str(label))
            imgui.table_next_column()
            imgui.text_wrapped(str(value))

        imgui.end_table()


def primary_button(

    app: HarmonyEmulatorApp,
    label: str,
    size: tuple[float, float] = (0.0, 0.0),
    *,
    disabled: bool = False,

) -> bool:

    colors = palette(app.dark)
    imgui.push_style_color(imgui.Col_.button, colors["primary"])
    imgui.push_style_color(imgui.Col_.button_hovered, colors["primary_hover"])
    imgui.push_style_color(imgui.Col_.button_active, colors["primary_hover"])
    imgui.push_style_color(imgui.Col_.text, colors["on_primary"])
    imgui.begin_disabled(disabled)

    try:

        clicked = imgui.button(label, size)

    finally:

        imgui.end_disabled()
        imgui.pop_style_color(4)

    return clicked and not disabled


def section_header(

    app: HarmonyEmulatorApp,
    title: str,
    action: str = "",
    callback: Callable[[], None] | None = None,

) -> None:

    imgui.text(title)

    if action:

        action_width = imgui.calc_text_size(action).x + 20.0
        imgui.same_line(app._right_x(action_width))

        if imgui.small_button(action) and callback is not None:

            callback()

    imgui.separator()


def status_text(app: HarmonyEmulatorApp, value: str,) -> None:

    colors = palette(app.dark)
    normalized = value.casefold()
    color = (

        colors["success"]
        if normalized in {"complete", "connected", "ready", "running", "success"}
        else colors["error"]
        if normalized in {"error", "failed", "missing"}
        else colors["warning"]
        if normalized in {"downloading", "preparing", "queued", "starting", "waiting"}
        else colors["info"]
        if normalized == "info"
        else colors["muted"]

    )
    imgui.text_colored(color, value)


def metric(

    app: HarmonyEmulatorApp,
    identifier: str,
    label: str,
    value: str,
    detail: str,
    width: float,

) -> None:

    imgui.push_style_color(imgui.Col_.child_bg, palette(app.dark)["surface"])
    imgui.begin_child(identifier, (width, 88.0), imgui.ChildFlags_.borders)
    imgui.text_colored(palette(app.dark)["muted"], label.upper())
    imgui.text(value)

    if detail:

        imgui.text_colored(palette(app.dark)["muted"], detail)

    imgui.end_child()
    imgui.pop_style_color()


def empty_state(app: HarmonyEmulatorApp, title: str, detail: str,) -> None:

    imgui.spacing()
    imgui.spacing()
    imgui.text(title)
    imgui.text_colored(palette(app.dark)["muted"], detail)


def form_text(

    label: str,
    key: str,
    form: dict[str, Any],
    hint: str = "",

) -> None:

    imgui.text_colored(imgui.get_style_color_vec4(imgui.Col_.text_disabled), label.upper())
    imgui.set_next_item_width(-1.0)
    _, form[key] = imgui.input_text_with_hint(f"##{key}", hint, str(form[key]))


def nav_button(

    app: HarmonyEmulatorApp,
    label: str,
    active: bool,
    width: float,
    identifier: str,

) -> bool:

    colors = palette(app.dark)

    if active:

        imgui.push_style_color(imgui.Col_.button, colors["selection"])
        imgui.push_style_color(imgui.Col_.button_hovered, colors["selection"])

    clicked = imgui.button(f"{label}##nav-{identifier}", (width, 36.0))

    if active:

        imgui.pop_style_color(2)

    return clicked


def icon_button(

    icon_value: str,
    tooltip: str,
    identifier: str,
    disabled: bool = False,

) -> bool:

    imgui.begin_disabled(disabled)
    clicked = imgui.button(f"{icon_value}##top-{identifier}", (32.0, 30.0))
    imgui.end_disabled()

    if imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled):

        imgui.set_tooltip(tooltip)

    return clicked and not disabled


def right_x(width: float,) -> float:

    return max(

        imgui.get_cursor_pos_x(),
        imgui.get_window_width() - width - imgui.get_style().window_padding.x,

    )
