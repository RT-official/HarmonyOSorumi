from __future__ import annotations

from typing import TYPE_CHECKING

from imgui_bundle import icons_fontawesome_4 as fa, imgui

from gui.image_downloads import ACTIVE_DOWNLOAD_STATES
from gui.imgui_theme import palette
from gui.views.common import format_bytes, format_duration, timestamp

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp


def render(app: HarmonyEmulatorApp,) -> None:

    imgui.text_colored(palette(app.dark)["muted"], "Dashboard / Main")
    right = imgui.get_content_region_avail().x - 278.0

    if right > 0:

        imgui.same_line(right)

    if imgui.button(f"{fa.ICON_FA_DOWNLOAD}  Download Image"):

        app.page = "Downloads"

    imgui.same_line()

    if app._primary_button(f"{fa.ICON_FA_PLUS}  Create Instance"):

        app.page = "Instances"

    active_downloads = sum(

        download.status in ACTIVE_DOWNLOAD_STATES
        for download in app.downloads

    )
    values = (

        ("Total instances", str(len(app.instances)), ""),
        ("Running", "1" if app.status_snapshot.running else "0", ""),
        ("Configured", str(len(app.installed_images)), "image sets"),
        ("Active downloads", str(active_downloads), ""),
        ("Used space", format_bytes(app.used_space), ""),
        ("Accelerator", app.tool_status["accelerator"], ""),

    )
    available_width = imgui.get_content_region_avail().x
    columns = 3 if available_width < 900.0 else 6
    card_width = max(150.0, (available_width - (columns - 1) * 8.0) / columns)

    for index, (label, value, detail) in enumerate(values):

        app._metric(f"metric-{index}", label, value, detail, card_width)

        if index % columns != columns - 1:

            imgui.same_line()

    imgui.begin_child(

        "runtime-summary",
        (0.0, 62.0),
        imgui.ChildFlags_.borders,

    )
    runtime_values = (

        (

            "GLOBAL CPU",
            f"{app.status_snapshot.cpu_percent:.1f}%"
            if app.status_snapshot.running
            else "0%",

        ),
        ("QEMU RAM", format_bytes(app.status_snapshot.memory_bytes)),
        ("UPTIME", format_duration(app.status_snapshot.uptime_seconds)),
        (

            "HDC",
            f"127.0.0.1:{app.status_snapshot.hdc_port}"
            if app.status_snapshot.running
            else "Stopped",

        ),
        ("BOOTSTRAP", app.status_snapshot.bootstrap),

    )
    segment = max(140.0, imgui.get_content_region_avail().x / len(runtime_values))

    for index, (label, value) in enumerate(runtime_values):

        imgui.begin_group()
        imgui.text_colored(palette(app.dark)["muted"], label)
        imgui.text(value)
        imgui.end_group()

        if index < len(runtime_values) - 1:

            imgui.same_line((index + 1) * segment)

    imgui.end_child()

    available = imgui.get_content_region_avail()
    stacked = available.x < 760.0
    left_width = available.x if stacked else max(360.0, available.x * 0.60)
    panel_height = max(230.0, available.y if not stacked else available.y * 0.50)
    imgui.begin_child(

        "recent-instances",
        (left_width, panel_height),
        imgui.ChildFlags_.borders,

    )
    app._section_header(

        "Recent Instances",
        "View All",
        lambda: setattr(app, "page", "Instances"),

    )

    if not app.instances:

        app._empty_state(

            "No instances",
            "Create an instance from a compatible HarmonyOS image set.",

        )

    else:

        for instance in app.instances[:6]:

            active = app._is_active(instance)
            imgui.push_id(instance.id)

            if imgui.selectable(

                instance.name,
                False,
                0,
                (max(160.0, left_width - 270.0), 28.0),

            )[0]:

                app.page = "Instances"

            imgui.same_line()
            imgui.text_colored(palette(app.dark)["muted"], instance.version)
            imgui.same_line(left_width - 100.0)
            app._status_text("Running" if active else "Stopped")
            imgui.pop_id()

    imgui.end_child()

    if not stacked:

        imgui.same_line()

    imgui.begin_child(

        "recent-activity",
        (0.0, panel_height),
        imgui.ChildFlags_.borders,

    )
    app._section_header(

        "Recent Activity",
        "View All",
        lambda: setattr(app, "page", "Activity"),

    )

    for record in app.activities[:6]:

        color = (

            palette(app.dark)["error"]
            if record.level == "error"
            else palette(app.dark)["success"]
            if record.level == "success"
            else palette(app.dark)["info"]

        )
        imgui.text_colored(color, "*")
        imgui.same_line()
        imgui.text(record.title)
        imgui.text_colored(palette(app.dark)["muted"], timestamp(record.timestamp))

    if not app.activities:

        app._empty_state(

            "No activity",
            "Runtime and image operations will appear here.",

        )

    imgui.end_child()

