from __future__ import annotations

from datetime import datetime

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


def timestamp(value: str,) -> str:

    if not value:

        return "Never"

    try:

        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M")

    except ValueError:

        return value


def one_line(value: str, limit: int = 160,) -> str:

    normalized = " ".join(str(value).split())

    return normalized if len(normalized) <= limit else f"{normalized[:limit - 3]}..."


def format_duration(seconds: int,) -> str:

    hours, remainder = divmod(max(0, seconds), 3600)
    minutes, seconds = divmod(remainder, 60)

    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
