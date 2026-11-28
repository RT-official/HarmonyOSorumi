from __future__ import annotations

from typing import TYPE_CHECKING

from imgui_bundle import imgui

from gui.views.common import TABLE_FLAGS, one_line, timestamp

if TYPE_CHECKING:
    from gui.imgui_app import HarmonyEmulatorApp


def render(app: HarmonyEmulatorApp,) -> None:

    filters = ("All", "Success", "Info", "Error")
    current = filters.index(app.activity_filter)
    imgui.set_next_item_width(180.0)
    changed, current = imgui.combo("##activity-filter", current, filters)

    if changed:

        app.activity_filter = filters[current]

    imgui.same_line(app._right_x(60.0))

    if imgui.button("Clear"):

        app._open_modal("Clear Activity")

    selected = app.activity_filter.casefold()
    records = [

        record
        for record in app.activities
        if selected == "all" or record.level.casefold() == selected

    ]

    if imgui.begin_table("activity-table", 4, TABLE_FLAGS, (0.0, -1.0)):

        imgui.table_setup_column("LEVEL", imgui.TableColumnFlags_.width_fixed, 90.0)
        imgui.table_setup_column("EVENT", imgui.TableColumnFlags_.width_fixed, 220.0)
        imgui.table_setup_column("DETAIL", imgui.TableColumnFlags_.width_stretch, 1.0)
        imgui.table_setup_column("TIMESTAMP", imgui.TableColumnFlags_.width_fixed, 150.0)
        imgui.table_headers_row()
        clipper = imgui.ListClipper()
        clipper.begin(len(records))

        while clipper.step():

            for index in range(clipper.display_start, clipper.display_end):

                record = records[index]
                imgui.table_next_row()
                imgui.table_next_column()
                app._status_text(record.level.title())
                imgui.table_next_column()
                imgui.text(one_line(record.title, 80))
                imgui.table_next_column()
                imgui.text(one_line(record.detail, 220))
                imgui.table_next_column()
                imgui.text(timestamp(record.timestamp))

        clipper.end()
        imgui.end_table()
