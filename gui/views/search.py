from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from imgui_bundle import imgui

from gui.imgui_theme import palette
from gui.research_tools import RESEARCH_TOOLS
from gui.views.common import timestamp

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp


def render(app: HarmonyEmulatorApp,) -> None:

    needle = app.search.casefold().strip()
    instances = [

        instance
        for instance in app.instances
        if needle
        in (

            f"{instance.name} {instance.version} "
            f"{instance.architecture} {instance.config}"

        ).casefold()

    ]
    image_sets = [

        (instance, images)
        for instance, images, _size in app.image_sets
        if needle
        in (

            f"{instance.name} {instance.version} "
            + " ".join(str(path) for path in asdict(images).values())

        ).casefold()

    ]
    downloads = [

        download
        for download in app.downloads
        if needle
        in (

            f"{download.name} {download.url} "
            f"{download.destination} {download.status}"

        ).casefold()

    ]
    activities = [

        activity
        for activity in app.activities
        if needle
        in f"{activity.level} {activity.title} {activity.detail}".casefold()

    ][:100]
    tools = [

        tool
        for tool in RESEARCH_TOOLS
        if needle in f"{tool.title} {tool.category} {tool.description}".casefold()

    ]
    sections = [

        name
        for name, _icon in app.NAVIGATION
        if needle in name.casefold()

    ]
    total = (

        len(instances)
        + len(image_sets)
        + len(downloads)
        + len(activities)
        + len(tools)
        + len(sections)

    )
    imgui.text(f'Results for "{app.search}"')
    imgui.same_line()
    imgui.text_colored(palette(app.dark)["muted"], f"{total} results")
    imgui.separator()

    if not total:

        app._empty_state(

            "No matching resources",
            "Try an instance name, version, path, activity or section.",

        )

        return

    if instances and imgui.collapsing_header(

        "Instances",
        imgui.TreeNodeFlags_.default_open,

    ):

        for instance in instances:

            if imgui.selectable(

                f"{instance.name}##search-instance-{instance.id}",
                False,

            )[0]:

                app.search = ""
                app.detail_instance_id = instance.id

            app._render_search_metadata(

                f"{instance.version}  |  {instance.architecture}"

            )

    if image_sets and imgui.collapsing_header(

        "Image Sets",
        imgui.TreeNodeFlags_.default_open,

    ):

        for instance, images in image_sets:

            if imgui.selectable(

                f"{instance.name}##search-images-{instance.id}",
                False,

            )[0]:

                app.search = ""
                app.page = "Images"

            app._render_search_metadata(Path(images.system).name)

    if downloads and imgui.collapsing_header(

        "Downloads",
        imgui.TreeNodeFlags_.default_open,

    ):

        for download in downloads:

            if imgui.selectable(

                f"{download.name}##search-download-{download.id}",
                False,

            )[0]:

                app.search = ""
                app.page = "Downloads"

            app._render_search_metadata(download.status, status=True)

    if activities and imgui.collapsing_header(

        "Activity",
        imgui.TreeNodeFlags_.default_open,

    ):

        for index, activity in enumerate(activities):

            if imgui.selectable(

                f"{activity.title}##search-activity-{index}",
                False,

            )[0]:

                app.search = ""
                app.page = "Activity"

            app._render_search_metadata(timestamp(activity.timestamp))

    if tools and imgui.collapsing_header(

        "Research",
        imgui.TreeNodeFlags_.default_open,

    ):

        for tool in tools:

            if imgui.selectable(

                f"{tool.title}##search-tool-{tool.key}",
                False,

            )[0]:

                app.search = ""
                app.page = "Research"
                app.research_category = tool.category

            app._render_search_metadata(tool.category)

    if sections and imgui.collapsing_header(

        "Sections",
        imgui.TreeNodeFlags_.default_open,

    ):

        for name in sections:

            if imgui.selectable(f"{name}##search-section", False)[0]:

                app.search = ""
                app.page = name


def render_metadata(app: HarmonyEmulatorApp, value: str, status: bool = False,) -> None:

    wide = imgui.get_window_width() >= 620.0

    if wide:

        imgui.same_line(340.0)

    else:

        imgui.indent(16.0)

    if status:

        app._status_text(value)

    else:

        imgui.text_colored(palette(app.dark)["muted"], value)

    if not wide:

        imgui.unindent(16.0)

