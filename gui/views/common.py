from __future__ import annotations

from imgui_bundle import imgui


TABLE_FLAGS = (

    imgui.TableFlags_.borders_inner_h
    | imgui.TableFlags_.borders_outer
    | imgui.TableFlags_.row_bg
    | imgui.TableFlags_.resizable
    | imgui.TableFlags_.scroll_x
    | imgui.TableFlags_.scroll_y
    | imgui.TableFlags_.sizing_stretch_prop

)



def format_bytes(value: int,) -> str:

    number = float(value)

    for unit in ("B", "KB", "MB", "GB", "TB"):

        if number < 1024.0 or unit == "TB":

            return f"{number:.1f} {unit}" if unit != "B" else f"{int(number)} B"

        number /= 1024.0

    return "0 B"
