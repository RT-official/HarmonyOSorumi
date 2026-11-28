from __future__ import annotations

from typing import TYPE_CHECKING

from imgui_bundle import imgui

from gui.imgui_theme import palette
from gui.research_tools import RESEARCH_TOOLS

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp


def render(app: HarmonyEmulatorApp,) -> None:

    if not app.instances:

        app._empty_state(

            "No instances",
            "Create an instance before opening the research tools.",

        )

        return

    app.research_target = min(app.research_target, len(app.instances) - 1)
    labels = [f"{instance.name}  [{instance.id}]" for instance in app.instances]
    imgui.text_colored(palette(app.dark)["muted"], "TARGET INSTANCE")
    imgui.same_line()
    imgui.set_next_item_width(max(240.0, imgui.get_content_region_avail().x * 0.45))
    _, app.research_target = imgui.combo(

        "##research-target",
        app.research_target,
        labels,

    )
    imgui.same_line()

    for index, category in enumerate(("Runtime", "Analysis", "Workflow")):

        if index:

            imgui.same_line()

        if app._nav_button(

            category,
            app.research_category == category,
            104.0,
            f"research-{category}",

        ):

            app.research_category = category

    imgui.separator()
    tools = [

        tool
        for tool in RESEARCH_TOOLS
        if tool.category == app.research_category

    ]
    available = imgui.get_content_region_avail().x
    columns = 1 if available < 720.0 else 2
    card_width = max(300.0, (available - 8.0) / columns)

    for index, tool in enumerate(tools):

        imgui.push_id(tool.key)
        imgui.begin_child("tool-card", (card_width, 116.0), imgui.ChildFlags_.borders)
        imgui.text(tool.title)
        imgui.same_line(app._right_x(75.0))
        imgui.text_colored(palette(app.dark)["muted"], tool.category.upper())
        imgui.text_wrapped(tool.description)
        imgui.set_cursor_pos_y(max(imgui.get_cursor_pos_y(), 76.0))

        if imgui.button("Open", (70.0, 27.0)):

            app._open_research_tool(

                tool.key,
                app.instances[app.research_target],

            )

        imgui.end_child()
        imgui.pop_id()

        if index % columns != columns - 1:

            imgui.same_line()

